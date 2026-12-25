"""Instant materials and unit selection."""
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
for p in (HERE, os.path.join(HERE, "..", "pod_freecad")):
    if p not in sys.path:
        sys.path.insert(0, p)

from podcore import core  # noqa: E402
from test_core import INSTANT, JSON, UPLOAD_ID, FakeTransport, parse_multipart  # noqa: E402
from test_session_and_temp import FakeTimer, SessionCase  # noqa: E402

UPLOAD_SCALED = "99999999-8888-4777-8666-555555555555"


def tiny(scale_pct=100, upload_id=UPLOAD_ID, size=(7.57, 8.11, 1.5)):
    body = json.loads(json.dumps(INSTANT))
    body["features"] = {"bbox_x_mm": size[0], "bbox_y_mm": size[1], "bbox_z_mm": size[2]}
    body["scale_pct"] = scale_pct
    body["upload_id"] = upload_id
    return (200, JSON, body)


class TestMaterials(unittest.TestCase):
    def test_every_instant_material_on_main(self):

        self.assertEqual(core.INSTANT_MATERIAL_IDS, ("pla", "petg", "petg-cf", "opm"))
        colors = {m["id"]: m["colors"] for m in core.INSTANT_MATERIALS}
        self.assertEqual(colors["petg-cf"], ["Black"])
        self.assertEqual(colors["opm"], ["Black", "Red", "Yellow"])

    def test_reviewed_materials_still_refused(self):
        for m in ("abs", "tpu", "pa-cf"):
            with self.assertRaises(core.PodError):
                core.PodClient(transport=FakeTransport()).estimate(b"x" * 84, "a", m, 1)


class TestInchSuggestion(unittest.TestCase):
    def test_the_rfq_1034_part_is_asked(self):
        s = core.inch_suggestion([7.57, 8.11, 1.5])
        self.assertEqual(s["as_inches_mm"], [192.278, 205.994, 38.1])

    def test_the_website_bounds(self):
        self.assertIsNone(core.inch_suggestion([20, 5, 5]))  # 20 mm and up is a real mm part
        self.assertIsNone(core.inch_suggestion([19.9, 5, 5]))  # x25.4 is 505 mm: past the 256 mm house limit
        self.assertIsNotNone(core.inch_suggestion([10.0, 1, 1]))  # 254 mm fits
        self.assertIsNone(core.inch_suggestion([10.1, 1, 1]))  # 256.5 mm does not
        self.assertIsNone(core.inch_suggestion([0, 0, 0]))
        self.assertIsNone(core.inch_suggestion(None))

    def test_view_asks_only_at_the_files_own_size(self):
        v = core.PodClient(transport=FakeTransport(tiny())).estimate(b"x" * 84, "a", "pla", 1)
        self.assertIsNotNone(v["inch_question"])
        v = core.PodClient(transport=FakeTransport(tiny(scale_pct=2540, size=(192.3, 206.0, 38.1)))).estimate(b"x" * 84, "a", "pla", 1, scale_pct=2540)
        self.assertIsNone(v["inch_question"])

    def test_scale_pct_is_sent_only_for_inches(self):
        t = FakeTransport(tiny(), tiny(scale_pct=2540))
        c = core.PodClient(transport=t)
        c.estimate(b"x" * 84, "a", "pla", 1)
        c.estimate(b"x" * 84, "a", "pla", 1, scale_pct=2540)
        first = parse_multipart(t.calls[0]["body"], t.calls[0]["headers"]["Content-Type"])
        second = parse_multipart(t.calls[1]["body"], t.calls[1]["headers"]["Content-Type"])
        self.assertNotIn("scale_pct", first)
        self.assertEqual(second["scale_pct"]["bytes"], b"2540")
        with self.assertRaises(core.PodError):
            c.estimate(b"x" * 84, "a", "pla", 1, scale_pct=300)


class TestUseInchesSession(SessionCase):
    def test_use_inches_resends_the_file_at_2540_and_forgets_old_prices(self):
        s = self.session(tiny(), tiny(scale_pct=2540, upload_id=UPLOAD_SCALED, size=(192.278, 205.994, 38.1)))
        s.request("pla", "Black", 1, seq=1, immediate=True)
        FakeTimer.run_due()
        self.assertIsNotNone(self.results[-1][2]["inch_question"])
        s.use_inches(True)
        self.assertIsNone(s.cached("pla", "Black", 1))
        s.request("pla", "Black", 1, seq=2, immediate=True)
        FakeTimer.run_due()
        self.assertEqual(self.kinds(), ["quote/estimate", "quote/estimate"])
        sent = parse_multipart(self.t.calls[1]["body"], self.t.calls[1]["headers"]["Content-Type"])
        self.assertEqual(sent["scale_pct"]["bytes"], b"2540")
        view = self.results[-1][2]
        self.assertEqual(view["upload_id"], UPLOAD_SCALED)
        self.assertIsNone(view["inch_question"])
        self.assertEqual(s.scale_pct, core.INCH_SCALE_PCT)


if __name__ == "__main__":
    unittest.main()
