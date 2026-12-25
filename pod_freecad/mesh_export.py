"""Shapes to one binary STL in millimeters.

Nothing here imports FreeCAD at module level. The objects and the MeshPart
module are passed in, so tests drive this with plain fakes.

API names used, from FreeCAD's own source (tag 1.0.0), read 2026-11-05:
- MeshPart.meshFromShape(Shape=, LinearDeflection=, AngularDeflection=, Relative=)
  https://raw.githubusercontent.com/FreeCAD/FreeCAD/1.0.0/src/Mod/MeshPart/App/AppMeshPartPy.cpp
  (Shape and LinearDeflection are required, AngularDeflection defaults to 0.5, Relative to False;
  it returns a Mesh object.)
- Mesh.Mesh.Topology (read only, "the points and face indices as tuple") and
  Mesh.Mesh.write(Filename=, Format='STL')
  https://raw.githubusercontent.com/FreeCAD/FreeCAD/1.0.0/src/Mod/Mesh/App/MeshPy.xml
- Part.getShape exists (obj, subname, mat, needSubElement, transform, retType, noElementMap, refine)
  https://raw.githubusercontent.com/FreeCAD/FreeCAD/1.0.0/src/Mod/Part/App/AppPartPy.cpp
  We do not use it (see global_shape).
NOT checked against a running FreeCAD (the wiki is behind a bot check and FreeCAD is not
installed on the build machine): Shape.Solids, Shape.BoundBox fields, DocumentObject.Visibility,
DocumentObject.InList, DocumentObject.getGlobalPlacement. All are long-standing public names;
the desktop test covers them.
"""

import struct

HEADER = b"3DPOD FreeCAD add-in export, mm"

# Mesh quality. Millimeters and radians. 0.05 mm is finer than a print can show.
LINEAR_DEFLECTION_MM = 0.05
ANGULAR_DEFLECTION_RAD = 0.3


class ExportError(Exception):
    """Plain words for the user."""


def has_solids(shape) -> bool:
    try:
        return shape is not None and not shape.isNull() and len(shape.Solids) > 0
    except Exception:
        return False


def global_shape(obj):
    """The object's shape in document (global) coordinates.

    A part inside an App::Part carries its parent's placement too. We copy the
    shape and give it the object's global placement. If the object has no
    getGlobalPlacement, or it fails, the shape's own placement is used.
    """
    shape = obj.Shape.copy()
    getter = getattr(obj, "getGlobalPlacement", None)
    if getter is not None:
        try:
            shape.Placement = getter()
        except Exception:
            pass
    return shape


def printable(objects):
    """[(obj, shape)] for every object that has at least one solid."""
    out = []
    for ob in objects or []:
        if not hasattr(ob, "Shape"):
            continue
        try:
            shape = global_shape(ob)
        except Exception:
            continue
        if has_solids(shape):
            out.append((ob, shape))
    return out


def count_solid_objects(objects) -> int:
    """How many of these objects hold a solid. Cheap: no shape copy."""
    return sum(1 for ob in objects or [] if has_solids(getattr(ob, "Shape", None)))


def visible_solid_objects(doc):
    """The whole model: visible objects with solids that no other shape object
    uses. A box inside a Cut, or a Pad inside a Body, is hidden and used by its
    parent, so it is skipped; the Cut or the Body is picked instead."""
    picked = []
    for ob in getattr(doc, "Objects", None) or []:
        if not hasattr(ob, "Shape"):
            continue
        if not getattr(ob, "Visibility", True):
            continue
        if any(hasattr(parent, "Shape") for parent in (getattr(ob, "InList", None) or [])):
            continue
        picked.append(ob)
    return picked


def expected_size_mm(shapes):
    """Size in mm from the shapes' own bounding boxes, not from the triangles we
    write. FreeCAD's internal length unit is the millimeter, so no scale."""
    lo = [float("inf")] * 3
    hi = [float("-inf")] * 3
    for sh in shapes:
        bb = sh.BoundBox
        mn = (bb.XMin, bb.YMin, bb.ZMin)
        mx = (bb.XMax, bb.YMax, bb.ZMax)
        for i in range(3):
            lo[i] = min(lo[i], float(mn[i]))
            hi[i] = max(hi[i], float(mx[i]))
    if lo[0] == float("inf"):
        return None
    return tuple(round(hi[i] - lo[i], 4) for i in range(3))


def mesh_shapes(mesh_part, shapes, linear=LINEAR_DEFLECTION_MM, angular=ANGULAR_DEFLECTION_RAD):
    return [
        mesh_part.meshFromShape(Shape=sh, LinearDeflection=linear, AngularDeflection=angular, Relative=False)
        for sh in shapes
    ]


def _triangles(mesh):
    """Yield (normal, a, b, c) in mm from Mesh.Topology."""
    points, facets = mesh.Topology
    pts = [(float(p.x), float(p.y), float(p.z)) for p in points]
    for f in facets:
        a, b, c = pts[f[0]], pts[f[1]], pts[f[2]]
        ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
        vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
        nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
        ln = (nx * nx + ny * ny + nz * nz) ** 0.5
        if ln > 0:
            nx, ny, nz = nx / ln, ny / ln, nz / ln
        yield (nx, ny, nz), a, b, c


def write_stl(meshes, path, header=HEADER):
    """Write every mesh as one binary STL at `path`. Returns the triangle count."""
    count = 0
    pack = struct.Struct("<12fH").pack
    with open(path, "wb") as f:
        f.write(header[:80].ljust(80, b" "))
        f.write(struct.pack("<I", 0))  # filled in at the end
        for mesh in meshes:
            for n, a, b, c in _triangles(mesh):
                f.write(pack(n[0], n[1], n[2], a[0], a[1], a[2], b[0], b[1], b[2], c[0], c[1], c[2], 0))
                count += 1
        f.seek(80)
        f.write(struct.pack("<I", count))
    if count == 0:
        raise ExportError("FreeCAD made no triangles for this part. Pick a solid and try again.")
    return count


def write_stl_with_mesh_write(meshes, path):
    """Fallback: FreeCAD's own writer (Mesh.write, Format STL). Several meshes are
    merged with addMesh first."""
    first = meshes[0]
    for other in meshes[1:]:
        first.addMesh(other)
    first.write(Filename=path, Format="STL")
    return None


def export(mesh_part, objects, path, log=print):
    """objects: document objects. Returns {"triangles", "expected_mm", "names"}.
    Our writer first; FreeCAD's Mesh.write only if ours throws a bug."""
    items = printable(objects)
    if not items:
        raise ExportError("Nothing to price. Pick a solid part, or show one in the 3D view.")
    shapes = [sh for _, sh in items]
    names = [getattr(ob, "Label", None) or getattr(ob, "Name", "part") for ob, _ in items]
    meshes = mesh_shapes(mesh_part, shapes)
    try:
        triangles = write_stl(meshes, path)
    except ExportError:
        raise
    except Exception as e:  # an API change in a future FreeCAD
        log(f"3DPOD add-in: own STL writer failed ({e!r}); trying FreeCAD's Mesh.write.")
        triangles = write_stl_with_mesh_write(meshes, path)
    return {"triangles": triangles, "expected_mm": expected_size_mm(shapes), "names": names}
