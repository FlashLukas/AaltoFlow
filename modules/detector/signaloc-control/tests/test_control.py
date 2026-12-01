"""One controller, many viewers (src/signaloc/control.py, apps/control_bar.py).

Lukas (2026-09-29): many clients can connect to one service; the first GUI gets
control, later ones open as VIEWERS that cannot change anything, and control
changes hands only deliberately. scan-core ("machine") bypasses it; a script
must take control. A Signaloc only measures, so there is no safety verb a
viewer may send. Control belongs to a PC, so every test client sits at its OWN
PC (identity host "user@pcN") unless the test says otherwise.

Wire tests use ports 19122/19123.
"""

from __future__ import annotations

import os
import time

import pytest

from signaloc.config import Config
from signaloc.sim_system import build_sim_system

CMD, PUB = 19122, 19123
zmq = pytest.importorskip("zmq")


@pytest.fixture
def svc():
    from signaloc.net.service import SignalocService
    cfg = Config()
    li, sim = build_sim_system(cfg, seed=3)
    s = SignalocService(li, host="127.0.0.1", cmd_port=CMD, pub_port=PUB, status_hz=20)
    s.start()
    li.set_time_constant("2 ms")                  # short, so acquisitions finish fast
    yield s
    s.stop()
    s._cmd_t.join(timeout=2.0)
    s._pub_t.join(timeout=2.0)


@pytest.fixture
def clients():
    from signaloc.net.client import SignalocClient
    made = []

    def make(kind="gui", name="signaloc GUI", pc=None):
        c = SignalocClient(host="127.0.0.1", cmd_port=CMD, pub_port=PUB, timeout_ms=3000,
                           kind=kind, name=name)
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
    assert a.set_phase(10.0)["ok"]
    assert _raw({"cmd": "set_gain", "gain": "3 dB"})["ok"]


def test_the_first_takes_control_the_second_is_a_viewer(svc, clients):
    from signaloc.control import ControlRefused
    a = clients(name="signaloc GUI A")
    b = clients(name="signaloc GUI B")
    assert a.take_control() is True
    assert b.take_control() is False
    assert a.set_gain("6 dB")["ok"]
    with pytest.raises(ControlRefused, match="signaloc GUI A"):
        b.set_gain("9 dB")
    with pytest.raises(ControlRefused):
        b.acquire()                               # a trigger is not safety
    with pytest.raises(ControlRefused):
        b.autophase()
    with pytest.raises(ControlRefused):
        b.calibrate()
    with pytest.raises(ControlRefused):
        b.apply_config()
    r = _raw({"cmd": "set_phase", "phase_deg": 3.0})            # anonymous script
    assert r["ok"] is False and r["refused"] == "control"
    # a viewer may always read
    assert b.info()
    assert b.describe()["module"] == "signaloc"
    assert _raw({"cmd": "stream_read"})["ok"]
    assert svc.lockin.status().gain == "6 dB"


def test_machines_bypass_and_a_script_must_take_control(svc, clients):
    from signaloc.control import ControlRefused
    a = clients(name="signaloc GUI A")
    a.take_control()
    scan = clients(kind="machine", name="scan-core")
    assert scan.set_phase(45.0)["ok"]                 # a running scan goes on
    assert scan.acquire() > 0
    script = clients(kind="script", name="notebook")
    with pytest.raises(ControlRefused):
        script.set_phase(0.0)
    assert script.take_control(force=True)
    assert script.set_phase(0.0)["ok"]
    with pytest.raises(ControlRefused, match="notebook"):
        a.set_phase(5.0)


def test_set_config_of_the_hardware_group_only_from_this_pc(svc):
    """config_refusal: the serial port is a protected setting. A request the
    security layer marked as coming from another PC may not change it (with
    security off, as in tests, nothing is marked: the dispatcher is called
    with the mark set by hand)."""
    from signaloc.control import ORIGIN_KEY
    from signaloc.net.protocol import config_to_dict
    cfg = config_to_dict(svc.lockin.cfg)
    cfg["hardware"]["port"] = "COM99"
    r = svc._dispatch({"cmd": "set_config", "config": cfg, ORIGIN_KEY: "other"})
    assert r["ok"] is False and r["refused"] == "own_pc"
    assert svc.lockin.cfg.hardware.port != "COM99"
    cfg = config_to_dict(svc.lockin.cfg)
    cfg["acquisition"]["average_tc"] = 2.0          # not protected: accepted
    r = svc._dispatch({"cmd": "set_config", "config": cfg, ORIGIN_KEY: "other"})
    assert r["ok"] and svc.lockin.cfg.acquisition.average_tc == 2.0


def test_a_silent_holder_loses_control(svc, clients):
    svc.control.lease_s = 1.0
    a = clients(name="signaloc GUI A")
    b = clients(name="signaloc GUI B")
    a.take_control()
    a.stop_heartbeat()
    assert _wait(lambda: svc.control.status()["holder"] is None, timeout=4)
    assert b.set_phase(12.0)["ok"]


# --------------------------------------------------------------------------- #
# the GUI
# --------------------------------------------------------------------------- #
@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PySide6")
    pytest.importorskip("pyqtgraph")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _pump(qapp, s=0.3):
    t0 = time.monotonic()
    while time.monotonic() - t0 < s:
        qapp.processEvents()
        time.sleep(0.02)


def test_gui_first_window_controls_second_is_a_viewer(qapp, svc, clients, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from signaloc.apps.gui import MainWindow
    a = clients(name="signaloc GUI A")
    b = clients(name="signaloc GUI B")
    wa = MainWindow(a, a.cfg, remote=True)
    wb = MainWindow(b, b.cfg, remote=True)
    wa.show()
    wb.show()
    _pump(qapp)
    try:
        assert a.has_control() and not b.has_control()
        assert "You have control" in wa._control_bar.label.text()
        assert wb._control_bar.viewer and "VIEWER" in wb._control_bar.label.text()
        calls = []
        monkeypatch.setattr(b, "autophase", lambda *x: calls.append(("ap", x)))
        QTest.mouseClick(wb.controls.action_btns[0], Qt.MouseButton.LeftButton)
        _pump(qapp, 0.1)
        assert calls == []                               # blocked in the viewer
        settings = wb.inst_tab.settings
        for btn in (settings.save_btn, settings.revert_btn):
            assert wb._control_bar.guarded_input(btn) is None
    finally:
        wa.close()
        wb.close()


def test_a_local_gui_has_no_control_bar(qapp):
    from signaloc.apps.gui import MainWindow
    cfg = Config()
    li, _sim = build_sim_system(cfg, seed=5)
    w = MainWindow(li, cfg, remote=False)
    try:
        assert w._control_bar is None
    finally:
        w.close()
