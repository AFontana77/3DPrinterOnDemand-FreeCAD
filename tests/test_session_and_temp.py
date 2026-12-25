"""Re-pricing without re-sending the file (debounce, cache, /api/quote/reorder)
and temp STL cleanup. Standard library only, no network.

The planted-bug target is TestDebounce.test_five_quick_changes_make_one_request:
remove the timer cancel in PriceSession.request and it must fail (5 requests).
"""

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ADDIN = os.path.normpath(os.path.join(HERE, "..", "pod_freecad"))
for p in (ADDIN, HERE):
    if p not in sys.path:
        sys.path.insert(0, p)

from podcore import core  # noqa: E402
from test_core import INSTANT, JSON, UPLOAD_ID, FakeTransport  # noqa: E402

UPLOAD_2 = "11111111-2222-4333-8444-555555555555"
UPLOAD_3 = "66666666-7777-4888-9999-aaaaaaaaaaaa"

_NET_GUARD = None


def setUpModule():
    global _NET_GUARD
    import urllib.request as _ur

    def _no_network(*a, **k):
        raise AssertionError("a test tried to reach the network")

    _NET_GUARD = mock.patch.object(_ur, "urlopen", side_effect=_no_network)
    _NET_GUARD.start()


def tearDownModule():
    _NET_GUARD.stop()


def reorder_answer(upload_id, quantity, material="pla", each=4.0):
    body = json.loads(json.dumps(INSTANT))
    body.update(upload_id=upload_id, material=material, priceChanged=False, priorPerPartUsd=4.5)
    body["price"].update(quantity=quantity, perPartUsd=each, subtotalUsd=each * quantity, totalUsd=each * quantity + 6)
    return (200, JSON, body)


class FakeTimer:
    """threading.Timer stand-in. Nothing runs until the test calls run_due()."""

    made = []

    def __init__(self, delay, fn, args=()):
        self.delay, self.fn, self.args = delay, fn, args
        self.cancelled = self.started = self.ran = False
        self.daemon = False
        FakeTimer.made.append(self)

    def start(self):
        self.started = True

    def cancel(self):
        self.cancelled = True

    @classmethod
    def run_due(cls):
        for t in list(cls.made):
            if t.started and not t.cancelled and not t.ran:
                t.ran = True
                t.fn(*t.args)


class SessionCase(unittest.TestCase):
    def setUp(self):
        FakeTimer.made = []
        self.results = []
        self.uploaded = []

    def session(self, *answers, timer=FakeTimer, delay=None):
        self.t = FakeTransport(*answers)
        return core.PriceSession(
            core.PodClient(transport=self.t),
            core.box_stl(20, 20, 10),
            "bracket",
            lambda seq, ok, data: self.results.append((seq, ok, data)),
            delay=delay,
            timer_factory=timer,
            on_uploaded=lambda: self.uploaded.append(True),
        )

    def kinds(self):
        """Which route each network call went to."""
        return [c["url"].rsplit("/api/", 1)[1] for c in self.t.calls]


class TestRepriceCall(unittest.TestCase):
    def test_reprice_sends_json_and_no_file(self):
        t = FakeTransport(reorder_answer(UPLOAD_2, 5))
        view = core.PodClient(transport=t).reprice(UPLOAD_ID, "PLA", "Black", 5)
        call = t.calls[0]
        self.assertEqual(call["url"], "https://3dprinterondemand.com/api/quote/reorder")
        self.assertEqual(call["headers"]["Content-Type"], "application/json")
        self.assertEqual(call["timeout"], core.REPRICE_TIMEOUT_S)
        self.assertEqual(json.loads(call["body"]), {"upload_id": UPLOAD_ID, "material": "pla", "color": "Black", "quantity": 5})
        self.assertLess(len(call["body"]), 200, "a re-price must not carry the file")
        self.assertEqual(view["upload_id"], UPLOAD_2)
        self.assertTrue(view["can_order"])
        self.assertEqual(view["price"]["each"], "$4.00")

    def test_reprice_bad_input_never_sent(self):
        t = FakeTransport()
        c = core.PodClient(transport=t)
        for args in (("nope", "pla", "Black", 1), (UPLOAD_ID, "abs", "Black", 1), (UPLOAD_ID, "pla", "Black", 0)):
            with self.assertRaises(core.PodError):
                c.reprice(*args)
        self.assertEqual(t.calls, [])


class TestDebounce(SessionCase):
    def test_first_price_is_immediate_and_sends_the_file_once(self):
        s = self.session((200, JSON, INSTANT))
        self.assertEqual(s.request("pla", "Black", 1, seq=1, immediate=True), "scheduled")
        self.assertEqual(FakeTimer.made[0].delay, 0)
        FakeTimer.run_due()
        self.assertEqual(self.kinds(), ["quote/estimate"])
        self.assertTrue(self.results[0][1])

    def test_five_quick_changes_make_one_request(self):
        s = self.session((200, JSON, INSTANT), reorder_answer(UPLOAD_2, 6))
        s.request("pla", "Black", 1, seq=1, immediate=True)
        FakeTimer.run_due()
        for i, q in enumerate((2, 3, 4, 5, 6), start=2):
            s.request("pla", "Black", q, seq=i)  # clicks faster than the debounce
        self.assertTrue(all(t.delay == core.REPRICE_DEBOUNCE_S for t in FakeTimer.made[1:]))
        FakeTimer.run_due()
        self.assertEqual(self.kinds(), ["quote/estimate", "quote/reorder"], "5 quick changes must be 1 request")
        self.assertEqual(json.loads(self.t.calls[1]["body"])["quantity"], 6, "the LAST choice is the one priced")
        self.assertEqual([r[0] for r in self.results], [1, 6])

    def test_debounce_is_about_700_ms(self):
        self.assertGreaterEqual(core.REPRICE_DEBOUNCE_S, 0.6)
        self.assertLessEqual(core.REPRICE_DEBOUNCE_S, 0.8)

    def test_real_timer_debounces(self):
        s = self.session((200, JSON, INSTANT), reorder_answer(UPLOAD_2, 9), timer=threading.Timer, delay=0.15)
        s.request("pla", "Black", 1, seq=1, immediate=True)
        deadline = time.time() + 5
        while not self.results and time.time() < deadline:
            time.sleep(0.01)
        for q in range(2, 10):
            s.request("pla", "Black", q, seq=q)
            time.sleep(0.01)
        while len(self.results) < 2 and time.time() < deadline:
            time.sleep(0.02)
        time.sleep(0.3)  # anything else that was going to fire has fired
        self.assertEqual(self.kinds(), ["quote/estimate", "quote/reorder"])
        self.assertEqual(self.results[-1][0], 9)


class TestCache(SessionCase):
    def test_going_back_to_an_earlier_choice_does_not_call_the_server(self):
        s = self.session((200, JSON, INSTANT), reorder_answer(UPLOAD_2, 4))
        s.request("pla", "Black", 1, seq=1, immediate=True)
        FakeTimer.run_due()
        s.request("pla", "Black", 4, seq=2)
        FakeTimer.run_due()
        self.assertEqual(s.request("pla", "Black", 1, seq=3), "cached")
        self.assertEqual(s.request("pla", "Black", 4, seq=4), "cached")
        self.assertEqual(len(self.t.calls), 2)
        self.assertEqual(self.results[2][2]["upload_id"], UPLOAD_ID, "the cached answer keeps its own upload_id")
        self.assertEqual(self.results[3][2]["upload_id"], UPLOAD_2)
        self.assertEqual(self.results[2][2]["asked"], {"material": "pla", "color": "Black", "quantity": 1})

    def test_cache_key_is_material_color_quantity(self):
        s = self.session(
            (200, JSON, INSTANT),
            reorder_answer(UPLOAD_2, 1, material="petg"),
            reorder_answer(UPLOAD_3, 1),
        )
        s.request("pla", "Black", 1, seq=1, immediate=True)
        FakeTimer.run_due()
        s.request("petg", "Black", 1, seq=2)
        FakeTimer.run_due()
        s.request("pla", "White", 1, seq=3)  # new color: a new answer
        FakeTimer.run_due()
        self.assertEqual(s.request("PLA", "Black", 1, seq=4), "cached")
        self.assertEqual(s.request("petg", "Black", 1, seq=5), "cached")
        self.assertEqual(self.kinds(), ["quote/estimate", "quote/reorder", "quote/reorder"])

    def test_a_cache_hit_cancels_the_waiting_request(self):
        s = self.session((200, JSON, INSTANT))
        s.request("pla", "Black", 1, seq=1, immediate=True)
        FakeTimer.run_due()
        s.request("pla", "Black", 7, seq=2)  # waiting...
        s.request("pla", "Black", 1, seq=3)  # ...user goes back before it fires
        FakeTimer.run_due()
        self.assertEqual(len(self.t.calls), 1, "the abandoned quantity 7 must not be priced")

    def test_errors_are_not_cached(self):
        s = self.session((429, JSON, {"ok": False, "message": "Wait."}), (200, JSON, INSTANT))
        s.request("pla", "Black", 1, seq=1, immediate=True)
        FakeTimer.run_due()
        self.assertFalse(self.results[0][1])
        s.request("pla", "Black", 1, seq=2, immediate=True)
        FakeTimer.run_due()
        self.assertTrue(self.results[1][1])
        self.assertEqual(self.kinds(), ["quote/estimate", "quote/estimate"])


class TestFallback(SessionCase):
    def test_stored_file_gone_sends_the_file_again(self):
        gone = (404, JSON, {"ok": False, "error": "not_found", "message": "That saved quote is gone. Get a fresh quote."})
        answer = json.loads(json.dumps(INSTANT))
        answer["upload_id"] = UPLOAD_3
        s = self.session((200, JSON, INSTANT), gone, (200, JSON, answer))
        s.request("pla", "Black", 1, seq=1, immediate=True)
        FakeTimer.run_due()
        s.request("pla", "Black", 2, seq=2)
        FakeTimer.run_due()
        self.assertEqual(self.kinds(), ["quote/estimate", "quote/reorder", "quote/estimate"])
        self.assertEqual(self.results[-1][2]["upload_id"], UPLOAD_3)

    def test_rate_limit_on_reprice_is_shown_not_retried(self):
        s = self.session((200, JSON, INSTANT), (429, JSON, {"ok": False, "message": "Wait a minute."}))
        s.request("pla", "Black", 1, seq=1, immediate=True)
        FakeTimer.run_due()
        s.request("pla", "Black", 2, seq=2)
        FakeTimer.run_due()
        self.assertEqual(self.kinds(), ["quote/estimate", "quote/reorder"])
        self.assertEqual(self.results[-1][2]["kind"], "rate_limited")

    def test_no_instant_base_means_the_next_change_uploads(self):
        rfq = {"ok": True, "mode": "rfq", "reason": "dfm_block", "message": "A person checks it.", "upload_id": UPLOAD_ID}
        s = self.session((200, JSON, rfq), (200, JSON, INSTANT))
        s.request("pla", "Black", 1, seq=1, immediate=True)
        FakeTimer.run_due()
        s.request("petg", "Black", 1, seq=2)
        FakeTimer.run_due()
        self.assertEqual(self.kinds(), ["quote/estimate", "quote/estimate"])

    def test_on_uploaded_once_after_success_or_failure(self):
        s = self.session(core.PodError("timeout", core.MSG_TIMEOUT), (200, JSON, INSTANT))
        s.request("pla", "Black", 1, seq=1, immediate=True)
        FakeTimer.run_due()
        self.assertEqual(self.uploaded, [True], "called after a failed upload too")
        s.request("pla", "Black", 1, seq=2, immediate=True)
        FakeTimer.run_due()
        self.assertEqual(self.uploaded, [True], "called once only")


class TestTempFiles(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="pod_temp_test_")
        self.base = self._tmp.name
        self.addCleanup(self._tmp.cleanup)

    def write(self, path, data=b"solid x\nendsolid x\n"):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def test_exports_go_to_one_known_folder(self):
        a = core.new_export_path("Bracket", base=self.base)
        b = core.new_export_path("Bracket", base=self.base)
        self.assertNotEqual(a, b)
        self.assertEqual(os.path.dirname(a), os.path.join(self.base, core.EXPORT_DIR_NAME))
        self.assertTrue(a.endswith("-Bracket.stl"))

    def test_remove_export_deletes_ours(self):
        p = self.write(core.new_export_path("x", base=self.base))
        self.assertTrue(core.remove_export(p, base=self.base))
        self.assertFalse(os.path.exists(p))
        self.assertFalse(core.remove_export(p, base=self.base), "already gone is not an error")
        self.assertFalse(core.remove_export(None, base=self.base))

    def test_remove_export_never_touches_the_downloads_copy(self):
        home = os.path.join(self.base, "home")
        os.makedirs(os.path.join(home, "Downloads"))
        kept = core.save_bytes_to_downloads(b"part", "Bracket", home=home)
        self.assertFalse(core.remove_export(kept, base=self.base))
        self.assertTrue(os.path.exists(kept))
        other = self.write(os.path.join(self.base, "elsewhere", "x.stl"))
        self.assertFalse(core.remove_export(other, base=self.base))
        self.assertTrue(os.path.exists(other))

    def test_startup_cleanup(self):
        d = core.export_dir(self.base)
        left = [self.write(os.path.join(d, f"{i}-old.stl")) for i in range(3)]
        legacy = self.write(os.path.join(self.base, "3dpod_abc123", "part.stl"))
        mixed = self.write(os.path.join(self.base, "3dpod_keepme", "part.stl"))
        note = self.write(os.path.join(self.base, "3dpod_keepme", "notes.txt"), b"not ours to delete")
        stranger = self.write(os.path.join(self.base, "someone-else", "part.stl"))
        home = os.path.join(self.base, "home")
        os.makedirs(os.path.join(home, "Downloads"))
        kept = core.save_bytes_to_downloads(b"part", "Bracket", home=home)

        self.assertEqual(core.cleanup_exports(base=self.base), 4)
        for p in left + [legacy]:
            self.assertFalse(os.path.exists(p), p)
        self.assertFalse(os.path.exists(os.path.dirname(legacy)))
        for p in (mixed, note, stranger, kept):
            self.assertTrue(os.path.exists(p), p)
        self.assertEqual(core.cleanup_exports(base=self.base), 0)

    def test_save_bytes_to_downloads_never_overwrites(self):
        home = os.path.join(self.base, "home")
        os.makedirs(os.path.join(home, "Downloads"))
        a = core.save_bytes_to_downloads(b"one", "Bracket", home=home)
        b = core.save_bytes_to_downloads(b"two", "Bracket", home=home)
        self.assertEqual([os.path.basename(a), os.path.basename(b)], ["Bracket.stl", "Bracket (2).stl"])
        with open(a, "rb") as f:
            self.assertEqual(f.read(), b"one")


if __name__ == "__main__":
    unittest.main()
