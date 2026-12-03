"""Simulated hardware: a Kepco BOP driving a coil.

It implements BipolarSupplyBackend from `base`, so the brain cannot tell it
apart from the real instrument. The load is a resistor R in series with an
inductor L (a coil), because that is the case the software ramp exists for.

The physics, integrated in small time steps from the wall clock:

    Kirchhoff:        V = I R + L dI/dt

    current mode:     the BOP's own (fast, ~1 ms) loop drives I towards the
                      programmed current. The voltage that takes is
                      I R + L dI/dt -- and it is CLIPPED at +-voltage limit.
                      A current step into a coil therefore does not happen
                      instantly: the supply sits at its compliance and the
                      current slews at (V_lim - I R) / L. That is what the
                      "AT LIMIT" flag in status shows.
    voltage mode:     V is the programmed voltage, and the current follows
                      L dI/dt = V - I R, with time constant L/R. If |I| would
                      pass the current limit, the BOP crosses over and holds
                      the limit instead.
    output off:       the BOP programs 0 V and 0 A (manual B.20); the coil
                      current then decays through R.

Measurements are what the BIT 4886 reports: the average of its last 16
conversions (manual sec. 1.2.1), modelled as a low-pass with time constant
_TAU_MEAS, plus a little Gaussian noise (so an averaged acquisition is visibly
better than one reading). The low-pass matters: the software ramp is a
staircase, and each stair asks the BOP for a brief voltage spike of about
L * dI / tau_bop -- real, but not what the averaged readback shows.
"""

from __future__ import annotations

import math
import random
import time
from dataclasses import replace

from ..config import Sim

_TAU_BOP = 1e-3          # s: bandwidth of the BOP's own regulation loop
_DT_MAX = 2e-4           # s: integration sub-step (stable for dt < tau)
_TAU_MEAS = 0.05         # s: the readback's 16-conversion average, as a low-pass


class SimulatedBOP:
    """Pretends to be a Kepco BOP 20-10 with a BIT 4886 GPIB card."""

    def __init__(self, load: Sim | None = None, clock=time.monotonic,
                 v_rating: float = 20.0, i_rating: float = 10.0, seed=None):
        self.load = load or Sim()
        self._clock = clock
        self._rng = random.Random(seed)
        self._v_rating = v_rating
        self._i_rating = i_rating
        self._open = False
        # The state the unit is FOUND in (cfg.sim.found_*): a real BOP keeps
        # its mode, programmed values and output across our connections, and
        # the brain must adopt whatever is there.
        ld = self.load
        mode = str(getattr(ld, "found_mode", "current")).strip().lower()
        self._mode = mode if mode in ("voltage", "current") else "current"
        self._prog_v = max(-v_rating, min(v_rating, float(getattr(ld, "found_voltage_V", 10.0))))
        self._prog_i = max(-i_rating, min(i_rating, float(getattr(ld, "found_current_A", 0.0))))
        self._output = bool(getattr(ld, "found_output", False))
        # the physical state of the load: if the output was found live, the
        # coil has long settled at its steady state
        self._I = 0.0
        self._V = 0.0
        if self._output:
            R = max(1e-6, float(ld.load_R_ohm))
            if self._mode == "current":
                i = self._prog_i
                v_lim = abs(self._prog_v)
                if abs(i * R) > v_lim:               # compliance holds it lower
                    i = math.copysign(v_lim / R, i)
            else:
                i = self._prog_v / R
                i_lim = abs(self._prog_i)
                if abs(i) > i_lim:                   # crossover to the limit
                    i = math.copysign(i_lim, i)
            self._I, self._V = i, i * R
        self._I_avg = self._I                # what the averaged readback shows
        self._V_avg = self._V
        self._t = self._clock()
        # every write the brain makes, for tests ("start writes nothing")
        self.writes: list[tuple] = []

    # ---- lifecycle -------------------------------------------------------

    def open(self) -> None:
        # Connecting changes nothing, as on the real unit (start-up reads only).
        self._advance()
        self._open = True

    def read_state(self) -> dict:
        self._advance()
        return {"mode": self._mode, "output": self._output,
                "voltage_V": self._prog_v, "current_A": self._prog_i}

    def close(self, output_off: bool = True) -> None:
        self._advance()
        if output_off:                # not on a restart (keep_outputs)
            self._output = False
        self._open = False

    # ---- programming -----------------------------------------------------

    def set_mode(self, mode: str) -> None:
        self._advance()
        if mode not in ("voltage", "current"):
            raise ValueError(f"unknown mode {mode!r}")
        self.writes.append(("set_mode", mode))
        self._mode = mode

    def program_voltage(self, volts: float) -> None:
        self._advance()
        self.writes.append(("program_voltage", float(volts)))
        self._prog_v = max(-self._v_rating, min(self._v_rating, float(volts)))

    def program_current(self, amps: float) -> None:
        self._advance()
        self.writes.append(("program_current", float(amps)))
        self._prog_i = max(-self._i_rating, min(self._i_rating, float(amps)))

    def set_output(self, on: bool) -> None:
        self._advance()
        self.writes.append(("set_output", bool(on)))
        self._output = bool(on)

    # ---- measurement -----------------------------------------------------

    def measure_voltage(self) -> float:
        self._advance()
        return self._V_avg + self._rng.gauss(0.0, self.load.noise_V)

    def measure_current(self) -> float:
        self._advance()
        return self._I_avg + self._rng.gauss(0.0, self.load.noise_A)

    def idn(self) -> str:
        return "KEPCO,BIT 4886 SIMULATED,20,10,0,0,0.0-0.0" if self._open else ""

    # ---- for tests ---------------------------------------------------------

    @property
    def true_current(self) -> float:
        self._advance()
        return self._I

    @property
    def output_on(self) -> bool:
        return self._output

    @property
    def mode(self) -> str:
        return self._mode

    # ---- the physics -------------------------------------------------------

    def _advance(self) -> None:
        """Integrate the RL load from the last call up to now."""
        now = self._clock()
        dt_total = max(0.0, now - self._t)
        self._t = now
        # a long gap (a test sleeping, a debugger) needs no more resolution
        # than ~5 time constants; cap the work so a call never takes long
        R = max(1e-6, float(self.load.load_R_ohm))
        L = max(1e-9, float(self.load.load_L_H))
        dt_total = min(dt_total, max(0.05, 8.0 * L / R))
        while dt_total > 0.0:
            dt = min(_DT_MAX, dt_total)
            dt_total -= dt
            self._step(dt, R, L)

    def _step(self, dt: float, R: float, L: float) -> None:
        I = self._I
        if not self._output:
            # 0 V at the terminals: the coil discharges through R
            V = 0.0
            I_new = I + (V - I * R) / L * dt
        elif self._mode == "current":
            v_lim = abs(self._prog_v)
            # the voltage the BOP would like to apply to pull I to the setpoint
            V_want = I * R + L * (self._prog_i - I) / _TAU_BOP
            V = max(-v_lim, min(v_lim, V_want))
            I_new = I + (V - I * R) / L * dt
        else:
            i_lim = abs(self._prog_i)
            V = self._prog_v
            I_new = I + (V - I * R) / L * dt
            if abs(I_new) > i_lim:
                # crossover: the current limit takes over and holds |I| = i_lim
                I_new = i_lim if I_new > 0 else -i_lim
                V = I_new * R
        self._I = I_new
        self._V = V
        a = dt / _TAU_MEAS
        self._I_avg += (I_new - self._I_avg) * a
        self._V_avg += (V - self._V_avg) * a


class SimulatedAnalogBOP(SimulatedBOP):
    """The same BOP + coil, but programmed through its ANALOG input by an NI
    AO (hardware.driver = "analog"), with every restriction of that path, so
    the service, the GUI and the tests can show them without a DAQ:

      * the mode is the supply's switch (hardware.analog_mode); the other
        mode is refused;
      * the limit is the front panel's (sim: found_voltage_V in current mode,
        the full current rating in voltage mode) -- not programmable, and
        unknown to the brain;
      * no output switch: the output is always live and follows the
        programming input; "off" = 0 V programmed;
      * the AO cannot be read back: read_state() says "known": False;
      * measurements only if a monitor AI channel is configured, else NaN.

    The physics underneath is SimulatedBOP's: the coil, the compliance."""

    limit_programmable = False
    has_output_switch = False

    def __init__(self, load: Sim | None = None, hw=None, clock=time.monotonic,
                 v_rating: float = 20.0, i_rating: float = 10.0, seed=None):
        from ..config import Hardware
        from .. import analog_chain as chain
        super().__init__(load=load, clock=clock, v_rating=v_rating,
                         i_rating=i_rating, seed=seed)
        # a copy, as the real backend keeps (bop_analog.py says why)
        self.hw = replace(hw) if hw is not None else Hardware(driver="analog")
        self._chain = chain
        self.fixed_mode = chain.analog_mode(self.hw)
        ld = self.load
        # what the programming input was LEFT at (found_output: a previous
        # session left it driven; the brain cannot know -- that is the point)
        left = bool(getattr(ld, "found_output", False))
        self._mode = self.fixed_mode
        if self.fixed_mode == "current":
            self._prog_v = abs(float(getattr(ld, "found_voltage_V", 10.0)))   # limit pot
            self._prog_i = float(getattr(ld, "found_current_A", 0.0)) if left else 0.0
        else:
            self._prog_i = i_rating                                           # limit pot
            self._prog_v = float(getattr(ld, "found_voltage_V", 0.0)) if left else 0.0
        self._prog_i = max(-i_rating, min(i_rating, self._prog_i))
        self._prog_v = max(-v_rating, min(v_rating, self._prog_v))
        self._output = True                   # no switch: always live
        R = max(1e-6, float(ld.load_R_ohm))
        if self.fixed_mode == "current":
            i = self._prog_i
            if abs(i * R) > abs(self._prog_v):
                i = math.copysign(abs(self._prog_v) / R, i)
        else:
            i = self._prog_v / R
            if abs(i) > abs(self._prog_i):
                i = math.copysign(abs(self._prog_i), i)
        self._I, self._V = i, i * R
        self._I_avg, self._V_avg = self._I, self._V
        self.ao_V = None                      # what has been written (None: nothing yet)

    def output_envelope(self) -> dict:
        return self._chain.envelope(self.hw)

    def reconfigure(self, hw) -> None:
        """As the real backend: take the live analog settings, write nothing.
        A changed mode = somebody flipped the BOP's switch with the output at
        0, so the sim's supply now regulates the other quantity, with the
        other channel at its front-panel limit."""
        self._advance()
        self.hw = self._chain.adopted(self.hw, hw)
        mode = self._chain.analog_mode(self.hw)
        if mode != self.fixed_mode:
            self.fixed_mode = self._mode = mode
            if mode == "current":
                self._prog_i = 0.0
                self._prog_v = abs(float(getattr(self.load, "found_voltage_V", 10.0)))
            else:
                self._prog_i = self._i_rating
                self._prog_v = 0.0

    @property
    def readback(self) -> dict:
        return self._chain.readback(self.hw)

    def read_state(self) -> dict:
        self._advance()
        main_key, lim_key = (("current_A", "voltage_V") if self.fixed_mode == "current"
                             else ("voltage_V", "current_A"))
        return {"mode": self.fixed_mode, "output": False,
                main_key: 0.0, lim_key: float("nan"), "known": False}

    def close(self, output_off: bool = True) -> None:
        self._advance()
        if output_off:
            self._write(0.0)                  # the 0 V backstop, as the real one
        self._open = False

    def disconnect(self) -> None:
        self._open = False

    def set_mode(self, mode: str) -> None:
        from .bop_analog import _mode_refusal
        if mode != self.fixed_mode:
            raise ValueError(_mode_refusal(self.fixed_mode))

    def program_current(self, amps: float) -> None:
        self._program("current", amps)

    def program_voltage(self, volts: float) -> None:
        self._program("voltage", volts)

    def set_output(self, on: bool) -> None:
        self._advance()
        self.writes.append(("set_output", bool(on)))
        if not on:
            self._write(0.0)

    def measure_current(self) -> float:
        if not self.readback["current"]:
            return float("nan")
        return super().measure_current()

    def measure_voltage(self) -> float:
        if not self.readback["voltage"]:
            return float("nan")
        return super().measure_voltage()

    def idn(self) -> str:
        return (f"Kepco BOP via analog programming SIMULATED ({self.hw.analog_ao_channel})"
                if self._open else "")

    def _program(self, quantity: str, value: float) -> None:
        if quantity != self.fixed_mode:
            raise RuntimeError(f"the {quantity} limit cannot be set through the "
                               f"analog programming input (front-panel limit)")
        volts, _ = self._chain.to_ao_volts(self.hw, value)
        self._write(volts)

    def _write(self, volts: float) -> None:
        """One AO write: volts x gain is what the BOP is programmed to."""
        self._advance()
        self.writes.append(("ao", float(volts)))
        self.ao_V = float(volts)
        out = float(volts) * self._chain.gain(self.hw)
        if self.fixed_mode == "current":
            self._prog_i = max(-self._i_rating, min(self._i_rating, out))
        else:
            self._prog_v = max(-self._v_rating, min(self._v_rating, out))
