"""Mission Control's "AI access..." window: what an AI assistant may do in the lab.

An assistant such as Claude Desktop or Claude Code reaches the lab through the
AaltoFlow MCP server (scan-core/scripts/run_mcp.py), a client of the scan
server. This window is its switchboard:

  * the LEVEL -- off / read / propose / run. Applied the moment it is clicked:
    the MCP server reads it again at every tool call, so "Off" stops a
    running assistant at once (no restart of Claude needed). "Run" asks first;
  * the assistant's own LIMITS (points per scan, scans per request), which
    scan server it talks to, and which folders it may read scan definitions
    from / write drafts to;
  * CONNECTING Claude: add or remove the entry in Claude Desktop's
    configuration, or copy the one command that adds it to Claude Code.

Every decision is made in suite_common/ai_access.py (the MCP server uses the
same file); this window only shows it and turns errors into one readable line
at the bottom, never a traceback. Colours come from theme.COLORS when
something is shown, so the window follows the light and the dark theme.
"""

from __future__ import annotations

from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from suite_common import ai_access as AI

from theme import COLORS as C

#: the badge colour of each level (a theme key, read when the badge is drawn):
#: "run" stands out -- the assistant can move instruments
LEVEL_COLOR = {"off": "muted", "read": "ok", "propose": "accent", "run": "danger"}
#: the radio buttons' words
LEVEL_LABEL = {"off": "Off", "read": "Read only", "propose": "Propose (drafts)",
               "run": "Run scans"}
#: Claude Desktop's entry, in words
DESKTOP_TEXT = {
    "absent": ("Not added yet.", "muted"),
    "current": ("Added. Quit and reopen Claude Desktop if it was open when this "
                "was added.", "ok"),
    "different": ("Added, but it starts AaltoFlow from another folder. Add again to "
                  "point it here.", "accent_hi"),
    "unreadable": ("Its configuration file is not valid JSON; fix or remove it first.",
                   "danger"),
}


def badge_text(s: AI.AccessSettings) -> str:
    """'AI: off' / 'AI: read only' / ..."""
    return "AI: " + LEVEL_LABEL.get(s.level, s.level).lower()


def style_badge(label: QtWidgets.QLabel, s: AI.AccessSettings) -> None:
    """Text and colour of the main window's badge, from the active theme."""
    label.setText(badge_text(s))
    color = C[LEVEL_COLOR.get(s.level, "muted")]
    label.setStyleSheet(f"color:{color}; font-weight:700; border:1px solid {color};"
                        f"border-radius:8px; padding:3px 8px;")


def _note(text: str, color_key: str = "muted") -> QtWidgets.QLabel:
    lbl = QtWidgets.QLabel(text)
    lbl.setWordWrap(True)
    lbl.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
    lbl.setStyleSheet(f"color:{C[color_key]};")
    return lbl


class AiAccessDialog(QtWidgets.QDialog):
    """The AI access window (non-modal: it stays open next to the cards)."""

    def __init__(self, parent=None, root=None, log=None, on_change=None):
        """root: the suite folder (None = this one). log(msg, level):
        Mission Control's log. on_change(): the level changed (the main
        window refreshes its badge)."""
        super().__init__(parent)
        self.root = Path(root) if root else None
        self.log = log or (lambda msg, level="info": None)
        self.on_change = on_change or (lambda: None)
        #: Claude Desktop's configuration file (None = where Claude keeps it;
        #: tests point it at a temporary file)
        self.config_path: Path | None = None
        self.setWindowTitle("AI access -- what an AI assistant may do in this lab")
        self.resize(820, 680)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(_note(
            "An AI assistant (Claude Desktop or Claude Code) can work with this lab through "
            "the scan server: look at what runs, read measurements, check scan definitions "
            "and, if you allow it here, start scans. It is a client like any measurement "
            "suite: the instruments' limits, control and the encryption keys still apply, "
            "and it can never take control from a person.", "text"))
        lay.addWidget(self._build_level())
        lay.addWidget(self._build_limits())
        lay.addWidget(self._build_connect())
        lay.addStretch(1)
        bottom = QtWidgets.QHBoxLayout()
        self.msg = QtWidgets.QLabel()
        self.msg.setWordWrap(True)
        self.msg.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        bottom.addWidget(self.msg, 1)
        close = QtWidgets.QPushButton("Close")
        close.clicked.connect(self.close)
        bottom.addWidget(close, 0, QtCore.Qt.AlignBottom)
        lay.addLayout(bottom)
        self.refresh()

    # ------------------------------------------------------------ plumbing --

    def say(self, text: str, level: str = "info") -> None:
        color = {"error": C["danger"], "warn": C["accent_hi"], "ok": C["ok"]}.get(
            level, C["muted"])
        self.msg.setStyleSheet(f"color:{color};")
        self.msg.setText(text)
        self.log(f"[ai access] {text}", "info" if level == "ok" else level)

    # the questions the window asks; tests replace these
    def confirm(self, title: str, text: str) -> bool:
        box = QtWidgets.QMessageBox.question(
            self, title, text, QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            QtWidgets.QMessageBox.No)
        return box == QtWidgets.QMessageBox.Yes

    def pick_dir(self, title: str, start: str = "") -> str:
        return QtWidgets.QFileDialog.getExistingDirectory(self, title, start)

    def settings(self) -> AI.AccessSettings:
        return AI.load(self.root)

    def refresh(self) -> None:
        s = self.settings()
        for lv, rb in self.level_buttons.items():
            rb.blockSignals(True)
            rb.setChecked(lv == s.level)
            rb.blockSignals(False)
        self.level_text.setText(AI.LEVEL_TEXT[s.level])
        self.server.setText(s.server)
        self.max_points.setValue(s.max_points)
        self.max_scans.setValue(s.max_scans)
        self.dirs.clear()
        self.dirs.addItems(s.recipe_dirs)
        self.drafts.setText(s.drafts_dir)
        self._fill_connect()

    # ---------------------------------------------------------------- level --

    def _build_level(self) -> QtWidgets.QGroupBox:
        box = QtWidgets.QGroupBox("What the assistant may do (applies at once)")
        lay = QtWidgets.QVBoxLayout(box)
        row = QtWidgets.QHBoxLayout()
        self.level_group = QtWidgets.QButtonGroup(self)
        self.level_buttons: dict[str, QtWidgets.QRadioButton] = {}
        for lv in AI.LEVELS:
            rb = QtWidgets.QRadioButton(LEVEL_LABEL[lv])
            rb.setToolTip(AI.LEVEL_TEXT[lv])
            rb.toggled.connect(lambda on, lv=lv: on and self.set_level(lv))
            self.level_group.addButton(rb)
            self.level_buttons[lv] = rb
            row.addWidget(rb)
        row.addStretch(1)
        lay.addLayout(row)
        self.level_text = _note("")
        lay.addWidget(self.level_text)
        return box

    def set_level(self, level: str) -> bool:
        """Store the level (asking first for "run"); False when not changed."""
        s = self.settings()
        if level == s.level:
            return False
        if level == "run" and not self.confirm(
                "Let the assistant run scans?",
                "The assistant will be able to START scans that move instruments, add them "
                "to the queue, pause and abort them -- within the instruments' limits and "
                f"at most {s.max_points} points per scan. A person holding control on "
                "another PC still blocks it.\n\nAllow it?"):
            self.refresh()                       # back to the level it had
            return False
        s.level = level
        try:
            AI.save(s, self.root)
        except OSError as exc:
            self.say(f"could not save the level: {exc}", "error")
            self.refresh()
            return False
        self.level_text.setText(AI.LEVEL_TEXT[level])
        self.say(f"AI access is now '{LEVEL_LABEL[level]}'.", "ok")
        self.on_change()
        return True

    # --------------------------------------------------------------- limits --

    def _build_limits(self) -> QtWidgets.QGroupBox:
        box = QtWidgets.QGroupBox("Limits and folders")
        form = QtWidgets.QFormLayout(box)
        self.server = QtWidgets.QLineEdit()
        self.server.setPlaceholderText("this PC's scan server (as Mission Control runs it)")
        self.server.setToolTip("host:port of the scan server the assistant uses, e.g. "
                               "lab-pc:5551. Empty = the scan server on this PC.")
        form.addRow("Scan server", self.server)
        self.max_points = QtWidgets.QSpinBox()
        self.max_points.setRange(1, 10**9)
        self.max_points.setGroupSeparatorShown(True)
        self.max_points.setToolTip("A scan of more points is refused (the scan server "
                                   "itself has no such limit).")
        form.addRow("Most points per scan", self.max_points)
        self.max_scans = QtWidgets.QSpinBox()
        self.max_scans.setRange(1, 1000)
        self.max_scans.setToolTip("Most scans the assistant may start or queue at once.")
        form.addRow("Most scans per request", self.max_scans)
        dirs_row = QtWidgets.QHBoxLayout()
        self.dirs = QtWidgets.QListWidget()
        self.dirs.setMaximumHeight(70)
        self.dirs.setToolTip("Besides scan-core/recipes and the drafts folder, the "
                             "assistant may READ scan definitions (.yaml, .nc) here.")
        dirs_row.addWidget(self.dirs, 1)
        col = QtWidgets.QVBoxLayout()
        add = QtWidgets.QPushButton("Add folder…")
        add.clicked.connect(lambda: self.add_dir())
        rem = QtWidgets.QPushButton("Remove")
        rem.clicked.connect(lambda: self.remove_dir())
        col.addWidget(add); col.addWidget(rem); col.addStretch(1)
        dirs_row.addLayout(col)
        form.addRow("Definition folders", dirs_row)
        drow = QtWidgets.QHBoxLayout()
        self.drafts = QtWidgets.QLineEdit()
        self.drafts.setPlaceholderText("<data folder>/ai_drafts")
        self.drafts.setToolTip("Where 'Propose' saves drafts. A person opens a draft in the "
                               "measurement suite (Scan tab > Load) and starts it.")
        browse = QtWidgets.QPushButton("Browse…")
        browse.clicked.connect(lambda: self._browse_drafts())
        drow.addWidget(self.drafts, 1); drow.addWidget(browse)
        form.addRow("Drafts folder", drow)
        save = QtWidgets.QPushButton("Save limits and folders")
        save.clicked.connect(lambda: self.save_limits())
        form.addRow(save)
        return box

    def add_dir(self) -> None:
        d = self.pick_dir("A folder of scan definitions the assistant may read")
        if d and not self.dirs.findItems(d, QtCore.Qt.MatchExactly):
            self.dirs.addItem(d)

    def remove_dir(self) -> None:
        for it in self.dirs.selectedItems():
            self.dirs.takeItem(self.dirs.row(it))

    def _browse_drafts(self) -> None:
        d = self.pick_dir("Where the assistant saves drafts", self.drafts.text())
        if d:
            self.drafts.setText(d)

    def save_limits(self) -> bool:
        s = self.settings()
        server = self.server.text().strip()
        if server and ":" in server:
            port = server.rpartition(":")[2]
            if not port.isdigit():
                self.say(f"'{server}' is not host:port", "error")
                return False
        s.server = server
        s.max_points = self.max_points.value()
        s.max_scans = self.max_scans.value()
        s.recipe_dirs = [self.dirs.item(i).text() for i in range(self.dirs.count())]
        s.drafts_dir = self.drafts.text().strip()
        try:
            AI.save(s, self.root)
        except OSError as exc:
            self.say(f"could not save: {exc}", "error")
            return False
        self.say("Limits and folders saved; the assistant uses them from its next step.",
                 "ok")
        return True

    # -------------------------------------------------------------- connect --

    def _build_connect(self) -> QtWidgets.QGroupBox:
        box = QtWidgets.QGroupBox("Connect Claude")
        lay = QtWidgets.QVBoxLayout(box)
        lay.addWidget(_note("Claude starts the AaltoFlow MCP server itself, on this PC. "
                            "It talks to the scan server like a measurement suite; it "
                            "opens no port of its own."))
        drow = QtWidgets.QHBoxLayout()
        drow.addWidget(QtWidgets.QLabel("<b>Claude Desktop</b>"))
        self.desktop_state = QtWidgets.QLabel()
        self.desktop_state.setWordWrap(True)
        drow.addWidget(self.desktop_state, 1)
        self.btn_add = QtWidgets.QPushButton("Add to Claude Desktop")
        self.btn_add.clicked.connect(lambda: self.add_desktop())
        self.btn_remove = QtWidgets.QPushButton("Remove")
        self.btn_remove.clicked.connect(lambda: self.remove_desktop())
        drow.addWidget(self.btn_add); drow.addWidget(self.btn_remove)
        lay.addLayout(drow)
        self.desktop_path = _note("")
        lay.addWidget(self.desktop_path)
        crow = QtWidgets.QHBoxLayout()
        crow.addWidget(QtWidgets.QLabel("<b>Claude Code</b>"))
        self.code_cmd = QtWidgets.QLineEdit()
        self.code_cmd.setReadOnly(True)
        self.code_cmd.setToolTip("Run this once in a terminal: Claude Code then offers "
                                 "the AaltoFlow tools in every project of this user.")
        crow.addWidget(self.code_cmd, 1)
        copy = QtWidgets.QPushButton("Copy")
        copy.clicked.connect(lambda: self.copy_command())
        crow.addWidget(copy)
        lay.addLayout(crow)
        lay.addWidget(_note(
            "Claude Code also has a terminal on this PC: there it can run any program you "
            "could, so the level here guards its use of these tools, not the PC. The hard "
            "limits are the scan server's (control, the instruments' limits) and the keys."))
        return box

    def _fill_connect(self) -> None:
        path = self.config_path or AI.desktop_config_path()
        state = AI.desktop_status(self.root, path)
        text, color = DESKTOP_TEXT[state]
        self.desktop_state.setText(text)
        self.desktop_state.setStyleSheet(f"color:{C[color]};")
        self.btn_remove.setEnabled(state in ("current", "different"))
        self.btn_add.setText("Add again" if state == "different" else "Add to Claude Desktop")
        self.btn_add.setEnabled(state != "current")
        self.desktop_path.setText(f"Its configuration: {path}")
        self.code_cmd.setText(AI.claude_code_command(self.root))
        self.code_cmd.setCursorPosition(0)      # show its start: "claude mcp add ..."

    def add_desktop(self) -> bool:
        try:
            path = AI.install_desktop(self.root, self.config_path)
        except (AI.ConfigError, OSError) as exc:
            self.say(f"Claude Desktop: {exc}", "error")
            return False
        self._fill_connect()
        self.say(f"Added to Claude Desktop ({path}). Quit and reopen Claude Desktop.", "ok")
        return True

    def remove_desktop(self) -> bool:
        try:
            removed = AI.remove_desktop(self.config_path)
        except (AI.ConfigError, OSError) as exc:
            self.say(f"Claude Desktop: {exc}", "error")
            return False
        self._fill_connect()
        self.say("Removed from Claude Desktop." if removed else "It was not there.", "ok")
        return removed

    def copy_command(self) -> None:
        QtGui.QGuiApplication.clipboard().setText(self.code_cmd.text())
        self.say("Command copied: paste it into a terminal once.", "ok")
