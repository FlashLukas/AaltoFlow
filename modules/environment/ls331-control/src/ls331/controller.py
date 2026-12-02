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
    (RAMP <loop>,1,<rate> then SETP): see ramp_setpoint().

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
from dataclasses import dataclass, field

from .backends.base import (HEATER_FAULTS, RDG_INVALID, RDG_UNITS_OVER, RDG_UNITS_ZERO,
                            ControlSetup, Ls331Backend, reading_state)
from .config import (CONTROL_MODES, D_RANGE, HEATER_RANGES, I_RANGE, INPUTS, LOOPS,
                     MOUT_RANGE, P_RANGE, RAMP_RATE_RANGE_K_PER_MIN, SETPOINT_UNITS,
                     Config)
from .stream import StreamRecorder

_NAN = float("nan")

#: a box setpoint that differs from ours by less than this is OUR setpoint,
#: rounded by the instrument -- not a change made on the front panel
_SETPOINT_RESOLUTION = 0.0015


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
    # loop 1 (the main heater)
    setpoint_1_K: float = _NAN
    input_1: str = ""
    units_1: str = ""
    control_temperature_1_K: float = _NAN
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
    # loop 2 (the analog output used as a second heater)
    setpoint_2_K: float = _NAN
    input_2: str = ""
    units_2: str = ""
    control_temperature_2_K: float = _NAN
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
        self._loops = {n: _LoopState() for n in LOOPS}
        self._range = 0
        self._fault = 0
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
        st = self.status()
        self._emit("info", f"connected: {self._idn}; adopted loop 1 = input "
                           f"{st.input_1} at {sps[1]:g} {st.units_1 or '?'}, "
                           f"{st.mode_1 or '?'}, heater {st.heater_range or '?'}; loop 2 = "
                           f"input {st.input_2} at {sps[2]:g} {st.units_2 or '?'}, output "
                           f"{'ON' if st.output_2_on else 'off'} (nothing commanded)")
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
        "pretending to regulate" this module must not do."""
        want = _range_index(rng)
        cap = self.max_range_index()
        r, clamped = (cap, True) if want > cap else (want, False)
        with self._hw:
            self._require_connected()
            if r > 0:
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
        """Loop 2's output (the analog output driven by the loop) on or off."""
        v = bool(on)
        with self._hw:
            self._require_connected()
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
        n, m = _loop_no(loop), _mode_index(mode)
        with self._hw:
            self._require_connected()
            self.backend.set_mode(n, m)
            with self._lock:
                self._loops[n].mode = m
                self._loops[n].band.reset()
        self._emit("info", f"loop {n} mode -> {_mode_name(m)}")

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
                heater_range=HEATER_RANGES[self._range] if self._connected else "",
                heater_on=self._range > 0,
                heater_fault=HEATER_FAULTS.get(self._fault, "short" if self._fault else "none"),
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

        now = self._clock()
        t = self.cfg.temperature
        events = []
        with self._lock:
            recovered = bool(self._hw_error)
            self._hw_error = ""
            self._temp.update(temps)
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
                    events.append(("warn", "the heater range went to OFF (front panel?)"))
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
                            and abs(sp - lp.sp) > _SETPOINT_RESOLUTION):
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
