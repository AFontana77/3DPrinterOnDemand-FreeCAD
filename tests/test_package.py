"""The workbench file, package.xml, the zip, the podcore copy, and the copy rules."""

import os
import re
import shutil
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

import harness
from harness import ROOT, fc

sys.path.insert(0, os.path.join(ROOT, "tools"))
import build_package  # noqa: E402

NS = {"p": "https://wiki.freecad.org/Package_Metadata"}

def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


class Workbench(unittest.TestCase):
    def setUp(self):
        fc.Gui.workbenches.clear()
        fc.Gui.commands.clear()
        fc.Gui.Selection.items = []

    def load(self):
        ns = {"__name__": "InitGui"}
        saved = list(sys.path)
        sys.path.insert(0, ROOT)  # FreeCAD adds the Mod/<name> folder like this
        try:
            exec(compile(read(os.path.join(ROOT, "InitGui.py")), "InitGui.py", "exec"), ns)
        finally:
            sys.path[:] = saved
        return ns

    def test_initgui_registers_one_workbench(self):
        self.load()
        self.assertEqual(len(fc.Gui.workbenches), 1)
        wb = fc.Gui.workbenches[0]
        self.assertEqual(wb.MenuText, "3D Printer on Demand")
        self.assertEqual(wb.GetClassName(), "Gui::PythonWorkbench")
        self.assertTrue(os.path.exists(wb.Icon), wb.Icon)

    def test_initialize_adds_the_command_to_toolbar_and_menu(self):
        saved = list(sys.path)
        sys.path.insert(0, ROOT)
        try:
            self.load()
            wb = fc.Gui.workbenches[0]
            wb.Initialize()
        finally:
            sys.path[:] = saved
        self.assertIn("POD_GetPrintPrice", fc.Gui.commands)
        self.assertEqual(wb.toolbars, [("3D Printer on Demand", ["POD_GetPrintPrice"])])
        self.assertEqual(wb.menus, [("3D Printer on Demand", ["POD_GetPrintPrice"])])

    def test_the_class_name_in_package_xml_is_the_class_in_initgui(self):
        ns = self.load()
        node = ET.parse(os.path.join(ROOT, "package.xml")).getroot().find("p:content/p:workbench/p:classname", NS)
        self.assertEqual(node.text, "PrinterOnDemandWorkbench")
        self.assertIn(node.text, ns)

    def test_init_py_has_no_code(self):
        code = [l for l in read(os.path.join(ROOT, "Init.py")).splitlines() if l.strip() and not l.strip().startswith("#")]
        self.assertEqual(code, [])


class PackageXml(unittest.TestCase):
    def setUp(self):
        self.root = ET.parse(os.path.join(ROOT, "package.xml")).getroot()

    def text(self, path):
        n = self.root.find(path, NS)
        self.assertIsNotNone(n, path)
        return (n.text or "").strip()

    def test_required_fields(self):
        self.assertEqual(self.root.tag, "{https://wiki.freecad.org/Package_Metadata}package")
        self.assertEqual(self.root.get("format"), "1")
        self.assertEqual(self.text("p:name"), "3D Printer on Demand")
        self.assertRegex(self.text("p:version"), r"^\d+\.\d+\.\d+$")
        self.assertRegex(self.text("p:date"), r"^\d{4}-\d{2}-\d{2}$")
        self.assertEqual(self.text("p:license"), "LGPL-2.1-or-later")
        self.assertEqual(self.root.find("p:license", NS).get("file"), "LICENSE")
        self.assertTrue(os.path.exists(os.path.join(ROOT, "LICENSE")))
        self.assertIn("@", self.root.find("p:maintainer", NS).get("email"))
        self.assertTrue(os.path.exists(os.path.join(ROOT, self.text("p:icon"))))
        self.assertEqual(self.text("p:content/p:workbench/p:subdirectory"), "./")

    def test_repository_points_to_the_standalone_workbench(self):
        repo = self.root.find("p:url[@type='repository']", NS)
        self.assertIsNotNone(repo)
        self.assertEqual(repo.get("branch"), "main")
        self.assertEqual(repo.text, "https://github.com/AFontana77/3DPrinterOnDemand-FreeCAD")

    def test_distribution_includes_full_license(self):
        with tempfile.TemporaryDirectory() as dist:
            with zipfile.ZipFile(build_package.build(ROOT, dist)) as archive:
                text = archive.read("PrinterOnDemand/LICENSE").decode("utf-8")
        self.assertIn("GNU LESSER GENERAL PUBLIC LICENSE", text)
        self.assertIn("Version 2.1, February 1999", text)
        self.assertIn("END OF TERMS AND CONDITIONS", text)

    def test_description_follows_the_copy_rules(self):
        d = self.text("p:description")
        self.assertIn("Made in the USA", d)
        self.assertIn("3dprinterondemand.com", d)


class Zip(unittest.TestCase):
    def build(self, root=ROOT):
        d = tempfile.mkdtemp(prefix="pod-freecad-zip-")
        self.addCleanup(shutil.rmtree, d, True)
        return build_package.build(root, d)

    def test_layout(self):
        with zipfile.ZipFile(self.build()) as z:
            names = z.namelist()
        self.assertTrue(all(n.startswith("PrinterOnDemand/") for n in names))
        for must in ("package.xml", "InitGui.py", "Init.py", "LICENSE", "pod_freecad/podcore/core.py", "Resources/icons/printer_on_demand.svg"):
            self.assertIn("PrinterOnDemand/" + must, names)
        self.assertFalse([n for n in names if "tests" in n or "tools" in n or "__pycache__" in n or n.endswith(".pyc")])

    def test_everything_in_the_package_folder_ships(self):
        shipped = set(build_package.SHIP)
        on_disk = set()
        for d, dirs, files in os.walk(os.path.join(ROOT, "pod_freecad")):
            dirs[:] = [x for x in dirs if x != "__pycache__"]
            for f in files:
                on_disk.add(os.path.relpath(os.path.join(d, f), ROOT).replace(os.sep, "/"))
        self.assertEqual(on_disk - shipped, set(), "a file would be left out of the zip")

    def test_repeatable_byte_for_byte(self):
        a, b = self.build(), self.build()
        with open(a, "rb") as fa, open(b, "rb") as fb:
            self.assertEqual(fa.read(), fb.read())

    def test_the_zip_runs_from_its_own_folder(self):
        # Unzip somewhere new and import the package from there with the fake FreeCAD.
        out = self.build()
        d = tempfile.mkdtemp(prefix="pod-freecad-unzip-")
        self.addCleanup(shutil.rmtree, d, True)
        with zipfile.ZipFile(out) as z:
            z.extractall(d)
        import subprocess

        code = (
            "import sys; sys.path[:0]=[%r, %r]\n"
            "import fake_freecad; fake_freecad.install()\n"
            "from pod_freecad import commands, panel, controller\n"
            "print(commands.icon_path())\n"
        ) % (os.path.join(d, "PrinterOnDemand"), os.path.join(ROOT, "tests"))
        res = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, cwd=d)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(os.path.exists(res.stdout.strip()), res.stdout)

    def test_version_mismatch_stops_the_build(self):
        d = tempfile.mkdtemp(prefix="pod-freecad-ver-")
        self.addCleanup(shutil.rmtree, d, True)
        shutil.copytree(ROOT, os.path.join(d, "a"), ignore=shutil.ignore_patterns("dist", "__pycache__", ".git"))
        p = os.path.join(d, "a", "package.xml")
        with open(p, encoding="utf-8") as f:
            text = f.read()
        with open(p, "w", encoding="utf-8") as f:
            f.write(text.replace("<version>1.0.0</version>", "<version>9.9.9</version>"))
        with self.assertRaises(build_package.BuildError):
            build_package.build(os.path.join(d, "a"), os.path.join(d, "out"))


class QuoteClient(unittest.TestCase):
    def test_project_link_targets_only_the_public_service(self):
        from pod_freecad.podcore import core
        import urllib.parse
        url = urllib.parse.urlsplit(core.build_order_url("sample_123456"))
        self.assertEqual((url.scheme, url.netloc), ("https", "3dprinterondemand.com"))

    def test_quote_totals_must_be_valid(self):
        from pod_freecad.podcore import core
        for invalid in ({"quantity": 1}, {"quantity": 0, "shippingUsd": 0, "totalUsd": 1},
                        {"quantity": 1, "shippingUsd": 9, "totalUsd": 5}):
            with self.assertRaises(core.PodError):
                core.fold_price(invalid)

    def test_freecad_values_are_set_from_config(self):
        from pod_freecad.podcore import core

        self.assertEqual(dict(core.UTM), {"utm_source": "freecad", "utm_medium": "addin", "utm_campaign": "freecad_v1"})
        self.assertEqual(core.EXPORT_DIR_NAME, "3dpod-freecad-exports")
        self.assertTrue(core.user_agent().startswith("3DPOD-FreeCAD-AddIn/1.0.0 (FreeCAD 1.0.2; Python 3."))
        self.assertIn("add-in", core.MSG_TOO_LARGE)
        self.assertEqual(core.build_order_url("abcdefgh12345"), "https://3dprinterondemand.com/project/abcdefgh12345?utm_source=freecad&utm_medium=addin&utm_campaign=freecad_v1")


class CopyRules(unittest.TestCase):
    SHIPPED = [p for p in build_package.SHIP if p.endswith((".py", ".xml", ".svg")) or p == "LICENSE"]

    def text(self):
        return {p: read(os.path.join(ROOT, p)) for p in self.SHIPPED}

    def test_transmission_notice(self):
        from pod_freecad import viewmodel
        for term in ("STL", "3dprinterondemand.com", "versions", "resend"):
            self.assertIn(term, viewmodel.CONSENT)

    def test_no_local_paths_in_distribution(self):
        for p, t in self.text().items():
            self.assertNotRegex(t, r"(?i)(?:[a-z]:[/\\]Users[/\\]|/home/|/Users/)", p)

    def test_no_em_or_en_dash_in_any_file(self):
        for d, dirs, files in os.walk(ROOT):
            dirs[:] = [x for x in dirs if x not in ("dist", "__pycache__", ".git")]
            for f in files:
                if f.endswith((".py", ".md", ".xml", ".svg", ".txt")) or f == "LICENSE":
                    t = read(os.path.join(d, f))
                    self.assertNotIn(chr(0x2014), t, f)
                    self.assertNotIn(chr(0x2013), t, f)

    def test_the_panel_has_no_web_addresses_except_the_site_name(self):
        for p in ("pod_freecad/panel.py", "pod_freecad/viewmodel.py", "pod_freecad/controller.py"):
            t = read(os.path.join(ROOT, p))
            for url in re.findall(r"https?://[^\s\"')]+", t):
                if "raw.githubusercontent.com" in url:
                    continue  # a source link in a comment
                self.fail(f"{p} has a web address: {url}")


if __name__ == "__main__":
    unittest.main()
