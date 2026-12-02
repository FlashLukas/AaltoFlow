"""Control GUI for the IDS uEye camera, or the simulator.

    uv run scripts/run_gui.py                  # local simulator
    uv run scripts/run_gui.py --real           # the uEye, in this process
    uv run scripts/run_gui.py --connect HOST   # a running service (either kind)

The window holds a Camera-like object (an in-process Camera or a UeyeClient
facade) and never cares which. A 60 ms timer reads status(); a new picture is
fetched only when `frames_received` (or the snapshot number) moved, at most
~10 times a second, shrunk to half size (the mean of 2 x 2 pixels): a viewer
does not need 1.3 MB per frame.

Signature widget: FrameView -- the picture itself, with an exposure gauge on
its right edge (mean and max of the frame against 255, red where it clips)
and saturated pixels painted red, so "too much light" is visible at a glance.
"""

from __future__ import annotations

import math
import time

import numpy as np
from PySide6 import QtCore, QtGui, QtWidgets

from .. import imaging
from .theme import COLORS, build_stylesheet, apply_palette, set_theme
from .settings_dialog import SettingsDialog
from .control_bar import ControlBar, mark_always

SHOW = ("Live (latest frame)", "Last snapshot")
_WHICH = ("latest", "sample")
PREVIEW_SCALE = 0.5


class Bridge(QtCore.QObject):
    """Carries camera events across the thread boundary into the GUI."""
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


def _fmt(v, fmt: str, none: str = "--") -> str:
    return format(v, fmt) if isinstance(v, (int, float)) and math.isfinite(v) else none


def to_qimage(img: np.ndarray, mark_saturated: bool = True) -> QtGui.QImage:
    """uint8 HxW (grey) or HxWx3 (RGB) -> a QImage that owns its pixels.
    Saturated pixels (255) are painted red: physical meaning, so the same
    colour in both themes."""
    a = np.ascontiguousarray(img)
    if a.ndim == 2:
        if mark_saturated and a.size and a.max() >= 255:
            rgb = np.repeat(a[:, :, None], 3, axis=2)
            rgb[a >= 255] = (230, 40, 40)
            a = np.ascontiguousarray(rgb)
        else:
            h, w = a.shape
            return QtGui.QImage(a.data, w, h, w, QtGui.QImage.Format_Grayscale8).copy()
    elif mark_saturated:
        a = a.copy()
        a[(a >= 255).any(axis=2)] = (230, 40, 40)
    h, w = a.shape[:2]
    return QtGui.QImage(a.data, w, h, 3 * w, QtGui.QImage.Format_RGB888).copy()


# ------------------------------------------------------------- the indicator

class FrameView(QtWidgets.QWidget):
    """The picture, scaled to fit with its aspect ratio, plus an exposure gauge."""

    GAUGE_W = 26

    def __init__(self):
        super().__init__()
        self.setMinimumSize(360, 300)
        self._img: QtGui.QImage | None = None
        self._mean = math.nan
        self._max = math.nan
        self._caption = "no frame yet"

    def set_frame(self, img: QtGui.QImage | None, caption: str = ""):
        self._img = img
        self._caption = caption
        self.update()

    def set_levels(self, mean, mx):
        self._mean, self._max = mean, mx
        self.update()

    def paintEvent(self, ev):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.SmoothPixmapTransform)
        w, h = self.width(), self.height()
        area = QtCore.QRectF(0, 0, w - self.GAUGE_W - 10, h - 18)
        p.setPen(QtGui.QPen(QtGui.QColor(COLORS["border"]), 1))
        p.setBrush(QtGui.QColor(COLORS["code_bg"]))
        p.drawRoundedRect(area, 4, 4)
        if self._img is not None and not self._img.isNull():
            iw, ih = self._img.width(), self._img.height()
            k = min((area.width() - 4) / iw, (area.height() - 4) / ih)
            tw, th = iw * k, ih * k
            target = QtCore.QRectF(area.x() + (area.width() - tw) / 2,
                                   area.y() + (area.height() - th) / 2, tw, th)
            p.drawImage(target, self._img)
        else:
            p.setPen(QtGui.QColor(COLORS["muted"]))
            p.drawText(area, QtCore.Qt.AlignCenter, "no picture")
        p.setPen(QtGui.QColor(COLORS["muted"]))
        f = p.font(); f.setPointSize(8); p.setFont(f)
        p.drawText(QtCore.QRectF(0, h - 16, area.width(), 16),
                   QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter, self._caption)

        # the gauge: 0 at the bottom, 255 at the top; the bar is the MEAN, the
        # tick the MAX; the top 5 % red because that is where pixels clip
        gx = w - self.GAUGE_W
        g = QtCore.QRectF(gx, 0, self.GAUGE_W, h - 18)
        p.setPen(QtGui.QPen(QtGui.QColor(COLORS["border"]), 1))
        p.setBrush(QtGui.QColor(COLORS["code_bg"]))
        p.drawRoundedRect(g, 4, 4)
        red = QtGui.QColor(COLORS["danger"]); red.setAlpha(60)
        p.setPen(QtCore.Qt.NoPen); p.setBrush(red)
        p.drawRect(QtCore.QRectF(gx + 1, 1, self.GAUGE_W - 2, g.height() * 0.05))
        gh = g.height() - 4
        if math.isfinite(self._mean):
            fh = gh * min(max(self._mean / 255.0, 0.0), 1.0)
            p.setBrush(QtGui.QColor(COLORS["accent"]))
            p.drawRoundedRect(QtCore.QRectF(gx + 5, 2 + gh - fh, self.GAUGE_W - 10, fh), 2, 2)
        if math.isfinite(self._max):
            y = 2 + gh * (1 - min(max(self._max / 255.0, 0.0), 1.0))
            col = COLORS["danger"] if self._max >= 255 else COLORS["accent_hi"]
            p.setPen(QtGui.QPen(QtGui.QColor(col), 2))
            p.drawLine(QtCore.QPointF(gx + 2, y), QtCore.QPointF(gx + self.GAUGE_W - 2, y))
        p.setPen(QtGui.QColor(COLORS["muted"]))
        p.drawText(QtCore.QRectF(gx - 8, h - 16, self.GAUGE_W + 8, 16), QtCore.Qt.AlignRight,
                   "SAT" if (math.isfinite(self._max) and self._max >= 255) else "")
        p.end()


# ------------------------------------------------------------- main window

class MainWindow(QtWidgets.QMainWindow):
    def __init__(self, ctrl, cfg, remote: bool = False):
        super().__init__()
        self.ctrl = ctrl
        self.cfg = cfg
        self._remote = remote
        self._simulated = None           # learnt from the first status
        self.setWindowTitle("uEye camera" + ("  (remote)" if remote else ""))
        self.resize(1180, 780)

        self._shown_key = None           # (which, frame or snapshot number) on screen
        self._last_fetch = 0.0
        self._last_acq = 0

        root = QtWidgets.QWidget(); root.setObjectName("root")
        outer = QtWidgets.QHBoxLayout(root)
        outer.setContentsMargins(16, 16, 16, 16); outer.setSpacing(16)
        outer.addWidget(self._build_sidebar(), 0)
        outer.addWidget(self._build_main(), 1)
        # Control or viewer (control_bar.py): a bar across the top, only for a
        # GUI on a service -- a local GUI owns its camera.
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
        except Exception as exc:          # show it, don't crash
            self._on_event("error", f"start failed: {exc}")
        self._sync_inputs(force=True)
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(60)
        self.timer.timeout.connect(self._refresh)
        self.timer.start()

        if self._control_bar is not None:
            self._control_bar.claim_if_free()

    # ---- layout ----------------------------------------------------------

    def _build_sidebar(self) -> QtWidgets.QWidget:
        panel = QtWidgets.QWidget(); panel.setFixedWidth(320)
        col = QtWidgets.QVBoxLayout(panel)
        col.setContentsMargins(0, 0, 0, 0); col.setSpacing(12)

        header = QtWidgets.QHBoxLayout()
        title = QtWidgets.QLabel("uEye")
        title.setStyleSheet(f"color:{COLORS['accent']}; font-size:20px; font-weight:800; letter-spacing:2px;")
        header.addWidget(title)
        self.kind_label = QtWidgets.QLabel(""); self.kind_label.setObjectName("hint")
        header.addWidget(self.kind_label); header.addStretch(1)
        settings_btn = QtWidgets.QPushButton("Settings")
        settings_btn.clicked.connect(self._open_settings)
        mark_always(settings_btn)    # a viewer may LOOK; the service refuses the OK
        header.addWidget(settings_btn)
        col.addLayout(header)

        ccard, clay = _card()
        self.conn_dot = QtWidgets.QLabel("●  connecting")
        clay.addWidget(self.conn_dot)
        self.model_label = QtWidgets.QLabel(""); self.model_label.setObjectName("hint")
        self.model_label.setWordWrap(True)
        clay.addWidget(self.model_label)
        col.addWidget(ccard)

        # camera settings
        scard, slay = _card("Camera")
        form = QtWidgets.QFormLayout(); form.setSpacing(6)
        self.exp_spin = self._dspin(0.0, 10000.0, 3, "  ms", 1.0)
        self.gain_spin = QtWidgets.QSpinBox(); self.gain_spin.setRange(0, 100)
        self.fps_spin = self._dspin(0.1, 1000.0, 2, "  fps", 1.0)
        form.addRow("Exposure", self.exp_spin)
        form.addRow("Gain", self.gain_spin)
        form.addRow("Frame rate", self.fps_spin)
        slay.addLayout(form)
        row = QtWidgets.QHBoxLayout()
        self.limits_label = QtWidgets.QLabel("—"); self.limits_label.setObjectName("hint")
        self.limits_label.setWordWrap(True)
        row.addWidget(self.limits_label, 1)
        apply = QtWidgets.QPushButton("Apply"); apply.setObjectName("primary")
        apply.clicked.connect(self._apply_camera)
        row.addWidget(apply)
        slay.addLayout(row)
        col.addWidget(scard)

        # EDITED BUT NOT APPLIED (developer notes gotcha #45): a box the user
        # changed is "dirty" -- the status poll leaves it alone, it gets an
        # amber outline, and Apply (or Enter in it) sends it.
        self._dirty: set = set()
        self._syncing = False            # True while the POLL sets values
        self._watch_edits((self.exp_spin, self.gain_spin, self.fps_spin), self._apply_camera)

        # acquisition
        acard, alay = _card("Acquire")
        self.live_chk = QtWidgets.QCheckBox("Live view")
        # .clicked fires for USER clicks only, so a status update cannot echo back (gotcha #13)
        self.live_chk.clicked.connect(lambda on: self._call(self.ctrl.set_live, on))
        alay.addWidget(self.live_chk)
        row = QtWidgets.QHBoxLayout()
        self.snap_btn = QtWidgets.QPushButton("Snapshot"); self.snap_btn.setObjectName("primary")
        self.snap_btn.setMinimumHeight(34)
        self.snap_btn.clicked.connect(lambda: self._call(self.ctrl.snapshot))
        self.abort_btn = QtWidgets.QPushButton("Abort")
        self.abort_btn.clicked.connect(lambda: self._call(self.ctrl.abort))
        mark_always(self.abort_btn)  # the SAFETY verb: works for a viewer too
        row.addWidget(self.snap_btn, 1); row.addWidget(self.abort_btn)
        alay.addLayout(row)
        self.save_btn = QtWidgets.QPushButton("Save picture")
        self.save_btn.setToolTip("Save the frame shown (live or the last snapshot) as a "
                                 "lossless PNG plus a .json record")
        self.save_btn.clicked.connect(self._save)
        mark_always(self.save_btn)   # writes a file, changes nothing on the camera
        alay.addWidget(self.save_btn)
        self.sample_label = QtWidgets.QLabel("no snapshot yet"); self.sample_label.setObjectName("hint")
        self.sample_label.setWordWrap(True)
        alay.addWidget(self.sample_label)
        col.addWidget(acard)
        col.addStretch(1)
        return panel

    @staticmethod
    def _dspin(lo, hi, decimals, suffix, step):
        s = QtWidgets.QDoubleSpinBox()
        s.setDecimals(decimals); s.setRange(lo, hi); s.setSuffix(suffix); s.setSingleStep(step)
        return s

    def _build_main(self) -> QtWidgets.QWidget:
        panel = QtWidgets.QWidget()
        colw = QtWidgets.QVBoxLayout(panel)
        colw.setContentsMargins(0, 0, 0, 0); colw.setSpacing(16)

        rcard, rlay = _card("Readout")
        row = QtWidgets.QHBoxLayout(); row.setSpacing(24)
        self.big = {}
        for key, label, unit in (("mean", "MEAN", "counts"), ("max", "MAX", "counts"),
                                 ("fps", "RATE", "fps")):
            box = QtWidgets.QVBoxLayout(); box.setSpacing(0)
            cap = QtWidgets.QLabel(label); cap.setObjectName("hint")
            box.addWidget(cap)
            line = QtWidgets.QHBoxLayout(); line.setSpacing(6)
            v = QtWidgets.QLabel("—"); v.setObjectName("bigValue")
            v.setMinimumWidth(110); v.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
            u = QtWidgets.QLabel(unit); u.setObjectName("unit")
            line.addWidget(v); line.addWidget(u, 0, QtCore.Qt.AlignBottom)
            box.addLayout(line)
            self.big[key] = v
            row.addLayout(box)
        row.addStretch(1)
        rlay.addLayout(row)
        colw.addWidget(rcard)

        icard, ilay = _card("Picture")
        bar = QtWidgets.QHBoxLayout()
        bar.addWidget(QtWidgets.QLabel("Show"))
        self.show_combo = QtWidgets.QComboBox()
        self.show_combo.addItems(list(SHOW))
        self.show_combo.currentIndexChanged.connect(lambda _i: self._force_fetch())
        mark_always(self.show_combo)     # which frame THIS window shows: fine for a viewer
        bar.addWidget(self.show_combo)
        bar.addStretch(1)
        ilay.addLayout(bar)
        self.view = FrameView()
        ilay.addWidget(self.view, 1)
        colw.addWidget(icard, 1)

        lcard, llay = _card("Status log")
        self.log = QtWidgets.QPlainTextEdit(); self.log.setObjectName("log")
        self.log.setReadOnly(True); self.log.setMaximumBlockCount(500)
        self.log.setMaximumHeight(110)
        llay.addWidget(self.log)
        colw.addWidget(lcard, 0)
        return panel

    # ---- actions ---------------------------------------------------------

    def _call(self, fn, *args):
        try:
            r = fn(*args)
            if isinstance(r, dict) and r.get("ok") is False:
                self._on_event("warn", r.get("error", "refused"))
            return r
        except Exception as exc:
            self._on_event("warn", f"refused: {exc}")
            return None

    def _apply_camera(self):
        """Send only what changed. Frame rate first: it bounds the exposure."""
        s = self.ctrl.status()
        want_fps, want_exp, want_gain = (self.fps_spin.value(), self.exp_spin.value(),
                                         int(self.gain_spin.value()))
        if not (math.isfinite(s.frame_rate_set_fps)
                and math.isclose(want_fps, s.frame_rate_set_fps, rel_tol=1e-6)):
            self._call(self.ctrl.set_frame_rate, want_fps)
        if not (math.isfinite(s.exposure_set_ms)
                and math.isclose(want_exp, s.exposure_set_ms, rel_tol=1e-6, abs_tol=5e-4)):
            self._call(self.ctrl.set_exposure, want_exp)
        if want_gain != int(s.gain_set):
            self._call(self.ctrl.set_gain, want_gain)
        self._clear_dirty(self.exp_spin, self.gain_spin, self.fps_spin)

    def _save(self):
        r = self._call(self.ctrl.save_frame, "", "", _WHICH[self.show_combo.currentIndex()])
        if isinstance(r, dict) and r.get("path"):
            self._on_event("info", f"saved {r['path']}")

    def _watch_edits(self, spins, apply_fn):
        """A user change marks a box dirty; Enter in it sends its group."""
        for spin in spins:
            spin.valueChanged.connect(lambda _v, s=spin: self._mark_dirty(s))
            spin.lineEdit().returnPressed.connect(apply_fn)

    def _mark_dirty(self, spin):
        if self._syncing or spin in self._dirty:
            return                       # the poll set it, or already marked
        self._dirty.add(spin)
        spin.setStyleSheet(f"border: 1px solid {COLORS['accent']};")
        spin.setToolTip("changed here, not sent yet -- press Apply (or Enter)")

    def _clear_dirty(self, *spins):
        for spin in spins:
            if spin in self._dirty:
                self._dirty.discard(spin)
                spin.setStyleSheet("")
                spin.setToolTip("")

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
        """Boxes follow the camera (limits AND values), but never while the
        user is typing in one, and never a box changed and not yet applied."""
        s = self.ctrl.status()
        if force:
            self._clear_dirty(*list(self._dirty))

        def free(spin):
            return force or (not spin.hasFocus() and spin not in self._dirty)

        self._syncing = True             # these setValue calls are not user edits
        try:
            for spin, lo, hi in ((self.exp_spin, s.exposure_min_ms, s.exposure_max_ms),
                                 (self.fps_spin, s.frame_rate_min_fps, s.frame_rate_max_fps)):
                if math.isfinite(lo) and math.isfinite(hi) and free(spin):
                    spin.setRange(lo, hi)
            for spin, val in ((self.exp_spin, s.exposure_set_ms),
                              (self.fps_spin, s.frame_rate_set_fps)):
                if isinstance(val, (int, float)) and math.isfinite(val) and free(spin):
                    spin.setValue(val)
            if free(self.gain_spin):
                self.gain_spin.setValue(int(s.gain_set))
        finally:
            self._syncing = False
        self.live_chk.blockSignals(True)
        self.live_chk.setChecked(bool(s.live))
        self.live_chk.blockSignals(False)

    def _force_fetch(self):
        self._shown_key = None
        self._last_fetch = 0.0

    def _set_simulated(self, simulated: bool, model: str):
        if simulated == self._simulated:
            return
        self._simulated = simulated
        self.kind_label.setText("SIMULATED" if simulated else "REAL")
        self.setWindowTitle(f"uEye camera - {model or 'uEye'}"
                            + ("  (remote)" if self._remote else ""))

    def _refresh(self):
        if self._control_bar is not None:
            self._control_bar.refresh()
        s = self.ctrl.status()
        now = time.monotonic()
        self._set_simulated(bool(getattr(s, "simulated", True)), s.model)

        if s.hw_error:
            self.conn_dot.setText("●  error"); self.conn_dot.setToolTip(s.hw_error)
            self.conn_dot.setStyleSheet(f"color:{COLORS['danger']}; font-weight:700;")
        elif s.connected:
            self.conn_dot.setText("●  live" if s.live else "●  idle")
            self.conn_dot.setStyleSheet(f"color:{COLORS['ok']}; font-weight:700;")
            self.conn_dot.setToolTip("")
        else:
            self.conn_dot.setText("●  offline")
            self.conn_dot.setStyleSheet(f"color:{COLORS['danger']}; font-weight:700;")
        self.model_label.setText(
            f"{s.model}  S/N {s.serial}\n{s.width} x {s.height} px, "
            f"{'colour' if s.color else 'mono'}, pixel clock {_fmt(s.pixel_clock_MHz, '.0f')} MHz")
        self.limits_label.setText(
            f"now {_fmt(s.exposure_ms, '.3f')} ms, gain {s.gain}, {_fmt(s.frame_rate_fps, '.2f')} fps"
            + ("  (applying...)" if s.settings_pending else "")
            + f"\nexposure {_fmt(s.exposure_min_ms, '.3f')} .. {_fmt(s.exposure_max_ms, '.1f')} ms")
        self._sync_inputs()

        which = _WHICH[self.show_combo.currentIndex()]
        smp = s.sample or {}
        if which == "sample":
            levels = (smp.get("mean", math.nan), smp.get("max", math.nan))
        else:
            levels = (s.mean, s.max)
        self.big["mean"].setText(_fmt(levels[0], ".1f"))
        self.big["max"].setText(_fmt(levels[1], ".0f"))
        self.big["fps"].setText(_fmt(s.fps_measured, ".1f") if s.live else "--")
        self.view.set_levels(*levels)

        self.snap_btn.setEnabled(bool(s.connected) and not s.acquiring)
        self.abort_btn.setEnabled(bool(s.acquiring))
        if smp and smp.get("acq_id") != self._last_acq:
            self._last_acq = smp.get("acq_id")
            if smp.get("aborted"):
                self.sample_label.setText(f"#{smp.get('acq_id')}: aborted")
            elif smp.get("failed"):
                # ended after repeated grab failures; the reason is in the tooltip
                self.sample_label.setText(f"#{smp.get('acq_id')}: FAILED (no picture)")
                self.sample_label.setToolTip(str(smp.get("error", "")))
            else:
                self.sample_label.setToolTip("")
                self.sample_label.setText(
                    f"#{smp.get('acq_id')}: {_fmt(smp.get('exposure_ms'), '.3f')} ms, gain "
                    f"{smp.get('gain')}, mean {_fmt(smp.get('mean'), '.1f')}, max "
                    f"{_fmt(smp.get('max'), '.0f')}" + ("  SATURATED" if smp.get("saturated") else ""))

        key = (which, s.frames_received if which == "latest" else s.acq_id)
        if which == "sample" and s.acquiring:
            key = self._shown_key            # keep the old one until the new is latched
        if key != self._shown_key and now - self._last_fetch > 0.1:
            self._last_fetch = now
            try:
                f = self.ctrl.get_frame(which, "raw", PREVIEW_SCALE)
                img = imaging.array_from_wire(f["image"])
                cap = (f"frame {f.get('frame_id')}" + (f", snapshot #{f.get('acq_id')}"
                                                       if which == "sample" else "")
                       + f": {_fmt(f.get('exposure_ms'), '.3f')} ms, gain {f.get('gain')}")
                self.view.set_frame(to_qimage(img), cap)
                self._shown_key = key
            except Exception as exc:
                self.view.set_frame(None, str(exc))   # nothing taken yet
                self._shown_key = key

    def closeEvent(self, ev: QtGui.QCloseEvent):
        self.timer.stop()
        self.ctrl.shutdown()
        super().closeEvent(ev)


def run_app(ctrl, cfg, remote: bool = False) -> int:
    """Start the Qt app with a Camera-like object. The theme is chosen ONCE
    here, from cfg.ui.theme, BEFORE any widget is built."""
    set_theme(getattr(cfg.ui, "theme", "dark"))
    # '.' decimal point and no thousands separator whatever the Windows locale
    # (suite gotcha #18).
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
    """Run against the built-in simulator, in-process."""
    from ..config import Config
    from ..sim_system import build_sim_system
    cfg = Config()
    if theme:
        cfg.ui.theme = theme
    cam, _ = build_sim_system(cfg)
    return run_app(cam, cfg)


if __name__ == "__main__":
    raise SystemExit(main())
