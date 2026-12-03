"""Front-panel changes AFTER start reach the GUI, the log and the scan snapshot
(Lukas, 2026-12-03).

The settings are set up by hand before a measurement, maybe after the service
started. So the brain re-reads every setting every [hardware] settings_poll_s
while idle (not while measuring), and get_config -- which a scan stores in
its file -- always reads fresh. Reads only: nothing is ever written.
"""

import time

import pytest

from sr830 import tables
from sr830.config import Config
from sr830.sim_system import build_sim_system
from test_adopt import SETTERS


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def rig():
    clock = FakeClock()
    cfg = Config()
    cfg.demod.time_constant = "3 ms"          # short, so an acquisition ends fast
    li, sim = build_sim_system(cfg, clock=clock, seed=1)
    sim.noise_V_rtHz = 0.0
    sim.drift = 0.0
    events = []
    li._on_event = lambda lvl, msg: events.append((lvl, msg))
    li.start(poll=False)
    yield li, sim, clock, events
    li.shutdown()


def _idle(li, clock, seconds, step=0.05):
    end = clock.t + seconds
    while clock.t < end:
        clock.t += step
        li.poll_once()


def _changed(events):
    return [m for lvl, m in events if "front panel changed" in m]


def test_idle_reread_picks_up_a_front_panel_change(rig):
    li, sim, clock, events = rig
    period = li.cfg.hardware.settings_poll_s
    old = li.status().sensitivity
    sim.sens = 26                             # 1 V, turned at the front panel
    sim.tc = 10                               # 1 s
    _idle(li, clock, period * 0.5)
    assert li.status().sensitivity == old     # not yet: once per period
    _idle(li, clock, period * 0.6)
    s = li.status()
    assert s.sensitivity == tables.SENS_LABELS_V[26] and s.time_constant == "1 s"
    assert li.cfg.demod.sensitivity == tables.SENS_LABELS_V[26]   # -> get_config
    msgs = _changed(events)
    assert len(msgs) == 1
    assert f"sensitivity {old} -> {tables.SENS_LABELS_V[26]}" in msgs[0]
    assert "time constant 3 ms -> 1 s" in msgs[0]
    # nothing new: no more log lines
    _idle(li, clock, period * 3)
    assert len(_changed(events)) == 1


def test_no_reread_while_measuring(rig):
    li, sim, clock, events = rig
    period = li.cfg.hardware.settings_poll_s
    _idle(li, clock, period * 1.5)            # one idle re-read happened
    sim.sens = 26
    li.acquire()
    while li.status().acquiring:
        clock.t += 0.005
        li.poll_once()
    assert not _changed(events)
    # a scan's next point comes within a few seconds: still left alone ...
    _idle(li, clock, period * 0.9)
    assert not _changed(events)
    # ... a quiet period after the last acquisition, it is read again
    _idle(li, clock, period * 1.2)
    assert len(_changed(events)) == 1


def test_refresh_reads_only_and_warns_about_limits_once(rig):
    li, sim, clock, events = rig
    writes = []
    for name in SETTERS:
        setattr(sim, name, lambda *a, _n=name, **k: writes.append(_n))
    li.cfg.limits.aux_out_max_V = 2.0         # a narrow envelope from the .ini
    sim.aux_out = [0.0, 0.0, 0.0, 5.0]        # set at the front panel, outside it
    for _ in range(3):
        li.refresh_settings()
    assert writes == []
    assert li.cfg.aux_out.get(3) == pytest.approx(5.0)    # adopted, not clamped
    warns = [m for lvl, m in events if "outside [limits]" in m]
    assert len(warns) == 1 and "AUX OUT 4" in warns[0]    # once, not every re-read


def test_refresh_is_skipped_while_an_acquisition_runs(rig):
    li, sim, clock, events = rig
    li.acquire()
    sim.sens = 26
    assert li.refresh_settings() == []
    assert li.status().sensitivity != tables.SENS_LABELS_V[26]


def test_get_config_over_the_wire_reads_fresh():
    """The scan snapshot path: get_config must return what the SR830 holds
    NOW, even right after a front-panel change (no waiting for the period)."""
    pytest.importorskip("zmq")
    from sr830.net.client import Sr830Client
    from sr830.net.service import Sr830Service

    cfg = Config()
    cfg.hardware.settings_poll_s = 0.0        # periodic re-read off: get_config alone
    li, sim = build_sim_system(cfg, seed=3)
    svc = Sr830Service(li, host="127.0.0.1", cmd_port=17210, pub_port=17211,
                       status_hz=20.0)
    svc.start()
    cli = Sr830Client(host="127.0.0.1", cmd_port=17210, pub_port=17211, timeout_ms=2000)
    try:
        time.sleep(0.3)
        sim.sens = 26
        sim.tc = 12                           # 10 s
        c = cli.get_config()
        assert c.demod.sensitivity == tables.SENS_LABELS_V[26]
        assert c.demod.time_constant == "10 s"
    finally:
        cli.shutdown()
        svc.stop()
        time.sleep(0.2)
