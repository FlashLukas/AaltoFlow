"""Front panel for the Hirst GM08 gaussmeter (reads; sets only the range).

    uv run scripts/run_gui.py                  # local simulator
    uv run scripts/run_gui.py --real           # the real meter, in this process
    uv run scripts/run_gui.py --connect HOST   # a running service

The window holds a Gaussmeter-like object (an in-process Gaussmeter or a
Gm08Client facade) and never cares which. A 60 ms timer reads status();
events cross into the GUI thread on a Qt signal.

READ-ONLY EXCEPT THE RANGE: the window shows the meter's units, mode and
probe but has no control that changes them -- set those on the meter's own
keys. The range has a selector (auto / 0..3). Everything else that can be set
here is how THIS program averages (the acquisition).

Signature widget: TransverseProbeIndicator -- a transverse Hall probe seen
from the side: a flat stem with the Hall plate at its tip, and flux lines
crossing the plate at right angles (a transverse probe measures the field
component through its flat face). Their direction is the SIGN of the reading,
their number and speed grow with |B| on a LOG scale (a gaussmeter spans
decades), and a bar underneath shows |B| on that same log scale -- red when
the meter overloads.
"""

from __future__ import annotations

import math
import time
from collections import deque

from PySide6 import QtCore, QtGui, QtWidgets

from ..backends.base import (FULL_SCALE_COUNTS, UNITS, convert,
                             from_units_to_mT_factor, probe_offset)
from .theme import COLORS, build_stylesheet, apply_palette, set_theme
from .settings_dialog import SettingsDialog
from .control_bar import ControlBar, mark_always


class Bridge(QtCore.QObject):
    """Carries meter events across the thread boundary into the GUI."""
    event = QtCore.Signal(str, str)


def _card(title: str | None = None):
    frame = QtWidgets.QFrame()
    frame.setObjectName("card")
    lay = QtWidgets.QVBoxLayout(frame)
    lay.setContentsMargins(16, 14, 16, 14)
    lay.setSpacing(8)
    if title:
        lbl = QtWidgets.QLabel(title.upper())
        lbl.setObjectName("cardTitle")
        lay.addWidget(lbl)
    return frame, lay


def split_mT(value_mT: float) -> tuple[str, str]:
    """42.0123 -> ('42.012', 'mT'); 0.00321 -> ('3.2100', 'µT'); 1234 -> ('1.2340', 'T').

    Five significant figures and a unit that keeps the number between 1 and 1000."""
    if not math.isfinite(value_mT):
        return "--", "mT"
    a = abs(value_mT)
    if a >= 1000:
        v, unit = value_mT / 1000, "T"
    elif a >= 1 or a == 0:
        v, unit = value_mT, "mT"
    else:
        v, unit = value_mT * 1000, "µT"
    decimals = max(0, 4 - int(math.floor(math.log10(abs(v)))) if v else 4)
    return f"{v:.{decimals}f}", unit


def fmt_mT(value_mT: float) -> str:
    v, u = split_mT(value_mT)
    return f"{v} {u}"


def short_mT(value_mT: float) -> str:
    """A step size, short: 0.1 -> '0.1 mT', 0.001 -> '1 µT', 1 -> '1 mT'."""
    if not math.isfinite(value_mT):
        return "--"
    a = abs(value_mT)
    if a >= 1000:
        return f"{value_mT / 1000:g} T"
    if a >= 0.1 or a == 0:
        return f"{value_mT:g} mT"
    return f"{value_mT * 1000:g} µT"


def fmt_display(value: float, unit: str, resolution_mT: float, mT_per_unit: float) -> str:
    """The number as the meter's own display shows it: in its unit, with as
    many decimals as one count is worth (0.0010 T on a 0.1 mT/count range)."""
    if not math.isfinite(value) or not unit:
        return "--"
    decimals = 4
    if math.isfinite(resolution_mT) and resolution_mT > 0 and mT_per_unit > 0:
        decimals = max(0, -int(math.floor(math.log10(resolution_mT / mT_per_unit) + 1e-9)))
    return f"{value:.{decimals}f} {unit}"


_MT_PER_UNIT = {"T": 1000.0, "G": 0.1, "Oe": 0.1, "A/m": 4e-4 * math.pi}


# ------------------------------------------------------------- the indicator

class TransverseProbeIndicator(QtWidgets.QWidget):
    """A transverse Hall probe with flux lines through its plate (see module docstring)."""

    LOG_MIN, LOG_MAX = -3.0, 4.0            # 1 uT ... 10 T maps to 0 ... 1

    def __init__(self):
        super().__init__()
        self.setFixedHeight(170)
        self.setMinimumWidth(220)
        self._field = float("nan")
        self._flag = ""
        self._caption = ""
        self._phase = 0.0
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def set_state(self, field_mT: float, flag: str, caption: str = ""):
        self._field, self._flag, self._caption = field_mT, flag, caption

    def level(self) -> float:
        """|B| on a log scale, 0..1."""
        if not math.isfinite(self._field) or self._field == 0:
            return 0.0
        x = (math.log10(abs(self._field)) - self.LOG_MIN) / (self.LOG_MAX - self.LOG_MIN)
        return max(0.0, min(1.0, x))

    def _tick(self):
        # the flux lines drift in the field's direction, faster for a stronger field
        sign = 1.0 if not math.isfinite(self._field) or self._field >= 0 else -1.0
        self._phase = (self._phase + sign * (0.004 + 0.02 * self.level())) % 1.0
        self.update()

    def paintEvent(self, ev):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        w, h = self.width(), self.height()
        top, bottom = 6.0, h * 0.70          # the flux region
        cy = (top + bottom) / 2
        tip_x = w * 0.66
        accent = QtGui.QColor(COLORS["accent"])
        lvl = self.level()
        bad = self._flag != ""
        positive = not math.isfinite(self._field) or self._field >= 0

        # -- flux lines crossing the plate at right angles (vertical here):
        #    count and brightness follow |B|; arrowheads show its sign
        n_lines = 1 + int(round(4 * lvl)) if lvl > 0 else 0
        spacing = 12.0
        for k in range(n_lines):
            off = (k - (n_lines - 1) / 2) * spacing
            c = QtGui.QColor(COLORS["danger"] if bad else accent)
            c.setAlpha(int(70 + 150 * lvl * (1 - abs(off) / (3 * spacing + 1))))
            p.setPen(QtGui.QPen(c, 1.6))
            x = tip_x + off
            p.drawLine(QtCore.QPointF(x, top), QtCore.QPointF(x, bottom))
            for j in range(2):
                y = bottom - ((j / 2 + self._phase) % 1.0) * (bottom - top)
                d = -5.0 if positive else 5.0          # up = positive
                path = QtGui.QPainterPath()
                path.moveTo(x, y + d)
                path.lineTo(x - 3.5, y - d)
                path.lineTo(x + 3.5, y - d)
                path.closeSubpath()
                p.fillPath(path, c)

        # -- the probe: a handle on the left, a thin FLAT stem, the plate at its tip
        metal = QtGui.QColor("#5a626e")
        p.setPen(QtGui.QPen(metal, 1.4))
        p.setBrush(QtGui.QColor(COLORS["panel_hi"]))
        p.drawRoundedRect(QtCore.QRectF(4, cy - 12, w * 0.20, 24), 6, 6)        # handle
        p.drawRect(QtCore.QRectF(4 + w * 0.20, cy - 2.5, tip_x + 14 - 4 - w * 0.20, 5))  # flat stem
        glow = QtGui.QRadialGradient(tip_x, cy, 18)
        g0 = QtGui.QColor(COLORS["danger"] if bad else COLORS["accent_hi"])
        g0.setAlpha(int(60 + 195 * lvl))
        g1 = QtGui.QColor(g0); g1.setAlpha(0)
        glow.setColorAt(0.0, g0); glow.setColorAt(1.0, g1)
        p.setPen(QtCore.Qt.NoPen); p.setBrush(glow)
        p.drawEllipse(QtCore.QPointF(tip_x, cy), 18, 18)
        p.setPen(QtGui.QPen(metal, 1.2))
        p.setBrush(QtGui.QColor(COLORS["danger"] if bad else COLORS["accent"]))
        p.drawRect(QtCore.QRectF(tip_x - 6, cy - 2.5, 12, 5))                 # Hall plate

        # -- |B| on the log scale, 1 uT .. 10 T, with decade ticks
        bar = QtCore.QRectF(12, h - 44, w - 24, 8)
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(QtGui.QColor(COLORS["border"]))
        p.drawRoundedRect(bar, 4, 4)
        if lvl > 0:
            p.setBrush(QtGui.QColor(COLORS["danger"] if bad else COLORS["ok"]))
            p.drawRoundedRect(QtCore.QRectF(bar.left(), bar.top(), bar.width() * lvl,
                                            bar.height()), 4, 4)
        p.setPen(QtGui.QPen(QtGui.QColor(COLORS["muted"]), 1.0))
        f = p.font(); f.setPointSize(7); p.setFont(f)
        for dec, name in ((-3, "1 µT"), (0, "1 mT"), (3, "1 T")):
            x = bar.left() + bar.width() * (dec - self.LOG_MIN) / (self.LOG_MAX - self.LOG_MIN)
            p.drawLine(QtCore.QPointF(x, bar.top() - 3), QtCore.QPointF(x, bar.bottom() + 3))
            p.drawText(QtCore.QRectF(x - 30, bar.bottom() + 2, 60, 12),
                       QtCore.Qt.AlignHCenter, name)

        # -- caption
        f.setBold(True); f.setPointSize(8); p.setFont(f)
        if self._flag:
            cap, col = self._flag.upper(), QtGui.QColor(COLORS["danger"])
        else:
            cap, col = (self._caption or "no reading"), QtGui.QColor(COLORS["muted"])
        p.setPen(col)
        p.drawText(QtCore.QRectF(0, h - 18, w, 14), QtCore.Qt.AlignHCenter, cap)
        p.end()


# ------------------------------------------------------------- main window

_WINDOWS_S = {"10 s": 10, "30 s": 30, "1 min": 60, "5 min": 300, "30 min": 1800}


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self, ctrl, cfg, remote: bool = False):
        super().__init__()
        self.ctrl = ctrl
        self.cfg = cfg
        self._remote = remote
        self.setWindowTitle("GM08 - Gaussmeter" + ("  (remote)" if remote else ""))
        self.resize(1160, 760)

        # one history for the plot: (monotonic time, T); 30 min at ~2.5 Hz
        self._hist: deque = deque(maxlen=6000)
        self._last_reading = -1
        self._last_acq = 0
        self._paused = False

        root = QtWidgets.QWidget(); root.setObjectName("root")
        outer = QtWidgets.QHBoxLayout(root)
        outer.setContentsMargins(16, 16, 16, 16); outer.setSpacing(16)
        outer.addWidget(self._build_sidebar(), 0)
        outer.addWidget(self._build_main(), 1)
        # Control or viewer (control_bar.py): a bar across the top, only for a
        # GUI on a service whose client knows about control -- a local GUI
        # owns its gaussmeter and has nobody to share it with.
        self._control_bar = None
        if remote and hasattr(self.ctrl, "take_control"):
            central = QtWidgets.QWidget(); central.setObjectName("root")
            vbox = QtWidgets.QVBoxLayout(central)
            vbox.setContentsMargins(0, 0, 0, 0); vbox.setSpacing(0)
            self._control_bar = ControlBar(self.ctrl, self, log=self._on_event)
            vbox.addWidget(self._control_bar)
            vbox.addWidget(root, 1)
            self.setCentralWidget(central)
        else:
            self.setCentralWidget(root)

        self.bridge = Bridge()
        self.bridge.event.connect(self._on_event)
        self.ctrl._on_event = lambda lvl, msg: self.bridge.event.emit(lvl, msg)

        try:
            self.ctrl.start()
        except Exception as exc:          # e.g. no meter plugged in: show it, don't crash
            self._on_event("error", f"start failed: {exc}")
        self._sync_inputs(force=True)
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(60)
        self.timer.timeout.connect(self._refresh)
        self.timer.start()

        # The first GUI to connect gets control; a later one opens as a viewer
        # (control_bar.py). Only once the log exists, so the bar can say so.
        if self._control_bar is not None:
            self._control_bar.claim_if_free()

    # ---- layout ----------------------------------------------------------

    def _build_sidebar(self) -> QtWidgets.QWidget:
        panel = QtWidgets.QWidget(); panel.setFixedWidth(340)
        col = QtWidgets.QVBoxLayout(panel)
        col.setContentsMargins(0, 0, 0, 0); col.setSpacing(12)

        header = QtWidgets.QHBoxLayout()
        title = QtWidgets.QLabel("GM08")
        title.setStyleSheet(f"color:{COLORS['accent']}; font-size:20px; font-weight:800; letter-spacing:2px;")
        header.addWidget(title); header.addStretch(1)
        settings_btn = QtWidgets.QPushButton("Settings")
        settings_btn.clicked.connect(self._open_settings)
        mark_always(settings_btn)    # a viewer may LOOK; the service refuses the OK
        header.addWidget(settings_btn)
        col.addLayout(header)

        ccard, clay = _card()
        self.conn_dot = QtWidgets.QLabel("●  connecting")
        clay.addWidget(self.conn_dot)
        self.idn_label = QtWidgets.QLabel("—"); self.idn_label.setObjectName("hint")
        self.idn_label.setWordWrap(True)
        clay.addWidget(self.idn_label)
        # the probe and mode are READ from the meter every few seconds anyway;
        # after swapping the probe this asks at once
        self.probe_btn = QtWidgets.QPushButton("Re-read probe and mode")
        self.probe_btn.clicked.connect(self._reread_probe)
        mark_always(self.probe_btn)  # only reads the meter
        clay.addWidget(self.probe_btn)
        col.addWidget(ccard)

        # the meter's own settings: shown; only the range can be set here
        mcard, mlay = _card("Meter")
        grid = QtWidgets.QGridLayout(); grid.setHorizontalSpacing(12); grid.setVerticalSpacing(4)
        self.meter_labels = {}
        rows = (("mode", "Mode"), ("probe", "Probe"), ("units", "Display units"),
                ("range", "Range"), ("resolution", "One count"), ("raw", "Raw count"))
        for i, (key, name) in enumerate(rows):
            k = QtWidgets.QLabel(name); k.setObjectName("hint")
            v = QtWidgets.QLabel("—")
            v.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
            grid.addWidget(k, i, 0); grid.addWidget(v, i, 1)
            self.meter_labels[key] = v
        grid.setColumnStretch(1, 1)
        mlay.addLayout(grid)
        # The ONE setting of the meter this program changes. Sent the moment
        # a choice is made (`activated` = a user's pick only, never our own
        # setCurrentIndex), so the box is never "typed but not sent"; the
        # Range row above then shows what the meter reads back.
        rrow = QtWidgets.QHBoxLayout()
        lbl = QtWidgets.QLabel("Set range"); lbl.setObjectName("hint")
        self.range_combo = QtWidgets.QComboBox()
        for choice in ("auto", "0", "1", "2", "3"):
            self.range_combo.addItem(choice, choice)
        self.range_combo.setToolTip("The meter's range: 0 = coarsest (±3 T with a "
                                    "transverse probe) .. 3 = finest (±3 mT), or auto "
                                    "(the meter picks). The only setting of the meter "
                                    "this program changes.")
        self.range_combo.activated.connect(self._set_range)
        self._range_key = None          # (probe code, unit) the item texts were made for
        rrow.addWidget(lbl); rrow.addWidget(self.range_combo, 1)
        mlay.addLayout(rrow)
        note = QtWidgets.QLabel("Units and mode are set on the GM08's own keys; "
                                "the panel follows.")
        note.setObjectName("hint"); note.setWordWrap(True)
        mlay.addWidget(note)
        col.addWidget(mcard)

        # acquisition
        acard, alay = _card("Acquire (scan-safe sample)")
        row = QtWidgets.QHBoxLayout()
        self.readings_spin = QtWidgets.QSpinBox()
        self.readings_spin.setRange(self.cfg.limits.readings_min, self.cfg.limits.readings_max)
        self.readings_spin.setSuffix("  readings")
        self.settle_spin = QtWidgets.QDoubleSpinBox()
        self.settle_spin.setDecimals(2); self.settle_spin.setSingleStep(0.1)
        self.settle_spin.setRange(0.0, self.cfg.limits.settle_max_s)
        self.settle_spin.setSuffix("  s settle")
        b = QtWidgets.QPushButton("Set")
        b.clicked.connect(lambda: self._call(self.ctrl.set_acquisition,
                                             self.readings_spin.value(),
                                             self.settle_spin.value()))
        row.addWidget(self.readings_spin, 1); row.addWidget(self.settle_spin, 1)
        row.addWidget(b)
        alay.addLayout(row)
        self.acq_btn = QtWidgets.QPushButton("Acquire"); self.acq_btn.setObjectName("primary")
        self.acq_btn.setMinimumHeight(36)
        self.acq_btn.clicked.connect(self._acquire)
        alay.addWidget(self.acq_btn)
        self.acq_bar = QtWidgets.QProgressBar(); self.acq_bar.setRange(0, 100)
        self.acq_bar.setTextVisible(False); self.acq_bar.setFixedHeight(6)
        alay.addWidget(self.acq_bar)
        self.sample_label = QtWidgets.QLabel("no sample yet"); self.sample_label.setObjectName("hint")
        self.sample_label.setWordWrap(True)
        alay.addWidget(self.sample_label)
        col.addWidget(acard)

        col.addStretch(1)
        return panel

    def _build_main(self) -> QtWidgets.QWidget:
        panel = QtWidgets.QWidget()
        colw = QtWidgets.QVBoxLayout(panel)
        colw.setContentsMargins(0, 0, 0, 0); colw.setSpacing(16)

        fcard, flay = _card("Field")
        row = QtWidgets.QHBoxLayout(); row.setSpacing(18)
        box = QtWidgets.QVBoxLayout(); box.setSpacing(2)
        line = QtWidgets.QHBoxLayout(); line.setSpacing(8)
        self.field_value = QtWidgets.QLabel("—"); self.field_value.setObjectName("bigValue")
        self.field_value.setStyleSheet("font-size: 54px;")
        # fixed width + right-aligned: the unit stays next to the digits and the
        # layout does not jump when the number of digits changes
        self.field_value.setMinimumWidth(280)
        self.field_value.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
        self.field_unit = QtWidgets.QLabel("mT"); self.field_unit.setObjectName("unit")
        self.field_unit.setStyleSheet("font-size: 22px;")
        line.addWidget(self.field_value); line.addWidget(self.field_unit, 0, QtCore.Qt.AlignBottom)
        line.addStretch(1)
        box.addLayout(line)
        self.field_sub = QtWidgets.QLabel("—"); self.field_sub.setObjectName("hint")
        box.addWidget(self.field_sub)
        self.display_label = QtWidgets.QLabel(""); self.display_label.setObjectName("hint")
        box.addWidget(self.display_label)
        box.addStretch(1)
        row.addLayout(box, 1)
        self.indicator = TransverseProbeIndicator(); self.indicator.setFixedWidth(260)
        row.addWidget(self.indicator)
        flay.addLayout(row)
        colw.addWidget(fcard)

        gcard, glay = _card("History")
        bar = QtWidgets.QHBoxLayout()
        bar.addWidget(QtWidgets.QLabel("Window"))
        self.window_combo = QtWidgets.QComboBox(); self.window_combo.addItems(list(_WINDOWS_S))
        self.window_combo.setCurrentText("1 min")
        bar.addWidget(self.window_combo)
        self.pause_btn = QtWidgets.QPushButton("Pause"); self.pause_btn.setCheckable(True)
        self.pause_btn.toggled.connect(lambda on: setattr(self, "_paused", on))
        bar.addWidget(self.pause_btn)
        clear = QtWidgets.QPushButton("Clear"); clear.clicked.connect(self._hist.clear)
        # "Y: auto": the panel scales the field axis itself. Zooming/dragging
        # the axis with the mouse or typing a min/max in the plot's right-click
        # menu switches to "Y: manual" (see _scale_y), and the panel leaves the
        # range alone until the button (or "Auto" in that menu) turns it back.
        self.autoy_btn = QtWidgets.QPushButton("Y: auto"); self.autoy_btn.setCheckable(True)
        self.autoy_btn.setChecked(True)
        self.autoy_btn.setToolTip("On: the field axis follows the data.\n"
                                  "Off: your own range (mouse wheel / drag on the plot, "
                                  "or right-click > Y axis > min / max).")
        # the plot's own view (window, pause, clear, scaling) changes nothing
        # on the meter: fine for a viewer
        mark_always(self.window_combo, self.pause_btn, clear, self.autoy_btn)
        bar.addWidget(clear)
        bar.addWidget(self.autoy_btn)
        bar.addStretch(1)
        self.stats_label = QtWidgets.QLabel(""); self.stats_label.setObjectName("hint")
        bar.addWidget(self.stats_label)
        glay.addLayout(bar)
        self.plot, self.curve = self._make_plot()
        glay.addWidget(self.plot, 1)
        colw.addWidget(gcard, 3)

        lcard, llay = _card("Status log")
        self.log = QtWidgets.QPlainTextEdit(); self.log.setObjectName("log")
        self.log.setReadOnly(True); self.log.setMaximumBlockCount(500)
        llay.addWidget(self.log)
        colw.addWidget(lcard, 1)
        return panel

    def _make_plot(self):
        import pyqtgraph as pg
        pg.setConfigOptions(antialias=True)
        w = pg.PlotWidget(background=COLORS["code_bg"])
        w.setMinimumHeight(180)
        pen = pg.mkPen(COLORS["muted"])
        for name in ("left", "bottom"):
            ax = w.getAxis(name); ax.setPen(pen); ax.setTextPen(pen)
        # The history is stored in tesla so pyqtgraph's own SI prefixing gives
        # "mT" / "uT" axis labels that follow the scale automatically.
        w.setLabel("left", "field", units="T")
        w.setLabel("bottom", "time", units="s")
        w.showGrid(x=True, y=True, alpha=0.15)
        # steps, not a slope: the meter's reading only changes in whole counts
        curve = w.plot([], [], pen=pg.mkPen(COLORS["accent"], width=2),
                       symbol="o", symbolSize=4, symbolBrush=COLORS["accent"],
                       symbolPen=None)
        # X is the time window (set on every redraw), so the mouse zooms and
        # drags the field axis only. pyqtgraph's own Y autoscale is not used:
        # it draws a flat line (the GM08 often sits on ONE count for minutes)
        # in the middle of a +-500 mT axis. _redraw_plot sets Y itself.
        w.setMouseEnabled(x=False, y=True)
        w.getViewBox().disableAutoRange()
        w.hideButtons()              # its "A" button would turn that autoscale on
        self._y_set = None           # the Y range the panel itself last set (T)
        self._res_mT = float("nan")  # one meter count, for the smallest span
        self.autoy_btn.toggled.connect(self._on_autoy)
        return w, curve

    def _on_autoy(self, on: bool):
        """The text says the state (the theme draws a checked button like any
        other). Back to auto: the next redraw scales Y again."""
        self.autoy_btn.setText("Y: auto" if on else "Y: manual")
        self._y_set = None

    # ---- actions ---------------------------------------------------------

    def _call(self, fn, *args):
        """Run a setter; a refusal goes to the log, not a crash -- e.g. the
        service's "read-only: <who> has control" (control.py) when another PC
        took control a moment before the click."""
        try:
            r = fn(*args)
        except Exception as exc:
            self._on_event("warn", f"refused: {exc}")
            return
        if isinstance(r, dict) and not r.get("ok", True):
            self._on_event("warn", f"refused: {r.get('error')}")

    def _set_range(self, index: int):
        choice = self.range_combo.itemData(index)
        try:
            self.ctrl.set_range(choice)
        except Exception as exc:
            self._on_event("warn", f"range not set: {exc}")

    def _sync_range_combo(self, s):
        """Item texts say what one count is worth on each range (for the
        probe and display unit in use); the selection follows the meter's
        read-back -- not while the user has the list open."""
        key = (s.probe_code, s.unit)
        if key != self._range_key and s.unit in UNITS:
            self._range_key = key
            u, off = UNITS.index(s.unit), probe_offset(s.probe_code)
            for i in range(1, self.range_combo.count()):
                r = int(self.range_combo.itemData(i))
                res = abs(convert(1, r, u, off) * from_units_to_mT_factor(u))
                self.range_combo.setItemText(
                    i, f"{r}   ±{short_mT(FULL_SCALE_COUNTS * res)}   "
                       f"(1 count = {short_mT(res)})")
        want = self.range_combo.findData(getattr(s, "range_setting", ""))
        if (want >= 0 and want != self.range_combo.currentIndex()
                and not self.range_combo.view().isVisible()):
            self.range_combo.blockSignals(True)       # not a user's pick (gotcha #13)
            self.range_combo.setCurrentIndex(want)
            self.range_combo.blockSignals(False)

    def _reread_probe(self):
        try:
            self.ctrl.reread_probe()
        except Exception as exc:
            self._on_event("warn", f"probe re-read failed: {exc}")

    def _acquire(self):
        try:
            self.ctrl.acquire()
        except Exception as exc:
            self._on_event("warn", f"acquire refused: {exc}")

    def _open_settings(self):
        self.ctrl.get_config()          # no-op locally; fetch over the socket if remote
        SettingsDialog(self.ctrl, self.cfg, lambda: self._sync_inputs(force=True), self).exec()

    # ---- refresh & events ------------------------------------------------

    def _on_event(self, level: str, msg: str):
        color = COLORS["danger"] if level == "error" else (
            COLORS["accent"] if level == "warn" else COLORS["muted"])
        stamp = time.strftime("%H:%M:%S")
        self.log.appendHtml(
            f'<span style="color:{COLORS["accent_dim"]}">{stamp}</span> '
            f'<span style="color:{color}">{msg}</span>')

    def _sync_inputs(self, force: bool = False):
        """The acquisition boxes follow settings changed ELSEWHERE (console,
        scan, Settings dialog) -- but a box is overwritten only when the
        SERVICE's value changed since we last copied it (gotcha #45).

        Not "whenever the box has no focus": pressing the mouse on Set takes
        the focus away, a refresh before the release then put the old value
        back into the box, and Set sent that old value. A value typed in and
        not yet Set now stays until Set (or a change made elsewhere)."""
        s = self.ctrl.status()
        seen = (int(s.acq_readings), float(s.settle_s))
        last = getattr(self, "_seen_acq", None)
        self._seen_acq = seen
        if not force and seen == last:
            return
        if force or last is None or seen[0] != last[0]:
            self.readings_spin.setValue(seen[0])
        if math.isfinite(seen[1]) and (force or last is None or seen[1] != last[1]):
            self.settle_spin.setValue(seen[1])

    def _refresh(self):
        if self._control_bar is not None:
            self._control_bar.refresh()
        s = self.ctrl.status()
        now = time.monotonic()

        if s.readings != self._last_reading and math.isfinite(s.field_mT):
            self._last_reading = s.readings
            self._hist.append((now, s.field_mT * 1e-3))       # stored in T, see _make_plot

        v, u = split_mT(s.field_mT)
        self.field_value.setText(v); self.field_unit.setText(u)
        gauss = s.field_mT * 10.0
        # say what the number IS: a meter left in AC or peak mode is not a DC reading
        self.field_sub.setText(
            f"{s.quantity or 'field'}   "
            + (f"= {gauss:.5g} G   " if math.isfinite(gauss) else "")
            + (f"{s.read_ms:.0f} ms/reading" if math.isfinite(s.read_ms) else ""))
        disp = fmt_display(s.value, s.unit, s.resolution_mT, _MT_PER_UNIT.get(s.unit, 0.0))
        shows = f"meter shows {disp}" if disp != "--" else ""
        factor = float(getattr(s, "field_factor", 1.0) or 1.0)
        offset = float(getattr(s, "field_offset_mT", 0.0) or 0.0)
        if not math.isfinite(offset):
            offset = 0.0
        if factor != 1.0 or offset != 0.0:
            # the big number is NOT what the probe reads: say so, loudly
            at_probe = s.meter_field_mT
            rule = ("meter" if offset == 0.0 else
                    f"(meter {'-' if offset > 0 else '+'} {short_mT(abs(offset))})")
            if factor != 1.0:
                rule += f" x {factor:g}"
            self.display_label.setText(
                f"{'field at sample' if factor != 1.0 else 'field'} = {rule}   ({shows}"
                + (f" = {fmt_mT(at_probe)} at the probe" if math.isfinite(at_probe) else "")
                + ")")
            self.display_label.setStyleSheet(f"color:{COLORS['accent']};")
        else:
            self.display_label.setText(shows)
            self.display_label.setStyleSheet("")
        self.field_value.setStyleSheet(
            f"font-size: 54px; color: {COLORS['danger'] if s.flag else COLORS['text']};")
        rng = (f"range {s.range}" + (" (auto)" if s.auto_range else "")) if s.range >= 0 else ""
        # the measuring range (+- full scale) next to the range number: what
        # the meter can read on it before it overloads
        span = (f"  ±{short_mT(s.full_scale_mT)}"
                if rng and math.isfinite(getattr(s, "full_scale_mT", float("nan"))) else "")
        self.indicator.set_state(s.field_mT, s.flag,
                                 f"{rng}{span}   1 count = {short_mT(s.resolution_mT)}"
                                 if rng and math.isfinite(s.resolution_mT) else rng)

        # connection
        if s.hw_error:
            self.conn_dot.setText("●  hardware error")
            self.conn_dot.setStyleSheet(f"color:{COLORS['danger']}; font-weight:700;")
            self.conn_dot.setToolTip(s.hw_error)
        elif s.connected:
            self.conn_dot.setText("●  connected")
            self.conn_dot.setStyleSheet(f"color:{COLORS['ok']}; font-weight:700;")
            self.conn_dot.setToolTip("")
        else:
            self.conn_dot.setText("●  offline")
            self.conn_dot.setStyleSheet(f"color:{COLORS['danger']}; font-weight:700;")
        self.idn_label.setText(s.idn or "—")
        self.probe_btn.setEnabled(bool(s.connected))

        # the meter's settings, as read
        ml = self.meter_labels
        not_dc = s.mode != "dc"
        ml["mode"].setText(s.mode.upper().replace("_", " ") + ("  (not DC!)" if not_dc else ""))
        ml["mode"].setStyleSheet(f"color:{COLORS['danger']};" if not_dc else "")
        ml["probe"].setText(f"{s.probe_desc} ('{s.probe}')" if s.probe else "—")
        ml["units"].setText(s.unit or "—")
        ml["range"].setText(f"{rng}{span}" if rng else "—")
        self._sync_range_combo(s)
        ml["resolution"].setText(short_mT(s.resolution_mT) if math.isfinite(s.resolution_mT) else "—")
        ml["raw"].setText(str(s.raw) + (f"  {s.flag.upper()}" if s.flag else ""))
        self._sync_inputs()

        # acquisition
        self.acq_bar.setValue(int(100 * s.acq_progress) if s.acquiring else 0)
        self.acq_btn.setEnabled(bool(s.connected) and not s.acquiring)
        smp = s.sample
        if smp and smp.get("acq_id") != self._last_acq:
            self._last_acq = smp.get("acq_id")
            self.sample_label.setText(
                f"#{smp.get('acq_id')}: {fmt_mT(smp.get('field_mT', float('nan')))} "
                f"± {fmt_mT(smp.get('std_mT', float('nan')))}  (n={smp.get('n')})"
                + (f"  {smp['flag'].upper()}" if smp.get("flag") else ""))

        self._res_mT = s.resolution_mT
        if not self._paused:
            self._redraw_plot(now)

    def _redraw_plot(self, now: float):
        span = _WINDOWS_S[self.window_combo.currentText()]
        pts = [(t - now, b) for t, b in self._hist if now - t <= span]
        if pts:
            xs, ys = zip(*pts)
            self.curve.setData(list(xs), list(ys))
            mean = sum(ys) / len(ys)
            sd = math.sqrt(sum((y - mean) ** 2 for y in ys) / len(ys))
            self.stats_label.setText(f"mean {fmt_mT(mean * 1e3)}   sd {fmt_mT(sd * 1e3)}   "
                                     f"p-p {fmt_mT((max(ys) - min(ys)) * 1e3)}")
            self._scale_y(min(ys), max(ys))
        else:
            self.curve.setData([], [])
            self.stats_label.setText("")
        self.plot.setXRange(-span, 0, padding=0)

    def _scale_y(self, lo: float, hi: float):
        """"Y: auto": fit the data, but never narrower than a few meter counts
        (a flat trace then shows its steps when it moves). If the Y range is
        no longer the one we set last time, the user changed it (mouse wheel,
        drag, right-click > Y axis > min/max): switch to "Y: manual" and leave
        their range alone. "Auto" in that menu switches back to "Y: auto"."""
        vb = self.plot.getViewBox()
        if vb.state["autoRange"][1] is not False:      # "Auto" in the plot's menu
            vb.disableAutoRange(axis=vb.YAxis)
            self.autoy_btn.setChecked(True)
            self._y_set = None
        if not self.autoy_btn.isChecked():
            return
        cur = vb.viewRange()[1]
        if self._y_set is not None:
            tol = 1e-6 * (self._y_set[1] - self._y_set[0])
            if abs(cur[0] - self._y_set[0]) > tol or abs(cur[1] - self._y_set[1]) > tol:
                self.autoy_btn.setChecked(False)          # the user took over
                return
        res_T = self._res_mT * 1e-3 if math.isfinite(self._res_mT) else 0.0
        min_span = max(4.0 * res_T, 1e-6)
        if hi - lo < min_span:
            mid = 0.5 * (lo + hi)
            lo, hi = mid - 0.5 * min_span, mid + 0.5 * min_span
        pad = 0.05 * (hi - lo)
        vb.setYRange(lo - pad, hi + pad, padding=0)
        self._y_set = tuple(vb.viewRange()[1])

    def closeEvent(self, ev: QtGui.QCloseEvent):
        self.timer.stop()
        self.ctrl.shutdown()
        super().closeEvent(ev)


def run_app(ctrl, cfg, remote: bool = False) -> int:
    """Start the Qt app with a Gaussmeter-like object. The theme is chosen ONCE
    here, from cfg.ui.theme, BEFORE any widget is built."""
    set_theme(getattr(cfg.ui, "theme", "dark"))
    # '.' decimal point and no thousands separator whatever the Windows locale
    # (suite gotcha #18: on the lab PC 10 ms showed as "10,000").
    loc = QtCore.QLocale.c()
    loc.setNumberOptions(QtCore.QLocale.OmitGroupSeparator)
    QtCore.QLocale.setDefault(loc)
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    # The module's own icon in the title bar, Alt-Tab and the taskbar.
    from .theme import apply_window_icon
    apply_window_icon(app)
    app.setStyle("Fusion")
    apply_palette(app)
    app.setStyleSheet(build_stylesheet())
    win = MainWindow(ctrl, cfg, remote=remote)
    win.show()
    return app.exec()


def main(theme: str | None = None) -> int:
    """Run against the built-in simulator, in-process (1 mT, like the real
    meter on the MO rig with the magnet off)."""
    from ..config import Config
    from ..sim_system import build_sim_system
    cfg = Config()
    if theme:
        cfg.ui.theme = theme
    meter, _ = build_sim_system(cfg)
    # one acquisition shortly after start, so the sample line is not empty
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def first_sample():
        try:
            meter.acquire()
        except ValueError:
            pass
    QtCore.QTimer.singleShot(600, first_sample)
    del app
    return run_app(meter, cfg)


if __name__ == "__main__":
    raise SystemExit(main())
