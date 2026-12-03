"""The Zones dialog: see and edit the 331's own ZONE TABLE, one tab per loop.

What a zone table is (README "Zones"): in control mode "zone" the 331 picks
P, I, D, the manual output and -- loop 1 -- the heater range by itself, from
the zone the SETPOINT falls in, every time the setpoint changes. Zone 1 runs
from 0 K up to its top, zone 2 from there to its own top, and so on; a top of
0 marks an unused zone and ends the table. The table is stored IN the 331, so
it keeps working with this software closed.

What this dialog does: it shows the table as the 331 holds it (the brain's
copy, read at connect, on "Read from 331" and after every write) and lets you
edit it. "Write to 331" sends the whole edited table through the brain, which
checks EVERY row against the limits before writing ANY (a range above
limits.max_heater_range, a top above the setpoint limit, tops that do not rise
are refused, nothing is clamped) and then reads the table back -- so after a
write the boxes show what the 331 really holds. Nothing here is sent while
you type.

The row of the zone the present setpoint falls in is highlighted. The table
does nothing unless the loop's mode is "zone": the line above the table says
which mode the loop is in and has a button to switch it.

Works on a local brain and on a remote client alike (same method names:
get_zones, read_zones, set_zones, set_mode, status).
"""

from __future__ import annotations

import math
import time

from PySide6 import QtCore, QtWidgets

from ..backends.base import ZONE_COUNT
from ..config import D_RANGE, HEATER_RANGES, I_RANGE, MOUT_RANGE, P_RANGE, Config
from .theme import COLORS

#: the columns, with the tooltip each header (and each box in it) carries
COLUMNS = (
    ("Top (K)", "The upper edge of the zone, in kelvin. The zone runs from the top of "
                "the zone above it in this table (0 K for zone 1) up to and including "
                "this value. Tops must rise from zone 1 down the table; a top of 0 means "
                "the zone is unused, and the 331 ignores every zone after it."),
    ("P", "Proportional gain used while the setpoint is in this zone (0.1 .. 1000, as "
          "the loop's own P)."),
    ("I", "Integral (reset) gain used in this zone, 0.1 .. 1000 repeats per minute."),
    ("D", "Derivative (rate) term used in this zone, 0 .. 200 percent."),
    ("Manual out (%)", "Manual output (MOUT) used in this zone, in percent of full "
                       "output: added to the PID output in closed-loop control."),
    ("Heater range", "Loop 1 heater range used in this zone: off / low (0.5 W) / medium "
                     "(5 W) / high (50 W) for the 50 ohm heater. This is what makes the "
                     "331 switch the range by itself as the setpoint moves. Ranges above "
                     "limits.max_heater_range cannot be chosen. Loop 2 (the analog "
                     "output) has no ranges."),
)

#: what the mode word reads as on screen (the loop tab uses the same words)
_MODE_LABELS = {"manual_pid": "Manual PID", "zone": "Zone", "open_loop": "Open loop",
                "autotune_pid": "AutoTune PID", "autotune_pi": "AutoTune PI",
                "autotune_p": "AutoTune P"}


def _dspin(lo, hi, dec, step, tip):
    w = QtWidgets.QDoubleSpinBox()
    w.setRange(lo, hi); w.setDecimals(dec); w.setSingleStep(step)
    w.setToolTip(tip)
    # no buttons: ten rows of six spin boxes with arrows are unreadable, and
    # the wheel must not change a value while the table is being scrolled
    w.setButtonSymbols(QtWidgets.QAbstractSpinBox.NoButtons)
    w.setFocusPolicy(QtCore.Qt.StrongFocus)
    return w


class ZoneTable(QtWidgets.QWidget):
    """One loop's table: the mode line, ten rows, Read / Write, a status line."""

    def __init__(self, ctrl, cfg: Config, n: int, log=None):
        super().__init__()
        self.ctrl, self.cfg, self.n = ctrl, cfg, n
        self._log = log or (lambda level, msg: None)
        self.dirty = False           # edited here and not written yet
        self.rev = None              # zones_rev of the table shown
        self.active = 0              # the highlighted zone (0 = none)
        self.used = 0

        col = QtWidgets.QVBoxLayout(self)
        col.setContentsMargins(12, 12, 12, 12); col.setSpacing(10)

        # ---- the mode: the table only acts in zone mode ----------------------
        mrow = QtWidgets.QHBoxLayout()
        self.mode_label = QtWidgets.QLabel("mode --")
        self.mode_label.setWordWrap(True)
        mrow.addWidget(self.mode_label, 1)
        self.zone_btn = QtWidgets.QPushButton(f"Switch loop {n} to Zone mode")
        self.zone_btn.setToolTip(f"CMODE {n},2: from now on the 331 takes the loop's gains"
                                 + (", manual output and heater range" if n == 1 else
                                    " and manual output")
                                 + " from this table at every setpoint change. Refused if "
                                   "the present setpoint's zone would put the heater above "
                                   "the limit. Back to Manual PID: the Mode box on the loop "
                                   "tab.")
        self.zone_btn.clicked.connect(self._to_zone_mode)
        mrow.addWidget(self.zone_btn)
        col.addLayout(mrow)

        # ---- the table -----------------------------------------------------------
        self.table = QtWidgets.QTableWidget(ZONE_COUNT, len(COLUMNS))
        for c, (title, tip) in enumerate(COLUMNS):
            item = QtWidgets.QTableWidgetItem(title)
            item.setToolTip(tip)
            self.table.setHorizontalHeaderItem(c, item)
        self.table.setVerticalHeaderLabels([f"Zone {k}" for k in range(1, ZONE_COUNT + 1)])
        self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection)
        self.table.setStyleSheet(
            f"QTableWidget {{ background:{COLORS['panel']}; gridline-color:{COLORS['border']};"
            f" border:1px solid {COLORS['border']}; border-radius:8px; }}"
            f"QHeaderView::section {{ background:{COLORS['panel_hi']}; color:{COLORS['muted']};"
            f" border:none; padding:4px 6px; font-weight:600; }}"
            # the boxes inside the cells: flat, the grid draws the frame
            "QTableWidget QDoubleSpinBox, QTableWidget QComboBox {"
            " border:none; border-radius:0; padding:2px 6px; }")
        mo_hi = min(MOUT_RANGE[1], float(cfg.limits.manual_output_max_pct))
        _, sp_hi = ctrl.setpoint_limits()
        self.rows = []
        for r in range(ZONE_COUNT):
            top = _dspin(0.0, max(sp_hi, 0.0), 3, 1.0, COLUMNS[0][1])
            p = _dspin(*P_RANGE, 1, 1.0, COLUMNS[1][1])
            i = _dspin(*I_RANGE, 1, 1.0, COLUMNS[2][1])
            d = _dspin(*D_RANGE, 0, 1.0, COLUMNS[3][1])
            mo = _dspin(MOUT_RANGE[0], mo_hi, 2, 1.0, COLUMNS[4][1])
            rng = QtWidgets.QComboBox()
            rng.addItems([h.capitalize() for h in HEATER_RANGES])
            rng.setToolTip(COLUMNS[5][1])
            if n == 1:
                cap = _cap_index(cfg)
                model = rng.model()
                for j in range(cap + 1, len(HEATER_RANGES)):
                    # above limits.max_heater_range: shown, not choosable
                    model.item(j).setEnabled(False)
            else:
                rng.clear(); rng.addItem("n/a"); rng.setEnabled(False)
            widgets = (top, p, i, d, mo, rng)
            for c, w in enumerate(widgets):
                self.table.setCellWidget(r, c, w)
                if isinstance(w, QtWidgets.QDoubleSpinBox):
                    w.valueChanged.connect(self._edited)
                else:
                    w.activated.connect(self._edited)
            self.rows.append(widgets)
        col.addWidget(self.table, 1)

        # ---- read / write ----------------------------------------------------------
        brow = QtWidgets.QHBoxLayout()
        self.info = QtWidgets.QLabel("--")
        self.info.setWordWrap(True)
        self.info.setStyleSheet(f"color:{COLORS['muted']}; font-size:11px;")
        brow.addWidget(self.info, 1)
        self.read_btn = QtWidgets.QPushButton("Read from 331")
        self.read_btn.setToolTip("Ask the 331 for its table again (10 queries) and show it. "
                                 "Throws away edits not yet written.")
        self.read_btn.clicked.connect(self.read_from_331)
        self.write_btn = QtWidgets.QPushButton("Write to 331")
        self.write_btn.setObjectName("primary")
        self.write_btn.setToolTip("Check every row against the limits, write the rows that "
                                  "differ from the 331's, then read the table back. Nothing "
                                  "is written if any row is refused.")
        self.write_btn.clicked.connect(self.write_to_331)
        brow.addWidget(self.read_btn); brow.addWidget(self.write_btn)
        col.addLayout(brow)
        self.error = QtWidgets.QLabel("")
        self.error.setWordWrap(True)
        self.error.setStyleSheet(f"color:{COLORS['danger']}; font-weight:700;")
        col.addWidget(self.error)
        self._read_at = None

    # ---- show a table ----------------------------------------------------------------

    def load(self, reply: dict) -> None:
        """Put a get_zones / read_zones / set_zones reply into the boxes."""
        zones = reply.get("zones") or []
        for r, widgets in enumerate(self.rows):
            for w in widgets:
                w.blockSignals(True)
            if r < len(zones):
                z = zones[r]
                for w, key in zip(widgets[:5], ("top_K", "p", "i", "d", "mout_pct")):
                    v = z.get(key)
                    if isinstance(v, (int, float)) and math.isfinite(v):
                        w.setValue(float(v))
                if self.n == 1:
                    name = str(z.get("range", "off")).lower()
                    widgets[5].setCurrentIndex(HEATER_RANGES.index(name)
                                               if name in HEATER_RANGES else 0)
            for w in widgets:
                w.blockSignals(False)
        self.rev = reply.get("zones_rev")
        self.used = int(reply.get("used") or 0)
        self._read_at = reply.get("read_at")
        self.dirty = False
        self._paint_rows()
        if not zones:
            self.error.setText("The zone table has not been read from the 331 yet: "
                               "press Read from 331.")

    def rows_for_write(self) -> list:
        """The ten rows as set_zones takes them."""
        out = []
        for k, (top, p, i, d, mo, rng) in enumerate(self.rows, start=1):
            row = {"zone": k, "top_K": top.value(), "p": p.value(), "i": i.value(),
                   "d": d.value(), "mout_pct": mo.value()}
            if self.n == 1:
                row["range"] = HEATER_RANGES[rng.currentIndex()]
            out.append(row)
        return out

    # ---- actions ----------------------------------------------------------------------

    def read_from_331(self) -> None:
        self._do(lambda: self.ctrl.read_zones(self.n), "read")

    def write_to_331(self) -> None:
        rows = self.rows_for_write()
        self._do(lambda: self.ctrl.set_zones(self.n, rows), "written")

    def _do(self, fn, what: str) -> None:
        try:
            reply = fn()
        except Exception as exc:          # a refusal: shown, nothing changed
            self.error.setText(f"Not {what}: {exc}")
            self._log("error", f"loop {self.n} zone table not {what}: {exc}")
            return
        self.error.setText("")
        self.load(reply)

    def _to_zone_mode(self) -> None:
        try:
            r = self.ctrl.set_mode(self.n, "zone")
        except Exception as exc:
            self.error.setText(f"Mode not changed: {exc}")
            return
        if isinstance(r, dict) and not r.get("ok", True):    # a remote refusal
            self.error.setText(f"Mode not changed: {r.get('error', 'refused')}")
            return
        self.error.setText("")

    def _edited(self, *_):
        self.dirty = True
        self._paint_rows()

    # ---- refresh (the dialog's timer) -------------------------------------------------

    def refresh(self, s) -> None:
        n = self.n
        mode = getattr(s, f"mode_{n}", "")
        word = _MODE_LABELS.get(mode, mode or "?")
        if mode == "zone":
            self.mode_label.setText(f"Loop {n} is in ZONE mode: the 331 uses this table "
                                    "at every setpoint change.")
            self.mode_label.setStyleSheet(f"color:{COLORS['ok']}; font-weight:700;")
        else:
            self.mode_label.setText(f"Loop {n} is in {word} mode: this table is stored in "
                                    "the 331 but NOT in use until the loop's mode is Zone.")
            self.mode_label.setStyleSheet(f"color:{COLORS['accent']}; font-weight:700;")
        self.zone_btn.setEnabled(mode != "zone" and bool(s.connected))
        # a table changed elsewhere (front panel read, another client, a write
        # from here): fetch it -- but never over the user's unsaved edits
        rev = getattr(s, "zones_rev", None)
        if rev is not None and rev != self.rev and not self.dirty and s.connected:
            try:
                self.load(self.ctrl.get_zones(n))
            except Exception:
                pass
        active = int(getattr(s, f"zone_{n}", 0) or 0)
        sp = getattr(s, f"setpoint_{n}_K", float("nan"))
        if active != self.active:
            self.active = active
            self._paint_rows()
        if not self.used:
            where = "the table is empty (every top 0)"
        elif active:
            lo = self.rows[active - 2][0].value() if active > 1 else 0.0
            where = (f"setpoint {sp:.3f} K is in zone {active} "
                     f"({lo:g} .. {self.rows[active - 1][0].value():g} K)")
        else:
            where = (f"setpoint {sp:.3f} K is above the last zone" if
                     isinstance(sp, float) and math.isfinite(sp) else "no setpoint yet")
        when = (time.strftime("%H:%M:%S", time.localtime(self._read_at))
                if isinstance(self._read_at, (int, float)) else "--")
        self.info.setText(f"{where}  ·  {self.used} zone{'s' if self.used != 1 else ''} "
                          f"in use  ·  read from the 331 at {when}"
                          + ("  ·  EDITED, not written yet" if self.dirty else ""))
        self.info.setStyleSheet(f"color:{COLORS['accent'] if self.dirty else COLORS['muted']};"
                                " font-size:11px;" + (" font-weight:700;" if self.dirty else ""))

    def _paint_rows(self) -> None:
        """Highlight the zone the setpoint is in; grey out the zones the 331
        ignores (after the first top of 0)."""
        tops = [w[0].value() for w in self.rows]
        used = 0
        for t in tops:
            if not t > 0:
                break
            used += 1
        for r, widgets in enumerate(self.rows):
            k = r + 1
            if k == self.active and not self.dirty:
                css = (f"background:{COLORS['pressed']}; color:{COLORS['text']};"
                       " font-weight:700;")
                label = f">  Zone {k}"
            elif k > used:
                css = f"color:{COLORS['muted']};"
                label = f"Zone {k}"
            else:
                css = ""
                label = f"Zone {k}"
            for w in widgets:
                w.setStyleSheet(css)
            self.table.verticalHeaderItem(r).setText(label)


def _cap_index(cfg: Config) -> int:
    name = str(cfg.limits.max_heater_range).strip().lower()
    return HEATER_RANGES.index(name) if name in HEATER_RANGES else len(HEATER_RANGES) - 1


class ZonesDialog(QtWidgets.QDialog):
    """Both loops' zone tables, one tab each. `log(level, msg)` = the main
    window's log, so a refused write also lands there."""

    def __init__(self, ctrl, cfg: Config, loop: int = 1, log=None, parent=None):
        super().__init__(parent)
        self.ctrl = ctrl
        self.setWindowTitle("Zone tables (stored in the 331)")
        self.setMinimumSize(760, 600)
        root = QtWidgets.QVBoxLayout(self)
        hint = QtWidgets.QLabel(
            "In control mode ZONE the 331 picks the PID gains, the manual output and "
            "(loop 1) the heater range by itself, from the zone the SETPOINT falls in, "
            "each time the setpoint changes. Zone 1 runs from 0 K to its top, each next "
            "zone from the previous top to its own. A top of 0 = unused: the 331 stops "
            "reading the table there. The table lives in the 331 and keeps working with "
            "this software closed.")
        hint.setObjectName("hint"); hint.setWordWrap(True)
        root.addWidget(hint)
        self.tabs = QtWidgets.QTabWidget()
        self.tables = {}
        for n, title in ((1, "Loop 1  ·  heater"), (2, "Loop 2  ·  analog out")):
            t = ZoneTable(ctrl, cfg, n, log=log)
            self.tables[n] = t
            self.tabs.addTab(t, title)
        self.tabs.setCurrentIndex(0 if int(loop) == 1 else 1)
        root.addWidget(self.tabs, 1)
        bar = QtWidgets.QHBoxLayout(); bar.addStretch(1)
        close = QtWidgets.QPushButton("Close"); close.clicked.connect(self.accept)
        bar.addWidget(close)
        root.addLayout(bar)
        for n, t in self.tables.items():
            try:
                t.load(ctrl.get_zones(n))
            except Exception as exc:
                t.error.setText(f"Could not get the zone table: {exc}")
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(300)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.refresh()

    def refresh(self) -> None:
        try:
            s = self.ctrl.status()
        except Exception:
            return
        for t in self.tables.values():
            t.refresh(s)

    def done(self, r):
        self.timer.stop()
        super().done(r)
