"""Configuration: every tunable number of THIS SOFTWARE in one place.

Same idea as the other modules -- Python dataclasses with sensible defaults,
saved to / loaded from a plain-text .ini file so nothing is lost across a
restart. Units are in every field name; temperatures are KELVIN, because the
module drives the Lake Shore 331 in kelvin only (CSET units = 1).

What is NOT here, on purpose: the settings stored IN the 331 -- which input
each loop controls, the PID gains, the control mode, the ramp, the heater
range, the manual output. The controller remembers them across power cycles
and they can be changed on its front panel, so they live in the instrument.
The module READS them at start (adopt, never write) and in every status
frame, and changes one only when someone asks (a verb from the GUI, a scan or
a console). A copy in this file would go stale the moment someone touches the
front panel.

The groups:
  * temperature -- what counts as "reached", the flag a scan waits on;
  * limits      -- our safety envelope (protected: only the instrument's own
                   PC may change it over the wire, control.config_refusal);
  * hardware    -- how the real backend reaches the 331, how often it polls,
                   and what happens at service stop;
  * sim         -- the simulated cryostat (bath temperature, thermal link);
  * ui          -- GUI preferences.
"""

from __future__ import annotations

import configparser
from dataclasses import dataclass, asdict, fields

#: The 331's sensor inputs and control loops, as the instrument names them.
INPUTS = ("A", "B")
LOOPS = (1, 2)

#: Loop 1 heater ranges, RANGE 0..3 in the 331's own numbering.
HEATER_RANGES = ("off", "low", "medium", "high")

#: CMODE 1..6 (manual, CMODE command), in our wire spelling.
CONTROL_MODES = ("manual_pid", "zone", "open_loop",
                 "autotune_pid", "autotune_pi", "autotune_p")

#: CSET <units>: 1 kelvin, 2 celsius, 3 sensor units. The module works in
#: kelvin only; any other setting is REPORTED and setpoints are refused.
SETPOINT_UNITS = ("K", "C", "sensor")

#: Instrument ranges (Lake Shore 331 manual, command reference). These are the
#: BOX's limits; our own, tighter envelope is `Limits`.
P_RANGE = (0.1, 1000.0)          # PID <loop>,<P>  0.1 .. 1000
I_RANGE = (0.1, 1000.0)          # <I> reset, 0.1 .. 1000 (repeats per minute)
D_RANGE = (0.0, 200.0)           # <D> rate, 0 .. 200 (percent)
MOUT_RANGE = (0.0, 100.0)        # MOUT <loop>,<percent>
RAMP_RATE_RANGE_K_PER_MIN = (0.1, 100.0)   # RAMP <loop>,<on>,<rate>


@dataclass
class Temperature:
    """When a loop's temperature counts as REACHED -- the flag a scan waits on.

    tolerance_K   -- |setpoint - reading of the loop's control input| that still
                     counts as there.
    stable_time_s -- the reading must stay inside the tolerance this long,
                     continuously (and the loop must not be ramping), before
                     `stable_<loop>` goes True. A cryostat stage overshoots and
                     rings; 30 s rides most of that out.
    slowest_rate_K_per_min -- a pessimistic rate, used ONLY to derive how long
                     a scan may wait for one point (describe's `timeout_s`):
                     cooling a stage is passive, through the link to the bath,
                     and slow near the bath temperature.
    slope_window_s -- the MEASURED rate of change (status `slope_*_K_per_min`,
                     shown in the GUI while the temperature ramps or follows a
                     new setpoint) is a straight-line fit through the valid
                     readings of the last this-many seconds. Longer = smoother
                     but slower to follow a change of pace (it lags by about
                     half the window).
    """

    tolerance_K: float = 0.1
    stable_time_s: float = 30.0
    slowest_rate_K_per_min: float = 1.0
    slope_window_s: float = 30.0


@dataclass
class Limits:
    """Our safety envelope. Values outside it are clamped and the clamp is
    announced as a warn event. Protected: only the instrument's own PC may
    change these over the wire.

    setpoint_min_K, setpoint_max_K -- every setpoint (both loops, also the
                     target of a sweep) is clamped into this. 325 K is a common
                     upper limit of a cryostat's wiring and epoxy; lower it in
                     the .ini for a sample that cannot take room temperature.
    max_heater_range -- the highest loop 1 heater range anyone may select
                     ("off", "low", "medium", "high"). Cap it at "medium" when
                     a 50 W "high" would cook the stage.
    ramp_rate_min_K_per_min, ramp_rate_max_K_per_min -- the range of the 331's
                     own setpoint ramp (and of a fly-scan sweep). The box takes
                     0.1 .. 100 K/min.
    manual_output_max_pct -- ceiling for the manual output (MOUT), percent of
                     the heater range's full power.
    trip_temperature_K -- OVER-TEMPERATURE TRIP. When a loop's control input
                     reads above this, the service switches BOTH outputs off
                     (heater range off, loop 2 off) at the next poll, in every
                     control mode -- also open loop / manual output, where the
                     331 itself does not regulate at all and nothing else stops
                     a runaway (seen 2026-12-03: open loop at 100 % manual
                     output on "high" heated the stage at ~17 K/min). Switching
                     an output on is refused until the temperature is 1 K below
                     the trip again. Keep it a few kelvin ABOVE setpoint_max_K,
                     or a normal overshoot at the top setpoint trips it.
                     0 = no trip.
    """

    setpoint_min_K: float = 0.0
    setpoint_max_K: float = 325.0
    max_heater_range: str = "high"
    ramp_rate_min_K_per_min: float = RAMP_RATE_RANGE_K_PER_MIN[0]
    ramp_rate_max_K_per_min: float = RAMP_RATE_RANGE_K_PER_MIN[1]
    manual_output_max_pct: float = 100.0
    trip_temperature_K: float = 330.0


@dataclass
class Hardware:
    """How the REAL backend reaches the 331 (used only with --real), how often
    it is read, and what the service does when it stops.

    resource  -- the VISA address: "GPIB0::12::INSTR" (GPIB, factory address 12)
                 or "ASRL5::INSTR" (RS-232 on COM5). `--resource` / `--port`
                 on the service override it. # VERIFY on the lab PC.
    baud      -- RS-232 only: 9600 (the 331 also offers 300 / 1200; 7 data
                 bits, ODD parity, 1 stop bit are fixed and set by the backend).
    timeout_ms -- how long to wait for a reply.
    command_gap_s -- silence kept between two commands. The 331's serial
                 interface is slow: the manual asks for >= 50 ms.
    poll_s    -- how often the readings (KRDG/SRDG/RDGST of both inputs), the
                 heater output and the ramp status are read.
    settings_poll_s -- how often the STORED settings (setpoints, CSET, CMODE,
                 PID, RAMP, MOUT, RANGE, loop 2 output) are re-read, to notice a
                 change made on the front panel.
    ramp_poll_s -- while a sweep runs or a fly scan records, only the two
                 temperatures and the ramp status are read, this often.
    expected_model -- open() refuses an instrument whose *IDN? model field does
                 not contain this ("MODEL331" matches MODEL331S and MODEL331E).
    heater_off_on_shutdown -- switch both outputs OFF (RANGE 0, loop 2 off)
                 when the service stops. FALSE by default, see the module
                 README: a cryostat regulating at temperature should keep
                 regulating when the software stops -- the 331 runs its loops
                 by itself, and switching the heater off would send the sample
                 towards the bath temperature unattended. A restart
                 (shutdown keep_outputs) never switches anything.
    """

    resource: str = "GPIB0::12::INSTR"
    baud: int = 9600
    timeout_ms: int = 2000
    command_gap_s: float = 0.05
    poll_s: float = 0.5
    settings_poll_s: float = 5.0
    ramp_poll_s: float = 0.2
    expected_model: str = "MODEL331"
    heater_off_on_shutdown: bool = False


@dataclass
class Sim:
    """The simulated cryostat (no effect on the real backend).

    bath_K          -- the cold bath the stage is tied to: 4.2 (liquid helium)
                       or 77 (liquid nitrogen).
    link_W_per_K    -- thermal conductance of the stage's link to the bath.
                       0.1 W/K: the "low" range (0.5 W) lifts the stage ~5 K,
                       "medium" (5 W) ~50 K, "high" (50 W) to room temperature.
    start_K         -- where the stage is when the simulator starts.
    """

    bath_K: float = 4.2
    link_W_per_K: float = 0.1
    start_K: float = 4.2


@dataclass
class UI:
    """User-interface preferences. `theme` is a START-UP setting (no live toggle)."""

    theme: str = "dark"                       # "dark" or "light"


@dataclass
class Config:
    """The whole configuration, one object to pass around."""

    temperature: Temperature = None
    limits: Limits = None
    hardware: Hardware = None
    sim: Sim = None
    ui: UI = None

    def __post_init__(self):
        # dataclasses can't use a mutable default directly, so fill in here.
        self.temperature = self.temperature or Temperature()
        self.limits = self.limits or Limits()
        self.hardware = self.hardware or Hardware()
        self.sim = self.sim or Sim()
        self.ui = self.ui or UI()

    # ---- plain-text persistence (INI format, human-editable) --------------

    _GROUPS = {
        "temperature": Temperature,
        "limits": Limits,
        "hardware": Hardware,
        "sim": Sim,
        "ui": UI,
    }

    def save(self, path: str) -> None:
        parser = configparser.ConfigParser()
        for name in self._GROUPS:
            parser[name] = {k: str(v) for k, v in asdict(getattr(self, name)).items()}
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("# ls331-control configuration -- edit values, keep keys.\n")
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
