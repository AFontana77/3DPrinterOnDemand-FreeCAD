"""The add-in's flow: export, price, re-price, order. Main thread only, except
the network calls, which run on worker threads.

Threads: FreeCAD's API and Qt are main-thread only. Prices and orders run on
worker threads (PriceSession's timers, and a thread for the order). Workers
never touch FreeCAD or Qt: they put their answer on a queue. The panel's
QTimer calls tick() on the GUI thread, which drains that queue into `state`
and asks the panel to redraw. The panel only reads `state`.
"""

import os
import queue
import threading
import traceback

import FreeCAD
import FreeCADGui
import MeshPart

from . import config, mesh_export, units
from .podcore import core


def _fc_version():
    try:
        return list(FreeCAD.Version())[:3]
    except Exception:
        return None


config.configure(core, _fc_version())

OTHER = "other"
TICK_MS = 200

_results = queue.Queue()

state = {
    "status": "idle",  # idle | busy | priced | ordered | error | too_large | other
    "busy": None,  # "price" | "order"
    "message": None,  # an error or note for the user (plain words)
    "part": None,  # {"name", "scope", "objects", "size_mm", "size_text", "hint", "bytes", "scale"}
    "quote": None,  # core.estimate_view(...) plus "asked"
    "order_url": None,
    "order_opened": None,
    "saved_to": None,
    "seq": 0,
    "order_seq": 0,
    "session": None,
    "stl_path": None,
    "kept_size": False,
}


class Settings:
    """What the panel's controls hold."""

    def __init__(self):
        self.material = "pla"
        self.colors = {m["id"]: "Black" for m in core.INSTANT_MATERIALS}
        self.quantity = 1

    @property
    def color(self):
        return self.colors.get(self.material, "Black")

    def set_color(self, color):
        valid = next((m["colors"] for m in core.INSTANT_MATERIALS if m["id"] == self.material), ())
        if color not in valid:
            raise ValueError(f"{color!r} is not a {self.material} color")
        self.colors[self.material] = color


def log(msg: str) -> None:
    print("3DPOD add-in: " + msg)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def choice(settings):
    """(material, color, quantity) from the panel's settings."""
    return settings.material, settings.color, int(settings.quantity)


def selection():
    """The objects picked in the tree or 3D view."""
    try:
        return list(FreeCADGui.Selection.getSelection() or [])
    except Exception:
        return []


def pick_objects():
    """(objects, scope). scope is "selection" or "model". The selection wins;
    with nothing picked, every visible solid in the active document."""
    picked = selection()
    if picked:
        return picked, "selection"
    doc = FreeCAD.ActiveDocument
    return (mesh_export.visible_solid_objects(doc) if doc is not None else []), "model"


def part_name(objects, scope) -> str:
    if scope == "model":
        doc = FreeCAD.ActiveDocument
        return getattr(doc, "Label", None) or getattr(doc, "Name", None) or "model"
    names = [getattr(o, "Label", None) or getattr(o, "Name", "part") for o in objects]
    first = names[0] if names else "part"
    return first if len(names) <= 1 else f"{first} and {len(names) - 1} more"


def _next_seq() -> int:
    state["seq"] += 1
    return state["seq"]


def _set_error(message, status="error"):
    state.update(status=status, busy=None, message=message)


def drop_part() -> None:
    """Forget the current part: stop its waiting price, delete its temp STL."""
    if state["session"] is not None:
        state["session"].cancel()
    core.remove_export(state["stl_path"])
    state.update(session=None, stl_path=None, part=None, quote=None, order_url=None, order_opened=None, saved_to=None, kept_size=False)


def cleanup_exports() -> int:
    """Delete temp STLs left in our own folder by a crash or an early quit."""
    removed = 0
    d = core.export_dir()
    for fn in os.listdir(d):
        p = os.path.join(d, fn)
        if os.path.isfile(p) and core.remove_export(p):
            removed += 1
    return removed


def reset() -> None:
    drop_part()
    while not _results.empty():
        try:
            _results.get_nowait()
        except queue.Empty:
            break
    state.update(status="idle", busy=None, message=None)


# ---------------------------------------------------------------------------
# Worker callbacks (any thread). They only queue.
# ---------------------------------------------------------------------------


def _on_price(seq, ok, data):
    _results.put(("price", seq, ok, data))


def _run_order(seq, client, upload_id, material, color, quantity, display):
    try:
        result = client.create_project(upload_id, material, color, quantity, display)
        _results.put(("order", seq, True, result))
    except core.PodError as e:
        _results.put(("order", seq, False, e.to_dict()))
    except Exception:
        _results.put(("order", seq, False, {"kind": "bug", "message": "Something went wrong in the add-in. Try again, or open the upload page.", "trace": traceback.format_exc()}))


# ---------------------------------------------------------------------------
# Actions (main thread)
# ---------------------------------------------------------------------------


def get_price(settings) -> None:
    """The "Get a print price" button."""
    material, color, quantity = choice(settings)
    if material == OTHER:
        drop_part()
        state.update(status="other", busy=None, message=None)
        return
    objects, scope = pick_objects()
    if not objects:
        _set_error("Nothing to price. Pick a solid part in the tree, or show one in the 3D view. Then click Get a print price.")
        return
    if not mesh_export.printable(objects):
        _set_error("What you picked has no solid in it (a sketch or a plane, for example). Pick a solid part and try again.")
        return

    drop_part()
    name = part_name(objects, scope)
    path = core.new_export_path("part")
    state["stl_path"] = path
    try:
        info = mesh_export.export(MeshPart, objects, path, log=log)
        with open(path, "rb") as f:
            data = f.read()
        size_mm = core.stl_size_mm(data)
    except mesh_export.ExportError as e:
        drop_part()
        _set_error(str(e))
        return
    except core.PodError as e:
        drop_part()
        _set_error(e.message)
        return
    except Exception:
        drop_part()
        log("export failed:\n" + traceback.format_exc())
        _set_error("FreeCAD could not save this part as an STL. Pick one solid part and try again.")
        return

    expected = info.get("expected_mm")
    scale = core.check_export_scale(size_mm, expected) if expected else {"status": "unknown", "ratio": None, "unit": None}
    if scale["status"] == "mismatch":
        # A rotated part has a looser box than its mesh. Not a units slip.
        log(f"export size {size_mm} vs shape box {expected}: {scale}")
    state["part"] = {
        "name": name,
        "scope": scope,
        "objects": info.get("names") or [],
        "size_mm": list(size_mm),
        "expected_mm": list(expected) if expected else None,
        "size_text": units.format_size_mm(size_mm),
        "units_text": units.UNITS_TEXT,
        "hint": units.size_hint(size_mm),
        "bytes": len(data),
        "scale": scale,
    }
    if scale["status"] == "units":
        # Never upload a part at the wrong size. A 10x or 25.4x price is worse than none.
        core.remove_export(path)
        state["stl_path"] = None
        _set_error(
            "The saved file came out in " + str(scale["unit"]) + ", not millimeters, so we stopped. "
            "Nothing was sent. Please tell us at 3dprinterondemand.com/contact."
        )
        return

    # The file is sent once. Its temp STL is deleted when that upload ends.
    state["session"] = core.PriceSession(
        core.PodClient(), data, "part", _on_price,
        on_uploaded=lambda p=path: core.remove_export(p),
    )
    seq = _next_seq()
    state.update(status="busy", busy="price", message=None)
    state["session"].request(material, color, quantity, seq, immediate=True)


def changed(settings) -> None:
    """Material, color or quantity changed in the panel."""
    material, color, quantity = choice(settings)
    if material == OTHER:
        if state["session"] is not None:
            state["session"].cancel()
        _next_seq()  # any price still on its way is now stale
        state.update(status="other", busy=None, message=None, order_url=None)
        return
    session = state["session"]
    if session is None:
        if state["status"] == "other":
            state.update(status="idle")
        return
    if (state["part"] or {}).get("too_large"):
        # The file can not be sent at any setting, and its copy is already saved.
        state.update(status="too_large", busy=None, message=state["part"].get("too_large_message"))
        return
    seq = _next_seq()
    state.update(status="busy", busy="price", message=None, order_url=None, order_opened=None)
    # Debounced and cached in core.PriceSession. Only the first price sent the file.
    session.request(material, color, quantity, seq)


def use_inches(settings, keep: bool = False) -> None:
    """The website's inch question, answered. keep: the size is right, stop asking
    for this part. Otherwise the same file goes again with scale_pct 2540."""
    if keep:
        state["kept_size"] = True
        return
    session = state["session"]
    if session is None:
        return
    material, color, quantity = choice(settings)
    if material == OTHER:
        return
    session.use_inches(True)
    seq = _next_seq()
    state.update(status="busy", busy="price", message=None, order_url=None, order_opened=None, kept_size=False)
    session.request(material, color, quantity, seq, immediate=True)


def order(settings) -> None:
    """The "Order this part" button."""
    material, color, quantity = choice(settings)
    q = state["quote"]
    asked = (q or {}).get("asked") or {}
    if (
        state["status"] not in ("priced", "ordered")
        or not q
        or not q.get("can_order")
        or asked.get("material") != material
        or asked.get("color") != color
        or asked.get("quantity") != quantity
    ):
        state["message"] = "Wait for the new price, then order."
        return
    if state["busy"] == "order":
        return
    state["order_seq"] += 1
    seq = state["order_seq"]
    display = "Part"
    state.update(busy="order", message=None)
    t = threading.Thread(
        target=_run_order,
        args=(seq, core.PodClient(), q["upload_id"], material, color, quantity, display),
        daemon=True,
    )
    t.start()


def open_link(which: str, url: str = "") -> bool:
    target = {
        "upload": core.upload_page_url(),
        "quote": core.quote_request_url(),
        "privacy": core.privacy_url(),
        "order": url if str(url or "").startswith(core.BASE_URL + "/project/") else None,
    }.get(which)
    return bool(target) and core.open_url(target)


# ---------------------------------------------------------------------------
# Main-thread pump (the panel's QTimer)
# ---------------------------------------------------------------------------


def pump() -> bool:
    """Apply every queued worker answer. True when the panel should redraw."""
    changed_any = False
    while True:
        try:
            kind, seq, ok, data = _results.get_nowait()
        except queue.Empty:
            return changed_any
        changed_any = True
        if data and data.get("trace"):
            log("error:\n" + data["trace"])
        if kind == "price":
            if seq != state["seq"]:
                continue  # an older request; a newer one is on its way
            if ok:
                state.update(status="priced", busy=None, quote=data, message=None)
            elif data.get("kind") == "too_large":
                saved = None
                if state["session"] is not None:
                    try:
                        # The user's copy. Written from memory, never deleted by the add-in.
                        saved = core.save_bytes_to_downloads(state["session"].stl, (state["part"] or {}).get("name") or "part")
                    except Exception:
                        saved = None
                state.update(saved_to=saved, quote=None)
                if state["part"] is not None:
                    state["part"]["too_large"] = True
                    state["part"]["too_large_message"] = data.get("message")
                _set_error(data.get("message"), status="too_large")
            else:
                state["quote"] = None
                _set_error(data.get("message") or core.MSG_SERVER)
        elif kind == "order":
            if seq != state["order_seq"]:
                continue
            state["busy"] = None
            if ok:
                opened = core.open_url(data["url"])
                state.update(status="ordered", order_url=data["url"], order_opened=opened, message=None)
            else:
                state["message"] = data.get("message") or core.MSG_SERVER


def tick(on_change=None) -> bool:
    """Called by the panel's QTimer on the GUI thread."""
    try:
        if pump():
            if on_change:
                on_change()
            return True
    except Exception:
        log("timer error:\n" + traceback.format_exc())
    return False


def selection_summary() -> str:
    """One line for the top of the panel: what Get a print price will use."""
    picked = selection()
    if picked:
        names = [getattr(o, "Label", None) or getattr(o, "Name", "part") for o in picked]
        shown = ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
        return "Selected: " + shown
    doc = FreeCAD.ActiveDocument
    n = mesh_export.count_solid_objects(mesh_export.visible_solid_objects(doc)) if doc is not None else 0
    if n:
        return f"Nothing selected. We will price the whole model ({n} visible solid{'s' if n != 1 else ''})."
    return "Pick a solid part, or open a model that has one."
