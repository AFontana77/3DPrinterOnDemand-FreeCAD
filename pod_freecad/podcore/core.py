"""Standard-library client for STL quotes, units and project handoff."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser

VERSION = "1.0.0"
BASE_URL = "https://3dprinterondemand.com"
ESTIMATE_PATH = "/api/quote/estimate"
# Re-prices a stored upload at a new material, color or quantity from the
# file already on our server: JSON in, no file sent. Same response blocks as
# the estimate (features, dfm, price, a new upload_id). Live on origin/main;
# the website's resumed projects use it the same way.
REPRICE_PATH = "/api/quote/reorder"
PROJECT_PATH = "/api/project"
UPLOAD_PAGE_PATH = "/instant-quote"
QUOTE_REQUEST_PATH = "/quote"
PRIVACY_PATH = "/privacy"

# The order link the work order fixed, word for word.
UTM = (
    ("utm_source", "freecad"),
    ("utm_medium", "addin"),
    ("utm_campaign", "freecad_v1"),
)

# Limit the entire multipart request, including headers.
MAX_BODY_BYTES = 4_500_000

ESTIMATE_TIMEOUT_S = 60.0
REPRICE_TIMEOUT_S = 30.0
PROJECT_TIMEOUT_S = 20.0

# A material, color or quantity change waits this long after the LAST change
# before it asks the server. Five quick clicks on "+" are one request.
REPRICE_DEBOUNCE_S = 0.7

# Exported STLs live here (inside the OS temp folder) and nowhere else, so
# cleanup can never touch a file it did not make.
EXPORT_DIR_NAME = "3dpod-freecad-exports"
EXPORT_BASE = None  # None = the OS temp folder. Tests point it at their own folder.

# Legacy inputs may use centimeters. Everything sent out is mm.
MM_PER_CM = 10.0
MM_PER_INCH = 25.4

# Available instant quote options.
INSTANT_MATERIALS = (
    {"id": "pla", "name": "PLA", "colors": ["Black", "White", "Gray", "Blue", "Red", "Green", "Orange"]},
    {"id": "petg", "name": "PETG", "colors": ["Black", "White", "Gray", "Blue", "Red", "Natural"]},
    {"id": "petg-cf", "name": "PETG-CF", "colors": ["Black"]},
    {"id": "opm", "name": "OPM", "colors": ["Black", "Red", "Yellow"]},
)
INSTANT_MATERIAL_IDS = tuple(m["id"] for m in INSTANT_MATERIALS)
MAX_QUANTITY = 100_000

_TOKEN_RE = re.compile(r"^[A-Za-z0-9_\-]{8,200}$")
_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class PodError(Exception):
    """A failure the user should read. `message` is customer copy.

    kind is one of: too_large, rejected, rate_limited, blocked, server,
    timeout, network, ssl, bad_response, bad_input.
    """

    def __init__(self, kind: str, message: str, status: int | None = None, detail: str = ""):
        super().__init__(f"{kind}: {message}")
        self.kind = kind
        self.message = message
        self.status = status
        self.detail = detail

    def to_dict(self) -> dict:
        return {"kind": self.kind, "message": self.message, "status": self.status}


MSG_TOO_LARGE = (
    "This part's file is {size}. The add-in can send up to 4.5 MB. "
    "We saved a copy to your Downloads folder. Open the upload page and add it there."
)
MSG_TIMEOUT = "Our site took too long to answer. Check your internet and try again."
MSG_NETWORK = "We could not reach 3dprinterondemand.com. Check your internet and try again."
MSG_SSL = (
    "Your computer could not check our site's security certificate, so nothing was sent. "
    "Open the upload page to price this part in your browser."
)
MSG_BLOCKED = "Our site asked for a browser check. Open the upload page to price this part in your browser."
MSG_SERVER = "Something went wrong on our side. Try again in a minute, or open the upload page."
MSG_BAD_RESPONSE = "Our site sent back an answer we could not read. Try again, or open the upload page."
MSG_PICK_MATERIAL = "Pick PLA, PETG, PETG-CF or OPM for an instant price."
MSG_RATE_LIMITED = "You have asked for a lot of prices in a short time. Wait a few minutes and try again."


# ---------------------------------------------------------------------------
# Units
# ---------------------------------------------------------------------------


def cm_to_mm(value_cm: float) -> float:
    """Convert centimeters to millimeters."""
    return float(value_cm) * MM_PER_CM


def bbox_cm_to_mm(min_cm, max_cm) -> tuple:
    """Size along x, y, z in mm from box corners (in cm)."""
    return tuple(round(cm_to_mm(hi - lo), 4) for lo, hi in zip(min_cm, max_cm))


# Offer a scale correction only for small parts that would fit in inches.
INCH_SUSPECT_MAX_MM = 20.0
HOUSE_MAX_PART_MM = 256.0
INCH_SCALE_PCT = 2540


def inch_suggestion(size_mm):
    """{"as_read_mm": [...], "as_inches_mm": [...]} or None."""
    try:
        sides = [float(v) for v in size_mm]
    except (TypeError, ValueError):
        return None
    if len(sides) != 3 or not all(math.isfinite(v) and v >= 0 for v in sides):
        return None
    longest = max(sides)
    if not longest > 0 or longest >= INCH_SUSPECT_MAX_MM:
        return None
    if longest * MM_PER_INCH > HOUSE_MAX_PART_MM:
        return None
    return {"as_read_mm": sides, "as_inches_mm": [round(v * MM_PER_INCH, 3) for v in sides]}


# Ratios of (exported size / true size) that mean the file came out in the
# wrong unit. 0.1 = written in cm, 1/25.4 = written in inches, and so on.
_UNIT_MISTAKES = (
    ("centimeters", 1 / MM_PER_CM),
    ("inches", 1 / MM_PER_INCH),
    ("meters", 1 / 1000.0),
    ("double scaled (x10)", MM_PER_CM),
    ("inches read as mm (x25.4)", MM_PER_INCH),
)


def check_export_scale(stl_size_mm, expected_size_mm, rel_tol: float = 0.05, abs_tol_mm: float = 0.5) -> dict:
    """Compare the exported STL's size to the expected bounding box, both in mm.

    A B-rep box can be a little loose around curves, and a mesh sits
    on or inside the true surface, so a small gap is normal. A gap that
    matches a units factor is not.

    Returns {"status": "ok" | "units" | "mismatch" | "unknown", "ratio", "unit"}.
    "units" must stop the upload. "mismatch" (for example hidden bodies in
    the design's box) is shown to the user but does not block.
    """
    a = sorted(float(v) for v in stl_size_mm)
    b = sorted(float(v) for v in expected_size_mm)
    if len(a) != 3 or len(b) != 3 or b[2] <= 0 or a[2] <= 0:
        return {"status": "unknown", "ratio": None, "unit": None}
    ratio = a[2] / b[2]
    if all(abs(x - y) <= max(abs_tol_mm, rel_tol * y) for x, y in zip(a, b)):
        return {"status": "ok", "ratio": ratio, "unit": "millimeters"}
    for name, factor in _UNIT_MISTAKES:
        if abs(ratio - factor) <= 0.03 * factor:
            return {"status": "units", "ratio": ratio, "unit": name}
    return {"status": "mismatch", "ratio": ratio, "unit": None}


# ---------------------------------------------------------------------------
# STL
# ---------------------------------------------------------------------------


def _box_triangles(x: float, y: float, z: float):
    v = [(0, 0, 0), (x, 0, 0), (x, y, 0), (0, y, 0), (0, 0, z), (x, 0, z), (x, y, z), (0, y, z)]
    faces = [
        ((0, 0, -1), (0, 2, 1)), ((0, 0, -1), (0, 3, 2)),
        ((0, 0, 1), (4, 5, 6)), ((0, 0, 1), (4, 6, 7)),
        ((0, -1, 0), (0, 1, 5)), ((0, -1, 0), (0, 5, 4)),
        ((1, 0, 0), (1, 2, 6)), ((1, 0, 0), (1, 6, 5)),
        ((0, 1, 0), (2, 3, 7)), ((0, 1, 0), (2, 7, 6)),
        ((-1, 0, 0), (3, 0, 4)), ((-1, 0, 0), (3, 4, 7)),
    ]
    for n, (i, j, k) in faces:
        yield n, v[i], v[j], v[k]


def box_stl(x_mm: float, y_mm: float, z_mm: float, header: bytes = b"3DPOD FreeCAD add-in test box, mm") -> bytes:
    """A closed box as binary STL, in millimeters. Used for tests and the live proof."""
    tris = list(_box_triangles(x_mm, y_mm, z_mm))
    out = bytearray(header[:80].ljust(80, b" "))
    out += struct.pack("<I", len(tris))
    for n, a, b, c in tris:
        out += struct.pack("<12fH", *n, *a, *b, *c, 0)
    return bytes(out)


def stl_size_mm(data: bytes) -> tuple:
    """Size along x, y, z of an STL (binary or ASCII), in the file's own units."""
    lo = [math.inf] * 3
    hi = [-math.inf] * 3

    def take(px, py, pz):
        for i, p in enumerate((px, py, pz)):
            if p < lo[i]:
                lo[i] = p
            if p > hi[i]:
                hi[i] = p

    is_binary = False
    if len(data) >= 84:
        (count,) = struct.unpack_from("<I", data, 80)
        is_binary = len(data) == 84 + 50 * count
    if is_binary:
        for i in range(count):
            off = 84 + 50 * i + 12
            vals = struct.unpack_from("<9f", data, off)
            take(*vals[0:3])
            take(*vals[3:6])
            take(*vals[6:9])
    else:
        text = data.decode("ascii", errors="replace")
        for m in re.finditer(r"vertex\s+(\S+)\s+(\S+)\s+(\S+)", text):
            take(float(m.group(1)), float(m.group(2)), float(m.group(3)))
    if math.isinf(lo[0]):
        raise PodError("bad_input", "The exported file has no shape in it. Pick a solid body and try again.")
    return tuple(round(hi[i] - lo[i], 4) for i in range(3))


# ---------------------------------------------------------------------------
# Multipart
# ---------------------------------------------------------------------------


def safe_filename(name: str, ext: str = ".stl") -> str:
    """A plain ASCII file name the server's `.stl` check accepts."""
    base = os.path.basename(str(name or "").replace("\\", "/")).strip()
    if base.lower().endswith(ext):
        base = base[: -len(ext)]
    base = re.sub(r"[^A-Za-z0-9 ._\-()]", "_", base).strip(" .") or "part"
    return base[:120] + ext


def encode_multipart(fields, files, boundary: str | None = None):
    """Encode form fields and files as multipart/form-data.

    fields: iterable of (name, value). files: iterable of
    (name, filename, bytes, content_type). Returns (body, content_type).
    """
    boundary = boundary or ("----3DPODFreeCAD" + uuid.uuid4().hex)
    if any(boundary.encode() in (data or b"") for _, _, data, _ in files):
        # Practically impossible with a random boundary, but never send a body
        # the server would split in the wrong place.
        return encode_multipart(fields, files, None)
    crlf = b"\r\n"
    out = bytearray()
    for name, value in fields:
        out += b"--" + boundary.encode() + crlf
        out += f'Content-Disposition: form-data; name="{name}"'.encode() + crlf + crlf
        out += str(value).encode("utf-8") + crlf
    for name, filename, data, ctype in files:
        fn = filename.replace('"', "_").replace("\r", "_").replace("\n", "_")
        out += b"--" + boundary.encode() + crlf
        out += f'Content-Disposition: form-data; name="{name}"; filename="{fn}"'.encode() + crlf
        out += f"Content-Type: {ctype}".encode() + crlf + crlf
        out += data + crlf
    out += b"--" + boundary.encode() + b"--" + crlf
    return bytes(out), f"multipart/form-data; boundary={boundary}"


def format_mb(n_bytes: int) -> str:
    return f"{n_bytes / 1_000_000:.1f} MB"


def check_body_size(n_bytes: int) -> None:
    """Raise too_large when a body would be refused by the upload service."""
    if n_bytes > MAX_BODY_BYTES:
        raise PodError("too_large", MSG_TOO_LARGE.format(size=format_mb(n_bytes)), status=None)


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------


def user_agent() -> str:
    return f"3DPOD-FreeCAD-AddIn/{VERSION} (Python {sys.version_info[0]}.{sys.version_info[1]}; {sys.platform})"


def _ssl_context():
    ctx = ssl.create_default_context()
    # A Python without the OS certificate store (seen on some Mac builds)
    # can still verify with certifi if it happens to be there. Verification
    # is never turned off.
    try:
        import certifi  # noqa: F401  (optional, not a dependency)

        ctx.load_verify_locations(certifi.where())
    except Exception:
        pass
    return ctx


def urllib_transport(method: str, url: str, body: bytes | None, headers: dict, timeout: float):
    """The real HTTP call. Returns (status, headers_lowercase, body_bytes).

    4xx and 5xx come back as a status, not an exception, so one code path
    reads every answer. Only no-answer failures raise PodError.
    """
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as e:
        try:
            data = e.read()
        except Exception:
            data = b""
        return e.code, {k.lower(): v for k, v in (e.headers or {}).items()}, data
    except urllib.error.URLError as e:
        reason = e.reason
        if isinstance(reason, ssl.SSLError) or "CERTIFICATE" in str(reason).upper():
            raise PodError("ssl", MSG_SSL, detail=str(reason)) from e
        if isinstance(reason, (socket.timeout, TimeoutError)):
            raise PodError("timeout", MSG_TIMEOUT, detail=str(reason)) from e
        raise PodError("network", MSG_NETWORK, detail=str(reason)) from e
    except ssl.SSLError as e:
        raise PodError("ssl", MSG_SSL, detail=str(e)) from e
    except (socket.timeout, TimeoutError) as e:
        raise PodError("timeout", MSG_TIMEOUT, detail=str(e)) from e
    except OSError as e:
        raise PodError("network", MSG_NETWORK, detail=str(e)) from e


def looks_like_challenge(status: int, headers: dict, body: bytes) -> bool:
    """True when a web challenge answered instead of our route."""
    if headers.get("x-vercel-mitigated"):
        return True
    ctype = headers.get("content-type", "")
    if status in (403, 429, 503) and "text/html" in ctype:
        return True
    return False


def _read_json(status: int, headers: dict, body: bytes):
    if looks_like_challenge(status, headers, body):
        raise PodError("blocked", MSG_BLOCKED, status=status)
    try:
        payload = json.loads(body.decode("utf-8")) if body else None
    except (ValueError, UnicodeDecodeError):
        payload = None
    if status == 429:
        msg = (payload or {}).get("message") if isinstance(payload, dict) else None
        raise PodError("rate_limited", msg or MSG_RATE_LIMITED, status=status)
    if status == 413:
        raise PodError("too_large", MSG_TOO_LARGE.format(size="over 4.5 MB"), status=status)
    if status >= 500:
        raise PodError("server", MSG_SERVER, status=status)
    if not isinstance(payload, dict):
        raise PodError("bad_response", MSG_BAD_RESPONSE, status=status)
    if status >= 400 or payload.get("ok") is False:
        raise PodError("rejected", str(payload.get("message") or payload.get("error") or MSG_BAD_RESPONSE), status=status)
    return payload


def _money(v) -> str | None:
    if v is None:
        return None
    try:
        return f"${float(v):,.2f}"
    except (TypeError, ValueError):
        return None


def _cents(usd) -> int:
    """Dollars to whole cents, half up, as JavaScript's Math.round does."""
    return int(math.floor(float(usd) * 100 + 0.5))


def fold_price(price: dict) -> dict:
    """Display the quoted merchandise total separately from shipping.

    Keep whole cents throughout. A rounded unit price is for display only.
    """
    try:
        count = int(price["quantity"])
        total = _cents(price["totalUsd"])
        shipping = _cents(price["shippingUsd"])
    except (KeyError, ValueError, TypeError, OverflowError) as exc:
        raise PodError("bad_response", MSG_BAD_RESPONSE) from exc
    if count < 1 or count > MAX_QUANTITY or shipping < 0 or total < shipping:
        raise PodError("bad_response", MSG_BAD_RESPONSE)
    parts = total - shipping
    unit, remainder = divmod(parts, count)
    return {
        "each_usd": (unit + int(2 * remainder >= count)) / 100,
        "subtotal_usd": parts / 100,
        "even": remainder == 0,
    }


def estimate_view(payload: dict) -> dict:
    """The estimate JSON, shaped for the palette. Never invents a number."""
    mode = payload.get("mode")
    if mode not in ("instant", "rfq"):
        raise PodError("bad_response", MSG_BAD_RESPONSE)
    price = payload.get("price") if isinstance(payload.get("price"), dict) else None
    dfm = payload.get("dfm") if isinstance(payload.get("dfm"), dict) else None
    feats = payload.get("features") if isinstance(payload.get("features"), dict) else None
    view = {
        "mode": mode,
        "reason": payload.get("reason"),
        "message": payload.get("message"),
        "upload_id": payload.get("upload_id"),
        "file_name": payload.get("file_name"),
        "material": payload.get("material"),
        "color": payload.get("color"),
        "price": None,
        "checks": None,
        "size_mm": None,
    }
    if price:
        folded = fold_price(price)
        view["price"] = {
            "quantity": price.get("quantity"),
            "each": _money(folded["each_usd"]),
            "each_even": folded["even"],
            "subtotal": _money(folded["subtotal_usd"]),
            "shipping": _money(price.get("shippingUsd")),
            "total": _money(price.get("totalUsd")),
            "total_usd": price.get("totalUsd"),
        }
    if dfm:
        flags = [
            {"severity": f.get("severity"), "title": f.get("title"), "detail": f.get("detail")}
            for f in (dfm.get("flags") or [])
            if isinstance(f, dict)
        ]
        view["checks"] = {"run": dfm.get("checksRun"), "flags": flags, "auto_quotable": dfm.get("autoQuotable")}
    if feats:
        view["size_mm"] = [feats.get("bbox_x_mm"), feats.get("bbox_y_mm"), feats.get("bbox_z_mm")]
    try:
        view["scale_pct"] = float(payload.get("scale_pct", 100))
    except (TypeError, ValueError):
        view["scale_pct"] = 100.0
    # Asked only while the part is at the file's own size.
    view["inch_question"] = inch_suggestion(view["size_mm"]) if view["size_mm"] and view["scale_pct"] == 100 else None
    view["can_order"] = bool(mode == "instant" and _UUID_RE.match(str(view["upload_id"] or "")) and view["price"])
    return view


def with_utm(url: str, content: str | None = None) -> str:
    q = list(UTM) + ([("utm_content", content)] if content else [])
    return f"{url}?{urllib.parse.urlencode(q)}"


def build_order_url(token: str, base_url: str = BASE_URL) -> str:
    """https://3dprinterondemand.com/project/<token>?utm_source=freecad&utm_medium=addin&utm_campaign=freecad_v1"""
    token = str(token or "")
    if not _TOKEN_RE.match(token):
        raise PodError("bad_response", MSG_BAD_RESPONSE, detail="bad project token")
    return with_utm(f"{base_url.rstrip('/')}/project/{urllib.parse.quote(token, safe='')}")


def upload_page_url(base_url: str = BASE_URL, content: str = "upload_page") -> str:
    return with_utm(base_url.rstrip("/") + UPLOAD_PAGE_PATH, content)


def quote_request_url(base_url: str = BASE_URL) -> str:
    return with_utm(base_url.rstrip("/") + QUOTE_REQUEST_PATH, "other_material")


def privacy_url(base_url: str = BASE_URL) -> str:
    return base_url.rstrip("/") + PRIVACY_PATH


def _check_quantity(quantity) -> int:
    try:
        q = int(quantity)
    except (TypeError, ValueError):
        raise PodError("bad_input", "Quantity must be a whole number from 1 up.")
    if q < 1 or q > MAX_QUANTITY:
        raise PodError("bad_input", "Quantity must be a whole number from 1 up.")
    return q


class PodClient:
    """The server calls. `transport` is swappable so tests never touch the network."""

    def __init__(self, base_url: str = BASE_URL, transport=None):
        self.base_url = base_url.rstrip("/")
        self._transport = transport

    def transport(self, *args):
        # Looked up at call time, not bound at construction, so a test that
        # swaps urllib_transport also covers a client made before the swap.
        return (self._transport or urllib_transport)(*args)

    def _headers(self, content_type: str) -> dict:
        return {"Content-Type": content_type, "Accept": "application/json", "User-Agent": user_agent()}

    def estimate(self, stl: bytes, filename: str, material: str, quantity: int, color: str = "Black", notes: str = "", scale_pct: int | None = None) -> dict:
        material = str(material or "").strip().lower()
        if material not in INSTANT_MATERIAL_IDS:
            raise PodError("bad_input", MSG_PICK_MATERIAL)
        quantity = _check_quantity(quantity)
        if not stl:
            raise PodError("bad_input", "The exported file is empty. Pick a solid body and try again.")
        fields = [("material", material), ("color", color or "Black"), ("quantity", str(quantity))]
        if notes:
            fields.append(("notes", notes))
        # Only the buyer's own "Use inches" sends this (2540). The server scales the
        # file before it measures, and keeps the scaled file.
        if scale_pct is not None and int(scale_pct) != 100:
            if int(scale_pct) != INCH_SCALE_PCT:
                raise PodError("bad_input", "That size is not one the add-in can ask for.")
            fields.append(("scale_pct", str(INCH_SCALE_PCT)))
        body, ctype = encode_multipart(fields, [("file", safe_filename(filename), stl, "model/stl")])
        check_body_size(len(body))
        status, headers, raw = self.transport("POST", self.base_url + ESTIMATE_PATH, body, self._headers(ctype), ESTIMATE_TIMEOUT_S)
        return estimate_view(_read_json(status, headers, raw))

    def reprice(self, upload_id: str, material: str, color: str, quantity: int) -> dict:
        """A new price for a part already on our server. Sends no file."""
        material = str(material or "").strip().lower()
        if material not in INSTANT_MATERIAL_IDS:
            raise PodError("bad_input", MSG_PICK_MATERIAL)
        if not _UUID_RE.match(str(upload_id or "")):
            raise PodError("bad_input", "Get a price first.")
        quantity = _check_quantity(quantity)
        body = json.dumps({"upload_id": upload_id, "material": material, "color": color or "Black", "quantity": quantity}).encode("utf-8")
        status, headers, raw = self.transport("POST", self.base_url + REPRICE_PATH, body, self._headers("application/json"), REPRICE_TIMEOUT_S)
        return estimate_view(_read_json(status, headers, raw))

    def create_project(self, upload_id: str, material: str, color: str, quantity: int, display_name: str | None = None) -> dict:
        if not _UUID_RE.match(str(upload_id or "")):
            raise PodError("bad_input", "Get a price first, then order.")
        part = {"upload_id": upload_id, "material": material, "color": color, "quantity": int(quantity)}
        if display_name:
            part["display_name"] = str(display_name)[:200]
        body = json.dumps({"parts": [part]}).encode("utf-8")
        status, headers, raw = self.transport("POST", self.base_url + PROJECT_PATH, body, self._headers("application/json"), PROJECT_TIMEOUT_S)
        payload = _read_json(status, headers, raw)
        token = payload.get("token")
        return {"token": token, "url": build_order_url(token, self.base_url)}


# ---------------------------------------------------------------------------
# Desktop helpers
# ---------------------------------------------------------------------------


def open_url(url: str, opener=None, platform: str | None = None, runner=None) -> bool:
    """Open a link in the user's own browser. True when something took it."""
    opener = opener or webbrowser.open
    try:
        if opener(url):
            return True
    except Exception:
        pass
    platform = platform or sys.platform
    try:
        if platform.startswith("win"):
            os.startfile(url)  # type: ignore[attr-defined]
            return True
        (runner or subprocess.run)(["open", url], check=False)
        return True
    except Exception:
        return False


def downloads_dir(home: str | None = None) -> str:
    home = home or os.path.expanduser("~")
    d = os.path.join(home, "Downloads")
    return d if os.path.isdir(d) else home


def _free_download_path(name: str, home: str | None = None) -> str:
    folder = downloads_dir(home)
    fn = safe_filename(name)
    stem, ext = os.path.splitext(fn)
    target = os.path.join(folder, fn)
    n = 2
    while os.path.exists(target):
        target = os.path.join(folder, f"{stem} ({n}){ext}")
        n += 1
    return target


def save_copy_to_downloads(src_path: str, name: str, home: str | None = None) -> str:
    """Copy a file to Downloads without overwriting anything."""
    target = _free_download_path(name, home)
    shutil.copyfile(src_path, target)
    return target


def save_bytes_to_downloads(data: bytes, name: str, home: str | None = None) -> str:
    """Write the part to Downloads (the over-4.5 MB path). This copy is the
    user's: nothing in the add-in ever deletes it."""
    target = _free_download_path(name, home)
    with open(target, "wb") as f:
        f.write(data)
    return target


# ---------------------------------------------------------------------------
# Temp exports
# ---------------------------------------------------------------------------


def export_dir(base: str | None = None) -> str:
    """The one folder exported STLs are written to: <temp>/3dpod-freecad-exports."""
    d = os.path.join(base or EXPORT_BASE or tempfile.gettempdir(), EXPORT_DIR_NAME)
    os.makedirs(d, exist_ok=True)
    return d


def new_export_path(name: str, base: str | None = None) -> str:
    """A fresh, unique STL path inside export_dir."""
    return os.path.join(export_dir(base), uuid.uuid4().hex[:12] + "-" + safe_filename(name))


def _is_ours(path: str, base: str | None = None) -> bool:
    return (
        bool(path)
        and str(path).lower().endswith(".stl")
        and os.path.dirname(os.path.realpath(path)) == os.path.realpath(export_dir(base))
    )


def remove_export(path: str | None, base: str | None = None) -> bool:
    """Delete one exported temp STL. Refuses anything outside export_dir
    (so a Downloads copy can never be deleted here). True when deleted."""
    if not path or not _is_ours(path, base):
        return False
    try:
        os.remove(path)
        return True
    except OSError:
        return False


def cleanup_exports(base: str | None = None) -> int:
    """Delete exports left by earlier runs (a crash, or the editor closed mid
    upload). Run at add-in start, when no upload is in flight. Also clears
    v1.0.0's per-export "3dpod_*" temp folders when they hold only STLs."""
    removed = 0
    d = export_dir(base)
    for fn in os.listdir(d):
        p = os.path.join(d, fn)
        if os.path.isfile(p) and remove_export(p, base):
            removed += 1
    root = base or EXPORT_BASE or tempfile.gettempdir()
    try:
        names = os.listdir(root)
    except OSError:
        return removed
    for fn in names:
        p = os.path.join(root, fn)
        if not (fn.startswith("3dpod_") and os.path.isdir(p)):
            continue
        try:
            inside = os.listdir(p)
            if all(f.lower().endswith(".stl") and os.path.isfile(os.path.join(p, f)) for f in inside):
                for f in inside:
                    os.remove(os.path.join(p, f))
                    removed += 1
                os.rmdir(p)
        except OSError:
            pass
    return removed


# ---------------------------------------------------------------------------
# Price session: debounce, cache, re-price without re-sending the file
# ---------------------------------------------------------------------------


class PriceSession:
    """Prices for one exported part.

    - Changes are debounced: a request waits REPRICE_DEBOUNCE_S after the last
      change, and a newer change cancels the waiting one.
    - Results are cached by (material, color, quantity). Going back to an
      earlier choice answers from the cache with no network call.
    - The file is sent once (POST /api/quote/estimate). After an instant
      price, every change goes to POST /api/quote/reorder with the upload_id,
      which prices the stored file and sends no file. If that route cannot
      (stored file gone, server error), the file is sent again.

    on_result(seq, ok, data) is called from a worker thread.
    on_uploaded() is called once, after the first upload attempt finishes
    (success or failure); the add-in deletes the temp STL there.
    """

    def __init__(self, client, stl: bytes, name: str, on_result, delay: float | None = None, timer_factory=None, on_uploaded=None):
        self.client = client
        self.stl = stl
        self.name = name
        self.on_result = on_result
        self.delay = REPRICE_DEBOUNCE_S if delay is None else delay
        self.timer_factory = timer_factory or threading.Timer
        self.on_uploaded = on_uploaded
        self._lock = threading.Lock()
        self._cache = {}
        self._timer = None
        self._base_upload_id = None
        self._upload_finished = False
        self._scale_pct = 100

    @staticmethod
    def key(material, color, quantity):
        return (str(material or "").strip().lower(), str(color or "Black"), _check_quantity(quantity))

    def request(self, material, color, quantity, seq, immediate: bool = False) -> str:
        """Ask for a price. Returns "cached", "scheduled" or "error"."""
        try:
            key = self.key(material, color, quantity)
        except PodError as e:
            self.on_result(seq, False, e.to_dict())
            return "error"
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            hit = self._cache.get(key)
        if hit is not None:
            self.on_result(seq, True, dict(hit))
            return "cached"
        timer = self.timer_factory(0 if immediate else self.delay, self._fire, args=(key, seq))
        timer.daemon = True
        with self._lock:
            self._timer = timer
        timer.start()
        return "scheduled"

    def use_inches(self, on: bool = True) -> None:
        """The buyer said the part was made in inches (or took it back). Every
        earlier price is for the other size, so they are all dropped, and the
        next price sends the file again at scale_pct 2540 (or 100)."""
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            self._scale_pct = INCH_SCALE_PCT if on else 100
            self._cache = {}
            self._base_upload_id = None

    @property
    def scale_pct(self) -> int:
        with self._lock:
            return self._scale_pct

    def cancel(self) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None

    def cached(self, material, color, quantity):
        with self._lock:
            hit = self._cache.get(self.key(material, color, quantity))
        return dict(hit) if hit else None

    def _upload(self, material, color, quantity) -> dict:
        try:
            with self._lock:
                scale = self._scale_pct
            if scale != 100:
                return self.client.estimate(self.stl, self.name, material, quantity, color=color, scale_pct=scale)
            return self.client.estimate(self.stl, self.name, material, quantity, color=color)
        finally:
            first = False
            with self._lock:
                if not self._upload_finished:
                    self._upload_finished = first = True
            if first and self.on_uploaded:
                try:
                    self.on_uploaded()
                except Exception:
                    pass

    def _price(self, key) -> dict:
        material, color, quantity = key
        with self._lock:
            base = self._base_upload_id
        if base:
            try:
                return self.client.reprice(base, material, color, quantity)
            except PodError as e:
                if e.kind not in ("rejected", "server", "bad_response"):
                    raise
                # The stored file is gone or the route failed: send the file again.
        view = self._upload(material, color, quantity)
        if view.get("can_order"):
            with self._lock:
                self._base_upload_id = view["upload_id"]
        return view

    def _fire(self, key, seq) -> None:
        try:
            view = self._price(key)
        except PodError as e:
            self.on_result(seq, False, e.to_dict())
            return
        except Exception as e:  # never leave the panel spinning
            self.on_result(seq, False, {"kind": "bug", "message": "Something went wrong in the add-in. Try again, or open the upload page.", "detail": repr(e)})
            return
        view["asked"] = {"material": key[0], "color": key[1], "quantity": key[2]}
        with self._lock:
            self._cache[key] = view
        self.on_result(seq, True, dict(view))
