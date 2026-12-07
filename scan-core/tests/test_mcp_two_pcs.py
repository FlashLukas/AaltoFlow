"""The planned setup, with encryption ENFORCED: the scan server runs on the lab
PC, Claude Code (and so the MCP server it starts) on the office PC.

A small lab is built in a temp folder, as kim-control/tests/test_secure.py
does: a keyring with policy "enforce" for scanserver, and three "PCs" -- each
its own security folder (AALTOFLOW_SECURITY_DIR):

  lab      runs the scan server; in the keyring; may act as a machine
  office   runs the MCP server; in the keyring; NOT a machine
  stranger has a key, but it is not in the keyring

The office reaches the lab through 127.0.0.2, which the keyring lists as one
of the lab's addresses (127.0.0.1 would mean "this PC").
"""

from __future__ import annotations

import json

import pytest

pytest.importorskip("zmq")

from suite_common import secure                                    # noqa: E402
from suite_common.ai_access import AccessSettings                  # noqa: E402
from scan_core.mcp_server import AGENT_NAME, LabTools              # noqa: E402
from scan_core.scan_server import ScanServer                       # noqa: E402
from scan_core.scan_server_client import ScanServerClient, ScanServerError  # noqa: E402

from test_mcp_server import call, ok, recipe                       # noqa: E402
from test_scan_server import free_ports, slow_registry, wait_for   # noqa: E402

TO_LAB = "127.0.0.2"

#: How long a client here waits for an answer: the MCP server's own (LabTools.
#: _default_client), not a shorter one. Until 2026-12-07 these clients waited
#: 2.5 s, and the first test failed once in a full suite run (11 min, ~1500
#: tests before it, a busy PC) while passing every time alone and 8 of 8
#: under 20 busy processes. Nothing here measures speed: a request that took
#: longer than 2.5 s there failed a test about encryption and routing.
ANSWER_MS = 8000
#: ...except where NO answer is the expected result (a PC not in the
#: keyring): there the wait is the test's duration, so it stays short.
NO_ANSWER_MS = 2500


def _pc(folder, keyring, name, *, machine=False, addresses=(), in_keyring=True,
        host=None):
    folder.mkdir(parents=True)
    public, secret = secure.new_keypair()
    meta = {"pc": name, "host": host or name, "machine": "yes" if machine else "no"}
    if addresses:
        meta["addresses"] = " ".join(addresses)
    secure.write_cert(folder / secure.OWN_PUBLIC, public, meta=meta)
    secure.write_cert(folder / secure.OWN_SECRET, public, secret, meta=meta)
    if in_keyring:
        secure.write_cert(keyring / f"{name}.key", public, meta=meta)
    (folder / secure.SETTINGS_FILE).write_text(json.dumps({"keyring": str(keyring)}),
                                               encoding="utf-8")
    return folder


@pytest.fixture
def lab(tmp_path, monkeypatch):
    kr = tmp_path / "keyring"
    kr.mkdir()
    # the office PC carries this machine's real name: the MCP server's client
    # identity says "user@<this PC>", and the guard checks it against the key
    pcs = {"lab": _pc(tmp_path / "lab", kr, "lab-pc", machine=True, addresses=(TO_LAB,)),
           "office": _pc(tmp_path / "office", kr, "office-pc",
                         host=secure.this_pc_name()),
           "stranger": _pc(tmp_path / "stranger", kr, "stranger-pc", in_keyring=False,
                           host=secure.this_pc_name())}
    (kr / secure.POLICY_FILE).write_text(
        json.dumps({"mode": "enforce", "modules": ["scanserver"]}), encoding="utf-8")
    monkeypatch.setattr(secure, "RELOAD_S", 0.0)
    monkeypatch.setattr(secure, "_flipped", {})

    def on(pc):
        monkeypatch.setenv("AALTOFLOW_SECURITY_DIR", str(pcs[pc]))

    on("lab")
    cmd, pub = free_ports()
    srv = ScanServer(host="0.0.0.0", cmd_port=cmd, pub_port=pub,
                     registry=slow_registry(dwell=0.01), data_dir=tmp_path / "data",
                     echo=False, live_every_s=0.2, status_hz=10.0)
    srv.start()
    srv.on = on
    made = []

    def office_tools(level="run", pc="office", timeout_ms=ANSWER_MS):
        on(pc)
        s = AccessSettings(level=level, server=f"{TO_LAB}:{cmd}",
                           drafts_dir=str(tmp_path / "drafts"))
        t = LabTools(root=tmp_path, settings_fn=lambda: s,
                     client_factory=lambda h, c, p: ScanServerClient(
                         h, c, p, timeout_ms=timeout_ms, kind="script", name=AGENT_NAME))
        made.append(t)
        return t
    srv.office_tools = office_tools
    yield srv
    for t in made:
        t.close()
    srv.stop()


def test_the_office_assistant_runs_a_scan_on_the_lab_pc_encrypted(lab):
    assert lab._guard is not None and lab._guard.mode == "enforce"
    t = lab.office_tools()
    st = ok(t, "lab_status")
    assert st["state"] == "idle" and st["pc"]
    assert any(p["id"] == "field" for p in ok(t, "list_parameters")["parameters"])
    ok(t, "submit_scans", scans=[{"recipe": recipe(num=4)}], run_info={"sample": "S7"})
    wait_for(lambda: not lab.status_payload()["busy"])
    q = ok(t, "get_queue")
    assert AGENT_NAME in q["started_by"] and q["entries"][0]["result"]
    # the file stays on the lab PC; the office reads it over the encrypted link
    files = wait_for(lambda: ok(t, "list_measurements")["files"])
    m = ok(t, "read_measurement", path=files[0]["path"])
    assert m["dims"] == {"field": 4} and m["attrs"]["sample"] == "S7"


def test_the_lab_pc_refuses_a_folder_even_if_the_assistant_side_is_bypassed(lab):
    # Claude Code has a shell: it could skip the MCP server and talk to the
    # scan server itself. The lab PC's own check still refuses the folder.
    lab.on("office")
    c = ScanServerClient(TO_LAB, lab.cmd_port, lab.pub_port, timeout_ms=ANSWER_MS,
                         kind="script", name="a hand-made client")
    try:
        c.start()
        d = recipe(hooks=[{"when": "after_scan", "action": "call", "args": {"steps": [
            {"action": "camera.save_picture", "args": {"folder": r"\\somehost\share"}}]}}])
        with pytest.raises(ScanServerError) as err:
            c.submit(d)
        assert err.value.refused == "own_pc"
        # ... and the office PC may not pose as a machine (it is not one)
        c.identity["kind"] = "machine"
        with pytest.raises(ScanServerError) as err:
            c.command("status")
        assert err.value.refused == "security"
    finally:
        c.close()
    assert not lab.status_payload()["busy"]


def test_a_person_holding_control_on_the_lab_pc_blocks_the_assistant(lab):
    lab.on("lab")
    person = ScanServerClient("127.0.0.1", lab.cmd_port, lab.pub_port, timeout_ms=ANSWER_MS,
                              kind="gui", name="measurement suite")
    person.identity["host"] = "anna@lab-pc"      # the lab PC's name, as its key says
    try:
        person.start()
        person.take_control()
        t = lab.office_tools()
        assert ok(t, "lab_status")["control"]["holder"]["name"] == "measurement suite"
        text, err = call(t, "submit_scans", scans=[{"recipe": recipe()}])
        assert err and "control" in text
        assert not lab.status_payload()["busy"]
        # Abort is a safety verb: the person's, always; and the assistant at
        # "run" level may still stop a scan (never start one) while blocked
        person.release_control()
        ok(t, "submit_scans", scans=[{"recipe": recipe(num=300)}])
        wait_for(lambda: lab.status_payload()["busy"])
        person.take_control()
        ok(t, "scan_control", action="abort")
        wait_for(lambda: not lab.status_payload()["busy"])
    finally:
        person.close()


def test_a_pc_that_is_not_in_the_keyring_gets_no_answer(lab):
    t = lab.office_tools(pc="stranger", timeout_ms=NO_ANSWER_MS)
    text, err = call(t, "lab_status")
    assert err and "no scan server answers" in text
