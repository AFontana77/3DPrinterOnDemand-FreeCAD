"""Settings for the FreeCAD quote client."""

import sys

ADDON_VERSION = "1.0.0"

UTM = (
    ("utm_source", "freecad"),
    ("utm_medium", "addin"),
    ("utm_campaign", "freecad_v1"),
)
EXPORT_DIR_NAME = "3dpod-freecad-exports"
MSG_TOO_LARGE = (
    "This part's file is {size}. The add-in can send up to 4.5 MB. "
    "We saved a copy to your Downloads folder. Open the upload page and add it there."
)


def user_agent_for(freecad_version) -> str:
    fv = ".".join(str(v) for v in (freecad_version or ()) if str(v) != "") or "unknown"
    return (
        f"3DPOD-FreeCAD-AddIn/{ADDON_VERSION} (FreeCAD {fv}; "
        f"Python {sys.version_info[0]}.{sys.version_info[1]}; {sys.platform})"
    )


def configure(core, freecad_version=None):
    core.UTM = UTM
    core.EXPORT_DIR_NAME = EXPORT_DIR_NAME
    core.MSG_TOO_LARGE = MSG_TOO_LARGE
    ua = user_agent_for(freecad_version)
    core.user_agent = lambda: ua
    return core
