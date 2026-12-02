"""Settings dialog: edit every tunable, plus load/save config.

Like clMag's Settings pane, nothing here talks to hardware directly -- it edits
the shared `cfg` object in place and then calls `modulator.apply_config()` so the
running modulator (local or remote) picks the changes up. Values are grouped:

  Limits      -- what the service accepts (a setpoint outside is refused)
  Hardware    -- the COM port and the timing of the serial exchanges
  Simulator   -- the state the simulated controller starts in
  Appearance  -- light / dark

From another PC, Limits and Hardware can only be looked at: the service
refuses a change to them unless it comes from its own PC (security, 2026-11-26).
"""

from __future__ import annotations

from dataclasses import fields as dataclass_fields

from PySide6 import QtWidgets

from ..config import Config
from .theme import COLORS


# ---- little widget builders ------------------------------------------------

def _dspin(value, lo, hi, dec, step, suffix=""):
    w = QtWidgets.QDoubleSpinBox()
    w.setRange(lo, hi); w.setDecimals(dec); w.setSingleStep(step)
    w.setValue(value)
    if suffix:
        w.setSuffix("  " + suffix)
    return w


def _ispin(value, lo, hi, suffix=""):
    w = QtWidgets.QSpinBox()
    w.setRange(lo, hi); w.setValue(int(value))
    if suffix:
        w.setSuffix("  " + suffix)
    return w


def _hint(text):
    lbl = QtWidgets.QLabel(text)
    lbl.setObjectName("hint"); lbl.setWordWrap(True)
    return lbl


def _copy_config_into(dst: Config, src: Config) -> None:
    """Copy every field from src into dst's existing sub-objects IN PLACE, so
    shared references stay valid."""
    for group in ("sim", "limits", "hardware", "follow", "ui"):
        d, s = getattr(dst, group), getattr(src, group)
        for f in dataclass_fields(d):
            setattr(d, f.name, getattr(s, f.name))


class SettingsDialog(QtWidgets.QDialog):
    def __init__(self, modulator, cfg: Config, on_applied, parent=None):
        super().__init__(parent)
        self.ctrl = modulator
        self.cfg = cfg
        self.on_applied = on_applied
        self.setWindowTitle("Settings")
        self.setMinimumWidth(460)

        self.w = {}   # (group, field) -> widget

        tabs = QtWidgets.QTabWidget()
        tabs.addTab(self._limits_tab(), "Limits")
        tabs.addTab(self._hardware_tab(), "Hardware")
        tabs.addTab(self._follow_tab(), "Follow laser")
        tabs.addTab(self._sim_tab(), "Simulator")
        tabs.addTab(self._appearance_tab(), "Appearance")

        bar = QtWidgets.QHBoxLayout()
        load_btn = QtWidgets.QPushButton("Load config…"); load_btn.clicked.connect(self._load_config)
        save_btn = QtWidgets.QPushButton("Save config…"); save_btn.clicked.connect(self._save_config)
        bar.addWidget(load_btn); bar.addWidget(save_btn); bar.addStretch(1)
        cancel = QtWidgets.QPushButton("Cancel"); cancel.clicked.connect(self.reject)
        apply = QtWidgets.QPushButton("Apply"); apply.setObjectName("primary")
        apply.clicked.connect(self._apply_and_close)
        bar.addWidget(cancel); bar.addWidget(apply)

        root = QtWidgets.QVBoxLayout(self)
        root.addWidget(tabs)
        root.addLayout(bar)

    # ---- tabs ------------------------------------------------------------

    def _form_widget(self):
        page = QtWidgets.QWidget()
        form = QtWidgets.QFormLayout(page)
        form.setSpacing(8); form.setContentsMargins(16, 16, 16, 16)
        return page, form

    def _add(self, form, group, field, label, widget):
        self.w[(group, field)] = widget
        form.addRow(label, widget)

    def _limits_tab(self):
        page, form = self._form_widget()
        lim = self.cfg.limits
        self._add(form, "limits", "wavelength_min_nm", "Wavelength min",
                  _dspin(lim.wavelength_min_nm, 0, 19999.9, 1, 1.0, "nm"))
        self._add(form, "limits", "wavelength_max_nm", "Wavelength max",
                  _dspin(lim.wavelength_max_nm, 0, 19999.9, 1, 1.0, "nm"))
        self._add(form, "limits", "retardation_min_waves", "Retardation min",
                  _dspin(lim.retardation_min_waves, 0, 1, 3, 0.01, "waves"))
        self._add(form, "limits", "retardation_max_waves", "Retardation max",
                  _dspin(lim.retardation_max_waves, 0, 1, 3, 0.01, "waves"))
        form.addRow(_hint("A setpoint outside these is REFUSED (not clamped). Narrow the "
                          "wavelength range to what your optical head covers."))
        return page

    def _hardware_tab(self):
        page, form = self._form_widget()
        hw = self.cfg.hardware
        self._add(form, "hardware", "port", "Serial port", QtWidgets.QLineEdit(hw.port))
        self._add(form, "hardware", "timeout_s", "Reply timeout",
                  _dspin(hw.timeout_s, 0.1, 10.0, 2, 0.1, "s"))
        self._add(form, "hardware", "poll_s", "Read-back every",
                  _dspin(hw.poll_s, 0.2, 60.0, 1, 0.5, "s"))
        self._add(form, "hardware", "settle_s", "Settle after a set",
                  _dspin(hw.settle_s, 0.0, 10.0, 2, 0.1, "s"))
        self._add(form, "hardware", "set_attempts", "Tries per set",
                  _ispin(hw.set_attempts, 1, 10))
        form.addRow(_hint("RS-232 at 2400 baud, 8N1, no handshake (fixed in the PEM-100). "
                          "The port is used by the real backend; a change takes effect "
                          "at the next start of the service."))
        return page

    def _follow_tab(self):
        page, form = self._form_widget()
        f = self.cfg.follow
        cb = QtWidgets.QCheckBox("set this PEM to the laser's wavelength")
        cb.setChecked(bool(f.enabled))
        self._add(form, "follow", "enabled", "Follow", cb)
        self._add(form, "follow", "source", "Source", QtWidgets.QLineEdit(f.source))
        self._add(form, "follow", "formula", "Formula (x = source)",
                  QtWidgets.QLineEdit(f.formula))
        self._add(form, "follow", "endpoint", "Source address", QtWidgets.QLineEdit(f.endpoint))
        self._add(form, "follow", "tolerance_nm", "Follow changes over",
                  _dspin(f.tolerance_nm, 0.0, 10.0, 2, 0.05, "nm"))
        self._add(form, "follow", "stale_s", "Source silent after",
                  _dspin(f.stale_s, 0.5, 60.0, 1, 0.5, "s"))
        form.addRow(_hint("Source = <module>.<status key>[.<line index>]: "
                          "superk.wavelength_nm.0 is the SuperK's line 1. The PEM sets its "
                          "wavelength to formula(x) after every change (there and settled ~1-1.5 s later). Source "
                          "address empty = where Mission Control says the module runs "
                          "(else host:cmd_port:pub_port). In a scan, put the laser and the "
                          "PEM wavelengths on one zip axis so the scan waits for the PEM too."))
        return page

    def _sim_tab(self):
        page, form = self._form_widget()
        s = self.cfg.sim
        self._add(form, "sim", "wavelength_nm", "Start wavelength",
                  _dspin(s.wavelength_nm, 0, 19999.9, 1, 1.0, "nm"))
        self._add(form, "sim", "retardation_waves", "Start retardation",
                  _dspin(s.retardation_waves, 0, 1, 3, 0.01, "waves"))
        cb = QtWidgets.QCheckBox("inhibited"); cb.setChecked(bool(s.inhibited))
        self._add(form, "sim", "inhibited", "Start state", cb)
        self._add(form, "sim", "delay_s", "Exchange time",
                  _dspin(s.delay_s, 0.0, 1.0, 3, 0.01, "s"))
        form.addRow(_hint("The simulated controller only: the state it is in when the "
                          "service starts (it is adopted, like a real one)."))
        return page

    def _appearance_tab(self):
        page, form = self._form_widget()
        combo = QtWidgets.QComboBox()
        combo.addItems(["dark", "light"])
        combo.setCurrentText(getattr(self.cfg.ui, "theme", "dark"))
        self._add(form, "ui", "theme", "Theme", combo)
        form.addRow(_hint("Light or dark colour scheme. This is a start-up setting — it takes "
                          "effect the next time you launch the GUI, not immediately."))
        return page

    # ---- read widgets back into cfg -------------------------------------

    def _pull_into_cfg(self):
        for (group, field), widget in self.w.items():
            target = getattr(self.cfg, group)
            if isinstance(widget, QtWidgets.QCheckBox):
                setattr(target, field, bool(widget.isChecked()))
            elif isinstance(widget, QtWidgets.QLineEdit):
                setattr(target, field, widget.text().strip())
            elif isinstance(widget, QtWidgets.QComboBox):
                setattr(target, field, widget.currentText())
            elif isinstance(widget, QtWidgets.QSpinBox):
                setattr(target, field, int(widget.value()))
            else:  # QDoubleSpinBox
                setattr(target, field, float(widget.value()))

    def _refresh_widgets_from_cfg(self):
        for (group, field), widget in self.w.items():
            val = getattr(getattr(self.cfg, group), field)
            if isinstance(widget, QtWidgets.QCheckBox):
                widget.setChecked(bool(val))
            elif isinstance(widget, QtWidgets.QLineEdit):
                widget.setText(str(val))
            elif isinstance(widget, QtWidgets.QComboBox):
                widget.setCurrentText(str(val))
            elif isinstance(widget, (QtWidgets.QSpinBox, QtWidgets.QDoubleSpinBox)):
                widget.setValue(val)

    # ---- actions ---------------------------------------------------------

    def _apply_and_close(self):
        self._pull_into_cfg()
        self.ctrl.apply_config()
        self.on_applied()
        self.accept()

    def _save_config(self):
        self._pull_into_cfg()
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save config", "pem100.ini", "Config (*.ini)")
        if path:
            self.cfg.save(path)

    def _load_config(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Load config", "", "Config (*.ini)")
        if path:
            loaded = Config.load(path)
            _copy_config_into(self.cfg, loaded)
            self._refresh_widgets_from_cfg()
            self.ctrl.apply_config()
