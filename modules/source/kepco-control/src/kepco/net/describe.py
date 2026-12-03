"""describe.py -- this service's self-description: what can be shown and driven.

The `describe` verb answers "what knobs do you have?" in a form generic enough
that a client can build a control panel for a module it has never heard of.

Two consumers, two projections of one source: the reconfigurable control screen
reads this manifest DIRECTLY (it wants buttons, their arguments, their danger
flags and the group/order layout hints), while scan-core projects it into
Settables and Gettables. Full contract: INSTRUMENT_MODULE_GUIDE.md section 6b.

THE RULE THAT KEEPS THIS HONEST: nothing here restates a value that lives
somewhere else. Every limit is looked up from cfg or from the brain when the
manifest is built, never copied into a literal.

THE SHAPE FOLLOWS THE MODE. In current mode the supply offers `current` (the
output, ramped) and `voltage_limit` (the compliance); in voltage mode it offers
`voltage` and `current_limit`. That is how the BOP itself works (manual sec.
4.1.1.1: the limit channel is the complementary quantity), and offering a knob
that does nothing in the present mode would be a lie. A mode change therefore
changes `revision`, and every status frame carries it as `describe_rev`, so a
client notices without polling the whole manifest.
"""

from __future__ import annotations

import json
import zlib

from ..config import MODES

#: Bumped only if the descriptor FORMAT changes in a way clients must notice.
SCHEMA_VERSION = 1


def _p(id, label, kind, type, *, unit="", group="", order=0, value=None,
       min=None, max=None, step=None, decimals=None, options=None,
       writable=None, plottable=False, read_path=None, scale=None, set=None,
       settle=None, args=None, danger=False, acquire=None, wait=None, help="",
       ramp=None, stream=None):
    """One descriptor. See INSTRUMENT_MODULE_GUIDE.md for the field contract."""
    d = {
        "id": id, "label": label, "kind": kind, "type": type,
        "unit": unit, "group": group, "order": order,
        "writable": (kind == "control") if writable is None else writable,
        "plottable": plottable,
        "read_path": read_path,      # keys/indices into the status dict, or None
    }
    for k, v in (("value", value), ("min", min), ("max", max), ("step", step),
                 ("decimals", decimals), ("options", options), ("scale", scale),
                 ("set", set), ("settle", settle), ("args", args),
                 ("acquire", acquire), ("wait", wait), ("help", help),
                 ("ramp", ramp), ("stream", stream)):
        if v is not None and v != "":
            d[k] = v
    if danger:
        d["danger"] = True
    return d


def manifest_revision(manifest: dict) -> int:
    """A checksum over the parts of the manifest a client must react to.

    Derived, not hand-bumped -- a counter someone has to remember to increment
    is a counter that will eventually be wrong. `value` is excluded on purpose:
    it changes many times a second and travels in the status stream anyway.
    """
    skeleton = [
        {k: v for k, v in p.items() if k != "value"}
        for p in manifest.get("parameters", [])
    ]
    blob = json.dumps(skeleton, sort_keys=True, separators=(",", ":"))
    return zlib.crc32(blob.encode("utf-8"))


def read_path(status: dict, path):
    """Resolve a descriptor's `read_path` against a status dict.

    A list of keys rather than a dotted string, because ids can contain dots.
    An int element indexes into a per-axis list.
    """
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


def _ramped(key: str) -> dict:
    """Settle rule for a RAMPED setpoint: arrived when the service has ADOPTED
    the new target (gotcha #2: right after the command the status still shows
    the old one) AND the ramp is over. Watching `ramping` alone would return at
    once on the frame from before the command."""
    return {"policy": "adopt_then_flag", "setpoint_key": key,
            "flag_key": "ramping", "invert": True}


#: Demagnetise argument ceilings (supply.demag refuses beyond them).
DEMAG_STEPS_MAX = 200
DEMAG_DWELL_MAX_S = 10.0


#: The sweep pace a client is offered first: 0.1 A/s -- gentle on a coil, a
#: 1 A row in 10 s.
SWEEP_RATE_DEFAULT_A_PER_S = 0.1


def _current_ramp(lim) -> dict:
    """The `ramp` block of the current (guide 6b, "Ramps"): the SERVICE
    walks the setpoint (softramp.py); a fly scan bins by the MEASURED current
    the worker streams (a coil lags the programmed value by L/R)."""
    lo, hi = sorted((float(lim.sweep_rate_min_A_per_s), float(lim.rate_max_A_per_s)))
    return {
        "kind": "software",
        "start": {"verb": "ramp_current", "args": {"to": "current_A",
                                                   "rate": "rate_A_per_s"}},
        "stop": {"verb": "ramp_stop"},
        "rate": {"unit": "A/s", "min": lo, "max": hi,
                 "default": max(lo, min(hi, SWEEP_RATE_DEFAULT_A_PER_S))},
        "readback": {"stream": {"group": "measure", "channel": "current"},
                     "measured": True},
        "done": {"key": "ramping", "id_key": "ramp_id"},
    }


def build_manifest(supply) -> dict:
    """The bipolar supply: ramped setpoints (adopt_then_flag on `ramping`),
    limits applied at once (echoes), and ACQUIRED measurements for a scan."""
    cfg = supply.cfg
    mode = supply.mode
    # The ANALOG interface (bop_analog.py) cannot do everything the GPIB card
    # can; describe says so instead of offering knobs that do nothing:
    # one mode only, no limit control, no output switch, and readings only
    # where a monitor input is wired.
    analog = getattr(supply, "interface", "gpib") == "analog"
    fixed = getattr(supply, "_fixed_mode", None)
    limit_prog = bool(getattr(supply, "_limit_prog", True))
    rb = getattr(supply, "readback", {"current": True, "voltage": True})

    def _unmeasured(q: str) -> str:
        return (f" NOT MEASURED on this setup: no {q} monitor input is wired "
                f"(hardware.analog_ai_{q}), so this stays null. The commanded "
                f"value is `Programmed now`.") if not rb.get(q, True) else ""
    ilo, ihi = supply.current_range()
    vlo, vhi = supply.voltage_range()
    lim = cfg.limits

    # DEMAGNETISE: the amplitude is in the mode's unit and swings both ways,
    # so the smaller side of the envelope is its ceiling. The wait timeout is
    # a ceiling too (it only matters when something hangs): the ramp time of
    # the longest run the arguments allow, at the present ramp rate.
    dunit = "A" if mode == "current" else "V"
    dlo, dhi = (ilo, ihi) if mode == "current" else (vlo, vhi)
    damax = max(0.0, min(abs(dlo), abs(dhi)))
    drate = float(cfg.ramp.rate_A_per_s if mode == "current" else cfg.ramp.rate_V_per_s)
    dseq = [0.0] + supply.demag_sequence(damax, DEMAG_STEPS_MAX)
    dtravel = sum(abs(b - a) for a, b in zip(dseq, dseq[1:]))
    demag_timeout = 60.0 + dtravel / max(1e-6, drate) + len(dseq) * DEMAG_DWELL_MAX_S

    acquire = {
        "group": "sample",
        "trigger_verb": "acquire",
        "target_key": "acq_id",
        "ready": {"policy": "adopt_then_flag", "setpoint_key": "acq_id",
                  "flag_key": "acquiring", "invert": True},
        "timeout_s": float(cfg.acquisition.timeout_s),
    }

    params = [
        _p("mode", "Mode", "control", "enum", group="Output", order=5,
           # the supply's own MODES tuple: open() refuses any other mode
           options=[fixed] if fixed else list(MODES), read_path=["mode"],
           set={"verb": "set_mode", "arg": "mode"},
           settle={"policy": "echoes", "key": "mode"},
           help=(f"What the supply regulates. Analog programming: fixed at "
                 f"{fixed}, set by the supply's own mode switch "
                 f"(hardware.analog_mode); the other mode is refused."
                 if fixed else
                 "What the supply regulates (current or voltage). Refused "
                 "while the output is on: switch it off first.")),
        _p("output", "Output", "control", "bool", group="Output", order=10,
           read_path=["output_request"],
           set={"verb": "set_output", "arg": "on"},
           settle=_ramped("output_request"),
           help=("Analog programming has no output switch. On: the service "
                 "drives the programming input, ramping from 0 to the "
                 "setpoint. Off: ramps to 0 and leaves 0 V on the input."
                 if analog else
                 "On: ramps from 0 to the setpoint. Off: ramps to 0, THEN "
                 "switches the output off.")),
    ]
    if mode == "current":
        params += [
            _p("current", "Current setpoint", "control", "float", unit="A",
               group="Output", order=20, decimals=4, step=0.01, plottable=True,
               min=ilo, max=ihi, read_path=["current_set_A"],
               set={"verb": "set_current", "arg": "current_A"},
               settle=_ramped("current_set_A"),
               # a CONTINUOUS SWEEP for fly scans (2026-10-10), current mode only
               ramp=_current_ramp(lim),
               help="Output current, A. Ramped at the current ramp rate. "
                    "Settled = ramp finished; a coil may still be catching up "
                    "if the supply sat at its voltage limit (see `at_limit`)."
                    + (f" Analog programming: range = AO clamp "
                       f"+-{cfg.hardware.analog_ao_limit_V:g} V x "
                       f"{cfg.hardware.analog_amps_per_volt:g} A/V (and cfg.limits)."
                       if analog else "")),
        ]
        if limit_prog:
            params += [
            _p("voltage_limit", "Voltage limit", "control", "float", unit="V",
               group="Output", order=30, decimals=3, step=0.1,
               min=0.0, max=supply.voltage_limit_max(),
               read_path=["voltage_limit_V"],
               set={"verb": "set_voltage_limit", "arg": "voltage_V"},
               settle={"policy": "echoes", "key": "voltage_limit_V", "tol": 1e-9},
               help="Compliance, V: the most voltage (either polarity) used "
                    "to drive the current. Applied at once, not ramped."),
            ]
    else:
        params += [
            _p("voltage", "Voltage setpoint", "control", "float", unit="V",
               group="Output", order=20, decimals=4, step=0.01, plottable=True,
               min=vlo, max=vhi, read_path=["voltage_set_V"],
               set={"verb": "set_voltage", "arg": "voltage_V"},
               settle=_ramped("voltage_set_V"),
               help="Output voltage, V. Ramped at the voltage ramp rate."
                    + (f" Analog programming: range = AO clamp "
                       f"+-{cfg.hardware.analog_ao_limit_V:g} V x "
                       f"{cfg.hardware.analog_volts_per_volt:g} V/V (and cfg.limits)."
                       if analog else "")),
        ]
        if limit_prog:
            params += [
            _p("current_limit", "Current limit", "control", "float", unit="A",
               group="Output", order=30, decimals=4, step=0.01,
               min=0.0, max=supply.current_limit_max(),
               read_path=["current_limit_A"],
               set={"verb": "set_current_limit", "arg": "current_A"},
               settle={"policy": "echoes", "key": "current_limit_A", "tol": 1e-9},
               help="Current limit, A: the most current (either polarity). "
                    "Applied at once."),
            ]

    params += [
        # ---- ramp -------------------------------------------------------------
        _p("ramp_rate_current", "Ramp rate (current mode)", "control", "float",
           unit="A/s", group="Ramp", order=10, decimals=4, step=0.01,
           min=1e-6, max=lim.rate_max_A_per_s, read_path=["ramp_rate_A_per_s"],
           set={"verb": "set_ramp", "arg": "rate_A_per_s"},
           settle={"policy": "echoes", "key": "ramp_rate_A_per_s", "tol": 1e-9},
           help="How fast the current setpoint (and the output on/off) is "
                "walked to its new value, in current mode."),
        _p("ramp_rate_voltage", "Ramp rate (voltage mode)", "control", "float",
           unit="V/s", group="Ramp", order=20, decimals=4, step=0.1,
           min=1e-6, max=lim.rate_max_V_per_s, read_path=["ramp_rate_V_per_s"],
           set={"verb": "set_ramp", "arg": "rate_V_per_s"},
           settle={"policy": "echoes", "key": "ramp_rate_V_per_s", "tol": 1e-9},
           help="How fast the voltage setpoint (and the output on/off) is "
                "walked to its new value, in voltage mode."),
        _p("ramp_enabled", "Ramp enabled", "control", "bool", group="Ramp",
           order=30, read_path=["ramp_enabled"],
           set={"verb": "set_ramp", "arg": "enabled"},
           settle={"policy": "echoes", "key": "ramp_enabled"}, danger=True,
           help="Off = setpoints are applied as STEPS. Never with a coil."),
        _p("programmed", "Programmed now", "indicator", "float",
           unit="A" if mode == "current" else "V", group="Ramp", order=40,
           decimals=4, plottable=True, read_path=["programmed"],
           help="Where the ramp is: the value COMMANDED on the main channel "
                "right now (A or V; not a measurement)."),
        _p("ramping", "Ramping", "indicator", "bool", group="Ramp", order=50,
           read_path=["ramping"],
           help="True while the setpoint is still being walked to its target "
                "(a scan waits for this to end)."),

        # ---- measurement: latched (scan) and live (panel) ----------------------
        _p("measured_voltage", "Measured voltage", "indicator", "float", unit="V",
           group="Measurement", order=10, decimals=4,
           read_path=["sample", "voltage_V"], acquire=acquire,
           help="Output voltage, V: mean of fresh readings latched by "
                "`acquire` (safe in a scan)." + _unmeasured("voltage")),
        _p("measured_current", "Measured current", "indicator", "float", unit="A",
           group="Measurement", order=11, decimals=5,
           read_path=["sample", "current_A"], acquire=acquire,
           help="Output current, A: mean of fresh readings latched by "
                "`acquire` (safe in a scan)." + _unmeasured("current")),
        _p("measured_voltage_std", "Measured voltage std. dev.", "indicator",
           "float", unit="V", group="Measurement", order=12, decimals=5,
           read_path=["sample", "voltage_std_V"], acquire=acquire,
           help="Standard deviation of the readings behind Measured voltage "
                "(fresh, same acquisition)."),
        _p("measured_current_std", "Measured current std. dev.", "indicator",
           "float", unit="A", group="Measurement", order=13, decimals=6,
           read_path=["sample", "current_std_A"], acquire=acquire,
           help="Standard deviation of the readings behind Measured current "
                "(fresh, same acquisition)."),
        _p("acq_readings", "Readings per acquisition", "control", "int",
           group="Measurement", order=5, step=1, min=1, max=1000,
           read_path=["acq_readings"],
           set={"verb": "set_acquisition", "arg": "readings"},
           settle={"policy": "echoes", "key": "acq_readings", "tol": 0.5},
           help="How many fresh readings one Acquire averages."),
        _p("acquire", "Acquire sample", "action", "action", group="Measurement",
           order=1, wait={"target_key": "acq_id", "ready": acquire["ready"],
                          "timeout_s": acquire["timeout_s"]},
           help="Wait the settle time, average fresh readings, latch them."),
        _p("acquiring", "Acquiring", "indicator", "bool", group="Measurement",
           order=2, read_path=["acquiring"],
           help="True while an acquisition is still collecting readings."),
        # A counter from 0 that only goes up: min=0 is a promise the code
        # keeps (scan-core picks the storage from it, developer notes 4b). No
        # max: it is unbounded in principle.
        _p("acq_id", "Acquisition #", "indicator", "int", group="Measurement",
           order=3, min=0, read_path=["acq_id"],
           help="Number of the latest acquisition; a scan waits for its own number."),
        _p("live_voltage", "Voltage (live)", "indicator", "float", unit="V",
           group="Live", order=10, decimals=4, plottable=True,
           read_path=["voltage_V"],
           # every measurement, for fly scans (one group: one start/read/stop)
           stream={"group": "measure", "channel": "voltage"},
           help="Measured output voltage, V: last status value, for panels "
                "and fly scans, not for scan points (use Measured voltage for "
                "a fresh reading)." + _unmeasured("voltage")),
        _p("live_current", "Current (live)", "indicator", "float", unit="A",
           group="Live", order=11, decimals=5, plottable=True,
           read_path=["current_A"],
           stream={"group": "measure", "channel": "current"},
           help="Measured output current, A: last status value, for panels "
                "and fly scans, not for scan points (use Measured current for "
                "a fresh reading)." + _unmeasured("current")),
        _p("sweeping", "Sweeping", "indicator", "bool", group="Ramp", order=55,
           read_path=["sweeping"],
           help="True while a current sweep (ramp_current) walks the setpoint."),
        _p("power", "Power", "indicator", "float", unit="W", group="Live",
           order=12, decimals=3, plottable=True, read_path=["power_W"],
           help="V*I. Negative = the supply is SINKING power (quadrants II/IV)."),
        _p("at_limit", "At limit", "indicator", "bool", group="Live", order=13,
           read_path=["at_limit"],
           help="The limit channel has taken over: the setpoint is not reached."
                + (" Analog programming: the limit is the front panel's and "
                   "unknown here, so this stays False." if not limit_prog else "")),

        # ---- safety -------------------------------------------------------------
        # the SAFETY verbs as buttons (control.py: a viewer may always send
        # them), so the suite's Control tab offers them to a viewer too
        _p("output_off", "Output off (ramp down)", "action", "action",
           group="Safety", order=0,
           help="Ramp to zero, then switch the output off (the normal way, "
                "right for a coil). Allowed for anyone, also a viewer."),
        _p("output_off_now", "Output off NOW (no ramp)", "action", "action",
           group="Safety", order=1, danger=True,
           help="Emergency only: switches off without ramping. With a coil "
                "attached the supply must absorb its stored energy."),
        _p("ramp_stop", "Stop the sweep", "action", "action", group="Safety",
           order=3,
           help="End a current sweep (ramp_current) where it is. Allowed for "
                "anyone, also a viewer: it only stops something moving."),
        _p("demag_abort", "Stop demagnetise", "action", "action", group="Safety",
           order=4,
           help="End a demagnetise and ramp to 0 (the output stays as it is). "
                "Allowed for anyone, also a viewer: it only takes the field away."),

        # ---- demagnetise ----------------------------------------------------------
        _p("demag", "Demagnetise", "action", "action", group="Demagnetise",
           order=0, danger=True,
           args=[{"name": "amplitude", "label": "Start amplitude", "type": "float",
                  "unit": dunit, "default": round(min(damax, 2.0), 4),
                  "min": 0.0, "max": damax},
                 {"name": "steps", "label": "Steps", "type": "int",
                  "default": 20, "min": 2, "max": DEMAG_STEPS_MAX},
                 {"name": "dwell_s", "label": "Hold per step", "type": "float",
                  "unit": "s", "default": 0.5, "min": 0.0, "max": DEMAG_DWELL_MAX_S}],
           wait={"target_key": "demag_id",
                 "ready": {"policy": "adopt_then_flag", "setpoint_key": "demag_id",
                           "flag_key": "demagnetising", "invert": True},
                 "check": {"key": "demag_result", "equals": "OK"},
                 "timeout_s": round(demag_timeout, 1)},
           help=f"Demagnetise the magnet: setpoints of alternating sign and "
                f"linearly decaying size (+A, -A(1-1/N), ... ) down to 0 {dunit}, "
                f"each reached with the ordinary ramp and held for the hold "
                f"time. Switches the output on if it is off, and off again at "
                f"the end. Any other setpoint, output off or a sweep cancels it."),
        _p("demagnetising", "Demagnetising", "indicator", "bool",
           group="Demagnetise", order=1, read_path=["demagnetising"],
           help="True while a demagnetise runs (a scan routine waits for it)."),
        _p("demag_step", "Demagnetise step", "indicator", "int",
           group="Demagnetise", order=2, min=0, read_path=["demag_step"],
           help="Setpoints of the current (or last) demagnetise done so far."),
        _p("demag_id", "Demagnetise #", "indicator", "int", group="Demagnetise",
           order=3, min=0, read_path=["demag_id"],
           help="Number of the latest demagnetise; a scan waits for its own number."),
        _p("demag_result", "Demagnetise result", "indicator", "string",
           group="Demagnetise", order=4, read_path=["demag_result"],
           help="How the latest demagnetise ended: 'OK', 'running', or "
                "'cancelled: <why>'."),
        _p("output_state", "Output switch", "indicator", "bool", group="Safety",
           order=2, read_path=["output"],
           help=("Analog programming: True while the service drives the "
                 "programming input; False = 0 V on it (there is no switch)."
                 if analog else
                 "The output switch as the supply reports it (the Output "
                 "control is the request; this is the actual state).")),
        _p("output_unknown", "Output unknown", "indicator", "bool",
           group="Safety", order=4, read_path=["output_unknown"],
           help="True after start on the analog interface: an NI analog "
                "output cannot be read back, so the value on the programming "
                "input is ASSUMED 0 until the service writes its first "
                "setpoint. Always False on GPIB."),

        # ---- status ---------------------------------------------------------------
        _p("connected", "Connected", "indicator", "bool", group="Status",
           order=1, read_path=["connected"],
           help="True while the service has a working link to the supply."),
        _p("idn", "Instrument", "indicator", "string", group="Status", order=2,
           read_path=["idn"],
           help="Identification string the instrument reports."),
        _p("hw_error", "Hardware error", "indicator", "string", group="Status",
           order=3, read_path=["hw_error"],
           help="Last hardware error text; empty when all is well."),
    ]
    manifest = {"schema": SCHEMA_VERSION, "module": "kepco",
                "label": "Bipolar power supply", "parameters": params}
    manifest["revision"] = manifest_revision(manifest)
    return manifest
