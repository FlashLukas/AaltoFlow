"""
data_view.py -- look at an N-dimensional scan two dimensions at a time.

A measurement of frequency x X x Y is a cube; a screen is flat. This widget is
the honest way across: you say which two dims are the picture, and every dim
left over gets a row of its own -- hold it at one value (a slider you can scrub)
or average over it (all of it, or a range).

The rows are BUILT FROM THE DATA, never hardcoded. A 2-D scan gets no rows, a
5-D scan gets three, and a detector that sweeps its own frequency in hardware
(a VNA trace) contributes its axis like any other. Nothing here knows what an
instrument is.

The arithmetic lives in aaltoview (aaltoview.view) and is tested
without a screen; this file is the cockpit for it, used as the RESULT pane
of the Measurement tab (live, while the scan runs). Saved files are opened
in the data viewer (the suite's Data tab).

UP AND DOWN (2026-10-14): an axis swept up and back down (a `segments`
axis, a typed list that turns back) visits values twice. Its runs are in the
file (`<dim>_segment`, DEVELOPER_NOTES 4l); a line plot draws one line PER
RUN, a map shows ONE run at a time (or all of them against the point number)
-- never the runs folded onto one another. An axis whose points are not
evenly spaced (log, a list) is drawn with each cell reaching halfway to its
neighbours, not as if the steps were equal.

Why the old pane was not enough: it always drew the innermost two dims and
sliced everything else at index 0 -- so a frequency cube showed you the first
frequency, and said nothing about it.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pyqtgraph as pg
import xarray as xr
from PySide6 import QtCore, QtWidgets

from aaltoview.apps.widgets import DimRow  # noqa: F401  (one row widget, shared)
# The map's image item and its "drawing" choices come from AaltoView too (one
# copy, tested there and here): MapImage combines a block of points into one
# screen pixel by their mean, max or min. See _build_drawing_combo.
# POINT_LIMIT / _dots: the measured points as dots, AaltoView's own rule
# (7c5d776), shared so the suite's plot and the viewer look alike
from aaltoview.apps.viewer import MAP_REDUCE, POINT_LIMIT, MapImage, _dots
from scan_core import view as V
from apps.theme import C

NONE_TEXT = "— none —"

#: the widest an uneven map axis is redrawn on an even grid (see _even_image)
MAX_RESAMPLE = 4096


def segments_of(ds, dim: str):
    """(segment index per point, info per segment) of dimension `dim`, or None.

    From the file's own coordinates when it has them (`<dim>_segment` and
    the dim's `segments_json`, docs/DEVELOPER_NOTES.md 4l); else, for a
    numeric coordinate that turns back (an older file of a typed loop), split
    at its reversals exactly as the engine would have."""
    if ds is None or dim not in ds.coords:
        return None
    import json
    from scan_core.recipe import reversal_segments
    name = f"{dim}_segment"
    if name in ds.coords and ds[name].dims == (dim,):
        seg = np.asarray(ds[name].values).astype(int)
        try:
            info = json.loads(ds[dim].attrs.get("segments_json") or "[]")
        except ValueError:
            info = []
        n = int(seg.max()) + 1 if seg.size else 0
        if len(info) != n:
            # no (or a broken) JSON: the directions from the values themselves
            vals = np.asarray(ds[dim].values, dtype=float)
            info = []
            for k in range(n):
                idx = np.flatnonzero(seg == k)
                d = np.sign(vals[idx[-1]] - vals[idx[0]]) if idx.size > 1 else 1
                info.append({"direction": int(d or 1), "joined": int(k > 0),
                             "first": int(idx[0]) if idx.size else 0,
                             "count": int(idx.size)})
        return seg, info
    try:
        found = reversal_segments(np.asarray(ds[dim].values))
    except Exception:
        found = None
    return found


def segment_name(info: list, k: int) -> str:
    """'up' / 'down' for a two-run axis, 'seg 3 up' for more."""
    way = "up" if info[k].get("direction", 1) > 0 else "down"
    return way if len(info) <= 2 else f"seg {k + 1} {way}"


class SegDimRow(DimRow):
    """A leftover dimension that goes up AND down: held by POINT INDEX (as
    every row is), and its label says which run that point is on -- "50 mT
    · down" -- since the value alone would be ambiguous."""

    def __init__(self, dim, coords, unit, segment, info):
        self.segment, self.info = np.asarray(segment), list(info)
        super().__init__(dim, coords, unit)

    def _text(self, i: int) -> str:
        base = super()._text(i)
        try:
            return f"{base} · {segment_name(self.info, int(self.segment[i]))}"
        except Exception:
            return base


class DataView(QtWidgets.QWidget):
    """Detector + two image axes + one row per leftover dimension + the plot."""

    #: the operator changed what is shown (detector, axes, held slices, colour
    #: range, drawing) -- NOT emitted for live redraws or apply_view_state.
    #: The suite on the scan server's PC publishes view_state() on it, so a PC
    #: watching that server can show the same view (Lukas 2026-10-06).
    view_changed = QtCore.Signal()

    def __init__(self, allow_open: bool = False, title: str = "RESULT"):
        super().__init__()
        self._applying = False             # inside apply_view_state: no view_changed
        self._pending_view: dict | None = None
        self.ds: xr.Dataset | None = None
        self.path: Path | None = None
        #: Where "Open measurement…" starts looking. The suite points it at the
        #: data directory, which is where every run autosaves itself.
        self.default_dir: Path | None = None
        self._rows: list[DimRow] = []
        self._signature = None
        self._drawing = False
        #: what is on screen now, for the cursor: (kind, xc, yc, arr, z_unit),
        #: coordinates ascending exactly as drawn. None until the first draw.
        self._shown = None
        #: a HELD cursor, stored as COORDINATES (not indices), so it stays on the
        #: same physical point while a live scan redraws and the value fills in
        self._held: tuple[float, float | None] | None = None
        #: manual colour range, or None for auto
        self._z_manual: tuple[float, float] | None = None
        #: SEGMENTS: what is shown of an up-and-down axis, per dim: "lines"
        #: (one line per run, a line plot only), "index" (every point against
        #: its point number) or a run number (0, 1 ...)
        self._seg_choice: dict = {}
        self._seg_combos: dict = {}
        self._seg_sig = None
        #: original index of every shown column / row, per image axis, in
        #: the order drawn -- so a point is found by its INDEX (a value of an
        #: up-and-down axis is not unique)
        self._shown_idx: dict = {}
        #: cell edges of the map as drawn (ascending), for the cursor + marker
        self._edges: tuple | None = None
        self._seg_curves: list = []
        self._seg_lines = None             # (segment, info) while drawn as runs
        self._legend = None
        self._marker_index: dict = {}
        #: LATEST SWEEP: {dim: grid index} of the last point the scan reported,
        #: kept after the scan ends (so the last sweep stays on screen), and
        #: the view to go back to when "latest sweep" is unticked
        self._latest_index: dict = {}
        self._before_latest: dict | None = None
        self._setting_levels = False

        v = QtWidgets.QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)

        self.top = top = QtWidgets.QHBoxLayout()
        tag = QtWidgets.QLabel(title); tag.setObjectName("tag")
        top.addWidget(tag)
        if allow_open:
            self.open_btn = QtWidgets.QPushButton("Open measurement…")
            self.open_btn.clicked.connect(self._open_dialog)
            top.addWidget(self.open_btn)
        #: where add_action() puts a host's own button, so a page does not need
        #: a second toolbar of its own above this one
        self._action_slot = top.count()
        # ONE row of controls (2026-10-12: the Measurement tab gives the plot
        # at least half its height, and two rows of combos above it were a
        # row too many): show, X, Y on the left, colour and drawing right
        top.addSpacing(10)
        top.addWidget(QtWidgets.QLabel("show"))
        self.det_combo = QtWidgets.QComboBox(); self.det_combo.setMinimumWidth(110)
        self.det_combo.currentIndexChanged.connect(self._det_changed)
        top.addWidget(self.det_combo)
        self.part_combo = QtWidgets.QComboBox()
        self.part_combo.addItems(["|z|", "arg z", "Re z", "Im z"])
        self.part_combo.setFixedWidth(72)
        self.part_combo.setVisible(False)
        self.part_combo.setToolTip(
            "Which part of a complex detector to colour by.\n"
            "An average is taken on the COMPLEX value first, then this is\n"
            "applied — coherent averaging, which cancels noise (and would\n"
            "cancel the signal too if the phase were drifting).")
        self.part_combo.currentIndexChanged.connect(lambda *_: self.refresh())
        top.addWidget(self.part_combo)
        for combo in (self.det_combo, self.part_combo):
            combo.currentIndexChanged.connect(self._user_changed)

        axr = top
        axr.addSpacing(10)
        axr.addWidget(QtWidgets.QLabel("X"))
        self.x_combo = QtWidgets.QComboBox()
        self.x_combo.setMinimumWidth(90); self.x_combo.setMaximumWidth(180)
        self.x_combo.setToolTip("Which dimension runs along the bottom of the plot.")
        self.x_combo.currentIndexChanged.connect(self._axes_changed)
        axr.addWidget(self.x_combo)
        axr.addSpacing(8)
        axr.addWidget(QtWidgets.QLabel("Y"))
        self.y_combo = QtWidgets.QComboBox()
        self.y_combo.setMinimumWidth(90); self.y_combo.setMaximumWidth(180)
        self.y_combo.setToolTip(f"Which dimension runs up the side.\n"
                                f"{NONE_TEXT} plots a line against X instead of an image.")
        self.y_combo.currentIndexChanged.connect(self._axes_changed)
        axr.addWidget(self.y_combo)
        # LATEST SWEEP (Lukas 2026-12-07): a 1-D plot of the innermost sweep
        # the scan is on now -- e.g. the field loop at the current wavelength
        # and temperature -- following the scan as it moves on. Without it,
        # seeing that line meant setting Y to none and dragging every other
        # row's slider to the current point, again at every new sweep.
        axr.addSpacing(8)
        self.latest = QtWidgets.QCheckBox("latest sweep")
        self.latest.setToolTip(
            "Plot the INNERMOST sweep the scan is on now as a line (every other\n"
            "dimension held at the point being measured), and follow the scan\n"
            "to the next sweep by itself. For a detector that returns a trace\n"
            "(a VNA, a spectrum) it is the latest trace.\n"
            "Untick to go back to the view you had before.")
        self.latest.toggled.connect(self._latest_toggled)
        axr.addWidget(self.latest)
        axr.addStretch(1)
        # The colour (z) scale. AUTO = 1st..99th percentile of what is shown,
        # recomputed at every redraw. Typing a limit or dragging the colour
        # bar's handles switches to MANUAL, and a manual scale is KEPT through
        # the live redraws of a running scan (auto would undo it twice a second).
        axr.addWidget(QtWidgets.QLabel("colour"))
        self.z_auto = QtWidgets.QCheckBox("auto")
        self.z_auto.setChecked(True)
        self.z_auto.setToolTip("Colour range from the 1st..99th percentile of the map,\n"
                               "so one hot pixel does not flatten it. Untick, type\n"
                               "min/max or drag the colour bar to fix the range.")
        self.z_auto.toggled.connect(self._z_auto_toggled)
        axr.addWidget(self.z_auto)
        self.z_lo = QtWidgets.QLineEdit(); self.z_hi = QtWidgets.QLineEdit()
        for w, tip in ((self.z_lo, "colour scale minimum"),
                       (self.z_hi, "colour scale maximum")):
            w.setFixedWidth(72); w.setToolTip(tip); w.setPlaceholderText(tip.split()[-1])
            # parsed with float(), not a QDoubleValidator: the validator follows
            # the Windows locale and would want "0,004" (root gotcha #18)
            w.editingFinished.connect(self._z_typed)
            axr.addWidget(w)
        axr.addSpacing(14)
        axr.addWidget(QtWidgets.QLabel("drawing"))
        self.reduce_combo = self._build_drawing_combo()
        axr.addWidget(self.reduce_combo)
        v.addLayout(top)
        for combo in (self.x_combo, self.y_combo, self.reduce_combo):
            combo.currentIndexChanged.connect(self._user_changed)

        # the SEGMENT chooser(s): one per image axis that goes up and down
        self.seg_bar = QtWidgets.QHBoxLayout()
        self.seg_bar.setSpacing(6)
        v.addLayout(self.seg_bar)

        self.rows_box = QtWidgets.QVBoxLayout()
        self.rows_box.setSpacing(3)
        v.addLayout(self.rows_box)

        self.glw = pg.GraphicsLayoutWidget()
        self.plot = self.glw.addPlot()
        self.plot.setLabel("bottom", "—"); self.plot.setLabel("left", "—")
        # row-major declared HERE, not inherited from a global set by whoever
        # imported scan_builder first -- without it the map draws transposed.
        #
        # autoDownsample: a map with more points than the screen has pixels
        # (a 21 000-point spectrum on a ~600 px wide plot) is reduced BEFORE it
        # is drawn, one block of points per pixel. Without it Qt shrinks the
        # image by SAMPLING rows and columns, and a one-point line -- a
        # generator tone, a narrow resonance -- falls between the samples and
        # shows as dashes or not at all (2026-10-03). MapImage (AaltoView) lets
        # that block be combined by its max or min instead of pyqtgraph's mean,
        # which would dilute the same line ~35x; the "drawing" combo picks.
        self.img = MapImage(axisOrder="row-major", autoDownsample=True)
        self.img.set_reduce(self.reduce_combo.currentData())
        self.plot.addItem(self.img)
        self.cbar = pg.ColorBarItem(colorMap=pg.colormap.get("magma"))
        self.cbar.setImageItem(self.img, insert_in=self.plot)
        self.cbar.sigLevelsChangeFinished.connect(self._bar_dragged)
        self.curve = self.plot.plot([], [], pen=pg.mkPen(C["accent"], width=2))
        # The measured points as dots on a line plot, switched in the plot's
        # own right-click menu, Plot Options > Points (Lukas 2026-12-08: the
        # menu was ticked and showed no points -- pyqtgraph draws that menu
        # but never acts on it). Same rule as AaltoView's 1-D plots: Points =
        # dots on/off, Auto = no dots on a line longer than POINT_LIMIT.
        ctrl = self.plot.ctrl
        ctrl.pointsGroup.setChecked(True)
        ctrl.autoPointsCheck.setChecked(True)
        ctrl.pointsGroup.toggled.connect(lambda *_: self.refresh())
        ctrl.autoPointsCheck.toggled.connect(lambda *_: self.refresh())
        # the cursor: a dashed crosshair on the map, a dot on a line plot
        pen = pg.mkPen(C["accent"], width=1, style=QtCore.Qt.DashLine)
        self.vline = pg.InfiniteLine(angle=90, pen=pen)
        self.hline = pg.InfiniteLine(angle=0, pen=pen)
        self.dot = pg.ScatterPlotItem(size=9, pen=pg.mkPen(C["text"]),
                                      brush=pg.mkBrush(C["accent"]))
        for it in (self.vline, self.hline, self.dot):
            it.setVisible(False)
            self.plot.addItem(it, ignoreBounds=True)
        # WHERE the running scan is (set_marker): the cell just measured,
        # outlined on a map; a solid vertical line on a 1-D plot; a line
        # across the map when only one of its two coordinates is known (a fly
        # scan reports whole rows). Solid, so it is never mistaken for the
        # dashed cursor above. Drawn in the text colour, which stands out
        # against the colour map in both themes.
        mpen = pg.mkPen(C["text"], width=2)
        self.mark_rect = QtWidgets.QGraphicsRectItem()
        self.mark_rect.setPen(mpen)
        self.mark_vline = pg.InfiniteLine(angle=90, pen=mpen)
        self.mark_hline = pg.InfiniteLine(angle=0, pen=mpen)
        for it in (self.mark_rect, self.mark_vline, self.mark_hline):
            it.setVisible(False)
            self.plot.addItem(it, ignoreBounds=True)
        #: {dim name: coordinate} of the point to mark, or None
        self._marker: dict | None = None
        self.plot.scene().sigMouseMoved.connect(self._hover)
        self.plot.scene().sigMouseClicked.connect(self._clicked)
        v.addWidget(self.glw, 1)

        self.readout = QtWidgets.QLabel(self.HINT)
        self.readout.setStyleSheet(f"color:{C['accent']};")
        self.readout.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        v.addWidget(self.readout)

        self.status = QtWidgets.QLabel("")
        self.status.setWordWrap(True)
        self.status.setStyleSheet(f"color:{C['muted']}; font-size:11px;")
        v.addWidget(self.status)

    HINT = "point at the plot to read a value · click to hold the cursor"

    def add_action(self, w: QtWidgets.QWidget) -> None:
        """Put a host's button in this widget's own toolbar, next to Open."""
        self.top.insertWidget(self._action_slot, w)
        self._action_slot += 1

    # ---- data in ----------------------------------------------------------
    def set_dataset(self, ds: xr.Dataset | None, path: Path | None = None) -> None:
        """Show `ds`. Called once for a file, and repeatedly during a live run --
        which is why the controls are only rebuilt when the SHAPE changes. A
        slider that jumped back to zero every redraw would be unusable."""
        self.ds = ds
        self.path = Path(path) if path else None
        if ds is None:
            return
        # A TEXT variable (a string detector, 2026-10-04) has nothing to draw:
        # it is in the file, not in the plot. An enum is drawn as its code.
        names = [n for n in V.detector_names(ds)
                 if not (n in ds.data_vars and ds[n].dtype.kind in "OSU")]
        listed =[self.det_combo.itemText(i) for i in range(self.det_combo.count())]
        if names != listed:
            self._fill(self.det_combo, names, keep=self.det_combo.currentText())
        self._default_drawing()
        self._rebuild_controls()
        if self._pending_view is not None:
            # a view that arrived before the data it is about
            pending, self._pending_view = self._pending_view, None
            self.apply_view_state(pending)
            return
        self.refresh()

    def blank(self) -> None:
        """An empty plot: a new scan has started and has no point yet.

        The operator's choices (detector, X / Y, colour range, drawing) stay,
        so the next scan's first snapshot is drawn the way the last one was;
        only the picture and the cursor go. set_dataset(None) keeps the old
        picture on purpose (nothing else to show) -- this is the explicit
        "what you see is gone" for a watched scan server (2026-12-07)."""
        self.ds = None
        self.path = None
        self._shown = None
        self._edges = None
        self._held = None
        # "latest sweep" follows the point the scan reports; the old scan's
        # point must not hold the new scan's first snapshot at the wrong sweep
        self._latest_index = {}
        self.img.clear()
        self.curve.setData([], [])
        self._clear_seg_lines()
        for it in (self.vline, self.hline, self.dot, self.mark_rect,
                   self.mark_vline, self.mark_hline):
            it.setVisible(False)
        self.readout.setText(self.HINT)
        self.status.setText("")

    # ---- the view as data (scan server watchers follow it) ----------------
    def _user_changed(self, *_):
        if not self._applying and self.ds is not None:
            self.view_changed.emit()

    def view_state(self) -> dict:
        """What is shown, as plain JSON: detector, part, X, Y, every other
        dimension's row (hold/average and where), colour range, drawing."""
        return {"detector": self.det_combo.currentText(),
                "part": self.part_combo.currentText(),
                "x": self.x_combo.currentText(),
                "y": self.y_combo.currentText(),
                "rows": {r.dim: list(r.state()) for r in self._rows},
                "z": list(self._z_manual) if self._z_manual else None,
                "drawing": self.reduce_combo.currentData(),
                "segments": dict(self._seg_choice),
                "latest": self.latest.isChecked()}

    def apply_view_state(self, st: dict) -> None:
        """Show `st` (from view_state(), possibly another PC's). What does not
        fit this data -- a detector or dimension it does not have -- is left
        as it is; a view that comes before any data is kept until data comes."""
        if not isinstance(st, dict):
            return
        if self.ds is None:
            self._pending_view = dict(st)
            return
        self._applying = True
        try:
            det = st.get("detector")
            if det and self.det_combo.findText(det) >= 0 and det != self.det_combo.currentText():
                self.det_combo.blockSignals(True)
                self.det_combo.setCurrentText(det)
                self.det_combo.blockSignals(False)
                self._default_drawing()
                self._rebuild_controls()
            for combo, key in ((self.x_combo, "x"), (self.y_combo, "y")):
                val = st.get(key)
                if val and combo.findText(val) >= 0:
                    combo.blockSignals(True)
                    combo.setCurrentText(val)
                    combo.blockSignals(False)
            self._rebuild_controls()
            rows = st.get("rows") or {}
            for r in self._rows:
                s = rows.get(r.dim)
                if isinstance(s, (list, tuple)) and len(s) == 4:
                    r.restore(tuple(s))
            segs = st.get("segments")
            if isinstance(segs, dict):
                self._seg_choice.update({k: v for k, v in segs.items()
                                         if isinstance(v, (int, str))})
                self._seg_sig = None
                self._rebuild_seg_bar()
            part = st.get("part")
            if part and self.part_combo.findText(part) >= 0:
                self.part_combo.blockSignals(True)
                self.part_combo.setCurrentText(part)
                self.part_combo.blockSignals(False)
            i = self.reduce_combo.findData(st.get("drawing"))
            if i >= 0:
                self.reduce_combo.setCurrentIndex(i)
            z = st.get("z")
            if isinstance(z, (list, tuple)) and len(z) == 2:
                self.set_z_range(z[0], z[1])
            else:
                self.set_z_range(None)
            if "latest" in st and bool(st["latest"]) != self.latest.isChecked():
                self.latest.setChecked(bool(st["latest"]))
        finally:
            self._applying = False

    def load_file(self, path: str | Path) -> None:
        from scan_core.data import load
        ds = load(path)
        # read it fully now: the file handle is not kept open behind a live plot
        self.set_dataset(ds.load(), Path(path))
        ds.close()

    # ---- controls ---------------------------------------------------------
    @staticmethod
    def _fill(combo: QtWidgets.QComboBox, items: list[str], keep: str | None = None):
        combo.blockSignals(True)
        combo.clear()
        combo.addItems(items)
        if keep and keep in items:
            combo.setCurrentText(keep)
        combo.blockSignals(False)

    def _current_da(self) -> xr.DataArray | None:
        if self.ds is None or not len(self.ds.data_vars):
            return None
        name = self.det_combo.currentText() or V.detector_names(self.ds)[0]
        try:
            return V.detector(self.ds, name)
        except Exception:
            return None

    def _rebuild_controls(self):
        """Axis combos when the SHAPE moves; dim rows when the axis choice does.

        Both are guarded, because this runs on every live redraw. Tearing the
        rows down and building them again several times a second would fight the
        slider the operator is dragging, and reset it while they drag.
        """
        da = self._current_da()
        if da is None:
            return
        dims = list(da.dims)
        sig = (self.det_combo.currentText(), tuple((d, int(da.sizes[d])) for d in dims))
        if sig != self._signature:
            # keep the operator's axis choice when only the detector changed but
            # the cube has the same shape -- switching |z| to arg z should not
            # throw away the view they set up.
            same_dims = self._signature is not None and self._signature[1] == sig[1]
            self._signature = sig
            self.part_combo.setVisible(bool(np.iscomplexobj(da.values)))
            dx, dy = V.default_axes(da)
            x_keep = self.x_combo.currentText() if same_dims else None
            y_keep = self.y_combo.currentText() if same_dims else None
            if not same_dims:
                self._latest_index = {}        # another scan: its own points
            if self.latest.isChecked():
                x_keep, y_keep = dims[-1], NONE_TEXT
            self._fill(self.x_combo, dims, keep=x_keep or dx)
            self._fill(self.y_combo, [NONE_TEXT] + dims, keep=y_keep or (dy or NONE_TEXT))

        if self.latest.isChecked():
            # while "latest sweep" is ticked IT decides X and Y -- also when
            # something else just set them: a watched scan server's view (its
            # own map) or a new scan's first snapshot. Lukas 2026-12-08: the
            # box stayed ticked and the plot came back as a 2-D map until he
            # toggled it again.
            self._latest_axes(da)
        want = [d for d in dims
                if d not in (self.x_combo.currentText(), self.y_combo.currentText())]
        if ([r.dim for r in self._rows] == want
                and all(r.n == da.sizes[r.dim] for r in self._rows)):
            # Same rows -- but a new scan (or file) of the same SHAPE can have
            # other coordinate VALUES: refresh the labels, keep the operator's
            # index / range. Without this the map showed the 6 GHz slice under
            # a row still saying "1 GHz" (found in AaltoView, 2026-09-28).
            for r in self._rows:
                coords, unit = self._coords(r.dim, da)
                if (unit != r.unit or len(coords) != len(r.coords)
                        or not np.array_equal(coords, r.coords)):
                    r.set_axis(coords, unit)
            return
        keep_rows = {r.dim: r.state() for r in self._rows}
        for r in self._rows:
            self.rows_box.removeWidget(r)
            # setParent(None) as well: removeWidget only takes it out of the
            # LAYOUT, and a widget that still has a parent keeps painting where
            # it last was -- the old row shows through the new one until the
            # deleteLater finally lands.
            r.setParent(None)
            r.deleteLater()
        self._rows = []
        for d in want:
            coords, unit = self._coords(d, da)
            seg = segments_of(self.ds, d)
            row = (SegDimRow(d, coords, unit, *seg) if seg is not None
                   else DimRow(d, coords, unit))
            if d in keep_rows:
                row.restore(keep_rows[d])
            row.changed.connect(self.refresh)
            row.changed.connect(self._user_changed)
            self.rows_box.addWidget(row)
            self._rows.append(row)

    def _coords(self, d, da):
        """(coordinate values, unit) of dimension `d`; indices if it has none."""
        if d in self.ds.coords:
            return (np.asarray(self.ds[d].values),
                    self.ds[d].attrs.get("units", ""))
        return np.arange(da.sizes[d]), ""

    def _det_changed(self):
        # a fixed range belongs to the detector it was set on -- a lock-in
        # voltage range makes no sense on a stage position
        self.z_auto.setChecked(True)
        self._default_drawing()
        self._rebuild_controls()
        self.refresh()

    def _axes_changed(self):
        if self._drawing:
            return
        self._rebuild_controls()
        self.refresh()

    # ---- drawing ----------------------------------------------------------
    def refresh(self):
        da = self._current_da()
        if da is None:
            return
        x = self.x_combo.currentText()
        y = self.y_combo.currentText()
        y = None if y in ("", NONE_TEXT) else y
        if x not in da.dims:
            return
        if y == x:
            self.status.setText("X and Y must be different dimensions.")
            return
        part = {"|z|": "abs", "arg z": "arg", "Re z": "real",
                "Im z": "imag"}.get(self.part_combo.currentText(), "abs")
        if self.latest.isChecked():
            self._hold_latest(da, x)
        slices = {r.dim: r.slice_() for r in self._rows}
        self._rebuild_seg_bar()
        da, self._seg_lines = self._select_segments(da, x, y)
        try:
            red = V.reduce_cube(da, x, y, slices, part)
        except Exception as exc:
            self.status.setText(str(exc))
            return

        self._drawing = True
        try:
            self._draw(red)
        finally:
            self._drawing = False

    def _draw(self, red: V.Reduced):
        ds = self.ds
        arr = np.asarray(red.data.values, dtype=float)
        self._clear_seg_lines()
        if red.y:
            self.curve.setData([], [])
            xc = np.asarray(self._red_coord(red, red.x, arr.shape[1]), dtype=float)
            yc = np.asarray(self._red_coord(red, red.y, arr.shape[0]), dtype=float)
            xi = self._shown_idx.get(red.x, np.arange(xc.size))
            yi = self._shown_idx.get(red.y, np.arange(yc.size))
            # The image is stretched over min..max of each coordinate, and an
            # ImageItem always draws column 0 at the LEFT. A scan that ran
            # downwards (field 100 -> 0 mT, the usual way to sweep a magnet) has
            # column 0 at 100 mT, so without this flip the whole map is drawn
            # mirrored -- a Kittel line that rises with field appears to fall.
            # Nothing errors; the picture is simply wrong. Put both axes in
            # ascending order before drawing.
            if xc.size > 1 and xc[0] > xc[-1]:
                arr, xc, xi = arr[:, ::-1], xc[::-1], xi[::-1]
            if yc.size > 1 and yc[0] > yc[-1]:
                arr, yc, yi = arr[::-1, :], yc[::-1], yi[::-1]
            notes = []
            # An axis that is not monotonic even so (an older file, a loop
            # nobody split) cannot be drawn against its values without
            # folding it: drawn against the point number, and said.
            if not self._monotonic(xc):
                xc = np.arange(xc.size, dtype=float); xi = np.arange(xc.size)
                notes.append(f"{red.x} turns back: drawn by point #")
            if not self._monotonic(yc):
                yc = np.arange(yc.size, dtype=float); yi = np.arange(yc.size)
                notes.append(f"{red.y} turns back: drawn by point #")
            self._shown_idx = {red.x: np.asarray(xi), red.y: np.asarray(yi)}
            arr = np.ascontiguousarray(arr)        # a reversed view has negative strides
            lo, hi = self._z_manual or self._levels(arr)
            # Each cell reaches HALFWAY to its neighbours (cell_edges): on an
            # even grid that is the old "centred on its coordinate"; on an
            # uneven one (log, a list) a cell is as wide as its own gaps, not
            # one average step -- which put the points of a log axis far from
            # their pixels. An image item can only stretch evenly, so an
            # uneven axis is redrawn on a fine even grid first (_even_image).
            xe, ye = self.cell_edges(xc), self.cell_edges(yc)
            self._edges = (xe, ye)
            img, rx, ry = self._even_image(arr, xe, ye)
            self.img.setImage(img, levels=(lo, hi))
            self.img.setRect(QtCore.QRectF(rx[0], ry[0], rx[1] - rx[0], ry[1] - ry[0]))
            self.img.setVisible(True)
            self._setting_levels = True
            try:
                self.cbar.setImageItem(self.img)
                # pyqtgraph ROUNDS dragged levels to multiples of `rounding`,
                # default 1: on a 0.004..0.014 map the first drag snapped the
                # range to 0..1. Scale it to the data -- ~1/1000 of the span.
                self.cbar.rounding = self._rounding(lo, hi)
                self.cbar.setLevels((lo, hi))
            finally:
                self._setting_levels = False
            if self._z_manual is None:
                self._show_z(lo, hi)
            self.plot.setLabel("bottom", self._axis_label(red.x))
            self.plot.setLabel("left", self._axis_label(red.y))
            self._shown = ("map", xc, yc, arr, red.data.attrs.get("units", ""))
        else:
            notes = []
            self.img.setVisible(False)
            self._edges = None
            xc = np.asarray(self._red_coord(red, red.x, arr.shape[0]), dtype=float)
            self._shown_idx = {red.x: self._shown_idx.get(red.x, np.arange(xc.size))}
            if self._seg_lines is not None:
                # ONE LINE PER RUN of an up-and-down axis: a hysteresis loop
                # is two branches, not one line folded back on itself
                self.curve.setData([], [])
                self._draw_seg_lines(xc, arr, *self._seg_lines)
            else:
                self.curve.setData(xc, arr, **_dots(C["accent"], self._dot_size(xc.size)))
            self.plot.setLabel("bottom", self._axis_label(red.x))
            unit = red.data.attrs.get("units", "")
            self.plot.setLabel("left", f"{self.det_combo.currentText()} [{unit}]".strip())
            self._shown = ("line", xc, None, arr, unit)
        self._update_cursor()
        self._place_marker()

        bits = []
        if red.averaged > 1:
            bits.append(f"each point is a mean of {red.averaged}")
        if red.coverage < 0.999:
            bits.append(f"{red.coverage * 100:.0f} % measured so far "
                        f"(missing points are skipped, not zero)")
        if red.note:
            bits.append(red.note)
        if self.latest.isChecked() and not red.y:
            bits.append(f"latest sweep of {red.x}")
        bits += notes
        if self.path:
            bits.append(self.path.name)
        self.status.setText(" · ".join(bits))

    # ---- LATEST SWEEP ---------------------------------------------------------
    def _latest_toggled(self, on: bool) -> None:
        if on:
            # remember the view to come back to (not the detector: whatever
            # is chosen while following stays chosen)
            self._before_latest = self.view_state()
            self._before_latest.pop("detector", None)
            self._before_latest.pop("part", None)
            self._before_latest["latest"] = False
            if self._current_da() is not None:
                self._rebuild_controls()          # sets the axes (_latest_axes)
        # X and Y are decided by "latest sweep" while it is ticked
        for combo in (self.x_combo, self.y_combo):
            combo.setEnabled(not on)
        if not on and self._before_latest is not None:
            back, self._before_latest = self._before_latest, None
            self.apply_view_state(back)
        self.refresh()
        self._user_changed()

    def _latest_axes(self, da) -> None:
        """X = the innermost dim (the sweep), Y = none. Only when they are
        not so already: an up-and-down sweep is then shown WHOLE (every run,
        one line each) -- set once, so the operator can still pick a run."""
        inner = da.dims[-1]
        if (self.x_combo.currentText(), self.y_combo.currentText()) == (inner, NONE_TEXT):
            return
        for combo, val in ((self.x_combo, inner), (self.y_combo, NONE_TEXT)):
            combo.blockSignals(True)
            combo.setCurrentText(val)
            combo.blockSignals(False)
        if segments_of(self.ds, inner) is not None:
            self._seg_choice[inner] = "lines"
            self._seg_sig = None

    def _hold_latest(self, da, x: str) -> None:
        """Hold every row at the point the scan is on (or, with no scan
        running, the last point measured), so the line is that sweep."""
        idx = {d: i for d, i in self._latest_index.items()
               if d in da.dims and 0 <= int(i) < da.sizes[d]}
        if not idx:
            idx = self.last_measured_index(da, x)
        for r in self._rows:
            i = idx.get(r.dim)
            if i is None:
                continue
            st = r.state()
            if st[0] != "at" or st[1] != int(i):
                r.restore(("at", int(i)) + tuple(st[2:]))

    @staticmethod
    def last_measured_index(da, x: str) -> dict:
        """{dim: index} of the last point with data, every dim but `x`, in
        storage order -- what "latest" means for a file nobody is measuring.
        (Under zig-zag the order visited differs; a running scan reports its
        point, which is used instead.)"""
        other = [d for d in da.dims if d != x]
        if not other:
            return {}
        fin = np.isfinite(np.asarray(da.values))
        m = fin.any(axis=da.dims.index(x)) if x in da.dims else fin
        flat = np.flatnonzero(m.ravel())
        if not flat.size:
            return {}
        return dict(zip(other, (int(i) for i in np.unravel_index(flat[-1], m.shape))))

    # ---- cursor -------------------------------------------------------------
    def _hit(self, scene_pos):
        """(i, j) of the point under `scene_pos`, or None if it is off the data.

        On a map the answer is the PIXEL under the mouse: the image is stretched
        evenly over min..max, so on an uneven axis the nearest coordinate and
        the pixel you are pointing at can differ, and the pixel is what you see.
        On a line plot it is the nearest measured x.
        """
        if self._shown is None or not self.plot.sceneBoundingRect().contains(scene_pos):
            return None
        p = self.plot.vb.mapSceneToView(scene_pos)
        kind, xc, yc, arr, _ = self._shown
        if kind == "line":
            if xc.size == 0:
                return None
            dx = np.abs(xc - p.x())
            near = np.flatnonzero(dx == np.nanmin(dx))
            if near.size > 1:
                # the same x twice (the up and the down run): the one whose
                # value is nearer the mouse
                dy = np.abs(np.asarray(arr, dtype=float)[near] - p.y())
                if np.any(np.isfinite(dy)):
                    return int(near[int(np.nanargmin(dy))]), None
            return int(near[0]), None
        if self._edges is None:
            return None
        xe, ye = self._edges
        if not (xe[0] <= p.x() <= xe[-1] and ye[0] <= p.y() <= ye[-1]):
            return None
        # the CELL under the mouse, by its edges (an uneven axis has cells
        # of different widths)
        i = int(np.clip(np.searchsorted(xe, p.x(), side="right") - 1, 0, xe.size - 2))
        j = int(np.clip(np.searchsorted(ye, p.y(), side="right") - 1, 0, ye.size - 2))
        return i, j

    def _text(self, i: int, j: int | None) -> str:
        kind, xc, yc, arr, unit = self._shown
        x_dim = self.x_combo.currentText()
        z = arr[i] if j is None else arr[j, i]
        zt = "not measured yet" if not np.isfinite(z) else f"{z:.6g} {unit}".strip()
        where = f"{x_dim} = {xc[i]:g}"
        if j is not None:
            where += f"   {self.y_combo.currentText()} = {yc[j]:g}"
        return f"{where}   →   {self.det_combo.currentText()} = {zt}"

    def _hover(self, pos):
        if self._held is not None or self._shown is None:
            return                     # a held cursor keeps the readout
        hit = self._hit(pos)
        self.readout.setText(self.HINT if hit is None
                             else self._text(*hit) + "   (click to hold)")

    def _clicked(self, ev):
        if ev.button() != QtCore.Qt.LeftButton:
            return                     # right-click is pyqtgraph's menu
        hit = self._hit(ev.scenePos())
        if hit is None:                # a click off the data lets go
            self._held = None
            self._update_cursor()
            return
        kind, xc, yc, _, _ = self._shown
        i, j = hit
        self._held = (float(xc[i]), None if j is None else float(yc[j]))
        self._held_i = i
        self._update_cursor()

    def _update_cursor(self):
        """Re-place the held cursor on the current picture (after every redraw)."""
        shown = self._shown
        hold = self._held
        if hold is not None and shown is not None:
            kind, xc, yc, arr, _ = shown
            if (kind == "map") != (hold[1] is not None) or xc.size == 0:
                hold = None            # map <-> line switch: the point means nothing now
        if hold is None:
            self._held = None
            for it in (self.vline, self.hline, self.dot):
                it.setVisible(False)
            self.readout.setText(self.HINT)
            return
        i = int(np.argmin(np.abs(xc - hold[0])))
        hi_ = getattr(self, "_held_i", None)
        if hi_ is not None and hi_ < xc.size and xc[hi_] == hold[0]:
            i = hi_                    # the held point itself, not its twin
        if kind == "map":
            j = int(np.argmin(np.abs(yc - hold[1])))
            self.vline.setPos(float(xc[i])); self.hline.setPos(float(yc[j]))
            self.vline.setVisible(True); self.hline.setVisible(True)
            self.dot.setVisible(False)
        else:
            j = None
            y = float(arr[i]) if np.isfinite(arr[i]) else float("nan")
            self.dot.setData([float(xc[i])], [y])
            self.dot.setVisible(bool(np.isfinite(y)))
            self.vline.setVisible(False); self.hline.setVisible(False)
        self.readout.setText(self._text(i, j) + "   (held -- click off the data to release)")

    # ---- the running scan's point -------------------------------------------
    def set_marker(self, coords: dict | None, index: dict | None = None) -> None:
        """Mark the point a running scan has just measured.

        `coords` = {dim name: coordinate value} (from the engine's `where`),
        None to remove the mark. COORDINATES, not indices, for the same reason
        as the held cursor: the picture is drawn in ascending order and may be
        flipped, and a value finds its cell either way. A dim that is not on
        screen (held by a slider, or averaged) is simply not used.
        """
        self._marker = dict(coords) if coords else None
        #: {dim: grid index} of the same point (the engine's where["axes"][k]["i"]):
        #: used for an axis whose values repeat (up and down), where a value
        #: alone could be either run
        self._marker_index = dict(index or {})
        if self._marker_index:
            moved = self._latest_index.items() ^ self._marker_index.items()
            self._latest_index = dict(self._marker_index)
            if self.latest.isChecked() and any(d != self.x_combo.currentText()
                                               for d, _ in moved):
                # the scan moved on to another sweep: show that one now, not
                # at the next live redraw (which only comes with new data)
                self.refresh()
                return
        self._place_marker()

    def _place_marker(self):
        shown, mark = self._shown, self._marker
        for it in (self.mark_rect, self.mark_vline, self.mark_hline):
            it.setVisible(False)
        if shown is None or not mark:
            return
        kind, xc, yc, _, _ = shown
        xd, yd = self.x_combo.currentText(), self.y_combo.currentText()
        x = mark.get(xd)
        y = mark.get(yd) if kind == "map" else None
        if x is not None and y is not None and self._edges is not None:
            # the whole cell, exactly where _draw put it
            i, j = self._marker_pos(xd, x, xc), self._marker_pos(yd, y, yc)
            if i is None or j is None:
                return                     # on a run that is not shown
            xe, ye = self._edges
            self.mark_rect.setRect(QtCore.QRectF(float(xe[i]), float(ye[j]),
                                                 float(xe[i + 1] - xe[i]),
                                                 float(ye[j + 1] - ye[j])))
            self.mark_rect.setVisible(True)
        elif x is not None:
            i = self._marker_pos(xd, x, xc)
            if i is None:
                return
            x = float(xc[i])
            self.mark_vline.setPos(float(x)); self.mark_vline.setVisible(True)
        elif y is not None:
            self.mark_hline.setPos(float(y)); self.mark_hline.setVisible(True)

    def _marker_pos(self, dim: str, value, c: np.ndarray):
        """Where the marked point is among the shown coordinates `c`: by its
        grid INDEX when known and the axis is drawn by index or one run of
        it (a value of an up-and-down axis is not unique), else the nearest
        value. None = the point is not on screen (another run)."""
        i = self._marker_index.get(dim)
        shown = self._shown_idx.get(dim)
        if i is not None and shown is not None and segments_of(self.ds, dim) is not None:
            hit = np.flatnonzero(np.asarray(shown) == int(i))
            return int(hit[0]) if hit.size else None
        try:
            return int(np.argmin(np.abs(c - float(value))))
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _half_step(c: np.ndarray, i: int) -> float:
        """Half the spacing around c[i]: half a pixel on the map."""
        if c.size > 1:
            return abs(float(c[min(i + 1, c.size - 1)] - c[max(i - 1, 0)])) / (
                2 * (min(i + 1, c.size - 1) - max(i - 1, 0)))
        lo, hi = DataView._extent(c)
        return (hi - lo) / 2

    def _coord(self, dim: str, n: int) -> np.ndarray:
        if self.ds is not None and dim in self.ds.coords:
            return np.asarray(self.ds[dim].values)
        return np.arange(n)

    @staticmethod
    def _red_coord(red, dim: str, n: int) -> np.ndarray:
        """The coordinate of `dim` as it is in the REDUCED data: one run of
        an up-and-down axis, or the point numbers, when that was chosen."""
        if dim in red.data.coords and red.data[dim].size == n:
            return np.asarray(red.data[dim].values)
        return np.arange(n)

    def _axis_label(self, dim: str) -> str:
        if self._seg_choice_for(dim) == "index":
            return f"point # of {dim}"
        unit = (self.ds[dim].attrs.get("units", "")
                if self.ds is not None and dim in self.ds.coords else "")
        return f"{dim} [{unit}]" if unit else dim

    # ---- SEGMENTS: an axis swept up and down (2026-10-14) ---------------------
    def _is_map(self) -> bool:
        return self.y_combo.currentText() not in ("", NONE_TEXT)

    def _seg_options(self, dim: str) -> list[tuple[str, object]]:
        """(text, choice) for the chooser of `dim`: one line per run (a line
        plot), each run on its own, or everything against the point number."""
        seg = segments_of(self.ds, dim)
        if seg is None:
            return []
        info = seg[1]
        opts = [] if self._is_map() else [("every run, one line each", "lines")]
        opts += [(f"{segment_name(info, k)}  ({k + 1} of {len(info)})", k)
                 for k in range(len(info))]
        opts.append(("all, by point #", "index"))
        return opts

    def _seg_choice_for(self, dim: str):
        """What is shown of `dim` now (None = it has no runs). A map never
        shows the runs folded: its default is the FIRST run."""
        opts = self._seg_options(dim) if self.ds is not None else []
        if not opts:
            return None
        valid = [c for _, c in opts]
        c = self._seg_choice.get(dim)
        if c in valid:
            return c
        return valid[0]

    def _rebuild_seg_bar(self) -> None:
        """One chooser per image axis that goes up and down, rebuilt only
        when what it offers changes (not on every live redraw)."""
        if self.ds is None:
            return
        dims = [d for d in (self.x_combo.currentText(), self.y_combo.currentText())
                if d and d != NONE_TEXT]
        want = [(d, tuple(t for t, _ in self._seg_options(d))) for d in dims]
        want = [w for w in want if w[1]]
        if want == self._seg_sig:
            return
        self._seg_sig = want
        while self.seg_bar.count():
            w = self.seg_bar.takeAt(0).widget()
            if w is not None:
                w.setParent(None)             # (see the rows: not only the layout)
                w.deleteLater()
        self._seg_combos = {}
        for d, _ in want:
            lbl = QtWidgets.QLabel(f"{d} runs")
            lbl.setStyleSheet(f"color:{C['muted']};")
            combo = QtWidgets.QComboBox()
            combo.setToolTip(
                f"{d} goes up AND down: the same value is measured on more than\n"
                f"one run (a hysteresis loop). A line plot can draw every run as\n"
                f"its own line; a map shows ONE run at a time (it cannot draw two\n"
                f"values in one cell), or every point against its point number.")
            for text, c in self._seg_options(d):
                combo.addItem(text, c)
            i = combo.findData(self._seg_choice_for(d))
            combo.setCurrentIndex(max(0, i))
            combo.currentIndexChanged.connect(
                lambda _i, d=d, cb=combo: self._seg_picked(d, cb))
            self.seg_bar.addWidget(lbl)
            self.seg_bar.addWidget(combo)
            self._seg_combos[d] = combo
        if want:
            self.seg_bar.addStretch(1)

    def _seg_picked(self, dim: str, combo) -> None:
        self._seg_choice[dim] = combo.currentData()
        self.refresh()
        self._user_changed()

    def set_segment_choice(self, dim: str, choice) -> None:
        """Show `choice` ("lines", "index" or a run number) of `dim`."""
        self._seg_choice[dim] = choice
        combo = self._seg_combos.get(dim)
        if combo is not None:
            i = combo.findData(choice)
            if i >= 0:
                combo.blockSignals(True)
                combo.setCurrentIndex(i)
                combo.blockSignals(False)
        self.refresh()

    def _select_segments(self, da, x: str, y: str | None):
        """Apply the run choice of each image axis to `da` before it is
        reduced. Returns (da, line runs): line runs = (segment, info) when the
        line plot draws one line per run, else None."""
        self._shown_idx = {}
        lines = None
        for dim in [d for d in (x, y) if d]:
            seg = segments_of(self.ds, dim)
            if seg is None or dim not in da.dims:
                continue
            choice = self._seg_choice_for(dim)
            n = da.sizes[dim]
            if isinstance(choice, (int, np.integer)):
                idx = np.flatnonzero(seg[0] == int(choice))
                da = da.isel({dim: idx})
                self._shown_idx[dim] = idx
            elif choice == "index":
                da = da.assign_coords({dim: np.arange(n)})
                self._shown_idx[dim] = np.arange(n)
            elif choice == "lines" and dim == x and y is None:
                lines = seg
        return da, lines

    def _clear_seg_lines(self) -> None:
        for c in self._seg_curves:
            c.setData([], [])
            c.setVisible(False)
        if self._legend is not None:
            self._legend.clear()
            self._legend.setVisible(False)

    SEG_COLOURS = ("accent", "ok", "text", "danger", "muted", "accent_hi")

    def _draw_seg_lines(self, xc, arr, seg, info) -> None:
        """One curve per run, consecutive points, its own colour; a run that
        starts one step after the previous run's end (`joined`) is drawn from
        that end, so the loop is closed on screen as it was measured."""
        if self._legend is None:
            self._legend = self.plot.addLegend(offset=(10, 10))
        self._legend.clear()
        self._legend.setVisible(True)
        n = int(seg.max()) + 1 if seg.size else 0
        while len(self._seg_curves) < n:
            self._seg_curves.append(self.plot.plot([], []))
        y = np.asarray(arr, dtype=float)
        size = self._dot_size(y.size)
        for k in range(n):
            idx = np.flatnonzero(seg == k)
            if k > 0 and idx.size and info[k].get("joined") and idx[0] > 0:
                idx = np.concatenate([[idx[0] - 1], idx])
            col = C[self.SEG_COLOURS[k % len(self.SEG_COLOURS)]]
            c = self._seg_curves[k]
            c.setPen(pg.mkPen(col, width=2))
            c.setData(xc[idx], y[idx], **_dots(col, size))
            c.setVisible(True)
            self._legend.addItem(c, segment_name(info, k))

    def _dot_size(self, n: int) -> int:
        """Dot size for a line of n points, from the right-click menu's
        Points / Auto (0 = no dots)."""
        ctrl = self.plot.ctrl
        if not ctrl.pointsGroup.isChecked():
            return 0
        if ctrl.autoPointsCheck.isChecked() and n > POINT_LIMIT:
            return 0
        return 5

    @staticmethod
    def _monotonic(c: np.ndarray) -> bool:
        return c.size < 2 or bool(np.all(np.diff(c) > 0))

    @staticmethod
    def cell_edges(c: np.ndarray) -> np.ndarray:
        """n + 1 edges for n ascending coordinates: each cell reaches halfway
        to its neighbours, the two outer cells as far out as in. One point
        gets a small width of its own (it has no neighbour to share)."""
        c = np.asarray(c, dtype=float)
        if c.size == 0:
            return np.array([0.0, 1.0])
        if c.size == 1:
            half = max(abs(float(c[0])) * 1e-3, 0.5)
            return np.array([c[0] - half, c[0] + half])
        mid = (c[:-1] + c[1:]) / 2
        return np.concatenate([[c[0] - (c[1] - c[0]) / 2], mid,
                               [c[-1] + (c[-1] - c[-2]) / 2]])

    @staticmethod
    def _even_index(edges: np.ndarray) -> np.ndarray | None:
        """For an UNEVEN axis: which cell each column of a fine even grid
        over the same span falls in; None when the cells are already even.

        The grid is fine enough that the narrowest cell gets about four
        columns (at most MAX_RESAMPLE columns): every cell is then drawn
        within a quarter of its own width of where it really is."""
        w = np.diff(edges)
        if w.size < 2 or np.allclose(w, w.mean(), rtol=1e-6, atol=0):
            return None
        span = float(edges[-1] - edges[0])
        m = int(min(MAX_RESAMPLE, max(w.size, np.ceil(4 * span / max(w.min(), 1e-300)))))
        centres = edges[0] + (np.arange(m) + 0.5) * span / m
        return np.clip(np.searchsorted(edges, centres, side="right") - 1, 0, w.size - 1)

    def _even_image(self, arr, xe, ye):
        """(image, (x0, x1), (y0, y1)): `arr` as an image an ImageItem can
        stretch evenly over the outer cell edges."""
        xi, yi = self._even_index(xe), self._even_index(ye)
        img = arr
        if xi is not None:
            img = img[:, xi]
        if yi is not None:
            img = img[yi, :]
        return (np.ascontiguousarray(img), (float(xe[0]), float(xe[-1])),
                (float(ye[0]), float(ye[-1])))

    # ---- drawing (how a block of points becomes one pixel) ----------------------
    def _build_drawing_combo(self) -> QtWidgets.QComboBox:
        combo = QtWidgets.QComboBox()
        for text, how in MAP_REDUCE.items():         # average / max / min, AaltoView's words
            combo.addItem(text, how)
        combo.setToolTip(
            "When the map has more points than the screen has pixels, each pixel shows a\n"
            "block of points: their average (smooth, but a ONE-point line -- a narrow\n"
            "peak in a long spectrum -- is averaged away), their max (keeps peaks) or\n"
            "their min (keeps dips, e.g. an absorption line in |S21|). Zoom in and\n"
            "every point is drawn as it is. Only the drawing: the saved data never changes.\n"
            "A detector in dBm starts on max (a spectrum); anything else on average.")
        combo.currentIndexChanged.connect(self._drawing_changed)
        #: the detector the drawing default was last chosen for -- the default
        #: is applied when the detector CHANGES, never on a live redraw, so a
        #: choice the operator made survives the whole run
        self._drawing_for: str | None = None
        return combo

    def _drawing_changed(self, *_):
        if hasattr(self, "img"):
            self.img.set_reduce(self.reduce_combo.currentData())

    def _default_drawing(self):
        """max for a dBm detector (a spectrum: the narrow peaks are the point),
        average for everything else -- once per detector, not per redraw."""
        da = self._current_da()
        name = self.det_combo.currentText()
        if da is None or name == self._drawing_for:
            return
        self._drawing_for = name
        unit = str(da.attrs.get("units", "")).strip().lower()
        how = "max" if unit == "dbm" else "mean"
        self.reduce_combo.setCurrentIndex(self.reduce_combo.findData(how))

    # ---- colour scale ----------------------------------------------------------
    @staticmethod
    def _rounding(lo: float, hi: float) -> float:
        """A power of ten about 1/1000 of the span (never 0)."""
        span = abs(hi - lo) or abs(hi) or 1.0
        return 10.0 ** np.floor(np.log10(span / 1000.0))

    def _show_z(self, lo: float, hi: float):
        for w, val in ((self.z_lo, lo), (self.z_hi, hi)):
            if not w.hasFocus():           # never overwrite what is being typed
                w.setText(f"{val:.6g}")

    def set_z_range(self, lo: float | None, hi: float | None = None):
        """Fix the colour scale to lo..hi, or back to auto with lo=None."""
        if lo is None or hi is None:
            self._z_manual = None
        else:
            lo, hi = float(lo), float(hi)
            if hi < lo:
                lo, hi = hi, lo
            if hi == lo:
                hi = lo + (abs(lo) * 1e-6 or 1e-12)
            self._z_manual = (lo, hi)
            self._show_z(lo, hi)
        self.z_auto.blockSignals(True)
        self.z_auto.setChecked(self._z_manual is None)
        self.z_auto.blockSignals(False)
        self.refresh()
        self._user_changed()

    def _z_auto_toggled(self, on: bool):
        if on:
            self.set_z_range(None)
        else:                              # freeze what is on screen now
            self.set_z_range(*self.cbar.levels())

    def _z_typed(self):
        try:
            lo, hi = float(self.z_lo.text()), float(self.z_hi.text())
        except ValueError:
            return                         # half-typed: wait for a number
        if self._z_manual != (lo, hi):
            self.set_z_range(lo, hi)

    def _bar_dragged(self, bar):
        """Dragging a colour bar handle is a manual limit."""
        if not self._setting_levels:
            self.set_z_range(*bar.levels())

    @staticmethod
    def _extent(c: np.ndarray) -> tuple[float, float]:
        """Image edges so pixel k is centred on c[k] (for an even grid)."""
        lo, hi = float(np.min(c)), float(np.max(c))
        n = c.size
        # a single-point axis has no step; give it a unit-ish width so it shows
        half = (hi - lo) / (n - 1) / 2 if n > 1 and hi > lo else max(abs(lo) * 1e-3, 0.5)
        return lo - half, hi + half

    @staticmethod
    def _levels(arr: np.ndarray) -> tuple[float, float]:
        """Colour range from percentiles, so one hot pixel does not flatten the map."""
        fin = arr[np.isfinite(arr)]
        lo = float(np.percentile(fin, 1)) if fin.size else 0.0
        hi = float(np.percentile(fin, 99)) if fin.size else 1.0
        return (lo, hi + 1e-9) if hi <= lo else (lo, hi)

    # ---- file -------------------------------------------------------------
    def _open_dialog(self):
        start = str(self.path.parent if self.path else (self.default_dir or ""))
        fn, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Open measurement", start, "netCDF (*.nc);;All files (*)")
        if not fn:
            return
        try:
            self.load_file(fn)
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "Open measurement",
                                          f"Could not read {Path(fn).name}:\n{exc}")
