"""The MC2000B keeps the phase in WHOLE degrees, 0..359: a phase it rounded or
wrapped is still OUR phase.

2026-12-03 rounded-echo audit (after the ls331 104.408 K night-scan hang): a
scan sets `phase` and waits until status `phase_deg` echoes the request
(settle `echoes`, tol 0.5 deg). The backend sends int(round(deg)), and the
brain's full read (every 10th poll) used to overwrite the stored phase with
whatever `phase?` answered. If the unit reports 360 as 0, a request of 359.7
(or 360, the top of describe's range) came back as 0 -- 359.7 deg away from
the request -- and the scan waited out its whole settle timeout.

The simulator now rounds and wraps like the unit (# VERIFY on the real one),
so these tests run the brain against what the hardware does.
"""

import pytest

from chopper.config import Config
from chopper.sim_system import build_sim_system


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _make():
    cfg = Config()
    cfg.sim.jitter_rel = 0.0
    clock = Clock()
    ch, be = build_sim_system(cfg, clock=clock, seed=1)
    events = []
    ch._on_event = lambda lvl, msg: events.append((lvl, msg))
    ch.start(poll=False)
    return ch, be, clock


def _polls(ch, clock, n=25):
    """Enough polls for at least two FULL reads (every 10th poll)."""
    for _ in range(n):
        clock.t += 0.1
        ch.poll_once()


def test_the_simulator_keeps_whole_degrees_in_0_to_360():
    _ch, be, _clock = _make()
    be.set_phase(12.4)
    assert be.get_phase() == 12.0
    be.set_phase(359.7)
    assert be.get_phase() == 0.0            # 360 -> 0 (# VERIFY on the unit)
    be.set_phase(360.0)
    assert be.get_phase() == 0.0


@pytest.mark.parametrize("request_deg", [359.7, 360.0, 12.4, 0.4, 179.5])
def test_a_phase_the_unit_rounds_or_wraps_is_still_ours(request_deg):
    ch, _be, clock = _make()
    try:
        ch.set_phase(request_deg)
        _polls(ch, clock)
        # status echoes OUR value, so a scan's echo check (tol 0.5) passes
        assert ch.status().phase_deg == request_deg
    finally:
        ch.shutdown()


def test_a_real_front_panel_phase_change_is_still_adopted():
    ch, be, clock = _make()
    try:
        ch.set_phase(90.0)
        _polls(ch, clock)
        be._phase = 120.0                   # someone turns the knob
        _polls(ch, clock)
        assert ch.status().phase_deg == 120.0
    finally:
        ch.shutdown()


def test_a_one_degree_front_panel_step_is_adopted():
    """The allowance is the unit's rounding (0.5 deg), not more: a single
    whole-degree step on the panel still shows up."""
    ch, be, clock = _make()
    try:
        ch.set_phase(90.0)
        _polls(ch, clock)
        be._phase = 91.0
        _polls(ch, clock)
        assert ch.status().phase_deg == 91.0
    finally:
        ch.shutdown()
