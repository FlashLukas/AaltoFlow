"""Settings dialog: edit every tunable of this software, plus load/save config.

Nothing here talks to hardware directly -- it edits the shared `cfg` object in
place and then calls `apply_config()` so the running brain (local or remote)
picks the changes up. Applying NEVER changes a setpoint, an output or anything
stored in the 331 (those are the loop tabs' job). Values are grouped:

  Temperature -- what counts as "reached", and the pessimistic rate a scan's
                 timeout is derived from
  Limits      -- the safety envelope every setpoint / range / rate is clamped to
                 (only from the instrument's own PC when remote)
  Hardware    -- VISA address, polling and stop behaviour (real backend)
  Simulator   -- the simulated cryostat (bath, thermal link)
"""

from __future__ import annotations

from dataclasses import fields as dataclass_fields

from PySide6 import QtWidgets

from ..config import HEATER_RANGES, MOUT_RANGE, RAMP_RATE_RANGE_K_PER_MIN, Config

#: every config group this dialog edits (gotcha #4: a new group goes here too)
_GROUPS = ("temperature", "limits", "hardware", "sim", "ui")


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
    for group in _GROUPS:
        d, s = getattr(dst, group), getattr(src, group)
        for f in dataclass_fields(d):
            setattr(d, f.name, getattr(s, f.name))


class SettingsDialog(QtWidgets.QDialog):
    def __init__(self, ctrl, cfg: Config, on_applied, parent=None):
        super().__init__(parent)
        self.ctrl = ctrl
        self.cfg = cfg
        self.on_applied = on_applied
        self.setWindowTitle("Settings")
        self.setMinimumWidth(480)

        self.w = {}   # (group, field) -> widget

        tabs = QtWidgets.QTabWidget()
        tabs.addTab(self._temperature_tab(), "Temperature")
        tabs.addTab(self._limits_tab(), "Limits")
        tabs.addTab(self._hardware_tab(), "Hardware")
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

    @staticmethod
    def _combo(options, value):
        w = QtWidgets.QComboBox()
        w.addItems(list(options))
        w.setCurrentText(str(value))
        return w

    def _temperature_tab(self):
        page, form = self._form_widget()
        t = self.cfg.temperature
        self._add(form, "temperature", "tolerance_K", "Reached within",
                  _dspin(t.tolerance_K, 0.0, 50.0, 3, 0.01, "K"))
        self._add(form, "temperature", "stable_time_s", "Held for",
                  _dspin(t.stable_time_s, 0.0, 3600.0, 1, 1.0, "s"))
        self._add(form, "temperature", "slowest_rate_K_per_min", "Slowest rate",
                  _dspin(t.slowest_rate_K_per_min, 0.01, 100.0, 2, 0.5, "K/min"))
        form.addRow(_hint("REACHED (per loop) = the loop's output on, its control input "
                          "reading a valid temperature within the tolerance of the setpoint "
                          "continuously for the hold time, and no ramp running. This is the "
                          "flag a scan waits on. The slowest rate only sets how long a scan "
                          "may wait for one point: cooling towards the bath is slow."))
        self._add(form, "temperature", "slope_window_s", "Slope window",
                  _dspin(t.slope_window_s, 1.0, 600.0, 0, 5.0, "s"))
        form.addRow(_hint("SLOPE = the measured K/min shown next to each temperature: a "
                          "straight-line fit through the readings of the last window. "
                          "Longer is smoother but follows a change of pace later."))
        return page

    def _limits_tab(self):
        page, form = self._form_widget()
        lim = self.cfg.limits
        self._add(form, "limits", "setpoint_min_K", "Setpoint min",
                  _dspin(lim.setpoint_min_K, 0.0, 1500.0, 3, 1.0, "K"))
        self._add(form, "limits", "setpoint_max_K", "Setpoint max",
                  _dspin(lim.setpoint_max_K, 0.0, 1500.0, 3, 1.0, "K"))
        self._add(form, "limits", "max_heater_range", "Highest heater range",
                  self._combo(HEATER_RANGES, lim.max_heater_range))
        lo, hi = RAMP_RATE_RANGE_K_PER_MIN
        self._add(form, "limits", "ramp_rate_min_K_per_min", "Ramp rate min",
                  _dspin(lim.ramp_rate_min_K_per_min, lo, hi, 1, 0.1, "K/min"))
        self._add(form, "limits", "ramp_rate_max_K_per_min", "Ramp rate max",
                  _dspin(lim.ramp_rate_max_K_per_min, lo, hi, 1, 1.0, "K/min"))
        self._add(form, "limits", "manual_output_max_pct", "Manual output max",
                  _dspin(lim.manual_output_max_pct, *MOUT_RANGE, 1, 5.0, "%"))
        self._add(form, "limits", "trip_temperature_K", "Over-temperature trip",
                  _dspin(lim.trip_temperature_K, 0.0, 1500.0, 1, 5.0, "K"))
        form.addRow(_hint("Every setpoint (both loops, sweeps too) is clamped to min..max; "
                          "the heater range is capped at the highest range. Above the "
                          "over-temperature trip (on a loop's control input) the heater and "
                          "loop 2 are switched OFF in every mode, open loop too; keep it a "
                          "few K above the setpoint max (0 = no trip). Over the network "
                          "these limits can only be changed from the instrument's own PC."))
        return page

    def _hardware_tab(self):
        page, form = self._form_widget()
        hw = self.cfg.hardware
        self._add(form, "hardware", "resource", "VISA address",
                  QtWidgets.QLineEdit(hw.resource))
        self._add(form, "hardware", "baud", "Baud (RS-232)", self._combo(
            ["9600", "1200", "300"], hw.baud))
        self._add(form, "hardware", "timeout_ms", "Reply timeout",
                  _ispin(hw.timeout_ms, 100, 20000, "ms"))
        self._add(form, "hardware", "command_gap_s", "Gap between commands",
                  _dspin(hw.command_gap_s, 0.0, 1.0, 3, 0.01, "s"))
        self._add(form, "hardware", "poll_s", "Poll interval",
                  _dspin(hw.poll_s, 0.05, 10.0, 2, 0.1, "s"))
        self._add(form, "hardware", "settings_poll_s", "Re-read stored settings",
                  _dspin(hw.settings_poll_s, 0.5, 600.0, 1, 1.0, "s"))
        self._add(form, "hardware", "ramp_poll_s", "Poll during a sweep",
                  _dspin(hw.ramp_poll_s, 0.02, 5.0, 2, 0.05, "s"))
        off = QtWidgets.QCheckBox("Switch the heater OFF when the service stops")
        off.setChecked(bool(hw.heater_off_on_shutdown))
        self._add(form, "hardware", "heater_off_on_shutdown", "At stop", off)
        form.addRow(_hint("The address is used by the real backend (--real) when the service "
                          "STARTS: GPIB0::12::INSTR or ASRL5::INSTR (COM5; 7 data bits, odd "
                          "parity fixed). Starting only READS the 331. By default stopping the "
                          "service leaves it regulating as it was."))
        return page

    def _sim_tab(self):
        page, form = self._form_widget()
        sm = self.cfg.sim
        self._add(form, "sim", "bath_K", "Bath temperature",
                  _dspin(sm.bath_K, 0.3, 300.0, 2, 1.0, "K"))
        self._add(form, "sim", "link_W_per_K", "Link to the bath",
                  _dspin(sm.link_W_per_K, 0.001, 10.0, 3, 0.01, "W/K"))
        self._add(form, "sim", "start_K", "Start temperature",
                  _dspin(sm.start_K, 0.3, 500.0, 2, 1.0, "K"))
        form.addRow(_hint("The simulated cryostat (no effect on a real 331). Applies when "
                          "the simulator is next started: 4.2 K = liquid helium, 77 K = "
                          "liquid nitrogen."))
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
            old = getattr(target, field)
            if isinstance(widget, QtWidgets.QCheckBox):
                setattr(target, field, bool(widget.isChecked()))
            elif isinstance(widget, QtWidgets.QLineEdit):
                setattr(target, field, widget.text().strip())
            elif isinstance(widget, QtWidgets.QComboBox):
                text = widget.currentText()
                setattr(target, field, int(text) if isinstance(old, int) else text)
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
        try:
            self.ctrl.apply_config()
        except Exception as exc:
            # e.g. ControlRefused: this window is a VIEWER (another PC has
            # control) -- say so and keep the dialog open, do not crash
            QtWidgets.QMessageBox.warning(self, "Settings not applied", str(exc))
            return
        self.on_applied()
        self.accept()

    def _save_config(self):
        self._pull_into_cfg()
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save config", "ls331.ini", "Config (*.ini)")
        if path:
            self.cfg.save(path)

    def _load_config(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Load config", "", "Config (*.ini)")
        if path:
            loaded = Config.load(path)
            _copy_config_into(self.cfg, loaded)
            self._refresh_widgets_from_cfg()
            self.ctrl.apply_config()
