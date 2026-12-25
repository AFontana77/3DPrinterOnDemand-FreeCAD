"""Unit tests for podcore.core. Standard library only, no network.

Run from the freecad-addin folder:
    python -m unittest discover -s tests -v
"""

import ast
import email.parser
import email.policy
import io
import json
import os
import socket
import ssl
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ADDIN = os.path.normpath(os.path.join(HERE, "..", "pod_freecad"))
if ADDIN not in sys.path:
    sys.path.insert(0, ADDIN)

from podcore import core  # noqa: E402

UPLOAD_ID = "11111111-1111-4111-8111-111111111111"
TOKEN = "test_only_project_001"


# No test may reach the network. Any real urlopen fails loudly (a test that
# wants the real transport patches urlopen itself, inside this guard).
_NET_GUARD = None


def _no_network(*a, **k):
    raise AssertionError("a test tried to reach the network")


def setUpModule():
    global _NET_GUARD
    import urllib.request as _ur
    _NET_GUARD = mock.patch.object(_ur, "urlopen", side_effect=_no_network)
    _NET_GUARD.start()


def tearDownModule():
    _NET_GUARD.stop()


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


class FakeTransport:
    """Records every call and answers from a script. Never touches the network."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, method, url, body, headers, timeout):
        self.calls.append({"method": method, "url": url, "body": body, "headers": headers, "timeout": timeout})
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        status, headers_out, payload = a
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        return status, headers_out, raw


JSON = {"content-type": "application/json"}

INSTANT = {
    "ok": True,
    "mode": "instant",
    "upload_id": UPLOAD_ID,
    "file_name": "bracket.stl",
    "material": "pla",
    "color": "Black",
    "features": {"bbox_x_mm": 20, "bbox_y_mm": 20, "bbox_z_mm": 10},
    "dfm": {
        "flags": [{"id": "thin", "severity": "warn", "title": "Thin wall", "detail": "One wall is thin."}],
        "autoQuotable": True,
        "checksRun": 7,
        "estAvgWallMm": 3.1,
    },
    "price": {
        "grams": 5.2,
        "printHours": 0.4,
        "material": "pla",
        "quantity": 3,
        "perPartUsd": 4.5,
        "subtotalUsd": 13.5,
        "shippingUsd": 6,
        "totalUsd": 19.5,
        "tier": {"minQty": 1, "label": "1 to 9"},
        "tooLongToPrint": False,
        "freightQuoteRequired": False,
    },
}


def parse_multipart(body, content_type):
    msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
        b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + body
    )
    parts = {}
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        parts[name] = {
            "filename": part.get_filename(),
            "content_type": part.get_content_type(),
            "bytes": part.get_payload(decode=True),
        }
    return parts


class TestMultipart(unittest.TestCase):
    def test_fields_and_file_round_trip_byte_for_byte(self):
        stl = core.box_stl(20, 20, 10)
        tricky = stl + b"\r\n--not-the-boundary\r\n\x00\xff"
        body, ctype = core.encode_multipart(
            [("material", "pla"), ("color", "Black"), ("quantity", "3")],
            [("file", "bracket.stl", tricky, "model/stl")],
            boundary="BOUNDARY123",
        )
        self.assertEqual(ctype, "multipart/form-data; boundary=BOUNDARY123")
        self.assertTrue(body.startswith(b"--BOUNDARY123\r\n"))
        self.assertTrue(body.endswith(b"--BOUNDARY123--\r\n"))
        parts = parse_multipart(body, ctype)
        self.assertEqual(parts["material"]["bytes"], b"pla")
        self.assertEqual(parts["color"]["bytes"], b"Black")
        self.assertEqual(parts["quantity"]["bytes"], b"3")
        self.assertEqual(parts["file"]["filename"], "bracket.stl")
        self.assertEqual(parts["file"]["content_type"], "model/stl")
        self.assertEqual(parts["file"]["bytes"], tricky)

    def test_random_boundary_is_used_when_none_given(self):
        body, ctype = core.encode_multipart([("a", "1")], [])
        boundary = ctype.split("boundary=")[1]
        self.assertTrue(boundary.startswith("----3DPODFreeCAD"))
        self.assertIn(boundary.encode(), body)

    def test_boundary_inside_file_is_never_used(self):
        data = b"xx--CLASH--xx"
        body, ctype = core.encode_multipart([], [("file", "a.stl", data, "model/stl")], boundary="CLASH")
        self.assertNotIn("boundary=CLASH", ctype)
        self.assertEqual(parse_multipart(body, ctype)["file"]["bytes"], data)

    def test_safe_filename(self):
        self.assertEqual(core.safe_filename("Bracket v3"), "Bracket v3.stl")
        self.assertEqual(core.safe_filename("Bracket.STL"), "Bracket.stl")
        self.assertEqual(core.safe_filename("a/b\\c\"d.stl"), "c_d.stl")
        self.assertEqual(core.safe_filename("Fräs-Teil"), "Fr_s-Teil.stl")
        self.assertEqual(core.safe_filename(""), "part.stl")
        self.assertTrue(core.safe_filename("x" * 500).endswith(".stl"))
        self.assertLessEqual(len(core.safe_filename("x" * 500)), 124)


class TestEstimate(unittest.TestCase):
    def test_posts_the_right_request(self):
        t = FakeTransport((200, JSON, INSTANT))
        client = core.PodClient(transport=t)
        stl = core.box_stl(20, 20, 10)
        view = client.estimate(stl, "bracket", "PLA", 3, color="Black")
        call = t.calls[0]
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["url"], "https://3dprinterondemand.com/api/quote/estimate")
        self.assertEqual(call["timeout"], core.ESTIMATE_TIMEOUT_S)
        self.assertTrue(call["headers"]["User-Agent"].startswith("3DPOD-FreeCAD-AddIn/"))
        self.assertEqual(call["headers"]["Accept"], "application/json")
        parts = parse_multipart(call["body"], call["headers"]["Content-Type"])
        self.assertEqual(parts["material"]["bytes"], b"pla")  # lowercased id
        self.assertEqual(parts["quantity"]["bytes"], b"3")
        self.assertEqual(parts["file"]["filename"], "bracket.stl")
        self.assertEqual(parts["file"]["bytes"], stl)
        self.assertNotIn("email", parts)  # the add-in never sends personal data
        self.assertTrue(view["can_order"])
        self.assertEqual(view["price"]["each"], "$4.50")
        self.assertEqual(view["price"]["total"], "$19.50")
        self.assertEqual(view["price"]["shipping"], "$6.00")
        self.assertIsNone(view["inch_question"])  # 20 mm is not an inch suspect
        self.assertEqual(view["checks"]["run"], 7)
        self.assertEqual(view["checks"]["flags"][0]["title"], "Thin wall")
        self.assertEqual(view["size_mm"], [20, 20, 10])

    def test_merchandise_is_total_less_shipping(self):
        payload = json.loads(json.dumps(INSTANT))
        payload["price"].update(quantity=3, shippingUsd=6, totalUsd=22.5)
        view = core.PodClient(transport=FakeTransport((200, JSON, payload))).estimate(b"x" * 84, "a", "pla", 3)
        p = view["price"]
        self.assertEqual((p["each"], p["subtotal"], p["shipping"], p["total"]), ("$5.50", "$16.50", "$6.00", "$22.50"))
        self.assertTrue(p["each_even"])

    def test_fold_reads_the_amount_from_the_totals_and_rounds_like_the_site(self):
        # A four-part subtotal of 2101 cents requires rounding for display.
        f = core.fold_price({"quantity": 4, "perPartUsd": 4.5, "subtotalUsd": 18.0, "shippingUsd": 6, "totalUsd": 27.01})
        self.assertEqual(f, {"each_usd": 5.25, "subtotal_usd": 21.01, "even": False})
        f = core.fold_price({"quantity": 3, "perPartUsd": 4.5, "subtotalUsd": 13.5, "shippingUsd": 6, "totalUsd": 19.5})
        self.assertEqual(f, {"each_usd": 4.5, "subtotal_usd": 13.5, "even": True})

    def test_rounded_display_never_alters_total(self):
        for count in (1, 2, 3, 4, 10, 100):
            price = core.fold_price({"quantity": count, "shippingUsd": 3, "totalUsd": 16.01})
            self.assertEqual(price["subtotal_usd"], 13.01)
            self.assertEqual(price["even"], 1301 % count == 0)

    def test_rfq_answer_cannot_be_ordered(self):
        rfq = {"ok": True, "mode": "rfq", "reason": "print_time", "message": "This part needs a human quote.", "upload_id": UPLOAD_ID}
        view = core.PodClient(transport=FakeTransport((200, JSON, rfq))).estimate(b"x" * 84, "a", "petg", 1)
        self.assertEqual(view["mode"], "rfq")
        self.assertFalse(view["can_order"])
        self.assertEqual(view["message"], "This part needs a human quote.")

    def test_instant_without_upload_id_cannot_be_ordered(self):
        payload = dict(INSTANT, upload_id=None)
        view = core.PodClient(transport=FakeTransport((200, JSON, payload))).estimate(b"x" * 84, "a", "pla", 1)
        self.assertFalse(view["can_order"])

    def test_bad_inputs_never_reach_the_network(self):
        t = FakeTransport()
        c = core.PodClient(transport=t)
        for kwargs in (
            dict(material="abs", quantity=1),
            dict(material="pla", quantity=0),
            dict(material="pla", quantity=100_001),
            dict(material="pla", quantity="many"),
        ):
            with self.assertRaises(core.PodError) as cm:
                c.estimate(b"x" * 84, "a", **kwargs)
            self.assertEqual(cm.exception.kind, "bad_input")
        with self.assertRaises(core.PodError):
            c.estimate(b"", "a", "pla", 1)
        self.assertEqual(t.calls, [])


class TestSizeGuard(unittest.TestCase):
    def test_limit_is_4_5_mb_on_the_whole_body(self):
        self.assertEqual(core.MAX_BODY_BYTES, 4_500_000)
        core.check_body_size(4_500_000)
        with self.assertRaises(core.PodError) as cm:
            core.check_body_size(4_500_001)
        self.assertEqual(cm.exception.kind, "too_large")
        self.assertIn("4.5 MB", cm.exception.message)
        self.assertIn("Downloads", cm.exception.message)

    def test_big_file_is_refused_before_any_upload(self):
        t = FakeTransport()
        with self.assertRaises(core.PodError) as cm:
            core.PodClient(transport=t).estimate(b"\x00" * 4_499_900, "big", "pla", 1)
        self.assertEqual(cm.exception.kind, "too_large")
        self.assertEqual(t.calls, [], "a too-large body must never be sent")

    def test_file_just_under_the_limit_is_sent(self):
        t = FakeTransport((200, JSON, INSTANT))
        core.PodClient(transport=t).estimate(b"\x00" * 4_499_000, "ok", "pla", 1)
        self.assertLessEqual(len(t.calls[0]["body"]), core.MAX_BODY_BYTES)

    def test_server_413_reads_as_too_large(self):
        t = FakeTransport((413, {"content-type": "text/plain"}, b"Request Entity Too Large"))
        with self.assertRaises(core.PodError) as cm:
            core.PodClient(transport=t).estimate(b"x" * 84, "a", "pla", 1)
        self.assertEqual(cm.exception.kind, "too_large")


class TestOrder(unittest.TestCase):
    def test_order_url_exact(self):
        self.assertEqual(
            core.build_order_url(TOKEN),
            "https://3dprinterondemand.com/project/" + TOKEN + "?utm_source=freecad&utm_medium=addin&utm_campaign=freecad_v1",
        )

    def test_bad_tokens_refused(self):
        for bad in ("", None, "short", "../../admin", "abc def ghi", "a" * 201, "tok?x=1&y"):
            with self.assertRaises(core.PodError):
                core.build_order_url(bad)

    def test_create_project_body_and_url(self):
        t = FakeTransport((201, JSON, {"ok": True, "token": TOKEN, "created": True, "project": {}}))
        out = core.PodClient(transport=t).create_project(UPLOAD_ID, "pla", "Black", 3, "bracket")
        call = t.calls[0]
        self.assertEqual(call["url"], "https://3dprinterondemand.com/api/project")
        self.assertEqual(call["headers"]["Content-Type"], "application/json")
        self.assertEqual(call["timeout"], core.PROJECT_TIMEOUT_S)
        self.assertEqual(
            json.loads(call["body"]),
            {"parts": [{"upload_id": UPLOAD_ID, "material": "pla", "color": "Black", "quantity": 3, "display_name": "bracket"}]},
        )
        self.assertEqual(out["token"], TOKEN)
        self.assertTrue(out["url"].endswith("/project/" + TOKEN + "?utm_source=freecad&utm_medium=addin&utm_campaign=freecad_v1"))

    def test_project_needs_a_real_upload_id(self):
        t = FakeTransport()
        with self.assertRaises(core.PodError):
            core.PodClient(transport=t).create_project("not-a-uuid", "pla", "Black", 1)
        self.assertEqual(t.calls, [])

    def test_other_links_carry_utm(self):
        self.assertEqual(
            core.upload_page_url(),
            "https://3dprinterondemand.com/instant-quote?utm_source=freecad&utm_medium=addin&utm_campaign=freecad_v1&utm_content=upload_page",
        )
        self.assertIn("/quote?utm_source=freecad", core.quote_request_url())


class TestErrors(unittest.TestCase):
    def call(self, *answers):
        with self.assertRaises(core.PodError) as cm:
            core.PodClient(transport=FakeTransport(*answers)).estimate(b"x" * 84, "a", "pla", 1)
        return cm.exception

    def test_400_shows_the_server_message(self):
        e = self.call((400, JSON, {"ok": False, "error": "unknown color", "message": "We do not make PLA in that color."}))
        self.assertEqual((e.kind, e.status), ("rejected", 400))
        self.assertEqual(e.message, "We do not make PLA in that color.")

    def test_422_policy(self):
        e = self.call((422, JSON, {"ok": False, "error": "policy_rejection", "message": "This file does not meet our content policy."}))
        self.assertEqual(e.kind, "rejected")
        self.assertEqual(e.status, 422)

    def test_429_rate_limited(self):
        e = self.call((429, JSON, {"ok": False, "error": "rate_limited", "message": "Wait a few minutes."}))
        self.assertEqual(e.kind, "rate_limited")
        self.assertEqual(e.message, "Wait a few minutes.")

    def test_500_and_502(self):
        self.assertEqual(self.call((500, JSON, {"ok": False})).kind, "server")
        self.assertEqual(self.call((502, {"content-type": "text/plain"}, b"Bad Gateway")).kind, "server")

    def test_vercel_challenge_detected(self):
        self.assertEqual(self.call((403, {"content-type": "text/html"}, b"<html>checking</html>")).kind, "blocked")
        self.assertEqual(self.call((200, {"x-vercel-mitigated": "challenge", "content-type": "text/html"}, b"<html/>")).kind, "blocked")

    def test_non_json_200(self):
        self.assertEqual(self.call((200, {"content-type": "text/html"}, b"<html>hi</html>")).kind, "bad_response")

    def test_unknown_mode(self):
        self.assertEqual(self.call((200, JSON, {"ok": True, "mode": "surprise"})).kind, "bad_response")

    def test_transport_failure_passes_through(self):
        e = self.call(core.PodError("timeout", core.MSG_TIMEOUT))
        self.assertEqual(e.kind, "timeout")


class TestUrllibTransport(unittest.TestCase):
    """The real transport, with urlopen patched. Proves each failure maps to a plain message."""

    def run_with(self, side_effect):
        with mock.patch.object(core.urllib.request, "urlopen", side_effect=side_effect):
            return core.urllib_transport("POST", "https://example.invalid/x", b"{}", {}, 1.0)

    def test_timeout(self):
        for exc in (socket.timeout("timed out"), TimeoutError("timed out"), urllib.error.URLError(socket.timeout("timed out"))):
            with self.assertRaises(core.PodError) as cm:
                self.run_with(exc)
            self.assertEqual(cm.exception.kind, "timeout")
            self.assertEqual(cm.exception.message, core.MSG_TIMEOUT)

    def test_ssl(self):
        for exc in (ssl.SSLCertVerificationError("CERTIFICATE_VERIFY_FAILED"), urllib.error.URLError(ssl.SSLError("bad cert"))):
            with self.assertRaises(core.PodError) as cm:
                self.run_with(exc)
            self.assertEqual(cm.exception.kind, "ssl")

    def test_network(self):
        with self.assertRaises(core.PodError) as cm:
            self.run_with(urllib.error.URLError(socket.gaierror("no dns")))
        self.assertEqual(cm.exception.kind, "network")

    def test_http_error_becomes_a_status(self):
        err = urllib.error.HTTPError("https://x", 429, "Too Many", {"Content-Type": "application/json"}, io.BytesIO(b'{"ok":false}'))
        status, headers, body = self.run_with(err)
        self.assertEqual((status, headers["content-type"], body), (429, "application/json", b'{"ok":false}'))

    def test_verification_is_never_turned_off(self):
        ctx = core._ssl_context()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)


class TestUnits(unittest.TestCase):
    """Convert centimeter inputs to millimeters."""

    def test_cm_to_mm(self):
        self.assertEqual(core.cm_to_mm(2), 20.0)
        self.assertEqual(core.cm_to_mm(0.25), 2.5)

    def test_input_box_in_cm_becomes_mm(self):
        self.assertEqual(core.bbox_cm_to_mm((0, 0, 0), (2, 2, 1)), (20.0, 20.0, 10.0))
        self.assertEqual(core.bbox_cm_to_mm((-1, -1, 0.5), (1, 1, 1.5)), (20.0, 20.0, 10.0))

    def test_mm_export_matches_input_box(self):
        # The headline check the add-in runs after every export: a 20 x 20 x 10 mm
        # STL against the expected box in centimeters.
        stl_mm = core.stl_size_mm(core.box_stl(20, 20, 10))
        expected_mm = core.bbox_cm_to_mm((0, 0, 0), (2, 2, 1))
        self.assertEqual(core.check_export_scale(stl_mm, expected_mm)["status"], "ok")

    def test_loose_input_box_still_ok(self):
        self.assertEqual(core.check_export_scale((20, 20, 10), (20.6, 20.6, 10.3))["status"], "ok")

    def test_wrong_units_are_caught(self):
        expected_mm = core.bbox_cm_to_mm((0, 0, 0), (2, 2, 1))
        cases = {
            (2, 2, 1): "centimeters",
            (20 / 25.4, 20 / 25.4, 10 / 25.4): "inches",
            (200, 200, 100): "double scaled (x10)",
            (508, 508, 254): "inches read as mm (x25.4)",
        }
        for size, unit in cases.items():
            r = core.check_export_scale(size, expected_mm)
            self.assertEqual((r["status"], r["unit"]), ("units", unit), size)

    def test_other_gap_is_a_mismatch_not_a_units_error(self):
        self.assertEqual(core.check_export_scale((20, 20, 10), (40, 20, 10))["status"], "mismatch")
        self.assertEqual(core.check_export_scale((0, 0, 0), (20, 20, 10))["status"], "unknown")

    def test_stl_reader_binary_and_ascii(self):
        self.assertEqual(core.stl_size_mm(core.box_stl(42, 30, 12.5)), (42.0, 30.0, 12.5))
        ascii_stl = (
            b"solid t\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 10 0 0\nvertex 0 5 2\n"
            b"endloop\nendfacet\nendsolid t\n"
        )
        self.assertEqual(core.stl_size_mm(ascii_stl), (10.0, 5.0, 2.0))
        with self.assertRaises(core.PodError):
            core.stl_size_mm(b"solid empty\nendsolid empty\n")

    def test_box_stl_is_a_valid_binary_stl(self):
        data = core.box_stl(20, 20, 10)
        self.assertEqual(len(data), 84 + 50 * 12)


class TestDesktopHelpers(unittest.TestCase):
    def test_open_url_uses_webbrowser(self):
        seen = []
        self.assertTrue(core.open_url("https://x", opener=lambda u: seen.append(u) or True))
        self.assertEqual(seen, ["https://x"])

    def test_open_url_falls_back_on_mac(self):
        ran = []
        ok = core.open_url("https://x", opener=lambda u: False, platform="darwin", runner=lambda cmd, check: ran.append(cmd))
        self.assertTrue(ok)
        self.assertEqual(ran, [["open", "https://x"]])

    def test_save_to_downloads_never_overwrites(self):
        with tempfile.TemporaryDirectory() as home:
            os.makedirs(os.path.join(home, "Downloads"))
            src = os.path.join(home, "src.stl")
            with open(src, "wb") as f:
                f.write(b"abc")
            a = core.save_copy_to_downloads(src, "Bracket", home=home)
            b = core.save_copy_to_downloads(src, "Bracket", home=home)
            self.assertEqual(os.path.basename(a), "Bracket.stl")
            self.assertEqual(os.path.basename(b), "Bracket (2).stl")

    def test_downloads_missing_falls_back_to_home(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertEqual(core.downloads_dir(home), home)


class TestBoundaries(unittest.TestCase):
    """The core must stay host-free (no adsk, no FreeCAD, no Qt), and the copy must follow the brand rules."""

    def test_core_never_imports_a_host(self):
        for fn in os.listdir(os.path.join(ADDIN, "podcore")):
            if not fn.endswith(".py"):
                continue
            tree = ast.parse(read(os.path.join(ADDIN, "podcore", fn)))
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                for n in names:
                    self.assertFalse(n.split(".")[0] in ("adsk", "requests", "FreeCAD", "FreeCADGui", "PySide", "PySide2", "PySide6"), f"{fn} imports {n}")

    def test_no_em_or_en_dashes_anywhere_user_facing(self):
        root = os.path.normpath(os.path.join(HERE, ".."))
        checked = 0
        for d, dirs, fs in os.walk(root):
            dirs[:] = [x for x in dirs if x not in ("dist", "__pycache__", ".git")]
            for f in fs:
                if f.endswith((".py", ".html", ".md", ".xml", ".svg", ".txt", ".toml")):
                    p = os.path.join(d, f)
                    text = read(p)
                    checked += 1
                    self.assertNotIn(chr(0x2014), text, p)
                    self.assertNotIn(chr(0x2013), text, p)
        self.assertGreater(checked, 10)


if __name__ == "__main__":
    unittest.main()
