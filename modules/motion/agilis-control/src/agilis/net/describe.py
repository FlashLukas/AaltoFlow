"""describe.py -- this service's self-description: what can be shown and driven.

The `describe` verb answers "what knobs do you have?" in a form generic enough
that a client can build a control panel for a module it has never heard of.

Two consumers, two projections of one source: the reconfigurable control screen
reads this manifest DIRECTLY (it wants buttons, their arguments, their danger
flags and the group/order layout hints), while scan-core projects it into
Settables and Gettables. Full contract: INSTRUMENT_MODULE_GUIDE.md section 6b.

THE RULE THAT KEEPS THIS HONEST: nothing here restates a value that lives
somewhere else. Every limit is looked up from cfg or from live status when the
manifest is built, never copied into a literal. A manifest that restates a limit
is a limit with two homes, and the wrong one does not announce itself -- it just
draws a slider with the wrong range.

LIMITS ARE DYNAMIC HERE. An armed leash REPLACES the absolute travel clamp,
and a new step-size calibration changes what those steps mean in um, so the
bounds are read from the brain's published effective limits (`limit_lo` /
`limit_hi`) and step sizes. Either change moves `revision`, and every status
frame carries `describe_rev`. The um bounds are counted from where the axis
is NOW (_reachable_um), so with different forward and backward step sizes
they -- and the revision -- also shift a little after each move.
"""

from __future__ import annotations

import json
import zlib

from ..agilis import STEP_RATE_MAX

#: Bumped only if the descriptor FORMAT changes in a way clients must notice.
SCHEMA_VERSION = 1


def _p(id, label, kind, type, *, unit="", group="", order=0, value=None,
       min=None, max=None, step=None, decimals=None, options=None,
       writable=None, plottable=False, read_path=None, scale=None, set=None,
       settle=None, args=None, danger=False, stream=None, help="", wait=None):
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
                 ("stream", stream), ("help", help), ("wait", wait)):
        if v is not None and v != "":
            d[k] = v
    if danger:
        d["danger"] = True
    return d


def manifest_revision(manifest: dict) -> int:
    """A checksum over the parts of the manifest a client must react to.

    Derived, not hand-bumped -- a counter someone has to remember to increment
    is a counter that will eventually be wrong. `value` is excluded on purpose:
    it changes many times a second and travels in the status stream anyway, so
    including it would tell clients to re-fetch constantly and mean nothing.
    """
    skeleton = [
        {k: v for k, v in p.items() if k != "value"}
        for p in manifest.get("parameters", [])
    ]
    blob = json.dumps(skeleton, sort_keys=True, separators=(",", ":"))
    return zlib.crc32(blob.encode("utf-8"))


def read_path(status: dict, path):
    """Resolve a descriptor's `read_path` against a status dict.

    A list of keys rather than a dotted string, because channel names and ids
    can contain dots and a dotted path could not be split back apart. An int
    element indexes into a per-axis list.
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


AXES = ("X", "Y")


def _routine_wait(timeout_s: float) -> dict:
    """How a scan waits for a numbered routine (gotcha #17): the reply's
    `routine_id` must show up in status, then routine_running must fall, then
    routine_error must read "OK"."""
    return {"target_key": "routine_id",
            "ready": {"policy": "adopt_then_flag", "setpoint_key": "routine_id",
                      "flag_key": "routine_running", "invert": True},
            "check": {"key": "routine_error", "equals": "OK"},
            "timeout_s": round(float(timeout_s), 0)}


def _step_size_timeout(brain, axis: int) -> float:
    """Three limit-to-limit legs at MV4's 666 steps/s at the smallest
    calibrated step, with margin (the brain's own per-leg limit is the same)."""
    k = min(brain.um_per_step(axis, +1), brain.um_per_step(axis, -1))
    leg = float(brain.cfg.hardware.travel_um) / max(k, 0.005) / 666.0 * 3.0 + 30.0
    return 3 * leg


def _reachable_um(st, i: int) -> tuple[float, float]:
    """The [min, max] in um that axis `i` can reach FROM WHERE IT IS NOW.

    Why not simply min/max_steps x the mean step size (what this did before
    2026-12-03): move_to_um converts the distance with the step size of the
    DIRECTION it goes, then clamps the step target. With forward 0.04 and
    backward 0.06 um/step and max 2000 steps, the mean said "max 100 um", but
    90 um from the datum is 2250 forward steps -> clamped to 2000 -> the echo
    read 80 um. A scan waiting for the echo of 90 would sit out its whole
    settle timeout: scan-core's clamp guard re-reads describe once and raises
    only if the request lies OUTSIDE [min, max] -- and 90 was inside. (The
    2026-12-03 rounded-echo audit after the ls331 104.408 K night-scan hang.)

    So the bounds are what the clamp will actually let through:
      max = estimate + (hi - count) x step size of the way to hi
      min = estimate - (count - lo) x step size of the way to lo
    (an axis already beyond a bound -- moved by hand -- goes BACK to it, so
    that leg uses the other direction's step size). With one step size the
    estimate is count x k, so this is exactly hi x k and lo x k, as before.

    Rounded to 1e-6 um: with one step size the float sum would otherwise
    wobble in the last bit and move describe's `revision` after every move.
    With two step sizes the bounds really do shift a little after every move
    (the estimate drifts away from count x mean step); the revision follows,
    which is honest. The rounding cannot let a clamped request through:
    move_to_um rounds to whole steps, so a request within half a step beyond
    a bound still lands on it unclamped.
    """
    est = float(st.position_um[i])
    count = int(st.position_steps[i])
    lo, hi = int(st.limit_lo[i]), int(st.limit_hi[i])
    kf = float(st.um_per_step_fwd[i]) if st.um_per_step_fwd[i] > 0 else 0.05
    kb = float(st.um_per_step_bwd[i]) if st.um_per_step_bwd[i] > 0 else 0.05
    um_hi = est + (hi - count) * (kf if hi >= count else kb)
    um_lo = est - (count - lo) * (kb if count >= lo else kf)
    return round(um_lo, 6), round(um_hi, 6)


def build_manifest(brain) -> dict:
    """Two slip-stick axes whose um limits move with the leash and the calibration.

    Positions are offered in MICROMETRES (the estimate the brain keeps from the
    forward/backward step tallies). Their bounds are the um REACHABLE FROM WHERE
    THE AXIS IS NOW within the effective STEP bounds (leash applied when
    armed), see _reachable_um. The settle policy is adopt_then_flag on
    `target_um`: the brain keeps a commanded um verbatim, so a scan waits for
    ITS move, not for the `moving=False` left over from the previous point
    (gotcha #2).
    """
    cfg = brain.cfg
    st = brain.status()
    leashed = bool(st.leash)

    params = []
    for i, ax in enumerate(AXES):
        low = ax.lower()
        um_lo, um_hi = _reachable_um(st, i)
        params += [
            _p(f"position_{low}", f"Position {ax}", "control", "float",
               unit="um", group="Position", order=10 + i,
               min=um_lo, max=um_hi, decimals=3,
               plottable=True, read_path=["position_um", i],
               set={"verb": "move_to_um", "arg": "position",
                    "extra": {"axis": ax}},
               settle={"policy": "adopt_then_flag", "setpoint_key": "target_um",
                       "flag_key": "moving", "invert": True, "index": i},
               # a fly scan records the position estimate continuously and
               # bins its detectors by it (stream_start / _read / _stop)
               stream={"group": "position", "channel": low},
               help=("Open-loop ESTIMATE from counted steps x measured step size "
                     "(forward and backward separately), um. "
                     + ("Bounds are the LEASH box around the datum"
                        if leashed else
                        "Bounds are the travel limits (arming the leash narrows them)")
                     + ", converted to um from where the axis is now with each "
                       "direction's own step size: with different forward and "
                       "backward step sizes they shift a little after every move.")),
            _p(f"moving_{low}", f"Moving {ax}", "indicator", "bool",
               group="Status", order=20 + i, read_path=["moving", i],
               help=f"True while axis {ax} is executing a move."),
            # NO min/max on purpose: the counter is the AG-UC2's own signed
            # step count (TP). The datum is arbitrary and the stage can be
            # moved beyond our limits by hand or by another program, so any
            # int32 may be read -- and int32 is what scan-core stores an int
            # without bounds as.
            _p(f"steps_{low}", f"Step counter {ax}", "indicator", "int",
               group="Position", order=30 + i, read_path=["position_steps", i],
               help=f"Signed step count of axis {ax} since the datum, as the controller "
                    f"counts it. The um position is derived from it."),
            _p(f"amplitude_fwd_{low}", f"Step amplitude {ax} +", "control", "int",
               group="Drive", order=40 + 2 * i, min=1, max=50, step=1,
               read_path=["amplitude_fwd", i],
               set={"verb": "set_amplitude", "arg": "value",
                    "extra": {"axis": ax, "direction": 1}},
               settle={"policy": "echoes", "key": "amplitude_fwd", "index": i},
               help="Height of the drive sawtooth (SU), not a length. Changing it "
                    "changes the step size, so the um calibration stops applying."),
            _p(f"amplitude_bwd_{low}", f"Step amplitude {ax} -", "control", "int",
               group="Drive", order=41 + 2 * i, min=1, max=50, step=1,
               read_path=["amplitude_bwd", i],
               set={"verb": "set_amplitude", "arg": "value",
                    "extra": {"axis": ax, "direction": -1}},
               settle={"policy": "echoes", "key": "amplitude_bwd", "index": i},
               help="Backward direction; see the forward amplitude."),
            _p(f"cal_valid_{low}", f"Step size valid {ax}", "indicator", "bool",
               group="Calibration", order=60 + i, read_path=["cal_valid", i],
               help="False when the amplitude differs from the one the step size "
                    "was measured at: um are then approximate."),
            _p(f"estimate_ok_{low}", f"Position estimate valid {ax}", "indicator", "bool",
               group="Calibration", order=62 + i, read_path=["estimate_ok", i],
               help="False once any step since the datum was made at an amplitude "
                    "the step size was not measured at (a changed amplitude, or a "
                    "jog at speed 2/3, which always uses amplitude 50). Set the "
                    "datum again to trust the um."),
            _p(f"um_per_step_fwd_{low}", f"Step size {ax} +", "indicator", "float",
               unit="um", group="Calibration", order=64 + 2 * i, decimals=5,
               read_path=["um_per_step_fwd", i],
               help="Calibrated length of one forward step, in um."),
            _p(f"um_per_step_bwd_{low}", f"Step size {ax} -", "indicator", "float",
               unit="um", group="Calibration", order=65 + 2 * i, decimals=5,
               read_path=["um_per_step_bwd", i],
               help="Calibrated length of one backward step, in um."),
            _p(f"limit_switch_{low}", f"Limit switch {ax}", "indicator", "bool",
               group="Status", order=70 + i, read_path=["limit_switch", i],
               help="Only stages with a limit switch (e.g. AG-LS25) report it."),
            _p(f"datum_{low}", f"Datum {ax}", "action", "action",
               group="Routines", order=100 + i, danger=True,
               help="HARDWARE reset of the step counter (ZP) -- the closest thing "
                    "this open-loop stage has to a home. Not the same as "
                    "'Zero here', which only moves the display origin."),
        ]
        if cfg.hardware.has_limit_switch:
            # Limit-switch stage (AG-LS25). These run as ROUTINES: the reply
            # carries a routine number, status shows it with routine_running,
            # and routine_error must be "OK" -- finished is not succeeded.
            params += [
                _p(f"measured_um_{low}", f"Measured position {ax}", "indicator", "float",
                   unit="um", group="Limit switch", order=80 + i, decimals=0,
                   read_path=["measured_um", i],
                   help="Last absolute position from MA / PA / the step-size run, um "
                        "from the negative limit (datasheet accuracy 100 um)."),
                _p(f"measure_step_size_{low}", f"Measure step size {ax}", "action",
                   "action", group="Limit switch", order=110 + i, danger=True,
                   wait=_routine_wait(_step_size_timeout(brain, i)),
                   help="Limit to limit and back at the amplitudes in force: stores "
                        "the forward and backward step size and leaves the stage at "
                        "the NEGATIVE limit with the datum there. Travels the whole "
                        "stage (minutes)."),
                _p(f"measure_position_{low}", f"Measure position {ax} (MA)", "action",
                   "action", group="Limit switch", order=112 + i, danger=True,
                   wait=_routine_wait(float(cfg.hardware.limit_op_timeout_s) + 30.0),
                   help="The controller finds the absolute position by counting steps "
                        "between the limits (it cuts the USB link up to 2 min)."),
            ]

    params += [
        _p("step_rate", "Step rate", "control", "float", unit="steps/s",
           group="Presets", order=205, min=0.0, max=STEP_RATE_MAX, step=1.0,
           decimals=0, read_path=["step_rate"],
           set={"verb": "set_step_rate", "arg": "rate"},
           settle={"policy": "echoes", "key": "step_rate"},
           help="Rate of step moves; 0 = the controller's own full rate. "
                "The AG-UC2 has no rate setting, so a slower rate is made in "
                "software (the move goes out in small chunks). Applies to the "
                "next move; jogs keep their four fixed speeds."),
        _p("step_large", "Steps: large", "control", "bool", group="Presets",
           order=210, read_path=["step_large"],
           set={"verb": "set_step_size", "arg": "large"},
           settle={"policy": "echoes", "key": "step_large"},
           help=f"Every amplitude to {cfg.motion.large_amplitude} (on) or "
                f"{cfg.motion.small_amplitude} (off)."),
        _p("leash", "Leash armed", "indicator", "bool", group="Limits",
           order=220, read_path=["leash"],
           help="When armed, a symmetric box around the datum REPLACES the "
                "travel limits -- so the position bounds above change."),
        _p("connected", "Connected", "indicator", "bool", group="Status",
           order=1, read_path=["connected"],
           help="True while the service has the controller open."),
        _p("hw_error", "Hardware error", "indicator", "string", group="Status",
           order=2, read_path=["hw_error"],
           help="Last hardware error message; empty when all is well."),
        _p("stop", "STOP", "action", "action", group="Routines", order=90,
           danger=True, help="Stops any move in progress on both axes."),
    ]
    # Actions are fired by their id (the control panel and scan routines send
    # the id as the verb). Datum and STOP finish when the reply comes back,
    # which an `immediate` wait block says, so a scan routine may use them
    # (e.g. Datum X before a scan). The limit-switch routines above carry
    # their own wait block.
    for p in params:
        if p["kind"] == "action" and "wait" not in p:
            p["wait"] = {"ready": {"policy": "immediate"}}
    manifest = {"schema": SCHEMA_VERSION, "module": "agilis",
                "label": "Agilis stage", "parameters": params}
    manifest["revision"] = manifest_revision(manifest)
    return manifest
