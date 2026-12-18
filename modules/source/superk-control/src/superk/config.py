"""Configuration: every tunable number in one place.

Python dataclasses with sensible defaults, saved to / loaded from a plain-text
.ini file so nothing is lost across a restart. A dataclass is just a class where
you list the fields and Python writes the boring __init__ for you.

Units are explicit in every field name:
    wavelengths in nanometres (nm), power level and RF amplitude in percent (%),
    times in seconds (s), temperatures in degrees Celsius (C).

Per-line and per-filter values are stored as COMMA-SEPARATED strings
("650,700,0,..."), the same trick clMag uses for its AUX channel lists: a plain
string survives the .ini file and the JSON wire unchanged, and the brain parses
it with `floats()` / `ints()` / `names()` below.

THE SAFETY IDEA of this file: the SuperK EXTREME is a class 4 laser. Nothing in
here can make it emit at start-up -- there is deliberately NO "emission at
start" field -- and the power level every request is clamped to has its own
ceiling (`limits.power_max_pct`) that you raise on purpose, not by accident.
"""

from __future__ import annotations

import configparser
from dataclasses import dataclass, asdict, fields

#: The SuperK SELECT RF driver has 8 independent RF channels = 8 lines that can
#: be diffracted out of the white light at once (register blocks 0x90-0x97 for
#: the wavelength, 0xB0-0xB7 for the amplitude).
N_LINES = 8


@dataclass
class Startup:
    """PRESETS -- values the operator can send to the laser from the settings.

    (The group keeps its old name "startup" so existing .ini files still load.)

    Lukas's rule (2026-09-27): starting the service READS the laser and adopts
    whatever it is doing -- nothing in here is pushed at start any more. A value
    in this group reaches the laser only when someone CHANGES it (Settings >
    Apply, or set_config over the wire); then just the changed values are sent,
    through the normal setters, so they are clamped and announced like any
    other request.

    Emission is NOT here on purpose: no setting can switch the laser on.
    """

    power_pct: float = 10.0                    # EXTREME power level preset
    filter: str = "VIS-nIR"                    # AOTF crystal preset
    # line 1 is the "scan" line; lines 2..8 at 0 % amplitude = not emitting
    wavelengths_nm: str = "650,700,750,800,850,600,550,520"
    amplitudes_pct: str = "80,0,0,0,0,0,0,0"


@dataclass
class Limits:
    """Hard safety envelope. Every request is clamped to it, and a clamp is
    announced as a warn event -- nothing is silently changed.

    power_max_pct -- the EXTREME's power level ceiling. Deliberately below 100:
                     raise it in the .ini when the experiment needs it.
    amplitude_max_pct -- RF amplitude ceiling per AOTF line. Above the crystal's
                     saturation point more RF does not give more light (the
                     diffraction efficiency goes over the top of its sin^2),
                     it only heats the crystal.
    ramp_rate_min_nm_per_s, ramp_rate_max_nm_per_s -- the pace a wavelength
                     SWEEP of one line (ramp_wavelength, fly scans,
                     2026-10-10) may be asked for. The AOTF itself retunes in
                     microseconds (only the RF frequency changes); what limits
                     a sweep is the Interbus: one register write per step,
                     every hardware.ramp_dt_s. At 100 nm/s and 50 ms the steps
                     are 5 nm -- the fly scan bins by the value each step SENT,
                     so coarse steps only coarsen the pixels. # VERIFY on the
                     rig how fast a line can be written (it bounds both).
    """

    power_min_pct: float = 0.0
    power_max_pct: float = 50.0
    amplitude_max_pct: float = 100.0
    ramp_rate_min_nm_per_s: float = 0.01
    ramp_rate_max_nm_per_s: float = 100.0


@dataclass
class Filters:
    """The AOTF crystals the ONE RF driver can drive.

    Lab setup: a SuperK SELECT with a VIS-nIR and an nIR2 crystal, and a SuperK
    SELECT2 with only an IR crystal, all fed by a single RF driver -- so exactly
    ONE crystal is active at a time, and the allowed wavelength range of every
    line follows that choice.

    names       -- labels shown in the GUI and used on the wire (set_filter)
    min_nm/max_nm -- the tuning range of each crystal (NKT datasheet classes:
                  VIS-nIR 500-900, nIR2 800-1400, IR 1100-2000). The real
                  backend reads the range from the RF driver after selecting a
                  crystal and that reading wins (# VERIFY registers 0x34/0x35).
    crystal     -- NKT's number for each crystal, as the RF driver reports it
                  in its read-only "connected crystal" register (75h): 1 and 2
                  are the two slots of the SELECT housing with the LOWEST bus
                  address, 3 and 4 the slots of the next housing. "-/IR" means
                  SELECT2's slot 1 is empty and IR sits in slot 2, hence 4 --
                  IF SELECT2 has the higher address (# VERIFY with NKT CONTROL;
                  if it is the lower one the table is "3,4,2").
                  Within one housing the backend switches crystals itself (the
                  SELECT's RF switch); a crystal in the OTHER housing needs the
                  RF cable moved by hand, and the backend says so.
    """

    names: str = "VIS-nIR,nIR2,IR"
    min_nm: str = "500,800,1100"
    max_nm: str = "900,1400,2000"
    crystal: str = "1,2,4"
    # AUTO CRYSTAL (2026-12-02). True: a line wavelength outside the ACTIVE
    # crystal but inside another crystal of this table SELECTS that crystal
    # first (RF off -> select -> lines re-sent -> RF back on, the same safe
    # sequence as the Crystal control), so a 500 -> 1000 nm spectrum scan
    # really gets 1000 nm instead of being clamped at 900 nm with a warn event
    # nobody sees during a scan. Where two ranges overlap the active crystal is
    # kept (no needless switch). A wavelength in NO crystal is still clamped.
    # Lukas's old MO program switched at 828 nm the same way.
    # False: the old behaviour -- every wavelength clamped to the active crystal.
    auto_switch: bool = True
    # After a crystal switch the light is not usable for a while (the old MO
    # program waited 10 s before measuring). Until this many seconds after a
    # switch, status `crystal_settled` is False and a scan's wavelength / crystal
    # settle keeps waiting. # VERIFY on the instrument how long it really takes.
    switch_settle_s: float = 10.0
    # OVERLAP RULE (2026-12-02, Lukas: "allow to select option"). Which crystal
    # auto crystal picks for a wavelength that TWO crystals cover:
    #   "keep"      -- the ACTIVE crystal stays as long as it covers the
    #                  wavelength (no needless RF blip and settle). Default.
    #   "switch_at" -- a fixed crossover: below switch_nm the lower crystal,
    #                  at/above it the upper one, whichever is active (the old
    #                  MO program's behaviour, 828 nm). For a pair whose overlap
    #                  does not contain switch_nm (nIR2/IR: 1100-1400 nm) the
    #                  crossover is the MIDDLE of their overlap (1250 nm).
    # Settable live (describe controls crystal_overlap / switch_wavelength,
    # verb set_overlap, or Settings > Filters); applies to the NEXT set.
    # An explicit crystal_index (a scan choosing the crystal) PINS the crystal
    # and suspends both rules until the pin is released (laser.py).
    overlap: str = "keep"
    switch_nm: float = 828.0


@dataclass
class Hardware:
    """Where the instrument lives. Only used by the REAL backend; the simulator
    ignores most of it.

    The SuperK is an Interbus system: one serial (USB) port, several MODULES on
    it, each with its own address. The addresses below are NKT's usual ones but
    they are system-specific (# VERIFY with NKT CONTROL, or leave `autodetect`
    on so the backend finds them by their module-type code).
    """

    port: str = "COM3"                 # the EXTREME's USB virtual COM port
    dll_path: str = ""                 # "" = find NKTPDLL.dll via NKTP_SDK_PATH
    autodetect: bool = True            # find modules by type code (0x60 / 0x66)
    extreme_addr: int = 15             # SuperK EXTREME main module (0x0F)
    rf_addr: int = 16                  # SuperK SELECT RF driver
    # The EXTREME's own watchdog switches emission OFF when it hears nothing
    # for this many seconds -- the only protection that still works when the
    # service process is KILLED (no code runs then). 0 disables it.
    # Written at start ONLY if the laser's own value differs (a safety
    # interlock, kept deliberately -- see CLAUDE.local.md).
    watchdog_s: int = 10
    poll_hz: float = 5.0               # how often the worker re-reads the hardware
    # A wavelength SWEEP (ramp_wavelength) writes the line's wavelength
    # register once every ramp_dt_s (softramp.py). 50 ms = 20 writes a second;
    # a register write is a few bytes on the Interbus (# VERIFY how long one
    # takes, with the poll's ~20 reads competing for the same port). A late
    # step does not slow the sweep: each value is computed from the time.
    ramp_dt_s: float = 0.05
    # Lost-client guard: a REMOTE GUI that switches emission on becomes its
    # "owner" and pings the service every second. If the owner is silent for
    # this long (GUI crashed, network gone), the service switches emission OFF.
    # Emission switched on WITHOUT an owner (a scan routine, the console)
    # has no guard, so a long scan is never cut. 0 disables the guard.
    client_timeout_s: float = 5.0
    # Opt-in: switch emission off when the service starts. Default False since
    # 2026-09-27 (Lukas: a start must only READ the laser; an emitting laser
    # is ADOPTED and shown as emitting).
    emission_off_on_start: bool = False
    # LIGHT FAULT (2026-12-04). While emission (and RF) is wanted but the laser
    # reports it is not emitting, status `fault` is set, so a scan PAUSES and
    # re-measures the point instead of recording darkness (the EXTREME may stop
    # emitting on its own to recalibrate; in one night run it stopped and did
    # not come back). After the light returns the fault is held for this many
    # seconds more, so the first point after a drop is taken with the output
    # power settled again. 0 = clear the fault as soon as the light is back.
    #
    # A SWITCH-ON we commanded (emission on, RF on, a crystal switch) is NOT a
    # fault: the light is merely not there YET. Status `light_settled` is False
    # instead, from the command until the light is there plus this hold-off,
    # and the RF control's settle waits for it -- like any other setpoint.
    # (A fault there made the scan's "RF on" routine step fail: scan-core
    # gives up on a fault after 1 s, and the hold-off alone is 5 s.)
    light_holdoff_s: float = 5.0
    # ...unless the light has still not come `light_start_timeout_s` after the
    # command: then it IS a fault (the laser did not start), and a scan stops
    # or pauses instead of measuring darkness.
    light_start_timeout_s: float = 60.0
    # Sim only: seconds from "emission on" until the laser reports emitting.
    sim_warmup_s: float = 1.5


@dataclass
class UI:
    """User-interface preferences. `theme` is a START-UP setting: it selects the
    light/dark palette when the GUI launches (there is no live toggle)."""

    theme: str = "dark"                       # "dark" or "light"


@dataclass
class Config:
    """The whole configuration, one object to pass around."""

    startup: Startup = None
    limits: Limits = None
    filters: Filters = None
    hardware: Hardware = None
    ui: UI = None

    def __post_init__(self):
        # dataclasses can't use a mutable default directly, so fill in here.
        self.startup = self.startup or Startup()
        self.limits = self.limits or Limits()
        self.filters = self.filters or Filters()
        self.hardware = self.hardware or Hardware()
        self.ui = self.ui or UI()

    # ---- plain-text persistence (INI format, human-editable) --------------

    # A new group must ALSO be added in __post_init__ above and in the settings
    # dialog's group list (docs/DEVELOPER_NOTES.md gotcha #4). protocol.py uses
    # asdict(), so it follows this class automatically.
    _GROUPS = {
        "startup": Startup,
        "limits": Limits,
        "filters": Filters,
        "hardware": Hardware,
        "ui": UI,
    }

    def save(self, path: str) -> None:
        parser = configparser.ConfigParser()
        for name in self._GROUPS:
            parser[name] = {k: str(v) for k, v in asdict(getattr(self, name)).items()}
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("# superk-control configuration -- edit values, keep keys.\n")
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

    The bool case is the classic trap: bool("False") is True in Python, so the
    string has to be parsed (docs/DEVELOPER_NOTES.md gotcha #3).
    """
    if type_name in ("bool", bool):
        return str(raw).strip().lower() in ("1", "true", "yes", "on")
    if type_name in ("int", int):
        return int(float(raw))
    if type_name in ("float", float):
        return float(raw)
    return raw


# ---- comma-list helpers ------------------------------------------------------

def names(text: str) -> list[str]:
    """'VIS-nIR, nIR2,IR' -> ['VIS-nIR', 'nIR2', 'IR'] (empty items dropped)."""
    return [t.strip() for t in str(text).split(",") if t.strip()]


def floats(text: str, n: int | None = None, fill: float = 0.0) -> list[float]:
    """'650,700' -> [650.0, 700.0]; padded/truncated to n items when n is given,
    so a short list in a hand-edited .ini cannot crash the brain."""
    out = []
    for t in str(text).split(","):
        t = t.strip()
        if t:
            try:
                out.append(float(t))
            except ValueError:
                out.append(fill)
    if n is not None:
        out = (out + [fill] * n)[:n]
    return out


def ints(text: str, n: int | None = None, fill: int = 1) -> list[int]:
    return [int(round(v)) for v in floats(text, n, float(fill))]


def join(values) -> str:
    """[650.0, 700.0] -> '650,700' (the inverse of floats())."""
    return ",".join(f"{v:g}" for v in values)
