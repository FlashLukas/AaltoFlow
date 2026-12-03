"""Simulated Z piezo -- holds the commanded voltage the way a KPZ101 does
(blueprint §3)."""

from __future__ import annotations

#: The KPZ101 keeps its output as a signed 16-bit number: 32767 = full scale.
_DAC_FULL = 2**15 - 1


class SimZ:
    def __init__(self, v0: float = 0.0, v_min: float = 0.0, v_max: float = 75.0,
                 full_scale_v: float | None = None):
        self._vmin = float(v_min)
        self._vmax = float(v_max)
        # The KCube's own "max output voltage" setting (75 / 100 / 150 V), which
        # the 32767 counts span. Not the config envelope -- by default the same
        # number, since cfg v_max defaults to the KPZ101's 75 V.
        self.full_scale_v = float(v_max if full_scale_v is None else full_scale_v)
        # what the box already holds at start, taken as given (tests choose it)
        self._v = float(v0)
        self._open = False

    def _quantise(self, volts: float) -> float:
        """Volts as the KPZ101 holds them: whole DAC counts of full_scale/32767.

        Why (2026-12-03 rounded-echo audit, after the ls331 104.408 K
        night-scan hang): the simulator used to hand back the request
        verbatim, so a scan settle tolerance tighter than one DAC step passed
        every offline test and every simulated scan, and would only have hung
        on the real KCube. pylablib converts with int(), i.e. TRUNCATES toward
        zero (the fake controller in tests/test_deep_clean.py copies that
        arithmetic). # VERIFY on the KCube: truncate vs round, and whether the
        read-back is the DAC value or a measured output.
        """
        fs = self.full_scale_v
        if not fs > 0:
            return volts
        d = max(-_DAC_FULL - 1, min(int(volts / fs * _DAC_FULL), _DAC_FULL))
        return d / _DAC_FULL * fs

    def open(self) -> None:
        self._open = True

    def close(self) -> None:
        self._open = False

    def idn(self) -> str:
        return "SimZ (simulated KCube piezo)"

    def set_voltage(self, volts: float) -> None:
        self._v = self._quantise(float(volts))

    def read_voltage(self) -> float:
        return self._v

    def range(self) -> tuple:
        return (self._vmin, self._vmax)
