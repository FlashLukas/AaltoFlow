"""The SR830 ROUNDS what it is sent, and the idle re-read must not take that
rounding for a front-panel change (the rounded-echo audit, 2026-12-03).

The Lake Shore 331 hung an overnight scan for hours: the box stored 104.40 K
for a requested 104.408 K, the service re-read it and reported 104.4, and the
scan -- waiting for the echo of 104.408 -- never moved on. The SR830 brain had
the same pattern: refresh_settings (every settings_poll_s while idle) copied
FREQ? into the setpoint, and FREQ keeps 5 digits (12345.67 -> 12346 Hz). A
scan stepping the frequency, with a pause of more than settings_poll_s
before a point (a magnet ramp), then waited out its whole settle timeout.

Second, a lost update: a setter wrote the setpoint BEFORE taking _hw, so a
re-read holding _hw at that moment put the OLD value back over the new one.
"""

import threading
import time

import pytest

from sr830.config import Config
from sr830.lockin import _freq_count, _phase_apart
from sr830.sim_system import build_sim_system


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def rig():
    clock = FakeClock()
    li, sim = build_sim_system(Config(), clock=clock, seed=1)
    sim.noise_V_rtHz = 0.0
    sim.drift = 0.0
    events = []
    li._on_event = lambda lvl, msg: events.append((lvl, msg))
    li.start(poll=False)
    yield li, sim, clock, events
    li.shutdown()


def _idle_past_a_reread(li, clock):
    """Stay idle long enough for the periodic re-read to run (twice)."""
    end = clock.t + 2.5 * float(li.cfg.hardware.settings_poll_s)
    while clock.t < end:
        clock.t += 0.05
        li.poll_once()


def _changed(events):
    return [m for _, m in events if "front panel changed" in m]


def test_a_frequency_the_sr830_rounds_is_still_ours(rig):
    li, sim, clock, events = rig
    li.set_frequency(12345.67)
    assert sim.osc_hz == 12346.0                 # the box kept 5 digits
    _idle_past_a_reread(li, clock)
    # the setpoint a scan waits for (settle echoes freq_set_Hz) is OURS
    assert li.status().freq_set_Hz == 12345.67
    assert li.cfg.reference.frequency_Hz == 12345.67
    assert not _changed(events)


def test_a_real_front_panel_frequency_change_is_still_adopted(rig):
    li, sim, clock, events = rig
    li.set_frequency(12345.67)
    _idle_past_a_reread(li, clock)
    sim.osc_hz = 12400.0                          # someone turns the knob
    _idle_past_a_reread(li, clock)
    assert li.status().freq_set_Hz == 12400.0
    assert len(_changed(events)) == 1


def test_minus_180_deg_is_the_same_phase_as_plus_180(rig):
    li, sim, clock, events = rig
    li.set_phase(-180.0)
    assert sim.phase_deg == 180.0                 # PHAS? folds -180 to +180
    _idle_past_a_reread(li, clock)
    assert li.status().phase_set_deg == -180.0
    assert not _changed(events)


def test_a_real_front_panel_phase_change_is_still_adopted(rig):
    li, sim, clock, events = rig
    li.set_phase(10.0)
    sim.phase_deg = 10.5
    _idle_past_a_reread(li, clock)
    assert li.status().phase_set_deg == 10.5


def test_a_reread_cannot_undo_a_setpoint_set_during_it(rig):
    """The lost update: refresh_settings holds _hw while it reads the box;
    a set_frequency arriving then must win, not be overwritten by the OLD
    reading."""
    li, sim, clock, events = rig
    li.set_frequency(1000.0)
    real_read_state = sim.read_state
    setter = threading.Thread(target=li.set_frequency, args=(2000.0,))

    def slow_read_state():
        st = real_read_state()                    # the box still says 1000 Hz
        setter.start()                            # a scan point arrives now
        time.sleep(0.2)                           # ... while we hold _hw
        return st

    sim.read_state = slow_read_state
    li.refresh_settings()
    sim.read_state = real_read_state
    setter.join(5.0)
    assert not setter.is_alive()
    li.poll_once()
    assert sim.osc_hz == 2000.0                   # the box got it ...
    assert li.status().freq_set_Hz == 2000.0      # ... and the echo says so


def test_rounding_allowances():
    assert _freq_count(12345.67) == 1.0           # 5 digits
    assert _freq_count(102000.0) == 10.0
    assert _freq_count(1.2345) == pytest.approx(1e-4)
    assert _freq_count(0.001) == pytest.approx(1e-4)   # the 0.1 mHz floor
    assert _phase_apart(-180.0, 180.0) == 0.0
    assert _phase_apart(179.99, -179.99) == pytest.approx(0.02)
