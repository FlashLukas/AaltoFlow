"""suite_common/ssh_route.py: the list of PCs reached through SSH, the ssh
command, the probe through a proxy, and the connection that reopens itself.
No network and no ssh: tests/fake_ssh.py plays `ssh -D`. Ports 18700-18719.
"""

from __future__ import annotations

import json
import socket
import sys
import threading
import time
from pathlib import Path

import pytest

from suite_common import probe, secure, ssh_route

FAKE = Path(__file__).with_name("fake_ssh.py")


@pytest.fixture(autouse=True)
def here(tmp_path, monkeypatch):
    monkeypatch.setenv("AALTOFLOW_SECURITY_DIR", str(tmp_path / "sec"))


def wait(cond, s=10.0):
    end = time.monotonic() + s
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def test_no_list_means_direct():
    assert ssh_route.routes() == {}
    assert secure.ssh_route("10.0.0.7") is None


def test_a_route_is_kept_changed_and_removed():
    a = ssh_route.set_route("10.0.0.7", "lab")
    b = ssh_route.set_route("Lab-PC", "org\\anna", ssh_port=2222)
    assert (a["proxy_port"], b["proxy_port"]) == (21080, 21082)
    assert secure.ssh_route("LAB-pc")["proxy_port"] == 21082       # any spelling
    assert secure.ssh_route("10.0.0.8") is None
    # changing one keeps its ports, so a running client stays connected
    assert ssh_route.set_route("lab-pc", "bob")["proxy_port"] == 21082
    assert ssh_route.remove_route("10.0.0.7")
    assert not ssh_route.remove_route("10.0.0.7")
    assert set(ssh_route.routes()) == {"lab-pc"}
    assert ssh_route.set_route("10.0.0.9", "lab")["proxy_port"] == 21080    # the free pair


def test_a_broken_list_means_direct():
    p = ssh_route.routes_path()
    p.parent.mkdir(parents=True)
    for text in ("not json", "[]", '{"pc": 3}', '{"pc": {"proxy_port": "x"}}',
                 '{"pc": {"proxy_port": 99999}}'):
        p.write_text(text, encoding="utf-8")
        assert secure.ssh_route("pc") is None and ssh_route.routes() == {}


@pytest.mark.parametrize("host, user", [
    ("-oProxyCommand=calc", "lab"), ("pc", "-oProxyCommand=calc"), ("pc & calc", "lab"),
    ("pc", "lab & calc"), ("", "lab"), ("pc", ""), ("localhost", "lab"), ("127.0.0.1", "lab")])
def test_names_that_ssh_would_read_as_options_are_refused(host, user):
    with pytest.raises(ValueError):
        ssh_route.set_route(host, user)
    assert ssh_route.routes() == {}


def test_the_ssh_command():
    r = ssh_route.set_route("10.0.0.7", "lab", ssh_port=2222)
    cmd = ssh_route.ssh_command("10.0.0.7", r)
    assert cmd[cmd.index("-D") + 1] == "127.0.0.1:21080"          # this PC only
    assert cmd[cmd.index("-L") + 1] == "127.0.0.1:21081:127.0.0.1:8650"
    assert "BatchMode=yes" in cmd                                  # never a password
    assert not any("StrictHostKeyChecking" in c for c in cmd)      # never a silent yes
    assert cmd[-3:] == ["-p", "2222", "lab@10.0.0.7"]
    assert ssh_route.web_url(r) == "http://localhost:21081/"


def test_what_ssh_says_becomes_what_to_do():
    e = ssh_route.explain
    assert "by hand" in e("Host key verification failed.\r\n")
    assert "public SSH key" in e("lab@pc: Permission denied (publickey).")
    assert "not the one accepted before" in e(
        "WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!\nHost key verification failed.")
    assert "blocks it" in e("ssh: connect to host pc port 22: Connection timed out")
    assert e("") and e("something new") == "something new"


def _greeter(port, first=b"\xff\x00"):
    """Something that greets like a ZeroMQ service."""
    srv = socket.socket()
    srv.bind(("127.0.0.2", port))
    srv.listen()

    def run():
        while True:
            try:
                c, _ = srv.accept()
                c.sendall(first)
            except OSError:
                return
    threading.Thread(target=run, daemon=True).start()
    return srv


def _fake(port, log=""):
    return lambda host, r: [sys.executable, str(FAKE), str(port), *([str(log)] if log else [])]


def test_probe_goes_through_the_connection(tmp_path, monkeypatch):
    monkeypatch.setattr(ssh_route, "FIRST_PROXY_PORT", 18700)
    log = tmp_path / "asked.txt"
    srv = _greeter(18710)
    ssh_route.set_route("127.0.0.2", "lab")
    assert not probe("127.0.0.2", 18710)               # route, but no connection yet
    t = ssh_route.Tunnel("127.0.0.2", ssh_route.routes()["127.0.0.2"], command=_fake(18700, log))
    try:
        assert wait(lambda: t.state == "up")
        assert probe("127.0.0.2", 18710)
        assert not probe("127.0.0.2", 18711)           # ssh says "connected", nobody is there
        assert log.read_text().split() == ["127.0.0.2:18710", "127.0.0.2:18711"]
    finally:
        t.stop()
        srv.close()


def test_a_lost_connection_is_opened_again(monkeypatch):
    monkeypatch.setattr(ssh_route.Tunnel, "RETRY_S", (0.1,))
    seen = []
    t = ssh_route.Tunnel("pc", {"proxy_port": 18702}, command=_fake(18702),
                         on_change=lambda x: seen.append(x.state))
    try:
        assert wait(lambda: t.state == "up")
        first = t._proc
        first.kill()
        assert wait(lambda: t.state == "up" and t._proc is not first)
        assert seen == ["up", "down", "up"]
    finally:
        t.stop()
    assert t.state == "stopped" and not ssh_route.listening(18702)      # no ssh left behind


def test_a_refused_login_says_why():
    t = ssh_route.Tunnel("pc", {"proxy_port": 18704}, command=lambda h, r: [
        sys.executable, str(FAKE), "--fail", "Permission denied (publickey)."])
    try:
        assert wait(lambda: t.state == "down")
        assert "public SSH key" in t.message
    finally:
        t.stop()


def test_a_connection_opened_by_hand_is_used():
    import subprocess
    p = subprocess.Popen([sys.executable, str(FAKE), "18706"])
    assert wait(lambda: ssh_route.listening(18706))
    t = ssh_route.Tunnel("pc", {"proxy_port": 18706}, command=lambda h, r: ["must-not-run"])
    try:
        assert wait(lambda: t.state == "up") and t.external
    finally:
        t.stop()
        assert p.poll() is None                        # not ours: left alone
        p.kill()
        p.wait()


def test_the_connections_follow_the_list(monkeypatch):
    monkeypatch.setattr(ssh_route, "FIRST_PROXY_PORT", 18708)
    tt = ssh_route.Tunnels(command=lambda h, r: _fake(r["proxy_port"])(h, r))
    try:
        tt.sync()
        assert tt.get("pc") is None
        ssh_route.set_route("pc", "lab")
        tt.sync()
        assert wait(lambda: tt.get("PC").state == "up")
        kept = tt.get("pc")
        tt.sync()
        assert tt.get("pc") is kept                    # nothing changed: not reopened
        ssh_route.remove_route("pc")
        tt.sync()
        assert tt.get("pc") is None and kept.state == "stopped"
    finally:
        tt.stop()
    assert json.loads(ssh_route.routes_path().read_text()) == {}


def test_windows_own_ssh_comes_before_gits(tmp_path, monkeypatch):
    own = tmp_path / "System32" / "OpenSSH" / "ssh.exe"
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    monkeypatch.setattr(ssh_route.shutil, "which", lambda name: "git-ssh")
    assert ssh_route.find_ssh() == "git-ssh"
    own.parent.mkdir(parents=True)
    own.write_text("")
    assert ssh_route.find_ssh() == str(own)
