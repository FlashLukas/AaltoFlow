"""The 331 ROUNDS a setpoint above 100 K (5-digit field: 104.408 -> 104.40).

Lukas's night scan, 2026-12-03: 4 -> 250 K in 50 points gives 104.408163 K.
The 331 stored 104.40; the brain took the difference for a front-panel change
and reported 104.4, and the scan -- waiting for the echo of 104.408163 --
stood still for its whole settle timeout. The brain must keep reporting the
setpoint it was ASKED for when the box only rounded it, and still adopt a
real front-panel change. And describe declares a `tol` as a second net.
"""
import math

from ls331.config import Config
from ls331.controller import _box_rounding
from ls331.net.describe import build_manifest
from ls331.sim_system import build_sim_system


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _five_digits(value: float) -> float:
    """What the 331 keeps of a setpoint: 5 significant digits, TRUNCATED
    (104.408 -> 104.40, as seen on the real unit; 99.3877 -> 99.387)."""
    if value == 0:
        return 0.0
    decimals = 4 - int(math.floor(math.log10(abs(value))))
    q = 10.0 ** decimals
    return math.trunc(value * q) / q


def _make():
    clock = FakeClock()
    ctrl, sim = build_sim_system(Config(), clock=clock, seed=1)
    events = []
    ctrl._on_event = lambda level, msg: events.append((level, msg))
    # the simulated 331 stores setpoints the way the real one does
    real_set = sim.set_setpoint
    sim.set_setpoint = lambda loop, value: real_set(loop, _five_digits(value))
    return ctrl, sim, clock, events


def test_a_setpoint_the_331_rounds_is_still_ours():
    ctrl, sim, clock, events = _make()
    ctrl.start(poll=False)
    try:
        target = 4 + 20 * 246 / 49                     # 104.408163... K
        ctrl.set_setpoint(1, target)
        assert abs(sim.read_setpoint(1) - 104.40) < 1e-9   # the box rounded it
        for _ in range(5):
            clock.t += 1.0
            ctrl.poll_once()
        # status still echoes OUR value, exactly: a scan's adopt check passes
        assert ctrl.status().setpoint_1_K == target
        assert not any("changed on the 331" in m for _, m in events)
    finally:
        ctrl.shutdown()


def test_below_100_K_nothing_changes():
    ctrl, sim, clock, events = _make()
    ctrl.start(poll=False)
    try:
        target = 4 + 19 * 246 / 49                     # 99.387755 K
        ctrl.set_setpoint(1, target)
        clock.t += 1.0
        ctrl.poll_once()
        assert ctrl.status().setpoint_1_K == target
        assert not any("changed on the 331" in m for _, m in events)
    finally:
        ctrl.shutdown()


def test_a_real_front_panel_change_above_100_K_is_still_adopted():
    ctrl, sim, clock, events = _make()
    ctrl.start(poll=False)
    try:
        ctrl.set_setpoint(1, 150.0)
        clock.t += 1.0
        ctrl.poll_once()
        sim.loops[1].target = 150.1                    # someone turns the knob
        clock.t += 1.0
        ctrl.poll_once()
        assert ctrl.status().setpoint_1_K == 150.1
        assert any("changed on the 331" in m for _, m in events)
    finally:
        ctrl.shutdown()


def test_rounding_allowance_by_range():
    assert _box_rounding(9.0) == 0.0015
    assert _box_rounding(99.9) == 0.0015
    assert abs(_box_rounding(104.4) - 0.015) < 1e-12   # 1.5 counts of 0.01 K
    assert abs(_box_rounding(250.0) - 0.015) < 1e-12
    assert _box_rounding(104.4) < 0.1                    # a knob step still shows


def test_describe_declares_a_setpoint_tolerance():
    ctrl, _sim, _clock, _events = _make()
    d = build_manifest(ctrl)
    for n in (1, 2):
        p = next(x for x in d["parameters"] if x["id"] == f"setpoint_{n}")
        assert p["settle"]["policy"] == "adopt_then_flag"
        assert 0 < p["settle"]["tol"] <= 0.05
