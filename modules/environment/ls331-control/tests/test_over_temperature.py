"""The over-temperature trip (limits.trip_temperature_K).

Why it exists: on 2026-12-03 loop 1 was left in OPEN LOOP with 100 % manual
output on the "high" range. In open loop the 331 drives a fixed power and
never looks at the temperature, so the stage warmed at ~17 K/min and nothing
in the 331 or in the service would have stopped it. The trip is that guard:
above the trip temperature both outputs go OFF at the next poll, in every
control mode, and switching on is refused until it is 1 K below the trip.

The simulator runs on a fake clock, so a runaway takes no real time. The
trip is set low (30 K) to keep the simulated warm-up short.
"""

import math

import pytest

from ls331.config import Config
from ls331.sim_system import build_sim_system
from ls331.net.describe import build_manifest
from ls331.net.protocol import status_to_dict


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _make(trip=30.0, **kw):
    clock = FakeClock()
    cfg = Config()
    cfg.limits.trip_temperature_K = trip
    kw.setdefault("seed", 1)
    ctrl, sim = build_sim_system(cfg, clock=clock, **kw)
    events = []
    ctrl._on_event = lambda level, msg: events.append((level, msg))
    return cfg, ctrl, sim, clock, events


def _run_until(ctrl, clock, cond, limit_s=3600.0, dt=0.1):
    t = 0.0
    while t < limit_s:
        clock.t += dt
        t += dt
        ctrl.poll_once()
        if cond():
            return t
    raise AssertionError(f"condition not met within {limit_s} s")


def _runaway(sim):
    """Tonight's state: loop 1 open loop, 100 % manual output. (Tonight on
    "high"; the tests use "medium": the simulated stage is so light at 10 K
    that 50 W would cross the trip by tens of kelvin within one poll.)"""
    sim.loops[1].mode = 3
    sim.loops[1].mout = 100.0


def test_open_loop_runaway_is_tripped():
    cfg, ctrl, sim, clock, events = _make(start_K=10.0, setpoint_1_K=10.0, heater_range=2)
    _runaway(sim)
    ctrl.start(poll=False)
    try:
        _run_until(ctrl, clock, lambda: ctrl.status().over_temperature)
        s = ctrl.status()
        # switched off on the box itself, not just in our bookkeeping
        assert sim.range == 0 and not sim.loop2_on
        assert s.heater_range == "off" and not s.heater_on and not s.output_2_on
        assert s.trip_temperature_K == 30.0
        # tripped within one poll of crossing: barely above the trip
        assert 30.0 < s.temperature_a_K < 32.0
        trips = [m for level, m in events if level == "error" and "OVER-TEMPERATURE TRIP" in m]
        assert len(trips) == 1, events
        # it cools (no power) and stays off
        clock.t += 1.0
        ctrl.poll_once()
        assert sim.range == 0
    finally:
        ctrl.shutdown()


def test_switching_on_is_refused_until_below_the_hysteresis():
    cfg, ctrl, sim, clock, events = _make(start_K=10.0, setpoint_1_K=10.0, heater_range=2)
    _runaway(sim)
    ctrl.start(poll=False)
    try:
        _run_until(ctrl, clock, lambda: ctrl.status().over_temperature)
        with pytest.raises(RuntimeError, match="over-temperature"):
            ctrl.set_heater_range("low")
        with pytest.raises(RuntimeError, match="over-temperature"):
            ctrl.set_loop2_output(True)
        assert sim.range == 0 and not sim.loop2_on
        ctrl.set_heater_range("off")                 # switching OFF is always fine
        ctrl.set_loop2_output(False)
        # below the trip but inside the 1 K hysteresis: still refused
        _run_until(ctrl, clock, lambda: ctrl.status().temperature_a_K < 29.5)
        assert ctrl.status().over_temperature
        with pytest.raises(RuntimeError, match="over-temperature"):
            ctrl.set_heater_range("low")
        # 1 K below: cleared, announced, allowed again
        _run_until(ctrl, clock, lambda: not ctrl.status().over_temperature)
        assert ctrl.status().temperature_a_K < 29.0
        assert any("trip cleared" in m for _, m in events)
        sim.loops[1].mout = 0.0
        ctrl.set_heater_range("low")
        assert sim.range == 1
    finally:
        ctrl.shutdown()


def test_an_output_switched_on_behind_our_back_is_switched_off_again():
    """Zone mode (or the front panel) may put the range back on while it is
    still too hot: the next poll switches it off again."""
    cfg, ctrl, sim, clock, events = _make(start_K=10.0, setpoint_1_K=10.0, heater_range=2)
    _runaway(sim)
    ctrl.start(poll=False)
    try:
        _run_until(ctrl, clock, lambda: ctrl.status().over_temperature)
        sim.range = 2                                 # "front panel"
        sim.loop2_on = True
        clock.t += 1.0
        ctrl.poll_once()
        assert sim.range == 0 and not sim.loop2_on
    finally:
        ctrl.shutdown()


def test_regulation_below_the_trip_is_untouched():
    """Closed loop at a setpoint under the trip: no trip, no event."""
    cfg, ctrl, sim, clock, events = _make(start_K=20.0, setpoint_1_K=20.0, heater_range=2)
    ctrl.start(poll=False)
    try:
        for _ in range(300):
            clock.t += 1.0
            ctrl.poll_once()
        s = ctrl.status()
        assert not s.over_temperature and s.heater_on and sim.range == 2
        assert not [m for _, m in events if "OVER-TEMPERATURE" in m.upper()]
    finally:
        ctrl.shutdown()


def test_hot_but_already_off_only_blocks_and_warns():
    cfg, ctrl, sim, clock, events = _make(start_K=40.0, setpoint_1_K=10.0, heater_range=0)
    _spy = []
    real = sim.set_heater_range
    sim.set_heater_range = lambda r: (_spy.append(r), real(r))
    ctrl.start(poll=False)
    try:
        clock.t += 1.0
        ctrl.poll_once()
        s = ctrl.status()
        assert s.over_temperature
        assert _spy == [], "nothing was on: nothing to switch"
        assert [m for level, m in events if level == "warn" and "trip" in m]
        assert not [m for level, m in events if level == "error"]
        with pytest.raises(RuntimeError, match="over-temperature"):
            ctrl.set_heater_range("high")
    finally:
        ctrl.shutdown()


def test_an_unused_input_never_trips():
    """Input B with no sensor reads garbage / invalid; it is not a control
    input, so it must neither trip nor block anything."""
    cfg, ctrl, sim, clock, events = _make(start_K=10.0, setpoint_1_K=10.0, heater_range=2)
    ctrl.start(poll=False)
    try:
        real = sim.read_kelvin
        sim.read_kelvin = lambda inp: 400.0 if inp == "B" else real(inp)
        for _ in range(5):
            clock.t += 1.0
            ctrl.poll_once()
        assert ctrl.status().temperature_b_K == 400.0
        assert not ctrl.status().over_temperature and sim.range == 2
    finally:
        ctrl.shutdown()


def test_trip_zero_is_off():
    cfg, ctrl, sim, clock, events = _make(trip=0.0, start_K=10.0, setpoint_1_K=10.0,
                                          heater_range=3)
    _runaway(sim)
    ctrl.start(poll=False)
    try:
        for _ in range(600):
            clock.t += 1.0
            ctrl.poll_once()
        s = ctrl.status()
        assert s.temperature_a_K > 40.0 and sim.range == 3
        assert not s.over_temperature and math.isnan(s.trip_temperature_K)
    finally:
        ctrl.shutdown()


def test_a_trip_below_the_setpoint_max_is_warned():
    cfg, ctrl, sim, clock, events = _make(trip=300.0)
    ctrl.start(poll=False)
    try:
        ctrl.apply_config()
        assert [m for level, m in events if level == "warn" and "not above the setpoint max" in m]
        events.clear()
        cfg.limits.trip_temperature_K = 330.0
        ctrl.apply_config()
        assert not [m for _, m in events if "trip" in m]
    finally:
        ctrl.shutdown()


def test_describe_and_status_carry_the_trip():
    cfg, ctrl, sim, clock, events = _make(trip=330.0)
    ctrl.start(poll=False)
    try:
        m = {p["id"]: p for p in build_manifest(ctrl)["parameters"]}
        p = m["over_temperature"]
        assert p["kind"] == "indicator" and p["type"] == "bool"
        assert "330 K" in p["help"]
        st = status_to_dict(ctrl.status())
        assert st["over_temperature"] is False and st["trip_temperature_K"] == 330.0
        rev = build_manifest(ctrl)["revision"]
        cfg.limits.trip_temperature_K = 320.0          # a bound in the help text
        assert build_manifest(ctrl)["revision"] != rev
    finally:
        ctrl.shutdown()


def test_default_trip_is_above_the_default_setpoint_max():
    lim = Config().limits
    assert lim.trip_temperature_K > lim.setpoint_max_K


def test_loop2_input_counts_while_loop2_is_on():
    """Loop 2's control input is watched while loop 2 drives its output, and
    when it is about to be switched on."""
    cfg, ctrl, sim, clock, events = _make(start_K=10.0, setpoint_1_K=10.0, heater_range=0,
                                          loop2_enabled=True)
    ctrl.start(poll=False)
    try:
        real = sim.read_kelvin
        sim.read_kelvin = lambda inp: 35.0 if inp == "B" else real(inp)
        clock.t += 1.0
        ctrl.poll_once()
        assert ctrl.status().over_temperature and not sim.loop2_on
        with pytest.raises(RuntimeError, match="input B"):
            ctrl.set_loop2_output(True)
    finally:
        ctrl.shutdown()
