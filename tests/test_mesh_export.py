"""Units, the STL writer, the size check against the shape's own bounding box,
and temp file cleanup. Fake FreeCAD, fake server, no network."""

import os
import struct
import unittest
from unittest import mock

import harness
from harness import controller, core, fc, fake_freecad, mesh_export

# FreeCAD's internal length unit is the millimeter. Whatever the user's unit
# schema shows (mm, in, cm), a 1 inch cube is a 25.4 mm shape.
INCH = 25.4


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def setUpModule():
    harness.block_network()


def tearDownModule():
    harness.unblock_network()


class Sizes(harness.AddinTest):
    def test_one_inch_cube_reads_25_4_mm(self):
        self.model([self.box("Cube", (INCH, INCH, INCH))])
        self.open_panel().get_button.click()
        self.wait_status("priced")
        self.assertIn("Size: 25.4 x 25.4 x 25.4 mm", self.screen())
        self.assertIn("FreeCAD keeps every length in millimeters", self.screen())

    def test_two_by_two_by_one_cm_box_reads_20_20_10(self):
        self.model([self.box("Box", (20, 20, 10))])
        self.open_panel().get_button.click()
        self.wait_status("priced")
        self.assertIn("Size: 20 x 20 x 10 mm", self.screen())

    def test_mesh_is_asked_for_in_mm_with_fine_deflection(self):
        self.model([self.box()])
        self.open_panel().get_button.click()
        self.wait_status("priced")
        kw = fc.Fake.calls[0]
        self.assertEqual(kw["LinearDeflection"], 0.05)
        self.assertEqual(kw["AngularDeflection"], 0.3)
        self.assertIs(kw["Relative"], False)

    def test_too_long_part_gets_a_hint(self):
        self.model([self.box("Long", (300, 20, 10))])
        self.open_panel().get_button.click()
        self.wait_status("priced")
        self.assertIn("Our largest print is 256 mm", self.screen())

    def test_tiny_part_gets_a_hint(self):
        self.model([self.box("Tiny", (0.5, 0.4, 0.2))])
        self.open_panel().get_button.click()
        self.wait_status("priced")
        self.assertIn("under 1 mm", self.screen())


class WrongUnitIsNeverSent(harness.AddinTest):
    def run_with_scale(self, scale):
        fc.Fake.scale = scale
        self.model([self.box()])
        self.open_panel().get_button.click()
        # The unit guard answers at once, with no worker.
        self.assertEqual(controller.state["status"], "error")
        self.assertEqual(self.server.calls, [])
        self.assertEqual(self.exports(), [])  # the temp file is gone
        return controller.state["message"]

    def test_file_in_cm(self):
        self.assertIn("centimeters", self.run_with_scale(0.1))

    def test_file_in_inches(self):
        self.assertIn("inches", self.run_with_scale(1 / INCH))

    def test_file_in_meters(self):
        self.assertIn("meters", self.run_with_scale(0.001))

    def test_file_10_times_too_big(self):
        self.assertIn("x10", self.run_with_scale(10.0))

    def test_the_message_is_plain_and_has_no_dashes(self):
        msg = self.run_with_scale(0.1)
        self.assertIn("Nothing was sent.", msg)
        self.assertNotIn(chr(0x2014), msg)

    def test_a_small_gap_does_not_block(self):
        # A curved part's box is a little looser than its mesh. Not a units slip.
        fc.Fake.scale = 0.99
        self.model([self.box()])
        self.open_panel().get_button.click()
        self.wait_status("priced")
        self.assertEqual(len(self.server.calls), 1)


class Writer(harness.AddinTest):
    def test_binary_stl_layout_and_normals(self):
        sh = fake_freecad.Shape(20, 10, 5)
        mesh = fc.MeshPart.meshFromShape(Shape=sh, LinearDeflection=0.1)
        path = os.path.join(self.tmp, "t.stl")
        n = mesh_export.write_stl([mesh], path)
        self.assertEqual(n, 12)
        data = read_bytes(path)
        self.assertEqual(len(data), 84 + 50 * 12)
        self.assertTrue(data.startswith(b"3DPOD FreeCAD add-in export, mm"))
        self.assertEqual(struct.unpack("<I", data[80:84])[0], 12)
        self.assertEqual(core.stl_size_mm(data), (20.0, 10.0, 5.0))
        # Every normal is a unit vector along an axis for a box.
        for i in range(12):
            nx, ny, nz = struct.unpack("<3f", data[84 + 50 * i: 84 + 50 * i + 12])
            self.assertAlmostEqual(abs(nx) + abs(ny) + abs(nz), 1.0, places=5)

    def test_a_box_normals_point_outward(self):
        sh = fake_freecad.Shape(20, 10, 5)
        mesh = fc.MeshPart.meshFromShape(Shape=sh, LinearDeflection=0.1)
        path = os.path.join(self.tmp, "t.stl")
        mesh_export.write_stl([mesh], path)
        data = read_bytes(path)
        # The fake box winding is outward; the writer must keep it.
        for i in range(12):
            off = 84 + 50 * i
            n = struct.unpack("<3f", data[off: off + 12])
            a = struct.unpack("<3f", data[off + 12: off + 24])
            centre = (10.0, 5.0, 2.5)
            out = sum(n[k] * (a[k] - centre[k]) for k in range(3))
            self.assertGreater(out, 0, f"facet {i} points inward")

    def test_an_empty_mesh_is_an_error_not_a_file(self):
        empty = fake_freecad.FakeMesh([], [])
        with self.assertRaises(mesh_export.ExportError):
            mesh_export.write_stl([empty], os.path.join(self.tmp, "e.stl"))

    def test_two_meshes_become_one_file(self):
        meshes = [fc.MeshPart.meshFromShape(Shape=fake_freecad.Shape(*d), LinearDeflection=0.1) for d in ((10, 10, 10), (5, 5, 5))]
        path = os.path.join(self.tmp, "two.stl")
        self.assertEqual(mesh_export.write_stl(meshes, path), 24)

    def test_our_writer_breaking_falls_back_to_mesh_write(self):
        self.model([self.box()])
        logged = []
        path = os.path.join(self.tmp, "fb.stl")
        with mock.patch.object(mesh_export, "write_stl", side_effect=RuntimeError("API changed")):
            info = mesh_export.export(fc.MeshPart, [self.box()], path, log=logged.append)
        self.assertEqual(info["triangles"], None)
        self.assertEqual(read_bytes(path), b"fallback")
        self.assertTrue(any("own STL writer failed" in m for m in logged))

    def test_expected_size_uses_the_union_of_the_boxes(self):
        a = fake_freecad.Shape(10, 10, 10)
        b = fake_freecad.Shape(10, 10, 10, placement=fake_freecad.Placement(fake_freecad.Vector(0, 20, 5)))
        self.assertEqual(mesh_export.expected_size_mm([a, b]), (10.0, 30.0, 15.0))
        self.assertIsNone(mesh_export.expected_size_mm([]))


class Visibility(harness.AddinTest):
    def test_only_visible_unused_solids(self):
        a = self.box("A")
        hidden = self.box("H", visible=False)
        used = self.box("U", in_list=[a])
        sketch = fake_freecad.Obj("S", fake_freecad.Shape(1, 1, 0, solid=False))
        group = fake_freecad.Obj("G")  # an App::Part has no Shape
        doc = fake_freecad.Doc("D", [a, hidden, used, sketch, group])
        picked = mesh_export.visible_solid_objects(doc)
        self.assertEqual([o.Label for o in picked], ["A", "S"])  # the sketch is dropped later, by printable()
        self.assertEqual([o.Label for o, _ in mesh_export.printable(picked)], ["A"])

    def test_null_shape_is_skipped(self):
        dead = fake_freecad.Obj("Dead", fake_freecad.Shape(null=True))
        self.assertEqual(mesh_export.printable([dead]), [])


class TempFiles(harness.AddinTest):
    def test_temp_stl_deleted_after_a_good_upload(self):
        self.model([self.box()])
        self.open_panel().get_button.click()
        self.wait_status("priced")
        self.assertEqual(self.exports(), [])
        self.assertIsNotNone(controller.state["stl_path"])
        self.assertFalse(os.path.exists(controller.state["stl_path"]))

    def test_temp_stl_deleted_after_a_failed_upload(self):
        self.server.fail["/api/quote/estimate"] = (500, {"ok": False})
        self.model([self.box()])
        self.open_panel().get_button.click()
        self.wait_status("error")
        self.assertEqual(self.exports(), [])

    def test_temp_stl_lives_in_our_own_folder_while_it_uploads(self):
        seen = []
        real = self.server.__call__

        def slow(*a):
            seen.append(sorted(os.listdir(os.path.join(self.tmp, "3dpod-freecad-exports"))))
            return real(*a)

        with mock.patch.object(core, "urllib_transport", slow):
            self.model([self.box()])
            self.open_panel().get_button.click()
            self.wait_status("priced")
        self.assertEqual(len(seen[0]), 1)
        self.assertTrue(seen[0][0].endswith("-part.stl"))

    def test_new_part_deletes_the_old_temp_file(self):
        self.model([self.box()])
        p = self.open_panel()
        with mock.patch.object(core.PriceSession, "request", lambda *a, **k: "scheduled"):
            p.get_button.click()
            first = controller.state["stl_path"]
            self.assertTrue(os.path.exists(first))
            controller.get_price(p.settings)  # the button is off while busy; a script can still ask
            second = controller.state["stl_path"]
        self.assertFalse(os.path.exists(first))
        self.assertTrue(os.path.exists(second))
        controller.reset()
        self.assertFalse(os.path.exists(second))

    def test_closing_the_panel_deletes_the_current_temp_file(self):
        self.model([self.box()])
        p = self.open_panel()
        with mock.patch.object(core.PriceSession, "request", lambda *a, **k: "scheduled"):
            p.get_button.click()
        path = controller.state["stl_path"]
        self.assertTrue(os.path.exists(path))
        p.reject()
        self.assertFalse(os.path.exists(path))

    def test_downloads_copy_is_kept(self):
        with mock.patch.object(core, "MAX_BODY_BYTES", 500):
            self.model([self.box()])
            p = self.open_panel()
            p.get_button.click()
            self.wait_status("too_large")
            p.reject()
        self.assertEqual(len(os.listdir(os.path.join(self.home, "Downloads"))), 1)


if __name__ == "__main__":
    unittest.main()
