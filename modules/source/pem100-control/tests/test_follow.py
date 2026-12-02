"""Following the laser's wavelength (config.Follow; the suite's follow.py).

Lukas, MO PC, 2026-12-02: "I need them [the two PEMs] to follow superK
wavelength". Offline: the brain is tested with a FAKE follower; one test runs
the real Follower inside the brain against a fake laser status stream on
scratch ports.
"""

from __future__ import annotations

import json
import math
import threading
import time

import pytest
import zmq

from pem100.backends.sim import SimulatedPEM100
from pem100.config import Config, Sim
from pem100.follow import read_path, parse_source
from pem100.modulator import Modulator

PRE = Sim(wavelength_nm=532.0, retardation_waves=0.383, inhibited=False, delay_s=0.01)


class FakeFollower:
    """Stands in for follow.Follower: the test calls laser(nm) by hand."""

    made = []

    def __init__(self, source, formula, apply_fn, *, endpoint="", on_event=None):
        self.source, self.formula, self.endpoint = source, formula, endpoint
        self.apply = apply_fn
        self.x, self.t = None, None
        self.closed = False
        FakeFollower.made.append(self)

    def laser(self, nm):
        self.t = time.monotonic()
        if nm != self.x:
            self.x = nm
            self.apply(nm)              # formula "x"

    def sync(self):
        raise ValueError("superk did not answer")   # not up yet: followed when heard

    def state(self):
        return {"source": self.source, "formula": self.formula, "x": self.x,
                "target": self.x, "age_s": None if self.t is None else time.monotonic() - self.t,
                "error": ""}

    def close(self):
        self.closed = True


def _mod(follow=True):
    cfg = Config()
    cfg.hardware.settle_s = 0.05
    cfg.hardware.poll_s = 0.1
    cfg.follow.enabled = follow
    m = Modulator(SimulatedPEM100(PRE), cfg)
    m.events = []
    m._on_event = lambda lvl, msg: m.events.append((lvl, msg))
    FakeFollower.made.clear()
    m._make_follower = FakeFollower
    return m


def _wait(pred, timeout=3.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.01)
    return False


def test_the_default_source_is_superk_line_1():
    cfg = Config()
    assert cfg.follow.source == "superk.wavelength_nm.0" and cfg.follow.formula == "x"
    module, path = parse_source(cfg.follow.source)
    assert module == "superk" and path == ["wavelength_nm", 0]
    assert read_path({"wavelength_nm": [650.0, 810.0]}, path) == 650.0


def test_the_pem_follows_a_laser_change_and_says_so():
    m = _mod()
    m.start()
    try:
        fl = FakeFollower.made[-1]
        assert fl.source == "superk.wavelength_nm.0" and fl.endpoint == ""
        st = m.status()
        assert st.follow_enabled and not st.follow_ok           # not heard yet
        fl.laser(800.0)
        assert m.status().wavelength_target_nm == 800.0
        assert _wait(lambda: m.status().follow_ok)
        st = m.status()
        assert st.wavelength_nm == pytest.approx(800.0) and st.follow_laser_nm == 800.0
        assert st.follow_error == ""
        assert any("following superk.wavelength_nm.0: 800 nm" in msg for _, msg in m.events)
    finally:
        m.shutdown()
    assert FakeFollower.made[-1].closed                    # stopped with the service


def test_a_hand_set_wavelength_stays_until_the_laser_changes():
    m = _mod()
    m.start()
    try:
        fl = FakeFollower.made[-1]
        fl.laser(800.0)
        assert _wait(lambda: m.status().follow_ok)
        m.set_wavelength(632.8)                            # by hand
        assert _wait(lambda: not m.status().busy)
        fl.laser(800.0)                                    # the laser did NOT change
        assert m.status().wavelength_target_nm == 632.8    # the hand-set value stays
        assert not m.status().follow_ok                    # and says: not at the laser's
        fl.laser(850.0)                                    # the laser moves: follow again
        assert _wait(lambda: m.status().follow_ok)
        assert m.status().wavelength_nm == pytest.approx(850.0)
    finally:
        m.shutdown()


def test_outside_the_limits_is_not_followed_and_said_once():
    m = _mod()
    m.cfg.limits.wavelength_max_nm = 1000.0
    m.start()
    try:
        fl = FakeFollower.made[-1]
        fl.laser(1200.0)
        fl.x = None
        fl.laser(1200.0)                                   # heard again
        assert m.status().wavelength_target_nm == 532.0    # untouched
        warns = [msg for lvl, msg in m.events if lvl == "warn" and "not followed" in msg]
        assert len(warns) == 1
    finally:
        m.shutdown()


def test_switching_following_off_and_on():
    m = _mod(follow=False)
    m.start()
    try:
        assert FakeFollower.made == []                     # off: no follower at all
        assert not m.status().follow_enabled
        m.set_follow(True)
        fl = FakeFollower.made[-1]
        fl.laser(780.0)
        assert _wait(lambda: m.status().follow_ok)
        m.set_follow(False)
        assert fl.closed and not m.status().follow_enabled
        assert m.status().wavelength_target_nm == 780.0    # left where it was
    finally:
        m.shutdown()


def test_a_follower_that_cannot_start_is_refused_and_not_left_on():
    m = _mod(follow=False)

    def no_endpoint(*a, **kw):
        raise ValueError("where does 'superk' listen? Start this service from Mission Control")
    m._make_follower = no_endpoint
    m.start()
    try:
        with pytest.raises(ValueError, match="where does 'superk' listen"):
            m.set_follow(True)
        st = m.status()
        assert not st.follow_enabled and "where does" in st.follow_error
    finally:
        m.shutdown()


def test_applying_unrelated_settings_keeps_the_follower():
    m = _mod()
    m.start()
    try:
        fl = FakeFollower.made[-1]
        m.cfg.hardware.poll_s = 0.2
        m.apply_config()
        assert FakeFollower.made[-1] is fl and not fl.closed   # not rebuilt
        m.cfg.follow.source = "superk.wavelength_nm.1"          # line 2
        m.apply_config()
        assert fl.closed and FakeFollower.made[-1].source.endswith(".1")
    finally:
        m.shutdown()


def test_the_real_follower_follows_a_laser_status_stream():
    # a fake laser service: PUB publishes superk-shaped status frames, REP
    # answers `status` (Follower.sync asks it once when following starts)
    cmd, pub_port = 29870, 29871
    ctx = zmq.Context.instance()
    pub = ctx.socket(zmq.PUB)
    pub.setsockopt(zmq.LINGER, 0)
    pub.bind(f"tcp://127.0.0.1:{pub_port}")
    rep = ctx.socket(zmq.REP)
    rep.setsockopt(zmq.LINGER, 0)
    rep.bind(f"tcp://127.0.0.1:{cmd}")
    laser = {"nm": 700.0}
    stop = threading.Event()

    def frame():
        return {"wavelength_nm": [laser["nm"], 810.0], "emission_state": "on"}

    def serve():
        poller = zmq.Poller()
        poller.register(rep, zmq.POLLIN)
        while not stop.is_set():
            if poller.poll(50):
                rep.recv()
                rep.send(json.dumps({"ok": True, "status": frame()}).encode())
            pub.send_multipart([b"status", json.dumps(frame()).encode()])
    t = threading.Thread(target=serve, daemon=True)
    t.start()

    cfg = Config()
    cfg.hardware.settle_s = 0.05
    cfg.hardware.poll_s = 0.1
    cfg.follow.enabled = True
    cfg.follow.endpoint = f"127.0.0.1:{cmd}:{pub_port}"
    m = Modulator(SimulatedPEM100(PRE), cfg)
    try:
        m.start()                                          # sync() follows 700 at once
        assert _wait(lambda: m.status().follow_ok, timeout=5.0)
        assert m.status().wavelength_nm == pytest.approx(700.0)
        laser["nm"] = 755.5                                # the laser moves
        assert _wait(lambda: m.status().follow_ok
                     and abs(m.status().wavelength_nm - 755.5) < 0.06, timeout=5.0)
    finally:
        m.shutdown()
        stop.set()
        t.join(timeout=2.0)
        pub.close(0)
        rep.close(0)


def test_the_follower_does_not_restart_a_settle_the_scan_started():
    # A zip axis (laser + PEM) with Follow left on: the scan sets the PEM, then
    # the follower hears the laser at the SAME wavelength. It must not write
    # again -- a second write would restart the PEM's busy/settle that the scan
    # is waiting on (office session review, 2026-12-02).
    m = _mod()
    m.start()
    try:
        fl = FakeFollower.made[-1]
        fl.laser(800.0)
        assert _wait(lambda: m.status().follow_ok)
        n = len(m.events)
        m.set_wavelength(750.0)                            # the scan's zip step
        fl.laser(750.0)                                    # the follower hears the laser
        new = [msg for _, msg in m.events[n:]]
        assert new.count("wavelength -> 750 nm") == 1      # written once, by the scan
        assert not any("following" in msg for msg in new)
        assert _wait(lambda: m.status().follow_ok)
    finally:
        m.shutdown()
