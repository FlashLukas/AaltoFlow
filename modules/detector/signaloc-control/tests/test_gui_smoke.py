"""The GUI builds offscreen, starts with the three unreadable settings EMPTY,
sets them from the drop-downs, runs autophase from its button, and the
settings panel applies only what was edited."""

import os
import time

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("pyqtgraph")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from signaloc.config import Config
from signaloc.sim_system import build_sim_system


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _pump(qapp, s=0.3):
    t0 = time.monotonic()
    while time.monotonic() - t0 < s:
        qapp.processEvents()
        time.sleep(0.02)


def test_main_window_end_to_end(qapp):
    from signaloc.apps.gui import MainWindow
    cfg = Config()
    li, sim = build_sim_system(cfg, seed=5)
    win = MainWindow(li, cfg)
    try:
        assert [win.tabs.tabText(i) for i in range(win.tabs.count())] == \
            ["Lock-in", "Instrument"]
        _pump(qapp)
        c = win.controls
        assert c.gain.currentIndex() == -1 and c.tc.currentIndex() == -1   # unknown
        assert c.ref_badge.text() == "unknown"
        assert "ASSUMED" in c.applied.text()

        c.gain.setCurrentText("6 dB")
        c.gain.activated.emit(c.gain.currentIndex())
        c.tc.setCurrentText("10 ms")
        c.tc.activated.emit(c.tc.currentIndex())
        c.btn_2f.click()
        _pump(qapp)
        st = li.status()
        assert (st.gain, st.time_constant, st.reference) == ("6 dB", "10 ms", "2f")
        assert (sim.gain, sim.tc, sim.ref) == (2, 1, 1)
        assert "ASSUMED" not in c.applied.text()

        c.action_btns[0].click()                 # autophase
        deadline = time.monotonic() + 10
        while li.status().auto_busy and time.monotonic() < deadline:
            _pump(qapp, 0.05)
        _pump(qapp, 0.4)
        assert "autophase" in c.note.text()
        assert abs(li.status().live["theta_deg"]) < 3.0

        win.acq_btn.click()
        deadline = time.monotonic() + 5
        while (li.status().acquiring or not li.status().sample) and time.monotonic() < deadline:
            _pump(qapp, 0.05)
        _pump(qapp, 0.2)
        assert win.sample_label.text().startswith("#1")

        x, _ = win.main_tab.curves["r"].getData()
        assert x is not None and len(x) > 3
        win.main_tab.quantity.setCurrentText("DC")
        assert win.main_tab.curves["dc"].isVisible()
    finally:
        win.close()


def test_settings_panel_applies_only_edits(qapp):
    from signaloc.apps.settings_dialog import SettingsPanel
    cfg = Config()
    li, sim = build_sim_system(cfg, seed=1)
    li.start(poll=False)
    try:
        panel = SettingsPanel(li, cfg, lambda: None)
        n0 = len(sim.log)
        panel.w[("acquisition", "average_tc")][0].setText("4")
        panel.apply()
        assert cfg.acquisition.average_tc == 4.0
        assert sim.log[n0:] == []                # nothing written to the instrument
        panel.reload()
        panel.w[("demod", "gain")][0].setCurrentText("9 dB")
        panel.apply()
        assert li.status().gain == "9 dB" and sim.log[n0:] == ["L"]
    finally:
        li.shutdown()


def test_range_meter_paints_both_themes(qapp):
    from signaloc.apps import theme
    from signaloc.apps.gui import RangeMeter
    for name in ("light", "dark"):
        theme.set_theme(name)
        m = RangeMeter()
        m.resize(360, 300)
        m.set_state(1.0, -0.5, True, True, True)
        m.grab()
        m.set_state(float("nan"), None, False, False, False)
        m.grab()
    theme.set_theme("dark")
