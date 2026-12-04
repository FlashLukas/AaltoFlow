"""The brain between the wire and the backend (simulated or real Lake Shore 331).

The 331 runs its own control loops, so this is a SET-AND-FORGET brain with
one job that matters a great deal for a scan -- saying honestly when a
setpoint has been REACHED -- and one that matters for the lab: never
pretending to regulate when the instrument cannot. Its jobs:

  * hold each loop's setpoint, CLAMPED to the safety envelope (a clamp is
    announced as a warn event); the same for the PID gains, the manual
    output, the ramp rate and the loop 1 heater range;
  * poll both inputs (kelvin, sensor units, reading status), the heater output
    and fault, the ramp status and the setpoints, and decide `stable_<loop>`:
    the loop's output is on, its control input reads a VALID temperature,
    the setpoint is not ramping, and |T - setpoint| <= tolerance_K held
    continuously for stable_time_s;
  * report an input whose reading status is not "ok" as NaN, never as the last
    good number (an open sensor must not look like a steady temperature);
  * make a HEATER FAULT (HTRST? open load / short) loud: an error event, the
    fault in every status frame, `stable_1` False, and switching the heater
    back on refused while the fault lasts;
  * SWEEP a setpoint at a set pace for a fly scan with the 331's OWN ramp
    (RAMP <loop>,1,<rate> then SETP): see ramp_setpoint();
  * keep a copy of each loop's ZONE TABLE (the 331's automatic PID / heater
    range switching in control mode "zone"), read at connect and on demand
    -- never in the poll, it is 10 queries per loop -- and write it with the
    same limits as the single setters: see get_zones() .. set_zones().

What it deliberately does NOT do at start: change anything. It ADOPTS both
setpoints, the control inputs, modes, PID gains, ramps, manual outputs and the
heater range, and only QUERIES the box (Lukas, 2026-09-27: "all modules should
read the instrument state on startup, not to change anything"). At shutdown
it leaves the 331 regulating, unless hardware.heater_off_on_shutdown (see the
README for why that is the default).

Threads and locks (the rules the other modules learned the hard way):

  * ONE polling thread reads the hardware. `status()` only copies what that
    thread stored and never touches the instrument, so a slow serial reply
    cannot stall the status publisher, and a lost link shows as `hw_error`
    instead of a healthy-looking panel full of old numbers.
  * EVERY backend call runs under `_hw` (an RLock): the command thread and the
    polling thread would otherwise interleave bytes on one serial line.
  * A setter clears the loop's stable flag and bumps the loop's command
    GENERATION in the SAME critical section in which it stores the new
    setpoint (gotcha #1 and the adopt-then-flag rule, docs/DEVELOPER_NOTES.md),
    so no status frame shows the new setpoint next to the old point's
    "reached", and a poll that started before the command cannot count its
    readings towards it (gotchas #2, #17, #28).
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from dataclasses import dataclass, field

from .backends.base import (HEATER_FAULTS, RDG_INVALID, RDG_UNITS_OVER, RDG_UNITS_ZERO,
                            ZONE_COUNT, ControlSetup, Ls331Backend, Zone, reading_state,
                            used_zones, zone_for)
from .config import (CONTROL_MODES, D_RANGE, HEATER_RANGES, I_RANGE, INPUTS, LOOPS,
                     MOUT_RANGE, P_RANGE, RAMP_RATE_RANGE_K_PER_MIN, SETPOINT_UNITS,
                     Config)
from .stream import StreamRecorder

_NAN = float("nan")

#: a box setpoint that differs from ours by less than this is OUR setpoint,
#: rounded by the instrument -- not a change made on the front panel. Below
#: 100 K: SETP is sent with 3 decimals, so 0.0005 K + float noise.
_SETPOINT_RESOLUTION = 0.0015
#: the over-temperature trip clears (and an output may be switched on again)
#: only once the control temperature is this far BELOW limits.trip_temperature_K,
#: so a reading that wobbles around the trip does not flip it every poll
_TRIP_HYSTERESIS_K = 1.0


def _box_rounding(sp: float) -> float:
    """How far the 331's STORED setpoint may lie from the one we sent, at `sp`.

    The 331 keeps a setpoint in a 5-digit field: 99.388 K fits, 104.408 K does
    not -- it stored 104.40 (Lukas's night scan, 2026-12-03). Up to 100 K one
    count is 0.001 K, from 100 K it is 0.01 K. A read-back within ~1.5 counts
    is therefore still OUR setpoint, rounded by the instrument, and the brain
    keeps reporting the value it was asked for. Treating it as a front-panel
    change (what this did before) made status report 104.4 for a scan waiting
    for 104.408 -- and the scan waited for its whole settle timeout (8 h).
    A real front-panel change is a step of 0.1 K or more, far above this.
    # VERIFY the 331's digit rule (5 digits, truncated or rounded) on the unit:
    # it decides whether 1.5 counts is enough above 100 K.
    """
    a = abs(float(sp))
    if not math.isfinite(a) or a < 100.0:
        return _SETPOINT_RESOLUTION
    # one count at 5 significant digits: 0.01 K for 100..999.99 K
    count = 10.0 ** (math.floor(math.log10(a)) - 4)
    return max(_SETPOINT_RESOLUTION, 1.5 * count)


@dataclass
class Status:
    """One snapshot, for status() and the wire. Flat keys (a scan's settle
    rule and a describe read_path name ONE key each)."""

    connected: bool
    simulated: bool = True
    idn: str = ""
    hw_error: str = ""
    # inputs
    temperature_a_K: float = _NAN
    temperature_b_K: float = _NAN
    sensor_a: float = _NAN               # sensor units (V or ohm)
    sensor_b: float = _NAN
    reading_a: str = "unknown"
    reading_b: str = "unknown"
    # the MEASURED rate of change of each input (a fit over
    # temperature.slope_window_s; NaN until enough valid readings). Positive =
    # warming. Per loop below: the same for the loop's control input.
    slope_a_K_per_min: float = _NAN
    slope_b_K_per_min: float = _NAN
    # loop 1 (the main heater)
    setpoint_1_K: float = _NAN
    input_1: str = ""
    units_1: str = ""
    control_temperature_1_K: float = _NAN
    slope_1_K_per_min: float = _NAN
    error_1_K: float = _NAN
    stable_1: bool = False
    mode_1: str = ""
    p_1: float = _NAN
    i_1: float = _NAN
    d_1: float = _NAN
    manual_output_1_pct: float = _NAN
    ramp_on_1: bool = False
    ramp_rate_1_K_per_min: float = _NAN
    ramping_1: bool = False
    ramp_id_1: int = 0
    heater_range: str = ""
    heater_on: bool = False
    heater_1_pct: float = _NAN
    heater_fault: str = "none"
    # the over-temperature trip (limits.trip_temperature_K; NaN = no trip).
    # over_temperature is True from the moment a control input reads above
    # the trip until it reads 1 K below it again; meanwhile both outputs are
    # kept off and switching one on is refused.
    trip_temperature_K: float = _NAN
    over_temperature: bool = False
    # loop 2 (the analog output used as a second heater)
    setpoint_2_K: float = _NAN
    input_2: str = ""
    units_2: str = ""
    control_temperature_2_K: float = _NAN
    slope_2_K_per_min: float = _NAN
    error_2_K: float = _NAN
    stable_2: bool = False
    mode_2: str = ""
    p_2: float = _NAN
    i_2: float = _NAN
    d_2: float = _NAN
    manual_output_2_pct: float = _NAN
    ramp_on_2: bool = False
    ramp_rate_2_K_per_min: float = _NAN
    ramping_2: bool = False
    ramp_id_2: int = 0
    output_2_on: bool = False
    output_2_pct: float = _NAN
    # the zone tables: which zone each loop's SETPOINT falls in (1..10; 0 =
    # none: an empty table, the setpoint above the last zone, or the table not
    # read yet). The table itself is NOT in the status frame (60 numbers per
    # loop); a client fetches it with get_zones and re-fetches when
    # zones_rev changes (it counts every change of either table).
    zone_1: int = 0
    zone_2: int = 0
    zones_rev: int = 0
    # the live envelope
    setpoint_min_K: float = _NAN
    setpoint_max_K: float = _NAN
    # housekeeping
    readings: int = 0
    poll_ms: float = _NAN


class _Band:
    """"Inside the band" held continuously for a time. `since` is the clock time
    at which the condition last became true; reset the moment it fails or a new
    setpoint arrives."""

    def __init__(self):
        self.since = None
        self.stable = False

    def reset(self):
        self.since = None
        self.stable = False

    def update(self, ok: bool, now: float, hold_s: float) -> None:
        if not ok:
            self.reset()
            return
        if self.since is None:
            self.since = now
        self.stable = (now - self.since) >= hold_s


class _Slope:
    """The MEASURED rate of change of one input, in K/min: a least-squares
    straight line through its valid readings of the last `window_s` seconds.

    Why a fit and not (T_now - T_before) / dt: one noisy reading at either
    end would then swing the number; the fit uses every reading in between.
    It works the same whether the 331 ramps its setpoint or the loop is just
    pulling the stage towards a new setpoint (no ramp at all), and it is what
    a sample really did -- compare it with the ramp rate you asked for.

    An invalid reading (NaN) BREAKS the stretch: the history starts again, so a
    line is never drawn across a gap of unknown length. Until the readings
    span a third of the window the slope is NaN ("not known yet")."""

    def __init__(self):
        self.pts: deque = deque()             # (clock time s, temperature K)

    def reset(self):
        self.pts.clear()

    def add(self, now: float, temp_K: float, window_s: float) -> None:
        if not math.isfinite(temp_K):
            self.pts.clear()
            return
        self.pts.append((now, temp_K))
        while self.pts and now - self.pts[0][0] > window_s:
            self.pts.popleft()

    def k_per_min(self, window_s: float) -> float:
        pts = self.pts
        if len(pts) < 3 or pts[-1][0] - pts[0][0] < window_s / 3.0:
            return _NAN
        # times relative to the first point keep the sums well conditioned
        t0 = pts[0][0]
        n = len(pts)
        mt = sum(t - t0 for t, _ in pts) / n
        my = sum(y for _, y in pts) / n
        sxx = sum((t - t0 - mt) ** 2 for t, _ in pts)
        if sxx <= 0.0:
            return _NAN
        sxy = sum((t - t0 - mt) * (y - my) for t, y in pts)
        return 60.0 * sxy / sxx                # K/s -> K/min


@dataclass
class _LoopState:
    """What the brain knows about one loop (always under _lock)."""

    sp: float = _NAN
    gen: int = 0                          # bumped by every setpoint command
    band: _Band = field(default_factory=_Band)
    setup: ControlSetup | None = None
    mode: int = 0
    pid: tuple = (_NAN, _NAN, _NAN)
    mout: float = _NAN
    ramp_on: bool = False
    ramp_rate: float = _NAN               # K/min
    rampst: bool = False                  # the box's RAMPST (or presumed, see below)
    ramp_id: int = 0                      # the newest SWEEP started (fly scans)
    on: bool = False                      # loop 1: RANGE > 0; loop 2: analog output on loop
    output_pct: float = _NAN


def _clamp(value: float, lo: float, hi: float) -> tuple[float, bool]:
    """Return (clamped_value, was_clamped)."""
    if value < lo:
        return lo, True
    if value > hi:
        return hi, True
    return value, False


def _finite(value, what: str) -> float:
    v = float(value)
    if not math.isfinite(v):
        raise ValueError(f"{what} must be a finite number, got {value!r}")
    return v


def _loop_no(loop) -> int:
    n = int(loop)
    if n not in LOOPS:
        raise ValueError(f"loop must be 1 or 2, got {loop!r}")
    return n


def _input_name(inp) -> str:
    s = str(inp).strip().upper()
    if s not in INPUTS:
        raise ValueError(f"input must be A or B, got {inp!r}")
    return s


def _range_index(rng) -> int:
    """'medium' / 2 / '2' -> 2."""
    s = str(rng).strip().lower()
    if s in HEATER_RANGES:
        return HEATER_RANGES.index(s)
    try:
        n = int(float(s))
    except ValueError:
        raise ValueError(f"heater range must be one of {', '.join(HEATER_RANGES)}; "
                         f"got {rng!r}") from None
    if not 0 <= n < len(HEATER_RANGES):
        raise ValueError(f"heater range {n} out of 0..3")
    return n


def _mode_index(mode) -> int:
    """'manual_pid' / 1 -> 1 (the 331's CMODE number)."""
    s = str(mode).strip().lower()
    if s in CONTROL_MODES:
        return CONTROL_MODES.index(s) + 1
    try:
        n = int(float(s))
    except ValueError:
        raise ValueError(f"mode must be one of {', '.join(CONTROL_MODES)}; got {mode!r}") from None
    if not 1 <= n <= len(CONTROL_MODES):
        raise ValueError(f"mode {n} out of 1..6")
    return n


def _zone_no(zone) -> int:
    try:
        f = float(zone)
    except (TypeError, ValueError):
        raise ValueError(f"zone must be 1..{ZONE_COUNT}, got {zone!r}") from None
    z = int(f) if math.isfinite(f) else 0
    if not 1 <= z <= ZONE_COUNT or z != f:
        raise ValueError(f"zone must be 1..{ZONE_COUNT}, got {zone!r}")
    return z


def _range_name(r: int) -> str:
    return HEATER_RANGES[r] if 0 <= int(r) < len(HEATER_RANGES) else str(r)


#: two zone rows are "the same" within the resolution the 331 stores them in
#: (top 0.001 K, P / I 0.1, D 1 %, manual output 0.01 %)
_ZONE_TOL = (0.0015, 0.051, 0.051, 0.51, 0.006)


def _same_zone(a: Zone, b: Zone, loop: int) -> bool:
    va = (a.top_K, a.p, a.i, a.d, a.mout_pct)
    vb = (b.top_K, b.p, b.i, b.d, b.mout_pct)
    if any(abs(x - y) > tol for x, y, tol in zip(va, vb, _ZONE_TOL)):
        return False
    # loop 2 has no heater ranges: the 331 ignores the field there
    return loop != 1 or int(a.range) == int(b.range)


def _mode_name(n: int) -> str:
    return CONTROL_MODES[n - 1] if 1 <= int(n) <= len(CONTROL_MODES) else ""


def _units_name(n) -> str:
    return SETPOINT_UNITS[n - 1] if n and 1 <= int(n) <= len(SETPOINT_UNITS) else ""


class Ls331Controller:
    def __init__(self, backend: Ls331Backend, cfg: Config | None = None,
                 clock=time.monotonic):
        self.backend = backend
        self.cfg = cfg or Config()
        self._clock = clock
        self._hw = threading.RLock()        # serialises EVERY backend call
        self._lock = threading.Lock()       # guards everything below
        self._connected = False
        self._idn = ""
        self._hw_error = ""
        self._temp = {i: _NAN for i in INPUTS}
        self._units = {i: _NAN for i in INPUTS}
        self._rdg = {i: -1 for i in INPUTS}  # -1 = not read yet
        # True while an input's reading is invalid and that has been announced
        # (one message per bad stretch, see poll_once)
        self._rdg_bad = {i: False for i in INPUTS}
        # the measured K/min of each input: the fit history is touched by the
        # poll thread only; the RESULT is stored under _lock for status()
        self._slope_fit = {i: _Slope() for i in INPUTS}
        self._slope = {i: _NAN for i in INPUTS}
        self._loops = {n: _LoopState() for n in LOOPS}
        # each loop's zone table as last READ from the 331 (None = not read);
        # _zones_rev counts every change, so a GUI knows when to fetch again
        self._zones: dict[int, list | None] = {n: None for n in LOOPS}
        self._zones_at: dict[int, float | None] = {n: None for n in LOOPS}
        self._zones_rev = 0
        self._range = 0
        self._fault = 0
        # the over-temperature trip is active (see _check_over_temperature)
        self._over_temp = False
        self._readings = 0
        self._poll_ms = _NAN
        self._last_settings_read = -1e9
        self._last_full = -1e9
        # THE STREAM (fly scans): both temperatures, every time the poll thread
        # reads them. Recording only while a stream is started.
        self.recorder = StreamRecorder(["temperature_a", "temperature_b"])
        # set by a sweep / a stream start: the poll loop ends its wait at once
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        # replaced by the service to forward events; default = no-op
        self._on_event = lambda level, msg: None

    # ---- lifecycle -------------------------------------------------------------

    def start(self, poll: bool = True) -> None:
        """Connect, ADOPT the 331's state and start polling. Queries only:
        setpoints, inputs, modes, gains, ramps and heater stay exactly as the
        box has them. `poll=False` is for tests that step `poll_once()`."""
        with self._hw:
            self.backend.open()
            try:
                self._idn = self.backend.idn()
                self._read_settings(announce=False)
                sps = {n: float(self.backend.read_setpoint(n)) for n in LOOPS}
                rng = int(self.backend.read_heater_range())
                l2 = bool(self.backend.read_loop2_enabled())
                fault = int(self.backend.read_heater_status())
            except BaseException:
                # The box opened but its state could not be read: close the port
                # (and release its hwlock claim) without commanding anything --
                # we never adopted a state, so there is no "safe state" to send.
                self.backend.close()
                raise
            with self._lock:
                for n in LOOPS:
                    self._loops[n].sp = sps[n]
                self._range = rng
                self._loops[1].on = rng > 0
                self._loops[2].on = l2
                self._fault = fault
                self._connected = True
            # The zone tables (queries only). NOT fatal: the service must come
            # up and adopt a regulating 331 even if its zone table cannot be
            # read (a firmware that answers ZONE? differently, a slow link).
            zone_msgs = []
            for n in LOOPS:
                try:
                    zone_msgs += self._read_zone_table(n)
                except Exception as exc:
                    zone_msgs.append(f"loop {n}: could not read the zone table "
                                     f"({type(exc).__name__}: {exc}); 'Read from 331' "
                                     "in the Zones dialog tries again")
        st = self.status()
        self._emit("info", f"connected: {self._idn}; adopted loop 1 = input "
                           f"{st.input_1} at {sps[1]:g} {st.units_1 or '?'}, "
                           f"{st.mode_1 or '?'}, heater {st.heater_range or '?'}; loop 2 = "
                           f"input {st.input_2} at {sps[2]:g} {st.units_2 or '?'}, output "
                           f"{'ON' if st.output_2_on else 'off'} (nothing commanded)")
        for msg in zone_msgs:
            self._emit("warn", msg)
        if fault:
            self._emit("error", f"HEATER FAULT at start: {HEATER_FAULTS.get(fault, fault)} "
                                "on loop 1 (HTRST); loop 1 is NOT regulating")
        for n in LOOPS:
            u = getattr(st, f"units_{n}")
            if u and u != "K":
                self._emit("warn", f"loop {n}: the 331's setpoint is in {u}, not kelvin. "
                                   "Readings work; setpoints are refused until the loop is "
                                   "switched to K (set_control_input does it).")
            sp = sps[n]
            lim = self.cfg.limits
            if math.isfinite(sp) and u == "K" and not (
                    lim.setpoint_min_K - 1e-9 <= sp <= lim.setpoint_max_K + 1e-9):
                self._emit("warn", f"loop {n}: the 331's setpoint {sp:g} K is outside our "
                                   f"limits {lim.setpoint_min_K:g}..{lim.setpoint_max_K:g} K "
                                   "(left as it is)")
        self.poll_once()
        if poll:
            self._stop.clear()
            self._thread = threading.Thread(target=self._poll_loop,
                                            name="ls331-poll", daemon=True)
            self._thread.start()

    def shutdown(self, keep_outputs: bool = False) -> None:
        """Stop polling and disconnect. Safe to call more than once.

        By default the 331 is LEFT REGULATING: it runs its loops by itself, and
        a cryostat at temperature should stay there when the software stops.
        With hardware.heater_off_on_shutdown the heater range goes to off and
        loop 2's output off first. keep_outputs=True (a restart for a code
        update) never switches anything, whatever that setting says."""
        self._stop.set()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout=5.0)
        self._thread = None
        switched_off = False
        try:
            with self._hw:
                if (self._connected and self.cfg.hardware.heater_off_on_shutdown
                        and not keep_outputs):
                    try:
                        self.backend.set_heater_range(0)
                        self.backend.set_loop2_enabled(False)
                        switched_off = True
                    except Exception as exc:     # still close the port
                        self._emit("error", f"could not switch the heater off: {exc}")
                self.backend.close()
        finally:
            with self._lock:
                was = self._connected
                self._connected = False
            if was:
                self._emit("info", "disconnected" + (
                    " (heater switched OFF)" if switched_off
                    else " (the 331 keeps regulating as it was)"))

    # ---- the envelope ------------------------------------------------------------

    def setpoint_limits(self) -> tuple[float, float]:
        lim = self.cfg.limits
        lo = float(lim.setpoint_min_K)
        return lo, max(lo, float(lim.setpoint_max_K))

    def trip_temperature(self) -> float:
        """limits.trip_temperature_K, or NaN when the trip is off (0, negative
        or not a number)."""
        v = float(self.cfg.limits.trip_temperature_K)
        return v if math.isfinite(v) and v > 0.0 else _NAN

    def _hottest_control_input(self, with_loop2: bool = False) -> tuple[float, str]:
        """Caller holds _lock. The highest VALID temperature among the inputs
        the trip watches, and its input ("A"/"B"); (NaN, "") if none is valid.

        Watched: loop 1's control input always (the heater's own sensor, on
        the stage), loop 2's only while loop 2's output is on (or
        `with_loop2`: it is about to be switched on). Not every input: an
        input that controls nothing may sit somewhere warm on purpose, or
        have no sensor at all (input B on the MO setup) -- an invalid
        reading is NaN and never trips or blocks anything."""
        inputs = set()
        for n, lp in self._loops.items():
            if n == 1 or lp.on or with_loop2:
                inputs.add(lp.setup.input if lp.setup else ("A" if n == 1 else "B"))
        best, name = _NAN, ""
        for inp in sorted(inputs):
            t = self._temp.get(inp, _NAN)
            if math.isfinite(t) and not (math.isfinite(best) and best >= t):
                best, name = t, inp
        return best, name

    def _refuse_if_over_temperature(self, with_loop2: bool = False) -> None:
        """Raise if an output must not be switched on: the trip is active, or
        a watched input reads at or above the trip right now (`with_loop2`:
        loop 2's input counts too, it is the one being switched on)."""
        trip = self.trip_temperature()
        if not math.isfinite(trip):
            return
        with self._lock:
            active = self._over_temp
            t, inp = self._hottest_control_input(with_loop2)
        if active or (math.isfinite(t) and t >= trip):
            raise RuntimeError(
                f"refusing to switch a heater output on: over-temperature trip "
                f"(input {inp or '?'} at {t:.2f} K, trip {trip:g} K, "
                f"limits.trip_temperature_K). It clears {_TRIP_HYSTERESIS_K:g} K "
                f"below the trip.")

    def ramp_rate_limits(self) -> tuple[float, float]:
        """(min, max) ramp rate in K/min: our limits inside the box's 0.1..100."""
        lim = self.cfg.limits
        lo = max(RAMP_RATE_RANGE_K_PER_MIN[0], float(lim.ramp_rate_min_K_per_min))
        hi = min(RAMP_RATE_RANGE_K_PER_MIN[1], float(lim.ramp_rate_max_K_per_min))
        return lo, max(lo, hi)

    def max_range_index(self) -> int:
        try:
            return _range_index(self.cfg.limits.max_heater_range)
        except ValueError:
            return len(HEATER_RANGES) - 1

    # ---- commands: setpoints --------------------------------------------------------

    def set_setpoint(self, loop: int, setpoint_K: float) -> None:
        """New setpoint in K for `loop`. Fire-and-forget: the 331 regulates on
        its own (and ramps there if the loop's ramp is on); watch stable_<loop>.
        Does NOT switch any output on."""
        n = _loop_no(loop)
        value, clamped = _clamp(_finite(setpoint_K, "setpoint_K"), *self.setpoint_limits())
        with self._hw:
            self._require_kelvin(n)
            self._require_zone_within_cap(n, value, value)
            self.backend.set_setpoint(n, value)
            with self._lock:                # setpoint + flag reset: ONE section
                lp = self._loops[n]
                lp.sp = value
                lp.gen += 1
                lp.band.reset()
                # with the ramp on, the box now ramps: say so until a poll
                # that STARTED after this command reads RAMPST itself
                lp.rampst = lp.ramp_on
                on = lp.on
        lo, hi = self.setpoint_limits()
        if clamped:
            self._emit("warn", f"loop {n} setpoint clamped to {value:g} K (limits "
                               f"{lo:g}..{hi:g} K)")
        else:
            self._emit("info", f"loop {n} setpoint -> {value:g} K")
        if not on:
            self._emit("warn", f"loop {n}'s output is OFF: the setpoint is stored, but "
                               "nothing heats until it is switched on")

    def set_ramp(self, loop: int, on: bool, rate_K_per_min: float | None = None) -> None:
        """The 331's setpoint ramp for `loop`: on/off and rate in K/min
        (clamped). With the ramp on, every new setpoint is approached at that
        rate. Switching it off mid-ramp jumps to the setpoint (# VERIFY)."""
        n = _loop_no(loop)
        with self._lock:
            cur = self._loops[n].ramp_rate
        rate = cur if rate_K_per_min is None else _finite(rate_K_per_min, "rate_K_per_min")
        if not math.isfinite(rate):
            rate = 1.0
        r, clamped = _clamp(abs(rate), *self.ramp_rate_limits())
        r = round(r, 1)
        with self._hw:
            self._require_connected()
            self.backend.set_ramp(n, bool(on), r)
            with self._lock:
                lp = self._loops[n]
                lp.ramp_on, lp.ramp_rate = bool(on), r
                lp.gen += 1                  # a poll in flight must not judge this
                lp.band.reset()
                if not on:
                    lp.rampst = False
        self._emit("warn" if clamped else "info",
                   f"loop {n} ramp {'ON' if on else 'off'} at "
                   f"{'clamped ' if clamped else ''}{r:g} K/min")

    def ramp_setpoint(self, loop: int, setpoint_K: float, rate_K_per_s: float) -> int:
        """SWEEP `loop`'s setpoint to `setpoint_K` at `rate_K_per_s` with the
        331's own ramp (fly scans); returns the sweep's number.

        A HARDWARE ramp: RAMP <loop>,1,<rate x 60> then SETP <loop>,<target>.
        The box walks its setpoint; status `ramping_<loop>` is its RAMPST, and
        `ramp_id_<loop>` the newest sweep started -- the sweep is over when
        status shows MY number and ramping False. Target and rate are clamped
        like every setter (warned). The ramp stays ON at this rate afterwards
        (the loop's ramp setting, shown in status). A fly scan bins by the
        MEASURED temperature, read every ramp_poll_s while the sweep runs."""
        n = _loop_no(loop)
        value, clamped = _clamp(_finite(setpoint_K, "setpoint_K"), *self.setpoint_limits())
        rate = abs(_finite(rate_K_per_s, "rate_K_per_s"))
        if not rate > 0:
            raise ValueError("rate must be > 0")
        r_min, rclamped = _clamp(rate * 60.0, *self.ramp_rate_limits())
        r_min = round(r_min, 1)
        with self._hw:
            self._require_kelvin(n)
            with self._lock:
                here = self._loops[n].sp
            # a sweep passes through every zone between here and the target
            lo = min(value, here) if math.isfinite(here) else value
            self._require_zone_within_cap(n, lo, max(value, lo))
            self.backend.set_ramp(n, True, r_min)
            self.backend.set_setpoint(n, value)
            with self._lock:                # setpoint, flag, sweep: ONE section
                lp = self._loops[n]
                lp.ramp_on, lp.ramp_rate = True, r_min
                lp.sp = value
                lp.gen += 1
                lp.band.reset()
                lp.rampst = True             # until a poll started after this reads it
                lp.ramp_id += 1
                rid = lp.ramp_id
                on = lp.on
        self._wake.set()                     # fast polling from now on
        if clamped or rclamped:
            self._emit("warn", f"loop {n} sweep clamped to {value:g} K at {r_min:g} K/min")
        self._emit("info", f"loop {n} sweep -> {value:g} K at {r_min:g} K/min")
        if not on:
            self._emit("warn", f"loop {n}'s output is OFF: the setpoint sweeps, but "
                               "nothing heats until it is switched on")
        return rid

    def ramp_stop(self, loop: int | None = None) -> bool:
        """End a running ramp WHERE THE TEMPERATURE IS: the setpoint becomes
        the control input's present reading. True if one was running. (A
        SAFETY verb over the wire: it only stops.) # VERIFY on the 331 that a
        new SETP while ramping ramps from the present (moving) setpoint, so
        this ends with a short ramp to the present temperature, not a jump."""
        loops = LOOPS if loop is None else (_loop_no(loop),)
        stopped = False
        for n in loops:
            with self._lock:
                lp = self._loops[n]
                running = lp.rampst
                inp = lp.setup.input if lp.setup else "A"
            if not running:
                continue
            with self._hw:
                self._require_kelvin(n)
                here = float(self.backend.read_kelvin(inp))
                if not here > 0 or not math.isfinite(here):
                    raise RuntimeError(f"loop {n}: no valid reading on input {inp} "
                                       "to stop the ramp at")
                here = _clamp(here, *self.setpoint_limits())[0]
                self.backend.set_setpoint(n, here)
                with self._lock:
                    lp.sp = here
                    lp.gen += 1
                    lp.band.reset()
                    lp.rampst = False
            stopped = True
            self._emit("info", f"loop {n} ramp stopped at {here:.3f} K")
        return stopped

    # ---- commands: outputs ----------------------------------------------------------

    def set_heater_range(self, rng) -> None:
        """Loop 1 heater range: off / low / medium / high (or 0..3). Capped at
        limits.max_heater_range (warned). Refused while the 331 reports a
        heater fault: switching on into an open or shorted heater is the
        "pretending to regulate" this module must not do. Also refused while
        the over-temperature trip is active (limits.trip_temperature_K)."""
        want = _range_index(rng)
        cap = self.max_range_index()
        r, clamped = (cap, True) if want > cap else (want, False)
        with self._hw:
            self._require_connected()
            if r > 0:
                self._refuse_if_over_temperature()
                # asked fresh, not from the last poll: the fault may be new
                # (the poll still announces it, so _fault is not touched here)
                fault = int(self.backend.read_heater_status())
                if fault:
                    raise RuntimeError(f"refusing to switch the heater on: the 331 reports "
                                       f"a heater fault ({HEATER_FAULTS.get(fault, fault)}). "
                                       "Check the heater wiring first.")
            self.backend.set_heater_range(r)
            with self._lock:
                self._range = r
                lp = self._loops[1]
                lp.on = r > 0
                lp.band.reset()
        if clamped:
            self._emit("warn", f"heater range capped at {HEATER_RANGES[r]} "
                               f"(limits.max_heater_range)")
        else:
            self._emit("info", f"heater range -> {HEATER_RANGES[r]}")

    def set_loop2_output(self, on: bool) -> None:
        """Loop 2's output (the analog output driven by the loop) on or off.
        Switching it ON is refused while the over-temperature trip is active."""
        v = bool(on)
        with self._hw:
            self._require_connected()
            if v:
                self._refuse_if_over_temperature(with_loop2=True)
            self.backend.set_loop2_enabled(v)
            with self._lock:
                lp = self._loops[2]
                lp.on = v
                lp.band.reset()
        self._emit("info", f"loop 2 output {'ON' if v else 'off'}")

    def heater_off(self) -> None:
        """Switch BOTH outputs off: heater range off and loop 2 off. The SAFETY
        verb a viewer may always send (net/service.py, control)."""
        with self._hw:
            self._require_connected()
            self.backend.set_heater_range(0)
            self.backend.set_loop2_enabled(False)
            with self._lock:
                self._range = 0
                for n in LOOPS:
                    self._loops[n].on = False
                    self._loops[n].band.reset()
        self._emit("info", "heater OFF (range off, loop 2 off)")

    # ---- commands: loop settings ------------------------------------------------------

    def set_mode(self, loop: int, mode) -> None:
        """Loop `n`'s control mode (CMODE). Switching to "zone" first re-reads
        the loop's zone table (it may have been edited on the front panel) and
        is refused if the zone of the present setpoint would put the heater
        above limits.max_heater_range -- in zone mode the 331 sets the range
        itself, from the table."""
        n, m = _loop_no(loop), _mode_index(mode)
        msgs = []
        with self._hw:
            self._require_connected()
            if m == 2:
                msgs = self._read_zone_table(n)
                with self._lock:
                    sp = self._loops[n].sp
                if math.isfinite(sp):
                    self._require_zone_within_cap(n, sp, sp, mode=2)
            self.backend.set_mode(n, m)
            with self._lock:
                self._loops[n].mode = m
                self._loops[n].band.reset()
                zones = self._zones[n] or []
                k = zone_for([z.top_K for z in zones], self._loops[n].sp)
        for msg in msgs:
            self._emit("warn", msg)
        self._emit("info", f"loop {n} mode -> {_mode_name(m)}")
        if m == 2:
            if not used_zones([z.top_K for z in zones]):
                self._emit("warn", f"loop {n} is in zone mode but its zone table is EMPTY "
                                   "(every top 0): the 331 keeps the gains it has")
            elif not k:
                self._emit("warn", f"loop {n} is in zone mode but its setpoint is above the "
                                   "last zone of the table")

    def set_pid(self, loop: int, p: float, i: float, d: float) -> None:
        n = _loop_no(loop)
        pv, c1 = _clamp(_finite(p, "P"), *P_RANGE)
        iv, c2 = _clamp(_finite(i, "I"), *I_RANGE)
        dv, c3 = _clamp(_finite(d, "D"), *D_RANGE)
        pv, iv, dv = round(pv, 1), round(iv, 1), round(dv)
        with self._hw:
            self._require_connected()
            self.backend.set_pid(n, pv, iv, dv)
            with self._lock:
                self._loops[n].pid = (pv, iv, float(dv))
        self._emit("warn" if (c1 or c2 or c3) else "info",
                   f"loop {n} PID {'clamped to' if (c1 or c2 or c3) else '='} "
                   f"P {pv:g}, I {iv:g}, D {dv:g}")

    def _set_term(self, loop: int, k: int, value: float) -> None:
        """Change ONE of P / I / D (k = 0 / 1 / 2): the 331 only takes all three
        together, so the other two are sent back as last read."""
        n = _loop_no(loop)
        with self._lock:
            pid = list(self._loops[n].pid)
        if not all(math.isfinite(x) for x in pid):
            raise RuntimeError(f"loop {n}'s PID gains have not been read yet")
        pid[k] = value
        self.set_pid(n, *pid)

    def set_p(self, loop: int, value: float) -> None:
        self._set_term(loop, 0, value)

    def set_i(self, loop: int, value: float) -> None:
        self._set_term(loop, 1, value)

    def set_d(self, loop: int, value: float) -> None:
        self._set_term(loop, 2, value)

    def set_ramp_rate(self, loop: int, rate_K_per_min: float) -> None:
        """The ramp rate alone; the ramp stays on or off as it is."""
        n = _loop_no(loop)
        with self._lock:
            on = self._loops[n].ramp_on
        self.set_ramp(n, on, rate_K_per_min)

    def set_manual_output(self, loop: int, percent: float) -> None:
        """Manual output (MOUT) in percent: the whole output in open-loop mode,
        added to the PID output otherwise. Clamped to limits.manual_output_max_pct."""
        n = _loop_no(loop)
        hi = min(MOUT_RANGE[1], max(MOUT_RANGE[0], float(self.cfg.limits.manual_output_max_pct)))
        v, clamped = _clamp(_finite(percent, "percent"), MOUT_RANGE[0], hi)
        v = round(v, 2)
        with self._hw:
            self._require_connected()
            self.backend.set_manual_output(n, v)
            with self._lock:
                self._loops[n].mout = v
        self._emit("warn" if clamped else "info",
                   f"loop {n} manual output {'clamped to' if clamped else '='} {v:g} %")

    def set_control_input(self, loop: int, inp: str) -> None:
        """Which sensor input `loop` regulates on (CSET). Also sets the
        setpoint units to KELVIN -- the only units this module drives in;
        the power-up enable and heater display are written back as read."""
        n, s = _loop_no(loop), _input_name(inp)
        with self._hw:
            self._require_connected()
            cur = self.backend.read_control_setup(n)
            new = ControlSetup(input=s, units=1, powerup=cur.powerup,
                               htr_display=cur.htr_display)
            self.backend.set_control_setup(n, new)
            with self._lock:
                lp = self._loops[n]
                lp.setup = new
                lp.gen += 1
                lp.band.reset()
        self._emit("info", f"loop {n} controls on input {s} (setpoint in K)"
                   + ("" if cur.units == 1 else f"; units were {_units_name(cur.units)}"))

    # ---- the zone table ----------------------------------------------------------------
    #
    # WHAT IT IS. In control mode "zone" (CMODE 2) the 331 itself picks P, I,
    # D, the manual output and -- loop 1 -- the heater range from a table of
    # up to 10 zones, by the zone the SETPOINT falls in, each time the setpoint
    # changes. That is how a cryostat gets "low range below 20 K, medium up to
    # 80 K, high above" without anyone touching the heater range: the table
    # lives in the 331 and works with the software stopped.
    #
    # WHAT THE BRAIN DOES. It keeps a copy of each table, read at connect, on
    # demand (read_zones) and when a loop is switched to zone mode -- never in
    # the poll (10 queries per loop). Writes go through the same envelope as
    # the single setters, but are REFUSED rather than clamped: a table is a
    # plan that acts later, unattended, so writing something other than what
    # was asked would be a surprise found out at 3 a.m. After writing, the
    # table is read back, so what is shown is what the 331 holds.

    def get_zones(self, loop: int = 1) -> dict:
        """The zone table of `loop` as last read from the 331 (no hardware)."""
        n = _loop_no(loop)
        with self._lock:
            return self._zone_reply(n)

    def read_zones(self, loop: int = 1) -> dict:
        """Read `loop`'s zone table from the 331 now (10 queries) and return it."""
        n = _loop_no(loop)
        with self._hw:
            self._require_connected()
            msgs = self._read_zone_table(n)
        for msg in msgs:
            self._emit("warn", msg)
        return self.get_zones(n)

    def set_zone(self, loop: int, zone: int, top_K: float, p: float, i: float, d: float,
                 mout_pct: float = 0.0, range=None) -> dict:
        """Write ONE zone of `loop`'s table, then read it back. `range` is the
        heater range used inside the zone (loop 1: off/low/medium/high or 0..3;
        ignored for loop 2). Refused (nothing written) when a value is outside
        the limits, or when the new top would break the rising order with its
        neighbours. Returns the table as get_zones does."""
        n = _loop_no(loop)
        row = {"zone": zone, "top_K": top_K, "p": p, "i": i, "d": d,
               "mout_pct": mout_pct, "range": range}
        return self._write_zones(n, [row], whole_table=False)

    def set_zones(self, loop: int, zones) -> dict:
        """Write several zones of `loop` at once (the GUI's "Write to 331"):
        `zones` is a list of dicts {zone?, top_K, p, i, d, mout_pct, range};
        a row without "zone" is zone (its position + 1). EVERY row is checked
        before ANY is written, the used part of the resulting table must rise,
        and only rows that differ from the 331's are sent. Then the whole table
        is read back."""
        n = _loop_no(loop)
        if not isinstance(zones, (list, tuple)) or not zones:
            raise ValueError("zones must be a non-empty list of zone rows")
        if len(zones) > ZONE_COUNT:
            raise ValueError(f"at most {ZONE_COUNT} zones, got {len(zones)}")
        rows = []
        for j, z in enumerate(zones):
            if not isinstance(z, dict):
                raise ValueError(f"zone row {j + 1} must be an object, got {z!r}")
            rows.append(dict(z, zone=z.get("zone", j + 1)))
        return self._write_zones(n, rows, whole_table=True)

    def _write_zones(self, n: int, rows: list, whole_table: bool) -> dict:
        written, mismatch, msgs = [], [], []
        with self._hw:
            self._require_connected()
            with self._lock:
                table = list(self._zones[n]) if self._zones[n] is not None else None
            if table is None:
                # never read (it failed at connect): read it now -- the order
                # check and the "send only what differs" rule need it
                msgs += self._read_zone_table(n)
                with self._lock:
                    table = list(self._zones[n])
            new = list(table)
            wanted = {}
            for row in rows:
                k = _zone_no(row.get("zone"))
                if k in wanted:
                    raise ValueError(f"zone {k} given twice")
                wanted[k] = self._checked_zone(n, k, row, table[k - 1])
                new[k - 1] = wanted[k]
            tops = [z.top_K for z in new]
            self._check_rising(tops, None if whole_table else next(iter(wanted)))
            if n == 1:
                self._refuse_zone_on_fault(n, list(wanted.values()))
            # --- every check passed: only now is anything written -------------
            for k in sorted(wanted):
                if not _same_zone(wanted[k], table[k - 1], n):
                    z = wanted[k]
                    self.backend.set_zone(n, k, z.top_K, z.p, z.i, z.d, z.mout_pct, z.range)
                    written.append(k)
            # read back: the table shown must be the one the 331 holds
            if whole_table:
                msgs += self._read_zone_table(n)
            for k in written if not whole_table else ():
                self._store_zone(n, k, self.backend.read_zone(n, k))
            with self._lock:
                held = list(self._zones[n])
            for k, z in wanted.items():
                if not _same_zone(z, held[k - 1], n):
                    mismatch.append(k)
        used = used_zones(tops)
        if written:
            self._emit("info", f"loop {n} zone table: wrote zone"
                               f"{'s' if len(written) > 1 else ''} "
                               f"{', '.join(str(k) for k in written)} (read back)")
        else:
            self._emit("info", f"loop {n} zone table: nothing to write, the 331 already "
                               "holds these zones")
        for k in mismatch:
            self._emit("warn", f"loop {n} zone {k}: the 331 holds {held[k - 1]}, not what "
                               f"was written ({wanted[k]}) -- check it on the front panel")
        later = [k for k in range(used + 2, ZONE_COUNT + 1) if tops[k - 1] > 0]
        if later:
            msgs.append(f"loop {n} zone table: zone {used + 1} is unused (top 0), so the "
                        f"331 ignores zone{'s' if len(later) > 1 else ''} "
                        f"{', '.join(str(k) for k in later)} after it")
        for msg in dict.fromkeys(msgs):      # once each, in order
            self._emit("warn", msg)
        reply = self.get_zones(n)
        reply["written"] = written
        reply["mismatch"] = mismatch
        return reply

    def _checked_zone(self, n: int, k: int, row: dict, current: Zone) -> Zone:
        """One requested zone row, checked against the limits; REFUSED (an
        exception, nothing written) rather than clamped."""
        def num(key, what):
            if row.get(key) is None:
                raise ValueError(f"zone {k}: {what} ({key}) is missing")
            return _finite(row[key], f"zone {k} {what}")

        top = num("top_K", "top")
        lim = self.cfg.limits
        _, sp_hi = self.setpoint_limits()
        if top < 0:
            raise ValueError(f"zone {k}: top {top:g} K is negative (0 = unused zone)")
        if top > sp_hi + 1e-9:
            raise RuntimeError(f"zone {k}: top {top:g} K is above the setpoint limit "
                               f"{sp_hi:g} K (limits.setpoint_max_K)")
        gains = []
        for key, what, (lo, hi) in (("p", "P", P_RANGE), ("i", "I", I_RANGE),
                                    ("d", "D", D_RANGE)):
            v = num(key, what)
            if not lo - 1e-9 <= v <= hi + 1e-9:
                raise ValueError(f"zone {k}: {what} {v:g} is outside the 331's "
                                 f"{lo:g}..{hi:g}")
            gains.append(v)
        mo = num("mout_pct", "manual output")
        mo_hi = min(MOUT_RANGE[1], max(MOUT_RANGE[0], float(lim.manual_output_max_pct)))
        if not MOUT_RANGE[0] <= mo <= mo_hi + 1e-9:
            raise RuntimeError(f"zone {k}: manual output {mo:g} % is outside 0..{mo_hi:g} % "
                               "(limits.manual_output_max_pct)")
        if n == 1:
            if row.get("range") is None:
                raise ValueError(f"zone {k}: the heater range (range) is missing")
            rng = _range_index(row["range"])
            cap = self.max_range_index()
            if rng > cap:
                # REFUSED, not capped (set_heater_range caps with a warning):
                # the table acts later and unattended, so a silently lowered
                # range would only be found out when the stage does not warm
                raise RuntimeError(f"zone {k}: heater range {HEATER_RANGES[rng]} is above "
                                   f"limits.max_heater_range ({HEATER_RANGES[cap]})")
        else:
            # loop 2 (the analog output) has no ranges; the 331 ignores the
            # field, so the value it holds is sent back unchanged # VERIFY
            rng = int(current.range) if 0 <= int(current.range) <= 3 else 0
        return Zone(top_K=round(top, 3), p=round(gains[0], 1), i=round(gains[1], 1),
                    d=float(round(gains[2])), mout_pct=round(mo, 2), range=rng)

    @staticmethod
    def _check_rising(tops, only: int | None) -> None:
        """The used zones (up to the first top of 0) must have RISING tops: the
        331 takes zone k as (top of zone k-1, top of zone k]. `only` = check
        just the pairs that touch that zone, so a single-zone write is not
        blocked by an untidy row elsewhere in a table made on the front panel."""
        used = used_zones(tops)
        for k in range(2, used + 1):
            if only is not None and only not in (k - 1, k):
                continue
            if not tops[k - 1] > tops[k - 2]:
                raise ValueError(f"zone {k}'s top {tops[k - 1]:g} K is not above zone "
                                 f"{k - 1}'s top {tops[k - 2]:g} K: the tops must rise from "
                                 "zone 1 upwards (a top of 0 = unused, ends the table)")

    def _refuse_zone_on_fault(self, n: int, zones) -> None:
        """Caller holds _hw. In zone mode a zone with a heater range other than
        off may switch the heater on (# VERIFY whether the 331 applies an edited
        zone at once or only at the next setpoint change): refused while the
        331 reports a heater fault, exactly like set_heater_range."""
        with self._lock:
            in_zone_mode = self._loops[n].mode == 2
        if not in_zone_mode or not any(z.range > 0 for z in zones):
            return
        fault = int(self.backend.read_heater_status())
        if fault:
            raise RuntimeError(f"refusing to write a zone with the heater on while loop 1 is "
                               f"in zone mode: the 331 reports a heater fault "
                               f"({HEATER_FAULTS.get(fault, fault)}). Check the heater first.")

    def _require_zone_within_cap(self, n: int, lo: float, hi: float,
                                 mode: int | None = None) -> None:
        """Caller holds _hw. In zone mode the 331 sets the heater range from
        the table, so limits.max_heater_range must hold there too: refuse a
        setpoint (or a sweep across lo..hi) that lands in a loop 1 zone whose
        range is above the cap. Uses the table as last read."""
        if n != 1:
            return
        with self._lock:
            m = self._loops[n].mode if mode is None else mode
            zones = list(self._zones[n] or [])
        if m != 2 or not zones:
            return
        cap = self.max_range_index()
        bottom = -1.0                       # zone 1 starts at (and includes) 0 K
        for k in range(1, used_zones([z.top_K for z in zones]) + 1):
            z = zones[k - 1]
            # zone k covers (bottom, top]: does lo..hi touch it?
            if z.range > cap and lo <= z.top_K and hi > bottom:
                raise RuntimeError(
                    f"refused: loop 1 is in zone mode and zone {k} (up to {z.top_K:g} K) "
                    f"would switch the heater to {_range_name(z.range)}, above "
                    f"limits.max_heater_range ({HEATER_RANGES[cap]}). Change the zone "
                    "table (Zones...) or the limit.")
            bottom = z.top_K

    def _read_zone_table(self, n: int) -> list:
        """Caller holds _hw. Read all 10 zones of loop `n` and store them;
        returns warnings about what was found (the caller emits them)."""
        rows = [self.backend.read_zone(n, k) for k in range(1, ZONE_COUNT + 1)]
        with self._lock:
            if rows != self._zones[n]:
                self._zones_rev += 1
            self._zones[n] = rows
            self._zones_at[n] = time.time()
        msgs = []
        tops = [z.top_K for z in rows]
        try:
            self._check_rising(tops, None)
        except ValueError as exc:
            msgs.append(f"loop {n} zone table as read from the 331: {exc}")
        if n == 1:
            cap = self.max_range_index()
            over = [k for k in range(1, used_zones(tops) + 1) if rows[k - 1].range > cap]
            if over:
                msgs.append(f"loop 1 zone table: zone{'s' if len(over) > 1 else ''} "
                            f"{', '.join(str(k) for k in over)} use a heater range above "
                            f"limits.max_heater_range ({HEATER_RANGES[cap]}); setpoints in "
                            "them are refused while loop 1 is in zone mode")
        return msgs

    def _store_zone(self, n: int, k: int, z: Zone) -> None:
        with self._lock:
            rows = list(self._zones[n])
            if rows[k - 1] != z:
                self._zones_rev += 1
            rows[k - 1] = z
            self._zones[n] = rows

    def _zone_reply(self, n: int) -> dict:
        """Caller holds _lock. The wire shape of one loop's table."""
        lp = self._loops[n]
        rows = self._zones[n]
        tops = [z.top_K for z in rows] if rows else []
        return {
            "loop": n,
            "mode": _mode_name(lp.mode),
            "setpoint_K": lp.sp if math.isfinite(lp.sp) else None,   # JSON has no NaN
            "zones": [] if rows is None else [
                {"zone": k, "top_K": z.top_K, "p": z.p, "i": z.i, "d": z.d,
                 "mout_pct": z.mout_pct, "range": _range_name(z.range)}
                for k, z in enumerate(rows, start=1)],
            "used": used_zones(tops),
            "active_zone": zone_for(tops, lp.sp) if rows else 0,
            "read_at": self._zones_at[n],
            "zones_rev": self._zones_rev,
        }

    # ---- the stream (fly scans) ------------------------------------------------------

    def stream_start(self) -> int:
        sid = self.recorder.start()
        self._wake.set()
        return sid

    def stream_read(self) -> dict:
        return self.recorder.read()

    def stream_stop(self) -> dict:
        return self.recorder.stop()

    # ---- status ------------------------------------------------------------------------

    def status(self) -> Status:
        """A snapshot of what the poll thread last read. Never touches hardware."""
        lo, hi = self.setpoint_limits()
        with self._lock:
            st = Status(
                connected=self._connected,
                simulated=bool(getattr(self.backend, "simulated", True)),
                idn=self._idn, hw_error=self._hw_error,
                temperature_a_K=self._temp["A"], temperature_b_K=self._temp["B"],
                sensor_a=self._units["A"], sensor_b=self._units["B"],
                reading_a=reading_state(self._rdg["A"]) if self._rdg["A"] >= 0 else "unknown",
                reading_b=reading_state(self._rdg["B"]) if self._rdg["B"] >= 0 else "unknown",
                slope_a_K_per_min=self._slope["A"], slope_b_K_per_min=self._slope["B"],
                heater_range=HEATER_RANGES[self._range] if self._connected else "",
                heater_on=self._range > 0,
                heater_fault=HEATER_FAULTS.get(self._fault, "short" if self._fault else "none"),
                trip_temperature_K=self.trip_temperature(),
                over_temperature=self._over_temp,
                setpoint_min_K=lo, setpoint_max_K=hi,
                readings=self._readings, poll_ms=self._poll_ms,
            )
            for n in LOOPS:
                lp = self._loops[n]
                inp = lp.setup.input if lp.setup else ""
                t = self._temp.get(inp, _NAN)
                setattr(st, f"setpoint_{n}_K", lp.sp)
                setattr(st, f"input_{n}", inp)
                setattr(st, f"units_{n}", _units_name(lp.setup.units) if lp.setup else "")
                setattr(st, f"control_temperature_{n}_K", t)
                setattr(st, f"slope_{n}_K_per_min", self._slope.get(inp, _NAN))
                setattr(st, f"error_{n}_K", t - lp.sp)
                setattr(st, f"stable_{n}", lp.band.stable)
                setattr(st, f"mode_{n}", _mode_name(lp.mode))
                setattr(st, f"p_{n}", lp.pid[0])
                setattr(st, f"i_{n}", lp.pid[1])
                setattr(st, f"d_{n}", lp.pid[2])
                setattr(st, f"manual_output_{n}_pct", lp.mout)
                setattr(st, f"ramp_on_{n}", lp.ramp_on)
                setattr(st, f"ramp_rate_{n}_K_per_min", lp.ramp_rate)
                setattr(st, f"ramping_{n}", lp.rampst)
                setattr(st, f"ramp_id_{n}", lp.ramp_id)
            st.heater_1_pct = self._loops[1].output_pct
            st.output_2_on = self._loops[2].on
            st.output_2_pct = self._loops[2].output_pct
            for n in LOOPS:
                rows = self._zones[n]
                setattr(st, f"zone_{n}", zone_for([z.top_K for z in rows], self._loops[n].sp)
                        if rows else 0)
            st.zones_rev = self._zones_rev
        return st

    # ---- settings (Settings dialog / wire use these) ----------------------------------

    def get_config(self) -> Config:
        return self.cfg

    def apply_config(self) -> None:
        """Re-check after set_config edited self.cfg in place. Nothing is ever
        commanded here (the 331's own settings are not in cfg); a setpoint
        outside a NEW envelope is announced, not re-driven."""
        lo, hi = self.setpoint_limits()
        with self._lock:
            sps = {n: self._loops[n].sp for n in LOOPS}
        for n, sp in sps.items():
            if math.isfinite(sp) and not lo - 1e-9 <= sp <= hi + 1e-9:
                self._emit("warn", f"loop {n} setpoint {sp:g} K is outside the new limits "
                                   f"{lo:g}..{hi:g} K (not changed)")
        trip = self.trip_temperature()
        if math.isfinite(trip) and trip <= hi:
            # allowed (a sample may need a low trip), but then the top setpoints
            # can never be reached: the trip switches the heater off first
            self._emit("warn", f"the over-temperature trip {trip:g} K is not above the "
                               f"setpoint max {hi:g} K: setpoints near the top will trip "
                               "the heater off")
        elif not math.isfinite(trip):
            self._emit("warn", "the over-temperature trip is OFF (limits.trip_temperature_K "
                               "= 0): nothing stops a runaway in open loop")

    # ---- polling -------------------------------------------------------------------------

    def _fast(self) -> bool:
        with self._lock:
            ramping = any(lp.rampst for lp in self._loops.values())
        return ramping or self.recorder.running

    def _poll_loop(self) -> None:
        # Deadline scheduling (gotcha #34: a timed Event.wait sleeps in 15.6 ms
        # ticks on Windows).
        next_t = time.monotonic()
        while not self._stop.is_set():
            hw = self.cfg.hardware
            fast = self._fast()
            full = not fast or self._clock() - self._last_full >= float(hw.poll_s)
            self.poll_once(full=full)
            period = (max(0.02, float(hw.ramp_poll_s)) if fast
                      else max(0.05, float(hw.poll_s)))
            next_t += period
            now = time.monotonic()
            if next_t < now:                  # fell behind (slow link): do not burst
                next_t = now
            self._wake.clear()
            while (not self._stop.is_set() and not self._wake.is_set()
                   and time.monotonic() < next_t):
                time.sleep(min(0.01, max(0.0, next_t - time.monotonic())))
            if self._wake.is_set():           # a sweep / stream began: poll now
                next_t = time.monotonic()

    def poll_once(self, full: bool = True) -> None:
        """Read the instrument and update the flags.

        full=True: both inputs (K, sensor units, status bits), heater output,
        range and fault, loop 2 output, ramp status and setpoints of both
        loops -- and every settings_poll_s the stored settings too.
        full=False (fast polls during a sweep or a stream): the two
        temperatures and the ramp status only; "reached" waits for the next
        full poll."""
        with self._lock:
            gens = {n: self._loops[n].gen for n in LOOPS}
            rdg_prev = dict(self._rdg)
        t0 = self._clock()
        r = {}
        try:
            with self._hw:
                tw0 = time.time()
                r["K"] = {i: float(self.backend.read_kelvin(i)) for i in INPUTS}
                # the reading's time: the middle of the two reads (wall clock,
                # so a coordinator on another PC can line it up)
                tmid = 0.5 * (tw0 + time.time())
                # the same moment on the brain's clock, for the slope fit
                tk = 0.5 * (t0 + self._clock())
                r["rampst"] = {n: bool(self.backend.read_ramp_status(n)) for n in LOOPS}
                if full:
                    r["rdg"] = {i: int(self.backend.read_reading_status(i)) for i in INPUTS}
                    r["units"] = {i: float(self.backend.read_sensor_units(i)) for i in INPUTS}
                    r["sp"] = {n: float(self.backend.read_setpoint(n)) for n in LOOPS}
                    r["range"] = int(self.backend.read_heater_range())
                    r["fault"] = int(self.backend.read_heater_status())
                    r["htr"] = float(self.backend.read_heater_output())
                    r["l2on"] = bool(self.backend.read_loop2_enabled())
                    r["l2out"] = float(self.backend.read_loop2_output())
                    self._last_full = t0
                    if t0 - self._last_settings_read >= float(self.cfg.hardware.settings_poll_s):
                        self._read_settings(announce=True)
        except Exception as exc:
            msg = f"{type(exc).__name__}: {exc}"
            with self._lock:
                new = msg != self._hw_error
                self._hw_error = msg
                # nothing read -> nothing is known, nothing is reached
                for i in INPUTS:
                    self._temp[i] = _NAN
                    self._units[i] = _NAN
                    self._slope_fit[i].reset()
                    self._slope[i] = _NAN
                for lp in self._loops.values():
                    lp.band.reset()
            if new:
                self._emit("error", f"Lake Shore 331 read failed: {msg}")
            return

        # which readings can be trusted: the newest status bits (the last full
        # poll's on a fast poll), and a reading of exactly 0 K is never real --
        # it is what KRDG? answers for a reading the 331 cannot make
        rdg = r.get("rdg", rdg_prev)
        temps = {}
        for i in INPUTS:
            bits = max(0, rdg.get(i, 0))
            k = r["K"][i]
            temps[i] = k if (bits == 0 and math.isfinite(k) and k > 0.0) else _NAN
        self.recorder.append(tmid, (temps["A"], temps["B"]))
        # the measured rate of change: on EVERY poll (fast ones too, so a
        # sweep's slope follows at ramp_poll_s); the fit runs outside the lock
        win = max(1.0, float(self.cfg.temperature.slope_window_s))
        slopes = {}
        for i in INPUTS:
            self._slope_fit[i].add(tk, temps[i], win)
            slopes[i] = self._slope_fit[i].k_per_min(win)

        now = self._clock()
        t = self.cfg.temperature
        events = []
        with self._lock:
            recovered = bool(self._hw_error)
            self._hw_error = ""
            self._temp.update(temps)
            self._slope.update(slopes)
            self._readings += 1
            self._poll_ms = (now - t0) * 1000.0
            for n in LOOPS:
                if gens[n] == self._loops[n].gen:
                    # only a poll that STARTED after the last command may say
                    # the ramp is over (gotcha #17)
                    self._loops[n].rampst = r["rampst"][n]
            if full:
                for i in INPUTS:
                    bits = r["rdg"][i]
                    # Report an invalid input ONCE per bad stretch, not at every
                    # change of its status bits. An input with no sensor on it
                    # (found on the MO setup, 2026-12-02: input B unused) flips
                    # between "units zero" (96) and "T over range" (32) every
                    # few seconds, and logging each flip buried the log. It is
                    # announced once, then stays quiet until it reads valid
                    # again. An ERROR only when a loop that is ON controls on
                    # it (then the regulation is blind); otherwise a warning.
                    if bits and not self._rdg_bad[i]:
                        self._rdg_bad[i] = True
                        used = any(lp.on and lp.setup is not None and lp.setup.input == i
                                   for lp in self._loops.values())
                        if used:
                            events.append(("error", f"input {i}: {reading_state(bits)} "
                                                    f"(RDGST {bits}); its temperature is NaN "
                                                    f"and a loop that is ON controls on it"))
                        else:
                            events.append(("warn", f"input {i}: {reading_state(bits)} "
                                                   f"(RDGST {bits}); its temperature is NaN. "
                                                   f"No loop uses it -- no sensor connected? "
                                                   f"Not reported again until it reads valid."))
                    elif not bits and self._rdg_bad[i]:
                        self._rdg_bad[i] = False
                        events.append(("info", f"input {i}: reading valid again"))
                    self._rdg[i] = bits
                    u = r["units"][i]
                    self._units[i] = (u if not bits & (RDG_INVALID | RDG_UNITS_ZERO
                                                       | RDG_UNITS_OVER) else _NAN)
                fault = r["fault"]
                if fault and fault != self._fault:
                    events.append(("error", f"HEATER FAULT: {HEATER_FAULTS.get(fault, fault)} "
                                            "on loop 1 (HTRST). The 331 switches the heater "
                                            "off; loop 1 is NOT regulating."))
                elif not fault and self._fault:
                    events.append(("info", "heater fault cleared"))
                self._fault = fault
                if self._range > 0 and r["range"] == 0 and not fault:
                    # in zone mode the 331 itself sets the range from the table
                    why = ("zone table, or front panel?" if self._loops[1].mode == 2
                           else "front panel?")
                    events.append(("warn", f"the heater range went to OFF ({why})"))
                self._range = r["range"]
                self._loops[1].on = r["range"] > 0
                self._loops[1].output_pct = r["htr"]
                if self._loops[2].on != r["l2on"]:
                    events.append(("info", f"loop 2 output went {'ON' if r['l2on'] else 'off'}"))
                self._loops[2].on = r["l2on"]
                self._loops[2].output_pct = r["l2out"]
                for n in LOOPS:
                    lp = self._loops[n]
                    if gens[n] != lp.gen:
                        # a command arrived WHILE we were reading: these
                        # readings are older than it and must not count
                        continue
                    sp = r["sp"][n]
                    if (not lp.rampst and math.isfinite(sp)
                            and abs(sp - lp.sp) > _box_rounding(lp.sp)):
                        # changed on the FRONT PANEL: adopt it like any new
                        # setpoint -- flag cleared, generation bumped. (Not
                        # while ramping: SETP? may then report the moving
                        # setpoint, # VERIFY.)
                        events.append(("info", f"loop {n} setpoint changed on the 331: "
                                               f"{lp.sp:g} -> {sp:g} (adopted)"))
                        lp.sp = sp
                        lp.gen += 1
                        lp.band.reset()
                        continue
                    inp = lp.setup.input if lp.setup else "A"
                    tc = self._temp.get(inp, _NAN)
                    ok = (lp.on and not (n == 1 and self._fault)
                          and lp.setup is not None and lp.setup.units == 1
                          and lp.mode != 3 and not lp.rampst
                          and math.isfinite(tc) and math.isfinite(lp.sp)
                          and abs(tc - lp.sp) <= float(t.tolerance_K))
                    lp.band.update(ok, now, float(t.stable_time_s))
        for level, msg in events:
            self._emit(level, msg)
        if recovered:
            self._emit("info", "Lake Shore 331 readings recovered")
        # on EVERY poll, fast ones too: a runaway heats by up to ~20 K/min
        self._check_over_temperature()

    def _check_over_temperature(self) -> None:
        """The over-temperature trip (limits.trip_temperature_K). Called by
        the poll thread after the temperatures were stored.

        A control input above the trip while an output is on -> both outputs
        OFF now, whatever the control mode. This is the only guard in open
        loop / manual output: there the 331 drives a fixed power and never
        looks at the temperature. The trip stays active (outputs on refused)
        until the control temperature is _TRIP_HYSTERESIS_K below the trip.
        If the 331 switches an output on again by itself (zone mode sets the
        range from its table) it is switched off again at the next poll."""
        trip = self.trip_temperature()
        with self._lock:
            t, inp = self._hottest_control_input()
            was = self._over_temp
            powered = self._range > 0 or self._loops[2].on
            if not math.isfinite(trip):
                self._over_temp = False          # trip disabled
                return
            over = math.isfinite(t) and t > trip
            clear = was and math.isfinite(t) and t < trip - _TRIP_HYSTERESIS_K
            if over:
                self._over_temp = True
            elif clear:
                self._over_temp = False
        if over and powered:
            try:
                with self._hw:
                    self.backend.set_heater_range(0)
                    self.backend.set_loop2_enabled(False)
                    with self._lock:
                        self._range = 0
                        for lp in self._loops.values():
                            lp.on = False
                            lp.band.reset()
            except Exception as exc:
                # not switched off: said loudly, and tried again next poll
                self._emit("error", f"OVER-TEMPERATURE: input {inp} at {t:.2f} K is above "
                                    f"the trip {trip:g} K, and switching the heater off "
                                    f"FAILED ({type(exc).__name__}: {exc}). Switch it off "
                                    "on the 331's front panel!")
                return
            self._emit("error", f"OVER-TEMPERATURE TRIP: input {inp} at {t:.2f} K is above "
                                f"{trip:g} K (limits.trip_temperature_K). Heater range OFF "
                                f"and loop 2 OFF. Switching on is refused until it is below "
                                f"{trip - _TRIP_HYSTERESIS_K:g} K.")
        elif over and not was:
            self._emit("warn", f"input {inp} at {t:.2f} K is above the over-temperature "
                               f"trip {trip:g} K; the outputs are already off and stay "
                               f"off until it is below {trip - _TRIP_HYSTERESIS_K:g} K")
        elif clear:
            self._emit("info", f"over-temperature trip cleared: input {inp} at {t:.2f} K "
                               f"(trip {trip:g} K); the heater may be switched on again")

    # ---- internals -----------------------------------------------------------------------

    def _read_settings(self, announce: bool) -> None:
        """Caller holds _hw. Read the 331's stored settings of both loops and
        the outputs. A value that changed since the last read was changed on
        the front panel: announced (when `announce`) and adopted."""
        new = {}
        for n in LOOPS:
            new[n] = dict(setup=self.backend.read_control_setup(n),
                          mode=int(self.backend.read_mode(n)),
                          pid=tuple(float(x) for x in self.backend.read_pid(n)),
                          mout=float(self.backend.read_manual_output(n)),
                          ramp=self.backend.read_ramp(n))
        changed = []
        with self._lock:
            for n in LOOPS:
                lp, v = self._loops[n], new[n]
                if lp.setup is not None:
                    if v["setup"] != lp.setup:
                        changed.append(f"loop {n} input/units {v['setup'].input}/"
                                       f"{_units_name(v['setup'].units)}")
                    if v["mode"] != lp.mode:
                        changed.append(f"loop {n} mode {_mode_name(v['mode'])}")
                    if v["pid"] != lp.pid:
                        changed.append(f"loop {n} PID {v['pid']}")
                    if (bool(v["ramp"][0]), float(v["ramp"][1])) != (lp.ramp_on, lp.ramp_rate):
                        changed.append(f"loop {n} ramp {v['ramp']}")
                if v["setup"] != lp.setup or v["mode"] != lp.mode:
                    lp.band.reset()
                lp.setup = v["setup"]
                lp.mode = v["mode"]
                lp.pid = v["pid"]
                lp.mout = v["mout"]
                lp.ramp_on, lp.ramp_rate = bool(v["ramp"][0]), float(v["ramp"][1])
        self._last_settings_read = self._clock()
        if changed and announce:
            self._emit("info", "changed on the 331 (adopted): " + "; ".join(changed))

    def _require_connected(self) -> None:
        if not self._connected:
            raise RuntimeError("not connected to the Lake Shore 331")

    def _require_kelvin(self, n: int) -> None:
        """Caller holds _hw. A setpoint only makes sense in kelvin here."""
        self._require_connected()
        with self._lock:
            setup = self._loops[n].setup
        if setup is not None and setup.units != 1:
            raise RuntimeError(f"loop {n}'s setpoint is in {_units_name(setup.units)}, not "
                               "kelvin; choose its control input here (set_control_input "
                               "switches it to K) or change it on the front panel")

    def _emit(self, level: str, msg: str) -> None:
        self._on_event(level, msg)
