"""A light smoke test for the GUI: it only runs when the optional PySide6 extra
is installed (otherwise it is skipped, so the headless core suite is unaffected).

It builds the window against the simulator offscreen, refreshes it, and drives
every control -- enough to catch import errors, layout crashes and
signal-wiring mistakes without a display."""

import os
import time

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pem100.config import Config
from pem100.sim_system import build_sim_system


@pytest.fixture(scope="module")
def app():
    from PySide6 import QtWidgets
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def _settle(app, mod, timeout=3.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        app.processEvents()
        if not mod.status().busy:
            return
        time.sleep(0.02)
    raise AssertionError("still busy")


def test_window_builds_and_drives_the_pem(app):
    from pem100.apps.gui import MainWindow
    cfg = Config()
    cfg.sim.delay_s = 0.01
    cfg.hardware.settle_s = 0.0
    mod, backend = build_sim_system(cfg)
    win = MainWindow(mod, cfg)
    win.resize(1080, 660)
    try:
        win._refresh()
        assert win.wl_value.text() == "632.8"
        assert win.wl_spin.value() == 632.8           # inputs show the adopted values
        assert "2.406" in win.ret_hint.text()         # 0.383 waves in rad

        win.wl_spin.setValue(800.0); win._set_wavelength()
        win._preset(0.25)
        _settle(app, mod)
        win._toggle_inhibit()
        _settle(app, mod)
        win._refresh()
        s = mod.status()
        assert (s.wavelength_nm, s.retardation_waves, s.inhibited) == (800.0, 0.25, True)
        assert win.state_badge.text() == "INHIBITED"
        assert not win.pem._timer.isActive()           # the animation stops
        win._toggle_inhibit()
        _settle(app, mod)
        win._refresh()
        assert win.state_badge.text() == "MODULATING"
        assert win.pem._timer.isActive()
        win.pem._tick()                                # an animation frame must not throw
        win.pem.repaint()

        # a refusal goes to the log, not into an exception
        win._safe(mod.set_wavelength, 99999.0)
        assert "refused" in win.log.toPlainText()

        # a hardware error is shown
        backend.fail_reads = 10**6
        mod.cfg.hardware.poll_s = 0.05
        t0 = time.monotonic()
        while not mod.status().hw_error and time.monotonic() - t0 < 3:
            time.sleep(0.02)
        win._refresh()
        assert win.err_label.text()
        backend.fail_reads = 0
    finally:
        win.close()


def test_settings_dialog_builds(app):
    from pem100.apps.settings_dialog import SettingsDialog
    cfg = Config()
    mod, _ = build_sim_system(cfg)
    applied = []
    dlg = SettingsDialog(mod, cfg, lambda: applied.append(True))
    dlg.w[("limits", "wavelength_max_nm")].setValue(1100.0)
    dlg.w[("hardware", "port")].setText("COM5")
    dlg._apply_and_close()
    assert cfg.limits.wavelength_max_nm == 1100.0
    assert cfg.hardware.port == "COM5"
    assert applied == [True]
