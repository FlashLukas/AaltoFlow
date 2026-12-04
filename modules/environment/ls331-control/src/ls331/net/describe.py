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

The setpoint limits are the configured safety envelope (they change when
limits change; `revision` travels in every status frame as `describe_rev`, so
a client notices without polling the whole manifest). The STREAM channel a
loop's sweep is binned by follows the loop's control input, so changing the
input also moves the revision.
"""

from __future__ import annotations

import json
import math
import zlib

from ..backends.base import HEATER_FAULTS, READING_STATES, ZONE_COUNT
from ..config import (CONTROL_MODES, D_RANGE, HEATER_RANGES, I_RANGE, INPUTS, LOOPS,
                      MOUT_RANGE, P_RANGE)

#: Bumped only if the descriptor FORMAT changes in a way clients must notice.
SCHEMA_VERSION = 1

#: The sweep pace a client is offered first, K/s: 1 K/min.
SWEEP_RATE_DEFAULT_K_PER_S = 1.0 / 60.0

#: the stream group every temperature reading is recorded in (fly scans)
STREAM_GROUP = "temperature"


def _p(id, label, kind, type, *, unit="", group="", order=0, value=None,
       min=None, max=None, step=None, decimals=None, options=None,
       writable=None, plottable=False, read_path=None, scale=None, set=None,
       settle=None, timeout_s=None, args=None, wait=None, danger=False, help="",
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
                 ("set", set), ("settle", settle), ("timeout_s", timeout_s),
                 ("args", args), ("wait", wait), ("ramp", ramp), ("stream", stream),
                 ("help", help)):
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
    """Resolve a descriptor's `read_path` against a status dict (a list of keys,
    not a dotted string, so ids with dots stay unambiguous)."""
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




def settle_timeout(cfg) -> int:
    """How long a scan may wait for one temperature point, in seconds.

    scan-core's default is 60 s; a cryostat can need far longer, above all
    when COOLING, which no heater can do: the stage only drifts towards the
    bath, slower and slower. So the timeout is DERIVED -- the whole setpoint
    range at the configured pessimistic rate, with a 50 % margin, plus the
    hold time and a fixed allowance for the final approach -- never typed in."""
    t, lim = cfg.temperature, cfg.limits
    rate = max(float(t.slowest_rate_K_per_min), 1e-3) / 60.0
    span = max(0.0, float(lim.setpoint_max_K) - float(lim.setpoint_min_K))
    return round(1.5 * span / rate + float(t.stable_time_s) + 300.0)


def _input_params(inp: str) -> list:
    k = inp.lower()
    g = f"Input {inp}"
    return [
        _p(f"temperature_{k}", f"Temperature {inp}", "indicator", "float", unit="K",
           group=g, order=10, decimals=3, plottable=True,
           read_path=[f"temperature_{k}_K"],
           stream={"group": STREAM_GROUP, "channel": f"temperature_{k}"},
           help=f"Sensor input {inp} in kelvin (KRDG?), the LIVE value of the last "
                f"poll (every poll_s, faster during a sweep) -- not a fresh reading "
                f"taken for the scan point. NaN when the 331 flags the reading "
                f"(see Reading {inp}). Also streamed for fly scans."),
        _p(f"sensor_{k}", f"Sensor units {inp}", "indicator", "float", unit="",
           group=g, order=20, decimals=5, plottable=True,
           read_path=[f"sensor_{k}"],
           help=f"Raw reading of input {inp} in the sensor's own units (SRDG?): volts "
                "for a diode, ohms for a resistance thermometer. Live value of the "
                "last poll; NaN when the units reading is invalid."),
        _p(f"slope_{k}", f"Slope {inp}", "indicator", "float", unit="K/min",
           group=g, order=25, decimals=3, plottable=True,
           read_path=[f"slope_{k}_K_per_min"],
           help=f"MEASURED rate of change of input {inp} in K/min (positive = warming): "
                "a straight-line fit through its valid readings of the last "
                "temperature.slope_window_s seconds. A live status value that lags by "
                "about half the window; NaN until the readings span a third of it, "
                "and after an invalid reading."),
        _p(f"reading_{k}", f"Reading {inp}", "indicator", "enum", group=g, order=30,
           options=list(READING_STATES), read_path=[f"reading_{k}"],
           help=f"The 331's reading status of input {inp} (RDGST?): ok, invalid, "
                "T under/over range, units zero/over range. Anything but ok makes "
                "the temperature NaN."),
    ]


def _loop_params(ctrl, n: int, cfg) -> list:
    lim, t = cfg.limits, cfg.temperature
    sp_lo, sp_hi = ctrl.setpoint_limits()
    trip = ctrl.trip_temperature()                        # NaN = trip off
    r_lo, r_hi = ctrl.ramp_rate_limits()                  # K/min
    st = ctrl.status()
    inp = (getattr(st, f"input_{n}") or "A").lower()
    g = "Loop 1 (heater)" if n == 1 else "Loop 2 (analog out)"
    x = {"loop": n}
    out_word = "the heater range is not off" if n == 1 else "loop 2's output is on"
    params = [
        _p(f"setpoint_{n}", f"Setpoint {n}", "control", "float", unit="K",
           group=g, order=10, decimals=3, step=0.1, plottable=True,
           min=sp_lo, max=sp_hi, read_path=[f"setpoint_{n}_K"],
           set={"verb": "set_setpoint", "arg": "setpoint_K", "extra": x},
           # tol: the status echoes the setpoint we were asked for (the
           # 331's own rounding is not reported as a change, controller
           # _box_rounding) -- but should a rounded value ever be echoed, a
           # scan must accept it, not wait out its whole timeout (the 104.4
           # vs 104.408 K hang, 2026-12-03). 0.02 K: two counts of the 331's
           # setpoint above 100 K, far below any real temperature step.
           settle={"policy": "adopt_then_flag", "setpoint_key": f"setpoint_{n}_K",
                   "flag_key": f"stable_{n}", "tol": 0.02},
           timeout_s=settle_timeout(cfg),
           # A CONTINUOUS SWEEP for fly scans (guide 6b, "Ramps"): a HARDWARE
           # ramp -- the 331 walks its own setpoint (RAMP <loop>,1,<rate>).
           # Rate in K/s here (scan-core reads every ramp rate as unit/s); the
           # 331 takes K/min, the brain converts. Binned by the MEASURED
           # temperature of the loop's control input, streamed by the poll
           # thread while the sweep runs.
           ramp={"kind": "hardware",
                 "start": {"verb": "ramp_setpoint",
                           "args": {"to": "setpoint_K", "rate": "rate_K_per_s"},
                           "extra": x},
                 "stop": {"verb": "ramp_stop", "extra": x},
                 "rate": {"unit": "K/s", "min": r_lo / 60.0, "max": r_hi / 60.0,
                          "default": max(r_lo / 60.0,
                                         min(r_hi / 60.0, SWEEP_RATE_DEFAULT_K_PER_S))},
                 "readback": {"stream": {"group": STREAM_GROUP,
                                         "channel": f"temperature_{inp}"},
                              "measured": True},
                 "done": {"key": f"ramping_{n}", "id_key": f"ramp_id_{n}"}},
           help=f"Control loop {n}'s setpoint in kelvin (SETP), clamped to "
                f"{sp_lo:g}..{sp_hi:g} K. Reached = {out_word}, the control input reads a "
                f"valid temperature within {t.tolerance_K:g} K of it for "
                f"{t.stable_time_s:g} s, and the loop is not ramping. With the loop's "
                "ramp on, the 331 approaches it at the ramp rate. Setting it does not "
                "switch any output on."),
        _p(f"input_{n}", f"Control input {n}", "control", "enum", group=g, order=20,
           options=list(INPUTS), read_path=[f"input_{n}"],
           set={"verb": "set_control_input", "arg": "input", "extra": x},
           settle={"policy": "echoes", "key": f"input_{n}"},
           help=f"Which sensor input loop {n} regulates on (CSET). Choosing it here "
                "also sets the setpoint units to kelvin."),
        _p(f"mode_{n}", f"Control mode {n}", "control", "enum", group=g, order=30,
           options=list(CONTROL_MODES), read_path=[f"mode_{n}"],
           set={"verb": "set_mode", "arg": "mode", "extra": x},
           settle={"policy": "echoes", "key": f"mode_{n}"},
           help=f"Loop {n}'s control mode (CMODE): manual PID, zone (P, I, D, manual "
                f"output{' and heater range' if n == 1 else ''} taken from the 331's zone "
                "table by the zone the setpoint falls in; verbs get_zones / set_zones), "
                "open loop (manual output only: never 'reached'), or one of the AutoTune "
                "modes. Switching to zone is refused if the setpoint's zone would put the "
                "heater above limits.max_heater_range."),
        _p(f"p_{n}", f"P {n}", "control", "float", group=g, order=40, decimals=1,
           step=1.0, min=P_RANGE[0], max=P_RANGE[1], read_path=[f"p_{n}"],
           set={"verb": "set_p", "arg": "value", "extra": x},
           settle={"policy": "echoes", "key": f"p_{n}", "tol": 0.051},
           help=f"Loop {n} proportional gain (PID P, 0.1..1000, as on the front panel)."),
        _p(f"i_{n}", f"I {n}", "control", "float", group=g, order=41, decimals=1,
           step=1.0, min=I_RANGE[0], max=I_RANGE[1], read_path=[f"i_{n}"],
           set={"verb": "set_i", "arg": "value", "extra": x},
           settle={"policy": "echoes", "key": f"i_{n}", "tol": 0.051},
           help=f"Loop {n} integral (reset) gain, 0.1..1000 repeats per minute."),
        _p(f"d_{n}", f"D {n}", "control", "float", group=g, order=42, decimals=0,
           step=1.0, min=D_RANGE[0], max=D_RANGE[1], read_path=[f"d_{n}"],
           set={"verb": "set_d", "arg": "value", "extra": x},
           settle={"policy": "echoes", "key": f"d_{n}", "tol": 0.51},
           help=f"Loop {n} derivative (rate) term, 0..200 percent."),
        _p(f"manual_output_{n}", f"Manual output {n}", "control", "float", unit="%",
           group=g, order=50, decimals=2, step=1.0, min=MOUT_RANGE[0],
           max=min(MOUT_RANGE[1], float(lim.manual_output_max_pct)),
           read_path=[f"manual_output_{n}_pct"],
           set={"verb": "set_manual_output", "arg": "percent", "extra": x},
           settle={"policy": "echoes", "key": f"manual_output_{n}_pct", "tol": 0.006},
           help=f"Loop {n} manual output (MOUT) in percent of full output: the whole "
                "output in open-loop mode, added to the PID output otherwise."),
        _p(f"ramp_on_{n}", f"Ramp {n}", "control", "bool", group=g, order=60,
           read_path=[f"ramp_on_{n}"],
           set={"verb": "set_ramp", "arg": "on", "extra": x},
           settle={"policy": "echoes", "key": f"ramp_on_{n}"},
           help=f"The 331's setpoint ramp for loop {n}: when on, every new setpoint "
                "is approached at the ramp rate instead of at once."),
        _p(f"ramp_rate_{n}", f"Ramp rate {n}", "control", "float", unit="K/min",
           group=g, order=61, decimals=1, step=0.1, min=r_lo, max=r_hi,
           read_path=[f"ramp_rate_{n}_K_per_min"],
           set={"verb": "set_ramp_rate", "arg": "rate_K_per_min", "extra": x},
           settle={"policy": "echoes", "key": f"ramp_rate_{n}_K_per_min", "tol": 0.051},
           help=f"Loop {n} setpoint ramp rate in K/min (the 331 takes 0.1..100). Keeps "
                "the ramp on/off as it is."),
        _p(f"control_temperature_{n}", f"Control temperature {n}", "indicator", "float",
           unit="K", group=g, order=69, decimals=3, plottable=True,
           read_path=[f"control_temperature_{n}_K"],
           help=f"The temperature of loop {n}'s control input (A or B), in K: the live "
                "value of the last poll, the one 'reached' is judged on."),
        _p(f"slope_{n}", f"Slope {n}", "indicator", "float", unit="K/min", group=g,
           order=70, decimals=3, plottable=True, read_path=[f"slope_{n}_K_per_min"],
           help=f"MEASURED rate of change of loop {n}'s control input in K/min (positive "
                "= warming), while it ramps or approaches a setpoint: a fit over the "
                "last temperature.slope_window_s seconds (live status value, lags by "
                "about half the window; NaN until known). Compare with the ramp rate."),
        _p(f"error_{n}", f"Error {n}", "indicator", "float", unit="K", group=g,
           order=71, decimals=3, plottable=True, read_path=[f"error_{n}_K"],
           help=f"Loop {n}: control temperature minus setpoint, in K (live)."),
        _p(f"stable_{n}", f"Reached {n}", "indicator", "bool", group=g, order=72,
           read_path=[f"stable_{n}"],
           help=f"True once loop {n} has held its setpoint within the tolerance for the "
                "hold time, with its output on, a valid reading and no ramp running; "
                "a scan waits for it."),
        _p(f"ramping_{n}", f"Ramping {n}", "indicator", "bool", group=g, order=73,
           read_path=[f"ramping_{n}"],
           help=f"True while the 331 is still ramping loop {n}'s setpoint (RAMPST?)."),
        # bounded int: stored as the narrowest integer (developer notes 4b)
        _p(f"zone_{n}", f"Zone {n}", "indicator", "int", group=g, order=74,
           min=0, max=ZONE_COUNT, read_path=[f"zone_{n}"],
           help=f"Which zone (1..{ZONE_COUNT}) of loop {n}'s zone table the present "
                "setpoint falls in -- a number, no unit; 0 = none (empty table, or the "
                "setpoint above the last zone). Computed from the table as last read "
                "(at connect, on 'Read from 331' / read_zones, after a write), not a "
                "fresh query. The table only acts in control mode 'zone': then the "
                f"331 takes P, I, D, manual output{' and heater range' if n == 1 else ''} "
                "from this zone."),
    ]
    if n == 1:
        params += [
            _p("heater_range", "Heater range", "control", "enum", group=g, order=5,
               options=list(HEATER_RANGES), read_path=["heater_range"],
               set={"verb": "set_heater_range", "arg": "range"},
               settle={"policy": "echoes", "key": "heater_range"},
               help=f"Loop 1 heater output range (RANGE): off, low, medium, high "
                    f"(50 ohm heater: 0.5 / 5 / 50 W full scale). 'off' stops heating. "
                    f"Capped at {lim.max_heater_range} (limits); refused on a heater fault."),
            _p("heater_output", "Heater output", "indicator", "float", unit="%", group=g,
               order=80, decimals=1, plottable=True, read_path=["heater_1_pct"],
               help="Loop 1 heater output in percent of the range's full scale (HTR?), "
                    "live value of the last poll."),
            _p("heater_fault", "Heater fault", "indicator", "enum", group=g, order=81,
               options=sorted(set(HEATER_FAULTS.values())), read_path=["heater_fault"],
               help="The 331's heater status (HTRST?): none, open load or short. On a "
                    "fault the 331 switches the heater off, loop 1 is never 'reached' "
                    "and switching the range on is refused."),
            _p("over_temperature", "Over-temperature trip", "indicator", "bool", group=g,
               order=82, read_path=["over_temperature"],
               help=(f"True while the over-temperature trip is active: a control input "
                     f"read above {trip:g} K (limits.trip_temperature_K), so the service "
                     f"switched the heater range and loop 2 OFF, in any control mode. "
                     f"Switching on is refused until it reads 1 K below the trip. "
                     f"Live status value of the last poll."
                     if math.isfinite(trip) else
                     "The over-temperature trip is OFF (limits.trip_temperature_K = 0): "
                     "always False. Live status value.")),
        ]
    else:
        params += [
            _p("output_2", "Loop 2 output", "control", "bool", group=g, order=5,
               read_path=["output_2_on"],
               set={"verb": "set_loop2_output", "arg": "on"},
               settle={"policy": "echoes", "key": "output_2_on"},
               help="Loop 2 drives the 331's analog output (0-10 V, ~1 W) as a second "
                    "heater when on. Off: the analog output is not driven by the loop."),
            _p("output_2_level", "Loop 2 output level", "indicator", "float", unit="%",
               group=g, order=80, decimals=1, plottable=True, read_path=["output_2_pct"],
               help="Loop 2 output in percent of 10 V (AOUT?), live value of the last poll."),
        ]
    return params


def build_manifest(ctrl) -> dict:
    """The 331: two inputs, two control loops (the 331 runs the loops), the
    heater, and the status. Each setpoint settles with `adopt_then_flag`: the
    status must first show OUR setpoint (so a frame from the previous point
    cannot pass), and only then is `stable_<loop>` believed. The brain clears
    the flag in the same critical section in which it stores the setpoint."""
    cfg = ctrl.cfg
    params = []
    for inp in INPUTS:
        params += _input_params(inp)
    for n in LOOPS:
        params += _loop_params(ctrl, n, cfg)
    params += [
        _p("heater_off", "Heater off", "action", "action", group="Loop 1 (heater)",
           order=90, wait={"ready": {"policy": "immediate"}},
           help="Switch BOTH outputs off at once (heater range off, loop 2 off): a "
                "safe end to a scan in an after-scan routine. Takes effect at once."),
        _p("connected", "Connected", "indicator", "bool", group="Status", order=1,
           read_path=["connected"],
           help="True if the 331 is open and answering."),
        _p("idn", "Instrument", "indicator", "string", group="Status", order=2,
           read_path=["idn"], help="Identification string the controller reports (*IDN?)."),
        _p("hw_error", "Hardware error", "indicator", "string", group="Status", order=3,
           read_path=["hw_error"],
           help="Last communication error; empty when all is well. While set, every "
                "temperature is NaN and nothing counts as reached."),
    ]
    manifest = {"schema": SCHEMA_VERSION, "module": "ls331",
                "label": "Lake Shore 331", "parameters": params}
    manifest["revision"] = manifest_revision(manifest)
    return manifest
