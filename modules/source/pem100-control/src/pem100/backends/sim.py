"""Simulated hardware: a fake PEM-100 controller.

It implements the PEMController interface from `base`, so the brain cannot
tell it apart from the real controller. Two things make it realistic enough to
be worth testing against:

  * it QUANTISES like the real box: the wavelength is stored in whole 0.1 nm,
    the retardation in whole thousandths of a wave, so a read-back of 632.85 nm
    comes back as 632.8 or 632.9 -- the brain's echo check has to cope;
  * every exchange SLEEPS `delay_s` (default 80 ms, a 2400-baud exchange), so
    the worker thread's "never poll while a set is in flight" ordering and a
    scan's wait for `busy` are exercised with real timing.

`fail_reads` / `fail_writes` (counters) make the next N reads / writes raise
TimeoutError, the way a disconnected cable would, so tests can check the loud
`hw_error` path without hardware. `startup` is the state the simulated box is
ALREADY in when we connect; open() changes none of it (adopt-on-start).
"""

from __future__ import annotations

import threading
import time

from ..config import Sim


class SimulatedPEM100:
    """Pretends to be a Hinds Instruments PEM-100 controller."""

    def __init__(self, startup: Sim | None = None):
        s = startup or Sim()
        self._tenths = int(round(float(s.wavelength_nm) * 10))     # 0.1 nm units
        self._milli = int(round(float(s.retardation_waves) * 1000))  # 0.001 wave units
        self._inhibit = bool(s.inhibited)
        self.delay_s = float(s.delay_s)
        self._open = False
        self.fail_reads = 0
        self.fail_writes = 0
        # every exchange, in order -- tests read it to check that nothing was
        # written at start and that no poll interleaved with a set
        self.log: list[str] = []
        self._lock = threading.Lock()   # one "serial line": exchanges never overlap

    # ---- lifecycle -------------------------------------------------------

    def open(self) -> None:
        # Connecting is not a command: the settings stay as they are.
        self._open = True

    def close(self) -> None:
        self._open = False

    def idn(self) -> str:
        return "Hinds PEM-100 (SIMULATED)" if self._open else ""

    # ---- one simulated exchange -------------------------------------------

    def _exchange(self, what: str, write: bool):
        with self._lock:
            if not self._open:
                raise RuntimeError("simulated PEM-100 is not open")
            time.sleep(self.delay_s)
            if write and self.fail_writes > 0:
                self.fail_writes -= 1
                raise TimeoutError(f"no reply to {what} (simulated)")
            if not write and self.fail_reads > 0:
                self.fail_reads -= 1
                raise TimeoutError(f"no reply to {what} (simulated)")
            self.log.append(what)

    # ---- wavelength ------------------------------------------------------
    def set_wavelength_nm(self, nm: float) -> None:
        self._exchange(f"W:{int(round(nm * 10)):06d}", write=True)
        self._tenths = int(round(float(nm) * 10))

    def read_wavelength_nm(self) -> float:
        self._exchange("W", write=False)
        return self._tenths / 10.0

    # ---- retardation -----------------------------------------------------
    def set_retardation_waves(self, waves: float) -> None:
        self._exchange(f"R:{int(round(waves * 1000)):04d}", write=True)
        self._milli = int(round(float(waves) * 1000))

    def read_retardation_waves(self) -> float:
        self._exchange("R", write=False)
        return self._milli / 1000.0

    # ---- inhibit ---------------------------------------------------------
    def set_inhibit(self, inhibited: bool) -> None:
        self._exchange(f"I:{1 if inhibited else 0}", write=True)
        self._inhibit = bool(inhibited)

    def read_inhibit(self) -> bool | None:
        self._exchange("I", write=False)
        return self._inhibit
