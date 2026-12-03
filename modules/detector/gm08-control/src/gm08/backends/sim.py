"""A simulated Hirst GM08 with a transverse Hall probe, so everything runs
with nothing plugged in.

It answers exactly what the real meter answers -- a raw signed count, a range
byte, a units byte, a mode byte, a probe code -- and the brain decodes them
with the same functions (backends/base.py) as for the real one. So the
simulator also exercises the conversion.

  * The probe sits in a field `field_mT` (default 1.0 mT, what the real
    meter read on the MO rig with the magnet off) with a slow 0.2 % drift and
    Gaussian noise `noise_mT`.
  * The count is the field in units of one count on the present range (the
    driver's tables give 1 mT / 0.1 mT / 0.01 mT / 1 uT per count on ranges
    0..3 in tesla). On AUTO range the simulator picks the finest range whose
    count stays within FULL_SCALE_COUNTS; on a fixed range a larger field pins
    the count at +-32767 (what the brain flags as overload).
  * Its settings (units, mode, range, probe) are attributes a test can set
    "at the front panel" between readings: the module must follow them, it
    never sets them.
  * realtime=True makes a reading take READING_S, as long as on the real
    meter (8 low-speed USB round trips, ~0.27 s measured 2026-12-03).
"""

from __future__ import annotations

import math
import random
import time

from .base import RAW_OVER, convert, from_units_to_mT_factor

#: Assumed largest count before the next range up (sim only; the real meter's
#: limit is not in the driver source). # VERIFY on the meter if it matters.
FULL_SCALE_COUNTS = 3000
#: one reading on the real meter, seconds (measured 2026-12-03)
READING_S = 0.27


class SimulatedGM08:
    def __init__(self, field_mT: float = 1.0, noise_mT: float = 0.02,
                 units: int = 0, mode: int = 0, probe_code: int = ord("T"),
                 auto_range: bool = False, range_index: int = 1,
                 realtime: bool = False, seed: int | None = None,
                 clock=time.monotonic):
        self.field_mT = float(field_mT)
        self.noise_mT = float(noise_mT)
        self.units = int(units)
        self.mode = int(mode)
        self.probe_code = int(probe_code)
        self.auto_range = bool(auto_range)
        self.range_index = int(range_index)
        self.realtime = bool(realtime)
        self.present = True              # False = unplugged: every query fails
        self._rng = random.Random(seed)
        self._clock = clock
        self._t0 = clock()
        self._open = False
        self.queries = 0                 # how many queries were answered

    # ---- lifecycle -------------------------------------------------------------
    def open(self) -> None:
        # the simulator claims nothing (hwlock is for real addresses only)
        self._check()
        self._open = True

    def close(self) -> None:
        self._open = False

    def idn(self) -> str:
        return "Hirst GM08 (simulated)"

    # ---- queries ---------------------------------------------------------------
    def read_probe(self) -> int:
        self._check()
        return self.probe_code

    def read_mode(self) -> int:
        self._check()
        return self.mode

    def read_reading(self) -> tuple[int, int, int]:
        self._check()
        if self.realtime:
            time.sleep(READING_S)
        t = self._clock() - self._t0
        b = self.field_mT * (1.0 + 0.002 * math.sin(2 * math.pi * t / 60.0))
        b += self._rng.gauss(0.0, self.noise_mT)
        rng = self._pick_range(b) if self.auto_range else self.range_index
        per_count = self._mT_per_count(rng)
        count = b / per_count
        if abs(count) > RAW_OVER[0]:
            raw = RAW_OVER[0] if count > 0 else RAW_OVER[1]
        else:
            raw = int(round(count))
        range_byte = rng | (0x04 if self.auto_range else 0)
        return raw, range_byte, self.units & 0x03

    # ---- the one setting ----------------------------------------------------------
    def set_range(self, rng: int) -> None:
        """Like the meter: 0..3 = that range, fixed; 4 = auto."""
        self._check()
        r = int(rng)
        if r not in (0, 1, 2, 3, 4):
            raise ValueError(f"range {rng!r}: 0..3 or 4 (auto)")
        self.auto_range = r == 4
        if r != 4:
            self.range_index = r
        self.range_sets = getattr(self, "range_sets", 0) + 1

    # ---- internals -------------------------------------------------------------
    def _check(self) -> None:
        if not self.present:
            raise OSError("simulated GM08 unplugged")
        self.queries += 1

    def _mT_per_count(self, rng: int) -> float:
        offset = 1 if self.probe_code in (0x6C54, 0x6C41) else (
            5 if self.probe_code in (0x6654, 0x6641) else 0)
        one = convert(1, rng, self.units, offset)
        return abs(one * from_units_to_mT_factor(self.units))

    def _pick_range(self, b_mT: float) -> int:
        """Finest range (highest index) whose count stays within full scale."""
        for rng in (3, 2, 1, 0):
            if abs(b_mT / self._mT_per_count(rng)) <= FULL_SCALE_COUNTS:
                return rng
        return 0
