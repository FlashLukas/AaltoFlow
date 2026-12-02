"""The hardware interface -- what the rest of the code is allowed to assume.

typing.Protocol is Python's "structural interface": any object that has these
methods counts as a PEMController, whether it is the real PEM-100 on a COM
port or the simulator. The brain (modulator.py) depends ONLY on this
interface, so swapping the real controller for the simulator changes nothing
above this line.

Units at this layer are already the physical ones (nm, waves). Turning them
into the controller's integer fields (0.1 nm, thousandths of a wave) is the
real backend's business; checking them against the configured limits is the
brain's. Every call is BLOCKING and slow on the real controller (2400 baud:
~0.1 s per exchange), so only the brain's worker thread calls them.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class PEMController(Protocol):
    """A photoelastic-modulator controller (Hinds Instruments PEM-100)."""

    def open(self) -> None:
        """Connect. Must NOT change the controller's state: the brain adopts
        what it finds (Lukas's adopt-on-start rule)."""

    def close(self) -> None:
        """Disconnect. Changes nothing on the controller (a modulating PEM is
        harmless, and the next start adopts it as it is)."""

    def idn(self) -> str:
        """A one-line description of what we are connected to."""

    # ---- wavelength ------------------------------------------------------
    def set_wavelength_nm(self, nm: float) -> None:
        """Tell the controller the optical wavelength the retardation refers to."""

    def read_wavelength_nm(self) -> float:
        """The wavelength setting the controller holds, in nm (0.1 nm steps)."""

    # ---- retardation -----------------------------------------------------
    def set_retardation_waves(self, waves: float) -> None:
        """Peak retardation amplitude, in waves (0.25 = quarter wave)."""

    def read_retardation_waves(self) -> float:
        """The retardation setting the controller holds, in waves (0.001 steps)."""

    # ---- inhibit ---------------------------------------------------------
    def set_inhibit(self, inhibited: bool) -> None:
        """True = modulation stopped (inhibited), False = normal operation."""

    def read_inhibit(self) -> bool | None:
        """The inhibit state, or None when this controller cannot report it
        (then the brain shows the last state it commanded)."""
