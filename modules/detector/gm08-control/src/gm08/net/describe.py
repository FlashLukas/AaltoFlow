"""describe.py -- the GM08's self-description: what can be shown and driven.

Contract: INSTRUMENT_MODULE_GUIDE.md section 6b. The meter is READ ONLY here
except its range: units, mode and probe are indicators (set them on the
meter's own keys); `range_set` is the one control that changes the meter.
The other controls are this module's own acquisition settings.

What is dynamic (it changes `revision`, carried by every status frame as
`describe_rev`, so clients re-fetch): the field detectors' label and help
name what they report (DC field, AC field, a peak, a held reading), which
follows the meter's MODE -- a meter left in AC mode must not look like a DC one.

Every field is in mT on the wire.

The scan detectors (`field`, `field_std`) read the LATCHED sample and carry an
`acquire` block: trigger `acquire`, then wait until status shows that
acquisition's id with `acquiring` false. `live_field` is for panels only.
"""

from __future__ import annotations

import json
import math
import zlib

from ..backends.base import MODES, UNITS

#: Bumped only if the descriptor FORMAT changes in a way clients must notice.
SCHEMA_VERSION = 1


def _p(id, label, kind, type, *, unit="", group="", order=0, value=None,
       min=None, max=None, step=None, decimals=None, options=None,
       writable=None, plottable=False, read_path=None, scale=None, set=None,
       settle=None, args=None, danger=False, acquire=None, wait=None,
       help=""):
    """One descriptor. See INSTRUMENT_MODULE_GUIDE.md for the field contract."""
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
                 ("acquire", acquire), ("wait", wait), ("help", help)):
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


def _finite_or_none(v):
    return v if isinstance(v, (int, float)) and math.isfinite(v) else None


def build_manifest(meter) -> dict:
    cfg = meter.cfg
    lim = cfg.limits
    st = meter.status()
    quantity = meter.quantity()
    kind = {"dc": "DC", "ac": "AC"}.get(st.mode, st.mode)

    acquire = {
        "group": "sample",
        "trigger_verb": "acquire",
        "target_key": "acq_id",
        "ready": {"policy": "adopt_then_flag", "setpoint_key": "acq_id",
                  "flag_key": "acquiring", "invert": True},
        # settle wait + readings + the configured margin (acquire_timeout_s)
        "timeout_s": round(meter.acquire_timeout_s(), 3),
    }

    params = [
        # -- measurement: latched (scan) and live (panel) -------------------------
        _p("field", f"Field ({kind})", "indicator", "float", unit="mT",
           group="Measurement", order=10, decimals=5,
           read_path=["sample", "field_mT"], acquire=acquire,
           help=f"Magnetic flux density at the sample, mT: the meter's reading x "
                f"the field factor ({st.field_factor:g}; 1 = the probe's own "
                f"reading), averaged over fresh readings latched by `acquire` (taken "
                f"after the settling wait), safe to record in a scan. Reports the "
                f"{quantity}, as the meter's mode says."),
        _p("field_std", f"Field std. dev. ({kind})", "indicator", "float", unit="mT",
           group="Measurement", order=11, decimals=5,
           read_path=["sample", "std_mT"], acquire=acquire,
           help=f"Standard deviation of the readings in that acquisition, mT "
                f"({quantity}, x the field factor like the field); 0 for a single "
                f"reading. A fresh value per acquisition."),
        _p("acquire", "Acquire sample", "action", "action", group="Measurement",
           order=1,
           help="Average the next fresh readings (after the settling wait) and "
                "latch the result as the field sample."),
        _p("acquiring", "Acquiring", "indicator", "bool", group="Measurement",
           order=2, read_path=["acquiring"],
           help="True while an acquisition is waiting out the settling time and "
                "averaging. Scans wait for it to clear. Live status value."),
        # A counter from 0 that only goes up: min=0 is a promise the code
        # keeps (scan-core picks the storage from it, developer notes 4b).
        _p("acq_id", "Acquisition #", "indicator", "int", group="Measurement",
           order=3, min=0, read_path=["acq_id"],
           help="Number of the latest acquisition; counts up. A scan waits for "
                "the number it triggered. Live status value."),
        _p("acq_readings", "Readings per acquisition", "control", "int",
           group="Measurement", order=5, step=1,
           min=lim.readings_min, max=lim.readings_max,
           read_path=["acq_readings"],
           set={"verb": "set_acquisition", "arg": "readings"},
           settle={"policy": "echoes", "key": "acq_readings", "tol": 0.5},
           help="How many fresh readings an acquisition averages (a reading "
                "takes ~0.27 s on the GM08). This module's setting, not the meter's."),
        _p("settle_s", "Settling wait", "control", "float", unit="s",
           group="Measurement", order=6, decimals=2, min=0.0, max=lim.settle_max_s,
           read_path=["settle_s"],
           set={"verb": "set_acquisition", "arg": "settle_s"},
           settle={"policy": "echoes", "key": "settle_s", "tol": 1e-6},
           help="Seconds after the acquire trigger before readings count, so "
                "the meter has followed a field step. This module's setting."),

        _p("live_field", f"Field ({kind}, live)", "indicator", "float", unit="mT",
           group="Live", order=20, decimals=5, plottable=True,
           read_path=["field_mT"],
           help=f"Magnetic flux density at the sample as read now, mT ({quantity}): "
                f"the meter's reading x the field factor. LIVE status value for "
                f"panels and plots, not for scan points."),
        _p("meter_field", f"Meter reading ({kind}, live)", "indicator", "float",
           unit="mT", group="Live", order=25, decimals=5,
           read_path=["meter_field_mT"],
           help="What the meter itself reads at the probe, mT, WITHOUT the zero "
                "offset and the field factor (the display value converted to mT). LIVE status value, "
                "for checking the factor against the meter."),
        _p("field_factor", "Field factor", "indicator", "float",
           group="Calibration", order=1, decimals=4, read_path=["field_factor"],
           help="Dimensionless multiplier from the probe to the sample: every field "
                "this module reports = the meter's reading x this factor (1 = the "
                "probe's own reading; for a probe off the magnet's centre). This "
                "module's setting (Settings > Calibration), never the meter's."),
        _p("field_offset", "Zero offset (this range)", "indicator", "float",
           unit="mT", group="Calibration", order=2, decimals=5,
           read_path=["field_offset_mT"],
           help="The zero offset subtracted from the latest reading, mT: the meter's "
                "reading at zero field on the range that reading was taken on "
                "(one offset per range, Settings > Calibration, 'Acquire offset "
                "now'). Field = (meter reading - this) x the field factor. 0 in AC "
                "modes. LIVE status value; this module's correction, never the "
                "meter's own null."),
        _p("measured_field", "DC field (live, valid only)", "indicator", "float",
           unit="mT", group="Live", order=21, decimals=5,
           read_path=["measured_field_mT"],
           help="The live DC field at the sample in mT (x the field factor), empty "
                "when the meter is not in DC mode, in overload or not answering: what "
                "another instrument may file as 'the field'. LIVE status value."),
        _p("display_value", "Meter shows", "indicator", "float", group="Live",
           order=22, decimals=6, read_path=["value"],
           help="The same reading in the unit the meter's display uses (see "
                "'Meter unit'): tesla, gauss, A/m or oersted. LIVE status value."),
        _p("raw", "Raw count", "indicator", "int", group="Live", order=23,
           read_path=["raw"],
           help="The meter's raw signed 16-bit count before scaling (one count = "
                "the resolution below). LIVE status value, for checking the decoding."),
        _p("quantity", "Reading is", "indicator", "string", group="Live", order=19,
           read_path=["quantity"],
           help="What the field readings are (DC field, AC field, a peak, a held "
                "reading), following the meter's mode."),
        _p("flag", "Reading flag", "indicator", "string", group="Live", order=24,
           read_path=["flag"],
           help="'overload' when the count is pinned at the end of its range "
                "(field above the meter's range); empty when the reading is good."),

        # -- the meter's settings: read, never set ------------------------------------
        _p("mode", "Meter mode", "indicator", "enum", group="Meter", order=10,
           options=list(MODES), read_path=["mode"],
           help="The meter's measurement mode, read from it: dc (static field), "
                "dc_peak, ac, ac_max, ac_peak, hold. Set on the meter's keys."),
        _p("unit", "Meter unit", "indicator", "enum", group="Meter", order=20,
           options=list(UNITS), read_path=["unit"],
           help="The unit on the meter's display (T, G, A/m, Oe). Readings on the "
                "wire are always mT. Set on the meter's keys."),
        _p("range", "Meter range", "indicator", "int", group="Meter", order=30,
           min=0, max=3, read_path=["range"],
           help="The meter's range number 0..3 (0 = coarsest), read with every "
                "reading. Set on the meter's keys."),
        # the ONE setting of the meter this module changes (Lukas, 2026-12-03)
        _p("range_set", "Meter range setting", "control", "enum", group="Meter",
           order=29, options=["auto", "0", "1", "2", "3"],
           read_path=["range_setting"],
           set={"verb": "set_range", "arg": "range"},
           settle={"policy": "echoes", "key": "range_setting"},
           help="Set the meter's range: 0 (coarsest, 1 count = 1 mT with a "
                "transverse Hall probe in tesla) .. 3 (finest, 1 uT), or auto "
                "(the meter picks: it starts on range 0 and steps to the finest "
                "range that fits within ~3 s; readings meanwhile are right but "
                "coarser). Read back from the range byte of the next readings. "
                "The only setting of the meter this module changes."),
        _p("auto_range", "Auto range", "indicator", "bool", group="Meter",
           order=31, read_path=["auto_range"],
           help="True when the meter picks its range itself (as read from it)."),
        _p("resolution", "Resolution", "indicator", "float", unit="mT",
           group="Meter", order=32, decimals=6, read_path=["resolution_mT"],
           help="What one count (the last digit) is worth on the present range, mT."),
        _p("full_scale", "Measuring range", "indicator", "float", unit="mT",
           group="Meter", order=33, decimals=3, read_path=["full_scale_mT"],
           help="The largest field (+-) the present range measures, mT, at the "
                "meter (before the field factor): 3000 counts x one count -- "
                "3 T, 300 mT, 30 mT, 3 mT on ranges 0..3 with a transverse Hall "
                "probe. LIVE status value."),

        _p("probe", "Probe", "indicator", "string", group="Probe", order=1,
           read_path=["probe"],
           help="The probe code the meter reports: T / A = Hall transverse / axial, "
                "lT / lA = low-field Hall, fT / fA = fluxgate."),
        _p("probe_desc", "Probe type", "indicator", "string", group="Probe",
           order=2, read_path=["probe_desc"],
           help="The probe code in words."),
        _p("reread_probe", "Re-read probe and mode", "action", "action",
           group="Probe", order=3, wait={"ready": {"policy": "immediate"}},
           help="Ask the meter again which probe is plugged in and which mode it "
                "is in (after swapping the probe). Changes nothing on the meter."),

        # -- status -------------------------------------------------------------------
        _p("connected", "Connected", "indicator", "bool", group="Status",
           order=1, read_path=["connected"],
           help="True while the GM08 (or its simulator) is connected."),
        _p("idn", "Instrument", "indicator", "string", group="Status", order=2,
           read_path=["idn"],
           help="Which instrument this is (USB ids and firmware code)."),
        _p("hw_error", "Hardware error", "indicator", "string", group="Status",
           order=4, read_path=["hw_error"],
           help="Last hardware error message; empty when all is well."),
        _p("read_ms", "Reading time", "indicator", "float", unit="ms",
           group="Status", order=5, decimals=0, read_path=["read_ms"],
           help="How long the last reading took over USB, ms (~270 ms on the GM08)."),
    ]

    # Bounds that are not known must not appear as NaN.
    for d in params:
        for k in ("min", "max"):
            if k in d and _finite_or_none(d[k]) is None:
                del d[k]

    manifest = {"schema": SCHEMA_VERSION, "module": "gm08",
                "label": "Gaussmeter GM08", "parameters": params}
    manifest["revision"] = manifest_revision(manifest)
    return manifest
