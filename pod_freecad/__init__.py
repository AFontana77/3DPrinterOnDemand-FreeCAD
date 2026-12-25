"""3D Printer on Demand for FreeCAD: price a part from inside FreeCAD.

Modules:
- config.py       FreeCAD values for the shared podcore (UTM tags, temp folder, User-Agent)
- mesh_export.py  shapes to one binary STL in millimeters, plus the size check
- units.py        plain size text for the panel
- controller.py   the flow: export, price, re-price, order (worker threads, queue)
- viewmodel.py    controller state to the lines and buttons the panel shows (no Qt)
- panel.py        the Qt task panel
- commands.py     the "Get a print price" command

Only controller.py, mesh_export.py (through the objects it is given), panel.py
and commands.py touch FreeCAD or Qt. podcore never does.
"""

ADDIN_VERSION = "1.0.0"
