"""The Camera: the brain between the wire and the backend (simulated or real).

Deliberately small (Lukas, 2026-12-02: "simplest possible camera module ...
just for image acquisition ... few settings as exposure"). It does three things:

  SETTINGS   exposure (ms), gain (master gain 0..100) and frame rate (fps).
             A frame cannot expose longer than it lasts: an exposure longer
             than the chosen frame rate allows LOWERS the frame rate just
             enough, and a shorter one brings the chosen rate back (asked for
             on the MO PC, 2026-12-02). An explicit frame-rate change still
             wins: it shortens a too-long exposure, with a warning.
             A setter clamps the value to the camera's limits (and the
             config's envelope), stores it as a REQUEST and returns at once;
             the grab thread applies it to the camera between two frames.
             Why not apply it in the setter: a frame in progress holds the
             camera for up to a whole exposure (seconds), and a command must
             not wait that long. `settings_pending` in the status says a
             request is not applied yet; a scan waits for it to clear.

  LIVE VIEW  `live` on = the grab thread takes frames back to back. Each
             frame is a NEW exposure (backends/base.py), the latest is
             `get_frame("latest")`, and `mean` / `max` in the status follow it.

  SNAPSHOT   the scan-safe read. `snapshot()` returns an id at once. The grab
             thread then takes a frame that STARTED after the trigger and
             after every requested setting was applied, and latches it as THE
             sample: `get_frame("sample")`, `get_image("sample")`,
             status().sample. Callers wait until status shows `acq_id` == their
             id AND `acquiring` False (gotcha #17). A frame already being
             exposed when the trigger (or a setting) arrives is never used:
             it began before the thing the scan just changed.

Threads and locks, the suite's rules:
  * ONE grab thread talks to the backend (plus start/shutdown). status() only
    copies what it stored and never touches the hardware.
  * Setters change brain attributes, never the snapshot (gotcha #1).
  * Clearing `acquiring` and publishing the sample happen in ONE critical
    section (gotcha #28): no status frame can say "#n done" while the sample
    is still #n-1.

When grabs FAIL (found on the MO PC, 2026-12-02: behind a USB hub every grab
returned a transfer error, and the log got one "grab failed" line per attempt
while a snapshot retried for ever):
  * one error EVENT when a bad stretch starts, `hw_error` set for as long as
    it lasts, one info event "grabbing again" when a grab works -- nothing in
    between; a pause of FAIL_BACKOFF_S between attempts, so a dead link does
    not spin. While failing the thread keeps trying even with live view off,
    so `hw_error` clears by itself once the link is back (a scan paused on it
    then goes on).
  * a snapshot that saw `acquisition.snapshot_retries` failed grabs in a row
    is ENDED as failed: the sample says `failed` + `error`, its numbers are
    NaN, it has no picture -- latched together with `acquiring` false (gotcha
    #28). A scan waiting for that id therefore stops waiting, and its
    detectors read NaN (or an error for the image), never the previous frame;
    `hw_error` is still set, so scan-core pauses the scan on it.
"""

from __future__ import annotations

import json
import math
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from . import imaging
from .config import Config

_NAN = float("nan")
FULL_SCALE = 255                     # 8-bit pixels: 255 = saturated

#: Sanity envelope for the simulated scene, name -> (min, max).
SIM_LIMITS = {
    "spot_counts_per_ms": (0.0, 1e4),
    "background_counts_per_ms": (0.0, 1e4),
    "spot_sigma_px": (1.0, 2000.0),
    "dark_counts": (0.0, 255.0),
    "read_noise": (0.0, 100.0),
}

COLOR_CHOICES = ("auto", "mono", "rgb")
DEFAULT_PICTURE_DIR = Path(__file__).resolve().parents[2] / "pictures"


@dataclass
class Status:
    """One snapshot of the camera, for status() and the wire. No pixels: the
    status goes out 10 times a second; frames are fetched with get_frame."""

    connected: bool
    simulated: bool = True
    hw_error: str = ""
    model: str = ""
    serial: str = ""
    sensor: str = ""
    width: int = 0
    height: int = 0
    color: bool = False
    # settings: what was asked for (echo) and what the camera reports
    exposure_set_ms: float = _NAN
    exposure_ms: float = _NAN
    exposure_min_ms: float = _NAN
    exposure_max_ms: float = _NAN
    gain_set: int = 0
    gain: int = 0
    frame_rate_set_fps: float = _NAN
    frame_rate_fps: float = _NAN
    frame_rate_min_fps: float = _NAN
    frame_rate_max_fps: float = _NAN
    pixel_clock_MHz: float = _NAN
    settings_pending: bool = False
    image_binning: int = 4
    # the live view
    live: bool = False
    grabbing: bool = False
    frames_received: int = 0
    fps_measured: float = _NAN
    mean: float = _NAN               # latest frame (LIVE, not scan-safe)
    max: float = _NAN
    saturated: bool = False
    # the snapshot
    acq_id: int = 0
    acquiring: bool = False
    sample: dict = field(default_factory=dict)


def _clamp(value, lo, hi):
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


class Camera:
    #: seconds between two attempts while grabs fail (tests set 0)
    FAIL_BACKOFF_S = 0.5

    def __init__(self, backend, cfg: Config | None = None, clock=time.monotonic):
        self.backend = backend
        self.cfg = cfg or Config()
        self._clock = clock
        self._hw = threading.RLock()        # serialises EVERY backend call
        self._lock = threading.Lock()       # guards everything below

        self._connected = False
        self._info: dict = {}
        self._hw_error = ""
        self._failing = False             # inside a stretch of failed grabs

        # camera state as last READ from the camera
        self._exp = _NAN
        self._exp_range = (_NAN, _NAN, _NAN)
        self._gain = 0
        self._fps = _NAN
        self._fps_range = (_NAN, _NAN)
        self._pclk = _NAN
        # what was asked for (the echo a scan waits on) and what is not applied yet
        self._exp_set = _NAN
        self._gain_set = 0
        self._fps_set = _NAN
        # the frame rate the USER chose (set_frame_rate, or adopted at start).
        # _fps_set may be LOWER while a long exposure needs a longer frame;
        # it returns to this value when the exposure allows (set_exposure).
        self._fps_user = _NAN
        self._pending: dict = {}

        self._live = False
        self._grabbing = False
        self._frame_id = 0
        self._latest: dict | None = None   # {"frame", "t", "frame_id", meta...}
        self._fps_meas = _NAN
        self._last_done = None

        self._acq_id = 0
        self._acq: dict | None = None
        self._sample: dict = {}
        self._sample_frame: np.ndarray | None = None

        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        # replaced by the service / GUI to forward events; default = no-op
        self._on_event = lambda level, msg: None

    @property
    def simulated(self) -> bool:
        return bool(getattr(self.backend, "simulated", True))

    # ---- lifecycle ---------------------------------------------------------------

    def start(self, run: bool = True) -> None:
        """Open the camera, ADOPT its state, start the grab thread.

        `run=False` skips the thread, so a test can drive `step()` by hand."""
        self._sanitise_config()
        with self._hw:
            self.backend.open()
            info = dict(self.backend.info())
            warnings = list(getattr(self.backend, "open_warnings", []) or [])
        self._info = info
        self._connected = True
        self._emit("info", f"connected: {info.get('model', '?')} S/N {info.get('serial', '?')}, "
                           f"{info.get('width')} x {info.get('height')}"
                           + (", colour" if info.get("color") else ", mono"))
        for w in warnings:                       # e.g. a pixel clock snapped
            self._emit("warn", w)
        self._read_settings()
        with self._lock:
            self._exp_set, self._gain_set, self._fps_set = self._exp, self._gain, self._fps
            self._fps_user = self._fps
            self._live = bool(self.cfg.view.live_at_start)
        # Lukas's rule (2026-09-27): read the state at start, change nothing
        # (the pixel clock is the one exception, and only when the config asks)
        asked = float(self.cfg.hardware.pixel_clock_MHz or 0)
        self._emit("info", f"adopted the camera's settings: exposure {self._exp:.4g} ms, "
                           f"gain {self._gain}, {self._fps:.4g} fps, "
                           f"pixel clock {self._pclk:.4g} MHz"
                           + (" (set from hardware.pixel_clock_MHz)" if asked > 0 else ""))
        if run:
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="ueye-grab", daemon=True)
            self._thread.start()

    def shutdown(self, keep_outputs: bool = False) -> None:
        """Stop grabbing and disconnect. Safe to call more than once. A camera
        has no output to make safe: `keep_outputs` changes nothing."""
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=5.0)
        self._thread = None
        was = self._connected
        try:
            with self._hw:
                self.backend.close()
        finally:
            self._connected = False
            with self._lock:
                self._acq = None
                self._grabbing = False
            if was:
                self._emit("info", "disconnected")

    # ---- settings (each clamps, stores a REQUEST, reports) -----------------------

    def exposure_limits(self) -> tuple[float, float]:
        """The exposure a setter accepts: from the camera's shortest exposure
        up to its LONGEST one, i.e. the exposure at its SLOWEST frame rate,
        inside the config's envelope.

        A frame cannot expose longer than it lasts, so the camera's own range
        follows the frame rate. Asked on the MO PC (2026-12-02): "I cannot get
        any higher exposure than 200 ms ... this should automatically change
        fps then". So the setter allows the whole range, and set_exposure
        lowers the frame rate when an exposure needs a longer frame."""
        lim = self.cfg.limits
        lo, hi, _ = self._exp_range
        fps_lo = self._fps_range[0]
        if math.isfinite(fps_lo) and fps_lo > 0:
            hi = 1000.0 / fps_lo - self._frame_overhead_ms()
        lo = max(lo, lim.exposure_min_ms) if math.isfinite(lo) else lim.exposure_min_ms
        hi = min(hi, lim.exposure_max_ms) if math.isfinite(hi) else lim.exposure_max_ms
        return lo, max(lo, hi)

    def _frame_overhead_ms(self) -> float:
        """How much shorter than one frame period the longest exposure is, as
        the camera reports it NOW (frame period minus its longest exposure).
        A uEye needs a little read-out time per frame: ~0.18 ms on the
        UI124xSE-C at 7 MHz. 0 when not known yet."""
        hi, fps = self._exp_range[1], self._fps
        if math.isfinite(hi) and math.isfinite(fps) and fps > 0:
            return max(0.0, 1000.0 / fps - hi)
        return 0.0

    def _fps_for_exposure(self, ms: float) -> float:
        """The frame rate to run at for an exposure of `ms`: the user's own
        frame rate when the exposure fits in its frame, otherwise just slow
        enough for the frame to hold it (with a small margin, because the
        camera rounds the frame rate to its own steps), never below the
        camera's slowest. NaN when the frame rate is not known yet."""
        want = self._fps_user if math.isfinite(self._fps_user) else self._fps
        if not math.isfinite(want):
            return _NAN
        need = 1000.0 / (ms * 1.002 + self._frame_overhead_ms() + 0.05)
        lo = self._fps_range[0] if math.isfinite(self._fps_range[0]) else 0.1
        return max(lo, min(want, need))

    def frame_rate_limits(self) -> tuple[float, float]:
        lo, hi = self._fps_range
        return (lo if math.isfinite(lo) else 0.1), (hi if math.isfinite(hi) else 1000.0)

    def gain_limits(self) -> tuple[int, int]:
        lim = self.cfg.limits
        return max(0, int(lim.gain_min)), min(100, int(lim.gain_max))

    def set_exposure(self, ms: float) -> None:
        """Request an exposure. If it does not fit in a frame at the frame
        rate the user chose, the frame rate is lowered just enough (and said
        so); a later, shorter exposure brings the chosen frame rate back.
        Both requests go out together: _apply_pending sends the frame rate
        FIRST, so the camera's range already allows the exposure."""
        v, clamped = _clamp(_finite(ms, "exposure"), *self.exposure_limits())
        fps_note = ""
        with self._lock:
            self._exp_set = v
            self._pending["exposure_ms"] = v
            fps = self._fps_for_exposure(v)
            old = self._fps_set
            if math.isfinite(fps) and not (math.isfinite(old) and abs(fps - old) < 1e-9):
                self._fps_set = fps
                self._pending["fps"] = fps
                if math.isfinite(self._fps_user) and fps < self._fps_user - 1e-9:
                    fps_note = (f"frame rate lowered to {fps:.4g} fps so a {v:.4g} ms "
                                f"exposure fits (chosen: {self._fps_user:.4g} fps)")
                else:
                    fps_note = f"frame rate back to {fps:.4g} fps"
        self._said(f"exposure {v:.4g} ms", clamped)
        if fps_note:
            self._emit("info", fps_note)

    def set_gain(self, gain) -> None:
        v, clamped = _clamp(int(round(_finite(gain, "gain"))), *self.gain_limits())
        with self._lock:
            self._gain_set = int(v)
            self._pending["gain"] = int(v)
        self._said(f"gain {int(v)}", clamped)

    def set_frame_rate(self, fps: float) -> None:
        v, clamped = _clamp(_finite(fps, "frame rate"), *self.frame_rate_limits())
        with self._lock:
            self._fps_set = v
            self._fps_user = v            # an explicit choice: set_exposure returns to it
            self._pending["fps"] = v
        self._said(f"frame rate {v:.4g} fps", clamped)

    def set_live(self, on: bool) -> None:
        with self._lock:
            self._live = bool(on)
        self._emit("info", "live view on" if on else "live view off")

    def set_image_binning(self, b) -> None:
        v, clamped = _clamp(int(round(_finite(b, "binning"))), 1,
                            max(1, int(self.cfg.limits.binning_max)))
        self.cfg.scan.image_binning = int(v)
        self._said(f"scan image binning {int(v)} x {int(v)}", clamped)

    def set_sim(self, name: str, value: float) -> None:
        if not self.simulated:
            raise ValueError("only the simulator has a pretend scene")
        if name not in SIM_LIMITS:
            raise ValueError(f"unknown sim parameter {name!r}; one of {', '.join(SIM_LIMITS)}")
        v, clamped = _clamp(_finite(value, name), *SIM_LIMITS[name])
        setattr(self.cfg.sim, name, v)
        self._said(f"sim {name} = {v:g}", clamped)

    # ---- the scan-safe read ------------------------------------------------------

    def snapshot(self) -> int:
        """Start a snapshot; returns its id immediately. The clock starts NOW:
        call it after everything the picture depends on has been set."""
        if not self._connected:
            raise ValueError("not connected")
        with self._lock:
            # id and "acquiring" change TOGETHER, so no status can show the new
            # id with a stale "not acquiring"
            self._acq_id += 1
            self._acq = {"id": self._acq_id, "t0": self._clock()}
            return self._acq_id

    def abort(self) -> None:
        """Cancel a running snapshot. It is latched as ABORTED rather than
        dropped: a caller waiting for "acq_id == n and not acquiring" would
        otherwise see exactly that and read the PREVIOUS picture."""
        with self._lock:
            a = self._acq
            if a is None:
                return
            self._acq = None
            self._sample = {"acq_id": a["id"], "aborted": True, "time": time.time()}
            self._sample_frame = None
        self._emit("warn", f"snapshot #{a['id']} aborted")

    # ---- frames out --------------------------------------------------------------

    def _frame(self, which: str) -> tuple[np.ndarray, dict]:
        """(frame, its metadata) for "latest" or "sample". Raises ValueError
        when there is nothing honest to return."""
        with self._lock:
            if which == "latest":
                if self._latest is None:
                    raise ValueError("no frame yet (live view off and no snapshot taken?)")
                meta = {k: v for k, v in self._latest.items() if k != "frame"}
                frame = self._latest["frame"]
            elif which == "sample":
                s = self._sample
                if s.get("aborted"):
                    raise ValueError(f"snapshot #{s['acq_id']} was aborted")
                if s.get("failed"):
                    raise ValueError(f"snapshot #{s['acq_id']} failed: {s.get('error', '?')}")
                if self._sample_frame is None:
                    raise ValueError("no snapshot latched yet")
                meta, frame = dict(s), self._sample_frame
            else:
                raise ValueError(f"which must be 'latest' or 'sample', got {which!r}")
        return frame, meta

    def get_frame(self, which: str = "latest", fmt: str = "raw", scale: float = 1.0) -> dict:
        """A frame for a VIEWER: 8 bit, grey or RGB, optionally shrunk
        (scale 0.5 = the mean of 2 x 2 pixels).
        fmt "raw" -> "image": {"dtype", "shape", "b64"};  "png" -> "png_b64"."""
        frame, meta = self._frame(which)
        img = imaging.preview(frame, scale)
        out = {**meta, "which": which, "shape": list(img.shape)}
        if fmt == "png":
            import base64
            out["png_b64"] = base64.b64encode(imaging.encode_png(img, level=1)).decode("ascii")
        elif fmt == "raw":
            out["image"] = imaging.array_to_wire(img)
        else:
            raise ValueError(f"format must be 'raw' or 'png', got {fmt!r}")
        return out

    def image_array(self, which: str = "sample", binning: int | None = None) -> np.ndarray:
        """The `image` scan detector: intensity (an RGB frame averaged over
        its three colours) with b x b pixels SUMMED, uint16."""
        frame, _ = self._frame(which)
        b = int(binning or self.cfg.scan.image_binning)
        return imaging.bin_sum(imaging.to_mono(frame), b)

    def image_shape(self) -> tuple[int, int]:
        b = max(1, int(self.cfg.scan.image_binning))
        return int(self._info.get("height", 0)) // b, int(self._info.get("width", 0)) // b

    def image_coords(self) -> dict:
        """Pixel-centre coordinates of the binned image, in SENSOR pixels
        (a 4 x 4 bin's first pixel sits at 1.5)."""
        b = max(1, int(self.cfg.scan.image_binning))
        h, w = self.image_shape()
        return {"x": [b * i + (b - 1) / 2 for i in range(w)],
                "y": [b * i + (b - 1) / 2 for i in range(h)],
                "binning": b}

    def save_frame(self, folder: str = "", name: str = "", which: str = "latest") -> dict:
        """Save a frame as a lossless PNG (8-bit grey, or RGB) plus a .json
        record of how it was taken. `folder` "" = cfg.saving.folder, or the
        module's `pictures` folder; `name` "" = a time stamp."""
        frame, meta = self._frame(which)
        d = Path(folder or self.cfg.saving.folder or DEFAULT_PICTURE_DIR)
        d.mkdir(parents=True, exist_ok=True)
        stem = name or time.strftime("ueye_%Y%m%d_%H%M%S")
        path = d / f"{stem}.png"
        n = 1
        while path.exists():                 # never overwrite a picture
            path = d / f"{stem}_{n}.png"
            n += 1
        path.write_bytes(imaging.encode_png(frame))
        record = {"which": which, "model": self._info.get("model"),
                  "serial": self._info.get("serial"), **meta,
                  "age_s": time.time() - meta.get("time", time.time())}
        path.with_suffix(".json").write_text(
            json.dumps({k: (None if isinstance(v, float) and not math.isfinite(v) else v)
                        for k, v in record.items()}, indent=1), encoding="utf-8")
        self._emit("info", f"saved {path.name}")
        return {"path": str(path)}

    # ---- status ------------------------------------------------------------------

    def status(self) -> Status:
        """A snapshot. Never touches the hardware (see the module docstring)."""
        i = self._info
        with self._lock:
            last = self._latest or {}
            return Status(
                connected=self._connected, simulated=self.simulated, hw_error=self._hw_error,
                model=str(i.get("model", "")), serial=str(i.get("serial", "")),
                sensor=str(i.get("sensor", "")),
                width=int(i.get("width", 0)), height=int(i.get("height", 0)),
                color=bool(i.get("color", False)),
                exposure_set_ms=self._exp_set, exposure_ms=self._exp,
                exposure_min_ms=self.exposure_limits()[0],
                exposure_max_ms=self.exposure_limits()[1],
                gain_set=int(self._gain_set), gain=int(self._gain),
                frame_rate_set_fps=self._fps_set, frame_rate_fps=self._fps,
                frame_rate_min_fps=self._fps_range[0], frame_rate_max_fps=self._fps_range[1],
                pixel_clock_MHz=self._pclk, settings_pending=bool(self._pending),
                image_binning=int(self.cfg.scan.image_binning),
                live=self._live, grabbing=self._grabbing,
                frames_received=self._frame_id, fps_measured=self._fps_meas,
                mean=last.get("mean", _NAN), max=last.get("max", _NAN),
                saturated=bool(last.get("saturated", False)),
                acq_id=self._acq_id, acquiring=self._acq is not None,
                sample=dict(self._sample),
            )

    # ---- config (Settings dialog / wire) ------------------------------------------

    def get_config(self) -> Config:
        return self.cfg

    def apply_config(self) -> None:
        """Re-clamp cfg (possibly edited in place over the wire)."""
        self._sanitise_config()
        self._emit("info", "settings applied")

    # ---- the grab thread -----------------------------------------------------------

    def _run(self) -> None:
        while not self._stop.is_set():
            self.step()

    def step(self) -> bool:
        """One pass of the grab thread: apply requested settings, then take one
        frame if there is a reason to. Returns True if a frame arrived.
        Public so tests can drive it by hand."""
        try:
            self._apply_pending()
            with self._lock:
                # while failing, keep trying even with nothing asked for, so
                # hw_error clears by itself when the camera works again
                wanted = self._acq is not None or self._live or self._failing
            if not wanted:
                time.sleep(0.02)
                return False
            return self._grab_once()
        except Exception as exc:              # never let the grab thread die
            self._on_failure(exc)
            if self.FAIL_BACKOFF_S > 0:
                self._stop.wait(self.FAIL_BACKOFF_S)   # a dead link must not spin
            return False

    def _apply_pending(self) -> None:
        """Send the requested settings to the camera. Frame rate FIRST: it
        sets the longest possible exposure, so an exposure request is applied
        (and re-clamped) only after it."""
        with self._lock:
            asked = dict(self._pending)
        if not asked:
            return
        req = dict(asked)
        with self._hw:
            if "fps" in req:
                self.backend.set_frame_rate(req["fps"])
                # the exposure range followed the frame rate: re-apply the
                # exposure asked for, clamped to the new range
                lo, hi, _ = self.backend.exposure_range_ms()
                want = req.get("exposure_ms", self._exp_set)
                if math.isfinite(want):
                    req["exposure_ms"] = min(max(want, lo), hi)
            if "exposure_ms" in req:
                self.backend.set_exposure_ms(req["exposure_ms"])
            if "gain" in req:
                self.backend.set_gain(req["gain"])
        self._read_settings()
        with self._lock:
            # a request that arrived WHILE applying stays pending for next time
            for k, v in asked.items():
                if self._pending.get(k) == v:
                    del self._pending[k]
            if "exposure_ms" in req and "fps" in req and req["exposure_ms"] != self._exp_set:
                clamped_to = req["exposure_ms"]
                self._exp_set = clamped_to
            else:
                clamped_to = None
        if clamped_to is not None:
            self._emit("warn", f"exposure limited to {clamped_to:.4g} ms by the frame rate")

    def _read_settings(self) -> None:
        """Read exposure, gain, frame rate and their ranges from the camera."""
        with self._hw:
            exp = float(self.backend.exposure_ms())
            exp_range = tuple(float(x) for x in self.backend.exposure_range_ms())
            gain = int(self.backend.gain())
            fps = float(self.backend.frame_rate())
            fps_range = tuple(float(x) for x in self.backend.frame_rate_range())
            pclk = float(self.backend.pixel_clock_mhz())
        with self._lock:
            self._exp, self._exp_range, self._gain = exp, exp_range, gain
            self._fps, self._fps_range, self._pclk = fps, fps_range, pclk

    def _grab_once(self) -> bool:
        with self._lock:
            self._grabbing = True
            exp, fps = self._exp, self._fps
        timeout = (exp / 1000.0 if math.isfinite(exp) else 1.0) \
            + (1.0 / fps if math.isfinite(fps) and fps > 0 else 1.0) \
            + float(self.cfg.hardware.grab_timeout_s)
        t0 = self._clock()                       # the exposure starts after this
        with self._hw:
            frame = self.backend.grab(timeout)
        t1 = self._clock()
        frame = np.asarray(frame)
        mono = imaging.to_mono(frame)
        roi = self._roi(mono)
        stats = {"mean": float(roi.mean()) if roi.size else _NAN,
                 "max": int(roi.max()) if roi.size else _NAN}
        stats["saturated"] = bool(roi.size and stats["max"] >= FULL_SCALE)
        latched = None
        with self._lock:
            self._grabbing = False
            self._hw_error = ""
            recovered, self._failing = self._failing, False
            self._frame_id += 1
            if self._last_done is not None and t1 - self._last_done < 5.0:
                inst = 1.0 / max(t1 - self._last_done, 1e-6)
                self._fps_meas = inst if not math.isfinite(self._fps_meas) \
                    else 0.8 * self._fps_meas + 0.2 * inst
            self._last_done = t1
            meta = {"frame_id": self._frame_id, "time": time.time(),
                    "exposure_ms": self._exp, "gain": self._gain,
                    "frame_rate_fps": self._fps, "width": int(frame.shape[1]),
                    "height": int(frame.shape[0]), "color": frame.ndim == 3, **stats}
            self._latest = {**meta, "frame": frame}
            a = self._acq
            # FRESH: started after the trigger, and no setting still waiting
            # to be applied (it would have been taken under the old ones)
            if a is not None and t0 >= a["t0"] and not self._pending:
                self._sample = {"acq_id": a["id"], **meta}
                self._sample_frame = frame
                self._acq = None                 # same critical section (gotcha #28)
                latched = dict(self._sample)
        if recovered:
            self._emit("info", "grabbing again")
        if latched is not None and latched.get("saturated"):
            self._emit("warn", f"snapshot #{latched['acq_id']}: SATURATED (a pixel at "
                               f"{FULL_SCALE}): shorten the exposure or lower the gain")
        return True

    def _roi(self, mono: np.ndarray) -> np.ndarray:
        a = self.cfg.analysis
        if a.roi_w <= 0 or a.roi_h <= 0:
            return mono
        return mono[a.roi_y:a.roi_y + a.roi_h, a.roi_x:a.roi_x + a.roi_w]

    # ---- internals ----------------------------------------------------------------------

    def _said(self, msg: str, clamped: bool) -> None:
        self._emit("warn" if clamped else "info", msg + (" (clamped)" if clamped else ""))

    def _sanitise_config(self) -> None:
        c = self.cfg
        c.scan.image_binning = int(_clamp(int(c.scan.image_binning), 1,
                                          max(1, int(c.limits.binning_max)))[0])
        c.acquisition.snapshot_retries = max(1, int(c.acquisition.snapshot_retries))
        pclk = float(c.hardware.pixel_clock_MHz or 0.0)
        c.hardware.pixel_clock_MHz = pclk if math.isfinite(pclk) and pclk > 0 else 0.0
        a = c.analysis
        a.roi_x, a.roi_y = max(0, int(a.roi_x)), max(0, int(a.roi_y))
        a.roi_w, a.roi_h = max(0, int(a.roi_w)), max(0, int(a.roi_h))
        if str(c.hardware.color).lower() not in COLOR_CHOICES:
            c.hardware.color = "auto"
        for name, (lo, hi) in SIM_LIMITS.items():
            setattr(c.sim, name, _clamp(float(getattr(c.sim, name)), lo, hi)[0])

    def _on_failure(self, exc: Exception) -> None:
        """A step failed (a grab, or sending a setting). Announce it ONCE per
        bad stretch, keep hw_error set, and end a snapshot that has now
        failed `acquisition.snapshot_retries` times in a row."""
        msg = f"{type(exc).__name__}: {exc}"
        retries = max(1, int(self.cfg.acquisition.snapshot_retries))
        failed = None
        with self._lock:
            self._grabbing = False
            self._hw_error = msg
            first, self._failing = not self._failing, True
            a = self._acq
            if a is not None:
                a["fails"] = a.get("fails", 0) + 1
                if a["fails"] >= retries:
                    # ONE critical section with the id (gotcha #28): whoever
                    # sees "acquiring" false for this id sees the failed sample
                    self._acq = None
                    self._sample = {"acq_id": a["id"], "failed": True, "error": msg,
                                    "attempts": a["fails"], "time": time.time(),
                                    "mean": _NAN, "max": _NAN, "saturated": _NAN}
                    self._sample_frame = None
                    failed = (a["id"], a["fails"])
        if first:
            self._emit("error", f"grab failed: {msg} -- retrying every "
                                f"{self.FAIL_BACKOFF_S:g} s; the next message is when it works again")
        if failed is not None:
            self._emit("error", f"snapshot #{failed[0]} FAILED after {failed[1]} attempts: {msg}")

    def _emit(self, level: str, msg: str) -> None:
        self._on_event(level, msg)
