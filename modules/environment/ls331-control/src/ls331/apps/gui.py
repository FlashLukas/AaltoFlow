"""Control GUI for the Lake Shore 331 cryogenic temperature controller.

Run it (after `uv sync --extra gui`) with:
    uv run scripts/run_gui.py                 # local simulator
    uv run scripts/run_gui.py --connect HOST  # a running service

Architecture in one breath: this window holds a controller-like object (a real
in-process Ls331Controller, or a Ls331Client facade for a remote service). It
sends commands and reads a status snapshot on a Qt timer to update the numbers,
the history chart and the indicator. Brain events arrive on a Qt signal so they
can safely cross into the GUI thread.

Layout: on the left one tab per control loop (setpoint, ramp, output, input,
mode, PID, manual output); on the right both inputs with their reading status,
the "reached" lamps, the CryostatIndicator, the T(t) chart and the log.

The signature widget is the CryostatIndicator: a cold bath at the bottom (blue),
a cold finger up to the sample stage, the loop 1 heater coil on the stage
glowing with the heater output, sensors A (on the stage) and B (on the finger)
-- red when their reading is invalid -- and a log-scale thermometer beside it
from the bath to the upper limit with the setpoint marker.
"""

from __future__ import annotations

import math
import time
from collections import deque

from PySide6 import QtCore, QtGui, QtWidgets

from ..config import (CONTROL_MODES, D_RANGE, HEATER_RANGES, I_RANGE, INPUTS, MOUT_RANGE,
                      P_RANGE, Config)
from ..sim_system import build_sim_system
from .theme import COLORS, build_stylesheet, apply_palette, set_theme
from .settings_dialog import SettingsDialog
from .zones_dialog import ZonesDialog
from .control_bar import ControlBar, mark_always

#: seconds of history in the strip chart
HISTORY_S = 900.0

#: what the mode combo shows for each CMODE word
_MODE_LABELS = {"manual_pid": "Manual PID", "zone": "Zone", "open_loop": "Open loop",
                "autotune_pid": "AutoTune PID", "autotune_pi": "AutoTune PI",
                "autotune_p": "AutoTune P"}


# ------------------------------------------------------------- signal bridge

class Bridge(QtCore.QObject):
    """Carries brain events across the thread boundary into the GUI."""
    event = QtCore.Signal(str, str)


# ------------------------------------------------------------- small helpers

def _card(title: str | None = None):
    frame = QtWidgets.QFrame()
    frame.setObjectName("card")
    lay = QtWidgets.QVBoxLayout(frame)
    lay.setContentsMargins(16, 14, 16, 14)
    lay.setSpacing(10)
    if title:
        lbl = QtWidgets.QLabel(title.upper())
        lbl.setObjectName("cardTitle")
        lay.addWidget(lbl)
    return frame, lay


def _fmt(v, fmt: str) -> str:
    return "--" if v is None or not isinstance(v, (int, float)) or not math.isfinite(v) \
        else format(v, fmt)


def _slope_text(k_per_min) -> str:
    """The MEASURED rate of change, for a status line: "  ·  +1.23 K/min"
    (plus = warming). Shown whenever it is known -- during a ramp, while a
    loop pulls the stage to a new setpoint, and ~0 once it sits there; empty
    while the brain has too few readings for the fit (NaN)."""
    if k_per_min is None or not math.isfinite(k_per_min):
        return ""
    return f"  ·  {k_per_min:+.2f} K/min"


def _dspin(lo, hi, dec, step, suffix=""):
    w = QtWidgets.QDoubleSpinBox()
    w.setRange(lo, hi); w.setDecimals(dec); w.setSingleStep(step)
    if suffix:
        w.setSuffix("  " + suffix)
    return w


def _caption(text: str) -> QtWidgets.QLabel:
    lbl = QtWidgets.QLabel(text)
    lbl.setStyleSheet(f"color:{COLORS['muted']}; font-size:10px; font-weight:700; "
                      "letter-spacing:1px;")
    return lbl


# ------------------------------------------------------------- the indicator

class CryostatIndicator(QtWidgets.QWidget):
    """A cryostat in cross-section, with a thermometer scale beside it.

    * the bath at the bottom is blue (helium / nitrogen); the cold finger
      rises from it to the sample stage;
    * the heater coil on the stage glows amber in proportion to the loop 1
      heater output (HTR?), so "heating hard" and "holding" read at a glance;
      shimmer rises from it while it heats (own ~33 ms timer);
    * sensor A on the stage and sensor B on the finger are dots -- red when
      the 331 flags their reading, green when loop 1 has reached its setpoint;
    * a heater FAULT crosses the coil out in red;
    * the scale is LOGARITHMIC from 1 K to the upper setpoint limit (a cryostat
      lives between 4 and 300 K); the mercury is the loop 1 control
      temperature, the triangle the setpoint.
    """

    def __init__(self):
        super().__init__()
        self.setFixedSize(260, 170)
        self._t = float("nan")
        self._sp = float("nan")
        self._hi = 325.0
        self._heat = 0.0
        self._on = False
        self._reached = False
        self._bad = {"A": False, "B": False}
        self._fault = False
        self._phase = 0.0
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._tick)

    def set_state(self, t_K, sp_K, hi_K, heater_pct, on, reached, bad_a, bad_b, fault):
        self._t = t_K if isinstance(t_K, (int, float)) else float("nan")
        self._sp = sp_K if isinstance(sp_K, (int, float)) else float("nan")
        self._hi = hi_K if isinstance(hi_K, (int, float)) and math.isfinite(hi_K) and hi_K > 2 \
            else 325.0
        h = heater_pct if isinstance(heater_pct, (int, float)) and math.isfinite(heater_pct) else 0.0
        self._heat = max(0.0, min(1.0, h / 100.0))
        self._on, self._reached, self._fault = bool(on), bool(reached), bool(fault)
        self._bad = {"A": bool(bad_a), "B": bool(bad_b)}
        active = self._on and self._heat > 0.0
        if active and not self._timer.isActive():
            self._timer.start()
        elif not active and self._timer.isActive():
            self._timer.stop()
        self.update()

    def _tick(self):
        self._phase = (self._phase + 0.02) % 1.0
        self.update()

    def paintEvent(self, ev):
        from PySide6.QtCore import QPointF, QRectF, Qt
        from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPolygonF

        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        h = self.height()
        accent = QColor(COLORS["accent"])
        hot = QColor(COLORS["accent_hi"])
        muted = QColor(COLORS["muted"])
        metal = QColor("#5a626e")
        cold = QColor("#4aa3df")

        # ---- the vessel and its bath -------------------------------------------
        vx, vw, vtop, vbot = 14.0, 150.0, 18.0, h - 26.0
        p.setPen(QPen(metal, 2.0)); p.setBrush(QColor(COLORS["panel"]))
        p.drawRoundedRect(QRectF(vx, vtop, vw, vbot - vtop), 10, 10)
        bath_top = vbot - 34
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(cold.red(), cold.green(), cold.blue(), 150))
        p.drawRoundedRect(QRectF(vx + 3, bath_top, vw - 6, vbot - bath_top - 3), 8, 8)

        # ---- the cold finger and the stage ----------------------------------------
        cx = vx + vw / 2
        p.setPen(QPen(metal, 2.0)); p.setBrush(QColor(COLORS["panel_hi"]))
        p.drawRect(QRectF(cx - 7, vtop + 54, 14, bath_top - vtop - 50))
        stage = QRectF(cx - 46, vtop + 30, 92, 26)
        p.setBrush(QColor(COLORS["ok"]) if self._reached else QColor(COLORS["panel_hi"]))
        p.drawRoundedRect(stage, 4, 4)

        # heater coil on the stage
        if self._fault:
            glow = QColor(COLORS["danger"])
        elif self._on:
            glow = QColor(accent.red(), accent.green(), accent.blue(), int(70 + 185 * self._heat))
        else:
            glow = muted
        p.setPen(QPen(glow, 2.2)); p.setBrush(Qt.NoBrush)
        path = QPainterPath()
        path.moveTo(stage.left() + 8, stage.center().y())
        for j in range(1, 13):
            path.lineTo(stage.left() + 8 + j * 6, stage.center().y() + (6 if j % 2 else -6))
        p.drawPath(path)
        if self._fault:
            p.setPen(QPen(QColor(COLORS["danger"]), 2.6))
            p.drawLine(QPointF(stage.left() + 6, stage.top() + 3),
                       QPointF(stage.right() - 6, stage.bottom() - 3))
            p.drawLine(QPointF(stage.left() + 6, stage.bottom() - 3),
                       QPointF(stage.right() - 6, stage.top() + 3))
        elif self._on and self._heat > 0.0:
            for k in range(3):
                x0 = stage.left() + 20 + k * 26
                s = (self._phase + k / 3.0) % 1.0
                a = int(200 * (1.0 - s) * (0.3 + 0.7 * self._heat))
                p.setPen(QPen(QColor(hot.red(), hot.green(), hot.blue(), a), 2.0))
                sh = QPainterPath()
                y0 = stage.top() - 2 - s * 18
                sh.moveTo(x0, y0)
                for j in range(1, 4):
                    sh.lineTo(x0 + (4 if j % 2 else -4), y0 - j * 3)
                p.drawPath(sh)

        # sensors: A on the stage, B on the finger
        fnt = p.font(); fnt.setPointSize(7); fnt.setBold(True); p.setFont(fnt)
        for name, pt in (("A", QPointF(stage.right() + 12, stage.center().y())),
                         ("B", QPointF(cx + 18, bath_top - 22))):
            col = QColor(COLORS["danger"]) if self._bad[name] else (
                QColor(COLORS["ok"]) if self._reached else QColor(COLORS["text"]))
            p.setPen(QPen(col, 1.4)); p.setBrush(col)
            p.drawEllipse(pt, 4.5, 4.5)
            p.setPen(col)
            p.drawText(QRectF(pt.x() + 6, pt.y() - 7, 14, 14), Qt.AlignLeft | Qt.AlignVCenter, name)

        # ---- the thermometer (log scale 1 K .. upper limit) ------------------------
        tx, ttop, tbot = 206.0, 12.0, h - 30.0
        lo_l, hi_l = 0.0, math.log10(max(self._hi, 2.0))

        def y_of(v):
            if not v > 0:
                return tbot
            f = (math.log10(v) - lo_l) / (hi_l - lo_l)
            return tbot - max(0.0, min(1.0, f)) * (tbot - ttop)

        p.setPen(QPen(metal, 2.0)); p.setBrush(QColor(COLORS["panel_hi"]))
        p.drawRoundedRect(QRectF(tx - 6, ttop, 12, tbot - ttop + 4), 6, 6)
        p.drawEllipse(QPointF(tx, tbot + 9), 10, 10)
        fill = QColor(COLORS["ok"]) if self._reached else accent
        p.setPen(Qt.NoPen); p.setBrush(fill)
        p.drawEllipse(QPointF(tx, tbot + 9), 7, 7)
        if math.isfinite(self._t):
            y = y_of(self._t)
            p.drawRoundedRect(QRectF(tx - 3, y, 6, tbot - y + 6), 3, 3)
        if math.isfinite(self._sp):
            y = y_of(self._sp)
            p.setBrush(QColor(COLORS["text"]))
            p.drawPolygon(QPolygonF([QPointF(tx - 9, y), QPointF(tx - 16, y - 5),
                                     QPointF(tx - 16, y + 5)]))
        fnt.setBold(False); p.setFont(fnt)
        p.setPen(muted)
        for v in (4.0, 77.0, 300.0):
            if v <= self._hi:
                y = y_of(v)
                p.drawLine(QPointF(tx + 7, y), QPointF(tx + 11, y))
                p.drawText(QRectF(tx + 13, y - 6, 40, 12), Qt.AlignLeft, f"{v:g} K")

        # ---- caption ------------------------------------------------------------------
        if self._fault:
            cap, col = "HEATER FAULT", QColor(COLORS["danger"])
        elif self._bad["A"] and self._bad["B"]:
            cap, col = "NO READING", QColor(COLORS["danger"])
        elif not self._on:
            cap, col = "HEATER OFF", muted
        elif self._reached:
            cap, col = "HOLDING", QColor(COLORS["ok"])
        else:
            cap, col = "REGULATING", hot
        p.setPen(col)
        fnt.setBold(True); fnt.setPointSize(8); p.setFont(fnt)
        p.drawText(QRectF(vx, h - 20, vw, 14), Qt.AlignHCenter, cap)
        p.end()


# ------------------------------------------------------------- one loop's tab

class LoopPanel(QtWidgets.QWidget):
    """Every knob of one control loop. The widgets start at what the 331 is
    ALREADY doing (seeded from the first status), and "Apply loop settings"
    sends only what was edited -- pressing it without editing changes nothing."""

    def __init__(self, win: "MainWindow", n: int):
        super().__init__()
        self.win, self.n = win, n
        ctrl, cfg = win.ctrl, win.cfg
        col = QtWidgets.QVBoxLayout(self)
        col.setContentsMargins(0, 8, 0, 0); col.setSpacing(12)

        # ---- setpoint + ramp ------------------------------------------------------
        scard, slay = _card("Setpoint")
        row = QtWidgets.QHBoxLayout()
        self.sp = _dspin(0.0, 1000.0, 3, 0.5, "K")
        set_btn = QtWidgets.QPushButton("Set"); set_btn.setObjectName("primary")
        set_btn.clicked.connect(lambda: win._call(ctrl.set_setpoint, n, self.sp.value()))
        row.addWidget(self.sp, 1); row.addWidget(set_btn)
        slay.addLayout(row)
        rrow = QtWidgets.QHBoxLayout()
        self.ramp_on = QtWidgets.QCheckBox("Ramp")
        self.ramp_on.setToolTip("The 331's own setpoint ramp: new setpoints are "
                                "approached at the rate on the right")
        # .clicked = the user only (gotcha #13), never a programmatic setChecked
        self.ramp_on.clicked.connect(
            lambda on: win._call(ctrl.set_ramp, n, bool(on), self.rate.value()))
        self.rate = _dspin(0.1, 100.0, 1, 0.5, "K/min")
        sweep = QtWidgets.QPushButton("Sweep")
        sweep.setToolTip("Ramp to the setpoint above at this rate (what a fly scan does)")
        sweep.clicked.connect(lambda: win._call(ctrl.ramp_setpoint, n, self.sp.value(),
                                                self.rate.value() / 60.0))
        stop = QtWidgets.QPushButton("Stop")
        stop.setToolTip("End a running ramp where the temperature is")
        stop.clicked.connect(lambda: win._call(ctrl.ramp_stop, n))
        mark_always(stop)              # the SAFETY set (net/service.py)
        rrow.addWidget(self.ramp_on); rrow.addWidget(self.rate, 1)
        rrow.addWidget(sweep); rrow.addWidget(stop)
        slay.addLayout(rrow)
        self.sp_sub = QtWidgets.QLabel("--")
        self.sp_sub.setStyleSheet(f"color:{COLORS['muted']}; font-size:11px;")
        slay.addWidget(self.sp_sub)
        col.addWidget(scard)

        # ---- output -------------------------------------------------------------------
        ocard, olay = _card("Output")
        orow = QtWidgets.QHBoxLayout()
        if n == 1:
            self.range = QtWidgets.QComboBox()
            self.range.addItems([r.capitalize() for r in HEATER_RANGES])
            # .activated = the user picked it (not a programmatic update)
            self.range.activated.connect(
                lambda i: win._call(ctrl.set_heater_range, HEATER_RANGES[i]))
            orow.addWidget(QtWidgets.QLabel("Heater range")); orow.addWidget(self.range, 1)
        else:
            self.out_on = QtWidgets.QCheckBox("Loop 2 drives the analog output")
            self.out_on.clicked.connect(lambda on: win._call(ctrl.set_loop2_output, bool(on)))
            orow.addWidget(self.out_on, 1)
        off = QtWidgets.QPushButton("Heater OFF"); off.setObjectName("danger")
        off.setToolTip("Both outputs off (heater range off, loop 2 off)")
        off.clicked.connect(lambda: win._call(ctrl.heater_off))
        mark_always(off)               # the SAFETY verb: works for a viewer too
        orow.addWidget(off)
        olay.addLayout(orow)
        self.out_sub = QtWidgets.QLabel("--")
        self.out_sub.setStyleSheet(f"color:{COLORS['muted']}; font-size:11px;")
        olay.addWidget(self.out_sub)
        col.addWidget(ocard)

        # ---- loop settings (stored in the 331) ------------------------------------------
        kcard, klay = _card("Loop settings (stored in the 331)")
        form = QtWidgets.QFormLayout(); form.setSpacing(8)
        self.inp = QtWidgets.QComboBox(); self.inp.addItems(list(INPUTS))
        form.addRow("Control input", self.inp)
        self.mode = QtWidgets.QComboBox()
        self.mode.addItems([_MODE_LABELS[m] for m in CONTROL_MODES])
        form.addRow("Mode", self.mode)
        gains = QtWidgets.QHBoxLayout(); gains.setSpacing(6)
        self.p = _dspin(*P_RANGE, 1, 1.0)
        self.i = _dspin(*I_RANGE, 1, 1.0)
        self.d = _dspin(*D_RANGE, 0, 1.0)
        for lbl, w in (("P", self.p), ("I", self.i), ("D", self.d)):
            gains.addWidget(QtWidgets.QLabel(lbl)); gains.addWidget(w, 1)
        form.addRow("PID", gains)
        self.mout = _dspin(MOUT_RANGE[0], min(MOUT_RANGE[1], cfg.limits.manual_output_max_pct),
                           2, 1.0, "%")
        form.addRow("Manual output", self.mout)
        klay.addLayout(form)
        brow = QtWidgets.QHBoxLayout()
        apply_btn = QtWidgets.QPushButton("Apply loop settings")
        apply_btn.clicked.connect(self._apply)
        # The 331's zone table: PID (and, loop 1, the heater range) chosen by
        # the 331 itself from the setpoint, when the mode above is "Zone".
        zones_btn = QtWidgets.QPushButton("Zones...")
        zones_btn.setToolTip(f"See and edit loop {n}'s zone table in the 331: the PID, "
                             "manual output" + (" and heater range" if n == 1 else "")
                             + " the 331 uses by itself in each temperature zone while "
                               "the mode is Zone")
        zones_btn.clicked.connect(lambda: win._open_zones(n))
        mark_always(zones_btn)         # a viewer may LOOK; the service refuses a write
        brow.addWidget(apply_btn, 1); brow.addWidget(zones_btn)
        klay.addLayout(brow)
        self.zone_sub = QtWidgets.QLabel("")
        self.zone_sub.setStyleSheet(f"color:{COLORS['muted']}; font-size:11px;")
        klay.addWidget(self.zone_sub)
        col.addWidget(kcard)
        col.addStretch(1)
        self.seeded = False

    def apply_limits(self):
        lo, hi = self.win.ctrl.setpoint_limits()
        self.sp.setRange(lo, hi)
        rlo, rhi = self.win.ctrl.ramp_rate_limits()
        self.rate.setRange(rlo, rhi)

    def seed(self, s):
        """Put the 331's present settings into the widgets (adopted values)."""
        n = self.n
        self.apply_limits()
        sp = getattr(s, f"setpoint_{n}_K")
        if math.isfinite(sp):
            self.sp.setValue(sp)
        rate = getattr(s, f"ramp_rate_{n}_K_per_min")
        if math.isfinite(rate):
            self.rate.setValue(rate)
        inp = getattr(s, f"input_{n}")
        if inp in INPUTS:
            self.inp.setCurrentIndex(INPUTS.index(inp))
        mode = getattr(s, f"mode_{n}")
        if mode in CONTROL_MODES:
            self.mode.setCurrentIndex(CONTROL_MODES.index(mode))
        for w, key in ((self.p, "p"), (self.i, "i"), (self.d, "d")):
            v = getattr(s, f"{key}_{n}")
            if math.isfinite(v):
                w.setValue(v)
        mo = getattr(s, f"manual_output_{n}_pct")
        if math.isfinite(mo):
            self.mout.setValue(mo)
        self.seeded = True

    def _apply(self):
        """Push only what differs from what the 331 reports now."""
        n, ctrl, call = self.n, self.win.ctrl, self.win._call
        s = ctrl.status()
        inp = INPUTS[self.inp.currentIndex()]
        if inp != getattr(s, f"input_{n}") or getattr(s, f"units_{n}") != "K":
            call(ctrl.set_control_input, n, inp)
        mode = CONTROL_MODES[self.mode.currentIndex()]
        if mode != getattr(s, f"mode_{n}"):
            call(ctrl.set_mode, n, mode)
        pid = (self.p.value(), self.i.value(), self.d.value())
        have = (getattr(s, f"p_{n}"), getattr(s, f"i_{n}"), getattr(s, f"d_{n}"))
        if any(not math.isfinite(b) or abs(a - b) > 0.04 for a, b in zip(pid, have)):
            call(ctrl.set_pid, n, *pid)
        mo = getattr(s, f"manual_output_{n}_pct")
        if not math.isfinite(mo) or abs(self.mout.value() - mo) > 0.004:
            call(ctrl.set_manual_output, n, self.mout.value())

    def refresh(self, s):
        n = self.n
        if not self.seeded and s.connected and math.isfinite(getattr(s, f"setpoint_{n}_K")):
            self.seed(s)
        zone = getattr(s, f"zone_{n}", 0)
        in_zone_mode = getattr(s, f"mode_{n}") == "zone"
        self.zone_sub.setText(
            (f"zone mode: setpoint in zone {zone} of the table" if zone else
             "zone mode: the setpoint is in no zone of the table") if in_zone_mode else
            (f"zone table: the setpoint falls in zone {zone} (used only in Zone mode)"
             if zone else ""))
        # follow a change made elsewhere (front panel, a scan) unless the user
        # is editing that box right now
        ramp_on = bool(getattr(s, f"ramp_on_{n}"))
        if self.ramp_on.isChecked() != ramp_on:
            self.ramp_on.blockSignals(True); self.ramp_on.setChecked(ramp_on)
            self.ramp_on.blockSignals(False)
        ramping = getattr(s, f"ramping_{n}")
        self.sp_sub.setText(
            f"set {_fmt(getattr(s, f'setpoint_{n}_K'), '.3f')} K on input "
            f"{getattr(s, f'input_{n}') or '-'}  ·  now "
            f"{_fmt(getattr(s, f'control_temperature_{n}_K'), '.3f')} K"
            + _slope_text(getattr(s, f"slope_{n}_K_per_min"))
            + ("  ·  RAMPING" if ramping else "")
            + ("" if getattr(s, f"units_{n}") in ("K", "") else
               f"  ·  units {getattr(s, f'units_{n}')} (not K!)"))
        if n == 1:
            if s.heater_range in HEATER_RANGES and not self.range.view().isVisible():
                self.range.setCurrentIndex(HEATER_RANGES.index(s.heater_range))
            fault = s.heater_fault not in ("", "none")
            self.out_sub.setText(f"heater {_fmt(s.heater_1_pct, '.1f')} %  ·  "
                                 f"{_MODE_LABELS.get(s.mode_1, s.mode_1 or '-')}"
                                 + (f"  ·  FAULT: {s.heater_fault}" if fault else ""))
            self.out_sub.setStyleSheet(
                f"color:{COLORS['danger'] if fault else COLORS['muted']}; font-size:11px;"
                + (" font-weight:700;" if fault else ""))
        else:
            if self.out_on.isChecked() != bool(s.output_2_on):
                self.out_on.blockSignals(True); self.out_on.setChecked(bool(s.output_2_on))
                self.out_on.blockSignals(False)
            self.out_sub.setText(f"output {_fmt(s.output_2_pct, '.1f')} % of 10 V  ·  "
                                 f"{_MODE_LABELS.get(s.mode_2, s.mode_2 or '-')}")


# ------------------------------------------------------------- main window

class MainWindow(QtWidgets.QMainWindow):
    def __init__(self, ctrl, cfg: Config, remote: bool = False):
        super().__init__()
        self.ctrl = ctrl
        self.cfg = cfg
        self._remote = remote
        title = "Lake Shore 331  -  temperature controller"
        if remote:
            title += "  (remote)"
        self.setWindowTitle(title)
        self.resize(1240, 820)
        self._t0 = time.monotonic()
        self._hist = {k: deque() for k in ("t", "A", "B", "sp")}
        self._last_hist = -1.0
        self._announced = False

        root = QtWidgets.QWidget(); root.setObjectName("root")
        # Control or viewer (control_bar.py): a bar above the panels, only for
        # a GUI on a service whose client knows about control -- a local GUI
        # owns its simulator and has nobody to share it with.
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
        outer = QtWidgets.QHBoxLayout(root)
        outer.setContentsMargins(16, 16, 16, 16)
        outer.setSpacing(16)
        outer.addWidget(self._build_sidebar(), 0)
        outer.addWidget(self._build_main(), 1)

        # brain events -> log
        self.bridge = Bridge()
        self.bridge.event.connect(self._on_event)
        self.ctrl._on_event = lambda lvl, msg: self.bridge.event.emit(lvl, msg)

        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(60)
        self.timer.timeout.connect(self._refresh)
        self.timer.start()

        if self._control_bar is not None:
            self._control_bar.claim_if_free()

    # ---- layout ----------------------------------------------------------

    def _build_sidebar(self) -> QtWidgets.QWidget:
        panel = QtWidgets.QWidget()
        panel.setFixedWidth(390)
        col = QtWidgets.QVBoxLayout(panel)
        col.setContentsMargins(0, 0, 0, 0); col.setSpacing(12)

        header = QtWidgets.QHBoxLayout()
        title = QtWidgets.QLabel("LAKE SHORE 331")
        title.setStyleSheet(f"color:{COLORS['accent']}; font-size:20px; font-weight:800; "
                            "letter-spacing:2px;")
        header.addWidget(title); header.addStretch(1)
        settings_btn = QtWidgets.QPushButton("Settings")
        settings_btn.clicked.connect(self._open_settings)
        mark_always(settings_btn)    # a viewer may LOOK; the service refuses the OK
        header.addWidget(settings_btn)
        col.addLayout(header)

        ccard, clay = _card()
        self.conn_dot = QtWidgets.QLabel("●  connecting")
        self.conn_dot.setStyleSheet(f"color:{COLORS['muted']}; font-weight:600;")
        clay.addWidget(self.conn_dot)
        self.idn_label = QtWidgets.QLabel("—")
        self.idn_label.setStyleSheet(f"color:{COLORS['muted']}; font-size:11px;")
        clay.addWidget(self.idn_label)
        col.addWidget(ccard)

        self.tabs = QtWidgets.QTabWidget()
        self.loops = {n: LoopPanel(self, n) for n in (1, 2)}
        self.tabs.addTab(self.loops[1], "Loop 1  ·  heater")
        self.tabs.addTab(self.loops[2], "Loop 2  ·  analog out")
        col.addWidget(self.tabs, 1)
        return panel

    def _readout(self, name: str):
        box = QtWidgets.QVBoxLayout(); box.setSpacing(2)
        box.addWidget(_caption(f"INPUT {name}"))
        line = QtWidgets.QHBoxLayout(); line.setSpacing(5)
        value = QtWidgets.QLabel("—"); value.setObjectName("bigValue")
        value.setMinimumWidth(150)
        unit = QtWidgets.QLabel("K"); unit.setObjectName("unit")
        line.addWidget(value); line.addWidget(unit, 0, QtCore.Qt.AlignBottom)
        line.addStretch(1)
        sub = QtWidgets.QLabel("—")
        sub.setStyleSheet(f"color:{COLORS['muted']}; font-size:11px;")
        box.addLayout(line); box.addWidget(sub)
        return box, value, sub

    def _build_main(self) -> QtWidgets.QWidget:
        panel = QtWidgets.QWidget()
        colw = QtWidgets.QVBoxLayout(panel)
        colw.setContentsMargins(0, 0, 0, 0); colw.setSpacing(16)

        ocard, olay = _card("Temperatures")
        row = QtWidgets.QHBoxLayout(); row.setSpacing(24)
        left = QtWidgets.QVBoxLayout(); left.setSpacing(10)
        self.readouts = {}
        for name in INPUTS:
            box, value, sub = self._readout(name)
            self.readouts[name] = (value, sub)
            left.addLayout(box)
        lamps = QtWidgets.QHBoxLayout(); lamps.setSpacing(18)
        self.lamps = {n: QtWidgets.QLabel(f"●  loop {n}") for n in (1, 2)}
        for n in (1, 2):
            lamps.addWidget(self.lamps[n])
        lamps.addStretch(1)
        left.addLayout(lamps)
        self.alarm_label = QtWidgets.QLabel("")
        self.alarm_label.setWordWrap(True)
        left.addWidget(self.alarm_label)
        left.addStretch(1)
        row.addLayout(left, 1)
        self.indicator = CryostatIndicator()
        row.addWidget(self.indicator, 0, QtCore.Qt.AlignVCenter)
        olay.addLayout(row)
        colw.addWidget(ocard)

        gcard, glay = _card("History")
        self.plot, self.curves = self._make_plot()
        glay.addWidget(self.plot, 1)
        colw.addWidget(gcard, 3)

        lcard, llay = _card("Status log")
        self.log = QtWidgets.QPlainTextEdit(); self.log.setObjectName("log")
        self.log.setReadOnly(True); self.log.setMaximumBlockCount(500)
        self.log.setMinimumHeight(90)
        llay.addWidget(self.log)
        colw.addWidget(lcard, 1)
        return panel

    def _make_plot(self):
        import pyqtgraph as pg
        pg.setConfigOptions(antialias=True)
        w = pg.PlotWidget(background=COLORS["code_bg"])
        w.setMinimumHeight(160)
        pen = pg.mkPen(COLORS["muted"])
        for axis in ("left", "bottom"):
            ax = w.getAxis(axis); ax.setPen(pen); ax.setTextPen(pen)
        w.setLabel("left", "temperature (K)")
        w.setLabel("bottom", "time (s)")
        w.showGrid(x=True, y=True, alpha=0.15)
        legend = w.addLegend(offset=(10, 10))
        legend.setLabelTextColor(COLORS["text"])
        curves = {
            "sp": w.plot([], [], name="setpoint 1",
                         pen=pg.mkPen(COLORS["muted"], width=1, style=QtCore.Qt.DashLine)),
            "B": w.plot([], [], name="input B", pen=pg.mkPen("#4aa3df", width=2)),
            "A": w.plot([], [], name="input A", pen=pg.mkPen(COLORS["accent"], width=2)),
        }
        return w, curves

    # ---- actions ---------------------------------------------------------

    def _call(self, fn, *args):
        """Run a command; a refusal goes to the log instead of crashing the GUI."""
        try:
            fn(*args)
        except Exception as exc:
            self._on_event("error", str(exc))

    def _open_settings(self):
        self.ctrl.get_config()          # no-op locally; fetch over the socket if remote
        dlg = SettingsDialog(self.ctrl, self.cfg, self._on_settings_applied, self)
        dlg.exec()

    def _open_zones(self, n: int = 1):
        """The zone tables of both loops (apps/zones_dialog.py), opened on
        loop n's tab. Modal like Settings; the main window keeps updating."""
        dlg = ZonesDialog(self.ctrl, self.cfg, loop=n, log=self._on_event, parent=self)
        self._zones_dialog = dlg          # tests and renders reach it here
        dlg.exec()

    def _on_settings_applied(self):
        for lp in self.loops.values():
            lp.apply_limits()

    # ---- refresh & events ------------------------------------------------

    def _on_event(self, level: str, msg: str):
        color = COLORS["danger"] if level == "error" else (
            COLORS["accent"] if level == "warn" else COLORS["muted"])
        stamp = time.strftime("%H:%M:%S")
        self.log.appendHtml(
            f'<span style="color:{COLORS["accent_dim"]}">{stamp}</span> '
            f'<span style="color:{color}">{msg}</span>')

    def _refresh(self):
        if self._control_bar is not None:
            self._control_bar.refresh()
        s = self.ctrl.status()
        for lp in self.loops.values():
            lp.refresh(s)
        if not self._announced and s.connected and math.isfinite(s.setpoint_1_K):
            self._announced = True
            # the brain announced this before the window existed; say it again
            self._on_event("info", f"adopted from the 331: loop 1 {s.setpoint_1_K:g} K on "
                                   f"{s.input_1}, heater {s.heater_range}; loop 2 "
                                   f"{s.setpoint_2_K:g} K on {s.input_2}, output "
                                   f"{'ON' if s.output_2_on else 'off'} (nothing commanded)")

        for name in INPUTS:
            k = name.lower()
            value, sub = self.readouts[name]
            state = getattr(s, f"reading_{k}")
            value.setText(_fmt(getattr(s, f"temperature_{k}_K"), ".3f"))
            bad = state not in ("ok", "unknown")
            sub.setText(f"{_fmt(getattr(s, f'sensor_{k}'), '.5f')} sensor units  ·  "
                        f"reading {state}"
                        + _slope_text(getattr(s, f"slope_{k}_K_per_min")))
            sub.setStyleSheet(f"color:{COLORS['danger'] if bad else COLORS['muted']}; "
                              f"font-size:11px;" + (" font-weight:700;" if bad else ""))
        for n in (1, 2):
            ok = getattr(s, f"stable_{n}")
            on = s.heater_on if n == 1 else s.output_2_on
            word = "reached" if ok else ("ramping" if getattr(s, f"ramping_{n}") else
                                         ("not reached" if on else "output off"))
            self.lamps[n].setText(f"●  loop {n} {word}")
            self.lamps[n].setStyleSheet(
                f"color:{COLORS['ok'] if ok else COLORS['muted']}; font-weight:700;")
        alarms = []
        if s.heater_fault not in ("", "none"):
            alarms.append(f"HEATER FAULT ({s.heater_fault}): loop 1 is not regulating")
        if getattr(s, "over_temperature", False):
            alarms.append(f"OVER-TEMPERATURE TRIP (> {_fmt(s.trip_temperature_K, 'g')} K): "
                          "heater outputs switched off")
        for name in INPUTS:
            state = getattr(s, f"reading_{name.lower()}")
            if state not in ("ok", "unknown"):
                alarms.append(f"INPUT {name}: {state.upper()}")
        self.alarm_label.setText("  ·  ".join(alarms))
        self.alarm_label.setStyleSheet(f"color:{COLORS['danger']}; font-weight:700;")

        if s.hw_error:
            self.conn_dot.setText("●  hardware error")
            self.conn_dot.setStyleSheet(f"color:{COLORS['danger']}; font-weight:700;")
            self.conn_dot.setToolTip(s.hw_error)
        elif s.connected:
            self.conn_dot.setText("●  connected" + ("  (simulated)" if s.simulated else ""))
            self.conn_dot.setStyleSheet(f"color:{COLORS['ok']}; font-weight:700;")
            self.conn_dot.setToolTip("")
        else:
            self.conn_dot.setText("●  offline")
            self.conn_dot.setStyleSheet(f"color:{COLORS['danger']}; font-weight:700;")
        if s.idn:
            self.idn_label.setText(s.idn)

        self.indicator.set_state(
            s.control_temperature_1_K, s.setpoint_1_K, s.setpoint_max_K, s.heater_1_pct,
            s.heater_on, s.stable_1, s.reading_a not in ("ok", "unknown"),
            s.reading_b not in ("ok", "unknown"), s.heater_fault not in ("", "none"))

        # history: one point every 0.25 s
        now = time.monotonic() - self._t0
        if now - self._last_hist >= 0.25 and s.connected:
            self._last_hist = now
            h = self._hist
            h["t"].append(now)
            h["A"].append(s.temperature_a_K)
            h["B"].append(s.temperature_b_K)
            h["sp"].append(s.setpoint_1_K)
            while h["t"] and now - h["t"][0] > HISTORY_S:
                for d in h.values():
                    d.popleft()
            t = list(h["t"])
            for k in ("A", "B", "sp"):
                # NaN (an invalid reading) leaves a GAP: connect="finite"
                self.curves[k].setData(t, list(h[k]), connect="finite")

    def closeEvent(self, ev: QtGui.QCloseEvent):
        self.timer.stop()
        # local: stop the brain; remote: just close the client -- the service runs on
        self.ctrl.shutdown()
        super().closeEvent(ev)


def run_app(ctrl, cfg, remote: bool = False) -> int:
    """Start the Qt app with a controller-like object (an in-process
    Ls331Controller, or a Ls331Client facade for a remote service). The theme
    is chosen ONCE here, from cfg.ui.theme, BEFORE any widget is built."""
    set_theme(getattr(cfg.ui, "theme", "dark"))     # swap the active palette first
    # Numbers in the C locale, not the Windows one (gotcha #18).
    loc = QtCore.QLocale.c()
    loc.setNumberOptions(QtCore.QLocale.OmitGroupSeparator)
    QtCore.QLocale.setDefault(loc)
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    from .theme import apply_window_icon
    apply_window_icon(app)
    app.setStyle("Fusion")
    apply_palette(app)
    app.setStyleSheet(build_stylesheet())
    if not remote:
        ctrl.start()                  # the local simulator: open it and start polling
    win = MainWindow(ctrl, cfg, remote=remote)
    win.show()
    return app.exec()


def main(theme: str | None = None) -> int:
    """Default: run against the built-in simulator, in-process. `theme` (if given)
    overrides cfg.ui.theme for this launch.

    The local simulator starts as if the 331 had been left regulating the
    stage at 10 K on the medium range (it is at 9.6 K) -- so the panel shows
    the loop at work. The brain still ADOPTS that state and commands nothing."""
    cfg = Config()
    if theme:
        cfg.ui.theme = theme
    cfg.hardware.poll_s = 0.2
    ctrl, _ = build_sim_system(cfg, start_K=9.6, setpoint_1_K=10.0, heater_range=2)
    return run_app(ctrl, cfg)


if __name__ == "__main__":
    raise SystemExit(main())
