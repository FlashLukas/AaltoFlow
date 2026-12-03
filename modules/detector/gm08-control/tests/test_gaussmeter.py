"""The brain (gaussmeter.py) against the simulator: live readings, the
scan-safe acquisition, following settings changed on the meter's keys, and
hardware errors. Driven by hand (start(poll=False) + poll_once()) with a fake
clock, so nothing here waits."""

import math

import pytest

from gm08.backends.base import Gm08Backend
from gm08.backends.sim import SimulatedGM08
from gm08.config import Config
from gm08.gaussmeter import Gaussmeter


class Clock:
    """A clock the test moves: every reading 'takes' `step` seconds."""

    def __init__(self, step=0.27):
        self.t, self.step = 1000.0, step

    def __call__(self):
        return self.t

    def advance(self, dt):
        self.t += dt


class TimedSim(SimulatedGM08):
    """A reading takes clock.step on the fake clock (start and end differ)."""

    def __init__(self, clock, **kw):
        super().__init__(clock=clock, **kw)
        self._c = clock

    def read_reading(self):
        r = super().read_reading()
        self._c.advance(self._c.step)
        return r


def _meter(settle_s=0.0, readings=3, **sim_kw):
    clock = Clock()
    cfg = Config()
    cfg.acquisition.settle_s = settle_s
    cfg.acquisition.readings = readings
    sim_kw.setdefault("noise_mT", 0.0)
    sim = TimedSim(clock, seed=1, **sim_kw)
    m = Gaussmeter(sim, cfg, clock=clock)
    events = []
    m._on_event = lambda lvl, msg: events.append((lvl, msg))
    m.start(poll=False)
    return m, sim, clock, events


def test_simulator_satisfies_the_protocol():
    assert isinstance(SimulatedGM08(), Gm08Backend)


def test_start_reads_probe_and_mode_and_sends_nothing():
    m, sim, _, events = _meter()
    s = m.status()
    assert s.connected and s.probe == "T" and s.probe_desc == "Hall transverse"
    assert s.mode == "dc" and s.quantity == "DC field"
    assert any("read only" in msg for _l, msg in events)


def test_live_reading_in_mT_with_the_meters_own_view():
    m, sim, _, _ = _meter(field_mT=1.0)
    m.poll_once()
    s = m.status()
    assert s.field_mT == pytest.approx(1.0)
    assert s.measured_field_mT == pytest.approx(1.0)
    assert (s.raw, s.range, s.unit) == (10, 1, "T")
    assert s.value == pytest.approx(0.001)
    assert s.resolution_mT == pytest.approx(0.1)
    assert s.read_ms == pytest.approx(270.0)
    assert s.readings == 1


def test_units_changed_on_the_keys_do_not_change_the_field_in_mT():
    m, sim, _, _ = _meter(field_mT=1.0)
    m.poll_once()
    sim.units = 1                                   # gauss on the display
    m.poll_once()
    s = m.status()
    assert s.unit == "G" and s.value == pytest.approx(10.0)
    assert s.field_mT == pytest.approx(1.0)


def test_auto_range_follows_the_field():
    m, sim, _, _ = _meter(field_mT=0.05, auto_range=True)
    m.poll_once()
    s = m.status()
    assert s.auto_range is True and s.range == 3     # finest range
    assert s.field_mT == pytest.approx(0.05, abs=1e-3)
    sim.field_mT = 500.0
    m.poll_once()
    s = m.status()
    assert s.range < 3 and s.field_mT == pytest.approx(500.0, rel=0.01)


def test_overload_is_flagged_and_never_a_valid_measurement():
    m, sim, _, _ = _meter(field_mT=5000.0, range_index=3)   # 5 T on the 1 uT/count range
    m.poll_once()
    s = m.status()
    assert s.flag == "overload"
    assert math.isnan(s.measured_field_mT)


def test_mode_changed_on_the_keys_is_followed_and_logged():
    m, sim, clock, events = _meter()
    m.poll_once()
    sim.mode = 2                                     # AC
    clock.advance(m.cfg.hardware.sync_s + 0.1)
    m.poll_once()
    s = m.status()
    assert s.mode == "ac" and s.quantity == "AC field"
    assert math.isnan(s.measured_field_mT)           # not a DC field: no field-source value
    assert any(lvl == "warn" and "AC mode" in msg for lvl, msg in events)


def test_probe_swap_is_seen_on_reread():
    m, sim, _, _ = _meter()
    sim.probe_code = 0x6C54                          # 'lT'
    m.reread_probe()
    s = m.status()
    assert s.probe == "lT" and "low-field" in s.probe_desc


def test_acquire_averages_fresh_readings():
    m, sim, clock, _ = _meter(readings=4)
    n = m.acquire()
    assert m.status().acquiring and m.status().acq_id == n
    for _ in range(4):
        m.poll_once()
    s = m.status()
    assert not s.acquiring and s.acq_id == n
    assert s.sample["acq_id"] == n and s.sample["n"] == 4
    assert s.sample["field_mT"] == pytest.approx(1.0)
    assert s.sample["std_mT"] == pytest.approx(0.0, abs=1e-12)
    assert s.sample["quantity"] == "DC field" and s.sample["flag"] == ""


def test_readings_inside_the_settling_wait_do_not_count():
    m, sim, clock, _ = _meter(settle_s=1.0, readings=2)
    m.acquire()
    m.poll_once()                    # starts at t0+0: too early
    m.poll_once()                    # +0.27
    m.poll_once()                    # +0.54
    m.poll_once()                    # +0.81
    assert m.status().acquiring and m.status().acq_progress == 0.0
    m.poll_once()                    # +1.08: counts
    m.poll_once()                    # +1.35: counts -> done
    s = m.status()
    assert not s.acquiring and s.sample["n"] == 2


def test_a_field_step_before_the_trigger_does_not_leak_in():
    m, sim, clock, _ = _meter(readings=2)
    for _ in range(3):
        m.poll_once()                # old field, before the trigger
    sim.field_mT = 3.0
    m.acquire()
    m.poll_once(); m.poll_once()
    assert m.status().sample["field_mT"] == pytest.approx(3.0)


def test_a_setting_changed_during_an_acquisition_flags_the_sample():
    m, sim, clock, _ = _meter(readings=3)
    m.acquire()
    m.poll_once()
    sim.mode = 1
    m.reread_probe()
    m.poll_once(); m.poll_once()
    assert "settings changed" in m.status().sample["flag"]


def test_overloaded_readings_finish_the_acquisition_with_nan():
    m, sim, _, _ = _meter(field_mT=5000.0, range_index=3, readings=2)
    m.acquire()
    m.poll_once(); m.poll_once()
    s = m.status()
    assert not s.acquiring
    assert math.isnan(s.sample["field_mT"]) and s.sample["flag"] == "overload"


def test_set_acquisition_clamps_and_refuses_nonsense():
    m, *_ = _meter()
    m.set_acquisition(readings=10_000)
    assert m.cfg.acquisition.readings == m.cfg.limits.readings_max
    m.set_acquisition(settle_s=-3)
    assert m.cfg.acquisition.settle_s == 0.0
    m.set_acquisition(readings=5, settle_s=0.7)
    assert (m.cfg.acquisition.readings, m.cfg.acquisition.settle_s) == (5, 0.7)
    with pytest.raises(ValueError):
        m.set_acquisition(settle_s=float("nan"))
    with pytest.raises(ValueError):
        m.set_acquisition()


def test_unplugged_meter_shows_hw_error_and_recovers():
    m, sim, _, events = _meter()
    m.poll_once()
    sim.present = False
    m.poll_once()
    s = m.status()
    assert "unplugged" in s.hw_error and math.isnan(s.measured_field_mT)
    sim.present = True
    m.poll_once()
    assert m.status().hw_error == ""
    assert any("recovered" in msg for _l, msg in events)


def test_acquire_when_not_connected_is_refused():
    m, *_ = _meter()
    m.shutdown()
    with pytest.raises(ValueError):
        m.acquire()
    assert m.status().connected is False
    m.shutdown()                                     # twice is harmless


def test_a_failing_start_closes_the_backend():
    class Bad(SimulatedGM08):
        def read_probe(self):
            raise OSError("no answer")
    sim = Bad()
    with pytest.raises(OSError):
        Gaussmeter(sim, Config()).start(poll=False)
    assert sim._open is False


def test_apply_config_clamps_only():
    m, *_ = _meter()
    m.cfg.acquisition.readings = 0
    m.cfg.hardware.poll_hz = 1000.0
    m.apply_config()
    assert m.cfg.acquisition.readings == m.cfg.limits.readings_min
    assert m.cfg.hardware.poll_hz == 50.0


def test_acquire_timeout_covers_settling_and_readings():
    m, *_ = _meter(settle_s=2.0, readings=10)
    assert m.acquire_timeout_s() == pytest.approx(m.cfg.acquisition.timeout_s + 2.0 + 5.0)


def test_polling_thread_runs_and_stops():
    import time
    cfg = Config()
    cfg.hardware.poll_hz = 50.0
    m = Gaussmeter(SimulatedGM08(), cfg)
    m.start()
    try:
        end = time.monotonic() + 2.0
        while m.status().readings < 3 and time.monotonic() < end:
            time.sleep(0.02)
        assert m.status().readings >= 3
    finally:
        m.shutdown()
