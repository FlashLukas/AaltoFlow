"""List the IDS uEye cameras this PC sees -- for Mission Control's
"Instruments..." (INSTRUMENT_MODULE_GUIDE.md section 11, "A probe").

    uv run scripts/probe.py

It ONLY LISTS: is_GetNumberOfCameras + is_GetCameraList read the driver's
list; no camera is opened, nothing is sent to one. Prints ONE ASCII JSON line
and exits 0, also when nothing is found or pyueye is missing.
"""

from __future__ import annotations

import json
import os
import sys

_SRC = os.path.join(os.path.dirname(__file__), "..", "src")
if os.path.isdir(_SRC):
    sys.path.insert(0, os.path.abspath(_SRC))


def probe() -> dict:
    try:
        from ueye.backends.ueye import import_pyueye
        ueye = import_pyueye()                        # lazy: the vendor library, quietly
    except ModuleNotFoundError:
        return {"devices": [], "note": "pyueye not installed: uv sync --extra gui "
                                       "--extra real, and install the IDS Software Suite"}
    except Exception as exc:
        # pyueye loads ueye_api_64.dll AT IMPORT: installed, but no driver
        return {"devices": [], "note": "pyueye cannot load the uEye driver "
                                       f"(install the IDS Software Suite): {type(exc).__name__}"}
    from ueye.backends.ueye import camera_address, list_cameras
    try:
        cams = list_cameras(ueye)                     # VERIFY on a PC with a camera
    except Exception as exc:
        return {"devices": [], "note": f"uEye driver not usable: {exc}"}
    return {"devices": [{"address": c["serial"],
                         "identity": f"IDS {c['model']}",
                         "detail": f"camera id {c['camera_id']}"
                                   + (", IN USE by another program" if c["in_use"] else ""),
                         "lock": camera_address(c["serial"])} for c in cams if c["serial"]],
            "note": "" if cams else "no uEye camera found"}


if __name__ == "__main__":
    out = json.dumps(probe())
    print(out.encode("ascii", "replace").decode("ascii"))
    raise SystemExit(0)
