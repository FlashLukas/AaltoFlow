"""The number formats and the phase arithmetic -- and the old driver's bugs.

Lukas asked for the old program's bugs to be fixed AND pinned: each
regression test below computes the OLD formula (copied from
HINDSLOCKINcontrol.py, in `_old_*`) next to ours and shows that the old one
gives the wrong answer for exactly the case the test is about. If someone
"simplifies" our formula back to the old one, the test fails.
"""

import math

import pytest

from signaloc import tables


# ---- the old driver's formulas, verbatim apart from numpy -> math ---------------------

def _old_theta(x, y):
    # values["Theta"] = np.arctan(values["Y"]/values["X"])*360/np.pi
    return math.atan(y / x) * 360 / math.pi


def _old_shift_steps(current_deg, target_deg):
    # phaseDiff = phaseAngle - phase
    # phaseStepDiff = round(np.abs(phaseDiff/360)*4096)
    # if phaseStepDiff < 0: phaseStepDiff = 4096 - phaseStepDiff   (never true)
    steps = round(abs((current_deg - target_deg) / 360) * 4096)
    if steps < 0:
        steps = 4096 - steps
    return steps


def _old_freq(n):
    # if int(dataList[0]) > 0: 294912000/int(...) else: 0
    return 294912000 / n if n > 0 else 0


def _old_angle(px, pxcal):
    # np.roll(np.arange(-2048,2049), px-2048)[pxcal] * 360/4096
    arr = list(range(-2048, 2049))
    shift = (px - 2048) % len(arr)
    rolled = arr[-shift:] + arr[:-shift] if shift else arr
    return rolled[pxcal] * 360 / 4096


# ---- conversions ------------------------------------------------------------------------

def test_counts_to_volts_match_the_old_driver():
    assert tables.xy_from_count(524288) == pytest.approx(0.0, abs=1e-12)   # mid-scale
    assert tables.xy_from_count(0) == pytest.approx(-2.5 / math.sqrt(2))
    assert tables.dc_from_count(524288) == pytest.approx(0.0, abs=1e-12)
    assert tables.dc_from_count(0) == pytest.approx(-10.0)
    assert tables.freq_from_count(5898) == pytest.approx(294912000 / 5898)
    for v in (-1.2, -0.01, 0.0, 0.3, 1.7):
        assert tables.xy_from_count(tables.count_from_xy(v)) == pytest.approx(v, abs=5e-6)
    for v in (-9.0, 0.0, 1.2, 9.5):
        assert tables.dc_from_count(tables.count_from_dc(v)) == pytest.approx(v, abs=2e-5)
    assert tables.freq_from_count(tables.count_from_freq(50e3)) == pytest.approx(50e3, rel=1e-4)


def test_old_bug_4_no_reference_is_nan_not_zero_hz():
    assert _old_freq(0) == 0                       # the old driver: "0 Hz", a fake value
    assert math.isnan(tables.freq_from_count(0))
    assert math.isnan(tables.freq_from_count(-3))
    assert tables.count_from_freq(float("nan")) == 0


@pytest.mark.parametrize("x, y, theta", [
    (1.0, 1.0, 45.0), (-1.0, 1.0, 135.0), (-1.0, -1.0, -135.0), (1.0, -1.0, -45.0),
    (-1.0, 0.0, 180.0), (0.0, 1.0, 90.0)])
def test_old_bug_1_theta_is_atan2_in_degrees(x, y, theta):
    r, th = tables.r_theta(x, y)
    assert th == pytest.approx(theta)
    assert r == pytest.approx(math.hypot(x, y))


def test_old_bug_1_the_old_formula_doubled_and_lost_the_quadrant():
    # first quadrant: the old factor 360/pi doubled the angle
    assert _old_theta(1.0, 1.0) == pytest.approx(90.0)
    assert tables.r_theta(1.0, 1.0)[1] == pytest.approx(45.0)
    # second quadrant: arctan(Y/X) cannot see X < 0
    assert _old_theta(-1.0, 1.0) == pytest.approx(-90.0)
    assert tables.r_theta(-1.0, 1.0)[1] == pytest.approx(135.0)


# ---- the phase register ------------------------------------------------------------------

def test_wrap_deg():
    assert tables.wrap_deg(190) == pytest.approx(-170)
    assert tables.wrap_deg(-190) == pytest.approx(170)
    assert tables.wrap_deg(180) == 180 and tables.wrap_deg(-180) == 180
    assert tables.wrap_deg(720 + 10) == pytest.approx(10)


def test_phase_angle_is_the_register_difference():
    assert tables.phase_angle_deg(2048, 2048) == 0.0
    assert tables.phase_angle_deg(2048 - 1024, 2048) == pytest.approx(90.0)
    assert tables.phase_angle_deg(2048 + 1024, 2048) == pytest.approx(-90.0)
    # agrees with the old formula where it does not wrap ...
    for px, pxcal in ((2048, 2048), (1000, 2048), (3000, 2048), (2048, 100)):
        assert tables.phase_angle_deg(px, pxcal) == pytest.approx(_old_angle(px, pxcal))


def test_phase_angle_wraps_modulo_one_turn_not_4097():
    # pxcal - px = 2100 steps: one turn is 4096, so that is -1996 steps.
    px, pxcal = 0, 2100
    assert tables.phase_angle_deg(px, pxcal) == pytest.approx(-1996 * 360 / 4096)
    assert _old_angle(px, pxcal) == pytest.approx(-1997 * 360 / 4096)   # one step off


def _apply(px, steps):
    """The instrument's 'R n': the phase register moves by n (one turn = 4096)."""
    return (px + steps) % 4096


@pytest.mark.parametrize("current, target", [
    (0.0, 30.0), (10.0, -20.0), (170.0, -170.0), (-170.0, 170.0), (45.0, 45.0),
    (-90.0, 90.0), (0.0, 180.0)])
def test_old_bug_2_a_shift_lands_on_the_target_in_both_directions(current, target):
    pxcal = 2048
    px = (pxcal - round(current / tables.DEG_PER_STEP)) % 4096
    assert tables.phase_angle_deg(px, pxcal) == pytest.approx(current, abs=0.05)
    got = tables.phase_angle_deg(_apply(px, tables.phase_shift_steps(current, target)), pxcal)
    assert abs(tables.wrap_deg(got - target)) <= tables.DEG_PER_STEP


def test_old_bug_2_the_old_shift_went_the_wrong_way_for_a_larger_angle():
    pxcal, px = 2048, 2048 - round(10 / tables.DEG_PER_STEP)          # at +10 deg
    old = tables.phase_angle_deg(_apply(px, _old_shift_steps(10.0, 30.0)), pxcal)
    new = tables.phase_angle_deg(_apply(px, tables.phase_shift_steps(10.0, 30.0)), pxcal)
    assert old == pytest.approx(-10.0, abs=0.1)        # moved 20 deg DOWN, asked up
    assert new == pytest.approx(30.0, abs=0.1)
    # and a downward move was right before as well as now
    assert tables.phase_angle_deg(_apply(px, _old_shift_steps(10.0, -5.0)), pxcal) \
        == pytest.approx(-5.0, abs=0.1)


def test_shift_bytes_are_R_plus_two_bytes_big_endian_modulo_a_turn():
    assert tables.shift_bytes(0) == b"R\x00\x00"
    assert tables.shift_bytes(341) == b"R\x01\x55"
    assert tables.shift_bytes(3755) == b"R\x0e\xab"
    assert tables.shift_bytes(-341) == tables.shift_bytes(3755)     # wrapped
    assert tables.shift_bytes(4096 + 5) == b"R\x00\x05"
    assert 0 <= tables.phase_shift_steps(10.0, 30.0) < 4096


# ---- the enumerations ----------------------------------------------------------------------

def test_command_letters_match_the_old_driver():
    assert dict(enumerate(tables.GAIN_CMDS)) == {0: "I", 1: "J", 2: "K", 3: "L", 4: "M", 5: "N"}
    assert dict(enumerate(tables.TC_CMDS)) == {0: "U", 1: "V", 2: "W", 3: "X", 4: "Y",
                                               5: "Z", 6: "O", 7: "P"}
    assert tables.REF_CMDS == ("k", "l")
    assert len(tables.GAIN_LABELS) == 6 and len(tables.TC_LABELS) == 8


def test_label_parsing():
    assert tables.gain_index("6 dB") == 2
    assert tables.gain_index("AC 15 dB") == 5
    assert tables.gain_index(9) == 3
    assert tables.gain_index("12") == 4
    assert tables.tc_index("18ms") == 2
    assert tables.tc_index(0.05) == 4            # nearest on a log scale: 64 ms
    assert tables.tc_index("516 ms") == 7
    assert tables.ref_index("2f") == 1 and tables.ref_index(1) == 0
    for bad, fn in (("7 dB", tables.gain_index), ("1 s", tables.tc_index),
                    ("3f", tables.ref_index), (float("nan"), tables.gain_index),
                    (-1.0, tables.tc_index), (True, tables.ref_index)):
        with pytest.raises(ValueError):
            fn(bad)
