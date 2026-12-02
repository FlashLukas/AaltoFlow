"""GUI smoke test, offscreen; skipped when the gui extra is not installed."""

import os

import numpy as np
import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from ueye.config import Config
from ueye.sim_system import build_sim_system


@pytest.fixture(scope="module")
def app():
    from PySide6 import QtWidgets
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


class _NoThread:
    """The real Camera, but start() does not launch the grab thread, so the
    test decides exactly when a frame is taken."""

    def __init__(self, cam):
        self._v = cam

    def start(self):
        self._v.start(run=False)

    def __getattr__(self, name):
        return getattr(self._v, name)

    def __setattr__(self, name, value):
        if name == "_v":
            object.__setattr__(self, name, value)
        else:
            setattr(self._v, name, value)


def _fresh(win):
    win._last_fetch = 0.0
    win._refresh()


def _build(app, live=True):
    from ueye.apps.gui import MainWindow
    cfg = Config()
    cfg.view.live_at_start = live
    cam, _ = build_sim_system(cfg, realtime=False, seed=3)
    return MainWindow(_NoThread(cam), cfg), cam


def test_window_shows_live_frames_and_readouts(app):
    win, cam = _build(app)
    try:
        cam.step()
        _fresh(win)
        img = win.view._img
        assert img is not None and (img.width(), img.height()) == (640, 512)
        assert win.big["mean"].text() not in ("—", "--")
        assert "SIMULATED" in win.kind_label.text()
        assert win.live_chk.isChecked()
        # the spin boxes follow the camera's live limits
        assert win.exp_spin.maximum() == pytest.approx(1999.95)   # at the slowest 0.5 fps
        assert win.exp_spin.value() == pytest.approx(12.5)
    finally:
        win.close()


def test_buttons_drive_the_brain(app, tmp_path):
    win, cam = _build(app, live=False)
    try:
        win.snap_btn.click()
        assert cam.status().acquiring
        cam.step()
        win.show_combo.setCurrentIndex(1)            # show the last snapshot
        _fresh(win)
        assert "#1" in win.sample_label.text()
        assert win.view._img is not None
        cam.cfg.saving.folder = str(tmp_path)
        win.save_btn.click()
        assert len(list(tmp_path.glob("*.png"))) == 1
        win.live_chk.click()
        assert cam.status().live
        win.exp_spin.setValue(3.0)
        win._apply_camera()
        assert cam.status().exposure_set_ms == pytest.approx(3.0)
    finally:
        win.close()


def test_saturated_pixels_are_painted_red(app):
    from ueye.apps.gui import to_qimage
    a = np.zeros((4, 4), np.uint8)
    a[1, 1] = 255
    q = to_qimage(a)
    c = q.pixelColor(1, 1)
    assert (c.red(), c.green()) == (230, 40) and q.pixelColor(0, 0).red() == 0


def test_settings_dialog_builds_every_group(app):
    from ueye.apps.settings_dialog import SettingsDialog
    cfg = Config()
    cam, _ = build_sim_system(cfg, realtime=False, seed=3)
    d = SettingsDialog(cam, cfg, lambda: None)
    groups = {g for g, _ in d.w}
    assert groups == set(Config._GROUPS)
    d.close()


def test_both_themes_build(app):
    from ueye.apps import theme
    from ueye.apps.gui import MainWindow
    for name in ("light", "dark"):
        theme.set_theme(name)
        cfg = Config()
        cam, _ = build_sim_system(cfg, realtime=False, seed=3)
        win = MainWindow(_NoThread(cam), cfg)
        win.close()
    theme.set_theme("dark")
