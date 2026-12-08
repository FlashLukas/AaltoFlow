"""The live RESULT plot's "latest sweep" (Lukas 2026-12-07).

A temperature x wavelength x field scan is drawn as a field x wavelength map
at one temperature; he wanted, as an option, the field loop the scan is on
NOW as a line, following the scan to the next sweep by itself -- not by
setting Y to none and dragging two sliders to the current point each time.
"""

import os
import sys
from pathlib import Path

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt":
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

pytest.importorskip("PySide6")
pytest.importorskip("pyqtgraph")
xr = pytest.importorskip("xarray")

T = np.array([300.0, 200.0, 100.0])
WL = np.array([500.0, 510.0, 520.0, 530.0])
FIELD = np.linspace(-50.0, 50.0, 11)


def _cube(done: int):
    """sig = 1000*iT + 100*iWL + field, only the first `done` points measured
    (storage order = the order an ordinary scan visits)."""
    z = (1000 * np.arange(T.size)[:, None, None]
         + 100 * np.arange(WL.size)[None, :, None] + FIELD[None, None, :])
    flat = z.astype(float).ravel()
    flat[done:] = np.nan
    return xr.Dataset({"sig": (("temperature", "wl", "field"), flat.reshape(z.shape),
                               {"units": "V"})},
                      coords={"temperature": ("temperature", T, {"units": "K"}),
                              "wl": ("wl", WL, {"units": "nm"}),
                              "field": ("field", FIELD, {"units": "V"})})


def _view(ds):
    from PySide6 import QtWidgets
    from apps.data_view import DataView
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    v = DataView(); v.resize(800, 520); v.show()
    v.set_dataset(ds)
    app.processEvents()
    return v


def _line(v):
    kind, xc, _, arr, _ = v._shown
    assert kind == "line"
    return xc, np.asarray(arr)


def test_latest_sweep_shows_the_innermost_sweep_being_measured():
    from apps.data_view import NONE_TEXT
    v = _view(_cube(done=11 * 4 + 11 + 5))    # T #1, wl #1, half a field sweep
    assert v.y_combo.currentText() != NONE_TEXT   # a map to start with
    v.latest.setChecked(True)
    assert v.x_combo.currentText() == "field"
    assert v.y_combo.currentText() == NONE_TEXT
    assert not v.x_combo.isEnabled()
    # no scan running: the last point with data
    xc, y = _line(v)
    np.testing.assert_allclose(xc, FIELD)
    np.testing.assert_allclose(y[:5], 1000 + 100 + FIELD[:5])
    assert np.isnan(y[5:]).all()
    assert "latest sweep of field" in v.status.text()


def test_it_follows_the_point_the_running_scan_reports():
    v = _view(_cube(done=T.size * WL.size * FIELD.size))   # everything measured
    v.latest.setChecked(True)
    # the scan reports where it is (zig-zag would make storage order lie)
    v.set_marker({"temperature": 100.0, "wl": 510.0, "field": 0.0},
                 index={"temperature": 2, "wl": 1, "field": 5})
    _, y = _line(v)
    np.testing.assert_allclose(y, 2000 + 100 + FIELD)
    v.set_marker({"temperature": 100.0, "wl": 520.0, "field": -50.0},
                 index={"temperature": 2, "wl": 2, "field": 0})
    _, y = _line(v)
    np.testing.assert_allclose(y, 2000 + 200 + FIELD)
    # the scan ends (mark removed): the last sweep stays on screen
    v.set_marker(None)
    v.set_dataset(v.ds)
    _, y = _line(v)
    np.testing.assert_allclose(y, 2000 + 200 + FIELD)


def test_unticking_goes_back_to_the_view_before():
    from apps.data_view import NONE_TEXT
    v = _view(_cube(done=50))
    x0, y0 = v.x_combo.currentText(), v.y_combo.currentText()
    v.latest.setChecked(True)
    v.latest.setChecked(False)
    assert (v.x_combo.currentText(), v.y_combo.currentText()) == (x0, y0)
    assert v.y_combo.currentText() != NONE_TEXT
    assert v.x_combo.isEnabled()


def test_the_choice_travels_in_the_view_state():
    v = _view(_cube(done=50))
    v.latest.setChecked(True)
    st = v.view_state()
    assert st["latest"] is True
    w = _view(_cube(done=50))
    w.apply_view_state(st)
    assert w.latest.isChecked() and w.x_combo.currentText() == "field"


def test_latest_sweep_survives_a_new_scan_and_a_watched_servers_view():
    """Lukas 2026-12-08: "latest sweep" ticked, a new scan started, and the
    plot was a 2-D map until he toggled the box. A watched scan server sends
    its own view (X/Y of its map, maybe no "latest" key at all) when its next
    scan starts; while the box is ticked, it decides X and Y."""
    from PySide6 import QtWidgets
    app = QtWidgets.QApplication.instance()
    v = _view(_cube(20))
    try:
        v.latest.setChecked(True)
        for st in ({"detector": "sig", "x": "field", "y": "wl"},
                   {"detector": "sig", "x": "field", "y": "wl", "latest": True}):
            v.blank()
            v.apply_view_state(st)             # arrives before the new data
            v.set_dataset(_cube(3))
            app.processEvents()
            assert v.latest.isChecked()
            xc, arr = _line(v)                 # a line, not the server's map
            assert np.allclose(xc, FIELD)
            assert v.y_combo.currentText() not in ("wl", "temperature")
    finally:
        v.close()
