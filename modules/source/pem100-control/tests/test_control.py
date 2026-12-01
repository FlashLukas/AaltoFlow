"""One controller, many viewers (src/pem100/control.py, apps/control_bar.py).

Many clients can connect to one service; the first GUI gets control, later
ones open as VIEWERS that cannot change anything, and control changes hands
only deliberately. The service enforces it (a PEM has no safety verb: nothing
it does needs taking away by a viewer); scan-core ("machine") bypasses it; a script must take control. Control
belongs to a PC, so every test client sits at its OWN PC (identity host
"user@pcN") unless the test says otherwise.

pem100 talks to no other module's service, so there is no machine link to test.

Wire tests use ports 19108/19109.
"""

from __future__ import annotations

import os
import time

import pytest

from pem100.config import Config
from pem100.sim_system import build_sim_system

CMD, PUB = 19108, 19109
zmq = pytest.importorskip("zmq")


@pytest.fixture
def svc():
    from pem100.net.service import Pem100Service
    cfg = Config()
    cfg.sim.delay_s = 0.01
    gen, _ = build_sim_system(cfg)
    s = Pem100Service(gen, host="127.0.0.1", cmd_port=CMD, pub_port=PUB, status_hz=20)
    s.start()
    yield s
    s.stop()
    # stop() does not wait for the socket threads; the next test binds the
    # same ports, so wait until they have closed them
    s._cmd_t.join(timeout=2.0)
    s._pub_t.join(timeout=2.0)


@pytest.fixture
def clients():
    from pem100.net.client import Pem100Client
    made = []

    def make(kind="gui", name="pem100 GUI", pc=None):
        c = Pem100Client(host="127.0.0.1", cmd_port=CMD, pub_port=PUB, timeout_ms=3000,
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
    a.set_wavelength(600.0)
    assert _raw({"cmd": "set_retardation", "retardation_waves": 0.3})["ok"]


def test_the_first_takes_control_the_second_is_a_viewer(svc, clients):
    from pem100.control import ControlRefused
    a = clients(name="pem100 GUI A")
    b = clients(name="pem100 GUI B")
    assert a.take_control() is True
    assert b.take_control() is False                  # not forced: stays a viewer
    a.set_wavelength(700.0)
    with pytest.raises(ControlRefused, match="pem100 GUI A"):
        b.set_wavelength(600.0)
    with pytest.raises(ControlRefused):
        b.set_inhibit(True)
    with pytest.raises(ControlRefused):
        b.apply_config()                              # settings too
    r = _raw({"cmd": "set_retardation", "retardation_waves": 0.3})   # anonymous script
    assert r["ok"] is False and r["refused"] == "control"
    # a viewer may always read
    assert _wait(lambda: b.status().wavelength_nm == 700.0)
    assert b.info()


def test_machines_bypass_and_a_script_must_take_control(svc, clients):
    from pem100.control import ControlRefused
    a = clients(name="pem100 GUI A")
    a.take_control()
    scan = clients(kind="machine", name="scan-core")
    scan.set_wavelength(650.0)                        # a running scan goes on
    script = clients(kind="script", name="notebook")
    with pytest.raises(ControlRefused):
        script.set_retardation(0.25)
    assert script.take_control(force=True)            # deliberate, visible
    script.set_retardation(0.25)
    with pytest.raises(ControlRefused, match="notebook"):
        a.set_retardation(0.25)


def test_a_take_over_is_announced_and_seen_in_status(svc, clients):
    a = clients(name="pem100 GUI A")
    events = []
    a._on_event = lambda level, msg: events.append((level, msg))
    b = clients(name="pem100 GUI B")
    a.take_control()
    assert b.take_control(force=True)
    assert _wait(lambda: any("took over" in m for _, m in events))
    assert _wait(lambda: not a.has_control() and b.has_control())
    st = svc.status_payload()["control"]
    assert st["holder"]["name"] == "pem100 GUI B"
    assert {c["name"] for c in st["clients"]} >= {"pem100 GUI A", "pem100 GUI B"}


def test_a_silent_holder_loses_control(svc, clients):
    svc.control.lease_s = 1.0
    a = clients(name="pem100 GUI A")
    b = clients(name="pem100 GUI B")
    a.take_control()
    a.stop_heartbeat()                                 # crashed window: no more heartbeats
    assert _wait(lambda: svc.control.status()["holder"] is None, timeout=4)
    b.set_wavelength(620.0)                            # free again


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

    from pem100.apps.gui import MainWindow
    a = clients(name="pem100 GUI A")
    b = clients(name="pem100 GUI B")
    wa = MainWindow(a, a.cfg, remote=True)
    wb = MainWindow(b, b.cfg, remote=True)
    wa.show()
    wb.show()
    _pump(qapp)
    try:
        assert a.has_control() and not b.has_control()
        assert "You have control" in wa._control_bar.label.text()
        assert wb._control_bar.viewer and "VIEWER" in wb._control_bar.label.text()
        assert "pem100 GUI A" in wb._control_bar.label.text()

        calls = []
        monkeypatch.setattr(b, "set_inhibit", lambda *x: calls.append(("inh", x)))
        monkeypatch.setattr(b, "set_retardation", lambda *x: calls.append(("ret", x)))
        QTest.mouseClick(wb.inh_btn, Qt.MouseButton.LeftButton)
        QTest.mouseClick(_button(wb, "λ/4"), Qt.MouseButton.LeftButton)
        _pump(qapp, 0.1)
        assert calls == []                               # blocked in the viewer
        # the controlling window drives the PEM
        a_calls = []
        monkeypatch.setattr(a, "set_inhibit", lambda *x: a_calls.append(x))
        QTest.mouseClick(wa.inh_btn, Qt.MouseButton.LeftButton)
        _pump(qapp, 0.1)
        assert len(a_calls) == 1
        assert not wa._control_bar.viewer
    finally:
        wa.close()
        wb.close()


def test_a_local_gui_has_no_control_bar(qapp):
    from pem100.apps.gui import MainWindow
    cfg = Config()
    gen, _ = build_sim_system(cfg)
    w = MainWindow(gen, cfg, remote=False)
    try:
        assert w._control_bar is None
    finally:
        w.close()
