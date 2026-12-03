"""The SMB100A keeps power, phase and frequency on its own grid, and status()
reports what the box says -- so the box's ROUNDING of our setpoint must not
reach the echo a scan waits for (the rounded-echo audit, 2026-12-03).

The Lake Shore 331 hung an overnight scan for hours that way: it stored
104.40 K for 104.408 K, the service reported 104.4, and the scan, waiting for
the exact echo, never moved on. Here: a power linspace gives -8.3333 dBm, the
SMB100A keeps -8.33, and with the old echo tol of 1e-3 dB every such point
waited out its whole settle timeout.
"""

import math

from smb.config import Config
from smb.generator import Generator, _ours
from smb.backends.sim import SimulatedSMB100A
from smb.net.describe import build_manifest


def _gen():
    g = Generator(SimulatedSMB100A(), Config())
    g._on_event = lambda lvl, msg: None
    g.start()
    return g


def test_a_power_the_box_rounds_is_still_ours():
    g = _gen()
    try:
        target = -10 + 5 * (10 / 6)                  # -1.6666... dBm, a linspace point
        g.set_power(target)
        assert g.backend.read_power() == -1.67        # the box rounded it
        assert g.status().power_dBm == target         # the echo is OURS, exactly
    finally:
        g.shutdown()


def test_a_phase_the_box_rounds_is_still_ours():
    g = _gen()
    try:
        g.set_phase(12.345)
        assert g.backend.read_phase() == 12.3
        assert g.status().phase_deg == 12.345
    finally:
        g.shutdown()


def test_a_frequency_the_box_rounds_is_still_ours():
    g = _gen()
    try:
        target = 1e9 + 1 / 3
        g.set_frequency(target)
        assert g.status().frequency_Hz == target
    finally:
        g.shutdown()


def test_a_real_change_on_the_box_is_still_shown():
    g = _gen()
    try:
        g.set_power(-10.0)
        g.backend._power = -9.9                       # front panel: one 0.1 dB step
        assert g.status().power_dBm == -9.9
        g.set_phase(10.0)
        g.backend._phase = 11.0
        assert g.status().phase_deg == 11.0
    finally:
        g.shutdown()


def test_ours_rule():
    assert _ours(-8.33, -8.3333, 0.01) == -8.3333
    assert _ours(-8.32, -8.3333, 0.01) == -8.3333     # truncated: still ours
    assert _ours(-8.30, -8.3333, 0.01) == -8.30       # 3 counts: a real change
    assert math.isnan(_ours(float("nan"), 1.0, 0.01))  # a failed read shows


def test_describe_tolerances_cover_the_grid():
    g = _gen()
    try:
        p = {x["id"]: x for x in build_manifest(g)["parameters"]}
        # a rounded echo (half a count off) is accepted, a one-count step
        # is still told apart
        assert 0.005 <= p["power"]["settle"]["tol"] < 0.01
        assert 0.05 <= p["phase"]["settle"]["tol"] < 0.1
    finally:
        g.shutdown()
