"""
hooks.py — actions bound to a level/cadence of the scan.

Things to do at a given moment of a scan ("every n points", "at the start of
every sweep of an axis", "before the scan") -- a small open registry of named
actions instead of hardcoded flags. What a module can DO (focus, take a
reference, save a picture) is never named here: it comes from the module's
describe as a registry action and is run by a `call` routine. A hook in a
recipe:

    {when: "before_point",           action: "wait_ms", args: {ms: 200}}
    {when: "every_n_points", n: 25, action: "call",
     args: {action: vna.take_reference}}

and a ROUTINE (the `call` action), which drives the registry itself:

    {when: "before_scan", action: "call",
     args: {set: {mag2d.field: 150, mag2d.angle: 45}, action: vna.take_reference}}
    {when: "after_scan",  action: "call", args: {set: {mag2d.field: 0}}}

or, when a routine does SEVERAL things in a given order (2026-09-25), the same
`call` with an ordered list of STEPS -- each step sets parameters or runs one
action, and they run exactly in the order written:

    {when: before_scan, action: call, args: {steps: [
        {set: {kepco.current: 0}},
        {action: vna.take_reference},
        {action: camera.save_picture}]}}

and a routine THROUGHOUT the scan (2026-09-24), e.g. one action at the start
of every sweep of an axis (a re-focus, a re-reference, a dark frame):

    {when: each_sweep, axis: x, edge: start, every: 1, on_error: continue,
     action: call, args: {action: <module>.<action>}}
    {when: every_n_points, n: 100, action: call, args: {action: vna.take_reference}}

`when` values: before_scan, after_scan, before_point, after_point,
every_n_points (needs n), each_sweep (needs axis), before_axis/after_axis
(needs axis name; kept for old recipes -- each_sweep is what the builder
writes). The engine calls run_hooks() at each of those moments. Add a new
capability = register one function here; recipes can use it immediately.

EACH SWEEP, and why it is not after_axis. One sweep of axis A = A runs from its
first value to its last while every axis OUTSIDE it stands still. In the
odometer that is a block of prod(shape[a:]) consecutive points, so

    a sweep of A starts at point `flat`  <=>  flat % block == 0

-- the same one-line rule at any depth (5-D is no different from 2-D), and it
counts VISITS, not index changes. after_axis(A) fires when A's own index
changes, which is wrong three ways: on the inner axis that is every point; with
zig-zag the inner index does NOT change at a turnaround (..8, 9, 9, 8..), so the
row boundary is missed; and when an outer axis steps, every inner axis resets
at once, so hooks keyed on each of them fire together.

`edge: start` (default) fires before the first point of every sweep, after the
new values are SET -- autofocus at the position the row is measured at -- and
includes the very first sweep. `edge: end` fires after the last point of every
sweep except the scan's last one, which is after_scan's moment. `every: m` fires
on every m-th sweep only (the 1st, m+1-th, ... at start; the m-th, 2m-th, ... at
end).

`on_error: continue` (any hook): a failure is logged and the scan carries on --
an autofocus that finds no peak should not throw away a night's map. The
default is to stop, as before. An Abort is never swallowed.

FIVE GENERIC STEPS (2026-10-04). Lukas chose exactly these, and asked for them
to stay simple -- no loops, no if/else; a measurement on several dies is a
QUEUE of scans, not a program inside one. Each is a step of a `call` routine
(so the Scan Builder shows it in a routine's step list, in order with the sets
and actions), or -- the same thing written alone -- a hook of its own
({when: before_point, action: abort_if, args: {condition: ...}}):

    {wait_until: {condition: "abs(ppms.temperature - 10) < 0.05",
                  hold_s: 600, timeout_s: 7200, on_timeout: stop}}
    {abort_if:   {condition: "hf2.r1 > 0.9"}}
    {skip_if:    {condition: "camera.point_settled == False"}}
    {pause:      {message: "Insert the polariser, then Continue", headless: fail}}
    {comment:    {text: "sample rotated 90 deg; T = {ppms.temperature}"}}
    {compute_set: {set: {smb.frequency: "2.8e9 + 28e6 * clMag.field"}}}
    {delay:      {seconds: 120}}
    {record:     {detectors: [signaloc_kerr.dc], name: dark}}

* wait_until: polls (every WAIT_POLL_S) until the condition has been TRUE
  without a break for hold_s seconds (0 = true once). timeout_s is required;
  on_timeout: stop ends the scan like abort_if, continue logs and goes on.
  Abort works during the wait; progress is logged every WAIT_LOG_S.
* abort_if: the condition true -> the scan STOPS like an Abort (after-scan
  routine runs, data kept and saved), with the reason in the file's
  `stopped_by` attribute. Not at after_scan (there is nothing left to stop).
* skip_if: the condition true -> the CURRENT point is stored as not measured
  (NaN / the storage's fill value) and the scan goes on with the next one.
  At before_point (and every_n_points, each_sweep start) the point is not
  measured at all; at after_point (each_sweep end) the values just measured
  are thrown away. Only at those moments: before or after the scan there is no
  "current point". Not in a fly scan (a row is one move).
* pause: waits for the OPERATOR (the GUI shows the message with Continue /
  Abort scan); "Abort scan" stops like abort_if. In a run without a GUI
  (engine.run without on_pause) headless: fail (default) makes the step fail
  with a clear message, headless: continue logs the message and goes on.
* comment: appends {time, point, index, text} to the file's `comments`
  attribute (a JSON list); {param.id} in the text is filled with the value.
* compute_set: evaluates the formula and SETS the parameter (the blocking set,
  as `set` does), refusing a value outside its limits (the step fails, and
  on_error decides). Restored afterwards exactly like a `set`.
* delay (2026-10-12, Lukas: "wait until time > 200" had nothing to name): a
  plain wait of `seconds`, at any moment. Abort ends it within DELAY_POLL_S;
  progress is logged every WAIT_LOG_S. The builder calls it "wait (delay)".
* record (2026-12-02, the MO spectrometer's dark current per wavelength):
  {record: {detectors: [id, ...], name: dark}} takes a FRESH reading of each
  (trigger, wait, read -- exactly like a scan point, never the status cache)
  and keeps it in the file as `<detector>_<name>` (name default "record"):
  a scalar at before/after_scan, one value per sweep at each_sweep (dims =
  the scan dims outside the axis), one per point at before/after_point.
  Scalar numbers only; not at every_n_points / before_axis / after_axis.
  Details: record.py.

Conditions and formulas use the restricted evaluator in expr.py (no eval), and
read parameters from the STATUS CACHE -- never a new acquisition (record is the
one step that DOES acquire).
on_error (of the hook) applies to every step's FAILURE (a read that fails, a
value out of limits); a condition coming true is not a failure, so abort_if
and skip_if act whatever on_error says.
"""

from __future__ import annotations

import math
import threading
import time
from datetime import datetime

from .errors import ScanAborted, ScanStopped, SkipPoint

ACTIONS = {}

#: Every moment the engine fires. validate() uses it to catch a typo such as
#: "befor_scan", which would otherwise be a routine that silently never runs.
MOMENTS = ("before_scan", "after_scan", "before_point", "after_point",
           "every_n_points", "each_sweep", "before_axis", "after_axis")

#: The edges of a sweep an each_sweep hook can fire at.
EDGES = ("start", "end")

#: What a failing hook does to the scan.
ON_ERROR = ("stop", "continue")

#: The five generic steps (2026-10-04) plus compute_set's sibling `set`.
STEP_KINDS = ("wait_until", "abort_if", "skip_if", "pause", "comment", "compute_set",
              "delay", "record")

#: The keys each step's mapping may hold, and which of them are required.
STEP_KEYS = {
    "wait_until": ({"condition", "timeout_s", "hold_s", "on_timeout"},
                   {"condition", "timeout_s"}),
    "abort_if": ({"condition", "scope"}, {"condition"}),
    "skip_if": ({"condition"}, {"condition"}),
    "pause": ({"message", "headless"}, {"message"}),
    "comment": ({"text"}, {"text"}),
    "compute_set": ({"set"}, {"set"}),
    "delay": ({"seconds"}, {"seconds"}),
    "record": ({"detectors", "name"}, {"detectors"}),
}

#: Where a step makes sense. Not listed = every moment.
STEP_MOMENTS = {
    # nothing is left to stop once the scan is over
    "abort_if": tuple(m for m in MOMENTS if m != "after_scan"),
    # a "current point" exists only while the points run; before_axis /
    # after_axis are left out because they fire on the way INTO the next
    # point, which makes "this point" ambiguous
    "skip_if": ("before_point", "after_point", "every_n_points", "each_sweep"),
    # a record lands in a cell of the file: the scan (before/after), a sweep
    # (each_sweep: the dims outside the axis) or a point (record.py)
    "record": ("before_scan", "after_scan", "before_point", "after_point",
               "each_sweep"),
}

#: stop = end this scan, stop_all = end this scan AND the queue (2026-10-05)
WAIT_ON_TIMEOUT = ("stop", "stop_all", "continue")
#: abort_if: "scan" ends this scan (a queue goes on), "all" ends the queue too
ABORT_SCOPES = ("scan", "all")
PAUSE_HEADLESS = ("fail", "continue")

#: wait_until: seconds between two looks at the condition (status-cache reads,
#: cheap), and between two progress lines in the log.
WAIT_POLL_S = 0.5
WAIT_LOG_S = 30.0
#: pause: how often the engine checks for an answer (or Abort) while waiting.
PAUSE_POLL_S = 0.2
#: delay: how often Abort is looked at while sleeping (the wait is cut short
#: within this), and the longest delay a step may ask for (one day: anything
#: longer is a typo, or a job for a queue).
DELAY_POLL_S = 0.1
DELAY_MAX_S = 86400.0


def action(name):
    def deco(fn):
        ACTIONS[name] = fn
        return fn
    return deco


@action("wait_ms")
def _wait_ms(ctx, ms: float = 100.0):
    time.sleep(float(ms) / 1000.0)


#: The hook action the OLD recipes used for "autofocus here" (until
#: 2026-10-12). It looked the camera up BY NAME ("camera.autofocus", or any
#: action whose id ended in autofocus), which tied a universal coordinator to
#: one rig. It is no longer an action: migrate_builtin_autofocus() turns it
#: into an ordinary routine step running the action whose module declared
#: describe `role: autofocus`.
LEGACY_AUTOFOCUS = "autofocus"


def role_action(registry, role: str) -> str | None:
    """The id of the registry's action with this describe `role`, or None.

    Several (two cameras): the first one added; the builder lets the user
    pick another explicitly in a routine step."""
    find = getattr(registry, "actions_with_role", None)
    if find is None:
        return None
    acts = find(role)
    return acts[0].id if acts else None


def migrate_builtin_autofocus(hooks, registry) -> tuple[list, list[str]]:
    """Old `{action: autofocus}` hooks -> `{action: call, args: {action: <id>}}`.

    <id> = the action whose module declares `role: autofocus` (the camera's
    Find focus). Returns (hooks, problems): the hooks with every old one
    translated (other hooks untouched, the same objects), and one message
    per hook that could NOT be translated because no connected module
    declares that role -- the recipe is then refused rather than run without
    the focusing it asked for. The hook's moment, cadence and on_error are
    kept; old `args` (the stub took none) are dropped."""
    out, errs = [], []
    for h in hooks or []:
        if not (isinstance(h, dict) and h.get("action") == LEGACY_AUTOFOCUS):
            out.append(h)
            continue
        aid = role_action(registry, "autofocus")
        if aid is None:
            errs.append(f"{describe_trigger(h)}: the old built-in 'autofocus' hook needs "
                        f"a module whose describe declares an action with role "
                        f"'autofocus' (e.g. the camera's Find focus), and none is "
                        f"connected; connect it, or replace the hook by a routine "
                        f"step that runs an action")
            out.append(h)
            continue
        new = {k: v for k, v in h.items() if k != "args"}
        new["action"] = "call"
        new["args"] = {"action": aid}
        out.append(new)
    return out, errs


@action("settle_extra")
def _settle_extra(ctx, seconds: float = 0.5):
    time.sleep(float(seconds))


def _fmt(p, value) -> str:
    unit = getattr(p, "unit", "") or ""
    if isinstance(value, str):                 # an enum option, text
        return f"{p.id} = {value}"
    return f"{p.id} = {float(value):g}{(' ' + unit) if unit else ''}"


def routine_steps(args) -> list[tuple]:
    """The steps of a `call` routine, flattened, in the order they run.

    Returns a list of ("set", param_id, value), ("action", action_id) --
    ("action", action_id, {name: value}) when the step gives the action
    ARGUMENTS (2026-10-10, {action: X, args: {...}}: a routine step's
    "Advanced" options; anything not given is the module's own default) --
    and, for the five generic steps, (kind, spec) -- e.g. ("wait_until",
    {"condition": ..., "timeout_s": ...}); see step_problems().
    A routine can be written two ways, and both come out the same here:

    * the ORIGINAL form (2026-09-16): {set: {a: 1, b: 2}, action: X} -- every
      set in the order written, then the one action;
    * the ORDERED form (2026-09-25): {steps: [{set: {a: 1}}, {action: X},
      {set: {a: 0}}, {action: Y}]} -- for a routine that runs several actions,
      or sets something again after an action ("find focus, then save the
      pattern, then save a picture"). A step holding both `set` and `action`
      means "these sets, then that action", exactly like the original form.

    The Scan Builder writes the original form whenever it says the same thing
    (sets, then at most one action), so such files stay readable by an older
    scan-core; the ordered form only when it is needed.

    Raises ValueError on a malformed routine. recipe.validate() calls this too,
    so the same problem is reported before a run, with the routine named.
    """
    if not isinstance(args, dict):
        raise ValueError("args must be a mapping: {set, action} or {steps: [...]}")
    if "steps" in args:
        if "set" in args or "action" in args:
            raise ValueError("use either 'steps' or 'set'/'action', not both")
        raw = args.get("steps")
        if not isinstance(raw, list):
            raise ValueError("'steps' must be a list")
    else:
        raw = [args]                      # the original form is ONE step
    out: list[tuple] = []
    for k, st in enumerate(raw, 1):
        # The five generic steps (2026-10-04): {kind: {...}}, alone in their
        # step. They come back as (kind, spec); step_problems() checks the spec.
        kinds = set(st) & set(STEP_KINDS) if isinstance(st, dict) else set()
        if kinds:
            kind = next(iter(kinds))
            if len(st) != 1:
                raise ValueError(f"step {k}: a {kind} step holds only its own key "
                                 f"({{{kind}: {{...}}}})")
            if not isinstance(st[kind], dict):
                raise ValueError(f"step {k}: {kind} needs a mapping, e.g. "
                                 f"{{{kind}: {{{sorted(STEP_KEYS[kind][1])[0]}: ...}}}}")
            out.append((kind, st[kind]))
            continue
        if not isinstance(st, dict) or not set(st) <= {"set", "action", "args"}:
            raise ValueError(f"step {k} must be {{set: {{id: value}}}}, {{action: id}} "
                             f"or one of {', '.join(STEP_KINDS)}")
        sets = st.get("set") or {}
        if not isinstance(sets, dict):
            raise ValueError(f"step {k}: 'set' must map parameter ids to values")
        out += [("set", pid, value) for pid, value in sets.items()]
        act_args = st.get("args")
        if act_args is not None:
            if not st.get("action"):
                raise ValueError(f"step {k}: 'args' belong to an action ({{action: id, "
                                 f"args: {{...}}}})")
            if not isinstance(act_args, dict):
                raise ValueError(f"step {k}: 'args' must map argument names to values")
        if st.get("action"):
            out.append(("action", st["action"], dict(act_args))
                       if act_args else ("action", st["action"]))
    return out


def action_arg_problems(act, values: dict) -> list[str]:
    """Everything wrong with the ARGUMENTS a routine gives an action ([] = fine).

    Checked against what the module declared (describe `args`): a name it
    does not have, a value of the wrong type, outside min / max, or not one
    of the options. The same check for recipe.validate() (before the run)
    and _call() (a caller that did not validate) -- a wrong value must be
    found before anything moves, not by the module mid-scan.
    """
    specs = {a["name"]: a for a in (getattr(act, "arg_specs", None) or [])}
    errs: list[str] = []
    if values and not getattr(act, "takes_args", True):
        return [f"{act.id} takes no arguments"]
    for name, v in (values or {}).items():
        spec = specs.get(name)
        if spec is None:
            errs.append(f"{act.id}: no argument called {name!r} "
                        f"(it takes: {', '.join(specs) or 'none'})")
            continue
        t = spec.get("type", "float")
        label = spec.get("label") or name
        if t == "bool":
            if not isinstance(v, bool):
                errs.append(f"{act.id} {label}: must be true or false")
            continue
        if t in ("enum", "string"):
            opts = spec.get("options")
            if not isinstance(v, str):
                errs.append(f"{act.id} {label}: must be text")
            elif t == "enum" and opts and v not in opts:
                errs.append(f"{act.id} {label}: {v!r} is not one of {', '.join(map(str, opts))}")
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            errs.append(f"{act.id} {label}: must be a number")
            continue
        if t == "int" and float(v) != round(float(v)):
            errs.append(f"{act.id} {label}: must be a whole number")
            continue
        lo, hi = spec.get("min"), spec.get("max")
        if (lo is not None and v < lo) or (hi is not None and v > hi):
            lo_t = "-inf" if lo is None else f"{lo:g}"
            hi_t = "inf" if hi is None else f"{hi:g}"
            errs.append(f"{act.id} {label}: {v:g} is outside [{lo_t}, {hi_t}]")
    return errs


def args_text(values: dict) -> str:
    """'ix=2, routine=one_way' -- an action step's arguments, for logs and tags."""
    def one(v):
        if isinstance(v, bool):
            return "on" if v else "off"
        if isinstance(v, float):
            return f"{v:g}"
        return str(v)
    return ", ".join(f"{k}={one(v)}" for k, v in (values or {}).items())


def _number(spec, key, default=None):
    v = spec.get(key, default)
    if isinstance(v, bool):
        raise ValueError
    v = float(v)
    if not math.isfinite(v):
        raise ValueError
    return v


def step_problems(kind: str, spec: dict, registry=None, moment: str | None = None,
                  fly: bool = False) -> list[str]:
    """Everything wrong with one generic step ([] = fine).

    The SAME check for recipe.validate() (before the run, with the routine
    named) and for _call() (a caller that did not validate). Expressions are
    parsed here, so a forbidden construct or an unknown parameter id is found
    before anything moves.
    """
    from . import expr as _expr
    errs: list[str] = []
    allowed, required = STEP_KEYS[kind]
    extra = set(spec) - allowed
    if extra:
        errs.append(f"{kind}: unknown key(s) {', '.join(sorted(map(str, extra)))} "
                    f"(allowed: {', '.join(sorted(allowed))})")
    missing = required - set(spec)
    if missing:
        hint = (" -- a wait needs a limit, or a sensor that never gets there "
                "holds the scan forever" if "timeout_s" in missing else "")
        errs.append(f"{kind}: needs {', '.join(sorted(missing))}{hint}")
    if moment is not None and moment in MOMENTS and kind in STEP_MOMENTS \
            and moment not in STEP_MOMENTS[kind]:
        why = {"abort_if": "after the scan there is nothing left to stop",
               "skip_if": "there is no current point to skip there "
                          "(use before_point or after_point)",
               "record": "its readings must land in a cell of the data file -- "
                         "use before/after the scan, each sweep of an axis, or "
                         "before/after each point"}[kind]
        errs.append(f"{kind} cannot run at {moment}: {why}")
    if kind == "skip_if" and fly:
        errs.append("skip_if cannot run in a fly scan: a row is one continuous "
                    "move, there is no single point to leave out")

    def expression(text, what):
        for msg in _expr.check(text, registry):
            errs.append(f"{kind} {what}: {msg}")

    if kind in ("wait_until", "abort_if", "skip_if") and "condition" in spec:
        expression(spec["condition"], "condition")
    if kind == "wait_until":
        for key, positive in (("timeout_s", True), ("hold_s", False)):
            if key not in spec:
                continue
            try:
                v = _number(spec, key)
                ok = v > 0 if positive else v >= 0
            except (TypeError, ValueError):
                ok = False
            if not ok:
                errs.append(f"wait_until: {key} must be a number "
                            f"{'> 0' if positive else '>= 0'} (seconds)")
        if (spec.get("on_timeout") or "stop") not in WAIT_ON_TIMEOUT:
            errs.append(f"wait_until: on_timeout must be one of "
                        f"{', '.join(WAIT_ON_TIMEOUT)}")
    if kind == "abort_if" and (spec.get("scope") or "scan") not in ABORT_SCOPES:
        errs.append(f"abort_if: scope must be one of {', '.join(ABORT_SCOPES)}")
    if kind == "pause":
        if "message" in spec and not isinstance(spec["message"], str):
            errs.append("pause: message must be text")
        if (spec.get("headless") or "fail") not in PAUSE_HEADLESS:
            errs.append(f"pause: headless must be one of {', '.join(PAUSE_HEADLESS)}")
    if kind == "delay" and "seconds" in spec:
        try:
            v = _number(spec, "seconds")
            ok = 0 <= v <= DELAY_MAX_S
        except (TypeError, ValueError):
            ok = False
        if not ok:
            errs.append(f"delay: seconds must be a number from 0 to "
                        f"{DELAY_MAX_S:g} (one day)")
    if kind == "record":
        from .record import step_problems as _record_problems
        errs += _record_problems(spec, registry)
    if kind == "comment" and "text" in spec and not isinstance(spec["text"], str):
        errs.append("comment: text must be text")
    if kind == "compute_set" and "set" in spec:
        sets = spec["set"]
        if not isinstance(sets, dict) or not sets:
            errs.append("compute_set: set must map parameter ids to formulas")
        else:
            for pid, text in sets.items():
                p = registry.get(pid) if registry is not None else None
                if registry is not None and (p is None or getattr(p, "kind", "") != "settable"):
                    errs.append(f"compute_set: '{pid}' is not a settable parameter here")
                if isinstance(text, bool) or not isinstance(text, (str, int, float)):
                    errs.append(f"compute_set {pid}: the formula must be text")
                    continue
                expression(str(text), pid)
    return errs


def _cond_text(spec) -> str:
    return str(spec.get("condition", "")).strip()


def _values_text(expr, registry, setpoints=None) -> str:
    """'ppms.temperature = 10.03, ppms.field = 0' -- what a condition sees."""
    from . import expr as _expr
    parts = []
    for pid in expr.names:
        try:
            parts.append(f"{pid} = {_expr.format_value(_expr.read_value(registry, pid, setpoints))}")
        except Exception as exc:
            parts.append(f"{pid} = ? ({exc})")
    return ", ".join(parts)


def wait_until(ctx, condition, timeout_s, hold_s=0.0, on_timeout="stop"):
    """Block until `condition` has been true for `hold_s` s without a break.

    Polled from the status cache every WAIT_POLL_S (no acquisitions). Abort
    ends the wait at once (ScanAborted). After timeout_s: on_timeout stop
    raises ScanStopped (a clean stop, the reason in the file), continue logs
    and returns.
    """
    from . import expr as _expr
    registry = ctx["registry"]
    say = ctx.get("log_fn") or (lambda msg: None)
    should_abort = ctx.get("should_abort")
    expr = _expr.parse(condition)
    timeout_s, hold_s = float(timeout_s), float(hold_s or 0.0)
    t0 = time.monotonic()
    true_since = None
    last_log = t0
    while True:
        if should_abort and should_abort():
            raise ScanAborted(f"aborted while waiting until {expr.text}")
        ok = bool(_expr.evaluate(expr, registry))
        now = time.monotonic()
        if ok:
            true_since = now if true_since is None else true_since
            if now - true_since >= hold_s:
                held = f", held {hold_s:g} s" if hold_s else ""
                say(f"wait_until: {expr.text} is true{held} "
                    f"(after {now - t0:.0f} s)")
                return
        else:
            true_since = None
        if now - t0 >= timeout_s:
            msg = (f"wait_until timed out after {timeout_s:g} s: {expr.text} "
                   f"({_values_text(expr, registry)})")
            if (on_timeout or "stop") == "continue":
                say(f"{msg}; carrying on (on_timeout: continue)")
                return
            raise ScanStopped(msg, whole_queue=(on_timeout == "stop_all"))
        if now - last_log >= WAIT_LOG_S:
            last_log = now
            held = 0.0 if true_since is None else now - true_since
            say(f"waiting: {_values_text(expr, registry)} (want {expr.text}), "
                f"held {held:.0f}/{hold_s:g} s, {now - t0:.0f}/{timeout_s:g} s")
        left = timeout_s - (now - t0)
        if true_since is not None:
            left = min(left, hold_s - (now - true_since))
        time.sleep(max(0.0, min(WAIT_POLL_S, left)))


def delay(ctx, seconds):
    """Sleep `seconds`, looking at Abort every DELAY_POLL_S (ScanAborted)."""
    say = ctx.get("log_fn") or (lambda msg: None)
    should_abort = ctx.get("should_abort")
    seconds = float(seconds)
    t0 = time.monotonic()
    last_log = t0
    while True:
        if should_abort and should_abort():
            raise ScanAborted(f"aborted while waiting {seconds:g} s")
        now = time.monotonic()
        left = seconds - (now - t0)
        if left <= 0:
            return
        if now - last_log >= WAIT_LOG_S:
            last_log = now
            say(f"waiting: {now - t0:.0f}/{seconds:g} s")
        time.sleep(min(DELAY_POLL_S, left))


def pause_for_operator(ctx, message, headless="fail"):
    """Wait until the operator answers Continue (return) or Abort scan
    (ScanStopped). `ctx["on_pause"](message, answer)` shows the question --
    `answer(True)` = Continue, `answer(False)` = Abort -- and is called with
    (None, None) when the question is gone. Abort pressed elsewhere ends the
    wait too. Without on_pause: headless fail -> RuntimeError, continue -> log.
    """
    say = ctx.get("log_fn") or (lambda msg: None)
    on_pause = ctx.get("on_pause")
    if on_pause is None:
        if (headless or "fail") == "continue":
            say(f"pause (no one to ask -- carrying on, headless: continue): {message}")
            return
        raise RuntimeError(
            f"pause step {message!r}: this run has no operator to answer it "
            f"(no GUI). Run it from the Scan Builder, or give the step "
            f"headless: continue to only log the message")
    answered = threading.Event()
    box = {"go_on": None}

    def answer(go_on):
        # True = Continue, False = Abort scan, "all" = Abort all (the queue too)
        box["go_on"] = go_on
        answered.set()

    say(f"PAUSED for the operator: {message}")
    should_abort = ctx.get("should_abort")
    on_pause(message, answer)
    try:
        while not answered.wait(PAUSE_POLL_S):
            if should_abort and should_abort():
                raise ScanAborted(f"aborted while paused ({message})")
    finally:
        try:
            on_pause(None, None)             # the question goes, whatever happened
        except Exception:
            pass
    if box["go_on"] == "all":
        raise ScanStopped(f"the operator chose Abort ALL at the pause: {message}",
                          whole_queue=True)
    if not box["go_on"]:
        raise ScanStopped(f"the operator chose Abort at the pause: {message}")
    say("operator: Continue")


def add_comment(ctx, text):
    """Append {time, point, index, text} to the run's comments (file attr)."""
    import json
    from . import expr as _expr
    say = ctx.get("log_fn") or (lambda msg: None)
    filled, bad = _expr.fill_placeholders(str(text), ctx["registry"], ctx.get("current"))
    for pid in bad:
        say(f"comment: warning: {{{pid}}} is not a parameter that can be read "
            f"here -- left as text")
    inside = ctx.get("moment") not in ("before_scan", "after_scan", None)
    entry = {"time": datetime.now().isoformat(timespec="seconds"),
             "point": int(ctx.get("flat", 0)) + 1 if inside else None,
             "index": [int(i) for i in ctx.get("index", ())] if inside else None,
             "text": filled}
    comments = ctx.setdefault("comments", [])
    comments.append(entry)
    ctx.setdefault("ds_attrs", {})["comments"] = json.dumps(comments)
    where = f" (point {entry['point']})" if inside else ""
    say(f"comment{where}: {filled}")


def _computed(p, text, registry, setpoints=None) -> float:
    """compute_set: the formula's value, REFUSED (not clamped) outside limits.

    Settable.set clamps silently -- right for a typed setpoint the builder has
    already clamped, wrong for a formula: "2.8e9 + 28e6 * field" landing on the
    instrument's upper limit is a measurement at the wrong frequency that looks
    fine. So the step fails, and on_error decides.
    """
    from . import expr as _expr
    v = _expr.evaluate(str(text), registry, setpoints)
    if isinstance(v, str):
        raise ValueError(f"{p.id} = {text}: the formula gives text ({v!r}), not a number")
    v = float(v)
    if not math.isfinite(v):
        raise ValueError(f"{p.id} = {text}: the formula gives {v}")
    lo, hi = getattr(p, "limits", (None, None))
    if lo is not None and not (lo <= v <= hi):
        raise ValueError(f"{p.id} = {text} = {v:g} is outside its limits "
                         f"[{lo:g}, {hi:g}]")
    return v


@action("call")
def _call(ctx, **args):
    """A ROUTINE: sets and actions in the order written, then put things back.

    args: {"set": {param_id: value, ...}, "action": action_id} (both optional),
    or {"steps": [{"set": {...}}, {"action": id}, ...]} for several actions or
    any other order -- see routine_steps(). "Go to the reference field, THEN
    take the reference"; "find focus, THEN save the pattern, THEN save a
    picture". Each set is the Settable's BLOCKING set, so the magnet has
    settled before the VNA sweeps; each action blocks until it has finished.

    THE RESTORE. Afterwards -- ONCE, after the last step, not between steps --
    every parameter this routine touched that the scan had ALREADY set (a
    condition, or an axis sitting at a value; the engine keeps them in
    ctx["current"]) is set back. A reference taken at 150 mT in the middle of
    a scan must not leave the scan at 150 mT: the engine only re-sets an axis
    when its INDEX changes, so the next point -- and with zig-zag the whole
    next row -- would be measured at 150 mT under coordinates that say
    otherwise. Parameters the scan has not set yet (the axis at before_scan)
    are left alone; the first point sets them anyway.

    WHEN (2026-12-04): after a POINT (an end-of-sweep routine, after_point)
    the restore is DEFERRED to the next point in a step scan: what the routine
    set holds until then, and the next point sets every moved parameter to
    ITS value before it measures (an axis via ctx["resend"], a condition via
    ctx["restore_next"]). So "field -> 0 V at the end of each sweep" really
    rests the magnet at 0 V (through a temperature ramp, say) and the next
    sweep starts straight from 0 V, instead of 0 V -> back to the last field.
    Everywhere else (before_point, the axis routines, before_scan, a fly
    scan, the very last point) the restore runs right here, as described.

    Why once, at the end: take [set field 190, run reference, set field 0] at
    before_scan. With the field a CONDITION of 50 mT it runs 190 -> reference
    -> 0 -> back to 50, because 50 is what the scan says it was measured at.
    (Putting things back after EVERY action would add a pointless 190 -> 50
    ramp in the middle.) With the field an AXIS it runs 190 -> reference -> 0,
    and the first point then sets the field. A parameter set twice is compared
    with its LAST value and restored once.

    Not at after_scan: nothing is measured afterwards, and "field -> 0 at the
    end" is exactly the thing that must NOT be undone.

    After an ABORT (ctx["aborted"]), the after-scan routine still sends every
    command, but the operator's Abort also cuts each WAIT short: they pressed
    Abort to stop waiting, and a wait that can never finish (a magnet that will
    not stabilise) must not hold the window for its whole timeout. The field
    still goes to 0; the routine just does not watch it arrive.
    """
    registry = ctx["registry"]
    current = ctx.setdefault("current", {})
    moment = ctx.get("moment", "")
    # What the log calls this routine: "start of each sweep of x" reads better
    # than the engine moment it fires at ("before_point").
    label = ctx.get("hook_label") or moment
    say = ctx.get("log_fn") or (lambda msg: None)
    try:
        steps = routine_steps(args)
    except ValueError as exc:
        raise KeyError(f"{label} routine: {exc}") from None

    # Check EVERY id before moving anything. Driving the magnet to 150 mT and
    # only then finding the action misspelled leaves the sample somewhere odd
    # with nothing measured. (validate() normally catches this before a run;
    # this is for a caller that did not validate.)
    params, acts = {}, {}
    get_action = getattr(registry, "get_action", None)
    for kind, ident, *rest in steps:
        if kind == "set":
            p = registry.get(ident)
            if p is None or getattr(p, "kind", "") != "settable":
                raise KeyError(f"{label} routine: '{ident}' is not a settable parameter "
                               f"here (is its module connected?)")
            params[ident] = p
        elif kind == "action":
            act = get_action(ident) if get_action else None
            if act is None:
                raise KeyError(f"{label} routine: no action '{ident}' here "
                               f"(is its module connected?)")
            acts[ident] = act
            probs = action_arg_problems(act, rest[0] if rest else {})
            if probs:
                raise KeyError(f"{label} routine: {probs[0]}")
        else:
            # a generic step: `ident` is its spec
            probs = step_problems(kind, ident, registry, moment)
            if probs:
                raise KeyError(f"{label} routine: {probs[0]}")
            if kind == "compute_set":
                for pid in ident["set"]:
                    params[pid] = registry.get(pid)

    # after the scan ended on an ERROR (engine.after_error), every step is
    # tried: "RF off" must still run when "field -> 0" failed before it
    carry_on = ctx.get("on_error") == "continue" or bool(ctx.get("after_error"))

    def step(what, fn, quiet=False):
        # `quiet`: the per-point checks (abort_if, skip_if, comment) say
        # nothing unless something HAPPENS -- "check ... done" at every point
        # of a 10 000-point map would bury the log.
        if not quiet:
            say(f"{label}: {what} ...")
        try:
            fn()
        except (SkipPoint, ScanStopped) as exc:
            if isinstance(exc, ScanStopped) and ctx.get("aborted"):
                say(f"{label}: {what} -- {exc} (already aborting)")
                return
            raise                             # a condition came true: not a failure
        except ScanAborted:
            if not ctx.get("aborted"):
                raise                         # Abort pressed DURING the routine
            say(f"{label}: {what} sent, not waited for (aborted)")
            return
        except Exception as exc:
            # on_error: continue -- say it and go on. The REST of the routine
            # still runs, the restore above all: a routine that moved the
            # magnet and then failed its action must still put the field back.
            if not carry_on:
                raise
            say(f"{label}: {what} FAILED ({exc}); carrying on")
            return
        if not quiet:
            say(f"{label}: {what} done")

    def condition(kind, spec):
        """abort_if / skip_if: evaluate; act if true."""
        from . import expr as _expr
        expr = _expr.parse(spec["condition"])
        point = int(ctx.get("flat", 0)) + 1

        def check():
            # a parameter the scan set for this point is read as its setpoint
            # (expr.read_value): "this point", not the instrument's last frame
            setpoints = ctx.get("current")
            if not _expr.evaluate(expr, registry, setpoints):
                return
            seen = _values_text(expr, registry, setpoints)
            if kind == "abort_if":
                where = (f" at {moment}" if moment == "before_scan"
                         else f" at point {point}")
                scope = spec.get("scope") or "scan"
                raise ScanStopped(f"abort_if {expr.text}{where} ({seen})"
                                  + (" -- abort ALL" if scope == "all" else ""),
                                  whole_queue=(scope == "all"))
            say(f"{label}: point {point} skipped -- skip_if {expr.text} ({seen})")
            raise SkipPoint(expr.text)
        step(f"{kind} {expr.text}", check, quiet=True)

    applied = {}          # param -> the LAST value this routine set it to
    skipped = None
    try:
        for kind, ident, *value in steps:
            if kind == "set":
                p = params[ident]
                # a number as a float; an enum option / text as it is
                v = value[0] if not getattr(p, "numeric", True) else float(value[0])
                step(f"set {_fmt(p, v)}", lambda p=p, v=v: p.set(v))
                applied[ident] = v
            elif kind == "action":
                act = acts[ident]
                # the step's "Advanced" options (value[0]) go to the module;
                # whatever they leave out is the module's own default
                a_args = value[0] if value else None
                what = f"run {act.id}" + (f" ({args_text(a_args)})" if a_args else "")
                step(what, lambda act=act, a=a_args: act.run(context=action_context(ctx),
                                                             args=a or None))
            elif kind == "compute_set":
                for pid, text in ident["set"].items():
                    p, box = params[pid], {}

                    def do(p=p, pid=pid, text=text, box=box):
                        v = _computed(p, text, registry, ctx.get("current"))
                        say(f"{label}: {pid} = {text} -> {_fmt(p, v)}")
                        p.set(v)
                        box["v"] = v
                    step(f"set {pid} = {text}", do)
                    if "v" in box:
                        applied[pid] = box["v"]
            elif kind == "wait_until":
                step(f"wait until {_cond_text(ident)}",
                     lambda s=ident: wait_until(ctx, s["condition"], s["timeout_s"],
                                                s.get("hold_s", 0.0),
                                                s.get("on_timeout") or "stop"))
            elif kind in ("abort_if", "skip_if"):
                condition(kind, ident)
            elif kind == "delay":
                step(f"waiting {float(ident['seconds']):g} s",
                     lambda s=ident: delay(ctx, s["seconds"]))
            elif kind == "pause":
                step(f"pause: {ident.get('message', '')}",
                     lambda s=ident: pause_for_operator(ctx, s.get("message", ""),
                                                        s.get("headless") or "fail"))
            elif kind == "comment":
                step("comment", lambda s=ident: add_comment(ctx, s.get("text", "")),
                     quiet=True)
            elif kind == "record":
                # a FRESH reading into the file (record.py); sets nothing, so
                # the restore below is untouched by it
                from .record import record_name, take
                step(f"record {record_name(ident)}", lambda s=ident: take(ctx, s),
                     quiet=True)
    except SkipPoint as exc:
        # skip_if: the rest of the routine does not run, but the RESTORE does
        # -- a routine that moved the field and then skipped the point must not
        # leave the next point to be measured at the moved field.
        skipped = exc

    if moment != "after_scan":
        # DEFERRED RESTORE (2026-12-04). After a point (an end-of-sweep
        # routine, an after_point routine) nothing is measured until the NEXT
        # point, so putting things back right now is pointless when that point
        # sets them anyway -- and it made "field -> 0 V at the end of each
        # sweep" impossible: the routine set 0 V and its restore drove the
        # magnet straight back (the GGG scan of 2026-12-04 sat at +50 V through
        # a whole temperature ramp). So, when there IS a next point and the
        # engine supports it (ctx["defer_restore"]; step scans, not fly rows):
        #   * an AXIS parameter: its dim is marked for re-sending
        #     (ctx["resend"]), so the next point sets it to ITS value even if
        #     the index did not change -- straight from 0 V to the next field;
        #   * a CONDITION: put back right before the next point is set
        #     (ctx["restore_next"], engine._measure_point).
        # The data stay exactly as safe as before (nothing is ever measured
        # at the moved value), and the routine's value HOLDS until then.
        # At before_point / an axis routine the point is measured right after,
        # so the restore there stays immediate.
        total = int(math.prod(ctx.get("shape") or ())) if ctx.get("shape") else 0
        defer = (moment == "after_point" and ctx.get("defer_restore")
                 and int(ctx.get("flat", 0)) + 1 < total)
        dim_of = ctx.get("dim_of_param") or {}
        for pid, value in applied.items():
            if pid not in current:
                continue
            back = current[pid]
            # Skip a restore that changes nothing: a condition the routine set
            # to its own value (angle 45 while the scan holds 45) costs a
            # settle wait for no reason.
            from .registry import same_value
            if same_value(back, value, 1e-12):
                continue
            p = params[pid]
            if defer:
                if pid in dim_of:
                    ctx.setdefault("resend", set()).add(dim_of[pid])
                else:
                    ctx.setdefault("restore_next", {})[pid] = back
                say(f"{label}: {_fmt(p, value)} holds until the next point "
                    f"(which sets {pid} again)")
                continue
            step(f"restore {_fmt(p, back)}", lambda p=p, v=back: p.set(v))
    if skipped is not None:
        raise skipped


def _single_step(kind):
    """{when: ..., action: abort_if, args: {condition: ...}} = a routine of
    that ONE step: the same checks, the same logging, the same restore."""
    def run_one(ctx, **args):
        _call(ctx, steps=[{kind: args}])
    run_one.__name__ = f"_{kind}"
    return run_one


for _kind in STEP_KINDS:
    ACTIONS[_kind] = _single_step(_kind)


def action_context(ctx) -> dict:
    """Where the scan is, for actions that save something next to the data.

    data_dir / data_stem = the folder and file name (without .nc) the
    measurement is written to, or "" when the run is not saved; moment =
    "before" / "after" at before_scan / after_scan, else "p00042" (the point,
    counting from 1), so several saves in one scan do not overwrite each other.
    """
    from pathlib import Path
    p = ctx.get("data_path")
    moment = ctx.get("moment", "")
    tag = {"before_scan": "before", "after_scan": "after"}.get(
        moment, f"p{int(ctx.get('flat', 0)) + 1:05d}")
    return {"data_dir": str(Path(p).parent) if p else "",
            "data_stem": Path(p).stem if p else "",
            "moment": tag}


def sweep_block(shape, dim_names, axis) -> int | None:
    """Points in one sweep of `axis`: prod(shape[a:]). None if not a dim."""
    if axis not in (dim_names or []):
        return None
    return int(math.prod(shape[list(dim_names).index(axis):]))


def _each_sweep_fires(h, moment, flat, total, block, visit=None,
                      first=None) -> bool:
    every = max(1, int(h.get("every") or 1))
    if (first is not None and flat == first and moment == "before_point"
            and (h.get("edge") or "start") == "start"):
        # a CONTINUED measurement (continuation.py) starts at `first`: every
        # sweep already under way there gets its start routine now (an
        # autofocus at the start of a row, for a scan continued mid-row)
        return (flat // block) % every == 0
    if visit is not None:
        # With a SCOUT PASS (scout.py) the points left out are never visited, so
        # the edges of a sweep are its first and last MEASURED points: an
        # autofocus "at the start of each row" still runs on a row whose first
        # point is substrate, and not at all on a row that is all substrate.
        start = (flat // block) * block
        if (h.get("edge") or "start") == "start":
            return (moment == "before_point" and not visit.any_in(start, flat)
                    and (flat // block) % every == 0)
        end = start + block
        return (moment == "after_point" and not visit.any_in(flat + 1, end)
                and end < total and (end // block) % every == 0)
    if (h.get("edge") or "start") == "start":
        return (moment == "before_point" and flat % block == 0
                and (flat // block) % every == 0)
    done = flat + 1                      # points finished, this one included
    return (moment == "after_point" and done % block == 0 and done < total
            and (done // block) % every == 0)


def firings(hook, shape, dim_names) -> int | None:
    """How many times `hook` fires in a scan of this shape (None: can't say).

    For the builder's summary ("fires 12x"), so the cost of a routine that runs
    throughout is visible before Run. Counted from the same rules run_hooks
    applies; a test checks the two agree.
    """
    total = int(math.prod(shape)) if shape else 0
    when = hook.get("when")
    if when == "every_n_points":
        n = int(hook.get("n") or 0)
        return -(-total // n) if n > 0 else None
    if when == "each_sweep":
        block = sweep_block(shape, dim_names, hook.get("axis"))
        if not block:
            return None
        sweeps = total // block
        every = max(1, int(hook.get("every") or 1))
        if (hook.get("edge") or "start") == "start":
            return -(-sweeps // every)
        return (sweeps - 1) // every
    if when in ("before_scan", "after_scan"):
        return 1
    if when in ("before_point", "after_point"):
        return total
    return None


def describe_trigger(hook) -> str:
    """'start of each sweep of x', 'every 100 points' -- for logs and summaries."""
    when = hook.get("when")
    if when == "every_n_points":
        return f"every {hook.get('n')} points"
    if when == "each_sweep":
        every = max(1, int(hook.get("every") or 1))
        which = "each sweep" if every == 1 else f"every {every}. sweep"
        return f"{hook.get('edge') or 'start'} of {which} of {hook.get('axis')}"
    return str(when)


def run_hooks(hooks, moment, ctx, axis_name=None):
    """Fire every hook whose trigger matches this moment."""
    flat = ctx.get("flat", 0)
    shape = ctx.get("shape") or ()
    total = int(math.prod(shape)) if shape else 0
    # the scout pass's visiting record (scout.Visit), or None: "every n points"
    # then counts MEASURED points, the ones that cost time
    visit = ctx.get("visit")
    nth = int(visit.before[flat]) if visit is not None else flat
    for h in hooks:
        when = h.get("when")
        axis_bound = when in ("before_axis", "after_axis")
        block = (sweep_block(shape, ctx.get("dim_names"), h.get("axis"))
                 if when == "each_sweep" else None)
        fire = (
            # An axis hook must NOT fire on the bare `when == moment` match:
            # that made {when: before_axis, axis: field} fire whenever ANY axis
            # changed, i.e. at every point of the inner loop. Harmless for a
            # stub autofocus; a routine that drives the magnet would run on
            # every point. (Fixed 2026-09-16.)
            (when == moment and not axis_bound)
            or (when == "every_n_points" and moment == "before_point"
                and h.get("n") and nth % int(h["n"]) == 0)
            or (block and _each_sweep_fires(h, moment, flat, total, block, visit,
                                            ctx.get("continue_start")))
            or (axis_bound and moment == when and h.get("axis") == axis_name)
        )
        if not fire:
            continue
        fn = ACTIONS.get(h.get("action"))
        if fn:
            # The moment a hook fires AT, which is not always its `when`
            # (every_n_points fires at before_point): `call` needs the real one
            # to know whether a restore is wanted.
            ctx["moment"] = moment
            ctx["hook_label"] = (describe_trigger(h)
                                 if when in ("each_sweep", "every_n_points") else moment)
            ctx["on_error"] = h.get("on_error") or "stop"
            try:
                fn(ctx, **(h.get("args") or {}))
            except (ScanAborted, SkipPoint):
                raise                    # an Abort / a stop / a skip: not failures
            except Exception as exc:
                # `call` handles its own steps; this catches the rest (a plain
                # action that failed, or a routine that could not even start).
                if ctx["on_error"] != "continue":
                    raise
                say = ctx.get("log_fn") or (lambda msg: None)
                say(f"{ctx['hook_label']}: {h.get('action')} FAILED ({exc}); "
                    f"carrying on")
            finally:
                ctx.pop("hook_label", None)
                ctx.pop("on_error", None)
