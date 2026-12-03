"""Simulated hardware: a fake SMB100A.

It implements the RFSource interface from `base`, so the Generator cannot tell
it apart from the real instrument. The point is to develop and test everything
-- limits, the service, the client, the console -- with nothing plugged in.

The "physics" is deliberately trivial: a signal generator just remembers what
you told it. `startup` is the state the simulated box is ALREADY in when we
connect (as a real generator keeps its settings, RF included, across our
restarts); open() changes none of it, so the Generator's adopt-on-start is
exercised for real. `read_*` returns the last commanded value ON THE
INSTRUMENT'S GRID, like querying the real box right after a set: 0.01 dB,
0.1 deg, 0.01 Hz (# VERIFY on the unit). The grid matters: a sim that kept
every float exactly could not show that a scan waiting for an exact echo of
-8.3333 dBm hangs on the real box (the rounded-echo audit, 2026-12-03).
"""

from __future__ import annotations

from ..config import Signal


class SimulatedSMB100A:
    """Pretends to be an R&S SMB100A RF signal generator."""

    def __init__(self, startup: Signal | None = None):
        s = startup or Signal()
        # remembered instrument state
        self._freq = float(s.frequency_Hz)
        self._power = float(s.power_dBm)
        self._phase = float(s.phase_deg)
        self._output = bool(s.rf_on)  # whatever the box is doing already
        self._open = False

    def open(self) -> None:
        # Connecting is not a command: the RF output and the signal stay as
        # they are (adopt-on-start rule).
        self._open = True

    def close(self, rf_off: bool = True) -> None:
        if rf_off:
            self._output = False      # RF off on the way out (not on a restart)
        self._open = False

    # ---- RF output on/off ------------------------------------------------
    def set_output(self, on: bool) -> None:
        self._output = bool(on)

    def read_output(self) -> bool:
        return self._output

    # ---- level -----------------------------------------------------------
    def set_power(self, dBm: float, settle: bool = True) -> None:
        self._power = round(float(dBm), 2)         # 0.01 dB grid  # VERIFY

    def read_power(self) -> float:
        return self._power

    # ---- frequency -------------------------------------------------------
    def set_frequency(self, hz: float, settle: bool = True) -> None:
        self._freq = round(float(hz), 2)           # 0.01 Hz grid  # VERIFY

    def read_frequency(self) -> float:
        return self._freq

    # ---- phase -----------------------------------------------------------
    def set_phase(self, deg: float, settle: bool = True) -> None:
        self._phase = round(float(deg), 1)         # 0.1 deg grid  # VERIFY

    def read_phase(self) -> float:
        return self._phase

    # ---- identity --------------------------------------------------------
    def idn(self) -> str:
        return "Rohde&Schwarz,SMB100A,SIMULATED,0.0" if self._open else ""
