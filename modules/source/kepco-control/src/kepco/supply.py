"""BipolarSupply: the brain between the wire and the backend.

What it does, in the order a physicist would worry about it:

  * CLAMPS every request to the safety envelope in cfg.limits (and says so with
    a warn event -- nothing is silently changed).
  * RAMPS. A new setpoint is never applied as a step: a worker thread walks the
    main channel towards it at `ramp.rate_*` per second, `ramp.step_hz` times a
    second. With a coil on the output, V = L dI/dt, so a current step would ask
    for an infinite voltage.
  * RAMPS TO ZERO BEFORE THE OUTPUT GOES OFF. The BOP's own OUTP OFF programs
    0 V / 0 A in one step (manual B.20). So "output off" means: ramp the main
    channel to 0, THEN send OUTP OFF. The same happens on shutdown (sped up so it
    ends within `safety.shutdown_ramp_s`), on a watchdog timeout, and when the
    service stops after a crash.
  * CHANGES NOTHING AT START. start() reads the mode, the setpoint, the limit
    and the output switch and adopts them (see start()); a live output stays
    live and the ramp continues from where the instrument is.
  * MEASURES V and I at `hardware.poll_hz` and publishes them live.
  * ACQUIRES for a scan: `acquire()` returns a number at once; the worker then
    waits `acquisition.settle_s` (the BIT 4886 averages its last 16 readings,
    valid ~320 ms after a change) and averages `acquisition.readings` fresh
    measurements into `sample`.
  * SWEEPS the current for a fly scan (ramp_current, 2026-10-10): softramp.py
    walks the setpoint at the asked pace (A/s) and programs every step; the
    worker measures V and I faster while it runs and records every reading
    with its time (the stream verbs). A fly scan bins by that MEASURED
    current -- with a coil it lags the programmed value by L/R. Numbered
    (ramp_id, gotcha #17); any set of the current, output off, a mode change,
    the watchdog and reaching the voltage limit stop it; it never switches
    the output on (with the output off only the stored setpoint walks).
  * DEMAGNETISES a coil's core (demag, 2026-12-03, Lukas: "option to
    demagnetize the magnet"): alternating setpoints of decaying size,
    +A, -A(1-1/N), +A(1-2/N), ... down to 0, each reached with the ordinary
    ramp and held `dwell_s`. Each reversal drives the core round a smaller
    hysteresis loop, so it ends near zero remanence instead of on the
    remanent field of the last setpoint. Numbered (demag_id); any other
    command that takes the main channel over cancels it.

THREADS (docs gotcha #1). One worker thread owns every hardware call. Setters
only change brain attributes (under `_lock`); the worker reads them, acts, and
REBUILDS the status snapshot. `status()` returns that snapshot and never talks
to the instrument, so a slow GPIB bus can never block a status request.

TWO REAL INTERFACES, ONE BRAIN (2026-12-01). The backend is either the GPIB
card (bop_gpib.py) or the ANALOG programming input driven by an NI AO
(bop_analog.py). The analog path cannot do everything, and the backend says
what it cannot through a few attributes the brain reads with getattr (the GPIB
backend and the plain simulator have none of them, so their behaviour is
unchanged):
    fixed_mode           the mode is the supply's own switch: set_mode refuses
                         any other mode
    limit_programmable   False: the limit (compliance) is the front panel's;
                         the limit setters are refused, the limit is unknown
    output_envelope()    the largest |output| the chain can program
                         (ao_limit_V x gain) -- intersected with cfg.limits
    readback             which quantities are really measured; the others
                         stay NaN (null on the wire), never faked
and read_state() may say "known": False -- the AO cannot be read back, so the
brain shows `output_unknown` until its first write.

Mode rule: the mode (current/voltage) can only be changed with the output OFF.
Switching mode with the output live would make the supply jump from regulating
one quantity to the other -- with a coil attached, exactly the step the ramp
exists to avoid.
"""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass, field

from .backends.base import BipolarSupplyBackend
from .config import Config, MODES
from .softramp import SoftRamp
from .stream import StreamRecorder

_NAN = float("nan")


@dataclass
class Status:
    """One snapshot of the supply, for status() and the wire."""

    mode: str = "current"
    output: bool = False             # output switch as commanded to the instrument
    output_request: bool = False     # what the user asked for (may still be ramping)
    current_set_A: float = 0.0       # main-channel TARGET in current mode
    voltage_set_V: float = 0.0       # main-channel TARGET in voltage mode
    current_limit_A: float = 0.0     # limit channel in voltage mode
    voltage_limit_V: float = 0.0     # limit channel (compliance) in current mode
    programmed: float = 0.0          # main channel right now (A or V, per mode)
    ramping: bool = False            # True until the output has reached its target
    ramp_enabled: bool = True
    ramp_rate_A_per_s: float = 0.0
    ramp_rate_V_per_s: float = 0.0
    voltage_V: float = _NAN          # measured, live
    current_A: float = _NAN          # measured, live
    power_W: float = _NAN            # V*I: >0 sourcing, <0 sinking (4 quadrants)
    at_limit: bool = False           # the limit channel has taken over
    acq_id: int = 0
    acquiring: bool = False
    acq_readings: int = 1
    sample: dict = field(default_factory=dict)
    connected: bool = False
    idn: str = ""
    hw_error: str = ""
    # The current SWEEP (ramp_current, fly scans). Laid over the snapshot LIVE
    # by status() (in memory, no hardware). ramp_id = the newest sweep started;
    # the sweep is over when ramp_id is yours and `ramping` (above, which a
    # running sweep keeps True) is False. sweep_target_A / sweep_rate_A_per_s
    # are the sweep's own -- the ordinary ramp rate above is not changed.
    sweeping: bool = False
    ramp_id: int = 0
    sweep_target_A: float = _NAN
    sweep_rate_A_per_s: float = _NAN
    # The analog interface (bop_analog.py): the programming input cannot be
    # read back, so after start the brain does not KNOW what the output is
    # (it assumes 0) until it has written the first value itself.
    output_unknown: bool = False
    interface: str = "gpib"          # "gpib" or "analog" (sim: what it simulates)
    # DEMAGNETISE (demag): demag_id = the newest run started; it is over when
    # demag_id is yours and `demagnetising` is False. demag_result says how it
    # ended: "OK", or "cancelled: <why>" ("" = none run yet).
    demagnetising: bool = False
    demag_id: int = 0
    demag_step: int = 0              # setpoints done so far
    demag_steps: int = 0             # setpoints in this run (incl. the final 0)
    demag_result: str = ""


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


class BipolarSupply:
    def __init__(self, backend: BipolarSupplyBackend, cfg: Config | None = None,
                 clock=time.monotonic):
        self.backend = backend
        self.cfg = cfg or Config()
        # what this backend can do (see the module docstring); GPIB defaults
        self._fixed_mode = getattr(backend, "fixed_mode", None)
        self._limit_prog = bool(getattr(backend, "limit_programmable", True))
        env = getattr(backend, "output_envelope", None)
        self._envelope = dict(env()) if callable(env) else {}
        rb = getattr(backend, "readback", None)
        self.readback = dict(rb) if isinstance(rb, dict) else {"current": True,
                                                               "voltage": True}
        self.interface = "analog" if self._fixed_mode is not None else "gpib"
        self._out_unknown = False
        self._clock = clock
        self._hw = threading.RLock()       # serialises EVERY backend call
        self._lock = threading.Lock()      # guards the attributes below + snapshot

        o = self.cfg.output
        # ---- what the user asked for (setters write these) -------------------
        self._mode = o.mode if o.mode in MODES else "current"
        if self._fixed_mode is not None:
            self._mode = self._fixed_mode  # the supply's switch, not the .ini
        self._out_req = False              # replaced by what start() finds
        self._kill = False                 # output_off_now() pending
        # The lost-client watchdog guards an output that a client of THIS
        # service drove. An output ADOPTED live at start was energised by
        # somebody else (a previous session, clMag-control): if the watchdog
        # were armed from the start, a service left running with nobody
        # talking to it would ramp that coil to zero on its own -- a change
        # nobody asked for. So it arms on set_output(True) / set_current /
        # set_voltage, i.e. once a client has taken charge of the output.
        self._wd_armed = False
        self._i_set = self._v_set = 0.0
        self._i_lim = self._v_lim = 0.0
        # ---- what the worker has applied to the instrument (worker only) -----
        self._mode_hw: str | None = None
        self._out_hw = False
        self._prog = 0.0                   # main channel as programmed now
        self._lim_hw: float | None = None  # limit channel as programmed now
        self._t_step: float | None = None
        self._t_meas = -1e9
        self._zero_hold = 0.0              # time spent at 0 before OUTP OFF
        # ---- measurements + acquisition (under _lock) ------------------------
        self._v_meas = _NAN
        self._i_meas = _NAN
        self._acq_id = 0
        self._acq: dict | None = None
        self._sample: dict = {}
        # ---- demagnetise (demag; the worker walks it, see _tick_demag) -------
        self._demag: dict | None = None    # the running sequence, or None
        self._demag_id = 0
        self._demag_result = ""
        self._demag_last = (0, 0)          # (step, steps) of the last run
        # ---- bookkeeping ------------------------------------------------------
        self._connected = False
        self._idn = ""
        self._hw_error = ""
        self._last_err_emit = -1e9
        self._last_touch = self._clock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        # replaced by the service / GUI to forward events; default = no-op
        self._on_event = lambda level, msg: None

        # THE CURRENT SWEEP (suite_common/softramp.py, copied as softramp.py).
        # The walk runs on its own thread and calls _sweep_step every
        # 1/ramp.step_hz s; each value is computed from the elapsed time, so a
        # slow GPIB write does not slow the sweep down. _sweep_last = the value
        # the sweep last PROGRAMMED (NaN: it has not programmed, see _sweep_step).
        self._sweep_last = _NAN
        self._sweep = SoftRamp(self._sweep_step, lambda: self._i_set,
                               limits=self.current_range,
                               dt_s=1.0 / max(1.0, float(self.cfg.ramp.step_hz)),
                               on_done=self._sweep_done, channel="commanded",
                               name="kepco-sweep")
        # THE STREAM (fly scans): every V/I measurement the worker takes, with
        # its time and the value programmed at that moment. Recording only
        # while a stream is started.
        self.recorder = StreamRecorder(["current", "voltage", "programmed"])

        # initial setpoints from the config, clamped (quietly: nobody asked yet)
        self._i_set = self._clamp_i(o.current_A)[0]
        self._v_set = self._clamp_v(o.voltage_V)[0]
        self._i_lim = self._clamp_ilim(o.current_limit_A)[0]
        self._v_lim = self._clamp_vlim(o.voltage_limit_V)[0]
        self._sanitise_ramp()
        self._snapshot = self._build_snapshot()

    # ---- lifecycle -----------------------------------------------------------

    def start(self, poll: bool = True) -> None:
        """Open the instrument, READ its state and ADOPT it, start the worker.
        `poll=False` skips the thread so a test can drive `step()` by hand.

        Nothing is written that changes the BOP (Lukas, 2026-09-27: "read the
        instrument state on startup, not change anything"). This matters here
        more than anywhere: the BOP may be driving a coil at several amperes --
        it is the same physical unit clMag-control drives -- and switching it
        off, re-programming it or changing its mode would put a step on that
        coil. So the mode, the main setpoint, the limit and the output switch
        are taken over exactly as found; a live output stays live, at the value
        it has, and the software ramp continues from there when a user asks
        for a new setpoint."""
        with self._hw:
            self.backend.open()
            self._idn = self.backend.idn()
            try:
                found = self.backend.read_state()
            except Exception as exc:
                # Without the state we cannot know whether a coil is energised,
                # so taking control would be guessing. Refuse, and say why.
                # (backend.close() is NOT called: it sends OUTP OFF.)
                # But DO let go of the connection and the address claim
                # (hwlock), without writing, if the backend can: otherwise a
                # GUI or test that survives this error keeps the BOP "busy"
                # for every other service until the process exits.
                disconnect = getattr(self.backend, "disconnect", None)
                if callable(disconnect):
                    try:
                        disconnect()
                    except Exception:
                        pass
                raise RuntimeError(f"could not read the supply's state at start "
                                   f"({type(exc).__name__}: {exc}); not taking "
                                   f"control of an instrument in an unknown state") from exc
            self._adopt(found)
        self._connected = True
        self._last_touch = self._clock()
        self._t_step = None
        with self._lock:
            self._snapshot = self._build_snapshot()
        main = self._prog if self._out_hw else (
            self._i_set if self._mode == "current" else self._v_set)
        unit = "A" if self._mode == "current" else "V"
        lim_txt = (f"voltage limit {self._v_lim:g} V" if self._mode == "current"
                   else f"current limit {self._i_lim:g} A")
        if not self._limit_prog:
            lim_txt = "limit on the supply's front panel (not known here)"
        if self._out_unknown:
            # say it in words: an analog output that cannot be read back
            self._emit("warn", f"the {self._mode} on the programming input cannot "
                               f"be read back: assumed 0 until the first setpoint "
                               f"is written (output_unknown)")
        self._emit("info", f"connected: {self._idn or 'Kepco BOP'}; found {self._mode} "
                           f"mode, output {'ON' if self._out_hw else 'OFF'}, "
                           f"setpoint {main:g} {unit}, {lim_txt} -- adopted, "
                           f"nothing changed")
        if poll:
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="kepco-worker",
                                            daemon=True)
            self._thread.start()

    def _adopt(self, found: dict) -> None:
        """Take the instrument's state as the brain's own (called with _hw held,
        before the worker exists). After this, the worker sees nothing to do:
        mode, limit and main channel all equal what is already programmed, so
        its first step writes nothing.

        The found values are adopted UNCLAMPED. Clamping them into cfg.limits
        would make the worker ramp the output to the clamped value at once --
        a change nobody asked for. An out-of-envelope value is reported with a
        warn event instead; the next setpoint a user sends is clamped as usual."""
        mode = str(found.get("mode", "")).strip().lower()
        if mode not in MODES:
            raise RuntimeError(f"the supply reported an unknown mode {mode!r}")
        out = bool(found.get("output", False))
        prog_v = float(found.get("voltage_V", 0.0))
        prog_i = float(found.get("current_A", 0.0))
        # 4.1.1.1: the mode's own quantity is the main channel; the other one
        # is the limit, used as an ABSOLUTE value
        main, limit = (prog_i, abs(prog_v)) if mode == "current" else (prog_v, abs(prog_i))
        # the limit may be UNKNOWN (NaN) when software cannot set or read it
        # (analog programming: the front panel's limit controls)
        if not math.isfinite(main) or (self._limit_prog and not math.isfinite(limit)):
            raise RuntimeError(f"the supply reported non-finite setpoints "
                               f"(VOLT {prog_v!r}, CURR {prog_i!r})")
        if not math.isfinite(limit):
            limit = _NAN
        # "known": False = the main value is an ASSUMPTION (analog: an NI AO
        # cannot be read back); shown as output_unknown until the first write
        self._out_unknown = not bool(found.get("known", True))
        o = self.cfg.output
        with self._lock:
            self._mode = mode
            self._out_req = out            # a live output stays live
            if mode == "current":
                self._i_set, self._v_lim = main, limit
            else:
                self._v_set, self._i_lim = main, limit
            if not self._limit_prog:
                # neither limit is ours to know (front panel): null, not a guess
                self._v_lim = self._i_lim = _NAN
        # what is ON the instrument (worker-only attributes; no worker yet)
        self._mode_hw = mode
        self._out_hw = out
        # With the output OFF the BOP drives 0 whatever is programmed (B.20),
        # and our next OUTP ON programs 0 first anyway -- so the ramp starts
        # from 0. With the output ON the ramp continues from the found value.
        self._prog = main if out else 0.0
        self._lim_hw = limit
        # mirror into the config, so get_config / Save config show the truth
        o.mode = mode
        if mode == "current":
            o.current_A = main
            if math.isfinite(limit):       # an unknown limit is not saved as nan
                o.voltage_limit_V = limit
        else:
            o.voltage_V = main
            if math.isfinite(limit):
                o.current_limit_A = limit
        # say so if the found state sits outside our safety envelope
        if mode == "current":
            checks = [("current", main, "A", *self.current_range()),
                      ("voltage limit", limit, "V", 0.0, self.voltage_limit_max())]
        else:
            checks = [("voltage", main, "V", *self.voltage_range()),
                      ("current limit", limit, "A", 0.0, self.current_limit_max())]
        for what, val, unit, lo, hi in checks:
            if val < lo or val > hi:
                self._emit("warn", f"found {what} {val:g} {unit} outside the "
                                   f"envelope {lo:g}..{hi:g} {unit}; left as it "
                                   f"is (the next setpoint is clamped)")

    def shutdown(self, keep_outputs: bool = False) -> None:
        """Ramp to zero, output off, disconnect. Safe to call more than once and
        from a crash handler. The ramp is sped up (never slowed) so it ends
        within `safety.shutdown_ramp_s` -- the launcher kills a service that
        takes more than 8 s to exit, and a kill mid-ramp would leave the output
        live.

        keep_outputs=True is a RESTART for a code update (Lukas 2026-10-06):
        no ramp, no OUTP OFF -- the worker stops (so a ramp in progress stops
        where it is) and the BOP is disconnected and its address released; the
        next start adopts the output as it is."""
        # no sweep step may follow (stopped BEFORE any lock it may wait for)
        self._sweep.stop()
        self._cancel_demag("shutdown")
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=2.0)
        self._thread = None
        was = self._connected
        try:
            if was and not keep_outputs:
                self._ramp_down_blocking()
        finally:
            try:
                with self._hw:
                    self.backend.close(output_off=not keep_outputs)
            finally:
                self._connected = False
                if not keep_outputs:
                    self._out_hw = False
                with self._lock:
                    if not keep_outputs:
                        self._out_req = False
                    self._acq = None
                    self._snapshot = self._build_snapshot()
                if was:
                    self._emit("info", "disconnected, output left as it is (restart)"
                               if keep_outputs else "output off, disconnected")

    # ---- limits (live, also used by describe) ---------------------------------

    @property
    def mode(self) -> str:
        """The mode as last SET (the snapshot may lag it by one worker step)."""
        return self._mode

    def current_range(self) -> tuple[float, float]:
        lim = self.cfg.limits
        return self._in_envelope("current", float(lim.current_min_A),
                                 float(lim.current_max_A))

    def voltage_range(self) -> tuple[float, float]:
        lim = self.cfg.limits
        return self._in_envelope("voltage", float(lim.voltage_min_V),
                                 float(lim.voltage_max_V))

    def _in_envelope(self, quantity: str, lo: float, hi: float) -> tuple[float, float]:
        """cfg.limits narrowed to what the interface can program at all
        (analog: +-ao_limit_V x gain), i.e. min(supply limit, chain limit)."""
        span = self._envelope.get(quantity)
        if span is None:
            return lo, hi
        span = abs(float(span))
        lo, hi = max(lo, -span), min(hi, span)
        if lo > hi:                        # cfg.limits entirely outside the chain
            lo = hi = max(-span, min(span, 0.0))
        return lo, hi

    def current_limit_max(self) -> float:
        lo, hi = self.current_range()
        return max(abs(lo), abs(hi))

    def voltage_limit_max(self) -> float:
        lo, hi = self.voltage_range()
        return max(abs(lo), abs(hi))

    # ---- setters: clamp, store in brain attributes, mirror into cfg ----------

    def set_mode(self, mode: str) -> None:
        mode = str(mode).strip().lower()
        if mode in ("curr", "i"):
            mode = "current"
        if mode in ("volt", "v"):
            mode = "voltage"
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}, got {mode!r}")
        if self._fixed_mode is not None and mode != self._fixed_mode:
            # analog programming: the mode is the supply's own switch
            from .backends.bop_analog import _mode_refusal
            raise ValueError(_mode_refusal(self._fixed_mode))
        if mode != self._mode:
            self._stop_sweep("a mode change")
            self._cancel_demag("a mode change")
        with self._lock:
            if mode == self._mode:
                return
            if self._out_req or self._out_hw:
                raise ValueError("switch the output off before changing mode "
                                 "(a live mode change is a step on the load)")
            self._mode = mode
        self.cfg.output.mode = mode
        self._emit("info", f"{mode} mode")

    def set_output(self, on: bool) -> None:
        on = bool(on)
        if not on:
            # switching off takes the knob over: the sweep must not keep
            # programming while the worker ramps the output down
            self._stop_sweep("output off")
            self._cancel_demag("output off")
        with self._lock:
            self._out_req = on
            if on:
                self._wd_armed = True      # a client now owns this output
        if on:
            self._emit("info", "output ON requested: ramping to the setpoint")
        else:
            self._emit("info", "output OFF requested: ramping to zero first")

    def output_off(self) -> None:
        """Output OFF the gentle way: ramp to zero, then switch off. Same as
        set_output(False); a name of its own because over the wire it is the
        SAFETY verb a viewer may always send (net/service.py, control) --
        set_output can also switch the output ON."""
        self.set_output(False)

    def output_off_now(self) -> None:
        """EMERGENCY: OUTP OFF without ramping. On the BOP that programs 0 V /
        0 A in one step -- with a coil attached the supply then has to absorb
        the coil's energy. Use the normal `set_output(False)` unless the ramp
        itself is the problem."""
        self._stop_sweep("output off NOW")
        self._cancel_demag("output off NOW")
        with self._lock:
            self._kill = True
            self._out_req = False
        self._emit("warn", "output OFF NOW (no ramp)")

    def set_current(self, amps: float) -> None:
        """The output current -- current mode only (in voltage mode the current
        is the LIMIT channel: use set_current_limit)."""
        amps = _finite(amps, "current")
        if self._mode != "current":
            raise ValueError("set_current needs current mode; in voltage mode "
                             "the current is the limit: use set_current_limit")
        # a set takes the knob over from a sweep (stopped BEFORE the locks
        # below, which a sweep step may be waiting for); the ordinary ramp then
        # walks from where the sweep got to
        self._stop_sweep("a current set")
        self._cancel_demag("a current set")
        value, clamped = self._clamp_i(amps)
        with self._lock:
            self._i_set = value
            self._wd_armed = True          # a client now drives the output
        self.cfg.output.current_A = value
        lo, hi = self.current_range()
        self._report("current", value, "A", clamped, lo, hi)

    def set_voltage(self, volts: float) -> None:
        """The output voltage -- voltage mode only."""
        volts = _finite(volts, "voltage")
        if self._mode != "voltage":
            raise ValueError("set_voltage needs voltage mode; in current mode "
                             "the voltage is the limit: use set_voltage_limit")
        self._cancel_demag("a voltage set")
        value, clamped = self._clamp_v(volts)
        with self._lock:
            self._v_set = value
            self._wd_armed = True          # a client now drives the output
        self.cfg.output.voltage_V = value
        lo, hi = self.voltage_range()
        self._report("voltage", value, "V", clamped, lo, hi)

    def set_voltage_limit(self, volts: float) -> None:
        """Compliance in current mode: the most voltage the supply may apply to
        push the current (absolute value, both polarities)."""
        self._refuse_limit("voltage")
        value, clamped = self._clamp_vlim(_finite(volts, "voltage limit"))
        with self._lock:
            self._v_lim = value
        self.cfg.output.voltage_limit_V = value
        self._report("voltage limit", value, "V", clamped, 0.0, self.voltage_limit_max())

    def set_current_limit(self, amps: float) -> None:
        """Current limit in voltage mode (absolute value, both polarities)."""
        self._refuse_limit("current")
        value, clamped = self._clamp_ilim(_finite(amps, "current limit"))
        with self._lock:
            self._i_lim = value
        self.cfg.output.current_limit_A = value
        self._report("current limit", value, "A", clamped, 0.0, self.current_limit_max())

    def _refuse_limit(self, quantity: str) -> None:
        if not self._limit_prog:
            raise ValueError(f"the {quantity} limit is set with the supply's front-"
                             f"panel limit control: the analog programming input "
                             f"cannot set it")

    def set_ramp(self, rate_A_per_s: float | None = None,
                 rate_V_per_s: float | None = None,
                 enabled: bool | None = None) -> None:
        r, lim = self.cfg.ramp, self.cfg.limits
        if rate_A_per_s is not None:
            v, c = _clamp(_finite(rate_A_per_s, "rate"), 1e-6, lim.rate_max_A_per_s)
            r.rate_A_per_s = v
            self._report("current ramp rate", v, "A/s", c, 1e-6, lim.rate_max_A_per_s)
        if rate_V_per_s is not None:
            v, c = _clamp(_finite(rate_V_per_s, "rate"), 1e-6, lim.rate_max_V_per_s)
            r.rate_V_per_s = v
            self._report("voltage ramp rate", v, "V/s", c, 1e-6, lim.rate_max_V_per_s)
        if enabled is not None:
            r.enabled = bool(enabled)
            self._emit("warn" if not r.enabled else "info",
                       "ramp " + ("ON" if r.enabled else
                                  "OFF: setpoints are applied as steps"))

    def set_acquisition(self, readings: int) -> None:
        v = int(_clamp(int(readings), 1, 1000)[0])
        self.cfg.acquisition.readings = v
        self._emit("info", f"acquire averages {v} readings")

    def touch(self) -> None:
        """A client is alive (the service calls this on every command). Feeds
        the lost-client watchdog."""
        self._last_touch = self._clock()

    # ---- the current SWEEP (fly scans) ------------------------------------------

    def ramp_current(self, amps: float, rate_A_per_s: float) -> int:
        """SWEEP the current to `amps` at `rate_A_per_s`; returns the sweep's
        number. Current mode only. The target is clamped to the envelope and
        the rate to limits.sweep_rate_min_A_per_s .. rate_max_A_per_s, each with
        a warning, like every setter here.

        It never switches the output on. With the output ON the sweep starts
        from what is programmed NOW (a running ordinary ramp is taken over
        where it is) and programs every step; with the output OFF only the
        stored setpoint walks (switching on later ramps to it as usual)."""
        amps = _finite(amps, "current")
        rate = abs(_finite(rate_A_per_s, "rate"))
        if not rate > 0:
            raise ValueError("rate must be > 0")
        if self._mode != "current":
            raise ValueError("ramp_current needs current mode")
        lim = self.cfg.limits
        lo_r, hi_r = sorted((float(lim.sweep_rate_min_A_per_s), float(lim.rate_max_A_per_s)))
        r, rclamped = _clamp(rate, lo_r, hi_r)
        value, clamped = self._clamp_i(amps)
        # a running sweep is replaced from wherever it got to: stop it first
        self._sweep.stop()
        self._cancel_demag("a current sweep")
        with self._hw:
            with self._lock:
                live = self._out_req and self._out_hw and self._mode_hw == "current"
                start = self._prog if live else self._i_set
                # the sweep may program only while the output is live and
                # nobody else has moved it (see _sweep_step)
                self._sweep_last = start if live else _NAN
                self._wd_armed = True          # a client now drives the output
        rid = self._sweep.start(value, r, start=start)
        if clamped or rclamped:
            self._emit("warn", f"sweep clamped to {value:g} A at {r:g} A/s "
                               f"(limits {self.current_range()[0]:g}..{self.current_range()[1]:g} A, "
                               f"{lo_r:g}..{hi_r:g} A/s)")
        self._emit("info", f"current sweep #{rid}: {start:g} -> {value:g} A at {r:g} A/s"
                   + ("" if live else " (output OFF: only the setpoint walks)"))
        return rid

    def ramp_stop(self) -> bool:
        """End a sweep WHERE IT IS: the setpoint stays at the value reached
        (a scan's Abort; a safety verb). True if one was running."""
        was = self._sweep.stop()
        if was:
            self._emit("info", f"current sweep stopped at {self._i_set:g} A")
        return was

    # the stream verbs: the worker's V/I measurements
    def stream_start(self) -> int:
        return self.recorder.start()

    def stream_read(self) -> dict:
        return self.recorder.read()

    def stream_stop(self) -> dict:
        return self.recorder.stop()

    def _stop_sweep(self, why: str) -> None:
        """Stop a running sweep because `why` takes the knob over. Called
        WITHOUT any lock held: stop() waits for the step in progress, and that
        step may be waiting for the hardware lock."""
        if self._sweep.stop():
            self._emit("info", f"current sweep stopped by {why} at {self._i_set:g} A")

    def _sweep_step(self, amps: float) -> None:
        """One step of the sweep, on the sweep's thread. The setpoint always
        follows; the instrument is PROGRAMMED only while the output is live
        AND the main channel still holds the value this sweep programmed last.
        That second condition is what keeps a coil safe: if the worker moved
        the output meanwhile (switching it on, ramping it down) a direct write
        would be a STEP from the worker's value to the sweep's -- instead the
        sweep then only moves the setpoint and the worker's ordinary ramp
        follows it at its own rate. Quiet: no event per step."""
        with self._hw:
            with self._lock:
                if self._mode != "current":
                    raise RuntimeError("the mode is no longer current")
                self._i_set = float(amps)
                live = self._out_req and self._out_hw and self._mode_hw == "current"
            if live and self._prog == self._sweep_last:
                self._program_main(float(amps))
                self._sweep_last = float(amps)
            else:
                self._sweep_last = _NAN        # not ours any more: never step
            # Rebuild the snapshot NOW, from the brain's attributes, as the
            # worker does (a full rebuild under the same lock, not an edit, so
            # gotcha #1's lost update cannot happen). Without it the frame
            # after the LAST step would still show the value before it, and
            # status() -- "sweep over, not ramping" -- would report a finished
            # sweep with a stale setpoint for up to one worker period.
            with self._lock:
                self._snapshot = self._build_snapshot()

    def _sweep_done(self, rid: int, reason: str) -> None:
        self.cfg.output.current_A = self._i_set   # get_config shows the truth
        if reason == "done":
            self._emit("info", f"current sweep #{rid} done at {self._i_set:g} A")
        elif reason.startswith("error"):
            self._emit("error", f"current sweep #{rid} ended: {reason}")

    # ---- demagnetise -------------------------------------------------------------

    def demag_sequence(self, amplitude: float, steps: int) -> list[float]:
        """The setpoints of a demag run: `steps` alternating values whose size
        falls LINEARLY from `amplitude` (the same law clMag-control uses), then
        0. Linear rather than geometric: the last reversals are still a fair
        fraction of the first, so the core is walked down through many small
        loops instead of jumping to zero from a large one."""
        a = abs(float(amplitude))
        n = int(steps)
        return [a * (1.0 - k / n) * (1.0 if k % 2 == 0 else -1.0)
                for k in range(n)] + [0.0]

    def demag(self, amplitude: float, steps: int = 20, dwell_s: float = 0.5) -> int:
        """Demagnetise: walk the main channel through decaying alternating
        setpoints down to 0 (see demag_sequence); returns the run's number at
        once. `amplitude` is in the MODE's unit (A in current mode, V in
        voltage mode) and is clamped to the envelope with a warning. Each
        setpoint is reached with the ordinary ramp (ramp.rate_*), then held
        `dwell_s` -- a coil's current lags the programmed value by L/R, and
        the core must actually get there for the reversal to count.

        Switches the output ON if it is off (a demag drives the coil -- that
        is the point), and back OFF at the end in that case; an output that
        was on stays on, at 0. Any set of the main channel, output off, a
        sweep, a mode change, the watchdog or shutdown cancels it
        (demag_result "cancelled: ..."); demag_abort cancels it and ramps to 0."""
        amp = abs(_finite(amplitude, "amplitude"))
        n = int(steps)
        if not 2 <= n <= 200:
            raise ValueError(f"steps must be 2..200, got {steps!r}")
        dwell = _finite(dwell_s, "dwell_s")
        if not 0.0 <= dwell <= 10.0:
            raise ValueError(f"dwell_s must be 0..10 s, got {dwell_s!r}")
        if not self._connected:
            raise ValueError("not connected")
        mode = self._mode
        lo, hi = self.current_range() if mode == "current" else self.voltage_range()
        # the sequence swings BOTH ways: the smaller side of the envelope rules
        amax = min(abs(lo), abs(hi))
        unit = "A" if mode == "current" else "V"
        if not amp > 0:
            raise ValueError("amplitude must be > 0")
        if amax <= 0:
            raise ValueError(f"the {mode} envelope {lo:g}..{hi:g} {unit} does not "
                             f"allow both polarities")
        clamped = amp > amax
        amp = min(amp, amax)
        seq = self.demag_sequence(amp, n)
        # a running sweep or demag gives way (stopped BEFORE taking the lock)
        self._stop_sweep("demagnetise")
        self._cancel_demag("a new demagnetise")
        with self._lock:
            self._demag_id += 1
            rid = self._demag_id
            self._demag = {"id": rid, "seq": seq, "i": 0, "dwell": dwell,
                           "t": None, "mode": mode, "was_on": bool(self._out_req)}
            self._demag_result = "running"
            self._set_main_locked(mode, seq[0])
            self._out_req = True
            self._wd_armed = True          # a client now drives the output
        if clamped:
            self._emit("warn", f"demag amplitude clamped to {amp:g} {unit} "
                               f"(envelope {lo:g}..{hi:g} {unit})")
        self._emit("info", f"demagnetise #{rid}: from {amp:g} {unit}, {len(seq)} "
                           f"setpoints, {dwell:g} s each")
        return rid

    def demag_abort(self) -> bool:
        """Stop a demag and ramp the main channel to 0 (the output stays as it
        is). A SAFETY verb: it only takes the field away. True if one ran."""
        with self._lock:
            d = self._demag
        if d is None:
            return False
        self._cancel_demag("aborted")
        with self._lock:
            self._set_main_locked(d["mode"], 0.0)
        self._sync_cfg_main()
        return True

    def _set_main_locked(self, mode: str, value: float) -> None:
        """The main-channel TARGET (called with _lock held)."""
        if mode == "current":
            self._i_set = float(value)
        else:
            self._v_set = float(value)

    def _sync_cfg_main(self) -> None:
        """Mirror the main target into cfg, so get_config shows the truth."""
        if self._mode == "current":
            self.cfg.output.current_A = self._i_set
        else:
            self.cfg.output.voltage_V = self._v_set

    def _cancel_demag(self, why: str) -> None:
        """End a running demag because `why` takes the main channel over. The
        target is left where the caller puts it. Takes _lock itself: call it
        WITHOUT the lock held."""
        with self._lock:
            d = self._demag
            if d is None:
                return
            self._demag = None
            self._demag_last = (d["i"], len(d["seq"]))
            self._demag_result = f"cancelled: {why}"
        self._emit("warn", f"demagnetise #{d['id']} cancelled by {why} "
                           f"(after {d['i']} of {len(d['seq'])} setpoints)")

    def _tick_demag(self, now: float) -> None:
        """Worker: advance a running demag. The next setpoint is given only
        once the ramp has ARRIVED at this one (output live, programmed ==
        target) and it has been held `dwell` seconds."""
        done = None
        with self._lock:
            d = self._demag
            if d is None:
                return
            goal = d["seq"][d["i"]]
            if not (self._out_hw and self._prog == goal and self._mode == d["mode"]):
                d["t"] = None              # still ramping (or switching on)
                return
            if d["t"] is None:
                d["t"] = now               # arrived: start the dwell
                return
            if now - d["t"] < d["dwell"] - 1e-9:
                return
            d["i"] += 1
            d["t"] = None
            if d["i"] < len(d["seq"]):
                self._set_main_locked(d["mode"], d["seq"][d["i"]])
                return
            # finished: the last setpoint was 0
            self._demag = None
            self._demag_last = (d["i"], len(d["seq"]))
            self._demag_result = "OK"
            if not d["was_on"]:
                self._out_req = False      # it was off: switch it off again
            done = d
        self._sync_cfg_main()
        self._emit("info", f"demagnetise #{done['id']} done: at 0"
                   + ("" if done["was_on"] else ", output off again"))

    # ---- acquisition -----------------------------------------------------------

    def acquire(self) -> int:
        """Start an acquisition; returns its number at once. Only measurements
        that START `settle_s` after this call count, so the average never
        includes a reading from before the trigger (gotcha #17)."""
        if not self._connected:
            raise ValueError("not connected")
        a = self.cfg.acquisition
        with self._lock:
            # id and "acquiring" change TOGETHER, under the lock, so no status
            # snapshot can show the new id with a stale "not acquiring".
            self._acq_id += 1
            self._acq = {"id": self._acq_id,
                         "t0": self._clock() + max(0.0, float(a.settle_s)),
                         "want": max(1, int(a.readings)), "v": [], "i": [],
                         "ramping": False}
            # The snapshot is NOT touched here (gotcha #1): the worker's next
            # rebuild (<= 1/step_hz later) shows id + busy together. A scan
            # waits for THIS id (target_key), so it cannot read a stale frame.
            return self._acq_id

    def get_sample(self) -> dict:
        with self._lock:
            return dict(self._sample)

    # ---- status ------------------------------------------------------------------

    def status(self) -> Status:
        """The latest snapshot built by the worker. Never touches hardware.

        The sweep's fields are laid over it LIVE (in memory): the snapshot is
        rebuilt only at step_hz, and a fly scan waiting for the end of a sweep
        should not see a frame from before it started."""
        r = self._sweep.status()
        with self._lock:
            s = self._snapshot
            st = Status(**{**s.__dict__, "sample": dict(s.sample)})
        st.sweeping = bool(r["ramping"])
        st.ramping = bool(st.ramping or r["ramping"])
        st.ramp_id = int(r["ramp_id"])
        st.sweep_target_A = _NAN if r["ramp_target"] is None else float(r["ramp_target"])
        st.sweep_rate_A_per_s = _NAN if r["ramp_rate"] is None else float(r["ramp_rate"])
        return st

    def get_config(self) -> Config:
        return self.cfg

    def apply_config(self) -> None:
        """Re-read cfg (edited IN PLACE by set_config / the Settings dialog):
        re-clamp every setpoint to the possibly new limits and adopt it."""
        self._adopt_analog_settings()
        o = self.cfg.output
        if o.mode != self._mode:
            try:
                self.set_mode(o.mode)
            except ValueError as exc:
                self._emit("warn", f"mode not changed: {exc}")
                o.mode = self._mode
        self._sanitise_ramp()
        if self._mode == "current":
            self.set_current(o.current_A)
        else:
            self.set_voltage(o.voltage_V)
        # the other mode's setpoint is stored (clamped) for when it is selected
        with self._lock:
            if self._mode == "current":
                self._v_set = self._clamp_v(o.voltage_V)[0]
            else:
                self._i_set = self._clamp_i(o.current_A)[0]
        if self._limit_prog:               # analog: the front panel's, not ours
            self.set_voltage_limit(o.voltage_limit_V)
            self.set_current_limit(o.current_limit_A)

    def _adopt_analog_settings(self) -> None:
        """Analog path only: follow a changed hardware.analog_mode / gain.

        The mode is the BOP's own switch; hardware.analog_mode tells this
        service where it is. If the user flips the switch and says so in
        Settings, the service must follow, or the GUI keeps offering the old
        mode -- and, worse, a backend reading the edited config would scale a
        current with the voltage gain. So: the backend keeps its own copy
        (bop_analog.py) and takes the new values here, ONLY while the output
        rests at 0 -- the change itself writes nothing, but a new gain under
        a live output would be a step. Channels / clamp / driver need a
        restart (the DAQmx tasks were made with them); that is said, not done.
        """
        reconf = getattr(self.backend, "reconfigure", None)
        bhw = getattr(self.backend, "hw", None)
        if self.interface != "analog" or not callable(reconf) or bhw is None:
            return
        from . import analog_chain as chain
        hw = self.cfg.hardware
        changed = [k for k in chain.LIVE_FIELDS if getattr(hw, k) != getattr(bhw, k)]
        later = [k for k in chain.RESTART_FIELDS if getattr(hw, k) != getattr(bhw, k)]
        if later and later != getattr(self, "_restart_noted", None):
            self._emit("info", "takes effect when the service is restarted: "
                       + ", ".join(f"hardware.{k}" for k in later))
        self._restart_noted = later
        if not changed:
            return

        def restore(why: str) -> None:
            for k in chain.LIVE_FIELDS:
                setattr(hw, k, getattr(bhw, k))
            self._emit("warn", f"analog settings not changed ({why}); still "
                       f"{self._fixed_mode} mode, as before")

        with self._lock:
            at_rest = (not self._out_req and not self._out_hw
                       and abs(self._prog) < 1e-12 and not self._sweep.running)
        if not at_rest:
            restore("switch the output off first: a new mode or gain under a "
                    "live output would be a step")
            return
        old_mode = self._fixed_mode
        with self._hw:                         # no worker step in between
            try:
                reconf(hw)
            except ValueError as exc:
                restore(str(exc))
                return
            env = getattr(self.backend, "output_envelope", None)
            rb = getattr(self.backend, "readback", None)
            with self._lock:
                self._fixed_mode = self.backend.fixed_mode
                self._mode = self._mode_hw = self._fixed_mode
                self._envelope = dict(env()) if callable(env) else {}
                if isinstance(rb, dict):
                    self.readback = dict(rb)
                self._i_set = self._clamp_i(self._i_set)[0]
                self._v_set = self._clamp_v(self._v_set)[0]
        self.cfg.output.mode = self._fixed_mode
        if self._fixed_mode != old_mode:
            self._emit("info", f"now in {self._fixed_mode} mode (hardware.analog_mode: "
                       f"the supply's own switch)")
        else:
            self._emit("info", "analog programming gain updated")

    # ---- the worker ------------------------------------------------------------

    def _loop(self) -> None:
        while not self._stop.is_set():
            t = self._clock()
            try:
                self.step()
            except Exception as exc:          # never let the worker die
                self._report_hw_error(exc)
            period = 1.0 / max(1.0, float(self.cfg.ramp.step_hz))
            self._stop.wait(max(0.005, period - (self._clock() - t)))

    def step(self, rate_scale: float = 1.0, measure: bool = True,
             dt: float | None = None) -> None:
        """One worker iteration: apply mode / limit / output changes, advance
        the ramp one step, measure if due, rebuild the snapshot. Public so tests
        (and the shutdown ramp, which passes its own `dt`) can drive it."""
        now = self._clock()
        if dt is None:
            dt = 0.0 if self._t_step is None else min(0.25, max(0.0, now - self._t_step))
            # min(0.25): after a stall (debugger, bus timeout) the ramp goes
            # on at its rate instead of catching up in one big step.
        self._t_step = now

        self._check_watchdog(now)
        self._tick_demag(now)
        with self._lock:
            mode, out_req, kill = self._mode, self._out_req, self._kill
            self._kill = False
            target = self._i_set if mode == "current" else self._v_set
            limit = self._v_lim if mode == "current" else self._i_lim
        r = self.cfg.ramp
        rate = (r.rate_A_per_s if mode == "current" else r.rate_V_per_s) * rate_scale

        try:
            with self._hw:
                # the target AGAIN, inside the hardware lock: a sweep step
                # (which holds this lock) may have moved it since the read
                # above, and walking towards the stale one would step BACK
                with self._lock:
                    target = self._i_set if mode == "current" else self._v_set
                if kill and self._out_hw:
                    self.backend.set_output(False)
                    self._out_hw = False
                    self._program_main(0.0)
                    self._zero_hold = 0.0   # a later switch-off starts its hold afresh
                if mode != self._mode_hw and not self._out_hw:
                    self._apply_mode_locked(mode)
                if self._limit_prog and limit != self._lim_hw:
                    self._program_limit(limit)
                if out_req and not self._out_hw:
                    # program 0 first: OUTP ON restores the saved programmed
                    # value (B.20), which must not be a step
                    self._program_main(0.0)
                    self.backend.set_output(True)
                    self._out_hw = True
                    self._emit("info", "output ON")
                if self._out_hw:
                    goal = target if out_req else 0.0
                    if self._prog != goal:
                        if not r.enabled:
                            new = goal
                        else:
                            d = max(0.0, rate) * dt
                            new = goal if abs(goal - self._prog) <= d else (
                                self._prog + math.copysign(d, goal - self._prog))
                        if new != self._prog:
                            self._program_main(new)
                    if not out_req and self._prog == 0.0:
                        # Hold at zero for `ramp.off_hold_s` before OUTP OFF:
                        # the load current lags the programmed value (a coil
                        # by L/R), so give it time to arrive at zero too.
                        self._zero_hold += dt
                        if self._zero_hold >= float(r.off_hold_s) - 1e-9:
                            self.backend.set_output(False)
                            self._out_hw = False
                            self._emit("info", "output OFF")
                    else:
                        self._zero_hold = 0.0
                v = i = None
                t_meas = now
                hwc = self.cfg.hardware
                # faster while a sweep runs or a fly scan records the stream
                fast = self._sweep.running or self.recorder.running
                poll = max(0.1, float(hwc.stream_poll_hz if fast else hwc.poll_hz))
                if measure and self._connected and now - self._t_meas >= 1.0 / poll:
                    t_meas = self._clock()
                    tw0 = time.time()
                    v = self.backend.measure_voltage()
                    i = self.backend.measure_current()
                    self._t_meas = t_meas
                    # stamped at the middle of the two queries (wall clock:
                    # the coordinator may sit on another PC)
                    self.recorder.append(0.5 * (tw0 + time.time()),
                                         (float(i), float(v), self._prog))
        except Exception as exc:
            self._report_hw_error(exc)
            with self._lock:
                self._snapshot = self._build_snapshot()
            return

        recovered = False
        with self._lock:
            if v is not None:
                recovered = bool(self._hw_error)
                self._hw_error = ""
                self._v_meas, self._i_meas = float(v), float(i)
                self._advance_acquisition(t_meas, float(v), float(i))
            # the busy flag, the id and the sample are published in ONE
            # critical section (gotcha #28)
            self._snapshot = self._build_snapshot()
            at_limit = self._snapshot.at_limit
        if recovered:
            self._emit("info", "hardware reads recovered")
        if at_limit and self._sweep.running:
            # The voltage limit (compliance) has taken over: the current no
            # longer follows what is programmed, so going on sweeping would
            # only pile up a setpoint the coil never reaches. Stop where it is
            # (no lock is held here; the step in progress may need one).
            if self._sweep.stop():
                self._emit("warn", f"current sweep stopped: the supply is at its "
                                   f"voltage limit ({self._v_lim:g} V) and the "
                                   f"current no longer follows")

    # ---- internals ---------------------------------------------------------------

    def _apply_mode_locked(self, mode: str) -> None:
        """Called with _hw held and the output OFF: FUNC:MODE, then both
        channels to a known state."""
        self.backend.set_mode(mode)
        self._mode_hw = mode
        self._program_main(0.0)
        self._lim_hw = None           # re-sent by the next step

    def _program_main(self, value: float) -> None:
        if self._mode_hw == "voltage":
            self.backend.program_voltage(value)
        else:
            self.backend.program_current(value)
        self._prog = float(value)
        self._out_unknown = False          # from now on we know what is programmed

    def _program_limit(self, value: float) -> None:
        if self._mode_hw == "voltage":
            self.backend.program_current(abs(value))
        else:
            self.backend.program_voltage(abs(value))
        self._lim_hw = value

    def _ramp_down_blocking(self) -> None:
        """Shutdown path: ramp to 0 and switch off, in the calling thread."""
        with self._lock:
            self._out_req = False
            mode = self._mode
        r = self.cfg.ramp
        rate = r.rate_A_per_s if mode == "current" else r.rate_V_per_s
        budget = max(0.5, float(self.cfg.safety.shutdown_ramp_s))
        need = abs(self._prog) / max(1e-9, rate)
        scale = max(1.0, need / (0.9 * budget))
        if scale > 1.0:
            self._emit("warn", f"shutdown: ramping {scale:.1f}x faster to finish "
                               f"within {budget:g} s")
        period = 1.0 / max(1.0, float(r.step_hz))
        # Real time, not self._clock: the deadline must hold even under a
        # test's frozen clock. Each step advances the ramp by exactly `period`.
        t_end = time.monotonic() + budget + 1.0
        while self._out_hw and time.monotonic() < t_end:
            time.sleep(period)
            self.step(rate_scale=scale, measure=False, dt=period)
        if self._out_hw:
            self._emit("error", "shutdown ramp did not finish; switching off anyway")

    def _check_watchdog(self, now: float) -> None:
        wd = float(self.cfg.safety.watchdog_s)
        if wd <= 0:
            return
        with self._lock:
            live = self._out_req and self._wd_armed
        # not armed = an adopted output nobody here has touched: leave it
        if live and now - self._last_touch > wd:
            # the sweep first (no lock held here): it must not keep programming
            # while the worker ramps the output down
            self._sweep.stop()
            self._cancel_demag("the lost-client watchdog")
            with self._lock:
                self._out_req = False
            self._emit("warn", f"no client for {wd:g} s: ramping to zero, output off")

    def _advance_acquisition(self, t_start: float, v: float, i: float) -> None:
        """Called with _lock held. Only readings that STARTED after t0 count."""
        a = self._acq
        if a is None or t_start < a["t0"]:
            return
        a["v"].append(v)
        a["i"].append(i)
        if self._out_hw and self._prog != (self._i_set if self._mode == "current"
                                           else self._v_set):
            a["ramping"] = True
        if len(a["v"]) < a["want"]:
            return
        n = len(a["v"])
        mv, mi = sum(a["v"]) / n, sum(a["i"]) / n
        sv = math.sqrt(sum((x - mv) ** 2 for x in a["v"]) / (n - 1)) if n > 1 else 0.0
        si = math.sqrt(sum((x - mi) ** 2 for x in a["i"]) / (n - 1)) if n > 1 else 0.0
        self._sample = {"acq_id": a["id"], "voltage_V": mv, "current_A": mi,
                        "voltage_std_V": sv, "current_std_A": si, "n": n,
                        "mode": self._mode, "ramping": a["ramping"],
                        "time": time.time()}
        self._acq = None

    def _build_snapshot(self) -> Status:
        """Called with _lock held (or before any thread exists). The ONLY place
        a Status is made: setters change attributes, this copies them."""
        v, i = self._v_meas, self._i_meas
        mode = self._mode
        r = self.cfg.ramp
        goal = (self._i_set if mode == "current" else self._v_set) if self._out_req else 0.0
        ramping = (self._out_req != self._out_hw) or (self._out_hw and self._prog != goal)
        lim = self._v_lim if mode == "current" else self._i_lim
        meas = v if mode == "current" else i
        at_limit = bool(self._out_hw and lim > 0 and math.isfinite(meas)
                        and abs(meas) >= 0.98 * lim)
        return Status(
            mode=mode, output=self._out_hw, output_request=self._out_req,
            current_set_A=self._i_set, voltage_set_V=self._v_set,
            current_limit_A=self._i_lim, voltage_limit_V=self._v_lim,
            programmed=self._prog, ramping=bool(ramping),
            ramp_enabled=bool(r.enabled),
            ramp_rate_A_per_s=float(r.rate_A_per_s),
            ramp_rate_V_per_s=float(r.rate_V_per_s),
            voltage_V=v, current_A=i,
            power_W=(v * i) if (math.isfinite(v) and math.isfinite(i)) else _NAN,
            at_limit=at_limit,
            acq_id=self._acq_id, acquiring=self._acq is not None,
            acq_readings=int(self.cfg.acquisition.readings),
            sample=dict(self._sample),
            connected=self._connected, idn=self._idn, hw_error=self._hw_error,
            output_unknown=bool(self._out_unknown), interface=self.interface,
            demagnetising=self._demag is not None, demag_id=self._demag_id,
            demag_step=(self._demag["i"] if self._demag else self._demag_last[0]),
            demag_steps=(len(self._demag["seq"]) if self._demag else self._demag_last[1]),
            demag_result=self._demag_result,
        )

    def _clamp_i(self, v):
        return _clamp(float(v), *self.current_range())

    def _clamp_v(self, v):
        return _clamp(float(v), *self.voltage_range())

    def _clamp_ilim(self, v):
        return _clamp(abs(float(v)), 0.0, self.current_limit_max())

    def _clamp_vlim(self, v):
        return _clamp(abs(float(v)), 0.0, self.voltage_limit_max())

    def _sanitise_ramp(self) -> None:
        r, lim = self.cfg.ramp, self.cfg.limits
        r.rate_A_per_s = _clamp(float(r.rate_A_per_s), 1e-6, lim.rate_max_A_per_s)[0]
        r.rate_V_per_s = _clamp(float(r.rate_V_per_s), 1e-6, lim.rate_max_V_per_s)[0]
        # 40 Hz ceiling: the BIT 4886 manual (sec. 4.1.1.3, software-timed
        # ramp) gives 25 ms as its fastest ramp step; faster writes just queue up.
        r.step_hz = _clamp(float(r.step_hz), 1.0, 40.0)[0]
        r.off_hold_s = _clamp(float(r.off_hold_s), 0.0, 2.0)[0]

    def _report(self, what, value, unit, clamped, lo, hi) -> None:
        if clamped:
            self._emit("warn", f"{what} clamped to {value:g} {unit} "
                               f"(limit {lo:g}..{hi:g})")
        else:
            self._emit("info", f"{what} = {value:g} {unit}")

    def _report_hw_error(self, exc: Exception) -> None:
        msg = f"{type(exc).__name__}: {exc}"
        with self._lock:
            self._hw_error = msg
        now = self._clock()
        if now - self._last_err_emit >= 5.0:      # rate-limit: one event per 5 s
            self._last_err_emit = now
            self._emit("error", f"hardware call failed: {msg}")

    def _emit(self, level: str, msg: str) -> None:
        try:
            self._on_event(level, msg)
        except Exception:
            pass
