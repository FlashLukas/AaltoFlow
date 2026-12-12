"""The SSH window and the Web view card: no ssh is started, no page served."""

import os
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6 import QtCore, QtWidgets           # noqa: E402
from suite_common import load_local, ssh_route  # noqa: E402

import ssh_window                               # noqa: E402
from web_card import AUTOSTART, SCRIPT, WebViewCard  # noqa: E402


@pytest.fixture
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def empty_list(tmp_path, monkeypatch):
    monkeypatch.setenv("AALTOFLOW_SECURITY_DIR", str(tmp_path / "sec"))


class FakeTunnel:
    def __init__(self, state, message=""):
        self.state, self.message, self.retried = state, message, 0

    def retry_now(self):
        self.retried += 1


class FakeTunnels(dict):
    """get(host), as ssh_route.Tunnels has it."""


def test_add_change_remove(app, empty_list):
    changed, log = [], []
    tunnels = FakeTunnels()
    dlg = ssh_window.SshDialog(tunnels=tunnels, hosts={"lab-1"}, on_change=lambda: changed.append(1),
                               log=lambda m, level="info": log.append(m))
    dlg.host.setCurrentText("Lab-1")
    dlg.save()                                              # no user name yet
    assert ssh_route.routes() == {} and dlg.msg.text() and not changed
    dlg.user.setText("anna")
    dlg.save()
    assert ssh_route.routes()["lab-1"]["user"] == "anna" and changed == [1]
    assert dlg.current() == "lab-1" and not dlg.btn_web.isEnabled()

    tunnels["lab-1"] = FakeTunnel("down", "the key was refused")
    dlg.refresh()
    assert "the key was refused" in dlg.table.item(0, 2).text()
    assert dlg.current() == "lab-1"                         # the selection survives
    dlg.btn_retry.click()
    assert tunnels["lab-1"].retried == 1
    tunnels["lab-1"].state = "up"
    dlg.refresh()
    assert dlg.btn_web.isEnabled() and not dlg.btn_retry.isEnabled()

    dlg.btn_remove.click()
    assert ssh_route.routes() == {} and changed == [1, 1]
    assert dlg.table.rowCount() == 0 and not dlg.btn_remove.isEnabled()


def test_first_login_opens_a_console_for_the_right_pc(app, empty_list, monkeypatch):
    ssh_route.set_route("lab-1", "anna", 2222)
    started = []
    monkeypatch.setattr(ssh_window.subprocess, "Popen", lambda cmd, **kw: started.append(cmd))
    dlg = ssh_window.SshDialog()
    dlg.table.selectRow(0)
    dlg.btn_login.click()
    assert started[0][:2] == ["cmd.exe", "/k"]
    assert "2222" in started[0] and any("anna" in a for a in started[0])


def test_the_usual_key_comes_first(tmp_path):
    for n in ("id_rsa.pub", "id_ed25519.pub", "id_ecdsa.pub", "id_rsa"):
        (tmp_path / n).write_text("x")
    assert [p.name for p in ssh_window.public_keys(tmp_path)] == \
        ["id_ed25519.pub", "id_ecdsa.pub", "id_rsa.pub"]


# ------------------------------------------------------------ the web card ---

class Win:
    def __init__(self):
        from types import SimpleNamespace
        self.lines = []
        self.found = SimpleNamespace(
            get=lambda mid: SimpleNamespace(cmd=5599, pub=5600) if mid == "scanserver" else None)

    def log(self, msg, level="info"):
        self.lines.append((level, msg))


def card(tmp_path, script):
    from PySide6.QtGui import QPixmap
    if script is not None:
        (tmp_path / "scripts").mkdir(exist_ok=True)
        (tmp_path / SCRIPT).write_text(script, encoding="utf-8")
    win = Win()
    c = WebViewCard(win, tmp_path, tmp_path, lambda spec: QPixmap(8, 8), lambda color: QPixmap(8, 8),
                    lambda project, s, extra, gui, prefer_venv: (sys.executable, [s, *extra]))
    return win, c


def until(app, cond, timeout=15.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end and not cond():
        app.processEvents()
        time.sleep(0.02)
    assert cond()


def test_card_starts_with_this_pcs_scan_server_ports_and_stops(app, tmp_path):
    win, c = card(tmp_path, "import sys, time\nprint('ports', *sys.argv[1:])\n"
                            "print('web view at http://localhost:8650')\ntime.sleep(60)\n")
    assert c.state == "down" and not c.btn_open.isEnabled()
    c.start()
    until(app, lambda: c.state == "running")
    assert ("info", "[web] ports --cmd-port 5599 --pub-port 5600") in win.lines
    assert c.btn_open.isEnabled() and not c.btn_start.isEnabled()
    proc = c.proc
    c.stop()
    assert proc.state() == QtCore.QProcess.NotRunning and c.state == "down"


def test_card_says_so_when_the_page_did_not_start(app, tmp_path):
    win, c = card(tmp_path, "import sys\nprint('[ERROR] port 8650 is taken')\nsys.exit(2)\n")
    c.start()
    until(app, lambda: c.state == "failed")
    assert ("error", "[web] [ERROR] port 8650 is taken") in win.lines
    assert c.btn_start.isEnabled() and not c.btn_open.isEnabled()


def test_card_starts_by_itself_only_when_ticked(app, tmp_path):
    win, c = card(tmp_path, "print('web view at x')\n")
    c.autostart()
    assert c.proc is None
    c.auto.click()
    assert load_local(tmp_path)["settings"][AUTOSTART] is True
    _, again = card(tmp_path, "print('web view at x')\n")
    assert again.auto.isChecked()
    c.auto.click()
    assert AUTOSTART not in load_local(tmp_path).get("settings", {})


def test_no_card_without_scan_core(app, tmp_path):
    _, c = card(tmp_path, None)
    assert not c.available
    c.start()
    assert c.proc is None
