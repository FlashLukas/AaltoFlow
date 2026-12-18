"""Configuration: every tunable number in one place.

Same idea as the other modules -- dataclasses with sensible defaults, saved to /
loaded from a plain-text .ini file so nothing is lost across a restart.

What is deliberately NOT here: the camera's exposure, gain and frame rate.
Those live in the CAMERA (Lukas's rule, 2026-09-27: a module adopts what the
instrument is doing at start and changes nothing). The brain reads them at
start and changes them only when someone asks (setter, GUI, scan). A config
value would either be pushed at start (breaking that rule) or go stale.

Groups:
  * `view`        -- what the module does on its own: live view on at start.
  * `scan`        -- how the `image` scan detector is shaped (binning).
  * `analysis`    -- the region the `mean` / `max` detectors look at.
  * `acquisition` -- how long a client waits for a snapshot, at least.
  * `saving`      -- where `save_frame` writes when no folder is given.
  * `sim`         -- the PRETEND scene in front of the simulated camera.
  * `hardware`    -- the real uEye (used only with --real).
  * `limits`      -- the envelope every setpoint is clamped to (on top of
                     the camera's own live limits).
"""

from __future__ import annotations

import configparser
from dataclasses import dataclass, asdict, fields


@dataclass
class View:
    """live_at_start -- start grabbing frames continuously when the module
    starts (a live view). Grabbing changes no camera setting."""

    live_at_start: bool = True


@dataclass
class Scan:
    """The `image` scan detector. A full 1280 x 1024 frame per scan point is
    1.3 MB; summing b x b pixels into one makes it b^2 times smaller.
    image_binning -- b (1 = full resolution). Sums, so a binned pixel counts
    up to 255 x b^2 (fits uint16 up to b = 16)."""

    image_binning: int = 4


@dataclass
class Analysis:
    """Region of interest for the `mean` / `max` detectors, in sensor pixels.
    roi_w or roi_h = 0 means the whole frame."""

    roi_x: int = 0
    roi_y: int = 0
    roi_w: int = 0
    roi_h: int = 0


@dataclass
class Acquisition:
    """timeout_s -- the least a client waits for one snapshot; long exposures
    get more automatically (describe).
    snapshot_retries -- failed grabs in a row after which a snapshot is ENDED
    as failed (a sample marked failed, NaN detectors, an error event) instead
    of retrying for ever. Why: on a dead USB link every grab fails, and a scan
    waiting for "acquiring = false" would otherwise hang until its timeout."""

    timeout_s: float = 10.0
    snapshot_retries: int = 3


@dataclass
class Save:
    """folder -- where save_frame writes when no folder is given ("" = the
    `pictures` folder of this module)."""

    folder: str = ""


@dataclass
class Sim:
    """The SIMULATED scene: a bright Gaussian spot on a faint grid of dots,
    with photon-like noise. Brightness is in counts per ms of exposure at
    gain 0 (so at 10 ms the spot peaks at 10 x spot_counts_per_ms).

    spot_counts_per_ms -- peak of the spot
    background_counts_per_ms -- the faint grid / background
    spot_sigma_px     -- spot size (1/e^2 radius / 2)
    dark_counts       -- offset present at any exposure
    read_noise        -- rms counts per pixel
    """

    spot_counts_per_ms: float = 15.0
    background_counts_per_ms: float = 2.0
    spot_sigma_px: float = 40.0
    dark_counts: float = 3.0
    read_noise: float = 1.5


@dataclass
class Hardware:
    """The real uEye (used only with --real).

    camera_id -- the uEye "camera ID" set in IDS Camera Manager; 0 = the first
                 camera found.
    serial    -- the camera's serial number; when set, it wins over camera_id.
    color     -- "auto" (colour sensor -> RGB, mono -> MONO8), "mono" (a colour
                 sensor delivers 8-bit grey) or "rgb".
    grab_timeout_s -- how long past the exposure to wait for a frame before
                 calling it a hardware error.
    pixel_clock_MHz -- sensor read-out clock set when the camera OPENS; 0 =
                 keep the driver default. Lower it (e.g. 7) if every grab
                 fails with a transfer error (178) -- typical behind a USB hub:
                 the clock sets how fast the frame's bytes must cross the USB
                 link. A value the camera does not offer is snapped to the
                 nearest one it does (warn event). A lower clock also lowers
                 the fastest frame rate.
    """

    camera_id: int = 0
    serial: str = ""
    color: str = "auto"
    grab_timeout_s: float = 5.0
    pixel_clock_MHz: float = 0.0


@dataclass
class Limits:
    """Hard envelope, on top of the camera's own (live) limits. Setpoints
    outside it are clamped and the clamp is announced as a warn event."""

    exposure_min_ms: float = 0.0
    exposure_max_ms: float = 10000.0
    gain_min: int = 0
    gain_max: int = 100
    binning_max: int = 16


@dataclass
class UI:
    """User-interface preferences. `theme` is a START-UP setting (no live toggle)."""

    theme: str = "dark"               # "dark" or "light"


@dataclass
class Config:
    """The whole configuration, one object to pass around."""

    view: View = None
    scan: Scan = None
    analysis: Analysis = None
    acquisition: Acquisition = None
    saving: Save = None
    sim: Sim = None
    hardware: Hardware = None
    limits: Limits = None
    ui: UI = None

    def __post_init__(self):
        # dataclasses can't use a mutable default directly, so fill in here.
        for name, klass in self._GROUPS.items():
            if getattr(self, name) is None:
                setattr(self, name, klass())

    # ---- plain-text persistence (INI format, human-editable) --------------

    _GROUPS = {
        "view": View,
        "scan": Scan,
        "analysis": Analysis,
        "acquisition": Acquisition,
        "saving": Save,
        "sim": Sim,
        "hardware": Hardware,
        "limits": Limits,
        "ui": UI,
    }

    def save(self, path: str) -> None:
        parser = configparser.ConfigParser()
        for name in self._GROUPS:
            parser[name] = {k: str(v) for k, v in asdict(getattr(self, name)).items()}
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("# ueye-control configuration -- edit values, keep keys.\n")
            parser.write(fh)

    @classmethod
    def load(cls, path: str) -> "Config":
        parser = configparser.ConfigParser()
        parser.read(path, encoding="utf-8-sig")  # -sig: a BOM (Notepad, PowerShell) is skipped, not a parse error
        kwargs = {}
        for name, klass in cls._GROUPS.items():
            if name not in parser:
                continue
            section = parser[name]
            values = {}
            for f in fields(klass):
                if f.name not in section:
                    continue
                # with `from __future__ import annotations`, f.type is a string
                # like "float"/"bool", so we always route through _cast.
                values[f.name] = _cast(section[f.name], f.type)
            kwargs[name] = klass(**values)
        return cls(**kwargs)


def _cast(raw: str, type_name):
    """Cast a string read from the .ini back to the field's declared type.

    The bool case matters: bool("False") is True, so parse the text instead.
    """
    if type_name in ("bool", bool):
        return str(raw).strip().lower() in ("1", "true", "yes", "on")
    if type_name in ("int", int):
        return int(float(raw))
    if type_name in ("float", float):
        return float(raw)
    return raw
