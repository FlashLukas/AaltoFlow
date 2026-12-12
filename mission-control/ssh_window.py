"""Mission Control's "SSH..." window: the PCs this PC reaches through SSH.

A network may let only one port of a lab PC through: 22, SSH. This window
lists the PCs reached that way. While Mission Control is open it keeps one SSH
connection to each of them (suite_common/ssh_route.py), and everything on this
PC that talks to such a PC -- the cards, the GUIs, the measurement suite,
scripts -- goes through it by itself. A PC that is not listed is reached
directly, as before.

Logging in is by SSH key: the window never asks for a password. The first
login is done once by hand, in a console window, where that PC's fingerprint
is shown and accepted.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from suite_common import ssh_route

from theme import COLORS as C

#: connection state -> (words, theme colour)
STATE = {"up": ("connected", "ok"), "connecting": ("connecting…", "accent"),
         "down": ("not connected", "danger"), "stopped": ("closed", "muted")}


def state_text(tunnel) -> tuple[str, str]:
    """What to show for one connection: (words, theme colour key)."""
    if tunnel is None:
        return "closed", "muted"
    return STATE.get(tunnel.state, (tunnel.state, "muted"))


def public_keys(folder: Path | None = None) -> list[Path]:
    """This user's public SSH keys, the usual one first."""
    folder = folder or Path.home() / ".ssh"
    return sorted(folder.glob("id_*.pub"), key=lambda p: (p.name != "id_ed25519.pub", p.name))


class SshDialog(QtWidgets.QDialog):
    """Non-modal: it stays open next to the cards while a connection is set up."""

    def __init__(self, parent=None, tunnels=None, hosts=(), log=None, on_change=None):
        """tunnels: the launcher's ssh_route.Tunnels. hosts: PCs to suggest
        (those of the remote cards). on_change(): the list changed."""
        super().__init__(parent)
        self.tunnels = tunnels
        self.log = log or (lambda msg, level="info": None)
        self.on_change = on_change or (lambda: None)
        self.setWindowTitle("PCs reached through SSH")
        self.resize(860, 470)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setSpacing(10)
        intro = QtWidgets.QLabel(
            "A PC in this list is reached through one SSH connection (port 22) instead of a "
            "port per module. It needs an SSH server, and this PC's public key for the user "
            "named here. Encryption and control stay as they are.")
        intro.setWordWrap(True)
        lay.addWidget(intro)

        self.table = QtWidgets.QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["PC", "User", "SSH connection", "Web page here"])
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        head = self.table.horizontalHeader()
        head.setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
        head.setStretchLastSection(True)
        self.table.itemSelectionChanged.connect(self._selected)
        lay.addWidget(self.table, 1)

        acts = QtWidgets.QHBoxLayout()
        self.btn_login = QtWidgets.QPushButton("Log in once by hand…")
        self.btn_login.setToolTip("Opens a console window with this login: check and accept that "
                                  "PC's fingerprint, see whether the key works, then type exit.")
        self.btn_login.clicked.connect(self.login)
        self.btn_retry = QtWidgets.QPushButton("Try again now")
        self.btn_retry.clicked.connect(self.retry)
        self.btn_web = QtWidgets.QPushButton("Open web page")
        self.btn_web.setToolTip("That PC's web view (its card in Mission Control there must be "
                                "started), through this connection")
        self.btn_web.clicked.connect(self.open_web)
        self.btn_remove = QtWidgets.QPushButton("Remove")
        self.btn_remove.setObjectName("danger")
        self.btn_remove.setToolTip("Reach this PC directly again")
        self.btn_remove.clicked.connect(self.remove)
        for b in (self.btn_login, self.btn_retry, self.btn_web):
            acts.addWidget(b)
        acts.addStretch(1)
        acts.addWidget(self.btn_remove)
        lay.addLayout(acts)

        form = QtWidgets.QGridLayout()
        form.setHorizontalSpacing(10)
        self.host = QtWidgets.QComboBox()
        self.host.setEditable(True)
        self.host.addItems(sorted(hosts))
        self.host.setCurrentText("")
        self.host.lineEdit().setPlaceholderText("name or address, as in its cards")
        self.user = QtWidgets.QLineEdit()
        self.user.setPlaceholderText("Windows user on that PC")
        self.port = QtWidgets.QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(22)
        self.key = QtWidgets.QLineEdit()
        self.key.setPlaceholderText("optional: private key file (empty = this user's usual one)")
        save = QtWidgets.QPushButton("Save")
        save.setObjectName("primary")
        save.clicked.connect(self.save)
        for col, (text, w) in enumerate((("PC", self.host), ("User", self.user),
                                         ("SSH port", self.port))):
            form.addWidget(QtWidgets.QLabel(text), 0, col)
            form.addWidget(w, 1, col)
        form.addWidget(QtWidgets.QLabel("Key"), 2, 0)
        form.addWidget(self.key, 3, 0, 1, 2)
        form.addWidget(save, 3, 2)
        form.setColumnStretch(0, 3)
        form.setColumnStretch(1, 3)
        form.setColumnStretch(2, 1)
        lay.addLayout(form)

        bottom = QtWidgets.QHBoxLayout()
        self.msg = QtWidgets.QLabel()
        self.msg.setWordWrap(True)
        self.msg.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        bottom.addWidget(self.msg, 1)
        copy = QtWidgets.QPushButton("Copy this PC's public key")
        copy.setToolTip("The line to put on the other PC. It is not a secret.")
        copy.clicked.connect(self.copy_key)
        close = QtWidgets.QPushButton("Close")
        close.clicked.connect(self.close)
        bottom.addWidget(copy)
        bottom.addWidget(close)
        lay.addLayout(bottom)

        self.refresh()

    # ---- showing -----------------------------------------------------------
    def say(self, text: str, color: str = "text") -> None:
        self.msg.setText(text)
        self.msg.setStyleSheet(f"color:{C[color]};")

    def current(self) -> str | None:
        rows = self.table.selectionModel().selectedRows()
        return self.table.item(rows[0].row(), 0).text() if rows else None

    def refresh(self) -> None:
        """Redraw the list and the states; keeps the selected row."""
        keep = self.current()
        routes = ssh_route.routes()
        self.table.blockSignals(True)
        self.table.setRowCount(len(routes))
        for i, (h, r) in enumerate(sorted(routes.items())):
            t = self.tunnels.get(h) if self.tunnels else None
            words, color = state_text(t)
            why = t.message if t is not None else ""
            for k, text in enumerate((h, r.get("user", ""), words + (f" -- {why}" if why else ""),
                                      ssh_route.web_url(r))):
                item = QtWidgets.QTableWidgetItem(text)
                if k == 2:
                    item.setForeground(QtGui.QColor(C[color]))
                    item.setToolTip(why)
                self.table.setItem(i, k, item)
            if h == keep:
                self.table.selectRow(i)
        self.table.blockSignals(False)
        self._buttons()

    def _buttons(self) -> None:
        h = self.current()
        t = self.tunnels.get(h) if (self.tunnels and h) else None
        for b in (self.btn_login, self.btn_remove):
            b.setEnabled(h is not None)
        self.btn_retry.setEnabled(t is not None and t.state != "up")
        self.btn_web.setEnabled(t is not None and t.state == "up")

    def _selected(self) -> None:
        """A row was clicked: its values go into the fields, to change them."""
        r = ssh_route.routes().get(self.current() or "")
        if r:
            self.host.setCurrentText(self.current())
            self.user.setText(r.get("user", ""))
            self.port.setValue(int(r.get("ssh_port") or 22))
            self.key.setText(r.get("key_file", ""))
        self._buttons()

    # ---- the buttons -------------------------------------------------------
    def save(self) -> None:
        host = self.host.currentText().strip().lower()
        try:
            ssh_route.set_route(host, self.user.text(), self.port.value(), self.key.text())
        except (ValueError, OSError) as exc:
            self.say(str(exc), "danger")
            return
        self.log(f"[ssh] {host} is reached through SSH from now on")
        self.say(f"Saved. First time: select {host} and log in once by hand, to check and "
                 f"accept its fingerprint.")
        self.on_change()
        self.refresh()
        for i in range(self.table.rowCount()):
            if self.table.item(i, 0).text() == host:
                self.table.selectRow(i)

    def remove(self) -> None:
        h = self.current()
        if h and ssh_route.remove_route(h):
            self.log(f"[ssh] {h} is reached directly again")
            self.say(f"{h} is reached directly again. Reopen windows that were connected to it.")
            self.on_change()
            self.refresh()

    def retry(self) -> None:
        t = self.tunnels.get(self.current()) if self.tunnels else None
        if t is not None:
            t.retry_now()

    def login(self) -> None:
        h = self.current()
        r = ssh_route.routes().get(h or "")
        if not r:
            return
        # a console of its own that stays open, so ssh's answer can be read
        try:
            subprocess.Popen(["cmd.exe", "/k", *ssh_route.login_command(h, r)],
                             creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
        except OSError as exc:
            self.say(f"could not open a console: {exc}", "danger")
            return
        self.say("In the console: compare the fingerprint, answer yes, then type exit. "
                 "After that press \"Try again now\".")

    def open_web(self) -> None:
        r = ssh_route.routes().get(self.current() or "")
        if r:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl(ssh_route.web_url(r)))

    def copy_key(self) -> None:
        keys = public_keys()
        if not keys:
            self.say("This user has no SSH key yet. Make one in PowerShell: "
                     "ssh-keygen -t ed25519", "danger")
            return
        QtWidgets.QApplication.clipboard().setText(keys[0].read_text(encoding="utf-8").strip())
        self.say(f"Copied {keys[0].name}.")
