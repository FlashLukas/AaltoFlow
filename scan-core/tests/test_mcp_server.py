"""The MCP server (scan_core/mcp_server.py): the lab's scan server as tools for
an AI assistant. Offline: a simulated scan server on scratch ports.

What must hold:
* the protocol: initialize / ping / tools/list / tools/call over stdio lines,
  notifications never answered, errors as JSON-RPC errors;
* the ACCESS LEVEL from Mission Control is read at every call and fails closed;
* the assistant's own limits (points, scans per request);
* it never names a file on the lab PC: file axes only from the allowed
  folders (values put in), an action's folder refused -- also when the scan
  server runs on the same PC and would trust it;
* drafts never overwrite; submissions carry who did them; control still wins.
"""

from __future__ import annotations

import io
import json
import time
from pathlib import Path

import pytest

pytest.importorskip("zmq")

from suite_common.ai_access import AccessSettings                 # noqa: E402
from scan_core.mcp_server import (AGENT_NAME, PROTOCOL_VERSIONS,  # noqa: E402
                                  LabTools, McpServer)
from scan_core.scan_server_client import ScanServerClient          # noqa: E402

from test_scan_server import (OTHER_PC, fast_polls, raw, server,   # noqa: E402,F401
                              wait_for)


def _tools(tmp_path, srv=None, level="read", **kw):
    """LabTools on a scratch root, pointed at `srv`; the settings object is
    returned too -- changing it changes the next call (as Mission Control's
    file does)."""
    s = AccessSettings(level=level, drafts_dir=str(tmp_path / "drafts"), **kw)
    if srv is not None:
        s.server = f"127.0.0.1:{srv.cmd_port}"
    t = LabTools(root=tmp_path, settings_fn=lambda: s,
                 client_factory=lambda h, c, p: ScanServerClient(
                     h, c, p, timeout_ms=4000, kind="script", name=AGENT_NAME))
    return t, s


def call(t, _tool, **args):
    """tools/call through the protocol -> (text, is_error)."""
    r = McpServer(t, log=lambda _: None).handle(
        {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
         "params": {"name": _tool, "arguments": args}})
    res = r["result"]
    return res["content"][0]["text"], res["isError"]


def ok(t, _tool, **args):
    text, err = call(t, _tool, **args)
    assert not err, text
    try:
        return json.loads(text)
    except ValueError:
        return text


def recipe(num=5, **extra):
    d = {"name": "ai_map", "axes": [{"type": "linear", "param": "field",
                                     "start": 0, "stop": 50, "num": num}],
         "detectors": ["lockin_r"]}
    d.update(extra)
    return d


@pytest.fixture
def tools():
    made = []

    def make(*a, **kw):
        t, s = _tools(*a, **kw)
        made.append(t)
        return t, s
    yield make
    for t in made:
        t.close()


# ───────────────────────────────── the protocol ───────────────────────────────

def test_initialize_ping_list_and_errors(tmp_path):
    t, _ = _tools(tmp_path)
    srv = McpServer(t, log=lambda _: None)
    r = srv.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                               "clientInfo": {"name": "test", "version": "1"}}})
    res = r["result"]
    assert res["protocolVersion"] == "2025-06-18"
    assert res["capabilities"] == {"tools": {"listChanged": False}}
    assert res["serverInfo"]["name"] == "aaltoflow" and "DATA" in res["instructions"]
    # a version we do not know: our newest, the client decides
    r = srv.handle({"jsonrpc": "2.0", "id": 2, "method": "initialize",
                    "params": {"protocolVersion": "1999-01-01"}})
    assert r["result"]["protocolVersion"] == PROTOCOL_VERSIONS[0]
    assert srv.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert srv.handle({"jsonrpc": "2.0", "id": 3, "method": "ping"})["result"] == {}
    tools = srv.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/list"})["result"]["tools"]
    names = {x["name"] for x in tools}
    assert {"lab_status", "list_parameters", "validate_scan", "save_draft",
            "submit_scans", "scan_control", "read_measurement"} <= names
    sub = next(x for x in tools if x["name"] == "submit_scans")
    assert sub["annotations"]["destructiveHint"] is True and "'run'" in sub["description"]
    assert next(x for x in tools if x["name"] == "lab_status")["annotations"]["readOnlyHint"]
    # nothing that takes control, changes a config or stops a service
    assert not names & {"take_control", "set_config", "shutdown", "clear_fault"}
    assert srv.handle({"jsonrpc": "2.0", "id": 5, "method": "nope"})["error"]["code"] == -32601
    r = srv.handle({"jsonrpc": "2.0", "id": 6, "method": "tools/call",
                    "params": {"name": "rm_rf", "arguments": {}}})
    assert r["error"]["code"] == -32602


def test_serve_reads_lines_and_writes_only_protocol(tmp_path):
    t, _ = _tools(tmp_path)
    inp = io.BytesIO(b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n\nnot json\n'
                     b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
    out = io.BytesIO()
    McpServer(t, log=lambda _: None).serve(inp, out)
    lines = out.getvalue().decode("ascii").splitlines()
    assert [json.loads(x).get("result", json.loads(x).get("error", {}).get("code"))
            for x in lines] == [{}, -32700]


# ──────────────────────────────── access levels ───────────────────────────────

def test_off_refuses_everything_and_the_level_is_read_at_every_call(tmp_path):
    t, s = _tools(tmp_path, level="off")
    text, err = call(t, "scan_definition_help")
    assert err and "OFF" in text and "Mission Control" in text
    s.level = "read"                               # a person switched it on
    text, err = call(t, "scan_definition_help")
    assert not err and "axes" in text
    text, err = call(t, "save_draft", recipe=recipe())
    assert err and "'propose'" in text
    text, err = call(t, "submit_scans", scans=[{"recipe": recipe()}])
    assert err and "'run'" in text
    s.level = "off"                                # ... and off again: at once
    assert call(t, "scan_definition_help")[1]


def test_no_scan_server_says_how_to_start_one(tmp_path):
    t, s = _tools(tmp_path)
    s.server = "127.0.0.1:1"                       # nobody there
    t.client_factory = lambda h, c, p: ScanServerClient(h, c, p, timeout_ms=300)
    text, err = call(t, "lab_status")
    assert err and "Mission Control" in text and "127.0.0.1:1" in text


# ─────────────────────────── reading the scan server ──────────────────────────

def test_status_parameters_and_validation(server, tools, tmp_path):
    srv = server()
    t, s = tools(tmp_path, srv)
    st = ok(t, "lab_status")
    assert st["state"] == "idle" and st["ai_access"]["level"] == "read"
    p = ok(t, "list_parameters", kind="settable", text="field")
    field = next(r for r in p["parameters"] if r["id"] == "field")
    assert field["unit"] == "mT" and field["limits"] == [-200, 200]
    assert ok(t, "describe_parameter", id="field")["kind"] == "settable"
    assert call(t, "describe_parameter", id="nope")[1]

    v = ok(t, "validate_scan", recipe=recipe(num=7))
    assert v["valid"] and v["n_points"] == 7 and v["dims"][0]["sets"] == ["field"]
    # YAML text works too
    v = ok(t, "validate_scan", recipe="name: y\naxes: [{type: linear, param: field, "
                                      "start: 0, stop: 1, num: 3}]\ndetectors: [lockin_r]")
    assert v["valid"] and v["n_points"] == 3
    # beyond the instrument's limit: the server's registry says so
    v = ok(t, "validate_scan", recipe=recipe(axes=[{"type": "linear", "param": "field",
                                                    "start": 0, "stop": 900, "num": 3}]))
    assert not v["valid"] and any("field" in x for x in v["problems"])
    # beyond the assistant's own limit
    s.max_points = 4
    v = ok(t, "validate_scan", recipe=recipe(num=7))
    assert not v["valid"] and "Mission Control" in v["problems"][-1]


def test_help_texts_travel_to_the_assistant(server, tools, tmp_path):
    from scan_core import build_sim_registry
    reg = build_sim_registry()
    reg.get("field").help = "Field at the sample, mT (live readback of the Hall probe)"
    srv = server(registry=reg)
    t, _ = tools(tmp_path, srv)
    p = ok(t, "list_parameters", module="", text="hall probe")
    assert [r["id"] for r in p["parameters"]] == ["field"]


# ──────────────────────────────── files on this PC ────────────────────────────

def test_definitions_are_read_only_from_the_allowed_folders(server, tools, tmp_path):
    srv = server()
    t, s = tools(tmp_path, srv)
    ex = tmp_path / "scan-core" / "recipes"
    ex.mkdir(parents=True)
    (ex / "values.txt").write_text("1\n2\n3\n", encoding="utf-8")
    (ex / "from_file.yaml").write_text(
        "name: ff\naxes: [{type: file, param: field, path: values.txt}]\n"
        "detectors: [lockin_r]\n", encoding="utf-8")
    secret = tmp_path / "private" / "secret.txt"
    secret.parent.mkdir()
    secret.write_text("4\n5\n", encoding="utf-8")

    files = ok(t, "list_scan_files")["folders"]
    assert "from_file.yaml" in files[0]["files"]
    # the file axis next to the definition: its values are put in
    loaded = ok(t, "load_scan_file", file="from_file.yaml")["scans"][0]
    ax = loaded["recipe"]["axes"][0]
    assert ax["type"] == "array" and ax["values"] == [1.0, 2.0, 3.0] and "path" not in ax
    assert ok(t, "validate_scan", file="from_file.yaml")["n_points"] == 3
    # outside the allowed folders: refused, however it is spelled
    for bad in (str(secret), "../../private/secret.txt", str(ex / ".." / ".." / "private"
                                                                / "secret.txt")):
        text, err = call(t, "load_scan_file", file=bad)
        assert err and "may read" in text, bad
    text, err = call(t, "validate_scan", recipe={
        "name": "x", "axes": [{"type": "file", "param": "field", "path": str(secret)}],
        "detectors": ["lockin_r"]})
    assert err and "values" in text
    # a folder Mission Control added is allowed
    s.recipe_dirs = [str(secret.parent)]
    v = ok(t, "validate_scan", recipe={
        "name": "x", "axes": [{"type": "file", "param": "field", "path": str(secret)}],
        "detectors": ["lockin_r"]})
    assert v["n_points"] == 2


def test_an_action_folder_is_refused_even_on_the_same_pc(server, tools, tmp_path):
    # the scan server runs HERE, so it would take the folder as its own PC's
    srv = server()
    t, _ = tools(tmp_path, srv, level="run")
    d = recipe(hooks=[{"when": "after_scan", "action": "call", "args": {"steps": [
        {"action": "camera.save_picture", "args": {"folder": r"\\somehost\share"}}]}}])
    for tool in ("validate_scan", "save_draft"):
        text, err = call(t, tool, recipe=d)
        assert err and "folder" in text, tool
    text, err = call(t, "submit_scans", scans=[{"recipe": d}])
    assert err and "folder" in text
    assert ok(t, "lab_status")["state"] == "idle"           # nothing ran


def test_a_draft_is_saved_never_overwritten_and_only_when_valid(server, tools, tmp_path):
    srv = server()
    t, _ = tools(tmp_path, srv, level="propose")
    a = ok(t, "save_draft", recipe=recipe(), name="plan A")
    b = ok(t, "save_draft", recipe=recipe(), name="plan A")
    assert a["saved"] != b["saved"]
    assert Path(a["saved"]).parent == tmp_path / "drafts" and a["n_points"] == 5
    from scan_core import Recipe
    r = Recipe.load(a["saved"])
    assert r.name == "plan A" and AGENT_NAME in r.comment
    text, err = call(t, "save_draft", recipe=recipe(detectors=["no_such_detector"]))
    assert err and "not saved" in text
    # a draft can be read back (the drafts folder is allowed)
    assert ok(t, "load_scan_file", file=Path(a["saved"]).name)["scans"][0]["name"] == "plan A"
    assert ok(t, "lab_status")["state"] == "idle"           # a draft never runs


# ─────────────────────────────────── running ──────────────────────────────────

def test_submit_runs_says_who_and_can_be_read_back(server, tools, tmp_path):
    srv = server()
    t, s = tools(tmp_path, srv, level="run")
    r = ok(t, "submit_scans", scans=[{"recipe": recipe(num=4)}],
           run_info={"sample": "S1", "operator": "anna"})
    assert r["submitted"] == ["ai_map"] and r["n_points_total"] == 4
    wait_for(lambda: not srv.status_payload()["busy"])
    q = ok(t, "get_queue")
    e = q["entries"][0]
    # the server says who started it (the queue card and the log show it)
    assert AGENT_NAME in q["started_by"] and e["result"] and "recipe" not in e
    # the file
    # the catalogue indexes in the background: the list may be empty at first
    # ("indexing": true), as it is for a suite's "Lab files..."
    files = wait_for(lambda: ok(t, "list_measurements")["files"])
    m = ok(t, "read_measurement", path=files[0]["path"])
    assert m["dims"] == {"field": 4} and m["variables"]["lockin_r"]["finite_points"] == 4
    assert len(m["variables"]["lockin_r"]["values"]) == 4
    assert m["attrs"]["sample"] == "S1" and m["attrs"]["submitted_via"] == AGENT_NAME
    assert m["definition"]["name"] == "ai_map"
    assert ok(t, "read_measurement", live=True)["dims"] == {"field": 4}
    assert ok(t, "get_log")["lines"]


def test_the_assistants_limits_and_a_busy_server(server, tools, tmp_path):
    from test_scan_server import slow_registry
    srv = server(registry=slow_registry(dwell=0.05))
    t, s = tools(tmp_path, srv, level="run", max_scans=2)
    text, err = call(t, "submit_scans", scans=[{"recipe": recipe()}] * 3)
    assert err and "may submit 2" in text
    s.max_points = 10
    text, err = call(t, "submit_scans", scans=[{"recipe": recipe(num=50)}])
    assert err and "nothing submitted" in text
    s.max_points = 1000
    long = recipe(num=200, detectors=["lockin_r", "slow"])
    ok(t, "submit_scans", scans=[{"recipe": long}])
    wait_for(lambda: srv.status_payload()["busy"])
    text, err = call(t, "submit_scans", scans=[{"recipe": recipe()}])
    assert err and "busy" in text
    r = ok(t, "submit_scans", scans=[{"recipe": recipe(), "name": "next one"}], when="queue")
    assert r["server_reply"]["added"]
    added = ok(t, "get_queue")["entries"][1]
    assert added["name"] == "next one" and AGENT_NAME in added["added_by"]
    qid = added["id"]
    ok(t, "edit_queue", action="remove", id=qid)
    assert len(ok(t, "get_queue")["entries"]) == 1
    ok(t, "scan_control", action="abort")
    wait_for(lambda: not srv.status_payload()["busy"])


def test_control_held_by_another_pc_wins(server, tools, tmp_path):
    srv = server()
    t, _ = tools(tmp_path, srv, level="run")
    assert raw(srv, {"cmd": "take_control", "client": OTHER_PC})["ok"]
    text, err = call(t, "submit_scans", scans=[{"recipe": recipe()}])
    assert err and "control" in text
    assert not srv.status_payload()["busy"]
