"""Control GUI for the Signaloc 2100 lock-in.

Run it (after `uv sync --extra gui`) with:
    uv run scripts/run_gui.py                 # local simulator
    uv run scripts/run_gui.py --connect HOST  # a running service

The window holds a brain-like object: a real in-process SignalocLockIn, or a
SignalocClient facade for a remote service. It sends settings on user actions
and reads a status snapshot on a 60 ms timer.

Layout: a strip at the top that every tab shares -- connection, Acquire + the
last settled sample, the latest message -- and two tabs:

    Lock-in     the settings and actions down the left; live R, theta, X, Y,
                DC and the reference frequency; the range meter; a live plot
    Instrument  connection, every setting (generated from config), the log

The signature widget is the RangeMeter (from the SR830 module): an analogue
needle showing R as a fraction of what the converter can report (1.77 V RMS),
with X / Y bar graphs and two lamps -- OVERLOAD and NO REF. It answers "is my
gain right, and is the PEM there?" at a glance.

The Signaloc cannot report its gain, time constant or reference, so the
service writes the .ini values at start -- the .ini on the SERVICE's PC
(signaloc.ini in the module folder, or an instance's settings file). A change
from this window is written to the lock-in AND saved to that .ini (since
2026-12-09, like gm08), so the next start brings it back. One left empty in
the .ini is not written: its drop-down is EMPTY and says "unknown" until set.

Widget conventions (gotcha #13): user actions are wired to `clicked` and
`activated`, which Qt emits only for the USER, so copying a new status value
into a widget never fires a command back to the instrument.
"""

from __future__ import annotations

import math
import time
from collections import deque

from PySide6 import QtCore, QtGui, QtWidgets

from ..config import Config
from .. import filters, tables
from ..sim_system import build_sim_system
from .theme import COLORS, build_stylesheet, apply_palette, set_theme
from .settings_dialog import SettingsPanel
from .control_bar import ControlBar, mark_always


# ------------------------------------------------------------- helpers

class Bridge(QtCore.QObject):
    """Carries lock-in events across the thread boundary into the GUI."""
    event = QtCore.Signal(str, str)


def _card(title: str | None = None):
    frame = QtWidgets.QFrame()
    frame.setObjectName("card")
    lay = QtWidgets.QVBoxLayout(frame)
    lay.setContentsMargins(12, 10, 12, 10)
    lay.setSpacing(6)
    if title:
        lbl = QtWidgets.QLabel(title.upper())
        lbl.setObjectName("cardTitle")
        lay.addWidget(lbl)
    return frame, lay


def _cap(text: str) -> QtWidgets.QLabel:
    lbl = QtWidgets.QLabel(text.upper())
    lbl.setStyleSheet(f"color:{COLORS['muted']}; font-size:10px; font-weight:700; "
                      f"letter-spacing:1px;")
    lbl.setMinimumWidth(52)
    return lbl


def si(v, unit: str = "V") -> tuple[str, str]:
    """0.00123 -> ('1.230', 'mV'). NaN/None -> ('--', unit)."""
    if v is None or not isinstance(v, (int, float)) or not math.isfinite(v):
        return "--", unit
    a = abs(v)
    for scale, p in ((1.0, ""), (1e-3, "m"), (1e-6, "u"), (1e-9, "n")):
        if a >= scale or scale == 1e-9:
            return f"{v / scale:.3f}", p + unit
    return f"{v:.3f}", unit


def fmt_seconds(s) -> str:
    if s is None or not isinstance(s, (int, float)) or not math.isfinite(s):
        return "--"
    if s >= 1:
        return f"{s:.3g} s"
    return f"{s * 1e3:.3g} ms"


def fmt_hz(f) -> str:
    if f is None or not isinstance(f, (int, float)) or not math.isfinite(f):
        return "no reference"
    if abs(f) >= 1e3:
        return f"{f / 1e3:,.3f} kHz"
    return f"{f:,.2f} Hz"


def _finite(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


# ------------------------------------------------------------- the range meter

class RangeMeter(QtWidgets.QWidget):
    """An analogue meter of R against the converter's full scale, plus X / Y bars.

    The Signaloc reports X and Y through a converter that ends at 2.5 V peak
    (1.77 V RMS); beyond that it clips and flags '!'. The needle shows R as a
    fraction of that on a 0..10 dial, red from 100 % up. Beneath it two
    bipolar bars show X and Y, and two lamps: OVERLOAD (the '!' flag) and
    NO REF (no reference frequency counted: the PEM is off or unplugged).

    The needle EASES towards the measurement on the widget's own ~33 ms timer,
    so it moves smoothly whatever the status rate; a lamp stays lit for 0.6 s
    after its flag, or a one-poll overload would be invisible.
    """

    HOLD_S = 0.6
    LAMPS = ("OVERLOAD", "NO REF")

    def __init__(self):
        super().__init__()
        self.setMinimumSize(330, 290)
        self._frac = 0.0
        self._shown = 0.0
        self._xf = self._yf = 0.0
        self._pct = "--"
        self._lamp_t = {k: -1e9 for k in self.LAMPS}
        self._acquiring = False
        self._pulse = 0.0
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def set_state(self, x, y, overload: bool, no_ref: bool, acquiring: bool):
        fs = tables.XY_MAX_V
        self._acquiring = bool(acquiring)
        if _finite(x) and _finite(y):
            self._frac = math.hypot(x, y) / fs
            self._xf, self._yf = x / fs, y / fs
            self._pct = f"{100.0 * self._frac:.1f} %"
        now = time.monotonic()
        for key, on in (("OVERLOAD", overload), ("NO REF", no_ref)):
            if on:
                self._lamp_t[key] = now

    def _tick(self):
        self._shown += 0.3 * (self._frac - self._shown)
        if self._acquiring:
            self._pulse = (self._pulse + 0.12) % (2 * math.pi)
        self.update()

    @staticmethod
    def _angle(frac: float) -> float:
        f = max(0.0, min(1.1, frac))
        return math.radians(210.0 - 240.0 * f / 1.1)

    def paintEvent(self, ev):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        w, h = self.width(), self.height()
        rad = max(40.0, min(w / 2.0 - 30, (h - 100) / 1.55))
        cx, cy = w / 2.0, 14 + rad

        border = QtGui.QColor(COLORS["border"])
        muted = QtGui.QColor(COLORS["muted"])
        text = QtGui.QColor(COLORS["text"])
        accent = QtGui.QColor(COLORS["accent"])
        danger = QtGui.QColor(COLORS["danger"])

        rect = QtCore.QRectF(cx - rad, cy - rad, 2 * rad, 2 * rad)
        p.setBrush(QtCore.Qt.NoBrush)
        p.setPen(QtGui.QPen(border, 2.0))
        p.drawArc(rect, int(-30 * 16), int(240 * 16))
        red = QtGui.QColor(danger); red.setAlpha(170)
        pen = QtGui.QPen(red, 7.0); pen.setCapStyle(QtCore.Qt.FlatCap)
        p.setPen(pen)
        a0 = math.degrees(self._angle(1.0))
        p.drawArc(rect.adjusted(4, 4, -4, -4), int(-30 * 16), int((a0 + 30) * 16))

        if self._acquiring:
            glow = QtGui.QColor(accent)
            glow.setAlpha(int(50 + 60 * (0.5 + 0.5 * math.sin(self._pulse))))
            p.setPen(QtGui.QPen(glow, 10.0))
            p.drawArc(rect.adjusted(-8, -8, 8, 8), int(-30 * 16), int(240 * 16))

        f = p.font(); f.setPointSize(8); f.setBold(True); p.setFont(f)
        for k in range(0, 23):
            frac = k / 20.0
            ang = self._angle(frac)
            major = k % 2 == 0
            r0 = rad - (14 if major else 8)
            c, s = math.cos(ang), -math.sin(ang)
            p.setPen(QtGui.QPen(danger if frac > 1.0 else muted, 1.6 if major else 1.0))
            p.drawLine(QtCore.QPointF(cx + r0 * c, cy + r0 * s),
                       QtCore.QPointF(cx + rad * c, cy + rad * s))
            if major and k <= 20:
                rl = rad - 28
                p.setPen(muted)
                p.drawText(QtCore.QRectF(cx + rl * c - 12, cy + rl * s - 8, 24, 16),
                           QtCore.Qt.AlignCenter, str(k // 2))

        f.setPointSize(9); p.setFont(f)
        p.setPen(muted)
        p.drawText(QtCore.QRectF(cx - 90, cy + rad * 0.12, 180, 16), QtCore.Qt.AlignCenter,
                   f"FULL SCALE {tables.XY_MAX_V:.2f} V")
        f.setPointSize(15); p.setFont(f)
        p.setPen(danger if self._frac > 1.0 else text)
        p.drawText(QtCore.QRectF(cx - 90, cy + rad * 0.12 + 16, 180, 26),
                   QtCore.Qt.AlignCenter, self._pct)

        ang = self._angle(self._shown)
        tip = QtCore.QPointF(cx + (rad - 6) * math.cos(ang), cy - (rad - 6) * math.sin(ang))
        pen = QtGui.QPen(danger if self._shown > 1.0 else accent, 3.0)
        pen.setCapStyle(QtCore.Qt.RoundCap)
        p.setPen(pen)
        p.drawLine(QtCore.QPointF(cx, cy), tip)
        p.setPen(QtCore.Qt.NoPen); p.setBrush(text)
        p.drawEllipse(QtCore.QPointF(cx, cy), 5, 5)

        top = cy + rad * 0.55 + 22
        bw = min(w - 70, 2 * rad + 20)
        bx = cx - bw / 2
        for row, (name, frac, key) in enumerate((("X", self._xf, "accent"),
                                                 ("Y", self._yf, "quad"))):
            y0 = top + row * 18
            p.setPen(muted); f.setPointSize(8); p.setFont(f)
            p.drawText(QtCore.QRectF(bx - 22, y0 - 2, 18, 14), QtCore.Qt.AlignRight, name)
            p.setPen(QtGui.QPen(border, 1.0)); p.setBrush(QtGui.QColor(COLORS["panel_hi"]))
            p.drawRoundedRect(QtCore.QRectF(bx, y0, bw, 10), 3, 3)
            fr = max(-1.1, min(1.1, frac))
            col = QtGui.QColor(COLORS[key]) if abs(frac) <= 1.0 else danger
            p.setPen(QtCore.Qt.NoPen); p.setBrush(col)
            half = bw / 2.0 / 1.1
            x0, x1 = sorted((cx, cx + half * fr))
            p.drawRoundedRect(QtCore.QRectF(x0, y0 + 1, max(1.0, x1 - x0), 8), 2, 2)
            p.setPen(QtGui.QPen(muted, 1.0))
            p.drawLine(QtCore.QPointF(cx, y0 - 1), QtCore.QPointF(cx, y0 + 11))

        now = time.monotonic()
        lw = min(110.0, (w - 20) / 2.0)
        lx = cx - lw
        ly = top + 42
        f.setPointSize(7); p.setFont(f)
        for k, name in enumerate(self.LAMPS):
            on = now - self._lamp_t[name] < self.HOLD_S
            c = QtGui.QColor(danger if on else COLORS["panel_hi"])
            p.setPen(QtGui.QPen(border, 1.0)); p.setBrush(c)
            p.drawEllipse(QtCore.QPointF(lx + k * lw + 9, ly + 6), 5, 5)
            p.setPen(danger if on else muted)
            p.drawText(QtCore.QRectF(lx + k * lw + 18, ly, lw - 18, 13),
                       QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter, name)
        p.end()


# ------------------------------------------------------------- the settings sidebar

class _Combo(QtWidgets.QComboBox):
    """A drop-down that sends its choice on USER activation only, and follows
    the instrument otherwise (never while its list is open). An UNKNOWN value
    (None) shows as an empty box with the placeholder "unknown"."""

    def __init__(self, items, on_pick):
        super().__init__()
        self.addItems(list(items))
        self.setPlaceholderText("unknown")
        self.setCurrentIndex(-1)
        self.activated.connect(lambda _i: on_pick(self.currentText()))

    def follow(self, value):
        if self.view().isVisible():
            return
        idx = -1 if value is None else self.findText(str(value))
        if idx != self.currentIndex():
            self.blockSignals(True)
            self.setCurrentIndex(idx)
            self.blockSignals(False)


def _row(label, *widgets, stretch_first=True):
    lay = QtWidgets.QHBoxLayout(); lay.setSpacing(6)
    lay.addWidget(_cap(label))
    for k, wdg in enumerate(widgets):
        lay.addWidget(wdg, 1 if (k == 0 and stretch_first) else 0)
    return lay


class Controls(QtWidgets.QWidget):
    """The left column: gain / filter / reference, phase and the actions."""

    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        call = win.call
        ctrl = win.ctrl
        v = QtWidgets.QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0); v.setSpacing(10)

        card, lay = _card("Gain and filter")
        self.gain = _Combo(tables.GAIN_LABELS, lambda s: call(ctrl.set_gain, s))
        self.tc = _Combo(tables.TC_LABELS, lambda s: call(ctrl.set_time_constant, s))
        lay.addLayout(_row("AC gain", self.gain))
        lay.addLayout(_row("TC", self.tc))
        self.applied = QtWidgets.QLabel("--")
        self.applied.setObjectName("hint"); self.applied.setWordWrap(True)
        lay.addWidget(self.applied)
        v.addWidget(card)

        card, lay = _card("Reference")
        self.btn_1f = QtWidgets.QPushButton("1f")
        self.btn_2f = QtWidgets.QPushButton("2f")
        for b, ref in ((self.btn_1f, "1f"), (self.btn_2f, "2f")):
            b.setCheckable(True)
            b.clicked.connect(lambda _=False, r=ref: call(ctrl.set_reference, r))
        self.ref_badge = QtWidgets.QLabel("")
        self.ref_badge.setMinimumWidth(90); self.ref_badge.setAlignment(QtCore.Qt.AlignCenter)
        lay.addLayout(_row("Detect", self.btn_1f, self.btn_2f, self.ref_badge,
                           stretch_first=False))
        self.phase_spin = QtWidgets.QDoubleSpinBox(); self.phase_spin.setRange(-180, 180)
        self.phase_spin.setDecimals(2); self.phase_spin.setSuffix(" deg")
        self.phase_spin.setSingleStep(1.0)
        phase_set = QtWidgets.QPushButton("Set"); phase_set.setObjectName("primary")
        phase_set.clicked.connect(lambda: call(ctrl.set_phase, self.phase_spin.value()))
        lay.addLayout(_row("Phase", self.phase_spin, phase_set))
        row = QtWidgets.QHBoxLayout(); row.setSpacing(6)
        self.action_btns = []
        for text, fn, tip in (("Autophase", ctrl.autophase,
                               "Shift the phase so the signal lies on +X (Y -> 0), "
                               "wait for the filter and check"),
                              ("Calibrate", ctrl.calibrate,
                               "The Signaloc's own calibration (about 0.5 s)")):
            b = QtWidgets.QPushButton(text); b.setToolTip(tip)
            b.clicked.connect(lambda _=False, f=fn: call(f))
            row.addWidget(b)
            self.action_btns.append(b)
        lay.addLayout(row)
        self.note = QtWidgets.QLabel(""); self.note.setObjectName("hint")
        self.note.setWordWrap(True)
        lay.addWidget(self.note)
        v.addWidget(card)

        hint = QtWidgets.QLabel("The Signaloc cannot report its gain, time constant or "
                                "reference, so the service writes them at every start from "
                                "signaloc.ini on the service's PC. A change made here (or "
                                "with Apply in Settings) is saved to that .ini, so the "
                                "next start brings it back. Empty there = 'unknown' "
                                "here; while the time constant is unknown, Acquire "
                                "waits as if it were the longest one.")
        hint.setObjectName("hint"); hint.setWordWrap(True)
        v.addWidget(hint)
        v.addStretch(1)
        self._last_ref = "?"
        self._synced_phase = None

    def refresh(self, s):
        self.gain.follow(s.gain)
        self.tc.follow(s.time_constant)
        if s.reference != self._last_ref:
            self._last_ref = s.reference
            self.btn_1f.setChecked(s.reference == "1f")
            self.btn_2f.setChecked(s.reference == "2f")
            for b in (self.btn_1f, self.btn_2f):
                b.setObjectName("primary" if b.isChecked() else "")
                b.style().unpolish(b); b.style().polish(b)
        if s.reference is None:
            self.ref_badge.setText("unknown")
            self.ref_badge.setStyleSheet(f"color:{COLORS['muted']}; font-size:11px;")
        else:
            self.ref_badge.setText(fmt_hz(s.detect_freq_Hz) if s.ref_ok else "NO REF")
            self.ref_badge.setStyleSheet(
                f"color:{COLORS['ok'] if s.ref_ok else COLORS['danger']}; "
                f"font-weight:700; font-size:11px;")
        ph = s.phase_deg
        if _finite(ph) and ph != self._synced_phase and not self.phase_spin.hasFocus():
            self._synced_phase = ph
            self.phase_spin.setValue(ph)

        tc, order = s.tc_s, s.order
        bw = filters.enbw_Hz(tc, order) if _finite(tc) and tc > 0 else float("nan")
        pct = self.win.cfg.acquisition.settle_percent
        assumed = "" if s.tc_known else " (time constant ASSUMED)"
        self.applied.setText(f"settles {pct:g} % in {fmt_seconds(s.settle_s)}{assumed}  -  "
                             f"ENBW {bw:.3g} Hz, order {order}")
        for b in self.action_btns:
            b.setEnabled(bool(s.connected) and not s.auto_busy and not s.acquiring)
        if s.auto_busy:
            self.note.setText(f"{s.auto_name} running ...")
        elif s.auto_note:
            self.note.setText(f"last: {s.auto_note}")


# ------------------------------------------------------------- live history + plots

_WINDOWS = {"10 s": 10.0, "30 s": 30.0, "1 min": 60.0, "5 min": 300.0}


class History:
    """A rolling record of every live value, shared by the plot.
    Filled once per refresh (~60 ms), so 6000 points hold a bit over 5 minutes."""

    MAX = 6000
    KEYS = ("x", "y", "r", "theta", "dc")

    def __init__(self):
        self.t = deque(maxlen=self.MAX)
        self.v = {k: deque(maxlen=self.MAX) for k in self.KEYS}

    def add(self, t: float, live: dict) -> None:
        def val(x):
            return float(x) if _finite(x) else float("nan")
        self.t.append(t)
        for k, src in (("x", "x"), ("y", "y"), ("r", "r"), ("theta", "theta_deg"),
                       ("dc", "dc")):
            self.v[k].append(val(live.get(src)))

    def clear(self) -> None:
        self.t.clear()
        for d in self.v.values():
            d.clear()

    def window(self, keys, seconds: float):
        """(t relative to now, {key: values}) for the last `seconds`."""
        import numpy as np
        if not self.t:
            return np.array([]), {k: np.array([]) for k in keys}
        t = np.fromiter(self.t, float, len(self.t))
        start = int(np.searchsorted(t, t[-1] - seconds))
        out = {k: np.fromiter(self.v[k], float, len(self.v[k]))[start:] for k in keys}
        return t[start:] - t[-1], out


def _make_plot(y_label: str, units: str):
    import pyqtgraph as pg
    pg.setConfigOptions(antialias=True)
    w = pg.PlotWidget(background=COLORS["code_bg"])
    w.setMinimumHeight(140)
    ax_pen = pg.mkPen(COLORS["muted"])
    for name in ("left", "bottom"):
        ax = w.getAxis(name)
        ax.setPen(ax_pen)
        ax.setTextPen(ax_pen)
    w.setLabel("left", y_label, units=units)
    w.setLabel("bottom", "time", units="s")
    w.showGrid(x=True, y=True, alpha=0.15)
    return w


# ------------------------------------------------------------- the tabs

class LockInTab(QtWidgets.QWidget):
    """Settings on the left; readouts, range meter and live plot on the right."""

    QUANTITIES = {"R": ("r",), "X and Y": ("x", "y"), "Theta": ("theta",), "DC": ("dc",)}

    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        grid = QtWidgets.QGridLayout(self)
        grid.setContentsMargins(0, 8, 0, 0); grid.setSpacing(10)

        self.controls = Controls(win)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        scroll.setWidget(self.controls)
        scroll.setFixedWidth(360)
        grid.addWidget(scroll, 0, 0, 2, 1)

        card, lay = _card("Live")
        big = QtWidgets.QHBoxLayout(); big.setSpacing(20)
        r_box = QtWidgets.QVBoxLayout(); r_box.setSpacing(0)
        r_box.addWidget(_cap("R"))
        r_line = QtWidgets.QHBoxLayout()
        self.r_val = QtWidgets.QLabel("--"); self.r_val.setObjectName("bigValue")
        self.r_val.setMinimumWidth(150)
        self.r_val.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignBottom)
        self.r_unit = QtWidgets.QLabel("V"); self.r_unit.setObjectName("unit")
        r_line.addWidget(self.r_val); r_line.addWidget(self.r_unit, 0, QtCore.Qt.AlignBottom)
        r_line.addStretch(1)
        r_box.addLayout(r_line)
        big.addLayout(r_box, 1)
        th_box = QtWidgets.QVBoxLayout(); th_box.setSpacing(0)
        th_box.addWidget(_cap("Theta"))
        self.th_val = QtWidgets.QLabel("--"); self.th_val.setObjectName("midValue")
        th_box.addWidget(self.th_val)
        big.addLayout(th_box)
        lay.addLayout(big)
        self.xy = QtWidgets.QLabel("--"); self.xy.setObjectName("mono")
        lay.addWidget(self.xy)
        self.dc = QtWidgets.QLabel("--"); self.dc.setObjectName("mono")
        lay.addWidget(self.dc)
        self.freq = QtWidgets.QLabel("--"); self.freq.setObjectName("mono")
        lay.addWidget(self.freq)
        self.sample = QtWidgets.QLabel("no settled sample yet"); self.sample.setObjectName("hint")
        self.sample.setWordWrap(True)
        lay.addWidget(self.sample)
        lay.addStretch(1)
        grid.addWidget(card, 0, 1)

        mcard, mlay = _card("Range")
        self.meter = RangeMeter()
        mlay.addWidget(self.meter, 1)
        grid.addWidget(mcard, 0, 2)

        plot_card, plot_lay = _card()
        head = QtWidgets.QHBoxLayout(); head.setSpacing(8)
        title = QtWidgets.QLabel("LIVE PLOT"); title.setObjectName("cardTitle")
        head.addWidget(title); head.addStretch(1)
        head.addWidget(_cap("Show"))
        self.quantity = QtWidgets.QComboBox(); self.quantity.addItems(list(self.QUANTITIES))
        self.quantity.currentTextChanged.connect(self._quantity_changed)
        head.addWidget(self.quantity)
        head.addWidget(_cap("Window"))
        self.window_box = QtWidgets.QComboBox(); self.window_box.addItems(list(_WINDOWS))
        self.window_box.setCurrentText("30 s")
        head.addWidget(self.window_box)
        self.pause = QtWidgets.QCheckBox("Pause")
        self.pause.setToolTip("Freeze the plot. Data keeps being recorded.")
        head.addWidget(self.pause)
        clear = QtWidgets.QPushButton("Clear")
        clear.setToolTip("Forget the recorded history of the plot")
        clear.clicked.connect(win.history.clear)
        mark_always(clear)       # only clears this window's plot: fine for a viewer
        head.addWidget(clear)
        plot_lay.addLayout(head)
        self.plot = _make_plot("R", "V")
        self.legend = self.plot.addLegend(offset=(10, 10), labelTextColor=COLORS["text"])
        import pyqtgraph as pg
        acc = COLORS["accent"]
        self.curves = {
            "r": self.plot.plot([], [], pen=pg.mkPen(acc, width=2), name="R"),
            "x": self.plot.plot([], [], pen=pg.mkPen(acc, width=2), name="X"),
            "y": self.plot.plot([], [], pen=pg.mkPen(COLORS["quad"], width=2), name="Y"),
            "theta": self.plot.plot([], [], pen=pg.mkPen(acc, width=2), name="theta"),
            "dc": self.plot.plot([], [], pen=pg.mkPen(COLORS["ok"], width=2), name="DC"),
        }
        plot_lay.addWidget(self.plot, 1)
        grid.addWidget(plot_card, 1, 1, 1, 2)

        grid.setColumnStretch(1, 1)
        grid.setRowStretch(1, 1)
        self._quantity_changed(self.quantity.currentText())

    def _quantity_changed(self, name: str):
        shown = self.QUANTITIES[name]
        self.legend.clear()
        for key, curve in self.curves.items():
            curve.setVisible(key in shown)
            if key in shown:
                self.legend.addItem(curve, curve.name())
        if name == "Theta":
            self.plot.setLabel("left", "theta", units="deg")
        else:
            self.plot.setLabel("left", name, units="V")
        self.redraw()

    def refresh(self, s):
        self.controls.refresh(s)
        live = s.live
        v, unit = si(live.get("r"))
        self.r_val.setText(v); self.r_unit.setText(unit)
        th = live.get("theta_deg")
        self.th_val.setText(f"{th:+.2f} deg" if _finite(th) else "--")
        xv, xu = si(live.get("x")); yv, yu = si(live.get("y"))
        self.xy.setText(f"X {xv} {xu}    Y {yv} {yu}")
        dv, du = si(live.get("dc"))
        self.dc.setText(f"DC {dv} {du}")
        self.freq.setText(f"f ref {fmt_hz(s.ref_freq_Hz)}   detect "
                          f"{s.reference or 'unknown'}   phase {s.phase_deg:+.2f} deg"
                          if _finite(s.phase_deg) else f"f ref {fmt_hz(s.ref_freq_Hz)}")
        smp = s.sample
        if smp.get("acq_id"):
            rv, ru = si(smp.get("r"))
            ovl = "  OVERLOAD" if smp.get("overload") else ""
            self.sample.setText(f"last settled sample #{smp['acq_id']}: R {rv} {ru}, "
                                f"theta {smp.get('theta_deg', float('nan')):+.2f} deg{ovl}")
        self.meter.set_state(live.get("x"), live.get("y"), bool(s.overload),
                             bool(s.connected) and not s.ref_ok, s.acquiring)

    def redraw(self):
        if self.pause.isChecked():
            return
        keys = tuple(self.curves)
        t, vals = self.win.history.window(keys, _WINDOWS[self.window_box.currentText()])
        for q in keys:
            if self.curves[q].isVisible():
                self.curves[q].setData(t, vals[q], connect="finite")


class InstrumentTab(QtWidgets.QWidget):
    """Connection, every setting, and the full log."""

    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        grid = QtWidgets.QGridLayout(self)
        grid.setContentsMargins(0, 8, 0, 0); grid.setSpacing(10)

        card, lay = _card("Instrument")
        form = QtWidgets.QFormLayout(); form.setSpacing(6)
        self.f_conn = QtWidgets.QLabel("--")
        self.f_idn = QtWidgets.QLabel("--"); self.f_idn.setWordWrap(True)
        self.f_res = QtWidgets.QLabel("--")
        self.f_error = QtWidgets.QLabel("none"); self.f_error.setWordWrap(True)
        for label, w in (("connection", self.f_conn), ("instrument", self.f_idn),
                         ("port", self.f_res), ("hardware error", self.f_error)):
            form.addRow(_cap(label), w)
        lay.addLayout(form)
        lay.addStretch(1)
        grid.addWidget(card, 0, 0)

        scard, slay = _card("Settings")
        self.settings = SettingsPanel(win.ctrl, win.cfg, lambda: None, self)
        self.settings.add_apply_button("Apply")
        slay.addWidget(self.settings, 1)
        grid.addWidget(scard, 0, 1, 2, 1)

        lcard, llay = _card("Log")
        self.log = QtWidgets.QPlainTextEdit(); self.log.setObjectName("log")
        self.log.setReadOnly(True); self.log.setMaximumBlockCount(2000)
        llay.addWidget(self.log)
        grid.addWidget(lcard, 1, 0)

        grid.setColumnStretch(0, 1); grid.setColumnStretch(1, 1)
        grid.setRowStretch(0, 1); grid.setRowStretch(1, 2)

    def refresh(self, s):
        cfg = self.win.cfg
        self.f_conn.setText("connected" if s.connected else "offline")
        self.f_conn.setStyleSheet(f"color:{COLORS['ok'] if s.connected else COLORS['danger']};"
                                  f" font-weight:700;")
        self.f_idn.setText(s.idn or "--")
        self.f_res.setText("remote service" if self.win._remote else cfg.hardware.port)
        self.f_error.setText(s.hw_error or "none")
        self.f_error.setStyleSheet(f"color:{COLORS['danger'] if s.hw_error else COLORS['muted']};")


# ------------------------------------------------------------- main window

class MainWindow(QtWidgets.QMainWindow):
    TAB_INSTRUMENT = 1

    def __init__(self, ctrl, cfg: Config, remote: bool = False):
        super().__init__()
        self.ctrl = ctrl
        self.cfg = cfg
        self._remote = remote
        self.history = History()
        self.setWindowTitle("Signaloc 2100 - Lock-in Amplifier" + ("  (remote)" if remote else ""))
        self.resize(1280, 860)

        root = QtWidgets.QWidget(); root.setObjectName("root")
        self.setCentralWidget(root)
        outer = QtWidgets.QVBoxLayout(root)
        outer.setContentsMargins(14, 10, 14, 14); outer.setSpacing(8)
        # Control or viewer (control_bar.py): only for a GUI on a service.
        self._control_bar = None
        if remote and hasattr(ctrl, "take_control"):
            self._control_bar = ControlBar(ctrl, self,
                                           log=lambda lvl, msg: self._on_event(lvl, msg))
            outer.addWidget(self._control_bar)
        outer.addWidget(self._build_strip())

        self.tabs = QtWidgets.QTabWidget()
        self.main_tab = LockInTab(self)
        self.inst_tab = InstrumentTab(self)
        self.tabs.addTab(self.main_tab, "Lock-in")
        self.tabs.addTab(self.inst_tab, "Instrument")
        self.tabs.currentChanged.connect(self._tab_changed)
        outer.addWidget(self.tabs, 1)

        self.controls = self.main_tab.controls
        self.log = self.inst_tab.log
        mark_always(self.inst_tab.settings.save_btn, self.inst_tab.settings.revert_btn)

        self.bridge = Bridge()
        self.bridge.event.connect(self._on_event)
        self.ctrl._on_event = lambda lvl, msg: self.bridge.event.emit(lvl, msg)

        self.ctrl.start()
        self._t0 = time.monotonic()
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(60)
        self.timer.timeout.connect(self._refresh)
        self.timer.start()

        if self._control_bar is not None:
            self._control_bar.claim_if_free()

    def _build_strip(self):
        card = QtWidgets.QFrame(); card.setObjectName("card")
        h = QtWidgets.QHBoxLayout(card)
        h.setContentsMargins(14, 8, 14, 8); h.setSpacing(14)
        title = QtWidgets.QLabel("SIGNALOC")
        title.setStyleSheet(f"color:{COLORS['accent']}; font-size:20px; font-weight:800; "
                            f"letter-spacing:2px;")
        h.addWidget(title)
        self.conn_dot = QtWidgets.QLabel("connecting")
        h.addWidget(self.conn_dot)
        self.idn_label = QtWidgets.QLabel("--")
        self.idn_label.setStyleSheet(f"color:{COLORS['muted']}; font-size:11px;")
        h.addWidget(self.idn_label)
        h.addSpacing(8)
        self.acq_btn = QtWidgets.QPushButton("Acquire"); self.acq_btn.setObjectName("primary")
        self.acq_btn.setToolTip("Wait the settling time, then latch one sample")
        self.acq_btn.clicked.connect(lambda: self.call(self.ctrl.acquire))
        h.addWidget(self.acq_btn)
        self.acq_bar = QtWidgets.QProgressBar(); self.acq_bar.setRange(0, 1000)
        self.acq_bar.setTextVisible(False); self.acq_bar.setFixedSize(100, 10)
        h.addWidget(self.acq_bar)
        self.sample_label = QtWidgets.QLabel("no sample yet"); self.sample_label.setObjectName("mono")
        self.sample_label.setSizePolicy(QtWidgets.QSizePolicy.Ignored,
                                        QtWidgets.QSizePolicy.Preferred)
        h.addWidget(self.sample_label, 1)
        self.last_msg = QtWidgets.QLabel("")
        self.last_msg.setStyleSheet(f"color:{COLORS['muted']}; font-size:11px;")
        self.last_msg.setMaximumWidth(420)
        h.addWidget(self.last_msg)
        return card

    def call(self, fn, *args):
        """Run a command and surface a refusal in the log (a local brain
        raises, a remote client returns ok:false or raises ControlRefused)."""
        try:
            r = fn(*args)
        except Exception as exc:
            self._on_event("error", str(exc))
            return None
        if isinstance(r, dict) and r.get("ok") is False:
            self._on_event("error", r.get("error", "refused"))
        return r

    def _tab_changed(self, index: int):
        if index == self.TAB_INSTRUMENT:
            self.inst_tab.settings.reload()
        self._redraw_visible()

    def _on_event(self, level: str, msg: str):
        color = COLORS["danger"] if level == "error" else (
            COLORS["accent"] if level == "warn" else COLORS["muted"])
        stamp = time.strftime("%H:%M:%S")
        self.log.appendHtml(
            f'<span style="color:{COLORS["accent_dim"]}">{stamp}</span> '
            f'<span style="color:{color}">{msg}</span>')
        self.last_msg.setText(f"{stamp}  {msg}")
        self.last_msg.setToolTip(msg)
        self.last_msg.setStyleSheet(f"color:{color}; font-size:11px;"
                                    + (" font-weight:700;" if level != "info" else ""))

    def _refresh(self):
        if self._control_bar is not None:
            self._control_bar.refresh()
        s = self.ctrl.status()
        if s.hw_error:
            self.conn_dot.setText("hardware error")
            self.conn_dot.setStyleSheet(f"color:{COLORS['danger']}; font-weight:700;")
        elif s.connected:
            self.conn_dot.setText("connected")
            self.conn_dot.setStyleSheet(f"color:{COLORS['ok']}; font-weight:700;")
        else:
            self.conn_dot.setText("offline")
            self.conn_dot.setStyleSheet(f"color:{COLORS['danger']}; font-weight:700;")
        if s.idn:
            self.idn_label.setText(s.idn)

        self.acq_bar.setValue(int(1000 * (s.acq_progress if s.acquiring else 0)))
        self.acq_btn.setEnabled(bool(s.connected) and not s.acquiring and not s.auto_busy)
        smp = s.sample
        if smp.get("acq_id"):
            rv, ru = si(smp.get("r"))
            ovl = "  OVERLOAD" if smp.get("overload") else ""
            self.sample_label.setText(
                f"#{smp['acq_id']}  settle {fmt_seconds(smp.get('settle_s'))}, "
                f"{smp.get('n_avg', 1)} pts  |  R {rv} {ru}  "
                f"theta {smp.get('theta_deg', float('nan')):+.2f} deg{ovl}")

        self.history.add(time.monotonic() - self._t0, s.live)
        self.main_tab.refresh(s)
        self.inst_tab.refresh(s)
        self._redraw_visible()

    def _redraw_visible(self):
        if self.tabs.currentWidget() is self.main_tab:
            self.main_tab.redraw()

    def closeEvent(self, ev: QtGui.QCloseEvent):
        self.timer.stop()
        self.ctrl.shutdown()
        super().closeEvent(ev)


def run_app(ctrl, cfg, remote: bool = False) -> int:
    """Start the Qt app. The theme is chosen ONCE here, before any widget."""
    set_theme(getattr(cfg.ui, "theme", "dark"))
    # '.' decimal point and no thousands separator, whatever the locale (gotcha #18)
    loc = QtCore.QLocale.c()
    loc.setNumberOptions(QtCore.QLocale.OmitGroupSeparator)
    QtCore.QLocale.setDefault(loc)
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    from .theme import apply_window_icon
    apply_window_icon(app)
    app.setStyle("Fusion")
    apply_palette(app)
    app.setStyleSheet(build_stylesheet() + _EXTRA_QSS())
    win = MainWindow(ctrl, cfg, remote=remote)
    win.show()
    return app.exec()


def _EXTRA_QSS() -> str:
    """Styles only this module needs, built from the active palette."""
    return f"""
QLabel#midValue {{ font-size: 20px; font-weight: 700; color: {COLORS['text']}; }}
QLabel#mono {{ font-family: "Cascadia Code", "Consolas", monospace; font-size: 12px;
              color: {COLORS['text']}; }}
QProgressBar {{ background: {COLORS['panel_hi']}; border: 1px solid {COLORS['border']};
               border-radius: 5px; }}
QProgressBar::chunk {{ background: {COLORS['accent']}; border-radius: 4px; }}
QPushButton:disabled {{ color: {COLORS['muted']}; }}
QDoubleSpinBox:disabled, QComboBox:disabled {{ color: {COLORS['muted']}; }}
"""


def main(theme: str | None = None) -> int:
    """Default: run against the built-in simulator, in-process."""
    cfg = Config()
    if theme:
        cfg.ui.theme = theme
    li, _ = build_sim_system(cfg)
    return run_app(li, cfg)


if __name__ == "__main__":
    raise SystemExit(main())
