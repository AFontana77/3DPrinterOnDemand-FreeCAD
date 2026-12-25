"""The task panel, end to end, against a fake FreeCAD and a fake server.
No network, no FreeCAD."""

import json
import os
import threading
import time
import unittest
from unittest import mock

import harness
from harness import controller, core, fc, fake_freecad, mesh_export

ORDER_UTM = "utm_source=freecad&utm_medium=addin&utm_campaign=freecad_v1"


def setUpModule():
    harness.block_network()


def tearDownModule():
    harness.unblock_network()


class Opening(harness.AddinTest):
    def test_command_opens_the_task_panel(self):
        self.model([self.box()])
        commands = harness.commands
        commands.register()
        cmd = fc.Gui.commands["POD_GetPrintPrice"]
        self.assertTrue(cmd.IsActive())
        res = cmd.GetResources()
        self.assertEqual(res["MenuText"], "Get a print price")
        self.assertTrue(os.path.exists(res["Pixmap"]), res["Pixmap"])
        cmd.Activated()
        dialog = fc.Gui.Control.dialog
        self.assertIsNotNone(dialog)
        self.panel = dialog
        self.assertEqual(dialog.form.title, "3D Printer on Demand")
        self.assertTrue(dialog.timer.active)
        self.assertEqual(dialog.timer.interval, 200)
        self.assertEqual(dialog.getStandardButtons(), fake_freecad.QDialogButtonBox.Close)

    def test_command_is_off_without_a_document(self):
        harness.commands.register()
        self.assertFalse(fc.Gui.commands["POD_GetPrintPrice"].IsActive())

    def test_closing_the_panel_stops_the_timer_and_drops_the_part(self):
        self.model([self.box()])
        p = self.open_panel()
        p.get_button.click()
        self.wait_status("priced")
        p.reject()
        self.assertFalse(p.timer.active)
        self.assertGreaterEqual(fc.Gui.Control.closed, 1)
        self.assertIsNone(controller.state["part"])
        self.assertEqual(self.exports(), [])

    def test_register_removes_leftover_exports_but_nothing_else(self):
        d = core.export_dir()
        left = os.path.join(d, "abc123-old.stl")
        keep = os.path.join(d, "notes.txt")
        for p in (left, keep):
            with open(p, "wb") as f:
                f.write(b"x")
        harness.commands.register()
        self.assertFalse(os.path.exists(left))
        self.assertTrue(os.path.exists(keep))


class PriceAndOrder(harness.AddinTest):
    def test_empty_panel_says_what_to_do(self):
        self.model([])
        self.open_panel()
        text = self.screen()
        self.assertIn("Pick a solid part, or open a model that has one.", text)
        self.assertIn("Get a print price", self.visible_buttons())
        self.assertIn("Made in the USA.", text)
        self.assertIn("Requesting a price sends the STL, options and software versions to 3dprinterondemand.com. Changes may resend it. No charge.", text)

    def test_no_document_open(self):
        self.open_panel()
        self.panel.get_button.click()
        self.assertEqual(controller.state["status"], "error")
        self.assertIn("Nothing to price", controller.state["message"])
        self.assertEqual(self.server.calls, [])

    def test_a_sketch_is_not_a_part(self):
        sketch = fake_freecad.Obj("Sketch", fake_freecad.Shape(5, 5, 0, solid=False))
        self.model([sketch], select=[sketch])
        self.open_panel()
        self.panel.get_button.click()
        self.assertIn("no solid", controller.state["message"])
        self.assertEqual(self.server.calls, [])
        self.assertEqual(self.exports(), [])

    def test_private_object_name_stays_local(self):
        item = self.box()
        marker = "SensitiveFixture99"
        item.Label = marker
        self.model([item], select=[item])
        self.open_panel()
        self.assertEqual(self.server.calls, [])
        self.panel.get_button.click()
        self.wait_status("priced")
        self.panel.order_button.click()
        self.wait_status("ordered")
        self.assertEqual(len(self.server.calls), 2)
        for request in self.server.calls:
            self.assertNotIn(marker.encode(), request["body"])

    def test_whole_model_prices_then_order_opens_the_order_page(self):
        self.model([self.box()])  # nothing selected: the whole model
        self.open_panel()
        self.assertIn("Nothing selected. We will price the whole model (1 visible solid).", self.screen())
        self.panel.get_button.click()
        self.assertEqual(controller.state["busy"], "price")
        self.assertIn("Getting your price...", self.screen())
        self.assertFalse(self.panel.get_button.isEnabled())
        self.wait_status("priced")

        call = self.server.calls[0]
        self.assertEqual(call["path"], "/api/quote/estimate")
        self.assertIn(b'name="material"\r\n\r\npla', call["body"])
        self.assertIn(b'name="color"\r\n\r\nBlack', call["body"])
        self.assertIn(b'filename="part.stl"', call["body"])
        self.assertTrue(call["headers"]["User-Agent"].startswith("3DPOD-FreeCAD-AddIn/1.0.0 (FreeCAD 1.0.2;"), call["headers"]["User-Agent"])

        text = self.screen()
        for want in ("Part: Model", "Size: 20 x 20 x 10 mm", "Price each: $3.00", "Parts x 1: $3.00", "Shipping: $5.25", "Total: $8.25", "Passed all 7 checks."):
            self.assertIn(want, text)
        self.assertNotIn(b"Model.stl", call["body"])
        self.assertTrue(self.panel.order_button.isVisible() and self.panel.order_button.isEnabled())

        self.panel.order_button.click()
        self.wait_status("ordered")
        self.assertEqual(self.server.paths(), ["/api/quote/estimate", "/api/project"])
        body = json.loads(self.server.calls[1]["body"])
        self.assertEqual(body, {"parts": [{"upload_id": harness.UPLOAD_ID, "material": "pla", "color": "Black", "quantity": 1, "display_name": "Part"}]})
        url = f"https://3dprinterondemand.com/project/{harness.TOKEN}?{ORDER_UTM}"
        self.assertEqual(self.opened, [url])
        self.assertIn("Your order page is open in your web browser.", self.screen())
        self.assertIn("Open it again", self.visible_buttons())
        self.panel.again_button.click()
        self.assertEqual(self.opened, [url, url])

    def test_picking_one_body_prices_only_that_body(self):
        small = self.box("Small", (10, 10, 5))
        big = self.box("Big", (40, 30, 20))
        self.model([small, big], select=[small])
        self.open_panel()
        self.assertIn("Selected: Small", self.screen())
        self.panel.get_button.click()
        self.wait_status("priced")
        self.assertIn("Size: 10 x 10 x 5 mm", self.screen())
        self.assertIn(b'filename="part.stl"', self.server.calls[0]["body"])
        self.assertEqual(len(fc.Fake.calls), 1)

    def test_whole_model_joins_visible_solids_and_skips_hidden_and_used_ones(self):
        a = self.box("A", (20, 20, 10))
        b = fake_freecad.Obj("B", fake_freecad.Shape(20, 20, 10, placement=fake_freecad.Placement(fake_freecad.Vector(30, 0, 0))))
        hidden = self.box("Hidden", (500, 500, 500), visible=False)
        cut = self.box("Cut", (20, 20, 10))
        used = self.box("Used", (900, 900, 900), in_list=[cut])
        self.model([a, b, hidden, cut, used])
        self.open_panel()
        self.assertIn("(3 visible solids)", self.screen())
        self.panel.get_button.click()
        self.wait_status("priced")
        self.assertIn("Size: 50 x 20 x 10 mm", self.screen())  # A, B 30 mm along, and Cut on top of A
        self.assertEqual(len(fc.Fake.calls), 3)

    def test_a_part_inside_a_group_keeps_its_global_position(self):
        inside = self.box("Inside", (10, 10, 10), global_base=(100, 0, 0))
        other = self.box("Other", (10, 10, 10))
        self.model([inside, other], select=[inside, other])
        self.open_panel()
        self.panel.get_button.click()
        self.wait_status("priced")
        self.assertIn("Size: 110 x 10 x 10 mm", self.screen())

    def test_use_inches_sends_the_file_again_at_2540(self):
        self.server.small = True
        self.model([self.box()])
        self.open_panel()
        self.panel.get_button.click()
        self.wait_status("priced")
        text = self.screen()
        self.assertIn("Was this part made in inches?", text)
        self.assertIn("In inches it is 192.3 x 206 x 38.1 mm", text)
        self.panel.inch_yes.click()
        self.wait_status("priced")
        self.assertEqual(self.server.paths(), ["/api/quote/estimate", "/api/quote/estimate"])
        self.assertIn(b'name="scale_pct"\r\n\r\n2540', self.server.calls[1]["body"])
        self.assertNotIn("Was this part made in inches?", self.screen())

    def test_keep_this_size_stops_asking(self):
        self.server.small = True
        self.model([self.box()])
        self.open_panel()
        self.panel.get_button.click()
        self.wait_status("priced")
        self.panel.inch_keep.click()
        self.assertNotIn("Was this part made in inches?", self.screen())
        self.assertEqual(self.server.paths(), ["/api/quote/estimate"])

    def test_every_instant_material_prices(self):
        self.model([self.box()])
        p = self.open_panel()
        p.get_button.click()
        self.wait_status("priced")
        self.assertEqual([t for t, _ in p.material_box.items], ["PLA", "PETG", "PETG-CF", "OPM", "Other material"])
        for text, mid, color in (("PETG-CF", "petg-cf", "Black"), ("OPM", "opm", "Yellow")):
            p.material_box.pick(text)
            if color != "Black":
                p.color_box.pick(color)
            self.wait_status("priced")
            req = json.loads(self.server.calls[-1]["body"])
            self.assertEqual((req["material"], req["color"]), (mid, color))

    def test_changes_are_debounced_cached_and_never_resend_the_file(self):
        self.model([self.box()])
        p = self.open_panel()
        p.get_button.click()
        self.wait_status("priced")
        for q in (2, 3, 4, 5, 10):
            p.qty_box.setValue(q)  # five quick clicks
        self.assertEqual(controller.state["busy"], "price")
        self.wait_status("priced")
        self.assertEqual(self.server.paths(), ["/api/quote/estimate", "/api/quote/reorder"])
        req = json.loads(self.server.calls[1]["body"])
        self.assertEqual(req, {"upload_id": harness.UPLOAD_ID, "material": "pla", "color": "Black", "quantity": 10})
        self.assertIn("Parts x 10: $30.00", self.screen())
        self.assertIn("Price each: $3.00", self.screen())

        p.material_box.pick("PETG")
        self.wait_status("priced")
        self.assertIn("Price each: $4.00", self.screen())
        n = len(self.server.calls)
        p.material_box.pick("PLA")  # back to an earlier choice: from the cache
        self.wait_status("priced")
        self.assertEqual(len(self.server.calls), n)
        self.assertIn("Price each: $3.00", self.screen())
        self.assertNotIn(b"model/stl", b"".join(c["body"] for c in self.server.calls[1:]))

    def test_order_waits_for_the_new_price(self):
        self.model([self.box()])
        p = self.open_panel()
        p.get_button.click()
        self.wait_status("priced")
        with mock.patch.object(core, "REPRICE_DEBOUNCE_S", 5.0):
            controller.state["session"].delay = 5.0
            p.qty_box.setValue(7)
            self.assertEqual(controller.state["busy"], "price")
            controller.order(p.settings)
        self.assertEqual(controller.state["message"], "Wait for the new price, then order.")
        self.assertEqual(self.server.paths(), ["/api/quote/estimate"])
        controller.state["session"].cancel()

    def test_color_list_follows_the_material(self):
        self.model([self.box()])
        p = self.open_panel()
        self.assertEqual(p.color_box.currentText(), "Black")
        p.material_box.pick("PETG")
        self.assertEqual([p.color_box.itemText(i) for i in range(p.color_box.count())], core_colors("petg"))
        p.color_box.pick("Natural")
        p.get_button.click()
        self.wait_status("priced")
        self.assertIn(b'name="color"\r\n\r\nNatural', self.server.calls[0]["body"])
        with self.assertRaises(ValueError):
            p.settings.material = "pla"
            p.settings.set_color("Natural")  # not a PLA color

    def test_other_material_goes_to_a_person(self):
        self.model([self.box()])
        p = self.open_panel()
        p.material_box.pick("Other material")
        self.assertEqual(controller.state["status"], "other")
        self.assertEqual(self.server.calls, [])
        self.assertEqual(self.exports(), [])
        self.assertIn("Other materials are quoted by a person.", self.screen())
        self.assertNotIn("Get a print price", self.visible_buttons())
        p.quote_button.click()
        self.assertEqual(self.opened, [f"https://3dprinterondemand.com/quote?{ORDER_UTM}&utm_content=other_material"])

    def test_switching_to_other_after_a_price_hides_the_order_button(self):
        self.model([self.box()])
        p = self.open_panel()
        p.get_button.click()
        self.wait_status("priced")
        p.material_box.pick("Other material")
        self.assertNotIn("Order this part", self.visible_buttons())
        p.material_box.pick("PLA")  # cached, comes straight back
        self.wait_status("priced")
        self.assertEqual(self.server.paths(), ["/api/quote/estimate"])
        self.assertIn("Order this part", self.visible_buttons())

    def test_server_error_reaches_the_panel(self):
        self.server.fail["/api/quote/estimate"] = (500, {"ok": False})
        self.model([self.box()])
        p = self.open_panel()
        p.get_button.click()
        self.wait_status("error")
        self.assertIn("Something went wrong on our side.", self.screen())
        self.assertIn("Open the upload page", self.visible_buttons())
        p.upload_button.click()
        self.assertEqual(self.opened, [f"https://3dprinterondemand.com/instant-quote?{ORDER_UTM}&utm_content=upload_page"])
        self.assertEqual(self.exports(), [])

    def test_rejected_part_shows_the_server_message(self):
        self.server.fail["/api/quote/estimate"] = (422, {"ok": False, "message": "This part is too big for our printers."})
        self.model([self.box()])
        self.open_panel().get_button.click()
        self.wait_status("error")
        self.assertIn("This part is too big for our printers.", self.screen())

    def test_project_error_keeps_the_price(self):
        self.server.fail["/api/project"] = (500, {"ok": False})
        self.model([self.box()])
        p = self.open_panel()
        p.get_button.click()
        self.wait_status("priced")
        p.order_button.click()
        self.wait(lambda: controller.state["busy"] is None and controller.state["message"])
        self.assertEqual(controller.state["status"], "priced")
        self.assertIn("Something went wrong on our side.", self.screen())
        self.assertEqual(self.opened, [])

    def test_flags_are_listed(self):
        flags = [{"severity": "warning", "title": "Thin wall", "detail": "One wall is 0.6 mm."}]
        orig = harness.estimate_json
        with mock.patch.object(harness, "estimate_json", lambda **kw: orig(**dict(kw, flags=flags))):
            self.model([self.box()])
            self.open_panel().get_button.click()
            self.wait_status("priced")
        text = self.screen()
        self.assertIn("Thin wall", text)
        self.assertIn("One wall is 0.6 mm.", text)
        self.assertNotIn("Passed all", text)

    def test_over_4_5_mb_saves_a_copy_and_offers_the_upload_page(self):
        with mock.patch.object(core, "MAX_BODY_BYTES", 500):
            self.model([self.box()])
            p = self.open_panel()
            p.get_button.click()
            self.wait_status("too_large")
            self.assertEqual(self.server.calls, [])  # nothing was sent
            st = controller.state
            self.assertIn("The add-in can send up to 4.5 MB.", st["message"])
            self.assertTrue(st["saved_to"].endswith("Model.stl"))
            with open(st["saved_to"], "rb") as f:
                self.assertEqual(core.stl_size_mm(f.read()), (20.0, 20.0, 10.0))
            self.assertIn("Saved to:", self.screen())
            self.assertIn("Open the upload page", self.visible_buttons())
            self.assertNotIn("Order this part", self.visible_buttons())
            p.qty_box.setValue(3)  # a new quantity can not make the file smaller
            time.sleep(0.1)
            p.timer.fire()
            self.assertEqual(controller.state["status"], "too_large")
            self.assertEqual(len(os.listdir(os.path.join(self.home, "Downloads"))), 1)
            self.assertEqual(self.server.calls, [])
            self.assertEqual(self.exports(), [])

    def test_stale_answers_are_ignored(self):
        self.model([self.box()])
        controller.state["seq"] = 5
        controller._on_price(4, True, {"can_order": True})
        controller.tick()
        self.assertIsNone(controller.state["quote"])

    def test_network_never_runs_on_the_main_thread(self):
        main = threading.current_thread()
        seen = []
        real = self.server.__call__

        def spy(*a):
            seen.append(threading.current_thread())
            return real(*a)

        with mock.patch.object(core, "urllib_transport", spy):
            self.model([self.box()])
            p = self.open_panel()
            p.get_button.click()
            self.wait_status("priced")
            p.order_button.click()
            self.wait_status("ordered")
        self.assertEqual(len(seen), 2)
        self.assertTrue(all(t is not main for t in seen))

    def test_the_gui_is_redrawn_when_an_answer_comes_back(self):
        self.model([self.box()])
        p = self.open_panel()
        p.get_button.click()
        self.assertNotIn("Total:", self.screen())
        self.wait_status("priced")
        self.assertIn("Total: $8.25", self.screen())  # the timer drew it, nobody called refresh


def core_colors(mid):
    return next(m["colors"] for m in core.INSTANT_MATERIALS if m["id"] == mid)


if __name__ == "__main__":
    unittest.main()
