"""
engine.py — run a recipe over a registry into an N-dimensional dataset.

The core is an ODOMETER over the compiled dims (dims[0] = outermost/slowest).
At each grid point it sets only the parameters of dims whose index changed
(outer dims change rarely, so we don't re-command them every point), fires the
matching hooks, reads every detector, and stores the values at the multi-index.
Result: an xarray.Dataset with one named/units-carrying coordinate per dim and
one data variable per detector — self-describing, arbitrary-N-D, netCDF-ready.

There is no loop-count limit: 1-D, 2-D, 5-D are all the same code path. A
2-D grid of two knobs (an XY map, field x frequency) is just two of the dims
(from a `grid` axis).
"""

from __future__ import annotations

import inspect
import json
import time
from datetime import datetime

import numpy as np
import xarray as xr

from .errors import (RoutineError, ScanAborted, ScanFault, ScanStopped, SkipPoint,
                     faults_of_error, format_faults)
from .hooks import STEP_KINDS, routine_steps, run_hooks
from .hooks import _fmt as _fmt_set       # "ls331.setpoint_1 = 5 K", as routines say it
from .repeat import average_index, collapse, pace
from .snapshot import (ATTR_END, MISSING, diff_config, path_text, provenance,
                       snapshot_attrs)
from .storage import COMPRESSION, COUNT, FLOAT, storage_of
from . import framestore as FS


# ─────────────────────────── faults and the PAUSE ────────────────────────────
#
# Lukas, 2026-09-28: a failed hardware read must be loud (A), and when an
# instrument reports a fault (a lost tracking pattern, an interlock, a
# hardware error) the measurement must stop or pause for the operator (B).
# Which instrument does not matter here: each module says so in its status
# (`hw_error`, `fault`; guide 6b). So before the detectors of a point are read, and again after, the engine
# asks the registry's `fault_check` whether every instrument the scan uses can
# be trusted. If not:
#   * with a pause handler (`on_fault`, the GUI's): PAUSED -- report the faults,
#     wait until they are gone (or Abort), then measure the point AGAIN, from
#     setting its parameters on. The reading taken during the fault is thrown
#     away: it is exactly the kind of number that looks fine and is wrong.
#   * without one (a script): raise ScanFault, with the points measured so far.

#: Seconds between fault checks while PAUSED.
PAUSE_POLL_S = 0.5


class _Guard:
    """The engine's fault check and pause, one object for _sweep and fly_sweep."""

    def __init__(self, check, ids, on_fault, should_abort, log, poll_s):
        self._check, self._ids = check, ids
        self.on_fault, self.should_abort = on_fault, should_abort
        self.log, self.poll_s = log, poll_s
        self.pauses = 0
        #: (detector, value) pairs already reported as "not one of its options"
        self.unknown_warned: set = set()

    def faults(self) -> list:
        if self._check is None:
            return []
        try:
            return list(self._check(self._ids) or [])
        except Exception as exc:          # a broken check is itself a fault
            return [("scan", f"fault check failed ({exc})")]

    def hold(self, faults, where: str, cause=None):
        """PAUSE until `faults` are gone, or raise (no handler / Abort).

        Returns normally when the faults have cleared -- the caller then
        measures the point again. Raises ScanAborted when Abort is pressed
        while paused (the ordinary abort path: after-scan routine, partial
        data kept), ScanFault when there is nobody to pause for.
        """
        text = format_faults(faults)
        if cause is not None and str(cause) not in text:
            text += f" [{cause}]"
        if self.on_fault is None:
            raise ScanFault(f"scan stopped at {where}: {text}", faults)
        self.pauses += 1
        self.log(f"PAUSED at {where}: {text}")
        last = list(faults)
        self.on_fault(last)
        try:
            while True:
                if self.should_abort and self.should_abort():
                    raise ScanAborted(f"aborted while paused ({text})")
                time.sleep(self.poll_s)
                now = self.faults()
                if not now:
                    self.log(f"faults cleared -- resuming; measuring {where} again")
                    return
                if now != last:
                    last = now
                    self.on_fault(now)
        finally:
            self.on_fault([])             # the banner goes, whatever happened


# ───────────────────── the OPERATOR's pause (2026-10-07) ─────────────────────
#
# Lukas asked for a "pause button" next to Run and Abort: hold the scan (to
# refill a cryostat, look at the sample, let a colleague use the magnet for a
# minute) without losing it. This is NOT the fault pause above -- nothing is
# wrong, and nothing is measured again. It takes effect only BETWEEN points,
# exactly where Abort is looked at: a point that has started (its setpoints
# sent, an instrument settling, a detector acquiring) is always finished first,
# so a held scan never leaves half a point behind.

#: Seconds between looks at the operator's Resume / Abort while held. Short:
#: the person pressing Resume wants to see the scan carry on at once.
USER_PAUSE_POLL_S = 0.1


def _hold_for_operator(ctx, should_abort, where: str) -> bool:
    """Wait here while the operator has the scan paused. True = Abort pressed.

    `ctx["should_pause"]` is the caller's callable (None = never paused: the
    behaviour before 2026-10-07, unchanged). The time spent held is added to
    `ctx["user_paused_s"]`, so the ETA (time so far / points so far) is not
    inflated by a coffee break.
    """
    should_pause = ctx.get("should_pause")
    if should_pause is None or not should_pause():
        return False
    log = ctx.get("log_fn") or (lambda msg: None)
    t_hold = time.monotonic()
    log(f"PAUSED by the operator before {where}")
    try:
        while should_pause():
            # Abort while paused is an ordinary Abort between points: the
            # caller returns "aborted", the after-scan routine runs and the
            # points measured so far are kept.
            if should_abort and should_abort():
                log("aborted while paused")
                return True
            time.sleep(USER_PAUSE_POLL_S)
    finally:
        ctx["user_paused_s"] = ctx.get("user_paused_s", 0.0) + (time.monotonic() - t_hold)
    if should_abort and should_abort():   # Resume and Abort in the same breath
        return True
    log("resumed")
    return False


def _used_ids(recipe, compiled, registry) -> set:
    """Every parameter / action id this scan touches, for the fault check.

    Only the instruments a scan USES are asked about: a module that is merely
    connected must not pause somebody else's measurement.
    """
    ids = set(recipe.fixed or {}) | set(compiled.detectors)
    for d in compiled.dims:
        ids |= {pid for pid, _ in d.params}
    for ax in recipe.axes or []:
        if isinstance(ax, dict):
            for key in ("readback", "move", "speed_param"):
                if ax.get(key):
                    ids.add(ax[key])
    for h in recipe.hooks or []:
        name = h.get("action")
        if name == "call" or name in STEP_KINDS:
            args = (h.get("args") or {}) if name == "call" else \
                {"steps": [{name: h.get("args") or {}}]}
            try:
                for step in routine_steps(args):
                    if step[0] in STEP_KINDS:
                        ids |= _step_ids(step[0], step[1])
                    else:
                        ids.add(step[1])
            except ValueError:
                pass
    w = getattr(recipe, "window", None)
    if isinstance(w, dict):
        # the window READS its predictor's inputs at every point (a field, an
        # angle, ...): a faulted magnet would put the window in the wrong place
        from .window import upgrade as _upgrade_window
        for v in ((_upgrade_window(w) or {}).get("inputs") or {}).values():
            if isinstance(v, str):
                ids.add(v)
    m = getattr(recipe, "scout", None)
    if isinstance(m, dict):
        if isinstance(m.get("detector"), str) and not m.get("from"):
            ids.add(m["detector"])       # the scout pass reads it
        if isinstance(m.get("settings"), dict):
            ids |= set(m["settings"])    # ... and sets these for its duration
    return ids


def _step_ids(kind: str, spec) -> set:
    """The parameter ids a generic routine step reads or sets.

    A condition READS (the fault check then covers the instrument a wait is
    watching); compute_set also SETS its target.
    """
    from .expr import ExprError, parse
    out: set = set()
    if not isinstance(spec, dict):
        return out
    texts = []
    if kind in ("wait_until", "abort_if", "skip_if"):
        texts.append(spec.get("condition"))
    if kind == "record" and isinstance(spec.get("detectors"), list):
        out |= {d for d in spec["detectors"] if isinstance(d, str)}   # it READS them
    if kind == "compute_set" and isinstance(spec.get("set"), dict):
        out |= set(spec["set"])
        texts += [str(t) for t in spec["set"].values()]
    for t in texts:
        try:
            out |= set(parse(t).names)
        except ExprError:
            pass
    return out


def _unravel(flat: int, shape: tuple[int, ...]) -> tuple[int, ...]:
    idx = []
    for s in reversed(shape):
        idx.append(flat % s)
        flat //= s
    return tuple(reversed(idx))


# ZIG-ZAG PER AXIS (2026-10-11): "dim k runs backwards on every other SWEEP
# of k", counting the sweeps by the flat index of the dims outside it. This is
# the ONLY zig-zag rule. (The old scan-wide rule -- reverse dim k when the SUM
# of the outer indices is odd -- was removed the same day, Lukas: "only focus
# on the new code". It started the first row after each outer step at the
# wrong end when a middle axis had an even number of points. A recipe that
# still says scan-wide `zigzag: true` is translated into per-axis flags when
# it is read: recipe.upgrade_scan_wide_zigzag.)

def _serpentine(idx: tuple[int, ...], shape: tuple[int, ...], flags) -> tuple[int, ...]:
    """Per-axis zig-zag: dim k (flags[k] True, k >= 1) is reversed on every
    other sweep of it. The index of the point is unchanged -- only the ORDER
    of visiting -- so the data are the same as without zig-zag."""
    out = list(idx)
    sweep = 0                      # flat index of idx[:k] in shape[:k]
    for k in range(1, len(shape)):
        sweep = sweep * shape[k - 1] + idx[k - 1]
        if k < len(flags) and flags[k] and sweep % 2:
            out[k] = shape[k] - 1 - idx[k]
    return tuple(out)


def visit_index(idx: tuple[int, ...], shape: tuple[int, ...], flags) -> tuple[int, ...]:
    """The grid index the odometer visits at raw (C-order) index `idx`.
    `flags` come from recipe.dim_zigzag (sliced to `shape`'s dims when only
    some dims are walked: a fly scan's outer dims, a scout's)."""
    if any(flags):
        return _serpentine(idx, shape, flags)
    return idx


# ───────────────────── progress: HOW FAR, and WHERE (2026-10-02) ─────────────
#
# on_progress(done, total, eta_s) said how far a scan was, not where: the GUI
# could show "25 / 125" but not "frequency 1000 MHz (1/5), scan_ix 24 (25/25)".
# Working that out in the GUI would mean repeating the visiting ORDER there
# (zig-zag reverses every other pass), and two copies of an order drift apart.
# So the engine, which already knows the index it just measured, hands it over
# as a keyword: on_progress(done, total, eta_s, where={...}). A callback written
# for the old three arguments is still called with three -- every existing
# script and test keeps working.

def where_of(dims, idx, flat=None, registry=None, row=None) -> dict:
    """WHERE a point is: its grid index and every axis's value there.

    `idx` may be shorter than `dims` (a fly scan knows the outer index of a
    row, not a pixel inside it): those axes get i = value = None.
    {"index": idx, "flat": flat, "row": row (fly: (row, n_rows)) or None,
     "axes": [{"name", "params", "i", "n", "value", "unit"}, ...]}
    """
    axes = []
    for k, d in enumerate(dims):
        i = int(idx[k]) if k < len(idx) else None
        unit = ""
        if registry is not None and d.params:        # a repeat has no parameter
            p = registry.get(d.params[0][0])
            unit = getattr(p, "unit", "") or ""
        axes.append({"name": d.name, "params": [q for q, _ in d.params],
                     "i": i, "n": int(d.size), "unit": unit,
                     "value": None if i is None else _plain_value(d.coord[i])})
    return {"index": tuple(int(i) for i in idx), "flat": flat, "row": row,
            "axes": axes}


def _coord_values(vals):
    """A dim's values as a coordinate array: unchanged when numeric; an
    object array of setpoints (an enum's options) as TEXT, which xarray
    writes as a netCDF-4 variable-length string and reads back as str."""
    if getattr(vals, "dtype", None) is not None and vals.dtype == object:
        return np.array([str(v) for v in vals], dtype=object)
    return vals


def _plain_value(v):
    """A coordinate value for a progress report: a float for a number, the
    option / text itself for an enum or string axis (2026-10-12)."""
    if isinstance(v, str):
        return v
    try:
        return float(v)
    except (TypeError, ValueError):
        return str(v)


def _progress_reporter(on_progress):
    """Wrap `on_progress` so the engine can always pass `where=`, and a
    callback that does not take it is called exactly as before."""
    if on_progress is None:
        return None
    try:
        params = inspect.signature(on_progress).parameters.values()
        takes = any(p.name == "where" or p.kind is p.VAR_KEYWORD for p in params)
    except (TypeError, ValueError):         # a builtin without a signature
        takes = False

    def report(done, total, eta, where=None):
        if takes and where is not None:
            on_progress(done, total, eta, where=where)
        else:
            on_progress(done, total, eta)
    return report


def run(recipe, registry, on_progress=None, should_abort=None,
        created_iso: str | None = None, on_point=None,
        on_log=None, data_path=None, on_fault=None, fault_check=None,
        pause_poll_s: float = PAUSE_POLL_S, on_window=None,
        attrs=None, on_pause=None, should_pause=None,
        on_scout=None, continue_from=None) -> xr.Dataset:
    """Execute `recipe` against `registry` -- ONE scan per instrument at a time.

    Before anything moves, every instrument the scan uses is claimed for it
    (`registry.scan_claim`, suite_common/control.py): Lukas, 2026-09-29, "make
    sure there is no more than one scanning core running the same
    instruments". A second suite -- on this PC or another -- gets ScanBusy
    naming the scan that holds it, and nothing of this scan has been sent. The
    claim is given back at the end, also after an abort or an error. The rest
    is `_run` (below).
    """
    claim = getattr(registry, "scan_claim", None)
    if claim is None:
        return _run(recipe, registry, on_progress, should_abort, created_iso,
                    on_point, on_log, data_path, on_fault, fault_check,
                    pause_poll_s, on_window, attrs, on_pause, should_pause,
                    on_scout, continue_from)
    errs = recipe.validate(registry)
    if errs:
        raise ValueError("invalid recipe:\n  - " + "\n  - ".join(errs))
    ids = _used_ids(recipe, recipe.compile(registry), registry)
    release = claim(ids, getattr(recipe, "name", "") or "scan", on_log)
    try:
        return _run(recipe, registry, on_progress, should_abort, created_iso,
                    on_point, on_log, data_path, on_fault, fault_check,
                    pause_poll_s, on_window, attrs, on_pause, should_pause,
                    on_scout, continue_from)
    finally:
        release()


def _run(recipe, registry, on_progress=None, should_abort=None,
         created_iso: str | None = None, on_point=None,
         on_log=None, data_path=None, on_fault=None, fault_check=None,
         pause_poll_s: float = PAUSE_POLL_S, on_window=None,
         attrs=None, on_pause=None, should_pause=None,
         on_scout=None, continue_from=None) -> xr.Dataset:
    """Execute `recipe` against `registry`. Returns an xarray.Dataset.

    continue_from                   : a continuation.Continuation -- CONTINUE
                                      an earlier measurement: its values are
                                      copied in first and the odometer starts
                                      at continue_from.start (continuation.py).

    on_pause(message, answer)       : for the `pause` routine step (hooks.py):
                                      show `message` to the operator; call
                                      answer(True) for Continue, answer(False)
                                      for Abort scan -- from any thread. Called
                                      again with (None, None) when the question
                                      is gone (answered, or Abort pressed).
                                      Without it a pause step fails, or with
                                      headless: continue only logs.

    on_progress(done, total, eta_s) : optional callback for a GUI/CLI. eta_s
                                      is MEASURED (time so far / points so far
                                      x points left), so settling and routines
                                      are in it. If it also takes a `where`
                                      keyword it gets where_of(...) of the
                                      point just measured (see above); a fly
                                      scan reports it once per row.
    should_abort() -> bool          : optional cooperative stop.
    should_pause() -> bool          : optional OPERATOR pause (2026-10-07).
                                      While it returns True the scan holds
                                      BETWEEN points (a fly scan: between
                                      rows), polling every 0.1 s; the point in
                                      progress is finished first. Abort while
                                      held = an ordinary Abort. None = never
                                      paused (the old behaviour).
    created_iso                     : timestamp string for metadata (time is
                                      injected so runs are reproducible/testable).
    on_point(done, total, snapshot) : called after every point. `snapshot()`
                                      BUILDS the dataset as it stands (points
                                      not measured yet are NaN) -- a factory,
                                      not a dataset, so a caller that is only
                                      redrawing a few times a second does not
                                      pay for one per point. A long scan is
                                      unwatchable if its data only appears at
                                      the end.
    on_fault(faults)               : the PAUSE handler. Called with the list
                                      of Fault(name, message) when the scan
                                      pauses (and again when that list
                                      changes), and with [] when it resumes or
                                      is aborted. Without it a fault STOPS the
                                      scan with ScanFault (a script has nobody
                                      to pause for).
    on_window(state)                : WINDOW only (recipe.window): after
                                      every point, a dict with the predicted
                                      and fitted peak, the window, the tracked
                                      parameter in use -- for a live readout
                                      (WindowRunner.state).
    on_scout(state)                 : SCOUT PASS only (recipe.scout): during
                                      the scout {"phase": "scout", "done",
                                      "total", "eta_s", "where"} after every
                                      scout point; once its mask is made
                                      {"phase": "made", "threshold", "kept",
                                      "of", "measured", "total", ...}.
    attrs                           : extra FILE attributes {name: str} -- the
                                      suite's run info (sample, operator,
                                      project, tags...). Written into every
                                      dataset this run builds.
    fault_check(ids) -> [Fault]     : default `registry.fault_check` (set by
                                      build_lab_registry; the simulator has
                                      none, so nothing is checked).
    on_log(message)                 : what the ROUTINES are doing ("before_scan:
                                      set field = 150 mT ... done"). A routine
                                      can take minutes (a magnet ramp and a
                                      reference sweep) before the first point,
                                      and a progress bar sitting at 0 % says
                                      nothing about why.

    Faults (2026-09-28): before the detectors of a point are read, and again
    after, every instrument the scan uses is checked (dead/silent service,
    `hw_error`, `fault`); on a fault the scan pauses and the point is measured
    AGAIN once it clears (see _Guard). A fly row is checked when it is done
    and flown again.

    Routines: hooks at `before_scan` fire after the conditions are applied and
    before the first point; hooks at `after_scan` fire after the last point --
    and ALSO after an Abort, because "put the magnet back to 0" is exactly what
    you want when you stop a scan early -- and, since 2026-10-06, ALSO after an
    ERROR (Lukas, after a settle timeout left an RF generator on: "yes,
    always"). After an error every step is sent and a failing step is only
    logged; the error itself still surfaces unchanged.
    """
    errs = recipe.validate(registry)
    if errs:
        raise ValueError("invalid recipe:\n  - " + "\n  - ".join(errs))
    on_progress = _progress_reporter(on_progress)

    t_start = time.monotonic()
    # ctx is what hooks see. `current` = every value the ENGINE has set so far
    # ({param_id: value}), kept up to date as it goes: a routine that moves a
    # parameter mid-scan uses it to put that parameter back (hooks.py, `call`).
    current: dict = {}
    # FILE attributes beyond the recipe: which software (provenance), the
    # caller's run info, and -- once the before-scan routines are done -- the
    # instrument snapshot (snapshot.py). Every dataset built from here on
    # (live, checkpoint, abort, end) carries them.
    ds_attrs = {**provenance(), **dict(attrs or {})}
    if getattr(registry, "demo", False):
        # DEMO data (2026-10-12, Lukas: keep the demo, but never let it pass
        # for a measurement): a scan over the toy simulator says so in its
        # header, so a file that ends up next to real data cannot be mistaken
        # for one. Set here, not in the GUI, so a script or a scan server
        # running on the simulator marks its files too.
        ds_attrs["source"] = "demo"
    start_snap = None
    ctx = {"registry": registry, "recipe": recipe, "current": current,
           "ds_attrs": ds_attrs,
           "log_fn": on_log or (lambda msg: None), "aborted": False,
           # where the measurement is written: actions that save something of
           # their own (a camera picture, the pattern) put it next to it
           "data_path": str(data_path) if data_path else None,
           # the routine steps of 2026-10-04 (hooks.py): wait_until and pause
           # must notice Abort; pause asks the operator through on_pause
           "should_abort": should_abort, "on_pause": on_pause,
           # the operator's Pause button (_hold_for_operator), and the seconds
           # spent held so far, which the ETA leaves out
           "should_pause": should_pause, "user_paused_s": 0.0,
           # the scout pass's live readout (scout.py)
           "on_scout": on_scout,
           # the steps add to the SAME ds_attrs as the scan goes: `comments`
           # (comment), `stopped_by` (abort_if, a timed-out wait_until, an
           # Abort answered at a pause), `skipped_points` (skip_if). (Two
           # branches each created a "ds_attrs" here on 2026-10-04; one dict
           # must hold both, or the run info and snapshot would be lost.)
           "comments": [], "skipped": []}

    compiled = recipe.compile(registry)
    check = fault_check if fault_check is not None else getattr(registry, "fault_check", None)
    ctx["guard"] = _Guard(check, _used_ids(recipe, compiled, registry), on_fault,
                          should_abort, ctx["log_fn"], pause_poll_s)

    # IMAGE detectors (framestore.py): refuse a map too big to hold in memory
    # that cannot be written as it goes -- HERE, before the conditions move
    # anything. Uses the frame shapes the modules declared (no network); the
    # allocation below checks again with the coordinates it fetches.
    _check_image_plan(recipe, compiled, registry, data_path, fetch=False)

    def after_scan(aborted: bool):
        ctx["aborted"] = aborted
        run_hooks(compiled.hooks, "after_scan", ctx)

    def after_abort():
        # An abort pressed while something was settling (a condition, a routine,
        # a point). Still an ABORT, so the after-scan routine runs; the caller
        # then re-raises and reports "aborted" exactly as before.
        try:
            after_scan(aborted=True)
        except Exception as exc:          # say it, but do not hide the abort
            ctx["log_fn"](f"after_scan routine failed after abort: {exc}")

    def after_error(err):
        # The scan ends on an ERROR. The after-scan routine runs anyway, as
        # after an Abort -- every step is sent, a step that fails is logged and
        # the next one still runs -- because it is usually what makes the
        # setup safe ("RF output off", "field -> 0"). Lukas 2026-10-06, after a
        # settle timeout left the RF generator on: "yes, always". The error
        # itself is re-raised unchanged by the caller.
        ctx["log_fn"](f"scan ended on an error ({err}); running the after-scan routine")
        ctx["after_error"] = True
        try:
            after_scan(aborted=True)
        except Exception as exc:
            ctx["log_fn"](f"after_scan routine failed after the error: {exc}")

    # CONTINUING an earlier file (continuation.py): checked HERE, before the
    # conditions move anything -- a scan that would not land on the earlier
    # file's grid is refused, not merged
    if continue_from is not None:
        errs = continue_from.check(recipe, compiled, registry)
        if errs:
            raise ValueError("cannot continue this measurement:\n  - "
                             + "\n  - ".join(errs))

    # establish the constant context before sweeping (rf power, unswept freq, …)
    #
    # Each condition is announced like a routine step ("conditions: set X ..."
    # / "... done"): a set WAITS until the instrument has settled, and a
    # temperature setpoint can take an hour to settle. Before 2026-12-07 this
    # said nothing, and the scan server's status showed "starting" with no
    # "now: ..." through a whole cool-down to 5 K (the queue's next scan
    # after one aborted at 250 K). The "..." line is what the scan server and
    # the suite turn into "now: set ls331.setpoint_1 = 5 K (conditions)".
    say = ctx["log_fn"]
    try:
        for pid, val in recipe.fixed.items():
            p = registry.get(pid)
            try:
                what = f"set {_fmt_set(p, val)}"
            except (TypeError, ValueError):
                what = f"set {pid} = {val}"
            say(f"conditions: {what} ...")
            try:
                current[pid] = p.set(val)
            except ScanAborted:
                # "(aborted)" ends the step for the status line too
                say(f"conditions: {what} sent, not waited for (aborted)")
                raise
            say(f"conditions: {what} done")
    except ScanAborted:
        after_abort()
        raise
    except Exception as exc:
        after_error(exc)
        raise

    dims = compiled.dims
    shape = compiled.shape
    total = compiled.n_points
    dets = compiled.detectors

    # Allocate one array per detector. A scalar detector gets the scan's shape;
    # an ARRAY detector (a VNA trace, say) gets the scan's shape PLUS its own
    # inner dimensions, because the instrument sweeps those itself in hardware.
    # Its coordinate arrays are read ONCE here, not per point -- pulling 1601
    # frequencies over the wire at every grid point would dominate the run.
    det_axes = {}          # det id -> [AxisSpec, ...]
    det_coords = {}        # axis name -> coordinate array
    data = {}
    for d in dets:
        g = registry.get(d)
        axes = list(getattr(g, "axes", ()) or ())
        det_axes[d] = axes
        inner = []
        for ax in axes:
            vals = np.asarray(ax.values())
            if ax.name in det_coords:
                if len(det_coords[ax.name]) != len(vals):
                    raise ValueError(
                        f"detectors disagree about axis '{ax.name}': "
                        f"{len(det_coords[ax.name])} vs {len(vals)} points. "
                        f"Two detectors sharing an axis name must share its "
                        f"coordinate.")
            else:
                det_coords[ax.name] = vals
            inner.append(len(vals))
        # In memory every NUMBER stays float64 (complex128) with NaN = "not
        # measured", whatever its declared type: the live plots, the fly
        # binning and the window all do arithmetic with NaN. Only text is an
        # object array ("" = not measured). The declared type is applied when
        # the file is written (storage.py, _to_dataset).
        if FS.is_image(g):
            # an IMAGE (a camera frame per point, framestore.py): float32 in
            # memory when exact, or -- above the size limit -- not in memory
            # at all but written into the data file frame by frame
            data[d] = _image_buffer(d, g, tuple(shape), tuple(inner), compiled,
                                    data_path, ctx, recipe, registry, data,
                                    created_iso, t_start, det_axes, det_coords)
            # one flag per point: was a frame taken here? Readable without
            # opening a single frame (a 20 GB map need not be scanned to find
            # out where the abort was)
            mname = FS.mask_name(d)
            data[mname] = np.zeros(tuple(shape), dtype=bool)
            det_axes[mname] = []
            ctx.setdefault("images", {})[d] = mname
            ctx["var_attrs"] = {**(ctx.get("var_attrs") or {}), mname: {
                "long_name": f"1 = a frame of {d} was taken at this point",
                "measured_mask_of": d}}
        else:
            data[d] = storage_of(g).allocate(tuple(shape) + tuple(inner))

    # One AcquireSpec per distinct group among the selected detectors.
    acquire_groups = []
    seen_groups = set()
    for d in dets:
        spec = getattr(registry.get(d), "acquire", None)
        if spec is not None and spec.group not in seen_groups:
            seen_groups.add(spec.group)
            acquire_groups.append(spec)

    # The RESONANCE WINDOW (opt-in, window.py): its runner keeps the model
    # state between points; its extra variables (mask + per-point record) are
    # allocated next to the detectors so every path that builds a dataset --
    # the live snapshot, an abort, a fault, the end -- carries them.
    if getattr(recipe, "window", None):
        _setup_window(recipe, registry, dets, det_axes, det_coords, data,
                      shape, ctx)
        ctx["on_window"] = on_window

    # ROUTINE RECORDS (record.py): a `record` step's readings get variables of
    # their own -- allocated now (NaN), so every dataset built from here on
    # carries them, whatever moment their routine fires at
    from .record import apply_to as _apply_records, setup as _setup_records
    _setup_records(recipe, compiled, registry, ctx)

    if continue_from is not None:
        # the earlier file's values first; the odometer then overwrites from
        # the chosen point on (a point not reached keeps the earlier value)
        try:
            kept = continue_from.fill(data, det_axes, det_coords, len(dims))
        except Exception as exc:
            after_error(exc)
            raise
        ds_attrs.update(continue_from.attrs(kept))
        ctx["continue_start"] = int(continue_from.start)
        ctx["log_fn"](f"continuing {continue_from.progress.path.name} at point "
                      f"{continue_from.start + 1} of {total} ({kept} points kept)")

    prev = [None] * len(dims)
    ctx["shape"] = shape
    ctx["dim_names"] = [d.name for d in dims]     # each_sweep hooks find their axis here
    # A routine after a point may leave what it set in place until the NEXT
    # point sets it again (hooks.call, "DEFERRED RESTORE"): it needs to know
    # which dim drives each parameter. Step scans only -- a fly row's outer
    # axes do not look at ctx["resend"], so there the restore stays immediate.
    ctx["dim_of_param"] = {pid: k for k, d in enumerate(dims) for pid, _ in d.params}
    ctx["defer_restore"] = not (dims and dims[-1].kind == "fly")

    sweeping = False          # True once the points have started
    try:
        if should_abort and should_abort():
            aborted = True                # pressed before anything started
        else:
            run_hooks(compiled.hooks, "before_scan", ctx)
            # The SNAPSHOT of every connected instrument, taken HERE -- after
            # the conditions and the before-scan routines, right before the
            # first point -- so it describes what was measured with.
            start_snap = _take_snapshot(registry, ds_attrs, ctx["log_fn"])
            # The ETA clock starts AFTER the before-scan routine: a two-minute
            # magnet ramp and reference sweep would otherwise be spread over
            # the points as if every one of them were that slow.
            sweeping = True
            # The SCOUT PASS (scout.py): set up here, RUN by the odometer at
            # the first point of each block it covers (the whole scan, or each
            # step of the outer axes) -- so the outer axes are already where
            # the block is measured. Its readings go into the file even if the
            # scan is aborted later, so a mask that came out wrong can be
            # looked at.
            if getattr(recipe, "scout", None):
                from .scout import ScoutRunner
                ctx["scout"] = ScoutRunner(recipe, registry, compiled, ctx,
                                           should_abort)
            t0 = time.monotonic()
            # A FLY axis (innermost, flyscan.py) is one continuous move per row
            # instead of a point-by-point odometer. Every other scan takes
            # _sweep, unchanged.
            if dims and dims[-1].kind == "fly":
                from .flyscan import fly_sweep as sweep
            else:
                sweep = _sweep
            aborted = sweep(recipe, registry, compiled, dims, shape, total,
                            dets, det_axes, det_coords, data, acquire_groups,
                            prev, ctx, t0, on_progress, should_abort, on_point,
                            created_iso)
    except ScanFault as exc:
        # A fault with nobody to pause for: an ERROR. The after-scan routine
        # runs (after_error, since 2026-10-06), and the points measured before
        # it are handed over, exactly as an Abort's are.
        if sweeping and exc.dataset is None:
            try:
                exc.dataset = _to_dataset(recipe, compiled, registry, data,
                                          created_iso, time.monotonic() - t_start,
                                          det_axes, det_coords,
                                          var_attrs=ctx.get("var_attrs"),
                                          ds_attrs=ctx.get("ds_attrs"),
                                          extra=ctx.get("ds_extra"))
            except Exception as build_exc:
                ctx["log_fn"](f"could not keep the measured points: {build_exc}")
        after_error(exc)
        _apply_records(exc.dataset, ctx)     # what the after-scan routine recorded
        raise
    except ScanAborted as exc:
        if isinstance(exc, ScanStopped):
            # a routine step stopped the scan (abort_if, a timed-out
            # wait_until, Abort answered at a pause): say WHY, in the log and
            # in the file, before the after-scan routine runs
            ctx["ds_attrs"]["stopped_by"] = exc.reason
            ctx["ds_attrs"]["stopped_scope"] = "all" if exc.whole_queue else "scan"
            ctx["log_fn"](f"scan STOPPED: {exc.reason}")
        after_abort()
        if sweeping:
            # Abort pressed while an instrument was SETTLING -- which is where a
            # real scan spends most of its time, so this is the usual abort.
            # Hand the points measured so far to the caller (unmeasured ones are
            # NaN), exactly as an abort between two points does; before
            # 2026-09-28 they were silently thrown away here.
            try:
                exc.dataset = _to_dataset(recipe, compiled, registry, data,
                                          created_iso, time.monotonic() - t_start,
                                          det_axes, det_coords,
                                          var_attrs=ctx.get("var_attrs"),
                                          ds_attrs=ctx.get("ds_attrs"),
                                          extra=ctx.get("ds_extra"))
            except Exception as build_exc:     # say it, but do not hide the abort
                ctx["log_fn"](f"could not keep the measured points: {build_exc}")
        raise
    except Exception as exc:
        # ANY other error during the sweep -- a settle that timed out, a module
        # that refused a setpoint. The points measured before it are handed
        # over as for an Abort (unmeasured ones NaN), and the file says why it
        # ends early. Found on the lab PC 2026-10-06: a settle timeout at
        # point 6 of 25, and the five good points were never saved.
        if sweeping and getattr(exc, "dataset", None) is None:
            try:
                ctx["ds_attrs"]["stopped_by"] = f"error: {exc}"
                ctx["ds_attrs"]["stopped_scope"] = "all"
                exc.dataset = _to_dataset(recipe, compiled, registry, data,
                                          created_iso, time.monotonic() - t_start,
                                          det_axes, det_coords,
                                          var_attrs=ctx.get("var_attrs"),
                                          ds_attrs=ctx.get("ds_attrs"),
                                          extra=ctx.get("ds_extra"))
            except Exception as build_exc:     # say it, but do not hide the error
                ctx["log_fn"](f"could not keep the measured points: {build_exc}")
        after_error(exc)
        _apply_records(getattr(exc, "dataset", None), ctx)
        raise

    # Settings that CHANGED during the scan (a routine, a person at a GUI):
    # one more get_config per instrument, stored only as the differences.
    _end_snapshot(registry, start_snap, ds_attrs, ctx["log_fn"])
    ds = _to_dataset(recipe, compiled, registry, data, created_iso,
                     time.monotonic() - t_start, det_axes, det_coords,
                     var_attrs=ctx.get("var_attrs"),
                     ds_attrs=ctx.get("ds_attrs"),
                     extra=ctx.get("ds_extra"))
    try:
        after_scan(aborted=aborted)
    except Exception as exc:
        # The points are measured and the dataset is built; a failing
        # "field -> 0" must not throw a finished map away with it.
        ds.attrs.update(ctx.get("ds_attrs") or {})
        _apply_records(ds, ctx)
        raise RoutineError(f"after_scan routine failed: {exc}", dataset=ds) from exc
    # a comment written BY the after-scan routine ("done at 0 mT") belongs in
    # the file too: the dataset was built before that routine ran -- and so
    # does a reading it RECORDED (record.py)
    ds.attrs.update(ctx.get("ds_attrs") or {})
    _apply_records(ds, ctx)
    return ds


def _take_snapshot(registry, ds_attrs, log):
    """Snapshot every instrument the registry's Lab holds (build_lab_registry
    sets `registry.snapshot`; the simulator has none). Never raises: a
    snapshot is a record, and no record is worth a scan."""
    fn = getattr(registry, "snapshot", None)
    if fn is None:
        return None
    try:
        snap = fn()
        ds_attrs.update(snapshot_attrs(snap))
        bad = [s for s, e in snap.items() if isinstance(e, dict) and e.get("error")]
        if bad:
            log("snapshot: could not read everything from " + ", ".join(bad))
        return snap
    except Exception as exc:
        log(f"snapshot not taken: {exc}")
        return None


def _end_snapshot(registry, start_snap, ds_attrs, log):
    """`snapshot_end`: {slug: [[setting, at start, at end], ...]} for the
    settings that differ at the end of the scan ({} = nothing changed).
    Only for a scan that got to its end (or was aborted between points)."""
    fn = getattr(registry, "snapshot", None)
    if fn is None or not start_snap:
        return
    try:
        end = fn(include_status=False)
        changes = {}
        for slug, e in end.items():
            s = start_snap.get(slug) or {}
            if "config" not in e or "config" not in s:
                continue
            d = diff_config(s["config"], e["config"])
            if d:
                changes[slug] = [[path_text(p), None if a is MISSING else a,
                                  None if b is MISSING else b] for p, a, b in d]
        ds_attrs[ATTR_END] = json.dumps(changes, sort_keys=True)
    except Exception as exc:
        log(f"end snapshot not taken: {exc}")


def _sweep(recipe, registry, compiled, dims, shape, total, dets, det_axes,
           det_coords, data, acquire_groups, prev, ctx, t0, on_progress,
           should_abort, on_point, created_iso) -> bool:
    """The odometer itself. Returns True if it stopped on an Abort."""
    current = ctx["current"]
    guard = ctx.get("guard") or _Guard(None, (), None, should_abort,
                                       lambda m: None, PAUSE_POLL_S)
    scout = ctx.get("scout")             # the SCOUT PASS (scout.py), or None

    def live(done):
        """A live snapshot for the plot (and the checkpoints). The buffers are
        COPIED: an xarray.Dataset wraps the arrays it is given, so a snapshot
        sharing them would keep changing under whoever holds it -- a live plot
        that redraws later, or a partial file someone saves. The copy costs
        one array per emission, and the caller controls how often that is by
        only calling the factory when it actually wants a picture."""
        # An IMAGE buffer is NOT copied (framestore.py): it can be a gigabyte,
        # copied a few times a second. Frames are only ever ADDED to it, so a
        # snapshot that shares it sees at worst a newer frame than its other
        # variables -- harmless for a picture, and a checkpoint is written in
        # this very thread, before the next frame arrives.
        images = ctx.get("images") or {}
        if on_point:
            on_point(done, total,
                     lambda: _to_dataset(recipe, compiled, registry,
                                         {k: (v if k in images else v.copy())
                                          for k, v in data.items()},
                                         created_iso, time.monotonic() - t0,
                                         det_axes, det_coords,
                                         var_attrs=ctx.get("var_attrs"),
                                         ds_attrs=dict(ctx.get("ds_attrs") or {}),
                                         extra=ctx.get("ds_extra")))

    # which dims zig-zag (the `zigzag` flag of each axis)
    from .recipe import dim_zigzag
    zz_flags = dim_zigzag(recipe.axes)
    # a CONTINUED measurement (continuation.py) starts at its chosen point
    first = int(ctx.get("continue_start") or 0)
    for flat in range(first, total):
        if should_abort and should_abort():
            return True
        # the operator's Pause: here, between points, where Abort is checked
        if _hold_for_operator(ctx, should_abort, f"point {flat + 1}"):
            return True
        idx = visit_index(_unravel(flat, shape), shape, zz_flags)
        ctx["flat"] = flat
        ctx["index"] = idx

        if scout is not None and scout.due(idx):
            # A block the scout has not looked at yet: the whole scan (per_outer
            # once) or this step of the outer axes (each). First the OUTER axes
            # go to this block's values exactly as the odometer moves them
            # (with their axis routines), then the scout runs there, then its
            # mask decides which points of the block are visited. The axes the
            # scout moved are set again at the next point measured (`resend`),
            # without firing their axis routines a second time.
            _set_dims(registry, compiled, dims, idx, prev, ctx, current,
                      False, upto=min(scout.ks))
            moved = scout.run_block(idx, current, guard,
                                    live=lambda: live(flat),
                                    on_scout=ctx.get("on_scout"))
            ctx.setdefault("resend", set()).update(moved)
        visit = ctx.get("visit")         # the scout's mask, or None = every point

        if visit is not None and not visit.measured[flat]:
            # left out by the SCOUT's mask (scout.py): not visited at all -- no
            # move, no settle, no routine -- and its slot keeps the "not
            # measured" value. Progress is reported only for the very last
            # point, so a long masked stretch does not flood the GUI.
            if on_progress and flat == total - 1:
                on_progress(total, total, 0.0,
                            where=where_of(dims, idx, flat, registry))
            continue

        redo = False
        values = None             # None = not measured (a skip_if before it)
        while True:
            try:
                values = _measure_point(registry, compiled, dims, shape, dets,
                                        det_axes, data, acquire_groups, prev,
                                        ctx, idx, current, guard, redo)
                break
            except SkipPoint:
                # skip_if at before_point: the point is left NOT MEASURED --
                # its slot keeps the "not measured" value it was allocated
                # with (NaN, or the storage's fill), nothing is acquired
                ctx.pop("window_pending", None)
                break
            except _Redo as r:
                guard.hold(r.faults, f"point {flat + 1} {idx}")
            except (ScanAborted, ScanFault):
                raise
            except Exception as exc:
                if getattr(exc, "skip_point", False):
                    # A module refused a setpoint it cannot produce at all and
                    # asked for the point to be left out (instrument.py; superk:
                    # a wavelength between two crystals). Like a skip_if: NOT
                    # measured, recorded in skipped_points, and the scan goes
                    # on (Lukas, MO PC, 2026-12-02: "warns and does not
                    # measure"). The other knobs of this point may already
                    # have moved; the next point sets what it needs.
                    ctx["log_fn"](f"warning: point {flat + 1} {tuple(int(i) for i in idx)} "
                                  f"skipped, not measured: {exc}")
                    ctx.pop("window_pending", None)
                    break
                # A settle timeout, a refused command, a dead service ... If an
                # instrument the scan uses is ALSO reporting a fault, that fault
                # is the likely cause (a camera that lost its pattern never
                # settles its point): pause for it. Otherwise it is an ordinary
                # error and ends the scan exactly as before.
                faults = guard.faults()
                if not faults:
                    # the error may BE the fault, even if it has just cleared:
                    # an InstrumentFault from a settle wait (hw_error/fault for
                    # over a second), or a service that did not answer and is
                    # back already (restarted) -- either way the point was
                    # never measured cleanly (errors.faults_of_error)
                    faults = faults_of_error(exc)
                if not faults:
                    raise
                guard.hold(faults, f"point {flat + 1} {idx}", cause=exc)
            redo = True
        skipped = values is None
        before = {}
        if values is not None:
            for det, value in values.items():
                # what the slot held before (the "not measured" value), so a
                # skip_if AFTER the point can put it back
                old = data[det][idx]
                before[det] = old.copy() if isinstance(old, np.ndarray) else old
                data[det][idx] = value
            for det in ctx.get("images") or ():
                if det in values:
                    # the newest frame, for the live image view (framestore)
                    ctx.setdefault("ds_extra", {}).setdefault("latest", {})[det] = (
                        tuple(int(i) for i in idx), values[det])
        pending = ctx.pop("window_pending", None)
        # after_point routines run for a skipped point too: the scan still
        # VISITED it, and an end-of-sweep routine on the last point of a row
        # must not be lost because that point was left out
        try:
            run_hooks(compiled.hooks, "after_point", ctx)
        except SkipPoint:
            # skip_if at after_point: throw the values just measured away
            for det, old in before.items():
                data[det][idx] = old
            pending = None
            skipped = True
        if pending is not None:
            # only now, with the point kept, does the window learn from it
            # (Meff, baseline, counters) -- a paused and redone point must not
            # teach it twice, and a skipped one not at all
            runner = ctx["window"]
            runner.commit(pending)
            if ctx.get("on_window"):
                ctx["on_window"](runner.state())
        if skipped:
            _note_skip(ctx, idx)

        done = flat + 1
        if on_progress:
            # time spent PAUSED by the operator is not measuring time: leave
            # it out, or one coffee break would inflate the ETA for the rest
            elapsed = time.monotonic() - t0 - ctx.get("user_paused_s", 0.0)
            if scout is not None:
                # with a scout only the MEASURED points cost time -- plus the
                # scouts still to come (per_outer each), each costed as long
                # as the ones so far took
                m_done = int(visit.before[flat]) + 1
                per_pt = max(0.0, elapsed - scout.scout_s) / m_done
                left, scouts_left = scout.remaining(flat)
                per_scout = scout.scout_s / max(1, len(scout.done_blocks))
                eta = per_pt * max(0.0, left) + per_scout * scouts_left
            elif visit is not None:
                m_done = int(visit.before[flat]) + 1
                eta = max(0.0, elapsed) / m_done * (visit.n_measured - m_done)
            else:
                eta = max(0.0, elapsed) / max(1, done - first) * (total - done)
            # `idx` is the index just MEASURED, zig-zag already applied
            on_progress(done, total, eta,
                        where=where_of(dims, idx, flat, registry))
        live(done)
    return False


#: At most this many skipped grid indices are listed in the file attribute
#: `skipped_points`; beyond it only the count (`skipped_count`) grows.
SKIP_LIST_MAX = 10_000


def _note_skip(ctx, idx) -> None:
    """Record a point left out by skip_if in the dataset attributes.

    `skipped_points` = JSON list of grid indices, `skipped_count` = how many.
    A NaN in a file can mean "never reached" (an Abort) or "left out on
    purpose"; these attributes tell the two apart.
    """
    import json
    skipped = ctx.setdefault("skipped", [])
    attrs = ctx.setdefault("ds_attrs", {})
    if len(skipped) < SKIP_LIST_MAX:
        skipped.append([int(i) for i in idx])
        attrs["skipped_points"] = json.dumps(skipped)
    attrs["skipped_count"] = int(attrs.get("skipped_count", 0)) + 1


class _Redo(Exception):
    """Internal: the fault check failed inside a point -- pause, then redo it."""

    def __init__(self, faults):
        super().__init__(format_faults(faults))
        self.faults = faults


def _measure_point(registry, compiled, dims, shape, dets, det_axes, data,
                   acquire_groups, prev, ctx, idx, current, guard, redo):
    """Set one point's parameters, acquire, read. Returns {det: value}.

    Nothing is written into `data` here: a reading taken while an instrument
    reports a fault must never land in the file, so the caller commits the
    values only once both fault checks have passed.

    `redo` = this point is being measured AGAIN after a pause: every dim's
    parameters are set, not only the ones whose index changed -- whatever
    went wrong may have moved them (a camera that lost its pattern and was
    re-aimed by hand) -- but without re-firing the axis hooks, because no axis
    has moved on to a new value. The before_point hooks DO run again (an
    each_sweep autofocus at the start of a row is exactly what you want after
    the sample was re-found).
    """
    # `prev` is the caller's list and is updated IN PLACE, dim by dim, as each
    # dim's hooks run: if this attempt fails half-way (a settle that raises),
    # the next attempt must neither fire an axis hook twice nor skip one.
    _restore_conditions(registry, ctx, current)
    if _diagonal_point(ctx, registry, dims, idx, prev, redo):
        _set_together(registry, compiled, dims, idx, prev, ctx, current, redo)
        run_hooks(compiled.hooks, "before_point", ctx)
        return _acquire_and_read(registry, dets, det_axes, data, acquire_groups,
                                 ctx, idx, current, guard, shape)
    _set_dims(registry, compiled, dims, idx, prev, ctx, current, redo)
    run_hooks(compiled.hooks, "before_point", ctx)
    return _acquire_and_read(registry, dets, det_axes, data, acquire_groups,
                             ctx, idx, current, guard, shape)


def _restore_conditions(registry, ctx, current) -> None:
    """Put back the CONDITIONS a routine after the previous point moved
    (hooks.call, "DEFERRED RESTORE"), before anything of this point is set.
    Axis parameters need nothing here: their dims are in ctx["resend"], and
    _set_dims sets them to this point's values. One entry is removed only once
    it is set, so a set that fails is tried again when the point is redone."""
    pending = ctx.get("restore_next") or {}
    say = ctx.get("log_fn") or (lambda msg: None)
    for pid in list(pending):
        value = pending[pid]
        say(f"restore {pid} = {value} (moved by a routine after the previous point)")
        current[pid] = registry.get(pid).set(value)
        pending.pop(pid, None)


def _set_dims(registry, compiled, dims, idx, prev, ctx, current, redo,
              upto=None):
    """The odometer's step for one point: set every dim whose index changed
    (all of them on a `redo`), with the axis routines, outer first. `upto`
    stops before that dim (a new SCOUT block moves only its outer axes first,
    scout.py). Dims in ctx["resend"] -- moved away by the scout -- are set
    again even if their index did not change, without their routines."""
    resend = ctx.get("resend") or set()
    outer_changed = False
    for k, d in enumerate(dims[:upto]):
        changed = idx[k] != prev[k]
        if changed and d.kind == "repeat":
            # a repeat sets nothing; it may WAIT for its interval (repeat.py),
            # before the dims inside it move to the start of the next run
            pace(ctx, k, d, int(idx[k]), outer_changed)
        outer_changed = outer_changed or changed
        if not (changed or redo or k in resend):
            continue
        if changed and prev[k] is not None:
            run_hooks(compiled.hooks, "after_axis", ctx, axis_name=d.name)
            prev[k] = None                    # fired; not again on a retry
        for pid, values in d.params:
            current[pid] = registry.get(pid).set(values[idx[k]])
        resend.discard(k)
        if changed:
            run_hooks(compiled.hooks, "before_axis", ctx, axis_name=d.name)
        prev[k] = idx[k]


def _diagonal_point(ctx, registry, dims, idx, prev, redo) -> bool:
    """Does this point take the `diagonal` path? Only with recipe.diagonal,
    only where at least TWO moving axes change at once (a row change), and
    only if every knob involved can be sent and waited for separately."""
    if not getattr(ctx.get("recipe"), "diagonal", False):
        return False
    resend = ctx.get("resend") or set()
    moving = [d for k, d in enumerate(dims)
              if d.params and (redo or idx[k] != prev[k] or k in resend)]
    if len(moving) < 2:
        return False
    return all(getattr(registry.get(pid), "can_send", False)
               for d in moving for pid, _ in d.params)


def _set_together(registry, compiled, dims, idx, prev, ctx, current, redo):
    """The `diagonal` row change: the axis hooks of every changing axis that
    has left its value (outer first), then EVERY new setpoint sent, then all
    of them waited for, then the hooks of the axes' new values. Same hooks,
    same order among themselves -- only the moves overlap."""
    changing = []
    outer_changed = False
    resend = ctx.get("resend") or set()
    for k, d in enumerate(dims):
        changed = idx[k] != prev[k]
        if changed and d.kind == "repeat":
            pace(ctx, k, d, int(idx[k]), outer_changed)
        outer_changed = outer_changed or changed
        if changed or redo or k in resend:
            changing.append((k, d, changed))
    for k, d, changed in changing:
        if changed and prev[k] is not None:
            run_hooks(compiled.hooks, "after_axis", ctx, axis_name=d.name)
            prev[k] = None                    # fired; not again on a retry
    waits = []
    for k, d, _ in changing:
        for pid, values in d.params:
            value, wait = registry.get(pid).send(values[idx[k]])
            current[pid] = value
            waits.append(wait)
    for wait in waits:
        wait()
    for k, _, _ in changing:
        resend.discard(k)
    for k, d, changed in changing:
        if changed:
            run_hooks(compiled.hooks, "before_axis", ctx, axis_name=d.name)
        prev[k] = idx[k]


def _acquire_and_read(registry, dets, det_axes, data, acquire_groups, ctx, idx,
                      current, guard, shape):
    """Trigger, wait and read one point's detectors (the window too)."""
    # Slow detectors must be TRIGGERED and WAITED ON before they are read.
    # Trigger every group first and only then wait for them, so several
    # instruments acquire concurrently instead of one after another -- and
    # so detectors sharing a group (s11/s21/s12/s22 off one sweep) cost one
    # acquisition, not four.
    #
    # Without this a VNA hands back whatever is still in its buffer: the
    # PREVIOUS sweep, taken at the previous point. Nothing raises; the map
    # is simply one step behind and looks clean.
    runner = ctx.get("window")
    plan = runner.plan(current) if runner is not None else None
    wspec = ctx.get("window_spec")
    for spec in acquire_groups:
        args = plan.args(runner.arg) if (plan is not None and spec is wspec) else None
        if args:
            spec.trigger(args)
        else:
            spec.trigger()
    for spec in acquire_groups:
        spec.wait()

    out = _checked_read(registry, dets, det_axes, data, shape, idx, guard)
    if runner is not None:
        out = _window_point(runner, plan, wspec, out, registry, det_axes, data,
                            shape, idx, guard, current, ctx)
    return out


def _checked_read(registry, dets, det_axes, data, shape, idx, guard) -> dict:
    """Fault check, read `dets`, fault check again. {det: value}."""
    # CHECK 1: everything is set and acquired -- is anyone faulted before we
    # read? (A camera that lost its pattern, a meter whose read failed.)
    faults = guard.faults()
    if faults:
        raise _Redo(faults)

    out = {}
    for det in dets:
        g = registry.get(det)
        value = g.get()
        if det_axes[det]:
            arr = np.asarray(value)
            expected = data[det].shape[len(shape):]
            if arr.shape != expected:
                # Ragged data has nowhere sensible to go, and padding it
                # would hand back a file that looks fine and is wrong. Stop
                # instead, and say exactly where.
                raise ValueError(
                    f"detector '{det}' returned shape {arr.shape} at grid "
                    f"index {idx}, but the scan was allocated for "
                    f"{expected}. The instrument's sweep changed mid-scan "
                    f"(a span or point-count change will do it). Re-run "
                    f"without reconfiguring it, or scan it as its own axis.")
            value = arr
        # The declared type is a PROMISE (storage.py): an int outside its
        # min/max or a bool that is not 0/1 STOPS the scan here -- before the value is kept, and
        # exactly like a trace whose shape changed. Never clipped or wrapped.
        # An enum becomes its option's code, a bool/int a float holding it.
        st = storage_of(g)
        out[det] = st.to_memory(
            value, what=f"detector '{det}' at grid index {tuple(int(i) for i in idx)}")
        mname = FS.mask_name(det)
        if det_axes[det] and mname in data and FS.is_image(g):
            # an image's per-point mask: a frame with at least one value
            out[mname] = bool(np.isfinite(np.asarray(out[det], dtype=float)).any())
        # an enum value outside its options is stored as "not measured";
        # say so once per detector and value, not at every point
        while st.unknown_seen:
            v = st.unknown_seen.pop()
            if (det, repr(v)) not in guard.unknown_warned:
                guard.unknown_warned.add((det, repr(v)))
                guard.log(f"warning: {det} read {v!r}, which is not one of its "
                          f"options {st.options} -- stored as 'not measured' "
                          f"(the module's describe should list it)")

    # CHECK 2: did something fail WHILE we read? The values are only committed
    # when this passes too.
    faults = guard.faults()
    if faults:
        raise _Redo(faults)
    return out


# ─────────────────────────── the window (window.py) ───────────────────────────

def _setup_window(recipe, registry, dets, det_axes, det_coords, data, shape, ctx):
    """Build the WindowRunner and allocate the window's own variables."""
    from .window import WindowRunner, var_names
    block = recipe.window
    det = block["detector"]
    g = registry.get(det)
    axis = det_axes[det][0]
    wspec = g.acquire
    # Every ARRAY detector off the same acquisition and the same
    # axis is windowed with it (a module's "raw" trace next to its
    # "transmission"): same bins measured, each filled from its OWN baseline.
    group = [det] + [d for d in dets if d != det
                     and getattr(registry.get(d), "acquire", None) is not None
                     and registry.get(d).acquire.group == wspec.group
                     and [a.name for a in det_axes[d]] == [axis.name]]
    decl = g.window or {}
    runner = WindowRunner(block, registry, det_coords[axis.name], axis.unit, group,
                          min_bins=decl.get("min_bins", 3),
                          arg=decl.get("arg", "window"))
    ctx["window"] = runner
    ctx["window_spec"] = wspec
    names = var_names(det)
    inner = data[det].shape[len(shape):]
    # bool mask: True = this bin was MEASURED at this point, False = filled
    # from the baseline (or not measured yet, in a partial file)
    data[names["mask"]] = np.zeros(tuple(shape) + tuple(inner), dtype=bool)
    det_axes[names["mask"]] = det_axes[det]
    attrs = {names["mask"]: {
        "long_name": f"bins of {det} actually measured (0 = baseline fill)",
        "window_mask_of": ",".join(group)}}
    for key, (dtype, unit, text) in runner.record_vars().items():
        name = names[key]
        data[name] = (np.zeros(shape, dtype=bool) if dtype is bool
                      else np.full(shape, np.nan))
        det_axes[name] = []
        attrs[name] = {"units": unit, "long_name": text}
        if key == "tracked" and runner.tracked:
            attrs[name]["tracked_param"] = runner.tracked
    attrs[names["peak_pred"]]["predictor"] = runner.pred.name
    for d in group:
        # a complex detector is stored as <d>_real / <d>_imag (see _to_dataset)
        split = getattr(registry.get(d), "dtype", "float") == "complex"
        for name in ((f"{d}_real", f"{d}_imag") if split else (d,)):
            attrs[name] = {"window_mask": names["mask"]}
    ctx["var_attrs"] = {**(ctx.get("var_attrs") or {}), **attrs}


def _window_point(runner, plan, wspec, out, registry, det_axes, data, shape,
                  idx, guard, current, ctx) -> dict:
    """Look for the line in what the window measured; WIDEN and measure this
    point again while it is not there; then return `out` with the windowed
    traces replaced by the FILLED ones plus the window's own variables.

    Nothing is committed here (see _sweep): a fault or an abort half way
    leaves the runner exactly as it was, and the redone point plans again.
    """
    from .window import var_names
    group = runner.group_dets
    while True:
        outcome = runner.assess(plan, out)
        if not outcome.retry:
            break
        if guard.should_abort and guard.should_abort():
            raise ScanAborted("aborted while widening the window")
        nxt = runner.plan(current, attempt=plan.attempt + 1)
        u = runner.axis_unit
        ctx["log_fn"](
            f"window: no line in {runner.f[plan.i0]:.6g}-"
            f"{runner.f[plan.i1]:.6g} {u} at point {idx}; "
            + ("sweeping the full band" if nxt.full else
               f"widening to +-{nxt.margin:.4g} {u}"))
        plan = nxt
        args = plan.args(runner.arg)
        if args:
            wspec.trigger(args)
        else:
            wspec.trigger()
        wspec.wait()
        out.update(_checked_read(registry, group, det_axes, data, shape, idx, guard))
    names = var_names(runner.det)
    out.update(outcome.filled)
    out[names["mask"]] = outcome.mask
    for key, value in runner.record(outcome).items():
        out[names[key]] = value
    ctx["window_pending"] = outcome
    return out


# ───────────────────── image detectors (framestore.py) ──────────────────────

def _check_image_plan(recipe, compiled, registry, data_path, fetch: bool) -> dict:
    """{det: bytes} of every IMAGE detector, refusing what cannot be done.

    An image variable above framestore.INCREMENTAL_ABOVE_BYTES is written into
    the data file frame by frame instead of being held in memory. That needs
    a data file, and it cannot be combined with an AVERAGED repeat (the mean
    of N frames is computed from all N in memory). Both are refused with the
    size in the message -- before anything moves, so nothing needs undoing.
    `fetch` = ask the module for a frame shape it did not declare.
    """
    out = {}
    n = int(compiled.n_points)        # in memory every repeat is kept
    for d in compiled.detectors:
        g = registry.get(d)
        if not FS.is_image(g):
            continue
        nbytes = FS.image_bytes(g, n, fetch=fetch)
        out[d] = nbytes
        if nbytes is None or nbytes <= FS.INCREMENTAL_ABOVE_BYTES:
            continue
        size, limit = FS.format_bytes(nbytes), FS.format_bytes(FS.INCREMENTAL_ABOVE_BYTES)
        if average_index(compiled.dims) is not None:
            raise ValueError(
                f"image detector '{d}' needs {size} over {n:,} points, more than "
                f"can be held in memory ({limit}), and an AVERAGED repeat needs "
                f"every frame in memory to average them. Crop or bin the image "
                f"(the camera's recording ROI), keep the repeats (mode keep), or "
                f"measure fewer points.")
        if not data_path:
            raise ValueError(
                f"image detector '{d}' needs {size} over {n:,} points, more than "
                f"is held in memory ({limit}). A scan this large writes each "
                f"frame into its data file as it arrives -- and this run has no "
                f"data file. Give it one (a data folder / save path), crop or "
                f"bin the image (the camera's recording ROI), or measure fewer "
                f"points.")
    return out


def _image_buffer(det, g, shape, inner, compiled, data_path, ctx, recipe,
                  registry, data, created_iso, t_start, det_axes, det_coords):
    """The buffer of one IMAGE detector: float32 in memory, or a FrameBuffer
    writing into the data file when the map is above the size limit."""
    plan = _check_image_plan(recipe, compiled, registry, data_path, fetch=True)
    nbytes = plan.get(det)
    st = storage_of(g)
    if nbytes is None or nbytes <= FS.INCREMENTAL_ABOVE_BYTES:
        return st.allocate(shape + inner, compact=True)
    log = ctx.get("log_fn") or (lambda m: None)
    log(f"{det}: {FS.format_bytes(nbytes)} of frames -- written into "
        f"{data_path} as they arrive (not held in memory)")

    def skeleton():
        # the dataset as it stands, WITHOUT this image (it is the buffer):
        # the file is created from it at the first frame
        return _to_dataset(recipe, compiled, registry, data, created_iso,
                           time.monotonic() - t_start, det_axes, det_coords,
                           var_attrs=ctx.get("var_attrs"),
                           ds_attrs=ctx.get("ds_attrs"), extra=ctx.get("ds_extra"))
    return FS.FrameBuffer(data_path, det, shape, inner, st, skeleton)


def _units(registry, pid: str) -> str:
    p = registry.get(pid)
    return getattr(p, "unit", "") if p else ""


def _storage_for(name, g, arr, extra: dict):
    """(Storage or None, attrs) for one variable of the dataset.

    A detector: its declared storage. A fly scan's per-pixel MEAN is a float
    whatever the detector is (the mean of 3 and 4 is 3.5), so it is stored as
    float64 and keeps the declared type in `declared_type`; the per-pixel
    count is an unsigned integer, the spread a float. Variables the engine
    adds itself (the window's mask and record) are compressed and otherwise
    written as xarray always wrote them (a bool mask as a netCDF byte).
    """
    # a fly pixel's statistics, or an AVERAGED repeat's (repeat.py): the same
    # three variables, the same storage
    stat = extra.get("fly_stat") or extra.get("repeat_stat")
    if stat == "count":
        return COUNT, COUNT.attrs()
    if stat == "std":
        return FLOAT, FLOAT.attrs()
    if g is None:
        if arr.dtype == bool:
            return None, {"aaltoflow_type": "bool"}
        return FLOAT, FLOAT.attrs()
    st = storage_of(g)
    if stat == "mean" and st.kind not in ("float", "complex"):
        return FLOAT, {**FLOAT.attrs(), "declared_type": st.kind}
    return st, st.attrs()


def _to_dataset(recipe, compiled, registry, data, created_iso, seconds,
                det_axes=None, det_coords=None, var_attrs=None,
                ds_attrs=None, extra=None, live=False) -> xr.Dataset:
    """Build the Dataset. `var_attrs` = {name: {attr: value}} merged into a
    variable's or coordinate's attributes (a fly scan's per-pixel count and
    spread are not registry parameters, so their units come from here).
    `ds_attrs` = extra FILE attributes: the run info (sample, operator...),
    the software provenance and the instrument snapshot (snapshot.py).
    `live` = a snapshot for the live plot, not the file: a fly axis that
    keeps only its row means in the file still shows its pixels then."""
    dims = compiled.dims
    det_axes = det_axes or {}
    det_coords = det_coords or {}
    var_attrs = dict(var_attrs or {})

    # An AVERAGED repeat (repeat.py) is a dim of the buffers but not of the
    # file: collapse it here -- so the live plot shows the running mean and an
    # aborted scan the mean of the repeats done so far.
    avg = average_index(dims)
    averaged = None
    if avg is not None:
        averaged = dims[avg]
        # an image's per-point mask is a flag, not a detector: "a frame was
        # taken at this point" over the repeats is ANY of them (collapse
        # passes non-detectors through, and the repeat dim must go)
        data = {k: (np.asarray(v).any(axis=avg)
                    if (var_attrs.get(k) or {}).get("measured_mask_of") else v)
                for k, v in data.items()}
        data, det_axes, stat_attrs = collapse(data, avg, set(compiled.detectors),
                                              det_axes, registry)
        var_attrs.update(stat_attrs)
        dims = dims[:avg] + dims[avg + 1:]
    dim_names = [d.name for d in dims]

    # ONE MEAN PER ROW of a fly axis with `collapse: mean` (flyscan.py): the
    # pixels of each row pooled -- after the repeats, so a repeat average
    # and a row mean combine into the mean of every sample of every repeat.
    # The row means have the scan dims WITHOUT the fly dim.
    row_vars: set = set()
    fly_ax = None
    if dims and dims[-1].kind == "fly":
        from .flyscan import collapse_of, collapse_rows, fly_axis, keeps_pixels
        fly_ax = fly_axis(recipe)
        if fly_ax is not None and collapse_of(fly_ax) == "mean":
            data, det_axes, row_attrs, row_vars = collapse_rows(
                data, len(dims) - 1, list(compiled.detectors), det_axes, registry,
                keep_pixels=live or keeps_pixels(fly_ax))
            var_attrs.update(row_attrs)
        else:
            fly_ax = None

    # index coordinates (one per dim), carrying the driving parameter's units.
    # A repeat dim has no parameter: its coordinate is the repeat number.
    coords = {}
    for d in dims:
        if d.params:
            # an enum / string axis (2026-10-12): its coordinate is TEXT, a
            # netCDF-4 variable-length string -- the option names as set
            coords[d.name] = (d.name, _coord_values(d.coord),
                              {"units": _units(registry, d.params[0][0]),
                               "param": d.params[0][0]})
        else:
            coords[d.name] = (d.name, d.coord, {
                "units": "", "long_name": "repeat number (0 = first)",
                "repeat_mode": d.mode or "keep",
                **({"interval_s": float(d.interval_s)} if d.interval_s else {})})
    # Each axis's ADVANCED settings (fly speed, scout step and margin ...) on
    # its own coordinate, so a reader sees them without parsing recipe_json.
    # Never allowed to cost the data: a problem here only loses the labels.
    try:
        from .recipe import axis_attrs
        for name, extra_a in axis_attrs(recipe, lambda pid: _units(registry, pid),
                                   registry=registry).items():
            if name in coords:
                coords[name][2].update(extra_a)
    except Exception:
        pass
    # SEGMENTS (2026-10-14): an axis swept up AND down (a `segments` axis, or
    # a typed list that turns back) says, per point, which run it belongs to
    # -- `<dim>_segment` and `<dim>_direction` along the dim, the runs as JSON
    # on the dim's own coordinate. Without them a plot of a hysteresis loop
    # is one line folded back on itself. The contract: DEVELOPER_NOTES 4l.
    from .recipe import segment_attrs, segment_coords
    for d in dims:
        if d.name in coords:
            coords[d.name][2].update(segment_attrs(d))
        for cname, c in segment_coords(d).items():
            if cname not in coords:
                coords[cname] = c
    # zip / grid secondary members ride along as extra (non-index) coords
    for d in dims:
        for pid, vals in d.params[1:]:
            coords[pid] = (d.name, _coord_values(vals), {"units": _units(registry, pid)})

    # a detector's inner axes become real dimensions, shared by name
    for name, vals in det_coords.items():
        axis = next((a for axes in det_axes.values() for a in axes
                     if a.name == name), None)
        coords[name] = (name, vals,
                        {"units": getattr(axis, "unit", ""),
                         "label": getattr(axis, "label", name),
                         # e.g. a camera axis in px says its um per px
                         **dict(getattr(axis, "attrs", None) or {})})
        # AUXILIARY coordinates along it (the same camera axis in um):
        # non-index coordinates, so a reader can plot against either
        for aname, (avals, aunit) in (getattr(axis, "aux", None) or {}).items():
            avals = np.asarray(avals, dtype=float)
            if avals.shape == (len(vals),) and aname not in coords:
                coords[aname] = (name, avals, {"units": aunit})

    data_vars = {}
    frames = {}                    # big images written into the file (framestore)
    for det, arr in data.items():
        g = registry.get(det)
        own = dim_names[:-1] if det in row_vars else dim_names
        names = own + [a.name for a in det_axes.get(det, ())]
        attrs = {"units": _units(registry, det),
                 "label": getattr(g, "label", det)}
        if det in row_vars:
            # not a registry parameter: its label and units come with it (and
            # must reach the _real/_imag halves of a complex row mean too)
            attrs.update(var_attrs.get(det) or {})
        st, extra_attrs = _storage_for(det, g, arr, var_attrs.get(det) or {})
        attrs.update(extra_attrs)
        if isinstance(arr, FS.FrameBuffer):
            image = True
        else:
            image = FS.is_image(g) and len(names) == np.ndim(arr)
        if image:
            # said in the file: a reader (AaltoView, the live view) can tell a
            # frame per point from any other 2-D detector
            attrs[FS.IMAGE_ATTR] = 1
        if isinstance(arr, FS.FrameBuffer):
            # NOT in the dataset: its frames are in the data file already.
            # The buffer learns its dims and attributes from here, so the
            # variable it creates in the file is named and labelled exactly
            # as an in-memory one would be.
            arr.dims = list(names)
            arr.attrs = {**attrs, **{k: v for k, v in (var_attrs.get(det) or {}).items()}}
            frames[det] = arr
            continue
        # `encoding` is what to_netcdf applies when the file is written --
        # dtype, fill value, compression -- whoever writes it (the autosave,
        # Save data, a script's ds.to_netcdf(path)). The values in memory are
        # untouched (storage.py).
        enc = st.encoding() if st is not None else dict(COMPRESSION)
        if image:
            # one FRAME per chunk: reading one point's picture back
            # decompresses that frame, not the whole map
            enc["chunksizes"] = FS.chunks_for(np.shape(arr)[:len(dim_names)],
                                              np.shape(arr)[len(dim_names):])
        if np.iscomplexobj(arr):
            # Split complex into two real variables so the file stays
            # CONFORMING netCDF-4. h5netcdf will happily write complex as an
            # HDF5 compound type, but then warns the file "might not be
            # readable by other netcdf tools" -- and lab data gets opened in
            # MATLAB and Igor, not only in Python.
            # scan_core.data.as_complex(ds, det) puts it back together.
            data_vars[f"{det}_real"] = (names, arr.real,
                                        {**attrs, "complex_part": "real",
                                         "complex_pair": det}, dict(enc))
            data_vars[f"{det}_imag"] = (names, arr.imag,
                                        {**attrs, "complex_part": "imag",
                                         "complex_pair": det}, dict(enc))
        else:
            # A detector that IS an axis parameter (recording the MEASURED
            # camera y while stepping its setpoint) would share the axis
            # coordinate's name, and xarray refuses that -- at the END of the
            # scan, taking the data with it. Store it beside the coordinate.
            name = f"{det}_measured" if det in coords else det
            if name != det:
                attrs["measured_of"] = det
            data_vars[name] = (names, arr, attrs, enc)

    # The CONDITIONS the measurement was taken under, as scalar coordinates:
    # rf power, the field a frequency sweep sat in, the wavelength. They are in
    # `recipe_json` too, but a JSON blob in an attribute is not something you
    # notice in ncdump, in MATLAB, or in the viewer's header pane -- and "what
    # was the power?" is the first question asked of a file six months old.
    for pid, value in (getattr(recipe, "fixed", None) or {}).items():
        if pid in coords or pid in data_vars:
            continue
        try:
            coords[pid] = ((), float(value),
                           {"units": _units(registry, pid), "fixed": "true"})
        except (TypeError, ValueError):
            if isinstance(value, str):
                # an enum / string condition: a text scalar coordinate
                coords[pid] = ((), value, {"units": _units(registry, pid),
                                           "fixed": "true"})
            continue

    # (the loop variable is NOT called `extra`: it used to be, and shadowed the
    # `extra` argument -- the scout's coords/vars below were then looked up
    # in the last variable's attribute dict whenever var_attrs was not empty)
    for name, more in var_attrs.items():
        target = (data_vars.get(name) or data_vars.get(f"{name}_measured")
                  or coords.get(name))
        if target is not None and len(target) >= 3:
            target[2].update(more)

    # Variables on axes of their OWN (the scout pass's readings and the mask
    # itself, scout.py): {"coords": {name: (dim, values, attrs)},
    # "vars": {name: (dims, values, attrs)}}. Copied, so a live snapshot does
    # not share them.
    if extra:
        for name, (dim, vals, a) in (extra.get("coords") or {}).items():
            coords[name] = (dim, np.array(vals, copy=True), dict(a))
        for name, (vdims, vals, a) in (extra.get("vars") or {}).items():
            data_vars[name] = (list(vdims), np.array(vals, copy=True), dict(a),
                               dict(COMPRESSION))
    ds = xr.Dataset(data_vars=data_vars, coords=coords)
    # in memory only (xarray writes no unknown Dataset.encoding key): where
    # the big frames are, and the newest frame per image detector for the
    # live view (framestore.frames_of / latest_frames)
    if frames:
        ds.encoding[FS.ENCODING_KEY] = frames
        ds.attrs["images_written_as_they_came"] = ",".join(frames)
    latest = (extra or {}).get("latest") if extra else None
    if latest:
        ds.encoding[FS.LATEST_KEY] = dict(latest)
    w = getattr(recipe, "window", None)
    if w:
        # the window's settings in plain sight (they are in recipe_json too):
        # a file with baseline-filled bins must SAY so in its header
        import json as _json
        ds.attrs["window_json"] = _json.dumps(w)
        ds.attrs["window_detector"] = str(w.get("detector", ""))
    ds.attrs.update(
        name=recipe.name,
        comment=recipe.comment,
        recipe_json=recipe.to_json(),
        # a script calling run() without created_iso still gets a timestamp
        # (it was "" -- lab, 2026-10-09); the GUI and the server pass their own
        created=created_iso or datetime.now().isoformat(timespec="seconds"),
        n_points=int(compiled.n_points),
        seconds=float(seconds),
        dims=",".join(dim_names),
    )
    if averaged is not None:
        # said in the header too: a reader must see at once that each value
        # is a mean (and over how many), not one measurement
        ds.attrs["repeat_averaged"] = averaged.name
        ds.attrs["repeat_num"] = int(averaged.size)
    if fly_ax is not None:
        # in the header as well: this file holds one mean per row of the fly
        # axis named here (and whether the pixels are in it too)
        ds.attrs["fly_row_mean"] = dims[-1].name
        ds.attrs["fly_pixels_kept"] = int(live or keeps_pixels(fly_ax))
    if ds_attrs:
        # after the fixed ones on purpose: `comment` from the run info is the
        # same field as the recipe's comment (the builder puts it there), so
        # nothing here may silently replace name / recipe_json / created
        for k, v in ds_attrs.items():
            if k not in ("name", "recipe_json", "created", "n_points",
                         "seconds", "dims"):
                ds.attrs[k] = v
    return ds
