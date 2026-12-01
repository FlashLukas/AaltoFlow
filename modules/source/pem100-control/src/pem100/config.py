"""Configuration: every tunable number in one place.

Python dataclasses with sensible defaults, saved to / loaded from a plain-text
.ini file so nothing is lost across a restart. A dataclass is just a class
where you list the fields and Python writes the boring __init__ for you.

Units are explicit in every field name: wavelength in nanometres (nm),
retardation in WAVES (1.0 = one full wave of retardation; the controller
itself counts in thousandths of a wave), times in seconds (s).

Two PEM-100 controllers on one PC (the Kerr arm and the Faraday arm) are two
INSTANCES of this module (docs/DEVELOPER_NOTES.md section 4g), each started
with its own `--config` file that names its own COM port.
"""

from __future__ import annotations

import configparser
from dataclasses import dataclass, asdict, fields


@dataclass
class Sim:
    """The state the SIMULATED controller is already in when the service
    connects (a real PEM-100 keeps its settings across our restarts, so the
    simulator does too). Not used by the real backend, and never written to a
    real controller: at start the service ADOPTS what the controller holds."""

    wavelength_nm: float = 632.8          # HeNe line, a common setting
    retardation_waves: float = 0.383      # J0 = 0, the usual MOKE setting
    inhibited: bool = False
    # How long one simulated serial exchange takes (s). 2400 baud is ~4 ms per
    # character; a 9-character command plus a ~10-character reply is ~80 ms.
    delay_s: float = 0.08


@dataclass
class Limits:
    """The values the service ACCEPTS. A setpoint outside them is REFUSED with
    an error (not clamped): a PEM set to a clamped wavelength would modulate
    with the wrong retardation, and nothing downstream would notice.

    The 0 .. 19999.9 nm default is the field width the old lab driver allowed
    ("W:nnnnnn" in 0.1 nm, < 20000 nm). The wavelength range a given optical
    head can really reach is narrower -- set it here for your head (VERIFY on
    the controller / head data sheet). Retardation 0 .. 1 wave is the
    controller's own R:0000 .. R:1000 range."""

    wavelength_min_nm: float = 0.0
    wavelength_max_nm: float = 19999.9
    retardation_min_waves: float = 0.0
    retardation_max_waves: float = 1.0


@dataclass
class Hardware:
    """Where the controller lives and how patiently we talk to it. Used by the
    real backend only, except poll_s / settle_s, which the brain uses for both.

    The serial settings themselves (2400 baud, 8N1, no handshake) are FIXED in
    the PEM-100 and therefore not configurable here."""

    port: str = "COM1"                    # the RS-232 port this controller is on
    timeout_s: float = 1.0                # one exchange must finish within this
    # How often the worker reads the three settings back when nothing is being
    # set. Every read is ~0.1 s of a slow serial line, so once a second is plenty.
    poll_s: float = 1.0
    # After a wavelength / retardation change the controller re-adjusts the
    # drive amplitude of the crystal; the modulation needs a moment before it is
    # at the new retardation. `busy` stays true this long after the read-back
    # confirmed the value, so a scan waiting on it measures a settled PEM.
    # VERIFY on the instrument how long the amplitude servo really takes.
    settle_s: float = 0.5
    # A set whose read-back does not confirm it is tried this many times before
    # the service gives up and reports a `fault`.
    set_attempts: int = 3


@dataclass
class UI:
    """User-interface preferences. `theme` is a START-UP setting: it selects the
    light/dark palette when the GUI launches (there is no live toggle)."""

    theme: str = "dark"                   # "dark" or "light"


@dataclass
class Config:
    """The whole configuration, one object to pass around."""

    sim: Sim = None
    limits: Limits = None
    hardware: Hardware = None
    ui: UI = None

    def __post_init__(self):
        # dataclasses can't use a mutable default directly, so fill in here.
        self.sim = self.sim or Sim()
        self.limits = self.limits or Limits()
        self.hardware = self.hardware or Hardware()
        self.ui = self.ui or UI()

    # ---- plain-text persistence (INI format, human-editable) --------------

    _GROUPS = {
        "sim": Sim,
        "limits": Limits,
        "hardware": Hardware,
        "ui": UI,
    }

    def save(self, path: str) -> None:
        parser = configparser.ConfigParser()
        for name in self._GROUPS:
            parser[name] = {k: str(v) for k, v in asdict(getattr(self, name)).items()}
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("# pem100-control configuration -- edit values, keep keys.\n")
            parser.write(fh)

    @classmethod
    def load(cls, path: str) -> "Config":
        parser = configparser.ConfigParser()
        parser.read(path, encoding="utf-8")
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
    The bool case is the classic trap: bool("False") is True (gotcha #3)."""
    if type_name in ("bool", bool):
        return str(raw).strip().lower() in ("1", "true", "yes", "on")
    if type_name in ("int", int):
        return int(raw)
    if type_name in ("float", float):
        return float(raw)
    return raw
