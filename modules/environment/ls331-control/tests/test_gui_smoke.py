"""A light smoke test for the GUI: it only runs when the optional PySide6 extra
is installed (otherwise it is skipped, so the headless core suite is unaffected).

It builds the window against the simulator offscreen, refreshes it, and presses
the buttons -- enough to catch import errors, layout crashes and signal-wiring
mistakes without a display."""

import os

import pytest

pytest.importorskip("PySide6")           # skip cleanly if the gui extra isn't installed
pytest.importorskip("pyqtgraph")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from ls331.config import Config
from ls331.sim_system import build_sim_system


@pytest.fixture(scope="module")
def app():
    from PySide6 import QtWidgets
    a = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    return a


def test_window_builds_seeds_and_drives_the_simulator(app):
    from ls331.apps.gui import MainWindow
    cfg = Config()
    cfg.hardware.poll_s = 0.05
    ctrl, sim = build_sim_system(cfg, start_K=15.0, setpoint_1_K=15.0, setpoint_2_K=30.0,
                                 heater_range=2, p=70.0)
    ctrl.start()
    try:
        win = MainWindow(ctrl, cfg)
        win.resize(1240, 820)
        win._refresh()
        l1, l2 = win.loops[1], win.loops[2]
        # the boxes start at what the 331 was ALREADY set to
        assert l1.sp.value() == 15.0 and l2.sp.value() == 30.0
        assert l1.p.value() == 70.0
        assert l1.range.currentText() == "Medium"
        assert win.readouts["A"][0].text() != "—"

        # pressing Apply without editing commands nothing
        sim.writes = []
        real_pid = sim.set_pid
        sim.set_pid = lambda *a: (sim.writes.append("pid"), real_pid(*a))
        l1._apply()
        assert sim.writes == []
        l1.p.setValue(40.0)
        l1._apply()
        assert sim.writes == ["pid"] and sim.loops[1].p == 40.0

        l1.sp.setValue(20.0)
        win._call(ctrl.set_setpoint, 1, l1.sp.value())
        assert ctrl.status().setpoint_1_K == 20.0
        l1.range.activated.emit(3)               # the user picks "High"
        assert sim.range == 3
        l2.out_on.click()
        assert sim.loop2_on is True
        l1.rate.setValue(5.0)
        l1.ramp_on.click()
        assert sim.loops[1].ramp_on and sim.loops[1].ramp_rate == 5.0

        sim.load_fault = 1                       # a heater fault: shown in red
        ctrl.poll_once()
        win._refresh()
        assert "HEATER FAULT" in win.alarm_label.text()
        sim.input_bits["B"] = 1
        ctrl.poll_once()
        win._refresh()
        assert "INPUT B" in win.alarm_label.text()

        win.indicator.set_state(10.0, 10.0, 325.0, 40.0, True, False, False, True, False)
        win.indicator._tick()                    # animation frame must not throw
        win.indicator.repaint()
        win.indicator.set_state(None, None, None, None, False, False, True, True, True)
        win.indicator.repaint()
        win.close()
    finally:
        ctrl.shutdown()


def test_settings_dialog_builds_and_applies(app):
    from ls331.apps.settings_dialog import SettingsDialog
    cfg = Config()
    ctrl, sim = build_sim_system(cfg)
    ctrl.start(poll=False)
    try:
        applied = []
        dlg = SettingsDialog(ctrl, cfg, lambda: applied.append(True))
        dlg.w[("limits", "setpoint_max_K")].setValue(80.0)
        dlg.w[("limits", "max_heater_range")].setCurrentText("low")
        dlg.w[("hardware", "baud")].setCurrentText("1200")
        dlg.w[("hardware", "heater_off_on_shutdown")].setChecked(True)
        dlg.w[("sim", "bath_K")].setValue(77.0)
        dlg._apply_and_close()
        assert cfg.limits.setpoint_max_K == 80.0
        assert cfg.limits.max_heater_range == "low"
        assert cfg.hardware.baud == 1200 and isinstance(cfg.hardware.baud, int)
        assert cfg.hardware.heater_off_on_shutdown is True
        assert cfg.sim.bath_K == 77.0
        assert applied == [True]
    finally:
        ctrl.shutdown()
