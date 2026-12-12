"""The scan server reached THROUGH an SSH connection (suite_common/ssh_route.py),
with the real client and encryption enforced.

`ssh -D` is played by suite-common/tests/fake_ssh.py, a SOCKS proxy that writes
down every target it is asked for -- so the test can tell "went through it"
from "went straight there". The server's PC is reached as 127.0.0.2, which the
keyring lists as its address (127.0.0.1 would mean "this PC" to a client).
Ports 18720-18729.
"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from scan_core.scan_server import ScanServer
from scan_core.scan_server_client import ScanServerClient
from suite_common import probe, secure, ssh_route

FAKE = Path(__file__).resolve().parents[2] / "suite-common" / "tests" / "fake_ssh.py"
CMD, PUB, PROXY = 18720, 18721, 18724
LAB = "127.0.0.2"


def wait(cond, s=15.0):
    end = time.monotonic() + s
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def _pc(folder, keyring, name, address="", host=""):
    folder.mkdir()
    public, secret = secure.new_keypair()
    meta = {"pc": name, "machine": "no", "host": host or name,
            **({"addresses": address} if address else {})}
    secure.write_cert(folder / secure.OWN_PUBLIC, public, meta=meta)
    secure.write_cert(folder / secure.OWN_SECRET, public, secret, meta=meta)
    secure.write_cert(keyring / f"{name}.key", public, meta=meta)
    (folder / secure.SETTINGS_FILE).write_text(json.dumps({"keyring": str(keyring)}),
                                               encoding="utf-8")
    return folder


@pytest.fixture
def two_pcs(tmp_path, monkeypatch):
    """A scan server on the lab PC; afterwards "this PC" is the office PC."""
    kr = tmp_path / "keyring"
    kr.mkdir()
    (kr / secure.POLICY_FILE).write_text('{"mode": "enforce", "modules": ["*"]}',
                                         encoding="utf-8")
    lab = _pc(tmp_path / "lab", kr, "lab-pc", LAB)
    office = _pc(tmp_path / "office", kr, "office-pc", host=socket.gethostname().lower())
    monkeypatch.setattr(secure, "_flipped", {})
    monkeypatch.setattr(ssh_route, "FIRST_PROXY_PORT", PROXY)
    monkeypatch.setenv("AALTOFLOW_SECURITY_DIR", str(lab))
    from scan_core.registry import build_sim_registry
    srv = ScanServer(host="0.0.0.0", cmd_port=CMD, pub_port=PUB,
                     registry=build_sim_registry(), data_dir=tmp_path / "data",
                     root=tmp_path)
    srv.start()
    monkeypatch.setenv("AALTOFLOW_SECURITY_DIR", str(office))
    yield tmp_path / "asked.txt"
    srv.stop()


def _ssh(log):
    p = subprocess.Popen([sys.executable, str(FAKE), str(PROXY), str(log)])
    assert wait(lambda: ssh_route.listening(PROXY))
    return p


def test_commands_and_status_go_through_ssh_encrypted(two_pcs):
    log = two_pcs
    ssh_route.set_route(LAB, "lab")
    c = ScanServerClient(LAB, CMD, PUB, timeout_ms=1500)
    ssh = None
    try:
        # the route is there but the connection is not: no answer, and above
        # all no silent detour straight to the PC
        with pytest.raises(TimeoutError):
            c.start()
        assert not probe(LAB, CMD)

        ssh = _ssh(log)
        assert wait(lambda: probe(LAB, CMD))
        assert c.start()["state"] == "idle"
        # a frame that came over PUB/SUB, not the status start() asked for
        t0 = c._status_t
        assert wait(lambda: c._status_t > t0)
        asked = set(log.read_text().split())
        assert asked == {f"{LAB}:{CMD}", f"{LAB}:{PUB}"}

        # the SSH connection drops and comes back: the client carries on by itself
        ssh.kill()
        ssh.wait()
        assert wait(lambda: c.status_age() > 2.0)
        ssh = _ssh(log)
        assert wait(lambda: c.status_age() < 1.0)
    finally:
        c.close()
        if ssh is not None:
            ssh.kill()
            ssh.wait()


def test_without_a_route_nothing_changes(two_pcs):
    c = ScanServerClient(LAB, CMD, PUB, timeout_ms=3000)
    try:
        assert c.start()["state"] == "idle"
        assert not two_pcs.exists()
    finally:
        c.close()
