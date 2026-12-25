"""A small fake FreeCAD, FreeCADGui, MeshPart and PySide, so the add-in runs end
to end without FreeCAD. It only knows what the add-in calls.

Shapes are boxes. Their size is in millimeters, as FreeCAD stores it. A test can
set `MeshPart.scale` to make the mesher return points in another unit, to prove the
wrong-size guard stops the upload.
"""

import sys
import types


class Vector:
    def __init__(self, x=0.0, y=0.0, z=0.0):
        self.x, self.y, self.z = float(x), float(y), float(z)


class Placement:
    def __init__(self, base=None):
        self.Base = base or Vector()


class BoundBox:
    def __init__(self, lo, hi):
        self.XMin, self.YMin, self.ZMin = lo
        self.XMax, self.YMax, self.ZMax = hi
        self.XLength = hi[0] - lo[0]
        self.YLength = hi[1] - lo[1]
        self.ZLength = hi[2] - lo[2]


class Shape:
    """A box (or nothing) in mm. solid=False makes a shape with no solids (a sketch)."""

    def __init__(self, x=20.0, y=20.0, z=10.0, solid=True, placement=None, null=False):
        self.dims = (float(x), float(y), float(z))
        self.solid = solid
        self.null = null
        self.Placement = placement or Placement()

    @property
    def Solids(self):
        return [self] if self.solid and not self.null else []

    def isNull(self):
        return self.null

    def copy(self):
        return Shape(*self.dims, solid=self.solid, placement=Placement(Vector(self.Placement.Base.x, self.Placement.Base.y, self.Placement.Base.z)), null=self.null)

    @property
    def BoundBox(self):
        b = self.Placement.Base
        lo = (b.x, b.y, b.z)
        return BoundBox(lo, (lo[0] + self.dims[0], lo[1] + self.dims[1], lo[2] + self.dims[2]))


class Obj:
    def __init__(self, label, shape=None, visible=True, in_list=None, global_base=None):
        self.Label = label
        self.Name = label.replace(" ", "_")
        if shape is not None:
            self.Shape = shape
        self.Visibility = visible
        self.InList = in_list or []
        self._global = global_base

    def getGlobalPlacement(self):
        if self._global is not None:
            return Placement(Vector(*self._global))
        return Placement(Vector(self.Shape.Placement.Base.x, self.Shape.Placement.Base.y, self.Shape.Placement.Base.z))


class Doc:
    def __init__(self, label="Model", objects=None):
        self.Label = label
        self.Name = label
        self.Objects = objects or []


class FakeMesh:
    def __init__(self, points, facets):
        self.points, self.facets = points, facets
        self.written = None

    @property
    def Topology(self):
        return (self.points, self.facets)

    def addMesh(self, other):
        n = len(self.points)
        self.points = self.points + other.points
        self.facets = self.facets + [tuple(i + n for i in f) for f in other.facets]

    def write(self, Filename=None, Format=None):
        self.written = (Filename, Format)
        with open(Filename, "wb") as f:
            f.write(b"fallback")


_BOX_FACETS = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4), (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]


class FakeMeshPart:
    scale = 1.0  # a test sets 0.1 (cm), 0.001 (m) or 1/25.4 (inches) to fake a wrong unit
    calls = []

    @classmethod
    def meshFromShape(cls, **kw):
        cls.calls.append(kw)
        sh = kw["Shape"]
        b = sh.Placement.Base
        x, y, z = sh.dims
        k = cls.scale
        pts = [
            (0, 0, 0), (x, 0, 0), (x, y, 0), (0, y, 0),
            (0, 0, z), (x, 0, z), (x, y, z), (0, y, z),
        ]
        return FakeMesh([Vector((p[0] + b.x) * k, (p[1] + b.y) * k, (p[2] + b.z) * k) for p in pts], list(_BOX_FACETS))


# -- Qt ---------------------------------------------------------------------


class Signal:
    def __init__(self):
        self.slots = []

    def connect(self, fn):
        self.slots.append(fn)

    def emit(self, *a):
        for s in list(self.slots):
            s(*a)


class QWidget:
    def __init__(self, *a, **k):
        self.visible = True
        self.enabled = True
        self.title = None
        self.layout = None

    def setWindowTitle(self, t):
        self.title = t

    def setVisible(self, v):
        self.visible = bool(v)

    def isVisible(self):
        return self.visible

    def setEnabled(self, v):
        self.enabled = bool(v)

    def isEnabled(self):
        return self.enabled


class QLabel(QWidget):
    def __init__(self, text="", *a):
        super().__init__()
        self._text = text

    def setText(self, t):
        self._text = t

    def text(self):
        return self._text

    def setWordWrap(self, v):
        pass


class QPushButton(QWidget):
    def __init__(self, text="", *a):
        super().__init__()
        self._text = text
        self.clicked = Signal()

    def text(self):
        return self._text

    def click(self):
        assert self.enabled and self.visible, f"button {self._text!r} is not clickable"
        self.clicked.emit()


class QComboBox(QWidget):
    def __init__(self, *a):
        super().__init__()
        self.items = []
        self.index = -1
        self.currentIndexChanged = Signal()

    def addItem(self, text, data=None):
        self.items.append((text, data if data is not None else text))
        if self.index == -1:
            self.index = 0
            self.currentIndexChanged.emit(0)

    def clear(self):
        self.items = []
        self.index = -1
        self.currentIndexChanged.emit(-1)

    def count(self):
        return len(self.items)

    def itemText(self, i):
        return self.items[i][0]

    def setCurrentIndex(self, i):
        if i != self.index:
            self.index = i
            self.currentIndexChanged.emit(i)

    def currentIndex(self):
        return self.index

    def currentText(self):
        return self.items[self.index][0] if self.index >= 0 else ""

    def currentData(self):
        return self.items[self.index][1] if self.index >= 0 else None

    def pick(self, text):
        """What a user does: choose an entry by its text."""
        for i, (t, _) in enumerate(self.items):
            if t == text:
                self.setCurrentIndex(i)
                return
        raise AssertionError(f"no entry {text!r}")


class QSpinBox(QWidget):
    def __init__(self, *a):
        super().__init__()
        self._v, self._min, self._max = 0, 0, 99
        self.valueChanged = Signal()

    def setMinimum(self, v):
        self._min = v

    def setMaximum(self, v):
        self._max = v

    def setValue(self, v):
        v = max(self._min, min(self._max, v))
        if v != self._v:
            self._v = v
            self.valueChanged.emit(v)

    def value(self):
        return self._v


class _Layout:
    def __init__(self, *a):
        self.children = []

    def addWidget(self, w):
        self.children.append(w)

    def addLayout(self, l):
        self.children.append(l)


class QVBoxLayout(_Layout):
    pass


class QHBoxLayout(_Layout):
    pass


class QDialogButtonBox:
    Close = 0x00200000


class QTimer:
    def __init__(self, parent=None):
        self.timeout = Signal()
        self.interval = None
        self.active = False

    def setInterval(self, ms):
        self.interval = ms

    def start(self):
        self.active = True

    def stop(self):
        self.active = False

    def fire(self):
        if self.active:
            self.timeout.emit()


# -- FreeCADGui -------------------------------------------------------------


class Workbench:
    def __init__(self):
        self.toolbars = []
        self.menus = []

    def appendToolbar(self, name, cmds):
        self.toolbars.append((name, list(cmds)))

    def appendMenu(self, name, cmds):
        self.menus.append((name, list(cmds)))


class _Selection:
    def __init__(self):
        self.items = []

    def getSelection(self):
        return list(self.items)


class _Control:
    def __init__(self):
        self.dialog = None
        self.closed = 0

    def showDialog(self, panel):
        self.dialog = panel

    def closeDialog(self):
        self.dialog = None
        self.closed += 1


def install():
    """Put the fake modules in sys.modules. Returns a namespace to drive them."""
    fc = types.ModuleType("FreeCAD")
    fc.ActiveDocument = None
    fc.Version = lambda: ["1", "0", "2", "39319 (Git)"]
    fc.getUserAppDataDir = lambda: "/example/FreeCAD/"
    fc.Vector = Vector

    gui = types.ModuleType("FreeCADGui")
    gui.Selection = _Selection()
    gui.Control = _Control()
    gui.Workbench = Workbench
    gui.commands = {}
    gui.workbenches = []
    gui.addCommand = lambda name, cmd: gui.commands.__setitem__(name, cmd)
    gui.addWorkbench = lambda wb: gui.workbenches.append(wb)

    mp = types.ModuleType("MeshPart")
    mp.meshFromShape = FakeMeshPart.meshFromShape
    mp.fake = FakeMeshPart

    qt_core = types.ModuleType("PySide.QtCore")
    qt_core.QTimer = QTimer
    qt_widgets = types.ModuleType("PySide.QtWidgets")
    for cls in (QWidget, QLabel, QPushButton, QComboBox, QSpinBox, QVBoxLayout, QHBoxLayout, QDialogButtonBox):
        setattr(qt_widgets, cls.__name__, cls)
    qt_gui = types.ModuleType("PySide.QtGui")
    pyside = types.ModuleType("PySide")
    pyside.QtCore, pyside.QtGui, pyside.QtWidgets = qt_core, qt_gui, qt_widgets

    sys.modules.update({
        "FreeCAD": fc, "FreeCADGui": gui, "MeshPart": mp,
        "PySide": pyside, "PySide.QtCore": qt_core, "PySide.QtGui": qt_gui, "PySide.QtWidgets": qt_widgets,
    })
    return types.SimpleNamespace(FreeCAD=fc, Gui=gui, MeshPart=mp, Fake=FakeMeshPart)
