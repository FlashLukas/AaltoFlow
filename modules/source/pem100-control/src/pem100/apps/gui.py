"""Control GUI for the Hinds PEM-100 photoelastic modulator.

Run it (after `uv sync --extra gui`) with:
    uv run scripts/run_gui.py                 # local simulator
    uv run scripts/run_gui.py --connect HOST  # a running service

This window holds a Modulator-like object (a real in-process Modulator, or a
Pem100Client facade for a remote service). It sends commands (set_wavelength
/ set_retardation / set_inhibit) and reads a status snapshot on a Qt timer.
Events arrive on a Qt signal so they can safely cross into the GUI thread.

The signature indicator is the PEMIndicator: the modulator crystal (a bar with
its piezo transducer) that visibly breathes, and next to it the polarisation
state of 45-degree light after the PEM -- an ellipse that swings from linear
through elliptical and back, as far as the set retardation takes it. It stops
(a static line, grey crystal) when the modulation is inhibited.
"""

from __future__ import annotations

import math
import time

from PySide6 import QtCore, QtGui, QtWidgets

from ..config import Config
from ..sim_system import build_sim_system
from .theme import COLORS, build_stylesheet, apply_palette, set_theme
from .settings_dialog import SettingsDialog
from .control_bar import ControlBar, mark_always
from ..control import ControlRefused

#: Retardation presets (waves) offered as one-click buttons, with why
PRESETS = (("λ/4", 0.25, "quarter wave"),
           ("λ/2", 0.5, "half wave"),
           ("J0 = 0", 0.383, "0.383 waves = 2.405 rad, the first zero of J0: the "
                             "usual MOKE setting (no modulation term in the DC signal)"))


class Bridge(QtCore.QObject):
    """Carries modulator events across the thread boundary into the GUI."""
    event = QtCore.Signal(str, str)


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


# ------------------------------------------------------------- the indicator

class PEMIndicator(QtWidgets.QWidget):
    """The modulator crystal and the polarisation ellipse it produces.

    Physics behind the picture (kept honest, only slowed down ~10^4 times):
    the PEM's retardation is delta(t) = A sin(w t), A = 2 pi x (retardation in
    waves). Light polarised at 45 degrees to the PEM axis leaves with Jones
    vector (1, e^{i delta}) / sqrt 2: linear at delta = 0, circular at
    delta = pi/2, linear again (rotated 90 degrees) at delta = pi. The ellipse
    is drawn from that vector at the animation's current delta, so a
    quarter-wave setting just reaches a circle, a 0.383-wave setting goes past
    it, and a small retardation only opens the line a little.
    """

    def __init__(self):
        super().__init__()
        self.setFixedHeight(120)
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        self._running = False
        self._busy = False
        self._amp_rad = 0.0
        self._t = 0.0
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(33)          # ~30 fps, independent of the status poll
        self._timer.timeout.connect(self._tick)

    def set_state(self, modulating: bool, retardation_waves: float, busy: bool = False):
        self._running = bool(modulating)
        self._amp_rad = 2 * math.pi * max(0.0, float(retardation_waves))
        self._busy = bool(busy)
        if self._running and not self._timer.isActive():
            self._timer.start()
        elif not self._running and self._timer.isActive():
            self._timer.stop()
        self.update()

    def _tick(self):
        self._t = (self._t + 0.033) % 1000.0
        self.update()

    def phase(self) -> float:
        """Current retardation delta (rad) of the animation; 0 when stopped."""
        if not self._running:
            return 0.0
        return self._amp_rad * math.sin(2 * math.pi * 0.7 * self._t)

    def paintEvent(self, ev):
        from PySide6.QtGui import QPainter, QColor, QPen, QPainterPath
        from PySide6.QtCore import QRectF, QPointF, Qt

        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        accent = QColor(COLORS["accent"])
        muted = QColor(COLORS["muted"])
        delta = self.phase()
        squeeze = math.sin(2 * math.pi * 0.7 * self._t) if self._running else 0.0

        # ---- the crystal + transducer (left half) ------------------------
        cx, cy = w * 0.30, h * 0.46
        bar_w, bar_h = min(150.0, w * 0.34), 30.0
        bw = bar_w * (1.0 + 0.05 * squeeze)            # the bar "breathes"
        bh = bar_h * (1.0 - 0.10 * squeeze)
        bar = QRectF(cx - bw / 2, cy - bh / 2, bw, bh)
        glass = QColor(accent) if self._running else QColor(muted)
        fill = QColor(glass)
        fill.setAlpha(60 + int(60 * abs(squeeze)) if self._running else 35)
        p.setPen(QPen(glass, 1.8))
        p.setBrush(fill)
        p.drawRoundedRect(bar, 4, 4)
        # strain fringes across the bar, denser where it is squeezed
        if self._running:
            n = 5
            for i in range(1, n):
                x = bar.left() + bar.width() * i / n
                a = int(40 + 120 * abs(squeeze))
                p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), a), 1.2))
                p.drawLine(QPointF(x, bar.top() + 3), QPointF(x, bar.bottom() - 3))
        # the piezo transducer glued to the right end
        tr = QRectF(bar.right(), cy - bar_h * 0.42, 16, bar_h * 0.84)
        p.setPen(QPen(QColor(COLORS["border"]), 1.2))
        p.setBrush(QColor(COLORS["panel_hi"]))
        p.drawRect(tr)
        p.setPen(QPen(glass, 1.4))
        for k in (0.3, 0.7):
            y = tr.top() + tr.height() * k
            p.drawLine(QPointF(tr.left() + 3, y), QPointF(tr.right() - 3, y))
        # the beam through the crystal
        beam = QColor(COLORS["text"])
        beam.setAlpha(110)
        pen = QPen(beam, 1.4, Qt.DashLine)
        p.setPen(pen)
        p.drawLine(QPointF(8, cy), QPointF(bar.left() - 4, cy))
        p.drawLine(QPointF(tr.right() + 6, cy), QPointF(w * 0.58, cy))

        # ---- the polarisation ellipse (right half) -----------------------
        ex, ey, r = w * 0.76, h * 0.46, min(h * 0.36, w * 0.16)
        p.setPen(QPen(QColor(COLORS["grid"]), 1))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(QPointF(ex, ey), r, r)
        p.drawLine(QPointF(ex - r, ey), QPointF(ex + r, ey))
        p.drawLine(QPointF(ex, ey - r), QPointF(ex, ey + r))
        # Jones (1, e^{i delta})/sqrt2 traced over one optical cycle:
        # Ex = cos(wt), Ey = cos(wt - delta)
        path = QPainterPath()
        for k in range(65):
            th = 2 * math.pi * k / 64
            # each component 1/sqrt2, so the 45-degree line reaches the circle
            x = ex + r * 0.95 * math.cos(th) / math.sqrt(2)
            y = ey - r * 0.95 * math.cos(th - delta) / math.sqrt(2)
            path.moveTo(x, y) if k == 0 else path.lineTo(x, y)
        col = QColor(COLORS["accent_hi"]) if self._running else QColor(muted)
        p.setPen(QPen(col, 2.4))
        p.drawPath(path)

        # ---- caption -----------------------------------------------------
        if self._busy:
            cap, ccol = "SETTLING", QColor(COLORS["accent"])
        elif self._running:
            cap, ccol = "MODULATING", QColor(COLORS["accent_hi"])
        else:
            cap, ccol = "INHIBITED", muted
        p.setPen(ccol)
        f = p.font(); f.setBold(True); f.setPointSize(8); p.setFont(f)
        p.drawText(QRectF(0, h - 16, w * 0.6, 14), QtCore.Qt.AlignHCenter, cap)
        p.setPen(muted)
        p.drawText(QRectF(w * 0.52, h - 16, w * 0.48, 14), QtCore.Qt.AlignHCenter,
                   "polarisation, 45° in")
        p.end()


# ------------------------------------------------------------- main window

class MainWindow(QtWidgets.QMainWindow):
    def __init__(self, ctrl, cfg: Config, remote: bool = False):
        super().__init__()
        self.ctrl = ctrl
        self.cfg = cfg
        self._remote = remote
        title = "PEM-100 · Photoelastic Modulator"
        if remote:
            title += "  (remote)"
        self.setWindowTitle(title)
        self.resize(1080, 660)

        root = QtWidgets.QWidget(); root.setObjectName("root")
        outer = QtWidgets.QHBoxLayout(root)
        outer.setContentsMargins(16, 16, 16, 16)
        outer.setSpacing(16)
        outer.addWidget(self._build_sidebar(), 0)
        outer.addWidget(self._build_main(), 1)
        # Control or viewer (control_bar.py): a bar across the top, only for a
        # GUI on a service -- a local GUI owns its simulator.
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

        self.ctrl.start()
        # The boxes were built with placeholders; show what the controller is
        # ACTUALLY set to (adopted at start), so "Set" without typing changes
        # nothing.
        self._sync_inputs_from_status()
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(60)
        self.timer.timeout.connect(self._refresh)
        self.timer.start()
        if self._control_bar is not None:
            self._control_bar.claim_if_free()

    # ---- layout ----------------------------------------------------------

    def _build_sidebar(self) -> QtWidgets.QWidget:
        panel = QtWidgets.QWidget()
        panel.setFixedWidth(360)
        col = QtWidgets.QVBoxLayout(panel)
        col.setContentsMargins(0, 0, 0, 0); col.setSpacing(16)

        header = QtWidgets.QHBoxLayout()
        title = QtWidgets.QLabel("PEM-100")
        title.setStyleSheet(f"color:{COLORS['accent']}; font-size:20px; font-weight:800; letter-spacing:2px;")
        header.addWidget(title); header.addStretch(1)
        settings_btn = QtWidgets.QPushButton("⚙  Settings")
        settings_btn.clicked.connect(self._open_settings)
        mark_always(settings_btn)    # a viewer may LOOK; the service refuses the OK
        header.addWidget(settings_btn)
        col.addLayout(header)

        # state card
        rcard, rlay = _card()
        top = QtWidgets.QHBoxLayout()
        self.state_badge = QtWidgets.QLabel("—")
        self.state_badge.setObjectName("stateBadge")
        top.addWidget(self.state_badge)
        top.addStretch(1)
        self.conn_dot = QtWidgets.QLabel("●  connecting")
        self.conn_dot.setStyleSheet(f"color:{COLORS['muted']}; font-weight:600;")
        top.addWidget(self.conn_dot)
        rlay.addLayout(top)
        self.idn_label = QtWidgets.QLabel("—")
        self.idn_label.setStyleSheet(f"color:{COLORS['muted']}; font-size:11px;")
        rlay.addWidget(self.idn_label)
        self.err_label = QtWidgets.QLabel("")
        self.err_label.setWordWrap(True)
        self.err_label.setStyleSheet(f"color:{COLORS['danger']}; font-size:11px; font-weight:600;")
        self.err_label.hide()
        rlay.addWidget(self.err_label)
        col.addWidget(rcard)

        # inhibit toggle (big)
        self.inh_btn = QtWidgets.QPushButton("Inhibit modulation")
        self.inh_btn.setObjectName("primary")
        self.inh_btn.setMinimumHeight(44)
        self.inh_btn.setToolTip("Stop / restart the PEM's modulation (the controller's INHIBIT)")
        self.inh_btn.clicked.connect(self._toggle_inhibit)
        col.addWidget(self.inh_btn)
        self._inhibited = False

        # wavelength
        wcard, wlay = _card("Wavelength")
        wrow = QtWidgets.QHBoxLayout()
        self.wl_spin = QtWidgets.QDoubleSpinBox()
        self.wl_spin.setDecimals(1); self.wl_spin.setSingleStep(0.1)
        self.wl_spin.setSuffix("  nm")
        self.wl_spin.setToolTip("Wavelength of the light through the PEM; the controller "
                                "scales its drive so the retardation is right AT this wavelength")
        set_wl = QtWidgets.QPushButton("Set"); set_wl.setObjectName("primary")
        set_wl.clicked.connect(self._set_wavelength)
        wrow.addWidget(self.wl_spin, 1); wrow.addWidget(set_wl)
        wlay.addLayout(wrow)
        col.addWidget(wcard)

        # retardation
        rcard2, rlay2 = _card("Retardation")
        rrow = QtWidgets.QHBoxLayout()
        self.ret_spin = QtWidgets.QDoubleSpinBox()
        self.ret_spin.setDecimals(3); self.ret_spin.setSingleStep(0.001)
        self.ret_spin.setSuffix("  waves")
        self.ret_spin.setToolTip("Peak retardation amplitude, in waves (1 = one full wave)")
        set_ret = QtWidgets.QPushButton("Set"); set_ret.setObjectName("primary")
        set_ret.clicked.connect(self._set_retardation)
        rrow.addWidget(self.ret_spin, 1); rrow.addWidget(set_ret)
        rlay2.addLayout(rrow)
        prow = QtWidgets.QHBoxLayout()
        for label, value, why in PRESETS:
            b = QtWidgets.QPushButton(label)
            b.setToolTip(f"{value:g} waves: {why}")
            b.clicked.connect(lambda _=False, v=value: self._preset(v))
            prow.addWidget(b)
        rlay2.addLayout(prow)
        self.ret_hint = QtWidgets.QLabel("")
        self.ret_hint.setObjectName("hint")
        rlay2.addWidget(self.ret_hint)
        self.ret_spin.valueChanged.connect(self._update_ret_hint)
        col.addWidget(rcard2)
        self._apply_limits()

        col.addStretch(1)
        return panel

    def _build_main(self) -> QtWidgets.QWidget:
        panel = QtWidgets.QWidget()
        colw = QtWidgets.QVBoxLayout(panel)
        colw.setContentsMargins(0, 0, 0, 0); colw.setSpacing(16)

        ocard, olay = _card("Controller settings (read back)")
        row = QtWidgets.QHBoxLayout(); row.setSpacing(24)
        self.wl_value = self._readout(row, "Wavelength", "nm", minw=130)
        self.ret_value = self._readout(row, "Retardation", "waves", minw=90)
        self.rad_value = self._readout(row, "Retardation", "rad", minw=90)
        row.addStretch(1)
        olay.addLayout(row)
        self.pem = PEMIndicator()
        olay.addWidget(self.pem)
        self.target_label = QtWidgets.QLabel("")
        self.target_label.setStyleSheet(f"color:{COLORS['muted']};")
        olay.addWidget(self.target_label)
        colw.addWidget(ocard)

        lcard, llay = _card("Status log")
        self.log = QtWidgets.QPlainTextEdit(); self.log.setObjectName("log")
        self.log.setReadOnly(True); self.log.setMaximumBlockCount(500)
        self.log.setMinimumHeight(130)
        llay.addWidget(self.log)
        colw.addWidget(lcard, 1)
        return panel

    def _readout(self, row, label, unit, minw=120):
        box = QtWidgets.QVBoxLayout(); box.setSpacing(2)
        cap = QtWidgets.QLabel(label.upper())
        cap.setStyleSheet(f"color:{COLORS['muted']}; font-size:10px; font-weight:700; letter-spacing:1px;")
        line = QtWidgets.QHBoxLayout(); line.setSpacing(5)
        val = QtWidgets.QLabel("—"); val.setObjectName("bigValue")
        val.setMinimumWidth(minw)
        u = QtWidgets.QLabel(unit); u.setObjectName("unit")
        line.addWidget(val); line.addWidget(u, 0, QtCore.Qt.AlignBottom)
        box.addWidget(cap); box.addLayout(line)
        holder = QtWidgets.QWidget(); holder.setLayout(box)
        row.addWidget(holder)
        return val

    def _apply_limits(self):
        lim = self.cfg.limits
        self.wl_spin.setRange(lim.wavelength_min_nm, lim.wavelength_max_nm)
        self.ret_spin.setRange(lim.retardation_min_waves, lim.retardation_max_waves)

    def _update_ret_hint(self, waves: float):
        self.ret_hint.setText(f"= {2 * math.pi * waves:.3f} rad "
                              f"(J0 = 0 at 2.405 rad, 0.383 waves)")

    def _sync_inputs_from_status(self):
        try:
            s = self.ctrl.status()
            self.wl_spin.setValue(float(s.wavelength_target_nm))
            self.ret_spin.setValue(float(s.retardation_target_waves))
        except Exception:                # no status yet: keep the placeholders
            pass
        self._update_ret_hint(self.ret_spin.value())

    # ---- actions ---------------------------------------------------------

    def _safe(self, fn, *args):
        """Run a command. A refusal (another PC holds control, a value outside
        the limits) goes to the log instead of crashing the window."""
        try:
            fn(*args)
        except ControlRefused as exc:
            self._on_event("error", str(exc))
        except (ValueError, RuntimeError) as exc:
            self._on_event("error", str(exc))

    def _toggle_inhibit(self):
        self._safe(self.ctrl.set_inhibit, not self._inhibited)

    def _set_wavelength(self):
        self._safe(self.ctrl.set_wavelength, self.wl_spin.value())

    def _set_retardation(self):
        self._safe(self.ctrl.set_retardation, self.ret_spin.value())

    def _preset(self, waves: float):
        self.ret_spin.setValue(waves)
        self._set_retardation()

    def _open_settings(self):
        self.ctrl.get_config()          # no-op locally; fetch over the socket if remote
        dlg = SettingsDialog(self.ctrl, self.cfg, self._apply_limits, self)
        dlg.exec()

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
        self._inhibited = bool(s.inhibited)

        self.wl_value.setText(f"{s.wavelength_nm:.1f}")
        self.ret_value.setText(f"{s.retardation_waves:.3f}")
        self.rad_value.setText(f"{2 * math.pi * s.retardation_waves:.3f}")
        tgt = (f"set: {s.wavelength_target_nm:.1f} nm, "
               f"{s.retardation_target_waves:.3f} waves"
               + ("   ·   settling ..." if s.busy else "   ·   confirmed"))
        if not s.inhibit_readable:
            tgt += "   ·   inhibit not read back"
        if tgt != self.target_label.text():
            self.target_label.setText(tgt)

        state = ("busy" if s.busy else "", s.inhibited)
        if state != getattr(self, "_btn_state", None):
            self._btn_state = state
            if s.inhibited is None:
                self.state_badge.setText("UNKNOWN")
                self._badge_color(COLORS["muted"])
            elif s.inhibited:
                self.state_badge.setText("INHIBITED")
                self._badge_color(COLORS["muted"])
            else:
                self.state_badge.setText("MODULATING")
                self._badge_color(COLORS["ok"])
            if s.inhibited:
                self.inh_btn.setText("Resume modulation")
                self.inh_btn.setObjectName("primary")
            else:
                # not "danger": stopping a PEM harms nothing, it is a
                # normal action (the red would say otherwise)
                self.inh_btn.setText("Inhibit modulation")
                self.inh_btn.setObjectName("")
            self.inh_btn.style().unpolish(self.inh_btn)
            self.inh_btn.style().polish(self.inh_btn)

        if s.connected:
            self.conn_dot.setText("●  connected")
            self.conn_dot.setStyleSheet(f"color:{COLORS['ok']}; font-weight:700;")
        else:
            self.conn_dot.setText("●  offline")
            self.conn_dot.setStyleSheet(f"color:{COLORS['danger']}; font-weight:700;")
        if s.idn and s.idn != self.idn_label.text():
            self.idn_label.setText(s.idn)
        err = " · ".join(x for x in (s.hw_error, s.fault) if x)
        if err != self.err_label.text():
            self.err_label.setText(err)
            self.err_label.setVisible(bool(err))

        self.pem.set_state(s.connected and s.inhibited is False,
                           s.retardation_waves, s.busy)

    def _badge_color(self, color):
        self.state_badge.setStyleSheet(
            f"QLabel#stateBadge {{ color:{color}; border-color:{color}; "
            f"background:{COLORS['panel_hi']}; border-radius:10px; padding:4px 12px; "
            f"font-weight:700; letter-spacing:1px; }}")

    def closeEvent(self, ev: QtGui.QCloseEvent):
        self.timer.stop()
        self.ctrl.shutdown()          # local: disconnect (PEM left as it is)
        super().closeEvent(ev)


def run_app(ctrl, cfg, remote: bool = False) -> int:
    """Start the Qt app with a Modulator-like object. The theme is chosen ONCE
    here, from cfg.ui.theme, BEFORE any widget is built."""
    set_theme(getattr(cfg.ui, "theme", "dark"))
    # Numbers in the C locale: on a comma-decimal Windows Qt would show
    # "632,8" and parse a typed "632.8" wrongly (gotcha #18).
    from PySide6.QtCore import QLocale as _QLocale
    _loc = _QLocale.c()
    _loc.setNumberOptions(_QLocale.OmitGroupSeparator)
    _QLocale.setDefault(_loc)
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    from .theme import apply_window_icon
    apply_window_icon(app)
    app.setStyle("Fusion")
    apply_palette(app)
    app.setStyleSheet(build_stylesheet())
    win = MainWindow(ctrl, cfg, remote=remote)
    win.show()
    return app.exec()


def main(theme: str | None = None) -> int:
    """Default: run against the built-in simulator, in-process. `theme` (if
    given) overrides cfg.ui.theme for this launch."""
    cfg = Config()
    if theme:
        cfg.ui.theme = theme
    mod, _ = build_sim_system(cfg)
    return run_app(mod, cfg)


if __name__ == "__main__":
    raise SystemExit(main())
