"""One controller, many viewers (src/ls331/control.py, apps/control_bar.py).

Many clients can connect to one service; the first GUI gets control, later ones
open as VIEWERS that cannot change anything, and control changes hands only
deliberately. The service enforces it; "Heater OFF" (verb `heater_off`) and
"Stop" (`ramp_stop`) always work; scan-core ("machine") bypasses it; a script must take control. Control
belongs to a PC, so every test client sits at its OWN PC (identity host
"user@pcN") unless the test says otherwise.

Wire tests use ports 19164/19165 (this module's test block 19160..19169).
"""

from __future__ import annotations

import os
import time

import pytest

from ls331.config import Config
from ls331.sim_system import build_sim_system

CMD, PUB = 19164, 19165
zmq = pytest.importorskip("zmq")


@pytest.fixture
def svc():
    from ls331.net.service import Ls331Service
    cfg = Config()
    cfg.hardware.poll_s = 0.05
    ctrl, sim = build_sim_system(cfg, start_K=30.0, setpoint_1_K=30.0, heater_range=2,
                                 seed=2)
    s = Ls331Service(ctrl, host="127.0.0.1", cmd_port=CMD, pub_port=PUB, status_hz=20.0)
    s.start()
    s.sim = sim                                  # for the tests: the simulated box
    yield s
    s.stop()
    time.sleep(0.2)                              # the next test binds the same ports


@pytest.fixture
def clients():
    from ls331.net.client import Ls331Client
    made = []

    def make(kind="gui", name="ls331 GUI", pc=None):
        c = Ls331Client(host="127.0.0.1", cmd_port=CMD, pub_port=PUB, timeout_ms=3000,
                        kind=kind, name=name)
        # control belongs to a PC: each test client sits at its OWN PC unless
        # the test says otherwise (all of them really run on this one)
        c.identity["host"] = f"user@{pc or f'pc{len(made)}'}"
        c.start()
        made.append(c)
        return c
    yield make
    for c in made:
        c.shutdown()


def _raw(req: dict) -> dict:
    """A request from something that does not say who it is (an old script)."""
    ctx = zmq.Context.instance()
    s = ctx.socket(zmq.REQ)
    s.setsockopt(zmq.RCVTIMEO, 3000)
    s.setsockopt(zmq.LINGER, 0)
    s.connect(f"tcp://127.0.0.1:{CMD}")
    try:
        s.send_json(req)
        return s.recv_json()
    finally:
        s.close(0)


def _wait(pred, timeout=3.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.05)
    return False


def test_without_a_holder_everything_works_as_before(svc, clients):
    a = clients()
    assert a.set_setpoint(1, 31.0)["ok"]
    assert _raw({"cmd": "set_setpoint", "loop": 1, "setpoint_K": 32.0})["ok"]


def test_the_first_takes_control_the_second_is_a_viewer(svc, clients):
    from ls331.control import ControlRefused
    a = clients(name="ls331 GUI A")
    b = clients(name="ls331 GUI B")
    assert a.take_control() is True
    assert b.take_control() is False                  # not forced: stays a viewer
    assert a.set_setpoint(1, 31.0)["ok"]
    with pytest.raises(ControlRefused, match="ls331 GUI A"):
        b.set_setpoint(1, 40.0)
    with pytest.raises(ControlRefused):
        b.set_heater_range("high")                    # switching ON is not safety
    with pytest.raises(ControlRefused):
        b.apply_config()                              # settings too
    r = _raw({"cmd": "set_setpoint", "loop": 1, "setpoint_K": 33.0})   # anonymous script
    assert r["ok"] is False and r["refused"] == "control"
    # a viewer may always read, stop a ramp, and switch the heater off
    assert b.info()["simulated"] is True
    assert b.get_config() is not None
    assert b.ramp_stop(1) is False                    # safety verb: answered
    assert b.heater_off()["ok"]
    assert svc.sim.range == 0 and svc.sim.loop2_on is False


def test_the_safety_verb_is_a_describe_action(svc, clients):
    """The suite's Control tab offers exactly the describe actions a viewer may
    still send (status control.always), so heater_off must be one of them."""
    a = clients()
    actions = {p["id"] for p in a.describe()["parameters"] if p["kind"] == "action"}
    assert "heater_off" in actions
    assert "heater_off" in svc.control.status()["always"]
    assert "ramp_stop" in svc.control.status()["always"]
    assert "set_heater_range" not in svc.control.status()["always"]


def test_a_viewer_may_look_at_the_zone_table_but_not_write_it(svc, clients):
    """get_zones / read_zones are read verbs (get_ / read_ prefix): a viewer
    may look. set_zone / set_zones change the 331: control needed."""
    from ls331.control import ControlRefused
    a = clients(name="ls331 GUI A")
    b = clients(name="ls331 GUI B")
    assert a.take_control() is True
    row = {"top_K": 20.0, "p": 50.0, "i": 20.0, "d": 0.0, "mout_pct": 0.0, "range": "low"}
    assert a.set_zones(1, [row])["written"] == [1]
    assert b.get_zones(1)["zones"][0]["top_K"] == 20.0
    assert b.read_zones(1)["used"] == 1
    with pytest.raises(ControlRefused):
        b.set_zone(1, 1, 30.0, 50.0, 20.0, 0.0, 0.0, "low")
    with pytest.raises(ControlRefused):
        b.set_zones(1, [row])
    assert svc.sim.loops[1].zones[0].top_K == 20.0


def test_machines_bypass_and_a_script_must_take_control(svc, clients):
    from ls331.control import ControlRefused
    a = clients(name="ls331 GUI A")
    a.take_control()
    scan = clients(kind="machine", name="scan-core")
    assert scan.set_setpoint(1, 31.0)["ok"]           # a running scan goes on
    script = clients(kind="script", name="notebook")
    with pytest.raises(ControlRefused):
        script.set_setpoint(1, 32.0)
    assert script.take_control(force=True)            # deliberate, visible
    assert script.set_setpoint(1, 32.0)["ok"]
    with pytest.raises(ControlRefused, match="notebook"):
        a.set_setpoint(1, 33.0)


def test_a_take_over_is_announced_and_seen_in_status(svc, clients):
    a = clients(name="ls331 GUI A")
    events = []
    a._on_event = lambda level, msg: events.append((level, msg))
    b = clients(name="ls331 GUI B")
    a.take_control()
    assert b.take_control(force=True)
    assert _wait(lambda: any("took over" in m for _, m in events))
    assert _wait(lambda: not a.has_control() and b.has_control())
    st = svc.status_payload()["control"]
    assert st["holder"]["name"] == "ls331 GUI B"
    assert {c["name"] for c in st["clients"]} >= {"ls331 GUI A", "ls331 GUI B"}


def test_a_silent_holder_loses_control(svc, clients):
    svc.control.lease_s = 1.0
    a = clients(name="ls331 GUI A")
    b = clients(name="ls331 GUI B")
    a.take_control()
    a.stop_heartbeat()                                 # crashed window: no more heartbeats
    assert _wait(lambda: svc.control.status()["holder"] is None, timeout=4)
    assert b.set_setpoint(1, 31.0)["ok"]               # free again


# --------------------------------------------------------------------------- #
# the GUI
# --------------------------------------------------------------------------- #
@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PySide6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _button(win, text):
    from PySide6.QtWidgets import QPushButton
    for b in win.findChildren(QPushButton):
        if b.text() == text and b.isVisible():
            return b
    raise AssertionError(f"no visible button {text!r}")


def _pump(qapp, s=0.3):
    t0 = time.monotonic()
    while time.monotonic() - t0 < s:
        qapp.processEvents()
        time.sleep(0.02)


def test_gui_first_window_controls_second_is_a_viewer(qapp, svc, clients, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from ls331.apps.gui import MainWindow
    a = clients(name="ls331 GUI A")
    b = clients(name="ls331 GUI B")
    wa = MainWindow(a, a.cfg, remote=True)
    wb = MainWindow(b, b.cfg, remote=True)
    wa.show()
    wb.show()
    _pump(qapp)
    try:
        assert a.has_control() and not b.has_control()
        assert "You have control" in wa._control_bar.label.text()
        assert wb._control_bar.viewer and "VIEWER" in wb._control_bar.label.text()
        assert "ls331 GUI A" in wb._control_bar.label.text()

        calls = []
        monkeypatch.setattr(b, "set_setpoint", lambda *x: calls.append(("setp", x)))
        monkeypatch.setattr(b, "heater_off", lambda *x: calls.append(("off", x)))
        QTest.mouseClick(_button(wb, "Set"), Qt.MouseButton.LeftButton)
        _pump(qapp, 0.1)
        assert calls == []                               # blocked in the viewer
        QTest.mouseClick(_button(wb, "Heater OFF"), Qt.MouseButton.LeftButton)
        _pump(qapp, 0.1)
        assert calls == [("off", ())]                    # safety always works
        assert not wa._control_bar.viewer
    finally:
        # closeEvent shuts the clients down; the fixture's second shutdown is harmless
        wa.close()
        wb.close()


def test_a_local_gui_has_no_control_bar(qapp):
    from ls331.apps.gui import MainWindow
    cfg = Config()
    ctrl, _ = build_sim_system(cfg)
    w = MainWindow(ctrl, cfg, remote=False)
    try:
        assert w._control_bar is None
    finally:
        w.close()
