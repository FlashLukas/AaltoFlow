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


def test_zones_dialog_reads_edits_writes_and_highlights(app):
    from PySide6 import QtWidgets
    from ls331.apps.zones_dialog import ZonesDialog
    cfg = Config()
    cfg.limits.max_heater_range = "medium"
    ctrl, sim = build_sim_system(cfg, start_K=10.0, setpoint_1_K=50.0, heater_range=1)
    ctrl.start(poll=False)
    try:
        logged = []
        dlg = ZonesDialog(ctrl, cfg, loop=1, log=lambda lvl, m: logged.append((lvl, m)))
        t1, t2 = dlg.tables[1], dlg.tables[2]
        assert t1.table.rowCount() == 10 and t1.table.columnCount() == 6
        # every column header explains itself
        assert all(t1.table.horizontalHeaderItem(c).toolTip() for c in range(6))
        assert "NOT in use" in t1.mode_label.text() and t1.zone_btn.isEnabled()
        # loop 2 has no heater ranges
        assert not t2.rows[0][5].isEnabled()
        # a range above the limit cannot be chosen in the drop-down
        assert not t1.rows[0][5].model().item(3).isEnabled()

        # edit two zones and write them
        top, p, i, d, mo, rng = t1.rows[0]
        top.setValue(20.0); p.setValue(30.0); rng.setCurrentIndex(1)
        t1.rows[1][0].setValue(80.0); t1.rows[1][5].setCurrentIndex(2)
        t1._edited()
        assert t1.dirty
        t1.write_to_331()
        assert t1.error.text() == "" and not t1.dirty
        assert sim.loops[1].zones[0].top_K == 20.0 and sim.loops[1].zones[0].p == 30.0
        assert sim.loops[1].zones[1].range == 2
        dlg.refresh()
        # the setpoint (50 K) is in zone 2: that row is highlighted
        assert t1.active == 2
        assert t1.table.verticalHeaderItem(1).text().startswith(">")
        assert "zone 2" in t1.info.text()

        # a refused write: shown in the dialog and the log, nothing written
        t1.rows[2][0].setValue(10.0)                     # below zone 2's top
        t1._edited()
        t1.write_to_331()
        assert "must rise" in t1.error.text()
        assert any(lvl == "error" for lvl, _ in logged)
        assert sim.loops[1].zones[2].top_K == 0.0

        # "Read from 331" throws the edit away and shows the box's table
        sim.loops[1].zones[0].p = 44.0
        t1.read_from_331()
        assert t1.rows[0][1].value() == 44.0 and t1.rows[2][0].value() == 0.0

        # switch to zone mode from the dialog
        t1.zone_btn.click()
        assert sim.loops[1].mode == 2
        dlg.refresh()
        assert "ZONE mode" in t1.mode_label.text() and not t1.zone_btn.isEnabled()
        dlg.repaint()
        dlg.done(QtWidgets.QDialog.Accepted)
    finally:
        ctrl.shutdown()


def test_the_zones_button_opens_the_dialog(app, monkeypatch):
    from ls331.apps import gui
    from ls331.apps.gui import MainWindow
    cfg = Config()
    ctrl, sim = build_sim_system(cfg, start_K=10.0, setpoint_1_K=10.0)
    ctrl.start(poll=False)
    try:
        win = MainWindow(ctrl, cfg)
        opened = []
        monkeypatch.setattr(gui.ZonesDialog, "exec", lambda self: opened.append(self) or 0)
        btn = [b for b in win.loops[2].findChildren(gui.QtWidgets.QPushButton)
               if b.text() == "Zones..."][0]
        btn.click()
        assert opened and opened[0].tabs.currentIndex() == 1     # loop 2's tab
        win._refresh()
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
