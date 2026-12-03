"""describe's um bounds are the bounds REACHABLE from where the axis is now.

2026-12-03 rounded-echo audit (after the ls331 104.408 K night-scan hang): a
scan waits until the service echoes the um it asked for (adopt_then_flag on
target_um). If the brain clamps a request that describe said was allowed, the
echo sits elsewhere, scan-core's clamp guard re-reads describe, finds the
request INSIDE [min, max], stays silent -- and the scan waits out its whole
settle timeout.

That happened with an asymmetric calibration: describe published
min/max_steps x the MEAN step size, while move_to_um converts with the step
size of the DIRECTION it goes and clamps in steps. Forward 0.04 um, backward
0.06 um, max 2000 steps: describe said max 100 um, but 90 um from the datum is
2250 forward steps -> clamped to 2000 -> echo 80 um -> hang.
"""

import time

import pytest

from agilis.config import Config
from agilis.net.describe import build_manifest
from agilis.sim_system import build_sim_system


def _brain(fwd=0.04, bwd=0.06):
    cfg = Config()
    cfg.hardware.poll_hz = 50
    cfg.calibration.um_per_step_x = fwd
    cfg.calibration.um_per_step_x_bwd = bwd
    # a small box, so a move to the limit takes milliseconds in the simulator
    cfg.limits.min_steps_x = -2000
    cfg.limits.max_steps_x = 2000
    brain, sim = build_sim_system(cfg)
    sim.pr_rate = 200000.0
    brain.start()
    return brain


def _wait_idle(brain, axis=0, timeout=10.0):
    time.sleep(0.08)
    t0 = time.monotonic()
    while brain.status().moving[axis] and time.monotonic() - t0 < timeout:
        time.sleep(0.01)


def _bounds(brain):
    p = next(p for p in build_manifest(brain)["parameters"] if p["id"] == "position_x")
    return p["min"], p["max"]


def _goes_unclamped(brain, target):
    """Ask for `target` um; True if the brain adopted it verbatim (the echo a
    scan waits for), False if it clamped (the echo sits elsewhere)."""
    brain.move_to_um(0, target)
    _wait_idle(brain)
    return brain.status().target_um[0] == pytest.approx(target, abs=1e-9)


def test_every_request_inside_describe_is_reached_unclamped_asymmetric():
    brain = _brain()
    try:
        lo, hi = _bounds(brain)
        # from the datum: 2000 forward steps x 0.04 = 80 um, 2000 backward x 0.06
        assert hi == pytest.approx(80.0)
        assert lo == pytest.approx(-120.0)
        assert _goes_unclamped(brain, hi)          # the old describe said 100 here
        # from the far end the reachable bounds have moved with the estimate
        lo, hi = _bounds(brain)
        assert _goes_unclamped(brain, lo)
        lo, hi = _bounds(brain)
        assert _goes_unclamped(brain, 0.5 * (lo + hi))
        lo, hi = _bounds(brain)
        assert _goes_unclamped(brain, hi)
    finally:
        brain.shutdown()


def test_a_request_beyond_describe_is_clamped_so_the_clamp_guard_can_tell():
    """The other half: what IS clamped lies outside describe's [min, max],
    which is what scan-core's clamp guard checks before it raises."""
    brain = _brain()
    try:
        lo, hi = _bounds(brain)
        assert not _goes_unclamped(brain, 90.0)    # 2250 steps > 2000
        assert 90.0 > hi
    finally:
        brain.shutdown()


def test_symmetric_calibration_keeps_the_old_bounds_and_revision():
    """One step size: est + (hi - count) * k is hi * k wherever the axis is, so
    the bounds (and describe's revision) do not move with the position."""
    brain = _brain(fwd=0.05, bwd=0.0)
    try:
        m0 = build_manifest(brain)
        assert _bounds(brain) == pytest.approx((-100.0, 100.0))
        brain.move_to_um(0, 37.3)
        _wait_idle(brain)
        brain.move_to_um(0, -12.1)
        _wait_idle(brain)
        assert _bounds(brain) == pytest.approx((-100.0, 100.0))
        assert build_manifest(brain)["revision"] == m0["revision"]
    finally:
        brain.shutdown()
