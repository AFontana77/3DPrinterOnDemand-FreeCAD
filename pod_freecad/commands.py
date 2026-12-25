"""The "Get a print price" command and its registration.

Command contract (FreeCAD source, Draft_Hatch, tag 1.0.0, read 2026-11-05):
https://raw.githubusercontent.com/FreeCAD/FreeCAD/1.0.0/src/Mod/Draft/draftguitools/gui_hatch.py
  - GetResources() returns "Pixmap", "MenuText", "ToolTip" (and "Accel")
  - Activated() shows the task panel with FreeCADGui.Control.showDialog(...)
  - FreeCADGui.addCommand(name, instance) registers it
IsActive() is the standard command hook; it was not in that file, so its use here is from
general FreeCAD practice and is covered by the desktop test.
"""

import os

import FreeCAD
import FreeCADGui

COMMAND_NAME = "POD_GetPrintPrice"
ICON_NAME = "printer_on_demand.svg"


def icon_path():
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(os.path.dirname(here), "Resources", "icons", ICON_NAME)


class GetPrintPriceCommand:
    def GetResources(self):
        return {
            "Pixmap": icon_path(),
            "MenuText": "Get a print price",
            "ToolTip": "Send the selected part (or the whole model) to 3dprinterondemand.com and see its print price",
        }

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def Activated(self):
        from . import panel

        FreeCADGui.Control.showDialog(panel.PrintPricePanel())


def register():
    FreeCADGui.addCommand(COMMAND_NAME, GetPrintPriceCommand())
    try:
        from . import controller

        controller.cleanup_exports()  # temp STLs left by a crash or an early quit
    except Exception:
        pass
