"""Plain size text for the panel. No FreeCAD import.

FreeCAD stores every length in millimeters. The "Unit system" in Preferences,
Units only changes how a length is SHOWN (for example in inches). It does not
change the stored size. So a Shape's BoundBox and the mesh points are already
millimeters, and no scale is applied. We still compare the STL to the BoundBox
before sending (core.check_export_scale), in case a FreeCAD change or a bug
ever breaks that.
"""

MAX_PRINT_MM = 256.0

UNITS_TEXT = "FreeCAD keeps every length in millimeters, even when it shows inches. We read the size in millimeters."


def _num(v: float) -> str:
    """A short number for the panel: 20, 25.4, 0.02."""
    if v == 0:
        return "0"
    if abs(v) >= 100:
        s = f"{v:.1f}"
    elif abs(v) >= 1:
        s = f"{v:.2f}"
    else:
        s = f"{v:.4f}"
    return s.rstrip("0").rstrip(".") if "." in s else s


def format_size_mm(size_mm) -> str:
    return " x ".join(_num(float(v)) for v in size_mm) + " mm"


def size_hint(size_mm):
    """A plain tip when the size looks like a slip, else None. It never changes
    the size we send."""
    if not size_mm:
        return None
    longest = max(float(v) for v in size_mm)
    if longest > MAX_PRINT_MM:
        return (
            f"This part is {_num(longest)} mm long. Our largest print is {_num(MAX_PRINT_MM)} mm on its longest side. "
            "Check the size in FreeCAD, or ask us for a quote."
        )
    if 0 < longest < 1.0:
        return "This part is under 1 mm long. Check that you drew it in millimeters."
    return None
