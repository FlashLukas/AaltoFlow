"""Configuration: every tunable number in one place.

Same idea as clMag's config -- Python dataclasses with sensible defaults, saved
to / loaded from a plain-text .ini file so nothing is lost across a restart. A
dataclass is just a class where you list the fields and Python writes the boring
__init__ for you.

Units are explicit in every field name:
    frequencies in hertz (Hz), power in dBm, phase in degrees (deg).

Note on frequency/power ranges: the SMB100A's real limits depend on which
options are fitted (frequency goes 9 kHz up to 1.1 / 3.2 / 6 / 12.75 / 20 / 40
GHz; max level depends on the level option). The defaults below are a safe,
conservative envelope -- widen them in the .ini to match your actual unit.
"""

from __future__ import annotations

import configparser
from dataclasses import dataclass, asdict, fields


@dataclass
class Signal:
    """Signal DEFAULTS. Since 2026-09-27 these are NOT pushed at start: the
    service adopts whatever the generator is already doing. A default is
    applied only when the user changes it (Settings dialog / set_config).
    `rf_on` is kept so old .ini files load, but it never switches RF (use the
    RF button / set_rf). The simulator uses this group as the state its fake
    box is already in when we connect."""

    frequency_Hz: float = 1_000_000_000.0   # 1 GHz
    power_dBm: float = -30.0                 # a quiet, safe default level
    phase_deg: float = 0.0
    rf_on: bool = False                      # simulator only: RF state of the fake box


@dataclass
class Limits:
    """Hard safety envelope. Setpoints outside these are clamped and the event
    is reported (in red on a status bar / as an event over the wire). Protects
    the sample and the downstream chain from an accidental full-power command.

    freq_*  -- the fitted frequency range of your SMB100A.
    power_* -- keep power_max_dBm conservative; raise it deliberately.
    phase_* -- the SMB100A accepts a wide phase range; 0..360 is the useful part.
    """

    freq_min_Hz: float = 9_000.0             # SMB100A RF-path minimum (9 kHz)
    freq_max_Hz: float = 6_000_000_000.0     # 6 GHz -- widen if your unit goes higher
    power_min_dBm: float = -145.0
    power_max_dBm: float = 18.0              # base-model max level; raise for high-power option
    phase_min_deg: float = -360.0
    phase_max_deg: float = 360.0
    # SWEEPS (ramp_frequency / ramp_power / ramp_phase, for fly scans,
    # 2026-10-10): the pace a sweep may be asked for, in the knob's unit per
    # second. A pace outside these is clamped and warned, like a setpoint.
    #   frequency: 1 kHz/s (slower than any scan wants) .. 10 GHz/s (the whole
    #     band in about a second -- the steps then get large; a fly scan does
    #     not mind, it bins by the value each step SENT, but a lock-in behind
    #     it can only follow at its own time constant);
    #   power: 0.01 .. 100 dB/s. Careful with large power sweeps: the SMB100A
    #     switches its step attenuator at fixed levels, and a mechanical
    #     attenuator clicks at every switch point (VERIFY which one your unit
    #     has, and the attenuator mode, before sweeping across tens of dB);
    #   phase: 0.01 .. 3600 deg/s.
    ramp_rate_min_Hz_per_s: float = 1.0e3
    ramp_rate_max_Hz_per_s: float = 1.0e10
    ramp_rate_min_dB_per_s: float = 0.01
    ramp_rate_max_dB_per_s: float = 100.0
    ramp_rate_min_deg_per_s: float = 0.01
    ramp_rate_max_deg_per_s: float = 3600.0


@dataclass
class Hardware:
    """Where the instrument lives. Only used by the REAL backend; the simulator
    ignores these. GPIB, same transport as the Kepco -- 28 is the SMB100A's
    factory-default GPIB address."""

    smb_visa: str = "GPIB0::28::INSTR"
    visa_timeout_ms: int = 5000
    settle_s: float = 0.05                    # small pause after a SCPI write before reading back
    # A SWEEP sends one FREQ / POW / PHAS every ramp_dt_s (softramp.py), WITHOUT
    # the settle pause above (that pause is for a read-back right after a
    # set; a sweep reads nothing back). 50 ms = 20 steps a second: one short
    # SCPI write over GPIB takes a few ms, and the SMB100A's setting time is a
    # few ms too (VERIFY both on the unit: they bound how small this may be).
    # A step that comes late does not slow the sweep: each value is computed
    # from the elapsed time.
    ramp_dt_s: float = 0.05


@dataclass
class UI:
    """User-interface preferences. `theme` is a START-UP setting: it selects the
    light/dark palette when the GUI launches (there is no live toggle). Persisted
    in the .ini and carried over the wire so a remote GUI matches the service."""

    theme: str = "dark"                       # "dark" or "light"


@dataclass
class Config:
    """The whole configuration, one object to pass around."""

    signal: Signal = None
    limits: Limits = None
    hardware: Hardware = None
    ui: UI = None

    def __post_init__(self):
        # dataclasses can't use a mutable default directly, so fill in here.
        self.signal = self.signal or Signal()
        self.limits = self.limits or Limits()
        self.hardware = self.hardware or Hardware()
        self.ui = self.ui or UI()

    # ---- plain-text persistence (INI format, human-editable) --------------

    _GROUPS = {
        "signal": Signal,
        "limits": Limits,
        "hardware": Hardware,
        "ui": UI,
    }

    def save(self, path: str) -> None:
        parser = configparser.ConfigParser()
        for name in self._GROUPS:
            parser[name] = {k: str(v) for k, v in asdict(getattr(self, name)).items()}
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("# smb-control configuration -- edit values, keep keys.\n")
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
    """Cast a string read from the .ini back to the field's declared type."""
    if type_name in ("bool", bool):
        return str(raw).strip().lower() in ("1", "true", "yes", "on")
    if type_name in ("int", int):
        return int(raw)
    if type_name in ("float", float):
        return float(raw)
    return raw
