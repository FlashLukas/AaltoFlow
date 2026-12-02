"""The Signaloc 2100's discrete settings and its number formats. Pure data and
pure arithmetic, no hardware.

WHERE THIS COMES FROM. We have NO manual for the Hinds Instruments Signaloc
2100. Everything here is read out of the lab's old Python driver
(HINDSLOCKINcontrol.py) and the combo-box texts of its Qt form
(Lockin_hinds.ui). So the command letters and number formats are what that
driver sent and parsed -- and what it got wrong is fixed here (see the
"old bugs" notes below). Every fact no manual confirms is marked VERIFY.

One table per setting, the INDEX is what the instrument understands:

    gain            index 0..5  -> one letter "I".."N"
    time constant   index 0..7  -> one letter "U","V","W","X","Y","Z","O","P"
    reference       index 0..1  -> "k" (1f) / "l" (2f)

The labels are the old GUI's texts with the "AC " / "TC " prefixes dropped
("AC 3 dB" -> "3 dB", "TC 18ms" -> "18 ms").

The number formats (the "?" reply ">f,x,y,dc\\r"):

    frequency  = 294 912 000 / f      Hz        (f = 0: NO reference -- NaN)
    X, Y       = (5 n / 2^20 - 2.5) / sqrt(2)   V   (a 20-bit ADC over +-2.5 V
                                                     peak, reported as RMS)
    DC         = 20 n / 2^20 - 10     V         (20-bit over +-10 V)

The reference phase: 4096 steps per turn. "T" reports the current phase
register (px), "o" the calibration register (pxcal); the phase angle is their
difference, wrapped into one turn. "R" + 2 bytes (big endian) SHIFTS the
phase by that many steps (0..4095, i.e. modulo one turn).
"""

from __future__ import annotations

import math

# ---- the enumerations: the index IS what the instrument is sent -------------------

#: AC gain of the input stage. The old GUI's texts, "AC 0 dB" .. "AC 15 dB".
GAIN_LABELS: tuple[str, ...] = ("0 dB", "3 dB", "6 dB", "9 dB", "12 dB", "15 dB")
GAIN_CMDS: tuple[str, ...] = ("I", "J", "K", "L", "M", "N")
#: dB -> linear voltage factor, used by the SIMULATOR only (how much the gain
#: amplifies the AC input).  # VERIFY that "dB" is 20 log10 of a voltage gain
GAIN_FACTORS: tuple[float, ...] = tuple(10.0 ** (int(g.split()[0]) / 20.0)
                                        for g in GAIN_LABELS)

#: The output filter's time constant. The old GUI's texts, "TC 2ms" .. "TC 516ms".
#: VERIFY on the unit: that these numbers ARE the filter time constant tau
#: (not, say, a 10-90 % rise time or an averaging window). The steps are odd
#: (2, 10, 18, 32, 64, 132, 260, 516 ms) -- roughly doubling from 32 ms on,
#: which is what a digital filter with a power-of-two length would give. The
#: settle time of `acquire` is computed from them, so if they are a rise time
#: instead, acquire waits ~2x longer than needed (safe), and if they are
#: something shorter, it waits too little (not safe) -- see the open questions.
TC_LABELS: tuple[str, ...] = ("2 ms", "10 ms", "18 ms", "32 ms", "64 ms",
                              "132 ms", "260 ms", "516 ms")
TC_SECONDS: tuple[float, ...] = (0.002, 0.010, 0.018, 0.032, 0.064,
                                 0.132, 0.260, 0.516)
TC_CMDS: tuple[str, ...] = ("U", "V", "W", "X", "Y", "Z", "O", "P")

#: Which harmonic of the reference (the PEM frequency) is detected.
REF_LABELS: tuple[str, ...] = ("1f", "2f")
REF_HARMONIC: tuple[int, ...] = (1, 2)
REF_CMDS: tuple[str, ...] = ("k", "l")

#: Single-character commands with no argument.
CMD_POLL_MODE = "<"       # sent once on connect: answer only when asked ("poll mode")  # VERIFY
CMD_READ = "?"            # -> ">f,x,y,dc\r", or "!f,x,y,dc\r" while overloaded
CMD_CALIBRATE = "m"       # auto-calibration, ~0.5 s  # VERIFY what it calibrates
CMD_PHASE = "T"           # -> "<px,py\r": the phase registers
CMD_PHASE_CAL = "o"       # -> "<pxcal,pycal\r": the calibration registers
CMD_SHIFT = b"R"          # + 2 bytes big endian: shift the phase by n steps

# ---- number formats -------------------------------------------------------------------

FREQ_CLOCK_HZ = 294_912_000.0     # frequency = FREQ_CLOCK_HZ / counter
ADC_FULL = 1 << 20                # 20-bit converters
PHASE_STEPS = 4096                # phase steps per turn
DEG_PER_STEP = 360.0 / PHASE_STEPS

#: Largest |X| or |Y| the converter can report: 2.5 V peak = 1.77 V RMS.
XY_MAX_V = 2.5 / math.sqrt(2.0)


def freq_from_count(n: int) -> float:
    """Reference frequency in Hz. A counter of 0 means NO reference at the
    input -- reported as NaN, never as 0 Hz (old bug #4: the old driver said
    0 Hz, which a scan would have stored as a real measurement)."""
    n = int(n)
    if n <= 0:
        return float("nan")
    return FREQ_CLOCK_HZ / n


def count_from_freq(hz: float) -> int:
    """Inverse of freq_from_count (simulator / tests). NaN or <= 0 -> 0."""
    if not (isinstance(hz, (int, float)) and math.isfinite(hz)) or hz <= 0:
        return 0
    return max(1, int(round(FREQ_CLOCK_HZ / hz)))


def xy_from_count(n: int) -> float:
    """X or Y in volts (RMS) from the 20-bit converter value."""
    return (5.0 * int(n) / ADC_FULL - 2.5) / math.sqrt(2.0)


def count_from_xy(v: float) -> int:
    """Inverse of xy_from_count, clipped to the converter (simulator / tests)."""
    n = int(round((float(v) * math.sqrt(2.0) + 2.5) * ADC_FULL / 5.0))
    return min(max(n, 0), ADC_FULL - 1)


def dc_from_count(n: int) -> float:
    """The DC input in volts from its 20-bit converter value."""
    return 20.0 * int(n) / ADC_FULL - 10.0


def count_from_dc(v: float) -> int:
    n = int(round((float(v) + 10.0) * ADC_FULL / 20.0))
    return min(max(n, 0), ADC_FULL - 1)


def r_theta(x: float, y: float) -> tuple[float, float]:
    """R and theta (degrees, -180 .. +180) from X and Y.

    Old bug #1: the old driver computed theta = arctan(Y/X) * 360/pi. Two
    mistakes: 360/pi is TWICE the degrees-per-radian (180/pi), so every angle
    came out doubled; and arctan(Y/X) cannot tell X>0 from X<0, so a signal at
    150 deg read as -30 deg (x2 = -60). atan2 knows the quadrant."""
    return math.hypot(x, y), math.degrees(math.atan2(y, x))


# ---- the phase register ---------------------------------------------------------------

def wrap_deg(deg: float) -> float:
    """Any angle into (-180, +180]."""
    d = math.fmod(float(deg), 360.0)
    if d <= -180.0:
        d += 360.0
    elif d > 180.0:
        d -= 360.0
    return d


def phase_angle_deg(px: int, pxcal: int) -> float:
    """The phase angle from the "T" (px) and "o" (pxcal) registers.

    The old driver wrote this as
        np.roll(np.arange(-2048, 2049), px - 2048)[pxcal] * 360 / 4096
    which works out to ((pxcal - px + 2048) mod 4097) - 2048 steps -- the
    difference of the two registers, wrapped. Its array had 4097 entries
    (-2048..+2048), so it wrapped modulo 4097 instead of 4096 and was one step
    off whenever the difference wrapped. Here: modulo 4096, i.e. one turn.
    # VERIFY: that a register holds 0..4095 (then 4096 is right) and that the
    # angle really is pxcal - px (and not px - pxcal) -- compare with the
    # instrument's front panel if it shows the phase.
    """
    steps = ((int(pxcal) - int(px) + PHASE_STEPS // 2) % PHASE_STEPS) - PHASE_STEPS // 2
    return wrap_deg(steps * DEG_PER_STEP)


def phase_shift_steps(current_deg: float, target_deg: float) -> int:
    """The "R" argument that moves the phase from `current_deg` to `target_deg`.

    From the old driver: "R n" makes the angle SMALLER by n steps (its
    setPhase sent n = (current - target) steps and worked when current >
    target). So the shift is (current - target) in steps, taken modulo one
    turn -- a negative shift is a shift by 4096 - n, which the 2-byte argument
    can carry.

    Old bug #2: the old setPhase took abs() of the difference first and THEN
    tested "if steps < 0" (never true), so every move to a LARGER angle went
    the wrong way by the same amount (10 -> 30 deg ended at -10 deg).
    # VERIFY the direction on the unit -- set_phase reads the phase back and
    # refuses loudly if it did not land where asked.
    """
    d = float(current_deg) - float(target_deg)
    return int(round(d / DEG_PER_STEP)) % PHASE_STEPS


def shift_bytes(steps: int) -> bytes:
    """b"R" + the step count as 2 bytes, big endian, wrapped into one turn."""
    return CMD_SHIFT + (int(steps) % PHASE_STEPS).to_bytes(2, byteorder="big")


# ---- label <-> index ---------------------------------------------------------------------

def choice(value, options, what: str) -> int:
    """Index of an enum value: the label itself (any case, spaces optional --
    "18ms" = "18 ms") or the index as an int."""
    if isinstance(value, bool):
        raise ValueError(f"{what} must be one of {list(options)}, got {value!r}")
    if isinstance(value, int) and 0 <= value < len(options):
        return value
    s = str(value).strip().lower().replace(" ", "")
    for i, o in enumerate(options):
        if s == o.lower().replace(" ", ""):
            return i
    raise ValueError(f"{what} must be one of {list(options)}, got {value!r}")


def tc_index(value) -> int:
    """A time constant label ("64 ms"), or seconds as a number (snapped to the
    nearest step on a log scale: 0.05 -> 64 ms)."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        v = float(value)
        if not math.isfinite(v) or v <= 0:
            raise ValueError(f"time constant must be a positive number, got {value!r}")
        lv = math.log(v)
        return min(range(len(TC_SECONDS)), key=lambda i: abs(math.log(TC_SECONDS[i]) - lv))
    return choice(value, TC_LABELS, "time constant")


def gain_index(value) -> int:
    """A gain label ("6 dB", "AC 6 dB") or the dB number (6)."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            label = f"{int(round(float(value)))} dB"
        except (ValueError, OverflowError) as exc:
            raise ValueError(f"gain must be one of {list(GAIN_LABELS)}, got {value!r}") from exc
        return choice(label, GAIN_LABELS, "gain")
    s = str(value).strip()
    if s.upper().startswith("AC"):
        s = s[2:].strip()
    try:
        return gain_index(float(s))          # "6" typed in a console = 6 dB
    except (ValueError, OverflowError):
        pass
    return choice(s, GAIN_LABELS, "gain")


def ref_index(value) -> int:
    """'1f' / '2f', or the harmonic number 1 / 2."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        n = int(value)
        if n in REF_HARMONIC:
            return REF_HARMONIC.index(n)
    return choice(value, REF_LABELS, "reference")
