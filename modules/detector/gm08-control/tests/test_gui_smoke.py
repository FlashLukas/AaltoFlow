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
        assert win.meter_labels["range"].text() == "range 1"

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


def test_the_window_has_no_meter_setter():
    """Read-only: no widget may call anything on the controller but the
    acquisition settings, acquire and the probe re-read."""
    import inspect
    from gm08.apps import gui
    src = inspect.getsource(gui)
    for name in ("set_mode", "set_range", "set_auto_range", "set_units",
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
