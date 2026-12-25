"""Shared test setup: the fake FreeCAD, the add-in package, a fake server, and a
guard so no test can reach the network."""

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, ".."))
for p in (HERE, ROOT):
    if p not in sys.path:
        sys.path.insert(0, p)

import fake_freecad  # noqa: E402

fc = fake_freecad.install()

from pod_freecad import commands, controller, mesh_export, panel, units, viewmodel  # noqa: E402
from pod_freecad.podcore import core  # noqa: E402

UPLOAD_ID = "11111111-1111-4111-8111-111111111111"
UPLOAD_ID_2 = "22222222-2222-4222-8222-222222222222"
TOKEN = "test_only_project_001"


def _no_network(*a, **k):
    raise AssertionError("a test tried to reach the network")


_guard = None


def block_network():
    global _guard
    import urllib.request as ur

    _guard = mock.patch.object(ur, "urlopen", side_effect=_no_network)
    _guard.start()


def unblock_network():
    _guard.stop()


def estimate_json(upload_id=UPLOAD_ID, quantity=1, each=3.0, material="pla", color="Black", flags=None, mode="instant"):
    total = round(each * quantity + 5.25, 2)
    return {
        "ok": True,
        "mode": mode,
        "upload_id": upload_id,
        "file_name": "Cube.stl",
        "material": material,
        "color": color,
        "features": {"bbox_x_mm": 20, "bbox_y_mm": 20, "bbox_z_mm": 10},
        "dfm": {"checksRun": 7, "flags": flags or [], "autoQuotable": True},
        "price": {
            "quantity": quantity,
            "perPartUsd": each,
            "subtotalUsd": each * quantity,
            "shippingUsd": 5.25,
            "totalUsd": total,
            "tier": {"label": "Standard"},
            "grams": 4.1,
        },
    }


class FakeServer:
    """Answers the three routes with synthetic data. Records every call."""

    def __init__(self):
        self.calls = []
        self.fail = {}  # path -> (status, body)
        self.next_upload = [UPLOAD_ID, UPLOAD_ID_2]
        # True: the part reads 7.57 x 8.11 x 1.5 mm (RFQ-1034, drawn in inches), so the
        # site's inch question applies; with scale_pct 2540 it comes back 25.4 times bigger.
        self.small = False

    def __call__(self, method, url, body, headers, timeout):
        path = url.split("3dprinterondemand.com", 1)[-1]
        self.calls.append({"method": method, "path": path, "body": body, "headers": headers})
        if path in self.fail:
            status, payload = self.fail[path]
            return status, {"content-type": "application/json"}, json.dumps(payload).encode()
        if path == core.ESTIMATE_PATH:
            text = body.decode("latin-1")
            qty = int(text.split('name="quantity"\r\n\r\n', 1)[1].split("\r\n", 1)[0])
            out = estimate_json(quantity=qty)
            if self.small:
                inches = 'name="scale_pct"\r\n\r\n2540' in text
                out["features"] = {"bbox_x_mm": 192.278, "bbox_y_mm": 205.994, "bbox_z_mm": 38.1} if inches else {"bbox_x_mm": 7.57, "bbox_y_mm": 8.11, "bbox_z_mm": 1.5}
                out["scale_pct"] = 2540 if inches else 100
            return 200, {"content-type": "application/json"}, json.dumps(out).encode()
        if path == core.REPRICE_PATH:
            req = json.loads(body)
            out = estimate_json(upload_id=UPLOAD_ID_2, quantity=req["quantity"], material=req["material"], color=req["color"], each=4.0 if req["material"] == "petg" else 3.0)
            return 200, {"content-type": "application/json"}, json.dumps(out).encode()
        if path == core.PROJECT_PATH:
            return 201, {"content-type": "application/json"}, json.dumps({"ok": True, "token": TOKEN}).encode()
        return 404, {"content-type": "application/json"}, b'{"ok": false, "message": "not found"}'

    def paths(self):
        return [c["path"] for c in self.calls]


class AddinTest(unittest.TestCase):
    """A clean temp world and a fresh panel for each test."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pod-freecad-test-")
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(os.path.join(self.home, "Downloads"))
        self.server = FakeServer()
        self.opened = []
        self.patches = [
            mock.patch.object(core, "EXPORT_BASE", self.tmp),
            mock.patch.object(core, "urllib_transport", self.server),
            mock.patch.object(core, "REPRICE_DEBOUNCE_S", 0.05),
            mock.patch.object(core, "open_url", self._open),
            mock.patch.object(core, "downloads_dir", lambda home=None: os.path.join(self.home, "Downloads")),
        ]
        for p in self.patches:
            p.start()
        fc.Fake.scale = 1.0
        fc.Fake.calls = []
        fc.Gui.Selection.items = []
        fc.Gui.Control.dialog = None
        fc.FreeCAD.ActiveDocument = None
        controller.reset()
        self.panel = None

    def tearDown(self):
        if self.panel is not None:
            self.panel.timer.stop()
        controller.reset()
        for p in reversed(self.patches):
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _open(self, url, *a, **k):
        self.opened.append(url)
        return True

    # -- helpers ----------------------------------------------------------

    def model(self, objects, select=()):
        """Open a document holding `objects`; select some of them."""
        fc.FreeCAD.ActiveDocument = fake_freecad.Doc("Model", list(objects))
        fc.Gui.Selection.items = list(select)

    def box(self, label="Cube", size=(20, 20, 10), **kw):
        return fake_freecad.Obj(label, fake_freecad.Shape(*size), **kw)

    def open_panel(self):
        self.panel = panel.PrintPricePanel()
        return self.panel

    def wait(self, cond, timeout=5.0):
        end = time.time() + timeout
        while time.time() < end:
            self.panel.timer.fire()
            if cond():
                return True
            time.sleep(0.01)
        self.fail("timed out; state: " + repr({k: v for k, v in controller.state.items() if k != "session"}))

    def wait_status(self, *statuses):
        return self.wait(lambda: controller.state["status"] in statuses and controller.state["busy"] is None)

    def exports(self):
        d = os.path.join(self.tmp, controller.config.EXPORT_DIR_NAME)
        return sorted(os.listdir(d)) if os.path.isdir(d) else []

    def screen(self):
        """All the text the user can see in the panel right now."""
        p = self.panel
        out = []
        for w in vars(p).values():
            if isinstance(w, fake_freecad.QLabel) and w.isVisible() and w.text():
                out.append(w.text())
        return " | ".join(out)

    def visible_buttons(self):
        return [b.text() for b in vars(self.panel).values() if isinstance(b, fake_freecad.QPushButton) and b.isVisible()]
