"""A simulated Signaloc 2100 behind a photoelastic modulator (PEM).

What it models, so the brain can be tested without the instrument:

  * THE PEM SIGNAL. A detector behind a PEM sees a DC level plus components at
    the PEM frequency (1f, ~50 kHz) and at twice it (2f). Each has its own
    amplitude (V RMS) and phase. The reference input carries the PEM
    frequency; `ref_present = False` takes it away (the counter then reads 0
    and the brain must report "no reference", not 0 Hz).
  * THE DEMODULATOR. Selecting 1f or 2f picks which component is detected.
    The detected phasor is A * gain * exp(i (theta_signal - phase)), where
    `phase` is the instrument's phase register (tables.phase_angle_deg), so
    shifting the phase rotates X and Y exactly as the brain assumes (and the
    autophase test can check Y -> 0, X > 0).
  * THE OUTPUT FILTER. `order` identical RC stages with the selected time
    constant, integrated EXACTLY between reads for a piecewise-constant
    input, so after a step the output lags like the real thing and `acquire`'s
    settle wait can be tested against it (in fake time, too: pass a clock).
  * NOISE. White input noise (V/sqrt(Hz)), shown through the filter's noise
    bandwidth: a longer time constant visibly quietens the reading.
  * OVERLOAD. When the amplified signal exceeds what the 20-bit converter can
    report (2.5 V peak), the reply's marker becomes "!" and the values clip.
  * QUANTISATION. Every value goes through the same integer formats as the
    serial reply (tables.count_from_* / *_from_count).
  * CALIBRATE. For hardware.calibrate_s after "m" the simulated instrument
    does not answer: a read then raises TimeoutError, as a busy serial
    instrument would leave the brain waiting. The brain must not query then.
"""

from __future__ import annotations

import cmath
import math
import random
import time

from .. import filters, tables


class SimulatedSignaloc:
    simulated = True

    def __init__(self, clock=time.monotonic, seed: int | None = None, order: int = 2,
                 calibrate_s: float = 0.5):
        self._clock = clock
        self._rng = random.Random(seed)
        self.order = max(1, int(order))
        self.calibrate_s = float(calibrate_s)

        # the experiment
        self.pem_hz = 50_000.0
        self.ref_present = True
        self.amp_1f_V = 0.020           # V RMS at the input
        self.theta_1f_deg = 35.0
        self.amp_2f_V = 0.030
        self.theta_2f_deg = -120.0
        self.dc_V = 1.20
        self.noise_V_rtHz = 20e-6       # input-referred white noise

        # the front panel (what the instrument is set to)
        self.gain = 0                   # index into tables.GAIN_LABELS
        self.tc = 4                     # 64 ms
        self.ref = 0                    # 1f
        self.pxcal = 2048
        self.px = 2048                  # phase angle 0

        self.is_open = False
        self.log: list[str] = []        # every command, for tests
        self._busy_until = -1.0
        self._t = None                  # time of the last filter update
        self._stages = [0j] * self.order

    # ---- test / sim knobs -----------------------------------------------------------

    def set_signal(self, amp_V: float, theta_deg: float | None = None,
                   harmonic: int = 1) -> None:
        """Step the 1f (harmonic=1) or 2f component of the input."""
        self._advance()
        if harmonic == 2:
            self.amp_2f_V = float(amp_V)
            if theta_deg is not None:
                self.theta_2f_deg = float(theta_deg)
        else:
            self.amp_1f_V = float(amp_V)
            if theta_deg is not None:
                self.theta_1f_deg = float(theta_deg)

    def set_phase_deg(self, deg: float) -> None:
        """Put the phase register at `deg` (the "front panel" before start)."""
        self._advance()
        self.px = (self.pxcal - int(round(tables.wrap_deg(deg) / tables.DEG_PER_STEP))) \
            % tables.PHASE_STEPS

    # ---- the backend interface ------------------------------------------------------

    def open(self) -> None:
        self.is_open = True
        self.log.append("<")
        self._t = self._clock()
        # start settled: a lock-in that has been sitting there is not mid-step
        self._stages = [self._target()] * self.order

    def close(self) -> None:
        self.is_open = False

    def idn(self) -> str:
        return "Hinds Signaloc 2100 (simulated)"

    def read_values(self) -> dict:
        self._check()
        self.log.append("?")
        self._advance()
        tau = tables.TC_SECONDS[self.tc]
        g = tables.GAIN_FACTORS[self.gain]
        sigma = self.noise_V_rtHz * g * math.sqrt(filters.enbw_Hz(tau, self.order))
        z = self._stages[-1] + complex(self._rng.gauss(0, sigma), self._rng.gauss(0, sigma))
        overload = abs(self._target()) > tables.XY_MAX_V or abs(z.real) > tables.XY_MAX_V \
            or abs(z.imag) > tables.XY_MAX_V
        count = tables.count_from_freq(self.pem_hz) if self.ref_present else 0
        return {"freq_Hz": tables.freq_from_count(count),
                "x": tables.xy_from_count(tables.count_from_xy(z.real)),
                "y": tables.xy_from_count(tables.count_from_xy(z.imag)),
                "dc": tables.dc_from_count(tables.count_from_dc(self.dc_V)),
                "overload": bool(overload)}

    def set_gain(self, i: int) -> None:
        self._set("gain", i, tables.GAIN_CMDS)

    def set_time_constant(self, i: int) -> None:
        self._set("tc", i, tables.TC_CMDS)

    def set_reference(self, i: int) -> None:
        self._set("ref", i, tables.REF_CMDS)

    def calibrate(self) -> None:
        self._check()
        self.log.append("m")
        self._busy_until = self._clock() + self.calibrate_s

    def read_phase(self) -> float:
        self._check()
        self.log.append("T")
        self.log.append("o")
        return tables.phase_angle_deg(self.px, self.pxcal)

    def shift_phase(self, steps: int) -> None:
        self._check()
        self._advance()
        n = int(steps) % tables.PHASE_STEPS
        self.log.append(f"R{n}")
        self.px = (self.px + n) % tables.PHASE_STEPS

    # ---- internals ------------------------------------------------------------------

    def _check(self) -> None:
        if not self.is_open:
            raise RuntimeError("simulated Signaloc is not open")
        if self._clock() < self._busy_until:
            raise TimeoutError("no reply (the Signaloc is calibrating)")

    def _set(self, attr: str, i: int, cmds) -> None:
        self._check()
        i = int(i)
        if not 0 <= i < len(cmds):
            raise ValueError(f"index {i} out of range")
        self._advance()
        self.log.append(cmds[i])
        setattr(self, attr, i)

    def _target(self) -> complex:
        """The demodulator output the filter is heading for, in V RMS."""
        if not self.ref_present:
            return 0j
        amp, th = ((self.amp_1f_V, self.theta_1f_deg) if self.ref == 0
                   else (self.amp_2f_V, self.theta_2f_deg))
        phase = tables.phase_angle_deg(self.px, self.pxcal)
        g = tables.GAIN_FACTORS[self.gain]
        return amp * g * cmath.exp(1j * math.radians(th - phase))

    def _advance(self) -> None:
        """Integrate the filter from the last update to now, with the input
        held at its present value (exact per stage on small sub-steps)."""
        now = self._clock()
        if self._t is None:
            self._t = now
            return
        dt = now - self._t
        self._t = now
        if dt <= 0:
            return
        u = self._target()
        tau = tables.TC_SECONDS[self.tc]
        if dt > 60.0 * tau * self.order:          # long since settled
            self._stages = [u] * self.order
            return
        n = max(1, min(5000, int(math.ceil(dt / (tau / 20.0)))))
        h = dt / n
        a = math.exp(-h / tau)
        st = list(self._stages)
        for _ in range(n):
            inp = u
            for k in range(self.order):
                st[k] = inp + (st[k] - inp) * a
                inp = st[k]
        self._stages = st
