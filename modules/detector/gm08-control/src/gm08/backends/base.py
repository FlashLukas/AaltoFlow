"""The hardware interface, and how a GM08 reply becomes a field in mT.

typing.Protocol is Python's "structural interface": any object with these
methods counts as a Gm08Backend, whether it is the real Hirst GM08 (USB HID)
or the simulator. The Gaussmeter brain depends ONLY on this, so swapping the
hardware for the simulator changes nothing above this line.

The backend hands up the meter's RAW answers (a signed count, a range byte, a
units byte, a mode byte, a probe code). Turning them into a field is done
HERE, in plain functions, so the real backend and the simulator decode the
same way and the tests can check the arithmetic without a meter.

Where the numbers come from: the GPL driver for Hirst's GM05/GM08 meters
(sourceforge.net/projects/gm05, lib/gm0.c gm0_convertvalue, lib/gm0.h). The
meter itself was read on the MO spectrometer PC on 2026-12-03: raw count 10,
range 1, units 0 (tesla), mode 0 (DC), probe 'T' -> 1 mT by the formula
below. # VERIFY: that this matches the meter's own display.
"""

from __future__ import annotations

import math
from typing import Protocol, runtime_checkable

#: The meter's measurement modes, indexed by the mode byte (gm0.h GM_DC ...).
#: Only "dc" is a static field; the AC modes report an AC amplitude and the
#: peak / hold modes a latched value, so the brain says which one it is.
MODES = ("dc", "dc_peak", "ac", "ac_max", "ac_peak", "hold")
MODE_WORDS = {
    "dc": "DC field",
    "dc_peak": "DC peak field",
    "ac": "AC field",
    "ac_max": "AC max field",
    "ac_peak": "AC peak field",
    "hold": "held reading",
}

#: The display units, indexed by the units byte & 3 (gm0.h GM_UNITS_*).
UNITS = ("T", "G", "A/m", "Oe")

#: Probe codes (reply to command 41 + 256 x the following byte) -> the column
#: offset the driver adds to the range, and a description. From gm0.c
#: connectthread and its comments. # VERIFY the ones not seen on our meter.
PROBES = {
    ord("T"): (0, "Hall transverse"),
    ord("A"): (0, "Hall axial"),
    ord("S"): (0, "probe 'S'"),
    0x6C54: (1, "low-field Hall transverse"),       # 'l','T'
    0x6C41: (1, "low-field Hall axial"),            # 'l','A'
    0x6654: (5, "fluxgate transverse"),             # 'f','T'
    0x6641: (5, "fluxgate axial"),                  # 'f','A'
}

#: gm0.c gm0_convertvalue: where the decimal point sits, per units and column,
#: and the divisor for each decimal-point position.
DP_POSITION = (
    (4, 2, 3, 4, 2, 3, 4, 2, 3),    # tesla
    (3, 4, 2, 3, 4, 2, 3, 4, 2),    # gauss
    (1, 2, 3, 4, 2, 3, 4, 2, 3),    # A/m
    (3, 4, 2, 3, 4, 2, 3, 4, 2),    # oersted
)
DIVISOR = (1, 1, 10, 100, 1000)
#: ... and the factor from the displayed number to the unit itself
UNITS_RANGE_CONVERSION = (
    (1.0, 1e3, 1e3, 1e3, 1e6, 1e6, 1e6, 1e9, 1e9),          # tesla
    (1e-3, 1e-3, 1.0, 1.0, 1.0, 1e3, 1e3, 1e3, 1e6),        # gauss
    (1e-3, 1e-3, 1e-3, 1e-3, 1.0, 1.0, 1.0, 1e3, 1e3),      # A/m
    (1e-3, 1e-3, 1.0, 1.0, 1.0, 1e3, 1e3, 1e3, 1e6),        # oersted
)
#: the driver's extra factor for A/m over USB (gm0_convertvalue)
A_PER_M_FACTOR = 0.7957747

#: mu0 in mT per (A/m): B = mu0 H in the air gap a Hall probe sits in
_MU0_mT_per_A_per_m = 4e-4 * math.pi

#: The extreme counts of a signed 16-bit reading. The meter's way of saying
#: "over range" is not documented in the driver; a reading pinned at either
#: end is treated as one. # VERIFY with the probe in a field above the range.
RAW_OVER = (32767, -32768)

FLAG_OK = ""
FLAG_OVERLOAD = "overload"


def probe_offset(code: int) -> int:
    """The column offset the driver adds for this probe (0 for unknown codes,
    as the driver does)."""
    return PROBES.get(int(code), (0, ""))[0]


def probe_name(code: int) -> str:
    """'Hall transverse', or "probe code 0x1234" for an unknown one."""
    code = int(code)
    if code in PROBES:
        return PROBES[code][1]
    return f"unknown probe (code 0x{code:04X})"


def probe_letters(code: int) -> str:
    """The probe code as the letters it is made of: 'T', 'lT', 'fA'."""
    code = int(code)
    lo, hi = code & 0xFF, (code >> 8) & 0xFF
    out = "".join(chr(c) for c in (hi, lo) if 32 <= c < 127)
    return out or f"0x{code:04X}"


def range_index(range_byte: int) -> int:
    """The range number 0..3 (the driver masks with 3 before converting)."""
    return int(range_byte) & 0x03


#: set_range(RANGE_AUTO) = auto-ranging (gm0.h GM_RANGE_AUTO)
RANGE_AUTO = 4


def is_auto_range(range_byte: int) -> bool:
    """The meter is auto-ranging. gm0.h names 4 as GM_RANGE_AUTO; a reply
    with bit 2 set is "auto, currently on range (byte & 3)" -- verified on
    the meter, 2026-12-03 (set auto, read 4..7 back)."""
    return bool(int(range_byte) & 0x04)


def units_name(units_byte: int) -> str:
    return UNITS[int(units_byte) & 0x03]


def mode_name(mode_byte: int) -> str:
    """'dc', 'ac', ...; the driver forces an out-of-range byte to 0 (DC)."""
    m = int(mode_byte)
    return MODES[m] if 0 <= m < len(MODES) else MODES[0]


def convert(raw: int, range_byte: int, units_byte: int, offset: int) -> float:
    """gm0_convertvalue (USB branch): the raw count -> the number in the
    meter's display unit (tesla, gauss, A/m or oersted)."""
    units = int(units_byte) & 0x03
    col = range_index(range_byte) + int(offset)
    col = max(0, min(col, len(UNITS_RANGE_CONVERSION[0]) - 1))
    value = float(raw) / DIVISOR[DP_POSITION[units][col]]
    value /= UNITS_RANGE_CONVERSION[units][col]
    if units == 2:
        value *= A_PER_M_FACTOR
    return value


def to_mT(value: float, unit: str) -> float:
    """A value in the meter's display unit -> mT. Oersted and A/m are H, not
    B; in the air gap a Hall probe sits in B = mu0 H, so 1 Oe reads as 1 G =
    0.1 mT and 1 A/m as 4 pi 1e-4 mT."""
    if unit == "T":
        return value * 1e3
    if unit in ("G", "Oe"):
        return value * 0.1
    if unit == "A/m":
        return value * _MU0_mT_per_A_per_m
    raise ValueError(f"unknown field unit {unit!r}")


def from_units_to_mT_factor(units_byte: int) -> float:
    """mT per one display unit for this units byte (1000 for tesla)."""
    return to_mT(1.0, units_name(units_byte))


#: Counts one range spans: with the transverse Hall probe the four ranges
#: are 3 T, 300 mT, 30 mT and 3 mT full scale (Lukas, 2026-12-03, from the
#: meter) at 1 mT .. 1 uT per count -- 3000 counts each. Not in the driver
#: source; the full scale of a range is taken as this times one count, so it
#: follows the probe and units the way the resolution does.
FULL_SCALE_COUNTS = 3000


def decode(raw: int, range_byte: int, units_byte: int, probe_code: int) -> dict:
    """Everything a reading means, in one dict:
    value (display unit), unit, field_mT, resolution_mT (one count, i.e.
    what the last digit is worth on this range), full_scale_mT (the largest
    field this range measures), range, auto_range, flag."""
    off = probe_offset(probe_code)
    unit = units_name(units_byte)
    value = convert(raw, range_byte, units_byte, off)
    one = convert(1, range_byte, units_byte, off)
    return {
        "raw": int(raw),
        "value": value,
        "unit": unit,
        "field_mT": to_mT(value, unit),
        "resolution_mT": abs(to_mT(one, unit)),
        "full_scale_mT": FULL_SCALE_COUNTS * abs(to_mT(one, unit)),
        "range": range_index(range_byte),
        "auto_range": is_auto_range(range_byte),
        "flag": FLAG_OVERLOAD if int(raw) in RAW_OVER else FLAG_OK,
    }


@runtime_checkable
class Gm08Backend(Protocol):
    """A Hirst GM08 gaussmeter. Every method only ASKS the meter, except
    set_range: the one setting this module changes (Lukas, 2026-12-03). It
    sends nothing else that changes a setting (units, mode, null, sample
    interval, clock, EEPROM)."""

    def open(self) -> None:
        """Connect (and claim the device in hwlock). Changes nothing on the meter."""

    def close(self) -> None:
        """Disconnect. Safe to call more than once and on a crash."""

    def idn(self) -> str:
        """One line naming the instrument, '' if unknown."""

    def read_probe(self) -> int:
        """The probe code (low byte + 256 x high byte): ord('T') for a
        transverse Hall probe."""

    def read_mode(self) -> int:
        """The mode byte (0 = DC, see MODES)."""

    def read_reading(self) -> tuple[int, int, int]:
        """One reading: (raw signed count, range byte, units byte)."""

    def set_range(self, rng: int) -> None:
        """Put the meter on range 0..3 (0 = coarsest) or RANGE_AUTO (4)."""
