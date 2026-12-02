"""The Modulator: the small "brain" between the wire and the PEM-100 controller.

A photoelastic modulator needs no control loop of ours -- the controller runs
the crystal at its resonance and servos the drive amplitude itself. What the
brain does:

  * holds three settings: wavelength (nm), retardation (waves), inhibit;
  * REFUSES a setpoint outside the configured limits with a clear error (a
    clamped wavelength would silently give the wrong retardation);
  * hands every set to ONE worker thread that owns the serial line, writes,
    READS BACK and compares, so "accepted" becomes "confirmed";
  * publishes a status() snapshot built from brain attributes only (no
    hardware is touched by status(): gotcha #1 and the slow 2400-baud line).

THE WORKER THREAD (why only one thread talks to the controller). At 2400 baud
one exchange takes ~0.1 s, and a reply that belongs to one command must not be
read by another. So: setters never touch the port -- they store the TARGET,
mark `busy` and wake the worker. The worker, in a loop:
    1. if a set is pending: write it, read it back, compare (retry up to
       hardware.set_attempts), then wait hardware.settle_s for the PEM's
       amplitude servo, and only then clear `busy`;
    2. otherwise, every hardware.poll_s: read the three settings back.
A poll therefore never runs while a set is in flight -- they are the same
thread, one after the other.

HOW A SCAN KNOWS THE PEM IS THERE (describe: adopt_then_flag). The setter
stores `wavelength_target_nm` and `busy = True` in ONE critical section before
the command is answered. So every status frame after the reply carries the new
target with busy True until the worker has written, read back the same value
and waited settle_s. A scan waits for "target == mine and not busy" -- it can
never be fooled by a frame from before its own set (gotcha #2, #17).

LOUD ERRORS (Lukas, 2026-09-28; guide 6b): a failed read keeps the last GOOD
value and sets `hw_error`; a set that could not be confirmed after
set_attempts tries sets `fault` (cleared by the next good set of that knob, or
when the controller is seen holding the target). scan-core pauses on either.

ADOPT ON START (Lukas's rule, 2026-09-27): start() only READS the controller.
Nothing is written; the targets become what the controller already holds, so a
PEM that is modulating for a running experiment keeps doing exactly that.

FOLLOW THE LASER (Lukas, MO PC, 2026-12-02; config.Follow): with
follow.enabled, the suite's generic Follower (follow.py, a byte-identical copy
of suite-common's) hears the source module's status and calls _on_laser()
whenever the value changes; that calls set_wavelength() -- the ordinary
setter, so limits, read-back, busy and settle all apply. That is the one thing
that may write after start without a command: the user switched it on.
"""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass

from .backends.base import PEMController
from .config import Config
from .follow import Follower

#: The controller's resolution, used to round a target to what it will hold
WAVELENGTH_STEP_NM = 0.1
RETARDATION_STEP_WAVES = 0.001

KNOBS = ("wavelength", "retardation", "inhibit")


@dataclass
class Status:
    """One snapshot of the modulator, for status() and the wire."""

    wavelength_nm: float              # read back from the controller (last good read)
    retardation_waves: float          # read back (last good read)
    inhibited: bool | None            # read back, or the commanded state (see inhibit_readable)
    wavelength_target_nm: float       # what was last asked for (rounded to 0.1 nm)
    retardation_target_waves: float   # what was last asked for (rounded to 0.001)
    inhibit_target: bool
    busy: bool                        # a set is pending, being written, or settling
    connected: bool
    inhibit_readable: bool = True     # False: `inhibited` is the commanded state
    hw_error: str = ""                # "" = the last hardware read worked
    fault: str = ""                   # "" = every set was confirmed
    idn: str = ""
    # following the laser (config.Follow)
    follow_enabled: bool = False      # follow.enabled
    follow_laser_nm: float = math.nan # the source value last applied (nan = never)
    follow_ok: bool = False           # following, source heard lately, PEM there, settled
    follow_error: str = ""            # why following does not work ("" = it does)
    describe_rev: int | None = None   # filled in by the service


def _finite(name: str, value) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number, got {value!r}") from None
    if not math.isfinite(v):
        raise ValueError(f"{name} must be a finite number, got {value!r}")
    return v


class Modulator:
    def __init__(self, backend: PEMController, cfg: Config | None = None):
        self.backend = backend
        self.cfg = cfg or Config()
        # Placeholders until start() adopts the controller's own values.
        s = self.cfg.sim
        self._wl = float(s.wavelength_nm)
        self._ret = float(s.retardation_waves)
        self._inh: bool | None = bool(s.inhibited)
        self._wl_target = self._wl
        self._ret_target = self._ret
        self._inh_target = bool(self._inh)
        self._inhibit_readable = True
        self._connected = False
        self._idn = ""
        self._busy = False
        self._hw_error = ""
        self._faults: dict[str, str] = {}
        # knob -> value still to be written (a newer set replaces an older one:
        # nobody wants the PEM to visit a wavelength that was already superseded)
        self._pending: dict[str, object] = {}
        # Protects every attribute above. Held only for microseconds, never
        # across a serial exchange (setters must answer at once).
        self._state = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._worker: threading.Thread | None = None
        # following the laser: the listener (None = not following), the
        # settings it was built with, and the last out-of-limits value warned
        # about (said once, not at every status frame)
        self._follower = None
        self._follower_key = None
        self._follow_refused: float | None = None
        self._follow_error = ""                # e.g. "where does superk listen?"
        # a test replaces this with a fake; normally the suite's Follower
        self._make_follower = Follower
        # replaced by the service to forward events; default = no-op
        self._on_event = lambda level, msg: None

    # ---- lifecycle -------------------------------------------------------

    def start(self) -> None:
        """Open the controller and ADOPT its settings. Reads only."""
        self.backend.open()
        self._connected = True
        self._idn = self.backend.idn()
        errors = []
        for name, read, attr in (("wavelength", self.backend.read_wavelength_nm, "_wl"),
                                 ("retardation", self.backend.read_retardation_waves, "_ret"),
                                 ("inhibit", self.backend.read_inhibit, "_inh")):
            try:
                setattr(self, attr, read())
            except Exception as exc:          # keep the placeholder, say so loudly
                errors.append(f"{name}: {exc}")
        if self._inh is None:                 # the controller cannot report it
            self._inhibit_readable = False
            self._emit("warn", "this controller does not report its inhibit state; "
                               "showing the last state set from here (unknown until then)")
        with self._state:
            self._wl_target = self._wl
            self._ret_target = self._ret
            self._inh_target = bool(self._inh)
            self._hw_error = "; ".join(errors)
        if errors:
            self._emit("error", "could not read at start: " + "; ".join(errors))
        self._emit("info", f"connected: {self._idn or 'PEM-100'}")
        self._emit("info", f"adopted from the controller: {self._wl:g} nm, "
                           f"{self._ret:.3f} waves, "
                           f"{self._inhibit_text(self._inh)} (nothing written)")
        lim = self.cfg.limits
        if not lim.wavelength_min_nm <= self._wl <= lim.wavelength_max_nm:
            self._emit("warn", f"controller wavelength {self._wl:g} nm is outside the "
                               f"limits; left as is")
        self._stop.clear()
        self._worker = threading.Thread(target=self._run, name="pem100-worker", daemon=True)
        self._worker.start()
        self._apply_follow()

    def shutdown(self, keep_outputs: bool = False) -> None:
        """Stop the worker and disconnect. Nothing is written either way: a
        modulating PEM is harmless, and the next start adopts it as it is (so
        keep_outputs -- the restart flag every module takes -- changes nothing
        here). Safe to call more than once / on a crash."""
        self._close_follower()               # no more sets from the laser
        self._stop.set()
        self._wake.set()
        w, self._worker = self._worker, None
        if w is not None:
            # a pending exchange finishes first (never cut a reply in half)
            w.join(timeout=max(2.0, 3 * float(self.cfg.hardware.timeout_s)))
        try:
            self.backend.close()
        finally:
            was = self._connected
            self._connected = False
            with self._state:
                self._pending.clear()
                self._busy = False
            if was:
                self._emit("info", "disconnected (PEM left as it is)")

    # ---- commands (validate, store the target, wake the worker) ----------

    def set_wavelength(self, nm) -> float:
        """Ask for a wavelength in nm. Refused (ValueError) outside the limits.
        Returns the value that will be written (rounded to 0.1 nm)."""
        v = _finite("wavelength", nm)
        lim = self.cfg.limits
        if not lim.wavelength_min_nm <= v <= lim.wavelength_max_nm:
            raise ValueError(f"wavelength {v:g} nm refused: outside the limits "
                             f"{lim.wavelength_min_nm:g} .. {lim.wavelength_max_nm:g} nm")
        q = round(round(v / WAVELENGTH_STEP_NM) * WAVELENGTH_STEP_NM, 1)
        self._queue("wavelength", q)
        self._emit("info", f"wavelength -> {q:g} nm"
                           + (f" (rounded from {v:g})" if abs(q - v) > 1e-9 else ""))
        return q

    def set_retardation(self, waves) -> float:
        """Ask for a retardation in waves (0.25 = quarter wave). Refused
        outside the limits. Returns the value written (rounded to 0.001)."""
        v = _finite("retardation", waves)
        lim = self.cfg.limits
        if not lim.retardation_min_waves <= v <= lim.retardation_max_waves:
            raise ValueError(f"retardation {v:g} waves refused: outside the limits "
                             f"{lim.retardation_min_waves:g} .. "
                             f"{lim.retardation_max_waves:g} waves")
        q = round(round(v / RETARDATION_STEP_WAVES) * RETARDATION_STEP_WAVES, 3)
        self._queue("retardation", q)
        self._emit("info", f"retardation -> {q:.3f} waves"
                           + (f" (rounded from {v:g})" if abs(q - v) > 1e-12 else ""))
        return q

    def set_inhibit(self, inhibited: bool) -> None:
        """True = stop the modulation (inhibit), False = modulate."""
        self._queue("inhibit", bool(inhibited))
        self._emit("info", "inhibit -> " + self._inhibit_text(bool(inhibited)))

    # ---- following the laser (config.Follow) ------------------------------

    def set_follow(self, on: bool) -> None:
        """Switch following the laser on or off (follow.enabled). Switching it
        on follows the laser's CURRENT wavelength at once (asked for directly,
        Follower.sync); switching it off leaves the PEM where it is."""
        self.cfg.follow.enabled = bool(on)
        self._apply_follow()
        f = self.cfg.follow
        if on and self._follower is None:
            f.enabled = False                 # nothing is "following" that cannot
            raise ValueError(f"cannot follow {f.source}: {self._follow_error}")
        self._emit("info", f"following {f.source}" + (f" through {f.formula}"
                                                      if f.formula.strip() != "x" else "")
                   if on else "not following the laser any more (PEM left as it is)")

    def _apply_follow(self) -> None:
        """Start, stop or rebuild the follower to match cfg.follow. One whose
        settings did not change is kept (so a hand-set wavelength is not
        overwritten just because some other setting was applied). A new one
        asks the source for its value at once (sync); if the source does not
        answer yet, the PEM follows as soon as it is heard."""
        f = self.cfg.follow
        key = (f.source.strip(), f.formula.strip(), f.endpoint.strip())
        want = bool(f.enabled) and self._connected
        if self._follower is not None and want and key == self._follower_key:
            return
        self._close_follower()
        self._follow_error = ""
        if not want:
            return
        self._follow_refused = None
        try:
            fol = self._make_follower(f.source, f.formula, self._on_laser,
                                      endpoint=f.endpoint, on_event=self._emit)
        except ValueError as exc:            # a bad source / formula / no endpoint
            self._follow_error = str(exc)
            self._emit("error", f"cannot follow {f.source}: {exc}")
            return
        self._follower, self._follower_key = fol, key
        try:
            fol.sync()
        except ValueError:
            pass                              # not up yet: followed when heard

    def _close_follower(self) -> None:
        fl, self._follower, self._follower_key = self._follower, None, None
        if fl is not None:
            fl.close()

    def _on_laser(self, nm: float) -> None:
        """The source value changed: formula(x) arrives here (from the
        follower's thread, or from sync()). Set the PEM to it through the
        ordinary setter. A wavelength outside this PEM's limits is not
        followed; that is said ONCE per value."""
        if not (self._connected and self.cfg.follow.enabled):
            return
        nm = float(nm)
        lim = self.cfg.limits
        if not lim.wavelength_min_nm <= nm <= lim.wavelength_max_nm:
            if self._follow_refused != nm:
                self._follow_refused = nm
                self._emit("warn", f"laser at {nm:g} nm is outside this PEM's limits "
                                   f"({lim.wavelength_min_nm:g} .. {lim.wavelength_max_nm:g} nm): "
                                   f"not followed")
            return
        self._follow_refused = None
        with self._state:
            target = self._wl_target
        if abs(nm - target) <= max(float(self.cfg.follow.tolerance_nm), WAVELENGTH_STEP_NM / 2):
            return                            # already there
        self._emit("info", f"following {self.cfg.follow.source}: {nm:g} nm")
        self.set_wavelength(nm)

    def _queue(self, knob: str, value) -> None:
        if not self._connected:
            raise RuntimeError("not connected to the PEM-100")
        # target, pending and busy in ONE critical section: no status frame
        # can show the new target with busy False (see the module docstring)
        with self._state:
            if knob == "wavelength":
                self._wl_target = value
            elif knob == "retardation":
                self._ret_target = value
            else:
                self._inh_target = value
            self._pending[knob] = value
            self._busy = True
        self._wake.set()

    # ---- the worker: the only thread that talks to the controller --------

    def _run(self) -> None:
        last_poll = time.monotonic()
        while not self._stop.is_set():
            hw = self.cfg.hardware               # live: edited poll_s applies at once
            timeout = max(0.0, float(hw.poll_s) - (time.monotonic() - last_poll))
            self._wake.wait(timeout)
            self._wake.clear()
            if self._stop.is_set():
                break
            try:
                if self._has_pending():
                    self._do_sets()
                else:
                    self._poll()
                    last_poll = time.monotonic()
            except Exception as exc:             # the loop must never die
                self._emit("error", f"worker: {type(exc).__name__}: {exc}")

    def _has_pending(self) -> bool:
        with self._state:
            return bool(self._pending)

    def _do_sets(self) -> None:
        hw = self.cfg.hardware
        attempts = max(1, int(hw.set_attempts))
        tries: dict[str, int] = {}
        while not self._stop.is_set():
            with self._state:
                if not self._pending:
                    break
                knob = next(iter(self._pending))
                value = self._pending[knob]
            ok, why = self._write_and_confirm(knob, value)
            with self._state:
                still = self._pending.get(knob, _MISSING)
                if ok or still != value:
                    # confirmed -- or a newer set replaced it meanwhile, and
                    # that one is written on the next pass of this loop
                    if still == value:
                        del self._pending[knob]
                    if ok:
                        self._faults.pop(knob, None)
                    continue
                tries[knob] = tries.get(knob, 0) + 1
                if tries[knob] < attempts:
                    continue                     # try again
                del self._pending[knob]
                self._faults[knob] = f"{knob} set to {value} was not confirmed: {why}"
            self._emit("error", f"{knob} set to {value} FAILED after {attempts} "
                                f"tries: {why}")
        # Every pending set is written and read back: give the controller's
        # amplitude servo settle_s, then clear busy -- unless a newer set came
        # in meanwhile (then busy stays True and the loop comes back for it).
        self._stop.wait(max(0.0, float(hw.settle_s)))
        with self._state:
            if not self._pending:
                self._busy = False
        if not self._has_pending():
            return
        self._wake.set()

    def _write_and_confirm(self, knob: str, value) -> tuple[bool, str]:
        """Write one setting and read it back. (ok, reason-if-not)."""
        b = self.backend
        try:
            if knob == "wavelength":
                b.set_wavelength_nm(value)
                got = b.read_wavelength_nm()
                ok = abs(got - value) <= WAVELENGTH_STEP_NM / 2
                self._wl = got
            elif knob == "retardation":
                b.set_retardation_waves(value)
                got = b.read_retardation_waves()
                ok = abs(got - value) <= RETARDATION_STEP_WAVES / 2
                self._ret = got
            else:
                b.set_inhibit(value)
                got = b.read_inhibit()
                if got is None:                  # cannot be read: the write is all we have
                    got, ok = value, True
                else:
                    ok = got == value
                self._inh = got
        except Exception as exc:
            self._set_hw_error(f"{knob} set: {exc}")
            return False, str(exc)
        self._set_hw_error("")
        return ok, ("" if ok else f"the controller reads back {got}")

    def _poll(self) -> None:
        """Read the three settings back. A failure keeps the last good value
        and says so in hw_error; a controller changed from its front panel is
        ADOPTED (the target follows), with a warning."""
        b = self.backend
        errors = []
        reads = {}
        for name, read in (("wavelength", b.read_wavelength_nm),
                           ("retardation", b.read_retardation_waves),
                           ("inhibit", b.read_inhibit)):
            if self._has_pending():
                return                           # a set arrived: it goes first
            try:
                reads[name] = read()
            except Exception as exc:
                errors.append(f"{name}: {exc}")
        changed = []
        with self._state:
            if "wavelength" in reads:
                self._wl = reads["wavelength"]
            if "retardation" in reads:
                self._ret = reads["retardation"]
            if reads.get("inhibit") is not None:
                self._inh = reads["inhibit"]
            if not self._pending and not self._busy:
                # Seen holding the target: an old failed-set fault is over.
                # Seen holding something else (front panel, another program):
                # adopt it -- the controller is the truth.
                for knob, now, tgt, step in (
                        ("wavelength", self._wl, self._wl_target, WAVELENGTH_STEP_NM),
                        ("retardation", self._ret, self._ret_target, RETARDATION_STEP_WAVES)):
                    if knob not in reads:
                        continue
                    if abs(now - tgt) <= step / 2:
                        self._faults.pop(knob, None)
                    elif knob not in self._faults:
                        changed.append((knob, tgt, now))
                        if knob == "wavelength":
                            self._wl_target = now
                        else:
                            self._ret_target = now
                if reads.get("inhibit") is not None:
                    if reads["inhibit"] == self._inh_target:
                        self._faults.pop("inhibit", None)
                    elif "inhibit" not in self._faults:
                        changed.append(("inhibit", self._inh_target, reads["inhibit"]))
                        self._inh_target = reads["inhibit"]
        self._set_hw_error("; ".join(errors))
        for knob, was, now in changed:
            self._emit("warn", f"{knob} changed outside this service: {was} -> {now} "
                               f"(adopted)")

    def _set_hw_error(self, text: str) -> None:
        with self._state:
            old, self._hw_error = self._hw_error, text
        if text and text != old:
            self._emit("error", f"hardware read failed, showing the last good values: {text}")
        elif old and not text:
            self._emit("info", "hardware reads work again")

    # ---- status ----------------------------------------------------------

    def status(self) -> Status:
        """A snapshot from brain attributes only -- never touches the serial
        line, so it is instant and can be called from any thread."""
        f = self.cfg.follow
        fl = self._follower
        st = fl.state() if fl is not None else {}
        heard = st.get("target")
        heard = float(heard) if isinstance(heard, (int, float)) else math.nan
        age = st.get("age_s")
        age = float(age) if isinstance(age, (int, float)) else math.nan
        error = st.get("error") or self._follow_error
        with self._state:
            inh = self._inh if self._inhibit_readable else (
                self._inh_target if self._connected else None)
            tol = max(float(f.tolerance_nm), WAVELENGTH_STEP_NM / 2 + 1e-6)
            # follow_ok: what a scan or a person can trust -- following, the
            # laser heard lately, the PEM set to it, confirmed and settled
            follow_ok = (bool(f.enabled) and fl is not None and math.isfinite(heard)
                         and age <= float(f.stale_s) and not self._busy
                         and abs(self._wl_target - heard) <= tol
                         and abs(self._wl - heard) <= tol)
            return Status(
                wavelength_nm=self._wl,
                retardation_waves=self._ret,
                inhibited=inh,
                wavelength_target_nm=self._wl_target,
                retardation_target_waves=self._ret_target,
                inhibit_target=self._inh_target,
                busy=self._busy,
                connected=self._connected,
                inhibit_readable=self._inhibit_readable,
                hw_error=self._hw_error,
                fault="; ".join(self._faults.values()),
                idn=self._idn,
                follow_enabled=bool(f.enabled),
                follow_laser_nm=heard,
                follow_ok=follow_ok,
                follow_error=str(error or ""),
            )

    # ---- settings (Settings dialog / wire) -------------------------------

    def get_config(self) -> Config:
        return self.cfg

    def apply_config(self) -> None:
        """Called after set_config / the Settings dialog edited self.cfg in place.
        Nothing is written to the controller: limits only decide what the NEXT
        set may ask for (a value outside new limits is left alone, with a
        warning), and poll_s / settle_s / set_attempts are read live."""
        lim = self.cfg.limits
        if not lim.wavelength_min_nm <= self._wl_target <= lim.wavelength_max_nm:
            self._emit("warn", f"the wavelength set now ({self._wl_target:g} nm) is "
                               f"outside the new limits; left as is")
        if not lim.retardation_min_waves <= self._ret_target <= lim.retardation_max_waves:
            self._emit("warn", f"the retardation set now ({self._ret_target:.3f} waves) "
                               f"is outside the new limits; left as is")
        # following: start / stop / rebuild only if those settings changed
        was = self._follower is not None
        self._apply_follow()
        now = self._follower is not None
        if now != was:
            self._emit("info", f"following {self.cfg.follow.source}"
                       if now else "not following the laser any more (PEM left as it is)")

    # ---- internals -------------------------------------------------------

    @staticmethod
    def _inhibit_text(inh) -> str:
        return "unknown" if inh is None else ("INHIBITED" if inh else "modulating")

    def _emit(self, level: str, msg: str) -> None:
        self._on_event(level, msg)


_MISSING = object()
