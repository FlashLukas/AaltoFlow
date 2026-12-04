"""The brain against the simulated cryostat, with a fake clock (no waiting).

What matters most for a scan and for the lab:
  * start ADOPTS and writes nothing;
  * every setter clamps to the envelope and says so;
  * "reached" needs OUR setpoint, the output on, a valid reading, no ramp, and
    the hold time -- and a poll that started before a command never counts;
  * an invalid reading is NaN, a heater fault is loud and blocks switching on.
"""

import math

import pytest

from ls331.config import Config
from ls331.sim_system import build_sim_system


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _make(cfg=None, **kw):
    clock = FakeClock()
    cfg = cfg or Config()
    kw.setdefault("seed", 1)
    ctrl, sim = build_sim_system(cfg, clock=clock, **kw)
    events = []
    ctrl._on_event = lambda level, msg: events.append((level, msg))
    return ctrl, sim, clock, events


def _run(ctrl, clock, seconds, dt=1.0):
    t = 0.0
    while t < seconds:
        clock.t += dt
        t += dt
        ctrl.poll_once()


def _spy_writes(sim):
    """Record every state-changing backend call (all of them start with set_)."""
    sim.writes = []
    for name in dir(type(sim)):
        if name.startswith("set_"):
            real = getattr(sim, name)

            def spy(*a, _real=real, _name=name, **kw):
                sim.writes.append((_name, a))
                return _real(*a, **kw)
            setattr(sim, name, spy)


# ---- adopt on start -------------------------------------------------------------

def test_start_adopts_everything_and_writes_nothing():
    ctrl, sim, clock, events = _make(start_K=50.0, setpoint_1_K=50.0, setpoint_2_K=60.0,
                                     heater_range=3, loop2_enabled=True, input_1="B",
                                     p=80.0, i=15.0, d=3.0)
    sim.loops[1].ramp_on, sim.loops[1].ramp_rate = True, 2.5
    sim.loops[2].mode = 3
    sim.loops[2].mout = 7.5
    _spy_writes(sim)
    ctrl.start(poll=False)
    try:
        _run(ctrl, clock, 5)
        assert sim.writes == [], "start must not command the 331"
        s = ctrl.status()
        assert (s.setpoint_1_K, s.setpoint_2_K) == (50.0, 60.0)
        assert s.heater_range == "high" and s.heater_on and s.output_2_on
        assert s.input_1 == "B" and s.units_1 == "K"
        assert (s.p_1, s.i_1, s.d_1) == (80.0, 15.0, 3.0)
        assert s.ramp_on_1 and s.ramp_rate_1_K_per_min == 2.5
        assert s.mode_2 == "open_loop" and s.manual_output_2_pct == 7.5
        assert any("nothing commanded" in m for _, m in events)
    finally:
        ctrl.shutdown()
    assert sim.writes == [] and sim.range == 3      # and stop leaves it regulating


def test_start_with_a_setpoint_outside_our_limits_warns_and_keeps_it():
    cfg = Config()
    cfg.limits.setpoint_max_K = 100.0
    ctrl, sim, clock, events = _make(cfg, setpoint_1_K=200.0)
    _spy_writes(sim)
    ctrl.start(poll=False)
    try:
        assert ctrl.status().setpoint_1_K == 200.0 and sim.writes == []
        assert any(level == "warn" and "outside our limits" in m for level, m in events)
    finally:
        ctrl.shutdown()


# ---- clamps -------------------------------------------------------------------------

def test_setpoint_is_clamped_with_a_warning():
    cfg = Config()
    cfg.limits.setpoint_max_K = 300.0
    ctrl, sim, clock, events = _make(cfg)
    ctrl.start(poll=False)
    try:
        ctrl.set_setpoint(1, 400.0)
        assert ctrl.status().setpoint_1_K == 300.0 and sim.loops[1].target == 300.0
        assert any(level == "warn" and "clamped" in m for level, m in events)
        ctrl.set_setpoint(2, -5.0)
        assert sim.loops[2].target == 0.0
        with pytest.raises(ValueError):
            ctrl.set_setpoint(1, float("nan"))
        with pytest.raises(ValueError):
            ctrl.set_setpoint(3, 10.0)
    finally:
        ctrl.shutdown()


def test_heater_range_is_capped_by_the_limit():
    cfg = Config()
    cfg.limits.max_heater_range = "medium"
    ctrl, sim, clock, events = _make(cfg)
    ctrl.start(poll=False)
    try:
        ctrl.set_heater_range("high")
        assert sim.range == 2 and ctrl.status().heater_range == "medium"
        assert any(level == "warn" and "capped" in m for level, m in events)
        ctrl.set_heater_range(1)
        assert sim.range == 1
        with pytest.raises(ValueError):
            ctrl.set_heater_range("max")
    finally:
        ctrl.shutdown()


def test_pid_manual_output_and_ramp_rate_are_clamped():
    cfg = Config()
    cfg.limits.manual_output_max_pct = 50.0
    cfg.limits.ramp_rate_max_K_per_min = 10.0
    ctrl, sim, clock, events = _make(cfg)
    ctrl.start(poll=False)
    try:
        ctrl.set_pid(1, 5000.0, 0.0, 999.0)
        assert (sim.loops[1].p, sim.loops[1].i, sim.loops[1].d) == (1000.0, 0.1, 200.0)
        ctrl.set_manual_output(2, 80.0)
        assert sim.loops[2].mout == 50.0
        ctrl.set_ramp(1, True, 50.0)
        assert sim.loops[1].ramp_rate == 10.0 and sim.loops[1].ramp_on
        assert sum(1 for level, _ in events if level == "warn") >= 3
        ctrl.set_i(1, 30.0)                    # one term: the other two are kept
        assert (sim.loops[1].p, sim.loops[1].i, sim.loops[1].d) == (1000.0, 30.0, 200.0)
    finally:
        ctrl.shutdown()


# ---- reached ----------------------------------------------------------------------------

def test_reached_needs_output_band_and_hold_time():
    cfg = Config()
    cfg.temperature.stable_time_s = 30.0
    ctrl, sim, clock, events = _make(cfg, noise=False)
    ctrl.start(poll=False)
    try:
        ctrl.set_setpoint(1, 20.0)
        _run(ctrl, clock, 120)
        assert not ctrl.status().stable_1, "heater off: never reached"
        assert any(level == "warn" and "OFF" in m for level, m in events)
        ctrl.set_heater_range("medium")
        _run(ctrl, clock, 10)
        assert not ctrl.status().stable_1
        _run(ctrl, clock, 120)
        s = ctrl.status()
        assert s.stable_1 and abs(s.control_temperature_1_K - 20.0) <= 0.1
    finally:
        ctrl.shutdown()


def test_hold_time_is_honoured():
    cfg = Config()
    cfg.temperature.stable_time_s = 30.0
    ctrl, sim, clock, events = _make(cfg, start_K=20.0, setpoint_1_K=20.0,
                                     heater_range=2, noise=False)
    ctrl.start(poll=False)
    try:
        _run(ctrl, clock, 120)                    # settled at 20 K
        assert ctrl.status().stable_1
        ctrl.set_setpoint(1, 20.05)               # inside the band at once...
        assert not ctrl.status().stable_1         # ...but the flag is cleared at once
        _run(ctrl, clock, 25)
        assert not ctrl.status().stable_1         # not yet held for 30 s
        _run(ctrl, clock, 10)
        assert ctrl.status().stable_1
    finally:
        ctrl.shutdown()


def test_a_command_arriving_during_a_poll_does_not_count_that_poll():
    """gotcha #17: a poll that started before a setpoint command must not judge it."""
    cfg = Config()
    cfg.temperature.stable_time_s = 0.0
    ctrl, sim, clock, events = _make(cfg, start_K=20.0, setpoint_1_K=20.0,
                                     heater_range=2, noise=False)
    ctrl.start(poll=False)
    try:
        _run(ctrl, clock, 60)
        assert ctrl.status().stable_1
        real = sim.read_kelvin
        fired = []

        def slow_read(inp):
            # the command lands while the poll is between reads
            if not fired:
                fired.append(1)
                ctrl.set_setpoint(1, 20.02)
            return real(inp)
        sim.read_kelvin = slow_read
        ctrl.poll_once()
        sim.read_kelvin = real
        assert not ctrl.status().stable_1, "a reading older than the command counted"
        ctrl.poll_once()
        assert ctrl.status().stable_1
    finally:
        ctrl.shutdown()


def test_open_loop_and_non_kelvin_loops_are_never_reached():
    cfg = Config()
    cfg.temperature.stable_time_s = 0.0
    ctrl, sim, clock, events = _make(cfg, start_K=20.0, setpoint_1_K=20.0,
                                     heater_range=2, noise=False)
    ctrl.start(poll=False)
    try:
        _run(ctrl, clock, 30)
        assert ctrl.status().stable_1
        ctrl.set_mode(1, "open_loop")
        _run(ctrl, clock, 2)
        assert not ctrl.status().stable_1
        ctrl.set_mode(1, "manual_pid")
        sim.loops[1].setup.units = 2              # someone chose Celsius on the panel
        clock.t += 10.0
        ctrl._last_settings_read = -1e9
        ctrl.poll_once()
        assert ctrl.status().units_1 == "C" and not ctrl.status().stable_1
        with pytest.raises(RuntimeError, match="kelvin"):
            ctrl.set_setpoint(1, 30.0)
        ctrl.set_control_input(1, "A")           # back to K, on purpose
        assert sim.loops[1].setup.units == 1
    finally:
        ctrl.shutdown()


def test_front_panel_setpoint_change_is_adopted():
    ctrl, sim, clock, events = _make()
    ctrl.start(poll=False)
    try:
        sim.loops[2].target = 77.0
        ctrl.poll_once()
        assert ctrl.status().setpoint_2_K == 77.0
        assert any("changed on the 331" in m for _, m in events)
    finally:
        ctrl.shutdown()


# ---- ramp --------------------------------------------------------------------------------

def test_set_with_the_ramp_on_ramps_and_is_not_reached_meanwhile():
    cfg = Config()
    cfg.temperature.stable_time_s = 0.0
    ctrl, sim, clock, events = _make(cfg, start_K=10.0, setpoint_1_K=10.0,
                                     heater_range=2, noise=False)
    ctrl.start(poll=False)
    try:
        _run(ctrl, clock, 30)
        ctrl.set_ramp(1, True, 1.0)               # 1 K/min
        ctrl.set_setpoint(1, 12.0)                # 2 K: two minutes of ramp
        assert ctrl.status().ramping_1            # presumed at once, before a poll
        _run(ctrl, clock, 60)
        s = ctrl.status()
        assert s.ramping_1 and not s.stable_1 and s.setpoint_1_K == 12.0
        _run(ctrl, clock, 90)
        s = ctrl.status()
        assert not s.ramping_1 and s.stable_1
    finally:
        ctrl.shutdown()


def test_ramp_setpoint_numbers_sweeps_and_finishes():
    ctrl, sim, clock, events = _make(start_K=10.0, setpoint_1_K=10.0, heater_range=2)
    ctrl.start(poll=False)
    try:
        rid = ctrl.ramp_setpoint(1, 11.0, 0.5 / 60.0)     # 0.5 K/min
        assert rid == 1
        assert sim.loops[1].ramp_on and sim.loops[1].ramp_rate == 0.5
        s = ctrl.status()
        assert s.ramp_id_1 == 1 and s.ramping_1          # never a stale "done"
        _run(ctrl, clock, 60)
        assert ctrl.status().ramping_1
        _run(ctrl, clock, 70)
        s = ctrl.status()
        assert s.ramp_id_1 >= rid and not s.ramping_1
        assert ctrl.ramp_setpoint(1, 12.0, 1.0) == 2      # 60 K/min: inside the limits
        assert sim.loops[1].ramp_rate == 60.0
    finally:
        ctrl.shutdown()


def test_ramp_rate_and_target_of_a_sweep_are_clamped():
    cfg = Config()
    cfg.limits.setpoint_max_K = 50.0
    ctrl, sim, clock, events = _make(cfg)
    ctrl.start(poll=False)
    try:
        ctrl.ramp_setpoint(2, 80.0, 1000.0)
        assert sim.loops[2].target == 50.0 and sim.loops[2].ramp_rate == 100.0
        assert any(level == "warn" and "clamped" in m for level, m in events)
        with pytest.raises(ValueError):
            ctrl.ramp_setpoint(2, 10.0, 0.0)
    finally:
        ctrl.shutdown()


def test_ramp_stop_holds_where_the_temperature_is():
    ctrl, sim, clock, events = _make(start_K=10.0, setpoint_1_K=10.0, heater_range=2,
                                     noise=False)
    ctrl.start(poll=False)
    try:
        ctrl.ramp_setpoint(1, 40.0, 1.0 / 60.0)
        _run(ctrl, clock, 60)
        here = ctrl.status().temperature_a_K
        assert ctrl.ramp_stop(1) is True
        s = ctrl.status()
        assert not s.ramping_1 and abs(s.setpoint_1_K - here) < 0.05
        assert ctrl.ramp_stop(1) is False
    finally:
        ctrl.shutdown()


def test_stream_records_both_inputs():
    ctrl, sim, clock, events = _make()
    ctrl.start(poll=False)
    try:
        ctrl.stream_start()
        for _ in range(4):
            clock.t += 0.2
            ctrl.poll_once(full=False)
        chunk = ctrl.stream_stop()
        assert len(chunk["t"]) == 4
        assert set(chunk["values"]) == {"temperature_a", "temperature_b"}
        assert all(v is not None for v in chunk["values"]["temperature_a"])
    finally:
        ctrl.shutdown()


# ---- faults ------------------------------------------------------------------------------

def test_invalid_reading_is_nan_never_a_stale_number():
    ctrl, sim, clock, events = _make(start_K=20.0, setpoint_1_K=20.0, heater_range=2)
    ctrl.start(poll=False)
    try:
        _run(ctrl, clock, 40)
        assert math.isfinite(ctrl.status().temperature_a_K)
        sim.input_bits["A"] = 32                     # T over range
        ctrl.poll_once()
        s = ctrl.status()
        assert math.isnan(s.temperature_a_K) and s.reading_a == "T over range"
        assert math.isfinite(s.sensor_a)            # the sensor units are still valid
        assert not s.stable_1 and math.isnan(s.control_temperature_1_K)
        assert any(level == "error" and "input A" in m for level, m in events)
        sim.input_bits["A"] = 1                      # invalid: units too
        ctrl.poll_once()
        assert math.isnan(ctrl.status().sensor_a)
        # a fast poll (sweep / stream) keeps the last status bits: still NaN
        ctrl.poll_once(full=False)
        assert math.isnan(ctrl.status().temperature_a_K)
        sim.input_bits["A"] = 0
        ctrl.poll_once()
        assert ctrl.status().reading_a == "ok"
        assert math.isfinite(ctrl.status().temperature_a_K)
    finally:
        ctrl.shutdown()


def test_an_unused_input_without_sensor_warns_once_then_stays_quiet():
    # Found on the MO setup (2026-12-02): input B has no sensor, and its status
    # flips between "units zero" (96) and "T over range" (32) every few
    # seconds. The old code logged an ERROR at every flip.
    ctrl, sim, clock, events = _make(start_K=20.0, setpoint_1_K=20.0, heater_range=2)
    ctrl.start(poll=False)
    try:
        _run(ctrl, clock, 5)
        events.clear()
        for bits in (96, 32, 96, 32, 96, 1, 96):
            sim.input_bits["B"] = bits
            ctrl.poll_once()
            assert math.isnan(ctrl.status().temperature_b_K)
        about_b = [(lvl, m) for lvl, m in events if "input B" in m]
        assert len(about_b) == 1                     # once, however often it flips
        assert about_b[0][0] == "warn"               # no loop uses B: not an error
        # valid again -> one info, and a NEW bad stretch is announced again
        sim.input_bits["B"] = 0
        ctrl.poll_once()
        sim.input_bits["B"] = 32
        ctrl.poll_once()
        about_b = [(lvl, m) for lvl, m in events if "input B" in m]
        assert [lvl for lvl, _ in about_b] == ["warn", "info", "warn"]
    finally:
        ctrl.shutdown()


def test_heater_fault_is_loud_and_blocks_switching_on():
    cfg = Config()
    cfg.temperature.stable_time_s = 0.0
    ctrl, sim, clock, events = _make(cfg, start_K=20.0, setpoint_1_K=20.0, heater_range=2)
    ctrl.start(poll=False)
    try:
        _run(ctrl, clock, 40)
        assert ctrl.status().stable_1
        sim.load_fault = 1
        _run(ctrl, clock, 2)
        s = ctrl.status()
        assert s.heater_fault == "open load" and not s.stable_1
        assert s.heater_range == "off" and not s.heater_on
        assert [m for level, m in events if level == "error" and "HEATER FAULT" in m]
        with pytest.raises(RuntimeError, match="heater fault"):
            ctrl.set_heater_range("low")
        ctrl.set_heater_range("off")                 # switching OFF is always fine
        sim.load_fault = 0
        _run(ctrl, clock, 1)
        assert ctrl.status().heater_fault == "none"
        assert any("cleared" in m for _, m in events)
        ctrl.set_heater_range("medium")
        assert sim.range == 2
    finally:
        ctrl.shutdown()


def test_a_heater_fault_present_at_start_is_announced():
    ctrl, sim, clock, events = _make()
    sim.load_fault = 2
    ctrl.start(poll=False)
    try:
        assert ctrl.status().heater_fault == "short"
        assert any(level == "error" and "HEATER FAULT at start" in m for level, m in events)
    finally:
        ctrl.shutdown()


def test_read_failure_shows_as_hw_error_with_nan_and_recovers():
    ctrl, sim, clock, events = _make(start_K=20.0, setpoint_1_K=20.0, heater_range=2)
    ctrl.start(poll=False)
    try:
        real = sim.read_kelvin
        sim.read_kelvin = lambda inp: (_ for _ in ()).throw(OSError("VI_ERROR_TMO"))
        ctrl.poll_once()
        s = ctrl.status()
        assert "VI_ERROR_TMO" in s.hw_error and math.isnan(s.temperature_a_K)
        assert not s.stable_1
        sim.read_kelvin = real
        ctrl.poll_once()
        assert ctrl.status().hw_error == ""
        assert any("recovered" in m for _, m in events)
    finally:
        ctrl.shutdown()


def test_commands_refused_when_not_connected():
    ctrl, sim, clock, events = _make()
    with pytest.raises(RuntimeError, match="not connected"):
        ctrl.set_setpoint(1, 10.0)
    with pytest.raises(RuntimeError, match="not connected"):
        ctrl.heater_off()


def test_heater_off_switches_both_outputs():
    ctrl, sim, clock, events = _make(heater_range=3, loop2_enabled=True)
    ctrl.start(poll=False)
    try:
        ctrl.heater_off()
        assert sim.range == 0 and sim.loop2_on is False
        s = ctrl.status()
        assert not s.heater_on and not s.output_2_on
    finally:
        ctrl.shutdown()


def test_poll_thread_runs_and_stops():
    import time
    cfg = Config()
    cfg.hardware.poll_s = 0.05
    ctrl, sim = build_sim_system(cfg)
    ctrl.start()
    try:
        n0 = ctrl.status().readings
        time.sleep(0.4)
        assert ctrl.status().readings > n0
    finally:
        ctrl.shutdown()
    assert ctrl._thread is None and not ctrl.status().connected


# ---- the measured slope (K/min) ------------------------------------------------------

def test_slope_is_the_measured_rate_of_change_and_restarts_after_a_bad_reading():
    """status slope_* = a fit through the readings of the last slope_window_s:
    NaN until the readings span a third of the window, then the true K/min of
    each input (here input A warms at exactly 2 K/min, B stands still), and the
    loop's slope is its control input's. An invalid reading starts it over."""
    cfg = Config()
    cfg.temperature.slope_window_s = 30.0
    ctrl, sim, clock, events = _make(cfg, start_K=50.0, setpoint_1_K=50.0)
    t_start = clock.t
    sim.read_kelvin = lambda inp: (50.0 + 2.0 * (clock.t - t_start) / 60.0
                                   if inp == "A" else 77.0)
    ctrl.start(poll=False)
    try:
        _run(ctrl, clock, 5)
        s = ctrl.status()
        assert math.isnan(s.slope_a_K_per_min)          # 5 s < a third of 30 s
        _run(ctrl, clock, 60)
        s = ctrl.status()
        assert s.slope_a_K_per_min == pytest.approx(2.0, abs=1e-6)
        assert s.slope_b_K_per_min == pytest.approx(0.0, abs=1e-9)
        ctrl_inp = s.input_1.lower()
        assert s.slope_1_K_per_min == getattr(s, f"slope_{ctrl_inp}_K_per_min")
        # an invalid reading (KRDG? 0 K) breaks the stretch: NaN, then known again
        sim.input_bits["A"] = 16
        _run(ctrl, clock, 1)
        assert math.isnan(ctrl.status().slope_a_K_per_min)
        sim.input_bits["A"] = 0
        _run(ctrl, clock, 3)
        assert math.isnan(ctrl.status().slope_a_K_per_min)
        _run(ctrl, clock, 20)
        assert ctrl.status().slope_a_K_per_min == pytest.approx(2.0, abs=1e-6)
    finally:
        ctrl.shutdown()
