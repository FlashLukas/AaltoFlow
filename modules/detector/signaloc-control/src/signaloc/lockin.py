"""SignalocLockIn: the brain between the wire and the Signaloc 2100 backend.

The Signaloc is the lock-in that sits behind a photoelastic modulator (PEM):
its reference is the PEM frequency (~50 kHz) and it detects the 1f or the 2f
component of the detector signal. Two things shape this brain:

1. IT IS A DETECTOR WITH MEMORY (the design proven in hf2 / sr830). Its output
   is low-pass filtered, so after anything changes -- the field, the sample
   position, the gain or the time constant itself -- it needs several time
   constants to settle. A reading taken too early describes the PREVIOUS
   state, looks perfectly clean, and is wrong. The old program did exactly
   that: it slept a fixed 0.2 s and took whatever the next 100 ms poll gave
   (old bug #3). So there are two ways to read it here:

     live      the latest reading of the polling thread. Right for a front
               panel, WRONG for a scan point.
     acquire   the scan-safe read. `acquire()` returns a NUMBER at once (the
               suite's fire-and-forget contract); the polling thread then
               waits the settling time -- COMPUTED from the time constant and
               the filter order (filters.py) -- optionally averages, and
               LATCHES the result as `sample`, with "did it overload
               meanwhile". A caller waits until status shows ITS number with
               `acquiring` false (gotcha #17).

2. ITS SETTINGS CANNOT BE READ BACK. Gain, time constant and reference are
   set by single letters and no known command reports them. So at start the
   brain ADOPTS what it can read (the phase) and WRITES the other three from
   the .ini, so the instrument never runs on unknown settings. A setting left
   empty in the .ini is not written and stays UNKNOWN (status None, GUI
   blank) until someone sets it. While the time constant is unknown,
   `acquire` waits as if it were the configured assumption (by default the
   longest, 516 ms): slow, never wrong.

Two actions, numbered like acquisitions so a scan routine waits for ITS run:

  * autophase -- measure theta, shift the phase so the signal lies on +X
    (Y -> 0, X > 0), wait for the filter, and CHECK the result. The sign
    convention ("a larger phase angle rotates theta the other way", the usual
    lock-in convention) is not documented for the Signaloc; if the check
    fails, the action tries the opposite convention once and remembers it.
  * calibrate -- "m". The old program sent it on every connect; here it is
    only ever sent when asked.

Threads and locks (gotcha #1):

  * ONE polling thread owns the readings. `status()` only copies what that
    thread stored -- it never touches the serial port -- so a slow or dead
    port never stalls the status publisher, and shows up as `hw_error`.
  * EVERY backend call runs under `_hw` (an RLock): the service's command
    thread and the polling thread would otherwise talk on one port at once.
  * `_lock` guards the snapshot, the acquisition and the action state. Order
    is always _hw before _lock.
"""

from __future__ import annotations

import copy
import math
import threading
import time
from dataclasses import dataclass, field

from . import filters, tables
from .backends.base import SignalocBackend
from .config import CHOICES, Config
from .stream import StreamRecorder

#: The channels of the fly-scan stream, named like the scan detectors in the
#: manifest, so a detector id IS its stream channel.
STREAM_CHANNELS = ("x", "y", "r", "theta", "dc")

ACTIONS = ("autophase", "calibrate")


@dataclass
class Status:
    """One snapshot of the lock-in, for status() and the wire."""

    connected: bool
    idn: str = ""
    hw_error: str = ""
    # settings: None = unknown (not set since the service started)
    gain: str | None = None
    time_constant: str | None = None
    reference: str | None = None
    harmonic: int | None = None
    tc_known: bool = False
    tc_s: float = float("nan")            # the time constant the settle time uses
    order: int = 2                        # assumed filter order
    settle_s: float = float("nan")        # computed settling time
    phase_deg: float = float("nan")       # read back from the instrument
    phase_set_deg: float = float("nan")   # last phase asked for
    # the reference input
    ref_ok: bool = False                  # a reference frequency is present
    ref_freq_Hz: float = float("nan")     # NaN = no reference
    detect_freq_Hz: float = float("nan")  # ref x harmonic (when the harmonic is known)
    overload: bool = False                # the last reading was marked '!'
    live: dict = field(default_factory=dict)   # x, y, r, theta_deg, dc, freq_Hz, overload
    # acquisition
    acq_id: int = 0
    acquiring: bool = False
    acq_progress: float = 0.0
    sample: dict = field(default_factory=dict)
    # actions (autophase / calibrate)
    auto_id: int = 0
    auto_busy: bool = False
    auto_name: str = ""
    auto_note: str = ""


def _finite(value, what: str) -> float:
    """float(value), refusing NaN, inf and bools."""
    if isinstance(value, bool):
        raise ValueError(f"{what} must be a number, got {value!r}")
    v = float(value)
    if not math.isfinite(v):
        raise ValueError(f"{what} must be a finite number, got {value!r}")
    return v


def _empty_live() -> dict:
    nan = float("nan")
    return {"x": nan, "y": nan, "r": nan, "theta_deg": nan, "dc": nan,
            "freq_Hz": nan, "overload": False}


class SignalocLockIn:
    def __init__(self, backend: SignalocBackend, cfg: Config | None = None,
                 clock=time.monotonic):
        self.backend = backend
        self.cfg = cfg or Config()
        self._clock = clock
        self._hw = threading.RLock()        # serialises EVERY backend call
        self._lock = threading.Lock()       # snapshot + acquisition + actions

        self._connected = False
        self._idn = ""
        self._hw_error = ""
        self._last_err_emit = -1e9
        self._last_ovl_emit = -1e9

        # what we KNOW the instrument is set to: an index, or None = unknown
        self._known: dict = {"gain": None, "tc": None, "ref": None}
        self._phase = float("nan")          # read back
        self._phase_set = float("nan")      # asked for
        # +1: the usual lock-in convention (theta = signal - phase). Flipped by
        # autophase if the instrument turns out to do it the other way.
        self._phase_sign = 1

        self._live = _empty_live()          # written by the polling thread only

        self._acq_id = 0
        self._acq: dict | None = None
        self._sample: dict = {}

        self._auto_id = 0
        self._auto: dict | None = None
        self._auto_note = ""

        self.stream = StreamRecorder(STREAM_CHANNELS, delay_fn=self.stream_delays)

        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._on_event = lambda level, msg: None

        # The .ini this service started from, set by run_service.py. A change
        # of gain, time constant or reference (from a panel, a script or a
        # scan) and an Apply of the settings are SAVED to it, so the next
        # start writes the last values used (Lukas, 2026-12-09, "like gm08").
        # None = save nothing (a GUI running its own simulation, the tests).
        self.config_path: str | None = None
        self._save_lock = threading.Lock()
        self._starting = False
        # [demod] as the .ini had it at start. A value that could not be
        # written at start is unknown here (cfg holds ""), but it is still the
        # operator's choice: a save must keep it, not wipe it from the file.
        self._ini_demod: dict = {}

    # ---- lifecycle ---------------------------------------------------------------

    def start(self, poll: bool = True) -> None:
        """Open the backend, ADOPT the phase, WRITE the configured settings,
        start polling.

        Gain, time constant and reference cannot be read back, so adopting
        them would leave them unknown -- the instrument "free running" on
        whatever its front panel was left at. Instead the [demod] values of the
        .ini are written at every start (Lukas, 2026-12-09; before that the
        service wrote nothing). A value left empty in the .ini is not written
        and stays unknown. The phase is still adopted, and calibration ("m")
        is still only sent when asked. `poll=False` skips the thread, so a
        test can drive `poll_once()` by hand.
        """
        self._sanitise_config()
        with self._hw:
            self.backend.open()
            try:
                self._idn = self.backend.idn()
                self._phase = float(self.backend.read_phase())
            except Exception:
                try:
                    self.backend.close()
                except Exception:
                    pass
                raise
            self._connected = True
        # cfg mirrors the instrument: these three are not readable, so they are
        # unknown until written. Take the .ini values first, then clear cfg so
        # only what was really written below shows as known.
        d = self.cfg.demod
        wanted = (("gain", d.gain, self.set_gain), ("time constant", d.time_constant,
                  self.set_time_constant), ("reference", d.reference, self.set_reference))
        self._ini_demod = {"gain": d.gain, "time_constant": d.time_constant,
                           "reference": d.reference}
        d.gain = d.time_constant = d.reference = ""
        self._known = {"gain": None, "tc": None, "ref": None}
        self._phase_set = round(self._phase, 3)
        self._emit("info", f"connected: {self._idn or 'Signaloc 2100'}")
        self._emit("info", f"adopted: phase {self._phase:+.2f} deg")
        unknown = []
        self._starting = True                 # writing the .ini's own values: no save
        try:
            for what, value, setter in wanted:
                if not value:
                    unknown.append(what)      # empty in the .ini: leave it as it is
                    continue
                try:
                    setter(value)             # writes, marks it known, logs "x = v"
                except Exception as e:        # a dead port: say so, keep it unknown
                    unknown.append(what)
                    self._emit("error", f"could not write {what} = {value} at start: {e}")
        finally:
            self._starting = False
        if unknown:
            msg = (f"{', '.join(unknown)} not set at start (empty in the .ini or "
                   f"not written): unknown until set")
            if "time constant" in unknown:
                msg += f"; acquire assumes {self.cfg.acquisition.assumed_time_constant}"
            self._emit("warn", msg)
        if poll:
            self._stop.clear()
            self._thread = threading.Thread(target=self._poll_loop,
                                            name="signaloc-poll", daemon=True)
            self._thread.start()

    def shutdown(self, keep_outputs: bool = False) -> None:
        """Stop polling and disconnect. Safe to call more than once.

        A Signaloc drives nothing that could hurt a sample (it only measures),
        so a clean stop and a restart (keep_outputs=True) are the same: close
        the port, release its claim, leave every setting as it is."""
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=2.0)
        self._thread = None
        was = self._connected
        try:
            with self._hw:
                self.backend.close()
        finally:
            self._connected = False
            with self._lock:
                self._acq = None
                self._auto = None
            if was:
                self._emit("info", "disconnected")

    # ---- settings ---------------------------------------------------------------------

    def set_gain(self, value) -> None:
        """A gain label ("6 dB", "AC 6 dB") or the number of dB (6)."""
        self._set("gain", tables.gain_index(value), tables.GAIN_LABELS,
                  self.backend.set_gain, "gain")

    def set_time_constant(self, value) -> None:
        """A label ("64 ms") or seconds (0.05 -> nearest step, 64 ms)."""
        self._set("tc", tables.tc_index(value), tables.TC_LABELS,
                  self.backend.set_time_constant, "time_constant")

    def set_reference(self, value) -> None:
        """'1f' / '2f' (or 1 / 2): which harmonic of the PEM is detected."""
        self._set("ref", tables.ref_index(value), tables.REF_LABELS,
                  self.backend.set_reference, "reference")

    def _set(self, key: str, i: int, labels, send, cfg_name: str) -> None:
        self._check_idle()
        if self._connected:
            with self._hw:
                send(i)
        self._known[key] = i
        setattr(self.cfg.demod, cfg_name, labels[i])
        extra = ""
        if key == "tc":
            extra = f" (acquire now waits {self.settle_time_s() * 1e3:.0f} ms)"
        self._emit("info", f"{cfg_name.replace('_', ' ')} = {labels[i]}{extra}")
        self._save()

    def _save(self) -> None:
        """Write cfg to the .ini this service started from (if any), so the
        next start writes the values used last. A setting still unknown here
        keeps the value the .ini had. Never while start() writes the .ini's own
        values. A failed write is an error event, not an exception: the
        setting itself did reach the lock-in."""
        if not self.config_path or self._starting:
            return
        with self._save_lock:
            cfg = copy.deepcopy(self.cfg)
            for name, value in self._ini_demod.items():
                if not getattr(cfg.demod, name):
                    setattr(cfg.demod, name, value)
            try:
                cfg.save(self.config_path)
            except OSError as exc:
                self._emit("error", f"could not save {self.config_path}: {exc}")

    def set_phase(self, deg) -> None:
        """Set the reference phase, degrees. Wrapped into one turn, sent as
        the SHIFT from where the instrument is now (read first), then read back
        and checked: a phase that did not land within one step raises."""
        self._check_idle()
        v = _finite(deg, "phase")
        target = v if -180.0 <= v <= 180.0 else tables.wrap_deg(v)
        if not self._connected:
            raise ValueError("not connected")
        with self._hw:
            got = self._apply_phase(target)
        self._phase_set = round(target, 3)
        self._emit("info", f"phase = {got:+.2f} deg (asked {target:+.2f})")

    def _apply_phase(self, target: float) -> float:
        """With _hw held: shift from the CURRENT phase to `target`, read back,
        verify. Returns the read-back angle."""
        cur = float(self.backend.read_phase())
        n = tables.phase_shift_steps(cur, target)
        if n:
            self.backend.shift_phase(n)
        got = float(self.backend.read_phase())
        self._phase = got
        miss = abs(tables.wrap_deg(got - target))
        if miss > 1.5 * tables.DEG_PER_STEP:
            msg = (f"the phase did not land: asked {target:+.2f} deg, the Signaloc "
                   f"reads {got:+.2f} deg after shifting {n} steps from {cur:+.2f} "
                   f"(check the shift direction -- VERIFY in serial_signaloc.py)")
            self._emit("error", msg)
            raise RuntimeError(msg)
        return got

    # ---- actions ------------------------------------------------------------------------

    def autophase(self) -> int:
        """Start an autophase run; returns its number at once."""
        a = self.cfg.autophase
        win = max(float(a.average_tc) * self.tc_for_settle_s(), 3.0 / self._poll_hz())
        return self._start_action("autophase", {
            "stage": "measure", "t_end": self._clock() + win, "win": win,
            "sx": 0.0, "sy": 0.0, "n": 0, "flipped": False})

    def calibrate(self) -> int:
        """Send "m" (calibrate) and wait it out; returns the run number."""
        return self._start_action("calibrate", {
            "stage": "busy", "t_hold": self._clock() + float(self.cfg.hardware.calibrate_s),
            "fails": 0})

    def _start_action(self, name: str, state: dict) -> int:
        if not self._connected:
            raise ValueError("not connected")
        self._check_idle()
        if self._acq is not None:
            raise ValueError(f"an acquisition is running; start {name} before "
                             "acquiring, not during it")
        # Send AND mark running in ONE _hw section: the polling thread checks
        # `_auto` under _hw too, so it can never query between "m" and the mark.
        with self._hw:
            if name == "calibrate":
                self.backend.calibrate()
            with self._lock:
                self._auto_id += 1
                self._auto = {"id": self._auto_id, "name": name, **state}
                self._auto_note = ""
                n = self._auto_id
        self._emit("info", f"{name} #{n} started")
        return n

    # ---- the scan-safe read ---------------------------------------------------------------

    def acquire(self) -> int:
        """Start a settle-then-latch acquisition. Returns its id immediately.
        The clock starts NOW: call it after everything the measurement depends
        on has been set."""
        if not self._connected:
            raise ValueError("not connected")
        self._check_idle()
        acq = self.cfg.acquisition
        settle = self.settle_time_s() + max(0.0, float(acq.extra_wait_s))
        avg = max(0.0, float(acq.average_tc)) * self.tc_for_settle_s()
        now = self._clock()
        with self._lock:
            # id and "acquiring" change TOGETHER, under the lock, so no status
            # snapshot can show the new id with a stale "not acquiring".
            self._acq_id += 1
            self._acq = {"id": self._acq_id, "t0": now, "t_settle": now + settle,
                         "t_end": now + settle + avg, "settle_s": settle, "avg_s": avg,
                         "n": 0, "x": 0.0, "y": 0.0, "dc": 0.0, "f": 0.0, "nf": 0,
                         "overload": False, "tc_known": self._known["tc"] is not None}
            return self._acq_id

    def tc_for_settle_s(self) -> float:
        """The time constant the waits use: the one we set, else the assumption."""
        i = self._known["tc"]
        if i is None:
            i = tables.tc_index(self.cfg.acquisition.assumed_time_constant)
        return tables.TC_SECONDS[i]

    def order(self) -> int:
        return max(1, int(self.cfg.demod.filter_order))

    def settle_time_s(self) -> float:
        return filters.settle_time_s(self.tc_for_settle_s(), self.order(),
                                     self.cfg.acquisition.settle_percent)

    def stream_delays(self) -> dict:
        """How late each streamed channel is: the filter's group delay,
        order x tau. DC: taken as unfiltered.  # VERIFY on the unit (and the
        serial transport delay)."""
        d = self.order() * self.tc_for_settle_s()
        out = {k: d for k in ("x", "y", "r", "theta")}
        out["dc"] = 0.0
        return out

    def get_sample(self) -> dict:
        with self._lock:
            return dict(self._sample)

    # ---- status -----------------------------------------------------------------------

    def status(self) -> Status:
        """A snapshot. Never touches the hardware."""
        k = dict(self._known)
        now = self._clock()
        settle = self.settle_time_s()
        with self._lock:
            a = self._acq
            progress = 0.0
            if a is not None:
                span = a["t_end"] - a["t0"]
                progress = 1.0 if span <= 0 else min(1.0, (now - a["t0"]) / span)
            live = dict(self._live)
            sample = dict(self._sample)
            auto = self._auto
            note = self._auto_note
            # ids read HERE, under the same lock as "busy" (gotcha #17 / #28)
            acq_id, auto_id = self._acq_id, self._auto_id
        harmonic = tables.REF_HARMONIC[k["ref"]] if k["ref"] is not None else None
        f = live.get("freq_Hz", float("nan"))
        return Status(
            connected=self._connected,
            idn=self._idn,
            hw_error=self._hw_error,
            gain=tables.GAIN_LABELS[k["gain"]] if k["gain"] is not None else None,
            time_constant=tables.TC_LABELS[k["tc"]] if k["tc"] is not None else None,
            reference=tables.REF_LABELS[k["ref"]] if k["ref"] is not None else None,
            harmonic=harmonic,
            tc_known=k["tc"] is not None,
            tc_s=self.tc_for_settle_s(),
            order=self.order(),
            settle_s=settle,
            phase_deg=self._phase,
            phase_set_deg=self._phase_set,
            ref_ok=math.isfinite(f),
            ref_freq_Hz=f,
            detect_freq_Hz=f * harmonic if harmonic else float("nan"),
            overload=bool(live.get("overload")),
            live=live,
            acq_id=acq_id,
            acquiring=a is not None,
            acq_progress=progress,
            sample=sample,
            auto_id=auto_id,
            auto_busy=auto is not None,
            auto_name=auto["name"] if auto else "",
            auto_note=note,
        )

    # ---- config ----------------------------------------------------------------------------

    def get_config(self) -> Config:
        return self.cfg

    def apply_config(self) -> None:
        """Re-validate cfg (possibly edited in place over the wire) and write
        to the instrument ONLY a setting that is given ("" = leave it) and
        differs from what we know it is set to. An explicit user action."""
        self._check_idle()
        self._sanitise_config()
        d = self.cfg.demod
        done = []
        for key, value, index_of, send, name in (
                ("gain", d.gain, tables.gain_index, self.backend.set_gain, "gain"),
                ("tc", d.time_constant, tables.tc_index, self.backend.set_time_constant,
                 "time constant"),
                ("ref", d.reference, tables.ref_index, self.backend.set_reference,
                 "reference")):
            if not value:
                continue
            i = index_of(value)
            if i == self._known[key]:
                continue
            if self._connected:
                with self._hw:
                    send(i)
            self._known[key] = i
            done.append(f"{name} {value}")
        self._emit("info", "settings applied" + (
            f"; written to the Signaloc: {', '.join(done)}" if done
            else "; nothing on the Signaloc needed changing"))
        self._save()

    # ---- polling ------------------------------------------------------------------------------

    def _poll_hz(self) -> float:
        try:
            return max(1.0, float(self.cfg.hardware.poll_hz))
        except (TypeError, ValueError):
            return 20.0

    def _poll_loop(self) -> None:
        # Deadlines with time.sleep, not Event.wait(period): on Windows a timed
        # wait rounds up to the 15.6 ms tick (gotcha #34).
        period = 1.0 / self._poll_hz()
        next_t = time.monotonic()
        while not self._stop.is_set():
            next_t += period
            wait = next_t - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            else:
                next_t = time.monotonic()
            if self._stop.is_set():
                break
            self.poll_once()

    def poll_once(self) -> None:
        """One cycle: wait out a calibration, else read X, Y, DC, f; then
        advance an acquisition and an autophase. Public so tests can drive it
        in fake time. Never raises: a failure becomes `hw_error` (loud, in the
        log) and the next cycle tries again."""
        try:
            with self._hw:
                a = self._auto
                if a is not None and a["name"] == "calibrate" and self._follow_calibrate(a):
                    return                       # the instrument is busy: no query
                vals = self.backend.read_values()
        except Exception as exc:
            self._report_hw_error(exc)
            return

        x, y = float(vals["x"]), float(vals["y"])
        dc, f = float(vals["dc"]), float(vals["freq_Hz"])
        ovl = bool(vals["overload"])
        r, th = tables.r_theta(x, y)
        live = {"x": x, "y": y, "r": r, "theta_deg": th, "dc": dc, "freq_Hz": f,
                "overload": ovl}
        # WALL clock: a fly scan lines this up with other instruments' streams
        self.stream.append(time.time(), (x, y, r, th, dc))
        now = self._clock()
        with self._lock:
            recovered = bool(self._hw_error)
            self._hw_error = ""
            self._live = live
            self._advance_acquisition(now, x, y, dc, f, ovl)
        if recovered:
            self._emit("info", "hardware reads recovered")
        a = self._auto
        if a is not None and a["name"] == "autophase":
            self._follow_autophase(a, now, x, y)
        if ovl and now - self._last_ovl_emit >= 5.0:
            self._last_ovl_emit = now
            self._emit("warn", "OVERLOAD: the signal is too large for this gain -- "
                               "lower the gain")

    def _advance_acquisition(self, now, x, y, dc, f, ovl) -> None:
        """Called with _lock held. Clearing `acquiring` and publishing the
        sample happen HERE, in one critical section (gotcha #28)."""
        a = self._acq
        if a is None:
            return
        # An overload anywhere in the window taints the sample, even during the
        # settle time: the filter still carries it.
        a["overload"] = a["overload"] or ovl
        if now < a["t_settle"]:
            return
        # Accumulate X and Y (not R): R of pure noise is never negative, so an
        # averaged R would carry a positive bias.
        a["x"] += x
        a["y"] += y
        a["dc"] += dc
        if math.isfinite(f):
            a["f"] += f
            a["nf"] += 1
        a["n"] += 1
        if now < a["t_end"]:
            return
        n = a["n"]
        mx, my = a["x"] / n, a["y"] / n
        r, th = tables.r_theta(mx, my)
        k = self._known
        self._sample = {
            "acq_id": a["id"], "x": mx, "y": my, "r": r, "theta_deg": th,
            "dc": a["dc"] / n,
            # no reference during the whole window -> NaN, never 0 Hz (old bug #4)
            "freq_Hz": a["f"] / a["nf"] if a["nf"] else float("nan"),
            "overload": bool(a["overload"]),
            "gain": tables.GAIN_LABELS[k["gain"]] if k["gain"] is not None else None,
            "time_constant": tables.TC_LABELS[k["tc"]] if k["tc"] is not None else None,
            "reference": tables.REF_LABELS[k["ref"]] if k["ref"] is not None else None,
            "tc_known": a["tc_known"],
            "settle_s": a["settle_s"], "avg_s": a["avg_s"], "n_avg": n,
            "time": time.time(),
        }
        self._acq = None

    def _follow_calibrate(self, a: dict) -> bool:
        """With _hw held. True = the instrument is busy, do not query it."""
        now = self._clock()
        if a["stage"] == "busy":
            if now < a["t_hold"]:
                return True
            try:
                self._phase = float(self.backend.read_phase())
            except Exception as exc:
                a["fails"] += 1
                if a["fails"] >= 3:
                    self._finish_action(f"calibrated, but the phase could not be read "
                                        f"back: {exc}", "error")
                    return False
                raise
            self._phase_set = round(self._phase, 3)
            # the outputs may jump: let the filter settle before calling it done
            a["stage"], a["t_hold"] = "settling", now + self.settle_time_s()
            return False
        if now >= a["t_hold"]:
            self._finish_action(f"calibrated; phase reads {self._phase:+.2f} deg")
        return False

    def _follow_autophase(self, a: dict, now: float, x: float, y: float) -> None:
        """measure -> shift -> settle -> check (-> flip convention once)."""
        if a["stage"] == "settle":
            if now >= a["t_hold"]:
                a.update(stage="check", t_end=now + a["win"], sx=0.0, sy=0.0, n=0)
            return
        a["sx"] += x
        a["sy"] += y
        a["n"] += 1
        if now < a["t_end"] or a["n"] < 3:
            return
        mx, my = a["sx"] / a["n"], a["sy"] / a["n"]
        r, th = tables.r_theta(mx, my)
        tol = float(self.cfg.autophase.tolerance_deg)
        try:
            if a["stage"] == "measure":
                if not r > 0:
                    self._finish_action("autophase: no signal (R = 0), phase unchanged",
                                        "warn")
                    return
                a["phase0"], a["theta0"] = self._phase, th
                with self._hw:
                    self._apply_phase(tables.wrap_deg(self._phase + self._phase_sign * th))
                a.update(stage="settle", t_hold=now + self.settle_time_s())
                return
            # stage "check"
            if abs(th) <= tol:
                self._phase_set = round(self._phase, 3)
                self._finish_action(f"autophase: theta {a['theta0']:+.2f} -> {th:+.2f} deg, "
                                    f"phase {a['phase0']:+.2f} -> {self._phase:+.2f} deg")
                return
            if not a["flipped"]:
                # The instrument rotates the other way than assumed: try the
                # opposite sign convention once, from the original phase.
                self._phase_sign = -self._phase_sign
                self._emit("warn", f"autophase: theta still {th:+.2f} deg; trying the "
                                   f"opposite phase convention")
                with self._hw:
                    self._apply_phase(tables.wrap_deg(
                        a["phase0"] + self._phase_sign * a["theta0"]))
                a.update(stage="settle", t_hold=now + self.settle_time_s(), flipped=True)
                return
            self._phase_set = round(self._phase, 3)
            self._finish_action(f"autophase FAILED: theta still {th:+.2f} deg (tolerance "
                                f"{tol:g}); a noisy or drifting signal?", "error")
        except Exception as exc:
            self._finish_action(f"autophase failed: {exc}", "error")

    def _finish_action(self, note: str, level: str = "info") -> None:
        with self._lock:
            n = self._auto["id"] if self._auto else self._auto_id
            self._auto = None
            self._auto_note = note
        self._emit(level, f"#{n} {note}")

    def _report_hw_error(self, exc: Exception) -> None:
        msg = f"{type(exc).__name__}: {exc}"
        with self._lock:
            self._hw_error = msg
        now = self._clock()
        if now - self._last_err_emit >= 5.0:        # loud, but one message per 5 s
            self._last_err_emit = now
            self._emit("error", f"hardware read failed: {msg}")

    # ---- internals -----------------------------------------------------------------------

    def _check_idle(self) -> None:
        if self._auto is not None:
            raise ValueError(f"{self._auto['name']} is running; wait until it finishes")

    def _sanitise_config(self) -> None:
        """Validate cfg in place; a typo in the .ini falls back to the default
        with a warning instead of reaching the instrument."""
        defaults = Config()
        d = self.cfg.demod
        for name, index_of, labels in (("gain", tables.gain_index, tables.GAIN_LABELS),
                                       ("time_constant", tables.tc_index, tables.TC_LABELS),
                                       ("reference", tables.ref_index, tables.REF_LABELS)):
            v = getattr(d, name)
            if v in ("", None):
                setattr(d, name, "")
                continue
            try:
                setattr(d, name, labels[index_of(v)])
            except (ValueError, TypeError):
                self._emit("warn", f"demod.{name} = {v!r} is not valid; leaving it unknown")
                setattr(d, name, "")
        try:
            d.filter_order = min(8, max(1, int(d.filter_order)))
        except (TypeError, ValueError):
            d.filter_order = defaults.demod.filter_order
        acq = self.cfg.acquisition
        try:
            acq.assumed_time_constant = tables.TC_LABELS[
                tables.tc_index(acq.assumed_time_constant)]
        except (ValueError, TypeError):
            self._emit("warn", f"acquisition.assumed_time_constant = "
                               f"{acq.assumed_time_constant!r} is not valid; using "
                               f"{defaults.acquisition.assumed_time_constant}")
            acq.assumed_time_constant = defaults.acquisition.assumed_time_constant
        for grp, name in (("acquisition", "settle_percent"), ("acquisition", "average_tc"),
                          ("acquisition", "extra_wait_s"), ("acquisition", "timeout_s"),
                          ("autophase", "average_tc"), ("autophase", "tolerance_deg")):
            g = getattr(self.cfg, grp)
            try:
                setattr(g, name, float(getattr(g, name)))
            except (TypeError, ValueError):
                setattr(g, name, getattr(getattr(defaults, grp), name))
        acq.settle_percent = min(max(acq.settle_percent, 50.0), 99.999)
        if self.cfg.ui.theme not in CHOICES[("ui", "theme")]:
            self.cfg.ui.theme = "dark"

    def _emit(self, level: str, msg: str) -> None:
        self._on_event(level, msg)
