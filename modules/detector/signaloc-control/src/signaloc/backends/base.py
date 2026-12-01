"""The hardware interface -- what the brain may assume about a Signaloc 2100.

A `typing.Protocol`: any object with these methods counts, whether it is the
real instrument on a serial port or the simulator. The brain depends only on
this, so swapping one for the other changes nothing above this file.

The methods mirror the instrument's single-character commands one to one, and
the integer arguments ARE the indices the instrument understands (gain 0..5,
time constant 0..7, reference 0..1 -- tables.py turns "64 ms" into 4).

Rules the brain relies on:
  * setters apply immediately and do not validate ranges beyond the index --
    choosing the index is the brain's job.
  * there is NO query for gain, time constant or reference: the brain keeps
    what it last set and shows "unknown" before that.
  * `read_values` is the only call made at the polling rate.
  * a malformed or missing reply raises (ValueError / TimeoutError) after the
    backend has thrown away whatever else was waiting on the line, so the next
    command starts clean ("flush and resync").
  * the brain serialises ALL calls under one lock (one serial port is not
    thread-safe), so a backend needs no locking of its own.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class SignalocBackend(Protocol):
    """A Hinds Instruments Signaloc 2100 lock-in amplifier."""

    def open(self) -> None:
        """Connect. Must NOT change any measurement setting (adopt on start).
        Allowed: claiming the port, "<" (poll mode -- the instrument then only
        answers when asked), emptying the input buffer. NOT allowed: "m"
        (calibrate) -- the old program sent it on every connect; here it is an
        explicit action."""

    def close(self) -> None:
        """Disconnect. Safe to call on shutdown or after a crash."""

    def idn(self) -> str:
        """A name for the log ('' if unknown). The Signaloc has no *IDN?."""

    def read_values(self) -> dict:
        """'?': {"freq_Hz": Hz or NaN (no reference), "x": V, "y": V,
        "dc": V, "overload": bool}."""

    def set_gain(self, i: int) -> None:
        """AC gain index 0..5 ("I".."N")."""

    def set_time_constant(self, i: int) -> None:
        """Time constant index 0..7 ("U".."Z","O","P")."""

    def set_reference(self, i: int) -> None:
        """0 = 1f ("k"), 1 = 2f ("l")."""

    def calibrate(self) -> None:
        """Send "m" and return at once. The instrument is busy for about
        hardware.calibrate_s afterwards; the brain waits that out without
        querying."""

    def read_phase(self) -> float:
        """'T' and 'o': the phase angle in degrees, (-180, +180]."""

    def shift_phase(self, steps: int) -> None:
        """'R' + 2 bytes: make the phase angle smaller by `steps` (0..4095,
        modulo one turn of 4096 steps)."""
