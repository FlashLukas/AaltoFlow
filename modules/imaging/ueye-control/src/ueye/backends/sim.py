"""The simulated uEye UI-124x: 1280 x 1024, 8 bit, mono, looking at a bright
Gaussian spot on a faint grid of dots.

Brightness = (scene counts per ms) x exposure x gain factor + offset + noise,
clipped to 0..255 -- so a longer exposure or more gain brightens the picture
and the spot saturates at 255, as on the real camera.

Instrument-side state (exposure, gain, frame rate) survives close()/open() and
starts somewhere that is NOT the config default, so the brain's adopt-on-start
is visible in the tests (the same trick as the other simulators).
"""

from __future__ import annotations

import time

import numpy as np

from ..config import Config

WIDTH, HEIGHT = 1280, 1024
PIXEL_CLOCK_MHZ = 24             # the driver default seen on a UI124xSE-C (MO PC)
# the clocks the simulated camera offers (MHz); a real UI-124x reports its own
# list (is_PixelClock GET_LIST). Gaps on purpose, so snapping is visible.
PIXEL_CLOCKS_MHZ = (7, 10, 14, 18, 24, 30, 35)
MAX_FPS_AT_DEFAULT_CLOCK = 25.0  # the fastest frame rate scales with the clock
READOUT_MS = 2.0                 # added to every grab


def gain_factor(gain: int) -> float:
    """Master gain 0..100 -> multiplication factor. The UI-124x's hardware
    gain spans roughly 1x .. 4x (VERIFY); linear is good enough for a sim."""
    return 1.0 + 3.0 * max(0, min(100, int(gain))) / 100.0


class SimulatedCamera:
    simulated = True

    # what the camera "was left at" by its previous user
    INITIAL_EXPOSURE_MS = 12.5
    INITIAL_GAIN = 0
    INITIAL_FPS = 20.0

    def __init__(self, cfg: Config, seed: int | None = None, time_scale: float = 1.0):
        """`time_scale` multiplies every grab time: 1.0 behaves like a camera
        (the GUI, the service), 0.0 makes tests instant."""
        self.cfg = cfg
        self.time_scale = float(time_scale)
        self._rng = np.random.default_rng(seed)
        self._open = False
        self._exp = self.INITIAL_EXPOSURE_MS
        self._gain = self.INITIAL_GAIN
        self._fps = self.INITIAL_FPS
        self._pclk = PIXEL_CLOCK_MHZ
        self.open_warnings: list[str] = []
        self._scene = None
        self._scene_key = None
        self.grabs = 0

    # ---- lifecycle ---------------------------------------------------------
    def open(self) -> None:
        """Like the real camera: the only setting written at open is the
        pixel clock, and only when hardware.pixel_clock_MHz > 0."""
        self._open = True
        self.open_warnings = []
        want = float(getattr(self.cfg.hardware, "pixel_clock_MHz", 0.0) or 0.0)
        if want > 0:
            pick = min(PIXEL_CLOCKS_MHZ, key=lambda v: (abs(v - want), v))
            if abs(pick - want) > 1e-9:
                self.open_warnings.append(
                    f"pixel clock {want:g} MHz is not available: set {pick} MHz instead; "
                    f"the camera offers {PIXEL_CLOCKS_MHZ[0]}..{PIXEL_CLOCKS_MHZ[-1]} MHz")
            self._pclk = pick
            # a uEye lowers the frame rate (and with it the longest exposure)
            # when a slower clock cannot deliver it
            self._fps = min(self._fps, self.frame_rate_range()[1])
            self._exp = min(self._exp, self.exposure_range_ms()[1])

    def close(self) -> None:
        self._open = False

    def info(self) -> dict:
        return {"model": "UI-124xLE-M (simulated)", "serial": "SIM0000001",
                "width": WIDTH, "height": HEIGHT, "color": False,
                "sensor": "simulated 1280x1024 mono CMOS"}

    # ---- settings ----------------------------------------------------------
    def exposure_ms(self) -> float:
        return self._exp

    def exposure_range_ms(self):
        # like a uEye: the longest exposure is a little shorter than one frame
        return 0.037, round(1000.0 / self._fps - 0.05, 3), 0.001

    def set_exposure_ms(self, ms: float) -> float:
        lo, hi, inc = self.exposure_range_ms()
        self._exp = round(min(max(float(ms), lo), hi) / inc) * inc
        return self._exp

    def gain(self) -> int:
        return self._gain

    def set_gain(self, gain: int) -> int:
        self._gain = int(max(0, min(100, int(gain))))
        return self._gain

    def frame_rate(self) -> float:
        return self._fps

    def frame_rate_range(self):
        return 0.5, round(MAX_FPS_AT_DEFAULT_CLOCK * self._pclk / PIXEL_CLOCK_MHZ, 3)

    def set_frame_rate(self, fps: float) -> float:
        lo, hi = self.frame_rate_range()
        self._fps = min(max(float(fps), lo), hi)
        # a uEye shortens the exposure when a new frame rate leaves no room for it
        self._exp = min(self._exp, self.exposure_range_ms()[1])
        return self._fps

    def pixel_clock_mhz(self) -> float:
        return float(self._pclk)

    # ---- the picture -------------------------------------------------------
    def _base(self) -> np.ndarray:
        """The scene in counts per ms (float32), rebuilt only when sim
        parameters change."""
        s = self.cfg.sim
        key = (s.spot_counts_per_ms, s.background_counts_per_ms, s.spot_sigma_px)
        if self._scene is None or key != self._scene_key:
            y, x = np.mgrid[0:HEIGHT, 0:WIDTH].astype(np.float32)
            cx, cy = WIDTH * 0.55, HEIGHT * 0.45
            sig = max(1.0, float(s.spot_sigma_px))
            spot = np.exp(-((x - cx) ** 2 + (y - cy) ** 2) / (2 * sig * sig))
            # a grid of dots every 64 px, like a test target
            dots = (np.cos(2 * np.pi * x / 64) * np.cos(2 * np.pi * y / 64)) ** 8
            self._scene = (s.spot_counts_per_ms * spot
                           + s.background_counts_per_ms * (0.3 + dots)).astype(np.float32)
            self._scene_key = key
        return self._scene

    def grab(self, timeout_s: float) -> np.ndarray:
        if not self._open:
            raise RuntimeError("simulated camera is not open")
        dt_ms = self._exp + READOUT_MS
        if self.time_scale > 0:
            time.sleep(dt_ms / 1000.0 * self.time_scale)
        s = self.cfg.sim
        img = self._base() * (self._exp * gain_factor(self._gain)) + s.dark_counts
        noise = self._rng.standard_normal(img.shape, dtype=np.float32)
        # shot noise ~ sqrt(signal) plus read noise
        img += noise * np.sqrt(np.maximum(img, 0) + s.read_noise ** 2)
        self.grabs += 1
        return np.clip(np.rint(img), 0, 255).astype(np.uint8)

