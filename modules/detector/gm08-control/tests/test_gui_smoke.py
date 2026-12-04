"""GUI smoke test, offscreen; skipped when the gui extra is not installed."""

import os

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("pyqtgraph")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from gm08.config import Config
from gm08.sim_system import build_sim_system


@pytest.fixture(scope="module")
def app():
    from PySide6 import QtWidgets
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def test_split_mT_picks_a_readable_unit():
    from gm08.apps.gui import split_mT
    assert split_mT(42.0123) == ("42.012", "mT")
    assert split_mT(0.00321) == ("3.2100", "µT")
    assert split_mT(1234.5)[1] == "T"
    assert split_mT(float("nan")) == ("--", "mT")


def test_display_value_has_the_meters_decimals():
    from gm08.apps.gui import fmt_display
    assert fmt_display(0.001, "T", 0.1, 1000.0) == "0.0010 T"
    assert fmt_display(10.0, "G", 1.0, 0.1) == "10 G"
    assert fmt_display(float("nan"), "T", 0.1, 1000.0) == "--"


def test_window_builds_and_refreshes(app):
    from gm08.apps.gui import MainWindow
    cfg = Config()
    cfg.acquisition.settle_s = 0.0
    meter, sim = build_sim_system(cfg, realtime=False, noise_mT=0.0)
    win = MainWindow(meter, cfg)
    try:
        for _ in range(3):
            meter.poll_once()
            win._refresh()
        assert win.field_value.text() == "1.0000" and win.field_unit.text() == "mT"
        assert win.display_label.text() == "meter shows 0.0010 T"
        assert win.meter_labels["mode"].text() == "DC"
        assert win.meter_labels["range"].text() == "range 1  ±300 mT"
        assert win.range_combo.currentData() == "1"
        items = {d: win.range_combo.itemText(win.range_combo.findData(d))
                 for d in ("0", "1", "2", "3")}
        assert "±3 T" in items["0"] and "1 count = 1 mT" in items["0"]
        assert "±300 mT" in items["1"] and "1 count = 0.1 mT" in items["1"]
        assert "±30 mT" in items["2"] and "±3 mT" in items["3"]

        # the range selector: a pick is sent at once and read back
        win._set_range(win.range_combo.findData("3"))
        meter.poll_once()
        win._refresh()
        assert sim.range_index == 3 and win.meter_labels["range"].text() == "range 3  ±3 mT"
        assert win.range_combo.currentData() == "3"
        win._set_range(win.range_combo.findData("1"))
        meter.poll_once()
        win._refresh()

        # changed on the meter's keys -> the panel follows (nothing to set here)
        sim.mode = 2
        meter.reread_probe()
        win._refresh()
        assert "not DC" in win.meter_labels["mode"].text()

        win.readings_spin.setValue(4)
        win.settle_spin.setValue(0.0)
        win._call(meter.set_acquisition, 4, 0.0)
        win._acquire()
        for _ in range(5):
            meter.poll_once()
        win._refresh()
        assert "#1" in win.sample_label.text()
        win.indicator._tick()
        win.indicator.grab()                         # runs paintEvent
        win.indicator.set_state(-12.0, "overload")
        win.indicator.grab()                         # negative + overload path
    finally:
        win.close()


def test_a_typed_value_is_not_overwritten_before_set(app):
    """Gotcha #45 (Lukas, 2026-12-03: "when I set it it jumps to the value
    from settings"): pressing the mouse on Set moves the focus off the box;
    the refresh must not put the stored value back before Set sends it."""
    from gm08.apps.gui import MainWindow
    cfg = Config()
    meter, _ = build_sim_system(cfg, realtime=False)
    win = MainWindow(meter, cfg)
    try:
        stored = cfg.acquisition.settle_s
        win.settle_spin.setValue(3.0)               # typed, box not focused, not Set yet
        win.readings_spin.setValue(7)
        for _ in range(3):
            win._refresh()
        assert win.settle_spin.value() == 3.0 and win.readings_spin.value() == 7
        assert cfg.acquisition.settle_s == stored   # nothing sent yet

        win._call(meter.set_acquisition, win.readings_spin.value(), win.settle_spin.value())
        win._refresh()
        assert (cfg.acquisition.readings, cfg.acquisition.settle_s) == (7, 3.0)
        assert win.settle_spin.value() == 3.0

        meter.set_acquisition(settle_s=1.25)        # changed elsewhere (console, scan)
        win._refresh()
        assert win.settle_spin.value() == 1.25 and win.readings_spin.value() == 7
    finally:
        win.close()


def test_y_axis_can_be_scaled_by_hand(app):
    """Lukas, 2026-12-03: "I cannot set manual on scaling of y axis" -- the
    redraw re-scaled Y on every tick. A range the user sets now stays."""
    import time
    from gm08.apps.gui import MainWindow
    cfg = Config()
    meter, sim = build_sim_system(cfg, realtime=False, noise_mT=0.0)
    win = MainWindow(meter, cfg)
    vb = win.plot.getViewBox()
    try:
        # a flat trace (one count for minutes) on a shown, resized window:
        # "auto", centred on it with a span of a few counts (0.1 mT/count),
        # not pyqtgraph's +-500 mT around a flat line
        win.show(); win.resize(1280, 860)
        for _ in range(4):
            meter.poll_once()
            win._refresh()
            app.processEvents()
        assert win.autoy_btn.isChecked() and win.autoy_btn.text() == "Y: auto"
        lo, hi = vb.viewRange()[1]
        assert lo < 1e-3 < hi and 4e-4 <= hi - lo < 1e-3

        now = time.monotonic()
        win._hist.clear()
        win._hist.extend([(now - 3, 0.001), (now - 2, 0.002), (now - 1, 0.003)])
        win._redraw_plot(now)
        lo, hi = vb.viewRange()[1]
        assert lo < 0.001 and 0.003 < hi < 0.004      # fits the data

        vb.setYRange(-0.5, 0.5, padding=0)           # mouse wheel / menu min-max
        win._redraw_plot(now)
        assert not win.autoy_btn.isChecked() and win.autoy_btn.text() == "Y: manual"
        for _ in range(3):
            win._redraw_plot(now)
        assert vb.viewRange()[1] == pytest.approx([-0.5, 0.5])

        win.autoy_btn.setChecked(True)               # back to following the data
        win._redraw_plot(now)
        win._redraw_plot(now)
        assert win.autoy_btn.isChecked()
        assert 0.003 < vb.viewRange()[1][1] < 0.004

        vb.enableAutoRange(axis=vb.YAxis)            # "Auto" in the right-click menu
        win.autoy_btn.setChecked(False)
        win._redraw_plot(now)
        assert win.autoy_btn.isChecked()             # read as "auto", panel scales again
    finally:
        win.close()


def test_the_window_has_no_meter_setter_but_the_range():
    """No widget may call anything on the controller but the acquisition
    settings, acquire, the probe re-read and set_range."""
    import inspect
    from gm08.apps import gui
    src = inspect.getsource(gui)
    for name in ("set_mode", "set_auto_range", "set_units",
                 "set_display_unit", ".zero(", "set_relative"):
        assert name not in src, name


def test_settings_dialog_parses_and_applies(app):
    from gm08.apps.settings_dialog import SettingsDialog
    cfg = Config()
    meter, _ = build_sim_system(cfg, realtime=False)
    applied = []
    dlg = SettingsDialog(meter, cfg, lambda: applied.append(True))
    assert not any(g == "meter" for g, _ in dlg.w)   # no tab for the meter's settings
    dlg.w[("acquisition", "readings")][0].setText("7")
    dlg.w[("acquisition", "settle_s")][0].setText("2.5e-1")
    dlg._apply_and_close()
    assert cfg.acquisition.readings == 7 and cfg.acquisition.settle_s == 0.25
    assert applied == [True]

    dlg = SettingsDialog(meter, cfg, lambda: None)
    dlg.w[("acquisition", "readings")][0].setText("seven")
    dlg._apply_and_close()
    assert cfg.acquisition.readings == 7          # nothing half-applied


def test_settings_theme_is_a_drop_down(app):
    from PySide6 import QtWidgets
    from gm08.apps.settings_dialog import SettingsDialog
    cfg = Config()
    ctrl, _ = build_sim_system(cfg, realtime=False)
    dlg = SettingsDialog(ctrl, cfg, lambda: None)
    theme, _ = dlg.w[("ui", "theme")]
    assert isinstance(theme, QtWidgets.QComboBox)
    assert [theme.itemText(i) for i in range(theme.count())] == ["dark", "light"]
    theme.setCurrentIndex(theme.findData("light"))
    dlg._apply_and_close()
    assert cfg.ui.theme == "light"
    cfg.ui.theme = "sepia"
    dlg._refresh_widgets_from_cfg()
    assert theme.currentData() == "sepia" and "not a known value" in theme.currentText()


def test_the_panel_says_when_the_field_is_scaled(app):
    from gm08.apps.gui import MainWindow
    cfg = Config()
    meter, _ = build_sim_system(cfg, realtime=False, noise_mT=0.0)
    win = MainWindow(meter, cfg)
    try:
        cfg.calibration.field_factor = 1.25
        meter.apply_config()
        meter.poll_once()
        win._refresh()
        assert win.field_value.text() == "1.2500"
        txt = win.display_label.text()
        assert "x 1.25" in txt and "0.0010 T" in txt and "at the probe" in txt
    finally:
        win.close()


def test_settings_dialog_has_a_calibration_tab(app):
    from gm08.apps.settings_dialog import SettingsDialog
    cfg = Config()
    meter, _ = build_sim_system(cfg, realtime=False)
    dlg = SettingsDialog(meter, cfg, lambda: None)
    dlg.w[("calibration", "field_factor")][0].setText("1.1")
    dlg._apply_and_close()
    assert meter.field_factor() == 1.1


def test_acquire_offset_now_from_the_calibration_tab(app):
    """The button starts it, the dialog follows it, and the offset box shows
    the new value -- so Apply afterwards keeps it instead of sending 0."""
    from gm08.apps.settings_dialog import SettingsDialog
    cfg = Config()
    cfg.calibration.offset_readings = 2
    meter, sim = build_sim_system(cfg, realtime=False, noise_mT=0.0, field_mT=0.3)   # 3 counts on range 1
    meter.start(poll=False)
    try:
        dlg = SettingsDialog(meter, cfg, lambda: None)
        box = dlg.w[("calibration", "offset_range1_mT")][0]
        assert box.text() == "0"
        dlg._acquire_offset()
        assert not dlg.offset_btn.isEnabled()
        dlg._poll_offset()
        assert "averaging" in dlg.offset_status.text()
        meter.poll_once(); meter.poll_once()
        dlg._poll_offset()
        assert dlg.offset_btn.isEnabled()
        assert float(box.text()) == pytest.approx(0.3, rel=1e-3)
        assert "range 1" in dlg.offset_status.text()
        dlg._apply_and_close()
        assert meter.offsets_mT()[1] == pytest.approx(0.3, rel=1e-3)
    finally:
        meter.shutdown()


def test_acquire_offset_refused_shows_why(app):
    from gm08.apps.settings_dialog import SettingsDialog
    cfg = Config()
    meter, _ = build_sim_system(cfg, realtime=False)       # not started
    dlg = SettingsDialog(meter, cfg, lambda: None)
    dlg._acquire_offset()
    assert "refused" in dlg.offset_status.text() and dlg.offset_btn.isEnabled()


def test_the_panel_says_when_an_offset_is_subtracted(app):
    from gm08.apps.gui import MainWindow
    cfg = Config()
    meter, _ = build_sim_system(cfg, realtime=False, noise_mT=0.0)
    win = MainWindow(meter, cfg)
    try:
        cfg.calibration.offset_range1_mT = -0.2
        meter.apply_config()
        meter.poll_once()
        win._refresh()
        assert win.field_value.text() == "1.2000"
        assert "(meter + 0.2 mT)" in win.display_label.text()
    finally:
        win.close()
