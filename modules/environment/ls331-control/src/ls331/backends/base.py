"""The hardware interface -- what the rest of the code is allowed to assume.

typing.Protocol is Python's "structural interface": any object with these
methods counts as a Ls331Backend. There are two: the simulated cryostat
(`sim.py`) and the real Lake Shore 331 through pyvisa (`lakeshore331.py`).
The brain (controller.py) depends ONLY on this interface.

The methods mirror the 331's command set one to one, in the instrument's own
numbers (loop 1 / 2, input "A" / "B", RANGE 0..3, CMODE 1..6), so that the
real backend stays a thin translation and every DECISION (clamping, refusing,
"reached") lives in one place, the brain. Everything is fire-and-forget, like
the instrument: `set_setpoint` stores a new target and returns; the 331's own
loop then drives the heater and the brain watches the readings.

READING STATUS BITS (RDGST?, manual): an input whose status is not 0 has no
trustworthy temperature. The brain turns such a reading into NaN, never into
the last good number.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

#: RDGST? bit weights (manual, RDGST command)
RDG_INVALID = 1
RDG_T_UNDER = 16
RDG_T_OVER = 32
RDG_UNITS_ZERO = 64
RDG_UNITS_OVER = 128

#: HTRST? codes: 0 no error, 1 open load, 2 short (manual, HTRST command)
HEATER_FAULTS = {0: "none", 1: "open load", 2: "short"}


def reading_state(bits: int) -> str:
    """The RDGST bits as ONE word for the status (the worst one wins).
    "ok" only when no bit is set."""
    b = int(bits)
    if b & RDG_INVALID:
        return "invalid"
    if b & RDG_UNITS_OVER:
        return "units over range"
    if b & RDG_UNITS_ZERO:
        return "units zero"
    if b & RDG_T_OVER:
        return "T over range"
    if b & RDG_T_UNDER:
        return "T under range"
    return "ok"


#: every word reading_state() can give, plus "unknown" before the first read
READING_STATES = ("unknown", "ok", "invalid", "units over range", "units zero",
                  "T over range", "T under range")


@dataclass
class ControlSetup:
    """CSET? <loop> -> <input>,<units>,<powerup enable>,<current/power>.

    input   -- "A" or "B": the sensor this loop regulates on.
    units   -- 1 kelvin, 2 celsius, 3 sensor units (of the SETPOINT).
    powerup -- 1: the loop comes back ON after a power failure; 0: off.
    htr_display -- loop 1 only: heater output shown as 1 current or 2 power.
    """

    input: str = "A"
    units: int = 1
    powerup: int = 0
    htr_display: int = 1


@runtime_checkable
class Ls331Backend(Protocol):
    """One Lake Shore 331: two inputs, two control loops."""

    simulated: bool

    def open(self) -> None:
        """Connect and check the instrument is a 331. Must NOT change anything
        on the controller: the brain adopts what the box is already doing."""

    def close(self) -> None:
        """Disconnect. Must NOT change anything either (switching the heater
        off at shutdown is the BRAIN's decision). Safe to call twice."""

    def idn(self) -> str:
        """*IDN? -> 'LSCI,MODEL331S,<serial>,<firmware>'."""

    # ---- inputs ----------------------------------------------------------
    def read_kelvin(self, inp: str) -> float:
        """KRDG? <inp>: the reading in kelvin."""

    def read_sensor_units(self, inp: str) -> float:
        """SRDG? <inp>: the raw sensor reading (V for a diode, ohm for a
        resistor)."""

    def read_reading_status(self, inp: str) -> int:
        """RDGST? <inp>: the status bits (see the RDG_* constants)."""

    # ---- loops -----------------------------------------------------------
    def read_setpoint(self, loop: int) -> float: ...
    def set_setpoint(self, loop: int, value: float) -> None: ...
    def read_control_setup(self, loop: int) -> ControlSetup: ...
    def set_control_setup(self, loop: int, setup: ControlSetup) -> None: ...
    def read_ramp(self, loop: int) -> tuple[bool, float]:
        """RAMP? <loop> -> (on, rate in K/min)."""
    def set_ramp(self, loop: int, on: bool, rate_K_per_min: float) -> None: ...
    def read_ramp_status(self, loop: int) -> bool:
        """RAMPST? <loop>: True while the setpoint is still ramping."""
    def read_mode(self, loop: int) -> int:
        """CMODE? <loop> -> 1..6."""
    def set_mode(self, loop: int, mode: int) -> None: ...
    def read_pid(self, loop: int) -> tuple[float, float, float]: ...
    def set_pid(self, loop: int, p: float, i: float, d: float) -> None: ...
    def read_manual_output(self, loop: int) -> float:
        """MOUT? <loop>: manual output in percent."""
    def set_manual_output(self, loop: int, percent: float) -> None: ...

    # ---- loop 1 heater -----------------------------------------------------
    def read_heater_range(self) -> int:
        """RANGE?: 0 off, 1 low, 2 medium, 3 high."""
    def set_heater_range(self, rng: int) -> None: ...
    def read_heater_output(self) -> float:
        """HTR?: loop 1 heater output in percent of the range's full scale."""
    def read_heater_status(self) -> int:
        """HTRST?: 0 none, 1 open load, 2 short."""

    # ---- loop 2 (the analog output used as a second heater) ----------------
    def read_loop2_enabled(self) -> bool:
        """True when the analog output is driven by control loop 2."""
    def set_loop2_enabled(self, on: bool) -> None: ...
    def read_loop2_output(self) -> float:
        """Loop 2 output in percent of 10 V."""
