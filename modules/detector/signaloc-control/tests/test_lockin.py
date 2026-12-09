"""The brain against the simulator, in FAKE time (no sleeping, no thread):
adopt-on-start, the settle-aware acquire (old bug #3), autophase, calibrate,
set_phase, overload, no reference, apply_config.

`run(li, clock, seconds)` advances the fake clock in poll-sized steps and
calls poll_once() each time, exactly what the polling thread would do.
"""

import math

import pytest

from signaloc import filters, tables
from signaloc.backends.sim import SimulatedSignaloc
from signaloc.config import Config
from signaloc.lockin import SignalocLockIn
from signaloc.sim_system import build_sim_system


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def run(li, clock, seconds, dt=0.05):
    n = max(1, int(round(seconds / dt)))
    for _ in range(n):
        clock.t += dt
        li.poll_once()


def run_until(li, clock, pred, limit=60.0, dt=0.05):
    t0 = clock.t
    while not pred():
        assert clock.t - t0 < limit, "condition not reached"
        clock.t += dt
        li.poll_once()


@pytest.fixture
def sys_():
    clock = Clock()
    cfg = Config()
    li, sim = build_sim_system(cfg, clock=clock, seed=7)
    sim.noise_V_rtHz = 0.0                       # exact numbers for the maths tests
    events = []
    li._on_event = lambda lvl, msg: events.append((lvl, msg))
    li.start(poll=False)
    yield li, sim, clock, events
    li.shutdown()


# ---- start: adopt the phase, write the .ini settings --------------------------------------

def test_start_with_an_empty_ini_writes_nothing():
    clock = Clock()
    cfg = Config()
    li, sim = build_sim_system(cfg, clock=clock, seed=1)
    sim.gain, sim.tc, sim.ref = 3, 6, 1          # the "front panel" before we came
    sim.set_phase_deg(42.0)
    li.start(poll=False)
    try:
        assert sim.log == ["<", "T", "o"]       # no setting letter, and NO "m"
        assert (sim.gain, sim.tc, sim.ref) == (3, 6, 1)
        st = li.status()
        assert st.phase_deg == pytest.approx(42.0, abs=tables.DEG_PER_STEP)
        assert st.gain is None and st.time_constant is None and st.reference is None
        assert st.harmonic is None and not st.tc_known
        assert cfg.demod.gain == cfg.demod.time_constant == cfg.demod.reference == ""
    finally:
        li.shutdown()


def test_start_writes_the_ini_settings():
    """Lukas 2026-12-09: the Signaloc must not run on settings nobody knows,
    so the [demod] values are written at start and reported as known."""
    clock = Clock()
    cfg = Config()
    cfg.demod.gain, cfg.demod.time_constant, cfg.demod.reference = "9 dB", "64 ms", "2f"
    li, sim = build_sim_system(Config(), clock=clock, seed=1)   # sim powers on at defaults
    li.cfg = cfg
    sim.gain, sim.tc, sim.ref = 3, 6, 0          # the "front panel" before we came
    li.start(poll=False)
    try:
        assert "m" not in sim.log                # still no calibration at start
        assert (sim.gain, sim.tc, sim.ref) == (tables.gain_index("9 dB"),
                                               tables.tc_index("64 ms"),
                                               tables.ref_index("2f"))
        st = li.status()
        assert (st.gain, st.time_constant, st.reference) == ("9 dB", "64 ms", "2f")
        assert st.harmonic == 2 and st.tc_known
        assert cfg.demod.gain == "9 dB"          # cfg still mirrors the instrument
    finally:
        li.shutdown()


def test_start_writes_only_what_the_ini_names():
    clock = Clock()
    cfg = Config()
    cfg.demod.time_constant = "64 ms"            # gain and reference left empty
    li, sim = build_sim_system(Config(), clock=clock, seed=1)
    li.cfg = cfg
    events = []
    li._on_event = lambda lvl, msg: events.append((lvl, msg))
    sim.gain, sim.ref = 3, 1
    li.start(poll=False)
    try:
        assert (sim.gain, sim.ref) == (3, 1)
        st = li.status()
        assert st.time_constant == "64 ms" and st.gain is None and st.reference is None
        assert any(lvl == "warn" and "gain, reference not set" in msg
                   for lvl, msg in events)
    finally:
        li.shutdown()


def test_unknown_time_constant_waits_for_the_assumed_one(sys_):
    li, sim, clock, _ = sys_
    assumed = tables.TC_SECONDS[tables.tc_index(li.cfg.acquisition.assumed_time_constant)]
    assert assumed == 0.516
    st = li.status()
    assert st.tc_s == assumed
    assert st.settle_s == pytest.approx(filters.settle_time_s(0.516, 2, 99.0))
    li.set_time_constant("10 ms")
    st = li.status()
    assert st.tc_known and st.time_constant == "10 ms"
    assert st.settle_s == pytest.approx(filters.settle_time_s(0.010, 2, 99.0))


# ---- acquire: settle from the time constant (old bug #3) ----------------------------------

def test_old_bug_3_a_fixed_delay_reads_an_unsettled_value_acquire_does_not(sys_):
    li, sim, clock, _ = sys_
    li.set_gain("0 dB")
    li.set_reference("1f")
    li.set_time_constant("516 ms")
    run(li, clock, 10.0)                         # settled on the old signal (20 mV)
    sim.set_signal(0.050)                        # step to 50 mV
    n = li.acquire()

    # The OLD way: sleep 0.2 s, then take whatever the next 100 ms poll gives.
    run(li, clock, 0.3, dt=0.1)
    old_reading = li.status().live["r"]
    assert old_reading < 0.030                   # mid-way: 40 % off

    run_until(li, clock, lambda: not li.status().acquiring)
    smp = li.get_sample()
    assert smp["acq_id"] == n
    assert smp["r"] == pytest.approx(0.050, rel=0.011)    # 99 % settled
    assert smp["settle_s"] == pytest.approx(filters.settle_time_s(0.516, 2, 99.0))
    assert smp["time_constant"] == "516 ms" and smp["tc_known"] is True


def test_acquire_waits_the_settle_time_and_no_less(sys_):
    li, sim, clock, _ = sys_
    li.set_time_constant("64 ms")
    settle = li.settle_time_s()
    n = li.acquire()
    t0 = clock.t
    run_until(li, clock, lambda: not li.status().acquiring, dt=0.01)
    assert clock.t - t0 >= settle
    assert clock.t - t0 < settle + 0.03
    assert li.status().acq_id == n


def test_acquire_id_and_flag_change_together(sys_):
    li, sim, clock, _ = sys_
    li.set_time_constant("2 ms")
    n1 = li.acquire()
    st = li.status()
    assert st.acq_id == n1 and st.acquiring
    run_until(li, clock, lambda: not li.status().acquiring)
    n2 = li.acquire()
    st = li.status()
    assert st.acq_id == n2 == n1 + 1 and st.acquiring
    assert st.sample["acq_id"] == n1             # the old sample until the new one is done


def test_averaging_over_time_constants(sys_):
    li, sim, clock, _ = sys_
    li.cfg.acquisition.average_tc = 5.0
    li.set_time_constant("64 ms")
    li.acquire()
    run_until(li, clock, lambda: not li.status().acquiring)
    smp = li.get_sample()
    assert smp["avg_s"] == pytest.approx(5 * 0.064)
    assert smp["n_avg"] >= 6


def test_an_overload_anywhere_in_the_window_taints_the_sample(sys_):
    li, sim, clock, _ = sys_
    li.set_gain("15 dB")
    li.set_time_constant("10 ms")
    run(li, clock, 1.0)
    li.acquire()
    sim.set_signal(1.0)                          # far over the converter
    clock.t += 0.01
    li.poll_once()
    assert li.status().overload
    sim.set_signal(0.010)
    run_until(li, clock, lambda: not li.status().acquiring)
    assert li.get_sample()["overload"] is True
    li.acquire()
    run_until(li, clock, lambda: not li.status().acquiring)
    assert li.get_sample()["overload"] is False


def test_old_bug_4_no_reference_is_reported_as_such(sys_):
    li, sim, clock, _ = sys_
    li.set_time_constant("2 ms")
    sim.ref_present = False
    run(li, clock, 0.2)
    st = li.status()
    assert not st.ref_ok and math.isnan(st.ref_freq_Hz)
    li.acquire()
    run_until(li, clock, lambda: not li.status().acquiring)
    assert math.isnan(li.get_sample()["freq_Hz"])
    sim.ref_present = True
    run(li, clock, 0.2)
    assert li.status().ref_ok
    assert li.status().ref_freq_Hz == pytest.approx(50e3, rel=1e-4)


def test_two_f_detects_the_second_harmonic(sys_):
    li, sim, clock, _ = sys_
    li.set_time_constant("10 ms")
    li.set_gain("0 dB")
    li.set_reference("2f")
    run(li, clock, 1.0)
    st = li.status()
    assert st.live["r"] == pytest.approx(sim.amp_2f_V, rel=1e-3)
    assert st.harmonic == 2
    assert st.detect_freq_Hz == pytest.approx(2 * st.ref_freq_Hz)


# ---- phase, autophase, calibrate --------------------------------------------------------

def test_set_phase_rotates_x_and_y(sys_):
    li, sim, clock, _ = sys_
    li.set_time_constant("2 ms")
    li.set_gain("0 dB")
    li.set_reference("1f")
    li.set_phase(sim.theta_1f_deg)               # signal straight onto +X
    run(li, clock, 0.5)
    live = li.status().live
    assert live["x"] == pytest.approx(sim.amp_1f_V, rel=1e-3)
    assert abs(live["y"]) < 1e-4
    li.set_phase(400.0)                          # wrapped into one turn: 40 deg
    assert li.status().phase_deg == pytest.approx(40.0, abs=tables.DEG_PER_STEP)
    with pytest.raises(ValueError):
        li.set_phase(float("nan"))


@pytest.mark.parametrize("theta_signal", [35.0, 150.0, -100.0, 179.0])
def test_autophase_puts_the_signal_on_plus_x(sys_, theta_signal):
    li, sim, clock, _ = sys_
    li.set_time_constant("32 ms")
    li.set_reference("1f")
    sim.set_signal(0.02, theta_signal)
    li.set_phase(-20.0)
    run(li, clock, 1.0)
    n = li.autophase()
    st = li.status()
    assert st.auto_busy and st.auto_id == n and st.auto_name == "autophase"
    run_until(li, clock, lambda: not li.status().auto_busy)
    run(li, clock, 0.5)
    live = li.status().live
    assert abs(live["y"]) < 0.02 * math.radians(1.0)     # Y ~ 0
    assert live["x"] > 0                                   # ... and on +X, not -X
    assert abs(live["theta_deg"]) < 1.0
    assert "FAILED" not in li.status().auto_note


class _OtherConvention(SimulatedSignaloc):
    """An instrument whose phase rotates the result the OTHER way round."""

    def _target(self):
        import cmath
        amp, th = self.amp_1f_V, self.theta_1f_deg
        phase = tables.phase_angle_deg(self.px, self.pxcal)
        return amp * cmath.exp(1j * math.radians(th + phase))


def test_autophase_finds_the_other_sign_convention_itself():
    clock = Clock()
    sim = _OtherConvention(clock=clock, seed=1)
    sim.noise_V_rtHz = 0.0
    li = SignalocLockIn(sim, Config(), clock=clock)
    events = []
    li._on_event = lambda lvl, msg: events.append((lvl, msg))
    li.start(poll=False)
    try:
        li.set_time_constant("10 ms")
        run(li, clock, 0.5)
        li.autophase()
        run_until(li, clock, lambda: not li.status().auto_busy)
        run(li, clock, 0.5)
        live = li.status().live
        assert abs(live["theta_deg"]) < 1.0 and live["x"] > 0
        assert li._phase_sign == -1              # remembered for next time
        assert any("opposite phase convention" in m for _, m in events)
    finally:
        li.shutdown()


def test_autophase_with_no_signal_changes_nothing(sys_):
    li, sim, clock, _ = sys_
    li.set_time_constant("2 ms")
    sim.ref_present = False                      # no reference: X = Y = 0
    run(li, clock, 0.2)
    before = li.status().phase_deg
    li.autophase()
    run_until(li, clock, lambda: not li.status().auto_busy)
    assert li.status().phase_deg == before
    assert "no signal" in li.status().auto_note


def test_calibrate_is_explicit_and_the_brain_waits_without_querying(sys_):
    li, sim, clock, events = sys_
    li.set_time_constant("10 ms")
    assert "m" not in sim.log
    n = li.calibrate()
    assert sim.log[-1] == "m"
    with pytest.raises(ValueError, match="calibrate is running"):
        li.set_gain("3 dB")                      # no settings mid-calibration
    with pytest.raises(ValueError):
        li.acquire()
    # the sim raises TimeoutError on any query while it calibrates: the brain
    # must not ask, so no hardware error may appear
    run_until(li, clock, lambda: not li.status().auto_busy, dt=0.02)
    assert li.status().hw_error == ""
    assert not any(lvl == "error" for lvl, _ in events)
    assert li.status().auto_id == n and "calibrated" in li.status().auto_note


def test_actions_refused_during_an_acquisition(sys_):
    li, sim, clock, _ = sys_
    li.acquire()
    with pytest.raises(ValueError, match="acquisition is running"):
        li.autophase()


# ---- config ----------------------------------------------------------------------------

def test_apply_config_writes_only_given_and_different_settings(sys_):
    li, sim, clock, events = sys_
    n0 = len(sim.log)
    li.cfg.acquisition.average_tc = 2.0          # not an instrument setting
    li.apply_config()
    assert sim.log[n0:] == []
    li.cfg.demod.gain = "AC 9 dB"                # normalised to "9 dB", written as "L"
    li.cfg.demod.time_constant = "18ms"
    li.apply_config()
    assert sim.log[n0:] == ["L", "W"]
    assert li.status().gain == "9 dB" and li.status().time_constant == "18 ms"
    li.apply_config()                            # nothing differs now
    assert sim.log[n0:] == ["L", "W"]


def test_a_bad_ini_value_falls_back_with_a_warning():
    clock = Clock()
    cfg = Config()
    cfg.demod.gain = "11 dB"
    cfg.acquisition.assumed_time_constant = "forever"
    cfg.demod.filter_order = 0
    li, sim = build_sim_system(cfg, clock=clock)
    events = []
    li._on_event = lambda lvl, msg: events.append((lvl, msg))
    li.start(poll=False)
    try:
        assert cfg.acquisition.assumed_time_constant == "516 ms"
        assert cfg.demod.filter_order == 1
        assert sum(lvl == "warn" for lvl, _ in events) >= 2
    finally:
        li.shutdown()


def test_status_and_shutdown(sys_):
    li, sim, clock, events = sys_
    li.shutdown()
    assert not li.status().connected and not sim.is_open
    li.shutdown()                                # twice is fine
