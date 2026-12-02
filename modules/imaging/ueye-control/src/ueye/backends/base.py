"""The hardware interface -- what the rest of the code is allowed to assume.

typing.Protocol is Python's "structural interface": any object with these
methods counts as a CameraBackend. There are two: the simulator (`sim.py`) and
the real IDS uEye (`ueye_api.py`); nothing above this file knows which one it
has, except through the `simulated` flag.

ONE way to take a picture: `grab()`. It starts a NEW exposure and returns that
frame (the uEye's is_FreezeVideo with a wait). So every frame it returns began
after the call -- which is exactly what a scan point needs ("a frame taken
after the knob moved"), and the live view is simply grab() in a loop. A free-
running capture (is_CaptureVideo) would give a higher frame rate, but its
frame in the buffer may have started BEFORE a trigger, and one image buffer
being overwritten while it is copied can tear. Simplest honest choice first.

Units: exposure in ms, frame rate in frames/s, gain as the uEye "master gain"
0..100 (a percentage of the sensor's gain range, not a factor), pixel clock in MHz.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

import numpy as np


@runtime_checkable
class CameraBackend(Protocol):
    simulated: bool

    def open(self) -> None:
        """Connect and READ the camera's state. Writes only what a uEye cannot
        deliver an image without (colour mode, image memory) plus the pixel
        clock when hardware.pixel_clock_MHz > 0 -- no exposure, gain or frame
        rate (adopt-on-start rule, 2026-09-27). Anything worth a warning
        (a pixel clock snapped to an allowed value) is left in the backend's
        `open_warnings` list for the brain to announce."""

    def close(self) -> None:
        """Disconnect. Safe to call more than once and on a crash."""

    def info(self) -> dict:
        """{"model", "serial", "width", "height", "color": bool, "sensor"}."""

    def exposure_ms(self) -> float:
        """The exposure the camera is set to now (ms)."""

    def exposure_range_ms(self) -> tuple[float, float, float]:
        """(min, max, increment) the camera accepts NOW -- the max depends on
        the frame rate (a frame cannot expose longer than it lasts)."""

    def set_exposure_ms(self, ms: float) -> float:
        """Set it; returns what the camera actually took (it quantises)."""

    def gain(self) -> int:
        """Master gain now, 0..100."""

    def set_gain(self, gain: int) -> int:
        """Set the master gain; returns what the camera reports back."""

    def frame_rate(self) -> float:
        """The frame rate setting now (frames/s)."""

    def frame_rate_range(self) -> tuple[float, float]:
        """(min, max) frames/s the camera accepts now (depends on pixel clock)."""

    def set_frame_rate(self, fps: float) -> float:
        """Set it; returns the rate the camera actually took."""

    def pixel_clock_mhz(self) -> float:
        """The sensor read-out clock now (MHz). Set only at open, from
        hardware.pixel_clock_MHz (0 = the driver default stays)."""

    def grab(self, timeout_s: float) -> np.ndarray:
        """Expose ONE new frame and return it: uint8 HxW (mono) or HxWx3 (RGB).
        Raises on a timeout or transfer error."""
