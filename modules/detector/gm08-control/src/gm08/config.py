"""Configuration: every tunable number in one place.

Same idea as the other modules -- dataclasses with sensible defaults, saved to /
loaded from a plain-text .ini file so nothing is lost across a restart.

Units are explicit in every field name. The module speaks ONE field unit on the
wire and in every file: millitesla (mT). The GM08 itself can show tesla,
gauss, A/m or oersted on its display; the module reads which one and converts,
so a scan never has to care what someone left on the meter.

There is no [meter] group: the meter keeps its own settings. The module reads
them all the time and reports them; units and mode are changed on the meter's
keys, the range also from here (set_range). The range is the meter's own
state, read back with every reading, so it is not stored in this file.

What this module does to the meter's reading is in [calibration] (below):
it subtracts the zero offset of the range the reading was taken on, then
multiplies by field_factor, for a probe that cannot sit where the sample is.

Useful numbers: 1 G = 0.1 mT, 1 kG = 100 mT, 1 T = 1000 mT.
"""

from __future__ import annotations

import configparser
from dataclasses import dataclass, asdict, fields


@dataclass
class Acquisition:
    """The scan-safe read (`acquire`): average N readings that were all taken
    after the trigger AND after the meter had time to follow a field step, so
    nothing measured before the scan step can leak in.

    settle_s  -- how long after the trigger readings start to count. The
                 GM08's own filtering is not documented; a reading already
                 takes ~0.27 s over USB, and 0.5 s more lets the meter's
                 display update at least once. # VERIFY with a field step.
    readings  -- readings averaged per acquisition (each ~0.27 s on the real
                 meter, so 5 readings ~ 1.4 s).
    timeout_s -- a MARGIN: a client waits this long on top of the settling
                 time and 0.5 s per reading before it calls the acquisition failed.
    """

    readings: int = 3
    settle_s: float = 0.5
    timeout_s: float = 30.0


@dataclass
class Calibration:
    """From the meter's reading to the field at the sample:

        field = (meter reading - offset of the reading's range) x field_factor

    field_factor -- every field this module reports (live, acquired, the
                    field-source key measured_field_mT, the plot) is the
                    meter's reading TIMES this factor. For a probe that has to
                    sit off the centre of the magnet: measure once with the
                    probe at the sample position and at its working position
                    (same current), factor = field at sample / field at probe.
                    1.0 = report what the meter reads. The meter's own display
                    and `meter_field_mT` stay the meter's reading. Saved to
                    the .ini when Settings are applied, so it survives a restart.
    offset_rangeN_mT -- the meter's reading at ZERO field on range N, mT,
                    subtracted from every DC reading taken on that range. One
                    per range because readings near zero field differed per
                    range (2026-12-03: -1, 0.2, 0.06, 0.34 mT on ranges 0..3),
                    and an auto-ranging meter changes range by itself. Set by
                    "Acquire offset now" (probe in a zero-field chamber, meter
                    on the range to zero) or typed in. Only DC and DC-peak
                    readings are corrected: an AC reading has no DC zero.
                    This is the module's own correction; the meter's null and
                    auto-zero keys are never pressed from here.
    offset_readings -- readings averaged by "Acquire offset now" (~0.27 s each).
    """

    field_factor: float = 1.0
    offset_range0_mT: float = 0.0
    offset_range1_mT: float = 0.0
    offset_range2_mT: float = 0.0
    offset_range3_mT: float = 0.0
    offset_readings: int = 10


@dataclass
class Limits:
    """Bounds for what a user may set."""

    readings_min: int = 1
    readings_max: int = 200
    settle_max_s: float = 60.0
    # a positive factor only: a probe mounted the other way round is a sign
    # flip, which a scan should see as such, not hide in a calibration
    field_factor_min: float = 0.01
    field_factor_max: float = 100.0
    # a zero offset is a small error, not a field: anything larger is a typo
    # or a probe that was not in zero field when the offset was taken
    offset_max_mT: float = 50.0


@dataclass
class Hardware:
    """Only used by the REAL backend; the simulator ignores these.

    vid, pid      -- the GM08's USB ids: Microchip's PIC16C745 HID firmware,
                     04D8:0002 (seen in Device Manager on the MO PC, 2026-12-03).
    product_match -- the USB product string must contain this, because
                     04D8:0002 is Microchip's generic id that other gadgets
                     may share. Empty = do not check.
    timeout_ms    -- how long one USB answer may take before the read is
                     called failed (one answer takes ~35 ms).
    poll_hz       -- live readings per second. One reading is 8 USB round trips
                     (~0.27 s on the real meter), so the meter manages ~3/s;
                     asking for more just reads back to back.
    sync_s        -- how often the meter's mode and probe are re-read (the
                     range and units come with every reading).
    """

    vid: int = 0x04D8
    pid: int = 0x0002
    product_match: str = "Pic16C745"
    timeout_ms: int = 1000
    poll_hz: float = 2.5
    sync_s: float = 5.0


@dataclass
class UI:
    """User-interface preferences. `theme` is a START-UP setting (no live toggle)."""

    theme: str = "dark"               # "dark" or "light"


@dataclass
class Config:
    """The whole configuration, one object to pass around."""

    acquisition: Acquisition = None
    calibration: Calibration = None
    limits: Limits = None
    hardware: Hardware = None
    ui: UI = None

    def __post_init__(self):
        # dataclasses can't use a mutable default directly, so fill in here.
        self.acquisition = self.acquisition or Acquisition()
        self.calibration = self.calibration or Calibration()
        self.limits = self.limits or Limits()
        self.hardware = self.hardware or Hardware()
        self.ui = self.ui or UI()

    # ---- plain-text persistence (INI format, human-editable) --------------

    _GROUPS = {
        "acquisition": Acquisition,
        "calibration": Calibration,
        "limits": Limits,
        "hardware": Hardware,
        "ui": UI,
    }

    def save(self, path: str) -> None:
        parser = configparser.ConfigParser()
        for name in self._GROUPS:
            parser[name] = {k: str(v) for k, v in asdict(getattr(self, name)).items()}
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("# gm08-control configuration -- edit values, keep keys.\n")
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
    int accepts hex too ("0x04D8"), as USB ids are written.
    """
    if type_name in ("bool", bool):
        return str(raw).strip().lower() in ("1", "true", "yes", "on")
    if type_name in ("int", int):
        text = str(raw).strip()
        return int(text, 0) if text.lower().startswith("0x") else int(float(text))
    if type_name in ("float", float):
        return float(raw)
    return raw
