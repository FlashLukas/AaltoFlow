"""The "Web view" card: the scan server of this PC, in a browser.

It starts and stops scan-core's scripts/run_web_view.py, a small web page with
the progress, the live map, the log and the Pause / Abort / Stop queue buttons
(scan_core/web_view.py says what it may do and who can reach it: this PC only,
from elsewhere through SSH).

A card of its own kind, not a module found from a module.toml: the web view
speaks to browsers, so it has no ZeroMQ ports, no `describe`, nothing a scan
could use -- everything a module card shows would be empty.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

from PySide6 import QtCore, QtGui, QtWidgets

from suite_common import get_setting, set_setting, ssh_route

from theme import COLORS as C

SCRIPT = "scripts/run_web_view.py"
ICON = "web_view.svg"
#: suite_local.json: start it whenever Mission Control starts
AUTOSTART = "web_view_autostart"


class WebViewCard(QtWidgets.QFrame):
    """draw_icon, draw_dot, build: the launcher's own helpers (module_icon,
    dot, build_command), handed over so this file does not import it back."""

    def __init__(self, win, root: Path, project: Path, draw_icon, draw_dot, build):
        super().__init__()
        self.win, self.root, self.project = win, root, project
        self._icon, self._dot, self._build = draw_icon, draw_dot, build
        self.port = ssh_route.WEB_PORT
        self.proc: QtCore.QProcess | None = None
        self.state = "down"                      # down | starting | running | failed
        self.setObjectName("card")
        row = QtWidgets.QHBoxLayout(self)
        row.setContentsMargins(14, 10, 14, 10)
        row.setSpacing(12)
        icon = QtWidgets.QLabel()
        icon.setFixedWidth(44)
        icon.setPixmap(draw_icon(SimpleNamespace(icon=project / ICON, name="Web view",
                                                 key="webview")))
        row.addWidget(icon)
        names = QtWidgets.QVBoxLayout()
        names.setSpacing(1)
        name = QtWidgets.QLabel("Web view")
        name.setObjectName("name")
        desc = QtWidgets.QLabel("The scan server in a browser: watch, pause, abort")
        desc.setObjectName("meta")
        desc.setMinimumWidth(40)
        where = QtWidgets.QLabel(f"localhost:{self.port}  ·  this PC only, elsewhere through SSH")
        where.setObjectName("meta")
        where.setMinimumWidth(40)
        for w in (name, desc, where):
            names.addWidget(w)
        row.addLayout(names, 1)
        self.auto = QtWidgets.QCheckBox("start by itself")
        self.auto.setToolTip("Start the web view whenever Mission Control starts on this PC")
        self.auto.setChecked(bool(get_setting(AUTOSTART, False, root)))
        self.auto.clicked.connect(lambda on: set_setting(AUTOSTART, True if on else None, root))
        row.addWidget(self.auto)
        self.status_dot = QtWidgets.QLabel()
        self.status_txt = QtWidgets.QLabel()
        self.status_txt.setObjectName("meta")
        self.status_txt.setFixedWidth(84)
        row.addWidget(self.status_dot)
        row.addWidget(self.status_txt)
        st = self.style()
        self.btn_start = QtWidgets.QPushButton("  Start")
        self.btn_start.setObjectName("primary")
        self.btn_start.setIcon(st.standardIcon(QtWidgets.QStyle.SP_MediaPlay))
        self.btn_start.clicked.connect(lambda: self.start())
        self.btn_stop = QtWidgets.QPushButton("  Stop")
        self.btn_stop.setObjectName("danger")
        self.btn_stop.setIcon(st.standardIcon(QtWidgets.QStyle.SP_MediaStop))
        self.btn_stop.setToolTip("Close the page's server. Running scans are not touched.")
        self.btn_stop.clicked.connect(lambda: self.stop())
        self.btn_open = QtWidgets.QPushButton("Open page")
        self.btn_open.clicked.connect(self.open_page)
        for b in (self.btn_start, self.btn_stop, self.btn_open):
            b.setFixedWidth(92)
            row.addWidget(b)
        self._show("down")

    @property
    def available(self) -> bool:
        """Is scan-core installed here at all?"""
        return (self.project / SCRIPT).is_file()

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.state() != QtCore.QProcess.NotRunning

    def _show(self, state: str) -> None:
        self.state = state
        words, color = {"down": ("down", "muted"), "starting": ("starting…", "accent_dim"),
                        "running": ("running", "ok"), "failed": ("failed: log", "danger")}[state]
        self.status_dot.setPixmap(self._dot(C[color]))
        self.status_txt.setText(words)
        self.btn_start.setEnabled(not self.running)
        self.btn_stop.setEnabled(self.running)
        self.btn_open.setEnabled(state == "running")

    # ---- start / stop -----------------------------------------------------
    def autostart(self) -> None:
        if self.available and self.auto.isChecked():
            self.start()

    def arguments(self) -> list[str]:
        """Where this PC's scan server listens: its ports may differ from the
        default ones (the Ports button of its card)."""
        spec = self.win.found.get("scanserver")
        return [] if spec is None else ["--cmd-port", str(spec.cmd), "--pub-port", str(spec.pub)]

    def start(self) -> None:
        if self.running or not self.available:
            return
        prog, args = self._build(self.project, SCRIPT, self.arguments(), gui=True,
                                 prefer_venv=True)
        proc = self.proc = QtCore.QProcess(self)
        proc.setWorkingDirectory(str(self.project))
        env = QtCore.QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONUNBUFFERED", "1")
        proc.setProcessEnvironment(env)
        proc.setProcessChannelMode(QtCore.QProcess.MergedChannels)
        proc.readyReadStandardOutput.connect(lambda p=proc: self._output(p))
        proc.finished.connect(lambda code, _st, p=proc: self._finished(p, code))
        proc.errorOccurred.connect(lambda err, p=proc: self._error(p, err))
        proc.start(prog, args)
        self._show("starting")

    def _output(self, proc) -> None:
        for line in bytes(proc.readAllStandardOutput()).decode(errors="replace").splitlines():
            if not line.strip():
                continue
            self.win.log(f"[web] {line.rstrip()}", "error" if "[ERROR]" in line else "info")
            if proc is self.proc and line.startswith("web view at "):
                self._show("running")

    def _error(self, proc, err) -> None:
        if proc is self.proc and err == QtCore.QProcess.ProcessError.FailedToStart:
            self.win.log(f"[web] could not start: {proc.errorString()}", "error")
            self.proc = None
            self._show("failed")

    def _finished(self, proc, code: int) -> None:
        if proc is self.proc:                    # it ended without being asked to
            self.proc = None
            self.win.log(f"[web] the web view ended (code {code})", "warn")
            self._show("failed")

    def stop(self) -> None:
        """Nothing to say goodbye to: it holds no instrument and no file."""
        proc, self.proc = self.proc, None
        if proc is not None and proc.state() != QtCore.QProcess.NotRunning:
            pid = int(proc.processId() or 0)
            if pid:                              # /T: started through uv, it is a child
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if not proc.waitForFinished(2000):
                proc.kill()
                proc.waitForFinished(2000)
            self.win.log("[web] web view stopped")
        self._show("down")

    def open_page(self) -> None:
        QtGui.QDesktopServices.openUrl(QtCore.QUrl(f"http://localhost:{self.port}/"))
