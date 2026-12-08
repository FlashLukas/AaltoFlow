"""The measured points as dots on the live RESULT line plot (2026-12-08).

Lukas: Plot Options > Points was ticked in the right-click menu and the plot
still showed a bare line. pyqtgraph draws that menu but never acts on it;
AaltoView wired it for its own 1-D plots (7c5d776), the suite's DataView had
not. These tests pin the same rule here: Points = dots on/off, Auto = no dots
on a line longer than POINT_LIMIT points -- on a plain line AND on the
one-line-per-run curves of an up-and-down axis.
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
sys.path.insert(0, str(Path(__file__).resolve().parent))

pytest.importorskip("PySide6")
pytest.importorskip("pyqtgraph")
xr = pytest.importorskip("xarray")

from test_data_view_segments import _loop_1d, _view      # noqa: E402


def _line(n: int):
    f = np.linspace(-50.0, 50.0, n)
    return xr.Dataset({"kerr": (("field",), np.tanh(f / 20.0), {"units": "V"})},
                      coords={"field": ("field", f, {"units": "V"})})


def _symbol(item) -> object:
    return item.opts.get("symbol")


def test_a_line_shows_its_measured_points_and_the_menu_switches_them():
    v = _view(_line(41))
    try:
        ctrl = v.plot.ctrl
        assert ctrl.pointsGroup.isChecked()
        assert _symbol(v.curve) == "o"
        ctrl.pointsGroup.setChecked(False)          # Points off: a bare line
        assert _symbol(v.curve) is None
        ctrl.pointsGroup.setChecked(True)
        assert _symbol(v.curve) == "o"
    finally:
        v.close()


def test_auto_leaves_a_long_line_without_dots():
    from aaltoview.apps.viewer import POINT_LIMIT
    v = _view(_line(POINT_LIMIT + 1))
    try:
        ctrl = v.plot.ctrl
        assert _symbol(v.curve) is None              # Auto: too many to dot
        ctrl.autoPointsCheck.setChecked(False)       # Auto off: dots anyway
        assert _symbol(v.curve) == "o"
    finally:
        v.close()


def test_every_run_of_a_loop_shows_its_points():
    v = _view(_loop_1d())
    try:
        runs = [c for c in v._seg_curves if c.isVisible()]
        assert len(runs) == 3
        assert all(_symbol(c) == "o" for c in runs)
        v.plot.ctrl.pointsGroup.setChecked(False)
        assert all(_symbol(c) is None for c in v._seg_curves if c.isVisible())
    finally:
        v.close()
