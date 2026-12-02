"""Settings dialog: every config group, generated from the dataclasses.

Nothing here talks to hardware: it edits `cfg` in place and calls
`apply_config()`, so a local camera and a remote service behave
the same.

The forms are GENERATED from the dataclass fields -- one tab per group, a
checkbox for a bool, a drop-down for a fixed-choice
string (_CHOICES), a text box otherwise -- so adding a field to config.py
adds it here with no GUI edit. Numbers are text boxes parsed with float(),
because "5e-8" must work and QDoubleValidator follows the Windows locale
(suite gotcha #18).
"""

from __future__ import annotations

from dataclasses import fields as dataclass_fields

from PySide6 import QtWidgets

from ..camera import COLOR_CHOICES
from ..config import Config, _cast

_TABS = [("view", "View"), ("scan", "Scan image"), ("analysis", "Analysis"),
         ("acquisition", "Acquisition"), ("saving", "Saving"), ("sim", "Sim"),
         ("hardware", "Hardware"), ("limits", "Limits"), ("ui", "Appearance")]

_HINTS = {
    "view": "live_at_start: start the live view when the module starts. Exposure, gain "
            "and frame rate are NOT here: they live in the camera (set them on the panel).",
    "scan": "image_binning: the scan's image detector sums b x b pixels into one "
            "(1 = full 1280 x 1024 frame per point; 4 = 320 x 256).",
    "analysis": "Region (sensor pixels) the mean / max detectors look at; "
                "roi_w or roi_h = 0 means the whole frame.",
    "acquisition": "timeout_s: the least a client waits for one snapshot; long "
                   "exposures get more automatically. snapshot_retries: failed grabs "
                   "in a row after which a snapshot ends as FAILED (no picture, NaN "
                   "detectors) instead of retrying for ever.",
    "saving": "folder: where Save picture writes when no folder is given "
              "(empty = the module's pictures folder).",
    "sim": "SIMULATOR only: the pretend scene, in counts per ms of exposure at gain 0.",
    "hardware": "REAL camera only (--real), read when it connects: restart the service "
                "after a change. serial wins over camera_id (0 = first camera). "
                "color: auto, mono or rgb. pixel_clock_MHz: 0 = the driver default; "
                "lower it (e.g. 7) if every grab fails with a transfer error (178) "
                "-- typical behind a USB hub.",
    "limits": "The envelope every setpoint is clamped to, on top of the camera's own "
              "live limits.",
    "ui": "theme: dark or light. Applies the next time the GUI starts.",
}


# Settings that only take one of a FIXED set of values get a drop-down instead
# of a text box, so a typo ("Light", "s21") cannot reach the config. The lists
# come from the code that checks the value (the same tuples where the code has
# one), so they cannot drift apart. (group, field) -> allowed values, spelled
# EXACTLY as the code expects them.
_CHOICES = {
    ("ui", "theme"): ["dark", "light"],
    ("hardware", "color"): list(COLOR_CHOICES),          # camera._sanitise_config
}


def _set_combo(box, choices, value) -> None:
    """Fill `box` with `choices` and select `value`.

    A value that is NOT in the list (an old or hand-edited .ini) is added,
    marked, rather than silently replaced by the first choice on Apply. Each
    item carries the real value as its data, so the mark never reaches cfg.
    blockSignals: a programmatic change is not a user edit (gotcha #13).
    """
    value = str(value)
    box.blockSignals(True)
    box.clear()
    for c in choices:
        box.addItem(c, c)
    if value not in choices:
        box.addItem(f"{value}  (not a known value)", value)
    box.setCurrentIndex(box.findData(value))
    box.blockSignals(False)


class SettingsDialog(QtWidgets.QDialog):
    def __init__(self, ueye, cfg: Config, on_applied, parent=None):
        super().__init__(parent)
        self.ctrl = ueye
        self.cfg = cfg
        self.on_applied = on_applied
        self.setWindowTitle("Settings")
        self.setMinimumWidth(460)
        self.w = {}                      # (group, field) -> widget

        tabs = QtWidgets.QTabWidget()
        for group, title in _TABS:
            tabs.addTab(self._tab(group), title)

        bar = QtWidgets.QHBoxLayout()
        load_btn = QtWidgets.QPushButton("Load config..."); load_btn.clicked.connect(self._load_config)
        save_btn = QtWidgets.QPushButton("Save config..."); save_btn.clicked.connect(self._save_config)
        bar.addWidget(load_btn); bar.addWidget(save_btn); bar.addStretch(1)
        cancel = QtWidgets.QPushButton("Cancel"); cancel.clicked.connect(self.reject)
        apply = QtWidgets.QPushButton("Apply"); apply.setObjectName("primary")
        apply.clicked.connect(self._apply_and_close)
        bar.addWidget(cancel); bar.addWidget(apply)

        root = QtWidgets.QVBoxLayout(self)
        root.addWidget(tabs)
        self.error = QtWidgets.QLabel(""); self.error.setObjectName("hint")
        root.addWidget(self.error)
        root.addLayout(bar)

    def _tab(self, group: str):
        page = QtWidgets.QWidget()
        form = QtWidgets.QFormLayout(page)
        form.setSpacing(8); form.setContentsMargins(16, 16, 16, 16)
        obj = getattr(self.cfg, group)
        for f in dataclass_fields(obj):
            val = getattr(obj, f.name)
            if f.type in ("bool", bool):
                w = QtWidgets.QCheckBox(); w.setChecked(bool(val))
            elif (group, f.name) in _CHOICES:
                w = QtWidgets.QComboBox()
                _set_combo(w, _CHOICES[(group, f.name)], val)
            else:
                w = QtWidgets.QLineEdit(f"{val:g}" if isinstance(val, float) else str(val))
            self.w[(group, f.name)] = (w, f.type)
            form.addRow(f.name.replace("_", " "), w)
        hint = QtWidgets.QLabel(_HINTS.get(group, "")); hint.setObjectName("hint")
        hint.setWordWrap(True)
        form.addRow(hint)
        return page

    def _pull_into_cfg(self) -> bool:
        """Parse every box first, write only if ALL parse -- a half-applied
        config is worse than none."""
        parsed = {}
        for (group, name), (w, typ) in self.w.items():
            try:
                if isinstance(w, QtWidgets.QCheckBox):
                    parsed[(group, name)] = w.isChecked()
                elif isinstance(w, QtWidgets.QComboBox):
                    parsed[(group, name)] = _cast(str(w.currentData()), typ)
                else:
                    parsed[(group, name)] = _cast(w.text().strip(), typ)
            except ValueError:
                self.error.setText(f"{group} / {name}: not a valid {typ}")
                return False
        for (group, name), v in parsed.items():
            setattr(getattr(self.cfg, group), name, v)
        return True

    def _refresh_widgets_from_cfg(self):
        for (group, name), (w, _typ) in self.w.items():
            val = getattr(getattr(self.cfg, group), name)
            if isinstance(w, QtWidgets.QCheckBox):
                w.setChecked(bool(val))
            elif isinstance(w, QtWidgets.QComboBox):
                _set_combo(w, _CHOICES[(group, name)], val)
            else:
                w.setText(f"{val:g}" if isinstance(val, float) else str(val))

    def _apply_and_close(self):
        if not self._pull_into_cfg():
            return
        self.ctrl.apply_config()
        self.on_applied()
        self.accept()

    def _save_config(self):
        if not self._pull_into_cfg():
            return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save config", "ueye.ini", "Config (*.ini)")
        if path:
            self.cfg.save(path)

    def _load_config(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Load config", "", "Config (*.ini)")
        if path:
            loaded = Config.load(path)
            for group, _title in _TABS:
                d, s = getattr(self.cfg, group), getattr(loaded, group)
                for f in dataclass_fields(d):
                    setattr(d, f.name, getattr(s, f.name))
            self._refresh_widgets_from_cfg()
