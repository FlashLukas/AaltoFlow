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
    assert any("meter's keys" in msg for _l, msg in events)
    assert getattr(sim, "range_sets", 0) == 0           # starting sets no range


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


# ---- field factor (Lukas, 2026-12-03: probe off the magnet's centre) ---------

def test_field_factor_scales_every_reported_field_but_not_the_meters_own():
    m, sim, _, _ = _meter(field_mT=2.0, readings=2)
    m.cfg.calibration.field_factor = 1.5
    m.apply_config()
    m.poll_once()
    s = m.status()
    assert s.field_factor == 1.5
    assert s.field_mT == pytest.approx(3.0)
    assert s.measured_field_mT == pytest.approx(3.0)   # the field-source key too
    assert s.meter_field_mT == pytest.approx(2.0)      # what the probe reads
    assert s.value == pytest.approx(0.002) and s.unit == "T"   # the display is untouched
    m.acquire()
    m.poll_once(); m.poll_once()
    smp = m.status().sample
    assert smp["field_mT"] == pytest.approx(3.0) and smp["field_factor"] == 1.5


def test_a_changed_factor_is_logged_and_flags_a_running_acquisition():
    m, sim, _, events = _meter(readings=3)
    m.acquire()
    m.poll_once()
    m.cfg.calibration.field_factor = 2.0
    m.apply_config()
    m.poll_once(); m.poll_once()
    assert "settings changed" in m.status().sample["flag"]
    assert any(lvl == "warn" and "field factor 1 -> 2" in msg for lvl, msg in events)


@pytest.mark.parametrize("bad", [float("nan"), 0.0, -1.0, "abc", None])
def test_a_nonsense_factor_is_refused_and_the_old_one_kept(bad):
    m, *_ = _meter()
    m.cfg.calibration.field_factor = 1.25
    m.apply_config()
    m.cfg.calibration.field_factor = bad
    m.apply_config()
    assert m.field_factor() == 1.25 and m.cfg.calibration.field_factor == 1.25


def test_factor_is_clamped_to_the_limits():
    m, *_ = _meter()
    m.cfg.calibration.field_factor = 1e6
    m.apply_config()
    assert m.field_factor() == m.cfg.limits.field_factor_max


def test_factor_from_the_ini_is_used_from_the_start_and_saved_on_apply(tmp_path):
    from gm08.config import Config
    path = tmp_path / "gm08.ini"
    cfg = Config()
    cfg.calibration.field_factor = 1.2
    cfg.save(str(path))
    m = Gaussmeter(SimulatedGM08(field_mT=1.0, noise_mT=0.0), Config.load(str(path)),
                   config_path=str(path))
    m.start(poll=False)
    try:
        m.poll_once()
        assert m.status().field_mT == pytest.approx(1.2)
        m.cfg.calibration.field_factor = 0.8
        m.apply_config()
        assert Config.load(str(path)).calibration.field_factor == 0.8
    finally:
        m.shutdown()


# ---- zero offset, one per range (Lukas, 2026-12-04) ----------------------------

def test_offset_of_the_readings_range_is_subtracted_before_the_factor():
    m, sim, _, _ = _meter(field_mT=2.0, readings=2, range_index=1)
    m.cfg.calibration.offset_range1_mT = 0.5
    m.cfg.calibration.offset_range2_mT = 0.25
    m.cfg.calibration.field_factor = 2.0
    m.apply_config()
    m.poll_once()
    s = m.status()
    assert s.field_offset_mT == 0.5
    assert s.field_mT == pytest.approx((2.0 - 0.5) * 2.0)
    assert s.measured_field_mT == pytest.approx(3.0)
    assert s.meter_field_mT == pytest.approx(2.0)          # the meter's own, untouched
    assert s.offsets_mT == [0.0, 0.5, 0.25, 0.0]
    sim.range_index = 2                                    # another range, its own offset
    m.poll_once()
    assert m.status().field_mT == pytest.approx((2.0 - 0.25) * 2.0)
    m.acquire()
    m.poll_once(); m.poll_once()
    assert m.status().sample["field_offset_mT"] == 0.25


def test_no_offset_in_ac_mode():
    m, sim, _, _ = _meter(field_mT=2.0, mode=2)            # AC
    m.cfg.calibration.offset_range1_mT = 0.5
    m.apply_config()
    m.poll_once()
    assert m.status().field_offset_mT == 0.0
    assert m.status().field_mT == pytest.approx(2.0)
    with pytest.raises(ValueError, match="DC mode"):
        m.acquire_offset()


def test_acquire_offset_stores_the_mean_for_the_current_range_and_saves(tmp_path):
    clock = Clock()
    path = tmp_path / "gm08.ini"
    sim = TimedSim(clock, seed=1, field_mT=0.2, noise_mT=0.0, range_index=1)
    cfg = Config()
    cfg.calibration.offset_readings = 4
    cfg.calibration.field_factor = 3.0
    m = Gaussmeter(sim, cfg, clock=clock, config_path=str(path))
    events = []
    m._on_event = lambda lvl, msg: events.append((lvl, msg))
    m.start(poll=False)
    assert m.acquire_offset() == 4
    assert m.status().offset_busy
    for _ in range(3):
        m.poll_once()
    assert m.status().offset_busy and m.status().offset_progress == pytest.approx(0.75)
    m.poll_once()
    s = m.status()
    assert not s.offset_busy
    assert s.offsets_mT[1] == pytest.approx(0.2) and s.offsets_mT[0] == 0.0
    assert m.cfg.calibration.offset_range1_mT == pytest.approx(0.2)
    m.poll_once()
    assert m.status().field_mT == pytest.approx(0.0, abs=1e-9)   # zeroed
    assert Config.load(str(path)).calibration.offset_range1_mT == pytest.approx(0.2)
    assert any("zero offset of range 1" in msg for _, msg in events)
    assert sim.queries >= 0 and getattr(sim, "range_sets", 0) == 0   # nothing sent


def test_acquire_offset_restarts_when_auto_range_steps():
    m, sim, _, _ = _meter(field_mT=0.1, range_index=0)
    m.cfg.calibration.offset_readings = 3
    m.acquire_offset()
    m.poll_once(); m.poll_once()                 # two on range 0
    sim.range_index = 3                          # the meter moved on
    m.poll_once(); m.poll_once()
    assert m.status().offset_busy                # range 3 has only two so far
    m.poll_once()
    s = m.status()
    assert not s.offset_busy
    assert s.offsets_mT[3] == pytest.approx(0.1) and s.offsets_mT[0] == 0.0


def test_acquire_offset_refuses_a_field_that_is_not_zero_and_overload():
    m, sim, _, events = _meter(field_mT=80.0, range_index=1)
    m.cfg.calibration.offset_readings = 2
    m.acquire_offset()
    m.poll_once(); m.poll_once()
    assert not m.status().offset_busy and m.status().offsets_mT == [0.0] * 4
    assert any("NOT taken" in msg and "zero field" in msg for _, msg in events)
    sim.field_mT, sim.range_index = 50.0, 3        # 50 mT on the 3 mT range: overload
    m.acquire_offset()
    m.poll_once()
    assert not m.status().offset_busy and m.status().offsets_mT == [0.0] * 4
    with pytest.raises(ValueError, match="not connected"):
        m.shutdown(); m.acquire_offset()


def test_acquire_offset_twice_at_once_is_refused():
    m, *_ = _meter()
    m.acquire_offset()
    with pytest.raises(ValueError, match="already"):
        m.acquire_offset()


@pytest.mark.parametrize("bad", [float("nan"), 1e3, "abc", None])
def test_a_nonsense_offset_is_refused_and_the_old_one_kept(bad):
    m, *_ = _meter()
    m.cfg.calibration.offset_range2_mT = -0.06
    m.apply_config()
    m.cfg.calibration.offset_range2_mT = bad
    m.apply_config()
    assert m.offsets_mT()[2] == -0.06 and m.cfg.calibration.offset_range2_mT == -0.06


def test_a_changed_offset_flags_a_running_acquisition():
    m, sim, _, events = _meter(readings=3)
    m.acquire()
    m.poll_once()
    m.cfg.calibration.offset_range1_mT = 0.1
    m.apply_config()
    m.poll_once(); m.poll_once()
    assert "settings changed" in m.status().sample["flag"]
    assert any("zero offset of range 1" in msg for _, msg in events)


# ---- the one meter setting: the range (Lukas, 2026-12-03) ---------------------

@pytest.mark.parametrize("ask, want", [("auto", "auto"), (0, "0"), ("3", "3"),
                                       (2.0, "2"), (4, "auto")])
def test_set_range_is_read_back_with_the_next_reading(ask, want):
    m, sim, _, events = _meter(field_mT=0.5)
    assert m.set_range(ask) == want
    m.poll_once()
    s = m.status()
    assert s.range_setting == want
    assert s.auto_range is (want == "auto")
    assert any("range set to" in msg for _l, msg in events)


@pytest.mark.parametrize("bad", ["5", -1, "fine", None, 1.5])
def test_a_bad_range_is_refused_and_nothing_is_sent(bad):
    m, sim, *_ = _meter()
    with pytest.raises(ValueError):
        m.set_range(bad)
    assert getattr(sim, "range_sets", 0) == 0


def test_a_range_change_during_an_acquisition_flags_the_sample():
    m, sim, *_ = _meter(readings=3)
    m.acquire()
    m.poll_once()
    m.set_range("2")
    m.poll_once(); m.poll_once()
    assert "settings changed" in m.status().sample["flag"]


def test_set_range_when_not_connected_is_refused():
    m, *_ = _meter()
    m.shutdown()
    with pytest.raises(ValueError):
        m.set_range("1")
