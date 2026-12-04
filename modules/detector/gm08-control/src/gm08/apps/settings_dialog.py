"""Settings dialog: every config group, generated from the dataclasses.

Nothing here talks to hardware: it edits `cfg` in place and calls
`meter.apply_config()`, so a local meter and a remote service behave the same.

The forms are GENERATED from the dataclass fields -- one tab per group, a
checkbox for a bool, a drop-down for a fixed-choice
string (_CHOICES), a text box otherwise -- so adding a field to config.py
adds it here with no GUI edit. Numbers are text boxes parsed with float(),
because "3.5e-3" must work and QDoubleValidator follows the Windows locale
(suite gotcha #18).

One hand-made piece: the Calibration tab's "Acquire offset now" button. It
asks the meter (or the service) to average readings with the probe in zero
field and store them as the zero offset of the meter's current range; when
that is done, the offset boxes are refilled from the service, so a later
Apply sends the new offset and not the one the dialog opened with.
"""

from __future__ import annotations

import math
import time
from dataclasses import fields as dataclass_fields

from PySide6 import QtCore, QtWidgets

from ..config import Config, _cast

# No "Meter" tab: units and mode are set on the GM08's keys and only READ
# here; the range has its selector on the front panel (it is the meter's state).
_TABS = [("acquisition", "Acquisition"), ("calibration", "Calibration"),
         ("limits", "Limits"),
         ("hardware", "Hardware"), ("ui", "Appearance")]

_HINTS = {
    "acquisition": "An acquisition (what a scan reads) waits settle_s after the "
                   "trigger, then averages this many readings (~0.27 s each on "
                   "the real meter). timeout_s is the extra margin a client "
                   "waits before calling it failed.",
    "calibration": "field = (meter reading - offset of its range) x field_factor, "
                   "for every field this module reports (live, scan samples, the "
                   "plot, the field-source key).\n"
                   "field_factor: for a probe that sits off the magnet's centre: "
                   "measure at the sample position and at the probe's position with "
                   "the same current, factor = sample / probe. 1 = the probe's own "
                   "reading.\n"
                   "offset range N: the meter's reading at zero field on range N. "
                   "Probe in the zero-field chamber, range set on the front panel, "
                   "then Acquire offset now; repeat for each range you use. DC "
                   "readings only. Saved across restarts; the meter's display is "
                   "not changed.",
    "limits": "The envelope the acquisition settings and the field factor are "
              "clamped to; an offset beyond +-offset_max_mT is refused.",
    "hardware": "Used by the real USB backend only. vid / pid: the meter's USB "
                "ids (decimal here: 1240 = 0x04D8, 2 = 0x0002). product_match: "
                "text the USB product name must contain. poll_hz: live readings "
                "per second (the meter manages ~3). sync_s: how often mode and "
                "probe are re-read. Takes effect on the next start.",
    "ui": "theme: dark or light. Applies the next time the GUI starts.",
}


# Labels nicer than the field name with "_" -> " ".
_LABELS = {("calibration", f"offset_range{r}_mT"): f"offset range {r} (mT)"
           for r in range(4)}

# Settings that only take one of a FIXED set of values get a drop-down instead
# of a text box, so a typo ("Light") cannot reach the config.
_CHOICES = {
    ("ui", "theme"): ["dark", "light"],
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
    def __init__(self, meter, cfg: Config, on_applied, parent=None):
        super().__init__(parent)
        self.ctrl = meter
        self.cfg = cfg
        self.on_applied = on_applied
        self.setWindowTitle("Settings")
        self.setMinimumWidth(460)
        self.w = {}                      # (group, field) -> widget
        self._hints = []                 # the wrapped hint labels (see showEvent)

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
            form.addRow(_LABELS.get((group, f.name), f.name.replace("_", " ")), w)
        if group == "calibration":
            form.addRow(self._offset_row())
        hint = QtWidgets.QLabel(_HINTS.get(group, "")); hint.setObjectName("hint")
        hint.setWordWrap(True)
        self._hints.append(hint)
        form.addRow(hint)
        return page

    def showEvent(self, event):
        """A wrapped label's height depends on its width, and QTabWidget's
        size hint never asks: a long hint was cut off at the bottom of its
        tab. Once the stylesheet font is in place and the widths are known,
        reserve the height each hint needs, then let the dialog grow."""
        super().showEvent(event)
        for hint in self._hints:
            hint.ensurePolished()
            width = max(hint.width(), self.minimumWidth() - 60)
            hint.setMinimumHeight(hint.heightForWidth(width))
        self.adjustSize()

    # ---- "Acquire offset now" ----------------------------------------------

    def _offset_row(self):
        box = QtWidgets.QWidget()
        lay = QtWidgets.QHBoxLayout(box); lay.setContentsMargins(0, 4, 0, 4)
        self.offset_btn = QtWidgets.QPushButton("Acquire offset now")
        self.offset_btn.setToolTip(
            "PROBE IN ZERO FIELD first. Averages offset_readings readings on the "
            "meter's current range and stores the mean as that range's zero offset "
            "(at once, no Apply needed). Nothing is sent to the meter.")
        self.offset_btn.clicked.connect(self._acquire_offset)
        self.offset_status = QtWidgets.QLabel(""); self.offset_status.setObjectName("hint")
        self.offset_status.setWordWrap(True)
        lay.addWidget(self.offset_btn); lay.addWidget(self.offset_status, 1)
        self._offset_timer = QtCore.QTimer(self)
        self._offset_timer.timeout.connect(self._poll_offset)
        return box

    def _acquire_offset(self):
        st = self.ctrl.status()
        self._offset_before = list(getattr(st, "offsets_mT", []) or [])
        self._offset_range = getattr(st, "range", -1)
        try:
            n = self.ctrl.acquire_offset()
        except Exception as exc:        # not connected, AC mode, no control ...
            self.offset_status.setText(f"refused: {exc}")
            return
        self.offset_btn.setEnabled(False)
        self.offset_status.setText(f"averaging {n} readings on range "
                                   f"{self._offset_range} ...")
        self._offset_seen_busy = False
        self._offset_t0 = time.monotonic()
        self._offset_timer.start(200)

    def _poll_offset(self):
        s = self.ctrl.status()
        if getattr(s, "offset_busy", False):
            self._offset_seen_busy = True
            self.offset_status.setText(
                f"averaging on range {s.range} ... "
                f"{100 * float(getattr(s, 'offset_progress', 0.0)):.0f} %")
            return
        # over the network the first status frames can still be from BEFORE
        # the command: wait until "busy" was seen, or long enough that it
        # cannot have been missed
        if not self._offset_seen_busy and time.monotonic() - self._offset_t0 < 1.5:
            return
        self._offset_timer.stop()
        self.offset_btn.setEnabled(True)
        offs = list(getattr(s, "offsets_mT", []) or [])
        # the service now holds the new offset: put it into cfg and its box,
        # so Apply / Save config carry it (other boxes keep what was typed)
        for r, v in enumerate(offs):
            if not math.isfinite(v):
                continue
            setattr(self.cfg.calibration, f"offset_range{r}_mT", float(v))
            entry = self.w.get(("calibration", f"offset_range{r}_mT"))
            if entry is not None:
                entry[0].setText(f"{float(v):g}")
        changed = [r for r, v in enumerate(offs)
                   if r >= len(self._offset_before) or v != self._offset_before[r]]
        if changed:
            r = changed[0]
            self.offset_status.setText(f"range {r}: offset {offs[r]:.6g} mT stored")
        else:
            self.offset_status.setText("offset NOT taken -- the event log says why")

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
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save config", "gm08.ini", "Config (*.ini)")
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
