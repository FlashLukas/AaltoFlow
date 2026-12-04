"""The Gaussmeter: the brain between the wire and the GM08 backend.

READ ONLY, EXCEPT THE RANGE. The GM08's units and mode are set on the
meter's own keys; this module reads them and reports them, and never sends a
command that changes them. The range is the one setting it changes, and only
when asked (`set_range`; Lukas, 2026-12-03: "add range setting"). Starting
the service changes nothing on the meter.

Two ways to read the field:

  live      the latest reading from the polling thread (status `field_mT`).
            Right for a front panel and a plot. Not guaranteed fresh for a
            scan point.

  acquire   the scan-safe read. `acquire()` returns an id at once (the suite's
            fire-and-forget contract). The polling thread then averages the
            next `acquisition.readings` readings that STARTED at least
            `acquisition.settle_s` after the trigger, and latches mean and
            standard deviation as `sample`. Callers wait until status shows
            `acq_id` == their id AND `acquiring` False -- the id check stops a
            stale "not acquiring" frame from the previous point fooling them
            (suite gotcha #17).

What a reading IS follows the meter: every reading brings its own range and
units byte (so an auto-range switch or a unit changed on the keys can never
scale a number wrongly), and the mode (DC / AC / peak / hold) and the probe
are re-read every `hardware.sync_s` seconds and once before every
acquisition. Only the DC mode gives `measured_field_mT`, the key a field-
source subscriber files with its data.

The field factor (config calibration.field_factor, Lukas 2026-12-03): every
field this module reports is the meter's reading times the factor, for a
probe that sits off the magnet's centre. `meter_field_mT` and the display
value stay what the meter itself reads, so the two can always be compared.
A changed factor is logged, saved to the .ini (config_path) and flags an
acquisition that already counted readings with the old one.

The zero offset (config calibration.offset_rangeN_mT, Lukas 2026-12-04): one
per range, because the meter's zero differs per range and an auto-ranging
meter changes range by itself. Each DC reading has the offset of ITS OWN
range subtracted before the factor:

    field_mT = (meter_field_mT - offset[range]) x field_factor

`acquire_offset()` ("Acquire offset now") averages the next
`offset_readings` readings with the probe in zero field and stores the mean
as the offset of the range they were taken on. Nothing is sent to the meter
for this: its own null / auto-zero keys are setters this module never sends.

Threads and locks (the suite's rules for a polled detector):

  * ONE polling thread owns the readings. `status()` only copies what that
    thread stored and never touches the hardware, so a slow USB answer cannot
    stall the status publisher, and an unplugged meter shows as `hw_error`
    instead of a healthy-looking panel full of old numbers.
  * EVERY backend call runs under `_hw` (an RLock).
  * The snapshot is BUILT in status() from brain attributes, never edited in
    place (gotcha #1).
  * An acquisition's result and its "done" become visible in ONE critical
    section (gotcha #28).
"""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass, field

from .backends.base import (FLAG_OK, MODE_WORDS, RANGE_AUTO, Gm08Backend, decode,
                            mode_name, probe_letters, probe_name)
from .config import Config

_NAN = float("nan")

# The modes whose reading has a DC zero to correct. An AC reading is an
# amplitude: subtracting a DC zero from it would be wrong.
OFFSET_MODES = ("dc", "dc_peak")
N_RANGES = 4


@dataclass
class Status:
    """One snapshot of the gaussmeter, for status() and the wire."""

    connected: bool
    idn: str = ""
    hw_error: str = ""
    # the probe, as the meter reports it
    probe: str = ""                    # its letters: 'T', 'lT', 'fA' ...
    probe_code: int = -1
    probe_desc: str = ""               # 'Hall transverse'
    # the live reading
    field_mT: float = _NAN             # the reading now, in mT (whatever the mode), x field_factor
    meter_field_mT: float = _NAN       # the same reading WITHOUT the factor (what the meter reads)
    field_factor: float = 1.0          # calibration.field_factor in use
    field_offset_mT: float = 0.0       # the zero offset subtracted from THIS reading (0 outside DC)
    offsets_mT: list = field(default_factory=lambda: [0.0] * 4)   # per range 0..3
    offset_busy: bool = False          # "Acquire offset now" is collecting readings
    offset_progress: float = 0.0
    measured_field_mT: float = _NAN    # DC field only (NaN otherwise) -- for field-source subscribers
    quantity: str = "DC field"         # what field_mT and the acquired sample ARE
    value: float = _NAN                # the number as the meter shows it ...
    unit: str = ""                     # ... in this unit (T, G, A/m, Oe)
    raw: int = 0                       # the meter's raw count
    flag: str = ""                     # "" or "overload"
    read_ms: float = _NAN              # how long the last reading took
    readings: int = 0                  # live readings since start
    # the meter's settings, as read (never set here)
    mode: str = "dc"
    range: int = -1                    # 0..3
    auto_range: bool = False
    range_setting: str = ""            # "0".."3" or "auto": what set_range takes (as read back)
    resolution_mT: float = _NAN        # what one count is worth on this range
    full_scale_mT: float = _NAN        # the largest field this range measures (+-)
    settle_s: float = 0.0
    # acquisition
    acq_readings: int = 1
    acq_id: int = 0
    acquiring: bool = False
    acq_progress: float = 0.0
    sample: dict = field(default_factory=dict)


def _clamp(value: float, lo: float, hi: float) -> tuple[float, bool]:
    if value < lo:
        return lo, True
    if value > hi:
        return hi, True
    return value, False


def _finite(value, what: str) -> float:
    """float(value), refusing NaN and inf -- NaN passes every `<`/`>` clamp."""
    v = float(value)
    if not math.isfinite(v):
        raise ValueError(f"{what} must be a finite number, got {value!r}")
    return v


class Gaussmeter:
    def __init__(self, backend: Gm08Backend, cfg: Config | None = None,
                 clock=time.monotonic, config_path: str | None = None):
        self.backend = backend
        self.cfg = cfg or Config()
        self._clock = clock
        # where apply_config saves, so a changed field factor survives a
        # restart (None: nothing is saved, e.g. tests and the local simulator)
        self.config_path = config_path
        # the factor IN USE: cfg may be edited in place over the wire, so the
        # brain keeps the last value that passed apply_config's checks
        self._factor = self._valid_factor(self.cfg.calibration.field_factor, 1.0)
        self.cfg.calibration.field_factor = self._factor
        # the zero offsets IN USE, one per range (same reason as _factor). The
        # list is REPLACED, never edited, so the poll thread always sees a
        # whole set.
        self._offsets = [self._valid_offset(self._cfg_offset(r), 0.0)
                         for r in range(N_RANGES)]
        for r, v in enumerate(self._offsets):
            self._set_cfg_offset(r, v)
        self._hw = threading.RLock()        # serialises EVERY backend call
        self._lock = threading.Lock()       # guards readings + acquisition

        self._connected = False
        self._idn = ""
        self._hw_error = ""
        self._last_err_emit = -1e9

        # the meter's state, READ from it (written by start / the poll thread)
        self._probe_code = -1
        self._mode = "dc"
        self._next_sync = 0.0
        self._sync_now = False              # set by acquire(): re-read first

        # written only by the polling thread (under _lock)
        self._reading: dict = {}
        self._read_ms = _NAN
        self._n_read = 0

        # acquisition state (under _lock)
        self._acq_id = 0
        self._acq: dict | None = None
        self._sample: dict = {}
        self._zero: dict | None = None      # "Acquire offset now" in progress

        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        # replaced by the service / GUI to forward events; default = no-op
        self._on_event = lambda level, msg: None

    # ---- lifecycle -----------------------------------------------------------

    def start(self, poll: bool = True) -> None:
        """Open the meter, READ its probe and mode, start polling. Nothing is
        written to the meter. `poll=False` skips the thread, so a test can
        drive `poll_once()` by hand."""
        with self._hw:
            # open() claims the device (hwlock) -- a HardwareBusy from it
            # means another service owns the meter and simply propagates.
            self.backend.open()
            try:
                self._idn = self._try(self.backend.idn, "")
                self._connected = True
                self._probe_code = int(self.backend.read_probe())
                self._mode = mode_name(self.backend.read_mode())
            except BaseException:
                # half-way failure: release the device so it is not "busy"
                self._connected = False
                try:
                    self.backend.close()
                except Exception:
                    pass
                raise
        self._next_sync = self._clock() + float(self.cfg.hardware.sync_s)
        self._emit("info", f"connected: {self._idn or 'GM08'}")
        self._emit("info", f"probe '{probe_letters(self._probe_code)}' "
                           f"({probe_name(self._probe_code)}); meter in "
                           f"{self._mode.upper()} mode (units and mode are set on the "
                           "meter's keys; the range can be set here)")
        if self._mode != "dc":
            self._emit("warn", f"the meter is in {self._mode.upper()} mode: readings "
                               f"are the {self.quantity()}, and measured_field_mT "
                               "(the field-source key) is empty")
        if poll:
            self._stop.clear()
            self._thread = threading.Thread(target=self._poll_loop,
                                            name="gm08-poll", daemon=True)
            self._thread.start()

    def shutdown(self, keep_outputs: bool = False) -> None:
        """Stop polling and disconnect. Safe to call more than once. A
        gaussmeter drives nothing, so there is no output to make safe; the
        meter is left exactly as it is. `keep_outputs` (the restart flag of
        the universal `shutdown` verb) therefore changes nothing here."""
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=3.0)
        self._thread = None
        was = self._connected
        try:
            with self._hw:
                self.backend.close()
        finally:
            self._connected = False
            with self._lock:
                self._acq = None
            if was:
                self._emit("info", "disconnected")

    # ---- what a reading is ----------------------------------------------------

    def quantity(self) -> str:
        """What field_mT and an acquired sample ARE, in words (follows the
        meter's mode, read from it)."""
        return MODE_WORDS.get(self._mode, self._mode)

    def probe_desc(self) -> str:
        if self._probe_code < 0:
            return ""
        return probe_name(self._probe_code)

    def settle_s(self) -> float:
        return float(self.cfg.acquisition.settle_s)

    def acquire_timeout_s(self) -> float:
        """How long a client should wait for one acquisition before giving up:
        the settling wait plus 0.5 s per reading (one takes ~0.27 s) plus the
        configured margin."""
        n = max(1, int(self.cfg.acquisition.readings))
        return float(self.cfg.acquisition.timeout_s) + self.settle_s() + 0.5 * n

    # ---- the only settings: how to acquire --------------------------------------

    def set_acquisition(self, readings: int | None = None,
                        settle_s: float | None = None) -> None:
        """Readings per acquisition and/or the settling wait. These are THIS
        module's settings, not the meter's."""
        lim, a = self.cfg.limits, self.cfg.acquisition
        notes = []
        if readings is not None:
            n = int(round(_finite(readings, "readings")))
            value, clamped = _clamp(n, lim.readings_min, lim.readings_max)
            a.readings = int(value)
            notes.append(f"{int(value)} readings" + (" (clamped)" if clamped else ""))
        if settle_s is not None:
            value, clamped = _clamp(_finite(settle_s, "settle_s"), 0.0, lim.settle_max_s)
            a.settle_s = float(value)
            notes.append(f"settle {value:g} s" + (" (clamped)" if clamped else ""))
        if not notes:
            raise ValueError("readings or settle_s")
        self._emit("info", "acquire: " + ", ".join(notes))

    # ---- the one meter setting: the range ------------------------------------------

    RANGE_CHOICES = ("auto", "0", "1", "2", "3")

    def set_range(self, rng) -> str:
        """Put the meter on range 0..3 (0 = coarsest, 3 = finest) or "auto".
        The next reading brings the range byte back: that is the
        confirmation (status `range_setting`). Returns the setting sent."""
        text = str(rng).strip().lower()
        if text in ("4", "a"):
            text = "auto"
        if text.endswith(".0"):
            text = text[:-2]                   # 2.0 from a JSON number
        if text not in self.RANGE_CHOICES:
            raise ValueError(f"range {rng!r}: one of {', '.join(self.RANGE_CHOICES)}")
        if not self._connected:
            raise ValueError("not connected")
        code = RANGE_AUTO if text == "auto" else int(text)
        with self._hw:
            self.backend.set_range(code)
        with self._lock:
            if self._acq is not None and self._acq["taken"] > 0:
                # readings on the old range are already in its mean, and the
                # meter needs a moment on the new one
                self._acq["flags"].add("settings changed")
        self._emit("info", f"range set to {text}")
        return text

    def reread_probe(self) -> None:
        """Ask the meter again which probe is plugged in and which mode it is
        in (after swapping the probe). Queries only."""
        if not self._connected:
            raise ValueError("not connected")
        self._sync()

    # ---- the scan-safe read ---------------------------------------------------

    def acquire(self) -> int:
        """Start an acquisition; returns its id immediately. The clock starts
        NOW: call it after everything the measurement depends on has been set."""
        if not self._connected:
            raise ValueError("not connected")
        n = max(1, int(self.cfg.acquisition.readings))
        with self._lock:
            # id and "acquiring" change TOGETHER, under the lock, so no status
            # snapshot can ever show the new id with a stale "not acquiring".
            self._acq_id += 1
            self._acq = {"id": self._acq_id, "t0": self._clock() + self.settle_s(),
                         "want": n, "vals": [], "taken": 0, "flags": set()}
            # re-read mode and probe before the first reading that counts, so
            # the reported quantity is the meter's NOW
            self._sync_now = True
            return self._acq_id

    def get_sample(self) -> dict:
        with self._lock:
            return dict(self._sample)

    # ---- the zero offset ------------------------------------------------------------

    def acquire_offset(self) -> int:
        """"Acquire offset now": the probe must be in ZERO field (a zero-gauss
        chamber, or far from any magnet). Averages the next
        `calibration.offset_readings` readings and stores the mean as the
        offset of the range they were taken on. Returns at once with the
        number of readings; status `offset_busy` goes False when done (the
        event log says the result). Readings already queued do not count,
        and if the range changes meanwhile (auto range stepping) the count
        starts again on the new range."""
        if not self._connected:
            raise ValueError("not connected")
        if self._mode not in OFFSET_MODES:
            raise ValueError(f"the meter is in {self._mode.upper()} mode: a zero "
                             "offset is taken in DC mode")
        lim = self.cfg.limits
        n = int(_clamp(int(self.cfg.calibration.offset_readings),
                       lim.readings_min, lim.readings_max)[0])
        now = self._clock()
        with self._lock:
            if self._zero is not None:
                raise ValueError("already acquiring an offset")
            # give up if no range holds still long enough: twice the time the
            # readings need, plus the ~3 s auto range takes to settle
            self._zero = {"t0": now, "want": n, "vals": [], "range": None,
                          "deadline": now + 1.0 * n + 10.0}
        self._emit("info", f"acquiring the zero offset: {n} readings on the meter's "
                           "current range (the probe must be in zero field)")
        return n

    def offsets_mT(self) -> list:
        return list(self._offsets)

    # ---- status ------------------------------------------------------------------

    def status(self) -> Status:
        """A snapshot. Never touches the hardware (see the module docstring)."""
        with self._lock:
            a = self._acq
            r = dict(self._reading)
            b = r.get("field_mT", _NAN)
            # A number that is not a measurement must not look like one: after
            # a failed read or in overload, measured_field_mT (what a field
            # SOURCE subscriber files with its data) goes NaN; field_mT keeps
            # the raw value for the panel, next to `flag`.
            valid = (self._connected and not self._hw_error
                     and not r.get("flag") and math.isfinite(b))
            return Status(
                connected=self._connected, idn=self._idn, hw_error=self._hw_error,
                probe=probe_letters(self._probe_code) if self._probe_code >= 0 else "",
                probe_code=self._probe_code, probe_desc=self.probe_desc(),
                field_mT=b,
                meter_field_mT=r.get("meter_field_mT", _NAN),
                field_factor=self._factor,
                field_offset_mT=r.get("field_offset_mT", 0.0),
                offsets_mT=list(self._offsets),
                offset_busy=self._zero is not None,
                offset_progress=(0.0 if self._zero is None
                                 else len(self._zero["vals"]) / self._zero["want"]),
                measured_field_mT=b if (self._mode == "dc" and valid) else _NAN,
                quantity=self.quantity(),
                value=r.get("value", _NAN), unit=r.get("unit", ""),
                raw=int(r.get("raw", 0)), flag=r.get("flag", ""),
                read_ms=self._read_ms, readings=self._n_read,
                mode=self._mode, range=int(r.get("range", -1)),
                auto_range=bool(r.get("auto_range", False)),
                range_setting=("auto" if r.get("auto_range") else str(int(r["range"])))
                if int(r.get("range", -1)) >= 0 else "",
                resolution_mT=r.get("resolution_mT", _NAN),
                full_scale_mT=r.get("full_scale_mT", _NAN),
                settle_s=self.settle_s(),
                acq_readings=int(self.cfg.acquisition.readings),
                acq_id=self._acq_id, acquiring=a is not None,
                acq_progress=0.0 if a is None else a["taken"] / a["want"],
                sample=dict(self._sample),
            )

    # ---- config (Settings dialog / wire) ------------------------------------------

    def get_config(self) -> Config:
        return self.cfg

    def _valid_factor(self, value, fallback: float) -> float:
        """A usable field factor: finite and positive, clamped to the limits;
        anything else (NaN, 0, -1, text) gives `fallback`."""
        lim = self.cfg.limits
        try:
            f = float(value)
        except (TypeError, ValueError):
            return fallback
        if not math.isfinite(f) or f <= 0:
            return fallback
        return float(_clamp(f, lim.field_factor_min, lim.field_factor_max)[0])

    def field_factor(self) -> float:
        return self._factor

    def _cfg_offset(self, rng: int):
        return getattr(self.cfg.calibration, f"offset_range{rng}_mT")

    def _set_cfg_offset(self, rng: int, value: float) -> None:
        setattr(self.cfg.calibration, f"offset_range{rng}_mT", float(value))

    def _valid_offset(self, value, fallback: float) -> float:
        """A usable zero offset: finite and within +-limits.offset_max_mT;
        anything else gives `fallback` (an offset is never clamped: a clamped
        offset would be a wrong one)."""
        try:
            v = float(value)
        except (TypeError, ValueError):
            return fallback
        if not math.isfinite(v) or abs(v) > float(self.cfg.limits.offset_max_mT):
            return fallback
        return v

    def apply_config(self) -> None:
        """Re-clamp cfg (possibly edited in place over the wire), adopt a new
        field factor and save the .ini. Nothing is sent to the meter: none of
        these settings is the meter's."""
        lim, a, hw = self.cfg.limits, self.cfg.acquisition, self.cfg.hardware
        cal = self.cfg.calibration
        asked = cal.field_factor
        new = self._valid_factor(asked, self._factor)
        cal.field_factor = new
        if new != self._factor:
            old, self._factor = self._factor, new
            with self._lock:
                if self._acq is not None and self._acq["taken"] > 0:
                    # readings with the old factor are already in its mean
                    self._acq["flags"].add("settings changed")
            self._emit("warn", f"field factor {old:g} -> {new:g}: every field is now "
                               f"the meter's reading x {new:g}")
        elif not (isinstance(asked, (int, float)) and float(asked) == new):
            self._emit("warn", f"field factor {asked!r} refused or clamped: "
                               f"kept {new:g} (allowed {lim.field_factor_min:g}"
                               f"..{lim.field_factor_max:g})")
        new_offsets = list(self._offsets)
        for rng in range(N_RANGES):
            asked = self._cfg_offset(rng)
            v = self._valid_offset(asked, self._offsets[rng])
            self._set_cfg_offset(rng, v)
            if v != self._offsets[rng]:
                self._emit("warn", f"zero offset of range {rng}: "
                                   f"{fmt_mT(self._offsets[rng])} -> {fmt_mT(v)}")
                new_offsets[rng] = v
            elif not (isinstance(asked, (int, float)) and float(asked) == v):
                self._emit("warn", f"zero offset of range {rng} {asked!r} refused: kept "
                                   f"{fmt_mT(v)} (allowed +-{lim.offset_max_mT:g} mT)")
        if new_offsets != self._offsets:
            self._offsets = new_offsets
            with self._lock:
                if self._acq is not None and self._acq["taken"] > 0:
                    self._acq["flags"].add("settings changed")
        cal.offset_readings = int(_clamp(int(cal.offset_readings),
                                         lim.readings_min, lim.readings_max)[0])
        a.readings = int(_clamp(int(a.readings), lim.readings_min, lim.readings_max)[0])
        a.settle_s = float(_clamp(float(a.settle_s), 0.0, lim.settle_max_s)[0])
        hw.poll_hz = float(_clamp(float(hw.poll_hz), 0.1, 50.0)[0])
        hw.sync_s = float(_clamp(float(hw.sync_s), 0.5, 3600.0)[0])
        self._emit("info", "settings applied")
        self._save()

    def _save(self) -> None:
        """Write the .ini (if this brain has one), so factor and offsets
        survive a restart."""
        if self.config_path:
            try:
                self.cfg.save(self.config_path)
            except OSError as exc:
                self._emit("error", f"could not save {self.config_path}: {exc}")

    # ---- polling --------------------------------------------------------------------

    def _poll_loop(self) -> None:
        while not self._stop.is_set():
            period = 1.0 / max(0.1, float(self.cfg.hardware.poll_hz))
            t = self._clock()
            self.poll_once()
            # a reading itself takes ~0.27 s on the real meter; only sleep
            # what is left of the period
            self._stop.wait(max(0.005, period - (self._clock() - t)))

    def poll_once(self) -> None:
        """One reading, then advance any acquisition. Public so tests and
        single-threaded scripts can drive it."""
        try:
            if self._sync_now or self._clock() >= self._next_sync:
                self._sync()
            with self._hw:
                t_start = self._clock()
                raw, rng, units = self.backend.read_reading()
                t_end = self._clock()
            r = decode(raw, rng, units, self._probe_code)
            # the meter's own reading; minus the zero offset of the range THIS
            # reading was taken on (DC only); times the factor = at the sample
            r["meter_field_mT"] = r["field_mT"]
            k = int(r["range"])
            off = (self._offsets[k]
                   if self._mode in OFFSET_MODES and 0 <= k < N_RANGES else 0.0)
            r["field_offset_mT"] = off
            r["field_mT"] = (r["field_mT"] - off) * self._factor
        except Exception as exc:          # never let the polling thread die
            self._report_hw_error(exc)
            return

        with self._lock:
            recovered = bool(self._hw_error)
            self._hw_error = ""
            self._reading = r
            self._read_ms = (t_end - t_start) * 1e3
            self._n_read += 1
            self._advance_acquisition(t_start, r["field_mT"], r["flag"])
            zero_done = self._advance_offset(t_start, r)
        if zero_done is not None:
            # outside the lock: the event goes out and the .ini is written
            level, msg, stored = zero_done
            self._emit(level, msg)
            if stored:
                self._save()
        if recovered:
            self._emit("info", "hardware reads recovered")
            # a meter that was unplugged may come back with another probe
            self._sync_now = True

    def _sync(self) -> None:
        """Re-read the probe and the mode (QUERIES ONLY); adopt and log a change."""
        self._sync_now = False
        self._next_sync = self._clock() + float(self.cfg.hardware.sync_s)
        with self._hw:
            code = int(self.backend.read_probe())
            mode = mode_name(self.backend.read_mode())
        changed = []
        if code != self._probe_code:
            changed.append(f"probe '{probe_letters(code)}' ({probe_name(code)})")
        if mode != self._mode:
            changed.append(f"{mode.upper()} mode")
        if not changed:
            return
        self._probe_code, self._mode = code, mode
        with self._lock:
            if self._acq is not None and self._acq["taken"] > 0:
                # this acquisition already counted readings taken BEFORE the
                # change: its mean mixes two settings
                self._acq["flags"].add("settings changed")
        self._emit("warn", "changed on the meter: " + ", ".join(changed)
                           + f"; readings are now the {self.quantity()}")

    def _advance_acquisition(self, t_start: float, value: float, flag: str) -> None:
        """Called with _lock held. Only readings that STARTED after the trigger
        plus the settling time count; the result and "done" are published in
        this same critical section (gotcha #28)."""
        a = self._acq
        if a is None or t_start < a["t0"]:
            return
        # EVERY reading counts toward `want`, but only valid ones enter the
        # mean: an overloaded reading is pinned at the end of the count range.
        # Counting them anyway means an acquisition always FINISHES (with NaN
        # and a flag) instead of hanging until the client's timeout.
        a["taken"] += 1
        if flag:
            a["flags"].add(flag)
        elif math.isfinite(value):
            a["vals"].append(value)
        if a["taken"] < a["want"]:
            return
        vals = a["vals"]
        n = len(vals)
        mean = sum(vals) / n if n else _NAN
        std = (math.sqrt(sum((v - mean) ** 2 for v in vals) / (n - 1)) if n > 1
               else (0.0 if n == 1 else _NAN))
        r = self._reading
        self._sample = {"acq_id": a["id"], "field_mT": mean, "std_mT": std, "n": n,
                        "field_factor": self._factor,
                        "field_offset_mT": r.get("field_offset_mT", 0.0),
                        "flag": ",".join(sorted(a["flags"])),
                        "mode": self._mode, "quantity": self.quantity(),
                        "unit": r.get("unit", ""), "range": r.get("range", -1),
                        "resolution_mT": r.get("resolution_mT", _NAN),
                        "time": time.time()}
        self._acq = None

    def _advance_offset(self, t_start: float, r: dict):
        """Called with _lock held. One reading for "Acquire offset now".
        Returns None while collecting, else (level, message, stored) for the
        caller to emit outside the lock."""
        z = self._zero
        if z is None or t_start < z["t0"]:
            return None

        def fail(why: str):
            self._zero = None
            return ("warn", f"zero offset NOT taken: {why}; offsets unchanged", False)

        if t_start > z["deadline"]:
            return fail("timed out (the range kept changing?)")
        if self._mode not in OFFSET_MODES:
            return fail(f"the meter went to {self._mode.upper()} mode")
        if r.get("flag"):
            return fail(f"{r['flag']}: the probe is not in zero field")
        rng = int(r.get("range", -1))
        if not 0 <= rng < N_RANGES:
            return fail("no range in the reading")
        if rng != z["range"]:
            # first reading, or auto range stepped: count on THIS range only
            z["range"], z["vals"] = rng, []
        v = r.get("meter_field_mT", _NAN)
        if not math.isfinite(v):
            return fail("a reading was not a number")
        z["vals"].append(v)
        if len(z["vals"]) < z["want"]:
            return None
        vals = z["vals"]
        n = len(vals)
        mean = sum(vals) / n
        std = math.sqrt(sum((x - mean) ** 2 for x in vals) / (n - 1)) if n > 1 else 0.0
        lim = float(self.cfg.limits.offset_max_mT)
        if abs(mean) > lim:
            return fail(f"the mean {fmt_mT(mean)} is beyond +-{lim:g} mT: "
                        "is the probe in zero field?")
        old = self._offsets[rng]
        new = list(self._offsets)
        new[rng] = mean
        self._offsets = new
        self._set_cfg_offset(rng, mean)
        self._zero = None
        if self._acq is not None and self._acq["taken"] > 0:
            self._acq["flags"].add("settings changed")
        return ("info", f"zero offset of range {rng}: {fmt_mT(mean)} (was "
                        f"{fmt_mT(old)}; mean of {n} readings, std {fmt_mT(std)}); "
                        "subtracted from every DC reading on that range", True)

    def _report_hw_error(self, exc: Exception) -> None:
        msg = f"{type(exc).__name__}: {exc}"
        with self._lock:
            self._hw_error = msg
        now = self._clock()
        if now - self._last_err_emit >= 5.0:      # rate-limit: one event per 5 s
            self._last_err_emit = now
            self._emit("error", f"hardware read failed: {msg}")

    @staticmethod
    def _try(fn, default):
        """For optional queries: a meter that refuses one should not stop start-up."""
        try:
            return fn()
        except Exception:
            return default

    def _emit(self, level: str, msg: str) -> None:
        self._on_event(level, msg)


def fmt_mT(value: float) -> str:
    """Human-scaled field for the event log (ASCII: 'uT')."""
    v = float(value)
    if not math.isfinite(v):
        return "--"
    if abs(v) >= 1000:
        return f"{v / 1000:.4g} T"
    if abs(v) >= 1:
        return f"{v:.4g} mT"
    return f"{v * 1000:.4g} uT"


__all__ = ["Gaussmeter", "Status", "FLAG_OK", "OFFSET_MODES", "fmt_mT"]
