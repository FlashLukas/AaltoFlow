"""Configuration: every tunable number in one place.

Same pattern as every module -- grouped dataclasses with safe defaults, saved to
and loaded from a plain-text .ini so a setup survives a restart.

    [demod]       gain, time constant, reference (1f / 2f) -- and the filter
                  order we ASSUME the instrument has (not settable on it)
    [acquisition] how `acquire` waits and averages (as in hf2 / sr830)
    [autophase]   how the autophase action measures and checks itself
    [hardware]    COM port, serial timing, polling rate
    [ui]          the GUI's colour scheme

THE SIGNALOC CANNOT BE ASKED ITS SETTINGS. The commands we know set gain, time
constant and reference, but none reads them back (the old driver had no such
query; we have no manual). Only the phase can be read. So:

  * At start the service ADOPTS what it can read (the phase) and WRITES the
    [demod] gain, time constant and reference below (Lukas, 2026-12-09: the
    Signaloc must not run on settings nobody knows; until then it wrote
    nothing at start, as every module does). An empty value ("") is not
    written: that setting stays UNKNOWN -- shown as such -- until set.
  * While the time constant is unknown, `acquire` waits as if it were
    acquisition.assumed_time_constant (default the LONGEST one, 516 ms), so a
    scan is slow but never wrong.

Units are explicit in every numeric field name: seconds (s), volts (V),
degrees (deg).
"""

from __future__ import annotations

import configparser
from dataclasses import dataclass, asdict, fields

from . import tables


@dataclass
class Demod:
    """The settings the instrument offers (written at start, and when set)."""

    gain: str = ""                  # "" = not written (unknown), or a tables.GAIN_LABELS
    time_constant: str = ""         # "" = not written (unknown), or a tables.TC_LABELS
    reference: str = ""             # "" = not written (unknown), "1f" or "2f"
    # The output filter's order (number of RC stages) -- NOT settable on the
    # Signaloc and not documented. 2 is the cautious guess: it makes `acquire`
    # wait 6.6 tau for 99 % instead of 4.6 tau for a single stage.  # VERIFY
    filter_order: int = 2


@dataclass
class Acquisition:
    """How the `acquire` verb produces a settled, fresh sample.

    settle_percent -- wait until a step at the input has reached this fraction
                      of its final value at the filter output, COMPUTED from
                      the time constant and filter_order (filters.py).
    average_tc     -- after settling, average over this many time constants
                      (0 = take one reading).
    extra_wait_s   -- added on top of the computed settle time.
    timeout_s      -- how long a coordinator should wait before giving up.
    assumed_time_constant -- used for the settle time while the instrument's
                      time constant is unknown (nobody has set it since the
                      service started). The longest step by default: safe.
    """

    settle_percent: float = 99.0
    average_tc: float = 0.0
    extra_wait_s: float = 0.0
    timeout_s: float = 60.0
    assumed_time_constant: str = "516 ms"


@dataclass
class Autophase:
    """The autophase action: measure theta, shift the phase by it, wait for
    the filter, then CHECK that theta really went to ~0.

    average_tc    -- theta is measured as the mean of X and Y over this many
                     time constants (at least 3 readings).
    tolerance_deg -- after the shift, |theta| must be below this, or the
                     action tries the opposite sign convention once and then
                     reports failure loudly.
    """

    average_tc: float = 1.0
    tolerance_deg: float = 2.0


@dataclass
class Hardware:
    """Where the instrument lives and how to talk to it. Real backend only."""

    port: str = "COM1"               # the Signaloc's (USB-)serial port
    baud: int = 115200               # from the old driver
    timeout_s: float = 2.0           # from the old driver
    # The old driver slept 0.1 s after every setting it sent, and 0.5 s after
    # "m" (calibrate). We keep both until the unit shows what it needs.  # VERIFY
    command_delay_s: float = 0.1
    calibrate_s: float = 0.5
    poll_hz: float = 20.0            # "?" readings per second  # VERIFY the unit keeps up


@dataclass
class UI:
    """GUI preferences. `theme` is a start-up setting (no live toggle)."""

    theme: str = "dark"              # "dark" or "light"


#: Which string fields are enums, and their allowed values. "" (unknown) is
#: allowed for the three instrument settings: it means "do not write at start".
CHOICES = {
    ("demod", "gain"): ("",) + tables.GAIN_LABELS,
    ("demod", "time_constant"): ("",) + tables.TC_LABELS,
    ("demod", "reference"): ("",) + tables.REF_LABELS,
    ("acquisition", "assumed_time_constant"): tables.TC_LABELS,
    ("ui", "theme"): ("dark", "light"),
}


@dataclass
class Config:
    """The whole configuration, one object to pass around."""

    demod: Demod = None
    acquisition: Acquisition = None
    autophase: Autophase = None
    hardware: Hardware = None
    ui: UI = None

    def __post_init__(self):
        self.demod = self.demod or Demod()
        self.acquisition = self.acquisition or Acquisition()
        self.autophase = self.autophase or Autophase()
        self.hardware = self.hardware or Hardware()
        self.ui = self.ui or UI()

    # ---- plain-text persistence (INI format, human-editable) --------------

    _GROUPS = {
        "demod": Demod,
        "acquisition": Acquisition,
        "autophase": Autophase,
        "hardware": Hardware,
        "ui": UI,
    }

    def save(self, path: str) -> None:
        parser = configparser.ConfigParser()
        for name in self._GROUPS:
            parser[name] = {k: str(v) for k, v in asdict(getattr(self, name)).items()}
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("# signaloc-control configuration -- edit values, keep keys.\n")
            parser.write(fh)

    @classmethod
    def load(cls, path: str) -> "Config":
        parser = configparser.ConfigParser()
        parser.read(path, encoding="utf-8-sig")  # -sig: a BOM (Notepad, PowerShell) is skipped, not a parse error
        base = cls()
        for name, klass in cls._GROUPS.items():
            if name not in parser:
                continue
            section = parser[name]
            grp = getattr(base, name)
            for f in fields(klass):
                if f.name in section:
                    setattr(grp, f.name, _cast(section[f.name], f.type))
        return base


def _cast(raw: str, type_name):
    """Cast a string read from the .ini back to the field's declared type.

    The bool case is the classic trap: bool("False") is True, so the string
    has to be parsed, not converted.
    """
    if type_name in ("bool", bool):
        return str(raw).strip().lower() in ("1", "true", "yes", "on")
    if type_name in ("int", int):
        return int(raw)
    if type_name in ("float", float):
        return float(raw)
    return raw
