"""describe.py -- the camera's self-description: what can be shown, driven and
scanned.

Contract: INSTRUMENT_MODULE_GUIDE.md section 6b. Nothing here restates a value
that lives somewhere else; every bound is read from the Camera when the
manifest is built.

THE SCAN DETECTORS share ONE acquire group ("frame"): a scan point triggers
ONE `snapshot`, waits for THAT number (acq_id, gotcha #17), then reads

  * `image` -- a 2-D array (dims image_y, image_x in pixels): the frame's
    intensity with b x b pixels SUMMED (scan.image_binning, default 4, so
    1280 x 1024 -> 320 x 256 per point). Fetched by command (`get_image`)
    because pixels do not belong in the status stream; served as a binary
    reply part when scan-core asks for one, else as {"dtype", "shape", "b64"}
    in the JSON (both decode in scan-core's decode_wire_value). `bits` / `max`
    = 255 x b^2, so scan-core stores uint16.
  * `mean`, `max`, `saturated` -- numbers from the SAME frame (in the ROI of
    Settings > analysis, or the whole frame).

What is dynamic: the exposure range reaches up to the longest exposure at the
slowest frame rate (a longer exposure lowers the frame rate by itself), the
frame-rate range follows the pixel clock,
the image's shape and maximum follow the binning, and the snapshot timeout
follows the exposure. Any change of those changes `revision`, which every
status frame carries as `describe_rev`, so clients re-fetch.

The simulator's scene (Settings > sim, verb `set_sim`) is deliberately NOT
described: it is not an instrument variable and nothing should scan it.
"""

from __future__ import annotations

import json
import math
import zlib

from ..camera import FULL_SCALE

#: Bumped only if the descriptor FORMAT changes in a way clients must notice.
SCHEMA_VERSION = 1


def _p(id, label, kind, type, *, unit="", group="", order=0, value=None,
       min=None, max=None, step=None, decimals=None, options=None,
       writable=None, plottable=False, read_path=None, scale=None, set=None,
       settle=None, args=None, danger=False, acquire=None, help="", **extra):
    """One descriptor. See INSTRUMENT_MODULE_GUIDE.md for the field contract.
    `extra` carries the array-detector fields (dtype, bits, dims, read) and an
    action's `wait` block."""
    d = {
        "id": id, "label": label, "kind": kind, "type": type,
        "unit": unit, "group": group, "order": order,
        "writable": (kind == "control") if writable is None else writable,
        "plottable": plottable,
        "read_path": read_path,
    }
    for k, v in (("value", value), ("min", min), ("max", max), ("step", step),
                 ("decimals", decimals), ("options", options), ("scale", scale),
                 ("set", set), ("settle", settle), ("args", args),
                 ("acquire", acquire), ("help", help), *extra.items()):
        if v is not None and v != "":
            d[k] = v
    if danger:
        d["danger"] = True
    return d


def manifest_revision(manifest: dict) -> int:
    """CRC over the manifest with `value` stripped -- derived, never hand-bumped."""
    skeleton = [
        {k: v for k, v in p.items() if k != "value"}
        for p in manifest.get("parameters", [])
    ]
    blob = json.dumps(skeleton, sort_keys=True, separators=(",", ":"))
    return zlib.crc32(blob.encode("utf-8"))


def read_path(status: dict, path):
    """Resolve a descriptor's `read_path` (a list of keys/indices) in a status dict."""
    if not path:
        return None
    cur = status
    for key in path:
        if isinstance(key, int) and isinstance(cur, (list, tuple)):
            if not -len(cur) <= key < len(cur):
                return None
            cur = cur[key]
            continue
        if not isinstance(cur, dict) or key not in cur:
            return None
        cur = cur[key]
    return cur


def acquisition_timeout_s(cam) -> float:
    """How long a caller may wait for one snapshot: the configured minimum, or
    three frames (exposure + frame period) plus the grab timeout and 5 s,
    whichever is longer. Rounded, so it does not move the revision on every
    tiny exposure change."""
    st = cam.status()
    exp = st.exposure_set_ms if math.isfinite(st.exposure_set_ms) else 1000.0
    fps = st.frame_rate_fps if math.isfinite(st.frame_rate_fps) and st.frame_rate_fps > 0 else 1.0
    need = 3 * (exp / 1000.0 + 1.0 / fps) + float(cam.cfg.hardware.grab_timeout_s) + 5.0
    return float(math.ceil(max(float(cam.cfg.acquisition.timeout_s), need)))


def build_manifest(cam) -> dict:
    cfg = cam.cfg
    st = cam.status()
    exp_lo, exp_hi = cam.exposure_limits()
    fps_lo, fps_hi = cam.frame_rate_limits()
    g_lo, g_hi = cam.gain_limits()
    simulated = bool(getattr(cam, "simulated", True))
    timeout = acquisition_timeout_s(cam)
    b = max(1, int(cfg.scan.image_binning))
    ih, iw = cam.image_shape()
    top = FULL_SCALE * b * b

    ready = {"policy": "adopt_then_flag", "setpoint_key": "acq_id",
             "flag_key": "acquiring", "invert": True}
    acquire = {"group": "frame", "trigger_verb": "snapshot", "target_key": "acq_id",
               "ready": ready, "timeout_s": timeout}

    def applied(key, tol):
        """Settle rule of a camera setting: the request was ADOPTED (its echo
        equals what was asked for) and is no longer pending (the grab thread
        has sent it to the camera between two frames)."""
        return {"policy": "adopt_then_flag", "setpoint_key": key,
                "flag_key": "settings_pending", "invert": True, "tol": tol}

    params = [
        # -- camera settings ----------------------------------------------------------
        _p("exposure", "Exposure", "control", "float", unit="ms", group="Camera",
           order=10, decimals=3, step=1.0, min=exp_lo, max=exp_hi,
           read_path=["exposure_ms"],
           set={"verb": "set_exposure", "arg": "exposure_ms"},
           settle=applied("exposure_set_ms", 1e-6),
           help="Exposure time of one frame, in ms, as the camera reports it (it "
                "rounds to its own step). Up to the camera's longest exposure, "
                "at its slowest frame rate: an exposure that does not fit in a "
                "frame at the chosen frame rate lowers the frame rate by itself, "
                "and a shorter one brings the chosen frame rate back."),
        _p("gain", "Gain", "control", "int", group="Camera", order=20, step=1,
           min=g_lo, max=g_hi, read_path=["gain"],
           set={"verb": "set_gain", "arg": "gain"}, settle=applied("gain_set", 0.5),
           help="uEye master (hardware) gain, 0..100: a percentage of the sensor's "
                "gain range, not a multiplication factor. More gain = brighter "
                "picture and more noise."),
        _p("frame_rate", "Frame rate", "control", "float", unit="fps", group="Camera",
           order=30, decimals=2, step=1.0, min=fps_lo, max=fps_hi,
           read_path=["frame_rate_fps"],
           set={"verb": "set_frame_rate", "arg": "fps"},
           settle=applied("frame_rate_set_fps", 1e-6),
           help="Frame-rate setting of the camera (frames/s). A frame cannot "
                "expose longer than it lasts (about 1/frame rate): a longer "
                "exposure lowers the frame rate by itself, and it comes back to "
                "the value set here when the exposure allows. Setting a faster "
                "frame rate shortens a too-long exposure. The live view runs "
                "slower than this (each frame is a separate snapshot)."),
        _p("pixel_clock", "Pixel clock", "indicator", "float", unit="MHz", group="Camera",
           order=40, decimals=1, read_path=["pixel_clock_MHz"],
           help="Sensor read-out clock as the camera reports it (MHz). Not "
                "settable while running: it is set when the camera opens, from "
                "Settings > hardware > pixel_clock_MHz (0 = the driver default). "
                "Lower it (e.g. 7) if every grab fails with a transfer error."),
        _p("live", "Live view", "control", "bool", group="Camera", order=50,
           read_path=["live"], set={"verb": "set_live", "arg": "on"},
           settle={"policy": "echoes", "key": "live"},
           help="On = take frames back to back for viewers (the GUI). Changes no "
                "camera setting. Snapshots work either way."),
        _p("image_binning", "Scan image binning", "control", "int", group="Camera",
           order=60, step=1, min=1, max=max(1, int(cfg.limits.binning_max)),
           read_path=["image_binning"],
           set={"verb": "set_image_binning", "arg": "binning"},
           settle={"policy": "echoes", "key": "image_binning", "tol": 0.5},
           help="b: the scan's `image` detector sums b x b pixels into one "
                "(1 = full resolution, 4 = 320 x 256 from 1280 x 1024). Changes "
                "the image's size and maximum (255 x b^2)."),

        # -- measurement: one snapshot feeds all of these -------------------------------
        _p("image", "Image", "indicator", "int", unit="counts", group="Measurement",
           order=10, min=0, max=top, acquire=acquire, dtype="int",
           bits=int(top).bit_length(), bits_per_pixel=8,
           dims=[{"name": "image_y", "label": "image y", "unit": "px", "length": int(ih),
                  "coord_verb": "image_coords", "coord_key": "y",
                  "attrs": {"binning": b}},
                 {"name": "image_x", "label": "image x", "unit": "px", "length": int(iw),
                  "coord_verb": "image_coords", "coord_key": "x",
                  "attrs": {"binning": b}}],
           read={"verb": "get_image", "key": "image", "args": {"which": "sample"},
                 "binary": True},
           help="FRESH frame per scan point (a snapshot taken after the point was "
                "set): intensity in counts with b x b pixels summed (scan image "
                "binning), 0 .. 255 x b^2. A colour camera's R, G, B are averaged. "
                "Coordinates are sensor pixel centres."),
        _p("mean", "Mean intensity", "indicator", "float", unit="counts",
           group="Measurement", order=20, decimals=2, min=0, max=FULL_SCALE,
           read_path=["sample", "mean"], acquire=acquire,
           help="FRESH: mean pixel value (0..255) of the snapshot taken at this "
                "scan point, over the analysis ROI (Settings > analysis; whole "
                "frame by default)."),
        _p("max", "Max intensity", "indicator", "int", unit="counts", group="Measurement",
           order=21, min=0, max=FULL_SCALE, read_path=["sample", "max"], acquire=acquire,
           help="FRESH: brightest pixel (0..255) of the snapshot taken at this scan "
                "point, over the analysis ROI. 255 = saturated."),
        _p("saturated", "Saturated", "indicator", "bool", group="Measurement", order=22,
           read_path=["sample", "saturated"], acquire=acquire,
           help="FRESH: True if a pixel of the snapshot (in the ROI) reached 255: "
                "the picture is clipped; shorten the exposure or lower the gain."),
        _p("snapshot", "Snapshot", "action", "action", group="Measurement", order=1,
           wait={"target_key": "acq_id", "ready": ready, "timeout_s": timeout},
           help="Take ONE new frame (exposed after the button press and after any "
                "setting change) and keep it as the sample: what Save and the scan "
                "detectors use. Takes about one exposure."),
        # a SAFETY verb (control.py): a viewer may always cancel a snapshot
        _p("abort", "Abort snapshot", "action", "action", group="Measurement", order=2,
           help="Cancel a running snapshot. Allowed for anyone, also a viewer."),
        _p("acquiring", "Taking snapshot", "indicator", "bool", group="Measurement",
           order=3, read_path=["acquiring"],
           help="True while a snapshot is being taken. Scans wait for it to clear."),
        # a counter that starts at 0 and only counts up: min=0 is a promise
        _p("acq_id", "Snapshot #", "indicator", "int", group="Measurement",
           order=4, min=0, read_path=["acq_id"],
           help="Number of the latest snapshot; counts up. A scan waits for the "
                "number it triggered, so it never reads a stale picture."),
        # Saved NEXT TO the measurement when run as a scan routine: scan-core
        # fills {data_dir} / {data_stem} / {moment}. Done when the command
        # replies, so the wait is `immediate`.
        _p("save_frame", "Save picture", "action", "action", group="Measurement", order=5,
           args=[{"name": "folder", "label": "Folder", "type": "string",
                  "default": "{data_dir}"},
                 {"name": "name", "label": "File name", "type": "string",
                  "default": "{data_stem}_{moment}_ueye"},
                 {"name": "which", "label": "Frame", "type": "enum",
                  "options": ["latest", "sample"], "default": "latest"}],
           wait={"ready": {"policy": "immediate"}, "timeout_s": 10.0},
           help="Save a frame as a lossless 8-bit PNG plus a .json record "
                "(exposure, gain, time). 'latest' = the newest frame (live view), "
                "'sample' = the last snapshot. In a scan routine it goes into the "
                "measurement's folder; empty folder = the module's pictures folder."),

        # -- live (the newest frame; for panels, not for scan points) -------------------
        _p("live_mean", "Mean intensity (live)", "indicator", "float", unit="counts",
           group="Live", order=10, decimals=2, plottable=True, read_path=["mean"],
           help="Mean pixel value (0..255, ROI) of the newest frame. LIVE status "
                "value, for panels, not for scan points; use 'Mean intensity' in a scan."),
        _p("live_max", "Max intensity (live)", "indicator", "float", unit="counts",
           group="Live", order=11, decimals=0, plottable=True, read_path=["max"],
           help="Brightest pixel (0..255, ROI) of the newest frame. LIVE status "
                "value, for panels, not for scan points."),
        _p("live_saturated", "Saturated (live)", "indicator", "bool", group="Live",
           order=12, read_path=["saturated"],
           help="True if the newest frame has a pixel at 255. LIVE status value."),
        _p("fps_measured", "Frames per second", "indicator", "float", unit="fps",
           group="Live", order=13, decimals=1, plottable=True, read_path=["fps_measured"],
           help="Frames actually received per second (smoothed) while live. LIVE "
                "status value."),
        _p("frames_received", "Frames", "indicator", "int", group="Live", order=14,
           min=0, read_path=["frames_received"],
           help="Frames received since the service started (a counter)."),

        # -- status ----------------------------------------------------------------------
        _p("connected", "Connected", "indicator", "bool", group="Status", order=1,
           read_path=["connected"],
           help="True while the camera (or its simulator) is open."),
        _p("model", "Model", "indicator", "string", group="Status", order=2,
           read_path=["model"], help="Camera model as reported by the uEye driver."),
        _p("serial", "Serial", "indicator", "string", group="Status", order=3,
           read_path=["serial"], help="Camera serial number as reported by the driver."),
        _p("width", "Sensor width", "indicator", "int", unit="px", group="Status",
           order=4, min=0, read_path=["width"], help="Frame width in pixels."),
        _p("height", "Sensor height", "indicator", "int", unit="px", group="Status",
           order=5, min=0, read_path=["height"], help="Frame height in pixels."),
        _p("color", "Colour", "indicator", "bool", group="Status", order=6,
           read_path=["color"],
           help="True if frames are delivered in RGB (a colour sensor); the "
                "detectors then use the mean of R, G and B."),
        _p("settings_pending", "Settings pending", "indicator", "bool", group="Status",
           order=7, read_path=["settings_pending"],
           help="True between a setting request and the moment it is sent to the "
                "camera (between two frames)."),
        _p("hw_error", "Error", "indicator", "string", group="Status", order=8,
           read_path=["hw_error"],
           help="Last hardware error message; empty when all is well. Stays set "
                "while grabs keep failing and clears at the first good frame."),
    ]

    # Bounds that are not known must not appear as NaN.
    for d in params:
        for k in ("min", "max"):
            if k in d and not (isinstance(d[k], (int, float)) and math.isfinite(d[k])):
                del d[k]

    label = ("uEye camera (simulated)" if simulated
             else f"IDS uEye {st.model or 'camera'}")
    manifest = {"schema": SCHEMA_VERSION, "module": "ueye", "label": label,
                "parameters": params}
    manifest["revision"] = manifest_revision(manifest)
    return manifest
