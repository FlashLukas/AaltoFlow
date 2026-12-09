"""describe.py -- this service's self-description: what can be shown and driven.

Contract: INSTRUMENT_MODULE_GUIDE.md section 6b. Nothing here restates a value
that lives elsewhere -- options come from tables.py, numbers from cfg and the
live state, when the manifest is built.

What is special about the Signaloc's manifest:

1. THE MEASUREMENT IS AN ACQUISITION (the hf2 / sr830 design). The detectors a
   scan records (x, y, r, theta, dc, frequency, overload) read the LATCHED
   sample and share ONE `acquire` block: trigger `acquire`, then wait until
   status shows THAT id with `acquiring` false (`target_key`, gotcha #17).
   The same quantities appear as `live_*` indicators for a front panel:
   fresh, NOT settled.

2. GAIN, TIME CONSTANT AND REFERENCE ARE ENUMS THAT MAY BE UNKNOWN. The
   instrument cannot report them, so until someone sets them their status
   value is null ("no value now"). scan-core registers enums read-only; the
   control screen shows drop-downs.

3. AUTOPHASE AND CALIBRATE ARE SCAN-ROUTINE ACTIONS. Each carries a `wait`
   block keyed on the run number it returns ("autophase before the scan" waits
   until THAT run has shifted the phase, let the filter settle and checked).
"""

from __future__ import annotations

import json
import zlib

from .. import tables

#: Bumped only if the descriptor FORMAT changes in a way clients must notice.
SCHEMA_VERSION = 1


def _p(id, label, kind, type, *, unit="", group="", order=0, value=None,
       min=None, max=None, step=None, decimals=None, options=None,
       writable=None, plottable=False, read_path=None, scale=None, set=None,
       settle=None, args=None, danger=False, acquire=None, stream=None,
       wait=None, help=""):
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
                 ("acquire", acquire), ("stream", stream), ("wait", wait),
                 ("help", help)):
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
    """Resolve a descriptor's `read_path` (a list of keys / indices)."""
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


def _enum(id, label, group, order, options, status_key, verb, arg, help=""):
    """An enum control that reads back from `status_key` and is set by `verb`."""
    return _p(id, label, "control", "enum", group=group, order=order,
              options=list(options), read_path=[status_key],
              set={"verb": verb, "arg": arg}, help=help)


def build_manifest(lockin) -> dict:
    cfg = lockin.cfg
    acq = cfg.acquisition
    tc_now = lockin.tc_for_settle_s()

    # One acquisition, shared by every scan detector.
    acquire = {
        "group": "sample",
        "trigger_verb": "acquire",
        "target_key": "acq_id",
        "ready": {"policy": "adopt_then_flag", "setpoint_key": "acq_id",
                  "flag_key": "acquiring", "invert": True},
        "timeout_s": acq.timeout_s,
    }
    unknown = (" The Signaloc cannot report this setting, so the service writes the "
               "value of its .ini at start; empty in the .ini = not written, and it "
               "reads empty (unknown) until set from here.")

    params = []
    G = "Settings"
    params += [
        _enum("gain", "AC gain", G, 1, tables.GAIN_LABELS, "gain", "set_gain", "gain",
              help="Gain of the AC input stage, 0..15 dB. Too much overloads (the "
                   "overload lamp); X, Y, R are reported as the instrument outputs "
                   "them, i.e. they scale with this gain." + unknown),
        _enum("time_constant", "Time constant", G, 2, tables.TC_LABELS, "time_constant",
              "set_time_constant", "time_constant",
              help="Output filter time constant. A scan point waits several of these "
                   "(see Settle time)." + unknown),
        _enum("reference", "Reference", G, 3, tables.REF_LABELS, "reference",
              "set_reference", "reference",
              help="Which harmonic of the PEM reference is detected: 1f (~50 kHz) or "
                   "2f (~100 kHz)." + unknown),
        _p("phase", "Reference phase", "control", "float", unit="deg", group=G, order=4,
           min=-180.0, max=180.0, decimals=2, step=tables.DEG_PER_STEP,
           read_path=["phase_deg"],
           set={"verb": "set_phase", "arg": "phase_deg"},
           settle={"policy": "echoes", "key": "phase_set_deg", "tol": 0.01},
           help="Phase of the reference, degrees, read back from the instrument "
                "(4096 steps per turn, 0.088 deg). X and Y rotate with it; Autophase "
                "sets it so the signal lies on +X."),
        _p("tc_s", "Time constant used (s)", "indicator", "float", unit="s", group=G,
           order=10, decimals=3, read_path=["tc_s"],
           help="The time constant the settle wait is computed from, s: the one set, "
                "or acquisition.assumed_time_constant while it is unknown."),
        _p("tc_known", "Time constant known", "indicator", "bool", group=G, order=11,
           read_path=["tc_known"],
           help="True once the time constant has been set from here; False = the "
                "settle wait uses the configured assumption."),
        _p("settle", "Settle time", "indicator", "float", unit="ms", group=G, order=12,
           decimals=1, scale=1e-3, read_path=["settle_s"],
           help=f"Time to reach {acq.settle_percent:g} % of a step with this time "
                f"constant and an assumed filter of order {lockin.order()}: what "
                f"`acquire` waits before it reads."),
        _p("harmonic", "Detected harmonic", "indicator", "int", group=G, order=13,
           min=1, max=2, read_path=["harmonic"],
           help="1 or 2: the reference setting as a number; empty while unknown."),
    ]

    G = "Reference input"
    params += [
        _p("live_freq", "Reference frequency (live)", "indicator", "float", unit="Hz",
           group=G, order=1, decimals=1, plottable=True, read_path=["live", "freq_Hz"],
           help="LIVE frequency at the reference input (the PEM frequency), Hz. "
                "Empty when there is no reference signal."),
        _p("ref_ok", "Reference present", "indicator", "bool", group=G, order=2,
           read_path=["ref_ok"],
           help="True while the instrument counts a reference frequency; False = "
                "no reference at its input (the PEM is off or unplugged)."),
        _p("detect_freq", "Detection frequency", "indicator", "float", unit="Hz",
           group=G, order=3, decimals=1, read_path=["detect_freq_Hz"],
           help="Reference frequency x the detected harmonic, Hz: what is "
                "demodulated. Empty while the reference setting is unknown."),
    ]

    # -- measurement: latched (scan) and live (panel) -----------------------------------
    G = "Measurement"
    measured = (("x", "X", "V", "x", 6, "in-phase output"),
                ("y", "Y", "V", "y", 6, "quadrature output"),
                ("r", "R", "V", "r", 6, "magnitude sqrt(X^2 + Y^2)"),
                ("theta", "Theta", "deg", "theta_deg", 2,
                 "phase atan2(Y, X), -180..180 deg"),
                ("dc", "DC", "V", "dc", 5, "DC level of the detector signal (the "
                                            "average intensity a PEM signal rides on)"))
    for j, (pid, label, u, key, dec, what) in enumerate(measured):
        params.append(_p(
            pid, label, "indicator", "float", unit=u, group=G, order=100 + j,
            decimals=dec, read_path=["sample", key], acquire=acquire,
            stream={"group": "demod", "channel": pid},
            help=f"{label}: {what}, {u} (RMS for X, Y, R). A FRESH reading: settled "
                 f"and latched by `acquire`, safe to record in a scan (streamed "
                 f"continuously in a fly scan)."))
        params.append(_p(
            f"live_{pid}", f"{label} (live, unsettled)", "indicator", "float", unit=u,
            group="Live", order=200 + j, decimals=dec, plottable=True,
            read_path=["live", key],
            help=f"LIVE {label}: {what}, {u}, as the lock-in shows it now -- not "
                 f"waited for the filter to settle. For panels, not for scan points."))
    params += [
        _p("frequency", "Reference frequency (sample)", "indicator", "float", unit="Hz",
           group=G, order=110, decimals=1, read_path=["sample", "freq_Hz"],
           acquire=acquire,
           help="Reference (PEM) frequency averaged over the sample, Hz. A fresh "
                "reading; empty if there was no reference during the sample."),
        _p("overload", "Overload during sample", "indicator", "bool", group=G, order=111,
           read_path=["sample", "overload"], acquire=acquire,
           help="True if the instrument flagged an overload at any time while the "
                "sample settled or averaged: that point is not to be trusted."),
        _p("live_overload", "Overload (live)", "indicator", "bool", group="Live",
           order=210, read_path=["overload"],
           help="LIVE overload flag of the last reading (the '!' reply): the signal "
                "is too large for the gain."),
        _p("acquire", "Acquire sample", "action", "action", group=G, order=1,
           help="Wait the settle time, average, and latch one sample."),
        _p("acquiring", "Acquiring", "indicator", "bool", group=G, order=2,
           read_path=["acquiring"],
           help="True while an acquisition (settle + averaging) is running."),
        # counters that start at 0 and only count up: min=0 is a promise
        _p("acq_id", "Acquisition #", "indicator", "int", group=G, order=3,
           min=0, read_path=["acq_id"],
           help="Running number of the latest acquisition; a scan waits for the "
                "number it triggered."),
    ]

    # -- actions ----------------------------------------------------------------------
    wait = {"target_key": "auto_id",
            "ready": {"policy": "adopt_then_flag", "setpoint_key": "auto_id",
                      "flag_key": "auto_busy", "invert": True},
            "timeout_s": max(30.0, 4.0 * lockin.settle_time_s()
                             + 6.0 * float(cfg.autophase.average_tc) * tc_now + 10.0)}
    params += [
        _p("autophase", "Autophase", "action", "action", group="Actions", order=1,
           wait=wait,
           help="Measure theta, shift the reference phase so the signal lies on +X "
                "(Y -> 0, X > 0), wait for the filter and check. Finished once "
                "checked; the result is in Last action result."),
        _p("calibrate", "Calibrate", "action", "action", group="Actions", order=2,
           wait=wait,
           help="The Signaloc's own calibration (command m, ~0.5 s). Never sent at "
                "start; the phase is read back afterwards."),
        _p("auto_busy", "Action running", "indicator", "bool", group="Actions",
           order=10, read_path=["auto_busy"],
           help="True while autophase or calibrate is running."),
        _p("auto_id", "Action run #", "indicator", "int", group="Actions", order=11,
           min=0, read_path=["auto_id"],
           help="Running number of the latest action; a scan waits for the number "
                "it triggered."),
        _p("auto_note", "Last action result", "indicator", "string", group="Actions",
           order=12, read_path=["auto_note"],
           help="Text result of the last autophase / calibrate (or why it failed)."),
        _p("connected", "Connected", "indicator", "bool", group="Status",
           order=1, read_path=["connected"],
           help="True if the lock-in is open and answering."),
        _p("idn", "Instrument", "indicator", "string", group="Status", order=2,
           read_path=["idn"], help="Which instrument and port this service drives."),
        _p("hw_error", "Hardware error", "indicator", "string", group="Status",
           order=3, read_path=["hw_error"],
           help="Last hardware error (no reply, malformed reply); empty when the "
                "last reading succeeded."),
    ]

    manifest = {"schema": SCHEMA_VERSION, "module": "signaloc",
                "label": "Lock-in amplifier (Signaloc 2100)", "parameters": params}
    manifest["revision"] = manifest_revision(manifest)
    return manifest
