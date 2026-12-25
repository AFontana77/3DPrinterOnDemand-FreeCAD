"""Build the install file: dist/3DPrinterOnDemand-freecad-<version>.zip

    python tools/build_package.py            (from freecad-addin/)

The zip holds one folder, PrinterOnDemand/, with package.xml, Init.py, InitGui.py,
LICENSE, Resources/ and pod_freecad/. Unzip it into FreeCAD's Mod folder
(see README), or let the Addon Manager do that from a repository.

Tests, tools and caches never ship. The zip is repeatable byte for byte. The
build stops if the versions in package.xml, config.py, __init__.py and the
podcore core differ.
"""

import os
import re
import sys
import xml.etree.ElementTree as ET
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, ".."))
DIST = os.path.join(ROOT, "dist")
FOLDER = "PrinterOnDemand"
FIXED_TIME = (2026, 11, 5, 0, 0, 0)

SHIP = (
    "package.xml",
    "Init.py",
    "InitGui.py",
    "LICENSE",
    "Resources/icons/printer_on_demand.svg",
    "pod_freecad/__init__.py",
    "pod_freecad/config.py",
    "pod_freecad/controller.py",
    "pod_freecad/mesh_export.py",
    "pod_freecad/units.py",
    "pod_freecad/viewmodel.py",
    "pod_freecad/panel.py",
    "pod_freecad/commands.py",
    "pod_freecad/podcore/__init__.py",
    "pod_freecad/podcore/core.py",
)


class BuildError(Exception):
    pass


def _grep(path, pattern, root=ROOT):
    with open(os.path.join(root, path), encoding="utf-8") as f:
        m = re.search(pattern, f.read(), re.M)
    return m.group(1) if m else ""


def package_xml_version(root=ROOT) -> str:
    ns = {"p": "https://wiki.freecad.org/Package_Metadata"}
    node = ET.parse(os.path.join(root, "package.xml")).getroot().find("p:version", ns)
    return (node.text or "").strip() if node is not None else ""


def check_versions(root=ROOT) -> str:
    found = {
        "package.xml": package_xml_version(root),
        "config.ADDON_VERSION": _grep("pod_freecad/config.py", r'^ADDON_VERSION\s*=\s*"([^"]+)"', root),
        "pod_freecad.ADDIN_VERSION": _grep("pod_freecad/__init__.py", r'^ADDIN_VERSION\s*=\s*"([^"]+)"', root),
        "podcore VERSION": _grep("pod_freecad/podcore/core.py", r'^VERSION\s*=\s*"([^"]+)"', root),
    }
    if len(set(found.values())) != 1 or not all(found.values()):
        raise BuildError("Versions differ, fix them first: " + ", ".join(f"{k}={v!r}" for k, v in found.items()))
    return found["package.xml"]


def build(root=ROOT, dist=DIST) -> str:
    version = check_versions(root)
    for rel in SHIP:
        if not os.path.isfile(os.path.join(root, rel)):
            raise BuildError("Missing file: " + rel)
    os.makedirs(dist, exist_ok=True)
    out = os.path.join(dist, f"3DPrinterOnDemand-freecad-{version}.zip")
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for rel in sorted(SHIP):
            info = zipfile.ZipInfo(f"{FOLDER}/{rel}", date_time=FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            with open(os.path.join(root, rel), "rb") as f:
                # LF line endings, so the zip is the same on every machine.
                z.writestr(info, f.read().replace(b"\r\n", b"\n"))
    return out


def main():
    try:
        out = build()
    except BuildError as e:
        print("BUILD STOPPED:", e)
        return 1
    print(out, os.path.getsize(out), "bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
