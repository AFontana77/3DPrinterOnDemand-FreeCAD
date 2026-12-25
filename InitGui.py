# 3D Printer on Demand: FreeCAD workbench. FreeCAD runs this file when the GUI starts.
#
# Workbench pattern checked against a shipped addon (Fasteners Workbench, InitGui.py and
# package.xml, read 2026-11-05):
#   https://raw.githubusercontent.com/shaise/FreeCAD_FastenersWB/master/InitGui.py
#   - a FreeCADGui.Workbench subclass with MenuText, ToolTip, Icon
#   - Initialize() registers commands, then appendToolbar / appendMenu
#   - GetClassName() returns "Gui::PythonWorkbench"
#   - FreeCADGui.addWorkbench(ClassName())
import os
import sys

import FreeCAD
import FreeCADGui


def _pod_icon():
    # InitGui.py is executed by FreeCAD, so __file__ may not exist. Look for our folder on sys.path
    # (FreeCAD adds each Mod/<name> folder), then in the user's Mod folder.
    candidates = [p for p in sys.path if p and os.path.isdir(os.path.join(p, "pod_freecad"))]
    candidates.append(os.path.join(FreeCAD.getUserAppDataDir(), "Mod", "PrinterOnDemand"))
    for base in candidates:
        icon = os.path.join(base, "Resources", "icons", "printer_on_demand.svg")
        if os.path.exists(icon):
            return icon
    return ""


class PrinterOnDemandWorkbench(FreeCADGui.Workbench):
    MenuText = "3D Printer on Demand"
    ToolTip = "See a 3D print price for your model. Made in the USA."
    Icon = _pod_icon()

    def Initialize(self):
        from pod_freecad import commands

        commands.register()
        self.appendToolbar("3D Printer on Demand", [commands.COMMAND_NAME])
        self.appendMenu("3D Printer on Demand", [commands.COMMAND_NAME])

    def GetClassName(self):
        return "Gui::PythonWorkbench"


FreeCADGui.addWorkbench(PrinterOnDemandWorkbench())
