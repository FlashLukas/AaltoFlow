"""A simulated Lake Shore 331 on a simulated cryostat, so everything runs offline.

THE PLANT. A sample stage with a heat capacity, tied to a cold bath (liquid
helium 4.2 K or nitrogen 77 K) through a thermal link, heated by the two loop
outputs:

    C(T) dT/dt = P1 + P2 - G (T - T_bath)

  C(T) = 0.2 + 0.01 T  J/K   -- grows with T, as a real stage's does (so the
                               stage responds in ~2 s near 4 K and ~30 s near
                               room temperature)
  G    = sim.link_W_per_K     -- the link to the bath (default 0.1 W/K)
  P1   = loop 1 heater: output % x the range's full power
         (low 0.5 W, medium 5 W, high 50 W -- a 50 ohm heater)
  P2   = loop 2 (the analog output used as a heater): output % x 1 W

Sensor A sits on the stage. Sensor B is a second thermometer a little further
away: it follows A with a 5 s lag and reads 0.05 K warmer. Both report a
silicon-diode voltage as their "sensor units" (a smooth monotonic curve that
looks like a DT-670's: ~1.6 V at 4 K, ~1.0 V at 77 K, ~0.56 V at 300 K).

THE CONTROLLER. Each loop runs a PID on its control input, in the Lake Shore
form (gains as on the front panel):

    output % = P [ e + (I/60) integral(e dt) + (D/100) (-dT/dt) ] + MOUT

with e = setpoint - reading in K, I in repeats per minute; clipped to
0..100 % with anti-windup. Open-loop mode (CMODE 3) outputs MOUT alone. The
AutoTune modes run the same PID here -- the simulator has to be plausible, not
a copy of Lake Shore's firmware.

THE ZONE TABLE. Each loop keeps its own 10-zone table (ZONE / ZONE?), all
zones top 0 at start, like a 331 from the factory. In zone mode (CMODE 2) the
simulator does what the manual describes: whenever the setpoint is set (or
zone mode is switched on), the zone the setpoint falls in supplies P, I, D,
the manual output and -- loop 1 -- the heater range. Between setpoint changes
nothing is re-applied, so a gain changed by hand stays until the next one.

THE SETPOINT RAMP. With RAMP on, the setpoint the loop uses walks from where
it is to the commanded value at the ramp rate; RAMPST? is 1 meanwhile. SETP?
returns the COMMANDED value (the end of the ramp). # VERIFY on the real 331
whether SETP? returns the final or the moving setpoint while ramping -- the
brain is written to cope with both.

INJECTABLE FAULTS for tests:
  * `load_fault = 1` (open) or `2` (short): HTRST? reports it and the loop 1
    heater range drops to off, like the real box.
  * `input_bits["A"] = 1` (invalid) etc.: RDGST? reports the bits and KRDG?
    answers 0.0, as the real box does for a reading it cannot make.

Time comes from an injectable clock; the plant is integrated in small steps up
to "now" whenever it is read or commanded, so a test can jump the clock by an
hour and get the right answer without waiting.
"""

from __future__ import annotations

import bisect
import random
import time

from .base import ZONE_COUNT, ControlSetup, Zone, zone_for

#: integration step, seconds (the fastest time constant is ~2 s)
_DT = 0.05

#: loop 1 full power per heater range, W (50 ohm heater). Index = RANGE.
RANGE_POWER_W = (0.0, 0.5, 5.0, 50.0)
#: loop 2 full power, W (10 V into the load)
LOOP2_POWER_W = 1.0

#: a DT-670-like diode curve, (K, V): monotonic, interpolated linearly
_DIODE = ((1.4, 1.69), (4.2, 1.63), (10.0, 1.42), (20.0, 1.21), (30.0, 1.11),
          (77.0, 1.025), (150.0, 0.86), (200.0, 0.75), (300.0, 0.56), (400.0, 0.36),
          (500.0, 0.16))
_DIODE_K = [k for k, _ in _DIODE]


def diode_volts(T: float) -> float:
    """Sensor units of the simulated diode at temperature T (K)."""
    if T <= _DIODE[0][0]:
        return _DIODE[0][1]
    if T >= _DIODE[-1][0]:
        return _DIODE[-1][1]
    j = bisect.bisect_right(_DIODE_K, T)
    (k0, v0), (k1, v1) = _DIODE[j - 1], _DIODE[j]
    return v0 + (v1 - v0) * (T - k0) / (k1 - k0)


class _SimLoop:
    def __init__(self, inp: str, setpoint: float, p: float, i: float, d: float):
        self.setup = ControlSetup(input=inp, units=1, powerup=0, htr_display=1)
        self.target = float(setpoint)       # SETP (the commanded value)
        self.active = float(setpoint)       # what the loop regulates to (ramped)
        self.ramp_on = False
        self.ramp_rate = 1.0                # K/min
        self.mode = 1
        self.p, self.i, self.d = float(p), float(i), float(d)
        self.mout = 0.0
        self.integral = 0.0
        self.output = 0.0                   # percent
        # the zone table: top 0 everywhere = unused, as from the factory
        self.zones = [Zone() for _ in range(ZONE_COUNT)]


class SimulatedLs331:
    simulated = True

    def __init__(self, start_K: float = 4.2, bath_K: float = 4.2,
                 link_W_per_K: float = 0.1,
                 setpoint_1_K: float = 4.2, setpoint_2_K: float = 4.2,
                 heater_range: int = 0, loop2_enabled: bool = False,
                 input_1: str = "A", input_2: str = "B",
                 p: float = 50.0, i: float = 20.0, d: float = 0.0,
                 clock=time.monotonic, noise: bool = True, seed: int | None = None):
        self._clock = clock
        self._rng = random.Random(seed)
        self._noise = noise
        self.bath = float(bath_K)
        self.G = float(link_W_per_K)
        self.T = float(start_K)              # the stage (sensor A)
        self.Tb = float(start_K)             # sensor B (lagging)
        self.loops = {1: _SimLoop(input_1, setpoint_1_K, p, i, d),
                      2: _SimLoop(input_2, setpoint_2_K, p, i, d)}
        self.range = int(heater_range)
        self.loop2_on = bool(loop2_enabled)
        self.load_fault = 0                  # tests: 1 open load, 2 short
        self.input_bits = {"A": 0, "B": 0}   # tests: RDGST bits to report
        self.power_W = 0.0
        self._prev_T = self.T
        self._t = clock()
        self._open = False

    # ---- lifecycle -------------------------------------------------------------

    def open(self) -> None:
        self._advance()
        self._open = True

    def close(self) -> None:
        self._open = False

    def idn(self) -> str:
        return "LSCI,MODEL331S,SIM,1.0 (simulated)"

    # ---- the plant ---------------------------------------------------------------

    def _advance(self) -> None:
        """Integrate the plant and both loops from the last call up to now."""
        now = self._clock()
        span = now - self._t
        self._t = now
        if span <= 0:
            return
        # The step must stay well inside the fastest time constant of the
        # closed loop, or the simple (explicit Euler) integration oscillates
        # numerically: a high P on the 50 W range at 4 K is a ~0.01 s loop.
        # A long gap (a test jumping the clock) is capped at 200 000 steps.
        left = span
        budget = 200000
        while left > 1e-12:
            dt = min(left, self._max_dt())
            budget -= 1
            if budget <= 0:
                dt = left
            self._step(dt)
            left -= dt

    def _max_dt(self) -> float:
        """Half the fastest time constant: (power per K of error + link) / C."""
        c = 0.2 + 0.01 * max(self.T, 0.0)
        k = self.G
        for n, full in ((1, RANGE_POWER_W[self.range]), (2, LOOP2_POWER_W)):
            lp = self.loops[n]
            if lp.mode != 3:
                k += lp.p / 100.0 * full
        return max(1e-4, min(_DT, 0.5 * c / k))

    def _input_T(self, inp: str) -> float:
        return self.T if inp == "A" else self.Tb + 0.05

    def _loop_output(self, n: int, dt: float, dTdt: float) -> float:
        lp = self.loops[n]
        # the ramp: the regulated setpoint walks towards the commanded one
        if lp.ramp_on and lp.active != lp.target:
            step = lp.ramp_rate / 60.0 * dt
            if abs(lp.target - lp.active) <= step:
                lp.active = lp.target
            else:
                lp.active += step if lp.target > lp.active else -step
        elif not lp.ramp_on:
            lp.active = lp.target
        on = (self.range > 0) if n == 1 else self.loop2_on
        if not on:
            lp.integral = 0.0
            lp.output = 0.0
            return 0.0
        if lp.mode == 3:                      # open loop: the manual output alone
            lp.output = max(0.0, min(100.0, lp.mout))
            return lp.output
        e = lp.active - self._input_T(lp.setup.input)
        u = lp.p * (e + lp.i / 60.0 * lp.integral - lp.d / 100.0 * dTdt) + lp.mout
        # anti-windup: integrate only while the output is not pinned the
        # wrong way, and keep the integral term itself inside 0..100 %
        if 0.0 < u < 100.0 or (u >= 100.0 and e < 0) or (u <= 0.0 and e > 0):
            lp.integral += e * dt
            hi = 100.0 / max(lp.p * lp.i / 60.0, 1e-9)
            lp.integral = max(-hi, min(hi, lp.integral))
        lp.output = max(0.0, min(100.0, u))
        return lp.output

    def _step(self, dt: float) -> None:
        if self.load_fault:
            self.range = 0                    # the 331 drops the heater on a fault
        dTdt = (self.T - self._prev_T) / dt if dt > 0 else 0.0
        self._prev_T = self.T
        p1 = self._loop_output(1, dt, dTdt) / 100.0 * RANGE_POWER_W[self.range]
        p2 = self._loop_output(2, dt, dTdt) / 100.0 * LOOP2_POWER_W
        self.power_W = p1 + p2
        c = 0.2 + 0.01 * max(self.T, 0.0)
        self.T += dt * (self.power_W - self.G * (self.T - self.bath)) / c
        self.T = max(self.T, 0.3)
        self.Tb += dt * (self.T - self.Tb) / 5.0

    # ---- inputs -------------------------------------------------------------------

    def _check_input(self, inp: str) -> str:
        s = str(inp).upper()
        if s not in ("A", "B"):
            raise ValueError(f"input must be A or B, got {inp!r}")
        return s

    def read_kelvin(self, inp: str) -> float:
        s = self._check_input(inp)
        self._advance()
        if self.input_bits.get(s, 0):
            return 0.0
        noise = self._rng.gauss(0.0, 0.002) if self._noise else 0.0
        return round(self._input_T(s) + noise, 3)

    def read_sensor_units(self, inp: str) -> float:
        s = self._check_input(inp)
        self._advance()
        if self.input_bits.get(s, 0) & (1 | 64 | 128):
            return 0.0
        return round(diode_volts(self._input_T(s)), 5)

    def read_reading_status(self, inp: str) -> int:
        return int(self.input_bits.get(self._check_input(inp), 0))

    # ---- loops ----------------------------------------------------------------------

    def _loop(self, loop: int) -> _SimLoop:
        if loop not in self.loops:
            raise ValueError(f"loop must be 1 or 2, got {loop!r}")
        self._advance()
        return self.loops[loop]

    def read_setpoint(self, loop: int) -> float:
        return self._loop(loop).target

    def set_setpoint(self, loop: int, value: float) -> None:
        self._loop(loop).target = round(float(value), 3)
        self._apply_zone(loop)

    def read_control_setup(self, loop: int) -> ControlSetup:
        s = self._loop(loop).setup
        return ControlSetup(s.input, s.units, s.powerup, s.htr_display)

    def set_control_setup(self, loop: int, setup: ControlSetup) -> None:
        lp = self._loop(loop)
        lp.setup = ControlSetup(self._check_input(setup.input), int(setup.units),
                                int(setup.powerup), int(setup.htr_display))

    def read_ramp(self, loop: int) -> tuple[bool, float]:
        lp = self._loop(loop)
        return lp.ramp_on, lp.ramp_rate

    def set_ramp(self, loop: int, on: bool, rate_K_per_min: float) -> None:
        lp = self._loop(loop)
        lp.ramp_on = bool(on)
        lp.ramp_rate = round(float(rate_K_per_min), 1)
        if not lp.ramp_on:
            lp.active = lp.target             # ramp off: straight to the setpoint

    def read_ramp_status(self, loop: int) -> bool:
        lp = self._loop(loop)
        return lp.ramp_on and abs(lp.active - lp.target) > 1e-9

    def read_mode(self, loop: int) -> int:
        return self._loop(loop).mode

    def set_mode(self, loop: int, mode: int) -> None:
        if not 1 <= int(mode) <= 6:
            raise ValueError(f"CMODE {mode} out of range 1..6")
        self._loop(loop).mode = int(mode)
        self._apply_zone(loop)

    def read_pid(self, loop: int) -> tuple[float, float, float]:
        lp = self._loop(loop)
        return lp.p, lp.i, lp.d

    def set_pid(self, loop: int, p: float, i: float, d: float) -> None:
        lp = self._loop(loop)
        lp.p, lp.i, lp.d = round(float(p), 1), round(float(i), 1), round(float(d), 0)

    def read_manual_output(self, loop: int) -> float:
        return self._loop(loop).mout

    def set_manual_output(self, loop: int, percent: float) -> None:
        self._loop(loop).mout = round(float(percent), 2)

    # ---- the zone table ---------------------------------------------------------------

    def _zone_no(self, zone: int) -> int:
        z = int(zone)
        if not 1 <= z <= ZONE_COUNT:
            raise ValueError(f"zone must be 1..{ZONE_COUNT}, got {zone!r}")
        return z

    def read_zone(self, loop: int, zone: int) -> Zone:
        zn = self._loop(loop).zones[self._zone_no(zone) - 1]
        return Zone(zn.top_K, zn.p, zn.i, zn.d, zn.mout_pct, zn.range)

    def set_zone(self, loop: int, zone: int, top_K: float, p: float, i: float,
                 d: float, mout_pct: float, rng: int) -> None:
        lp, z = self._loop(loop), self._zone_no(zone)
        if not 0 <= int(rng) <= 3:
            raise ValueError(f"zone range {rng} out of range 0..3")
        # stored with the resolution the real backend sends
        lp.zones[z - 1] = Zone(round(float(top_K), 3), round(float(p), 1),
                               round(float(i), 1), round(float(d), 0),
                               round(float(mout_pct), 2), int(rng))

    def _apply_zone(self, loop: int) -> None:
        """In zone mode: take the gains, manual output and (loop 1) heater
        range from the zone the setpoint falls in. Nothing outside the table."""
        lp = self.loops[loop]
        if lp.mode != 2:
            return
        k = zone_for([z.top_K for z in lp.zones], lp.target)
        if not k:
            return
        zn = lp.zones[k - 1]
        lp.p, lp.i, lp.d, lp.mout = zn.p, zn.i, zn.d, zn.mout_pct
        if loop == 1 and not self.load_fault:
            self.range = int(zn.range)

    # ---- loop 1 heater --------------------------------------------------------------

    def read_heater_range(self) -> int:
        self._advance()
        return self.range

    def set_heater_range(self, rng: int) -> None:
        if not 0 <= int(rng) <= 3:
            raise ValueError(f"RANGE {rng} out of range 0..3")
        self._advance()
        self.range = int(rng)

    def read_heater_output(self) -> float:
        self._advance()
        return round(self.loops[1].output, 1)

    def read_heater_status(self) -> int:
        self._advance()
        return int(self.load_fault)

    # ---- loop 2 -----------------------------------------------------------------------

    def read_loop2_enabled(self) -> bool:
        self._advance()
        return self.loop2_on

    def set_loop2_enabled(self, on: bool) -> None:
        self._advance()
        self.loop2_on = bool(on)

    def read_loop2_output(self) -> float:
        self._advance()
        return round(self.loops[2].output, 1)
