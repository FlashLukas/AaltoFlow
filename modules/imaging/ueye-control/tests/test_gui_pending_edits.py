"""Edited settings are not overwritten before Apply (developer notes gotcha #45).

The status poll keeps the boxes following the camera, but a value the user
typed and has not applied yet must survive it -- otherwise a value typed into
Exposure reverts as soon as the user clicks into Gain, and Apply sends the old
one.
"""

import pytest

pytest.importorskip("PySide6")

from ueye.config import Config  # noqa: E402
from ueye.sim_system import build_sim_system  # noqa: E402

from test_gui_smoke import _NoThread  # noqa: E402


@pytest.fixture(scope="module")
def app():
    from PySide6 import QtWidgets
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def test_camera_edits_survive_the_poll_until_apply(app):
    from ueye.apps.gui import MainWindow
    cfg = Config()
    cfg.view.live_at_start = False
    cam, _ = build_sim_system(cfg, realtime=False, seed=3)
    win = MainWindow(_NoThread(cam), cfg)
    try:
        win._refresh()
        win.exp_spin.setValue(7.0)
        win.gain_spin.setValue(25)
        for _ in range(3):
            win._refresh()                          # the status poll runs meanwhile
        assert win.exp_spin.value() == pytest.approx(7.0)
        assert win.gain_spin.value() == 25
        assert win.exp_spin in win._dirty and "border" in win.exp_spin.styleSheet()
        assert cam.status().exposure_set_ms == pytest.approx(12.5)   # nothing sent yet

        win._apply_camera()                         # BOTH reach the camera
        st = cam.status()
        assert st.exposure_set_ms == pytest.approx(7.0) and st.gain_set == 25
        assert not win._dirty and win.exp_spin.styleSheet() == ""

        # after Apply the boxes follow changes made elsewhere again
        cam.set_gain(5)
        win._refresh()
        assert win.gain_spin.value() == 5

        # Enter sends; a forced sync puts an unsent edit back
        win.gain_spin.setValue(9)
        win.gain_spin.lineEdit().returnPressed.emit()
        assert cam.status().gain_set == 9 and not win._dirty
        win.exp_spin.setValue(2.0)
        win._sync_inputs(force=True)
        assert win.exp_spin.value() == pytest.approx(7.0) and not win._dirty
    finally:
        win.close()
