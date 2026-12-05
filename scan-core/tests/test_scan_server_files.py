"""A scan definition from ANOTHER PC may not read files on the server's PC
(security review 2026-11-26); the client puts a file axis's values in itself."""

from __future__ import annotations

from scan_core.scan_server import ScanServer, recipe_file_refs
from scan_core.scan_server_client import inline_files


def _recipe(path):
    return {"name": "t", "axes": [{"type": "file", "param": "field", "path": str(path)}],
            "detectors": ["lockin_r"]}


def test_file_references_are_found():
    assert recipe_file_refs(_recipe("C:/secret.txt"))
    assert recipe_file_refs({"axes": [{"type": "zip", "members": [
        {"param": "a", "path": "x.txt"}]}]})
    assert recipe_file_refs({"axes": [], "scout": {"from": "mask.png"}})
    assert not recipe_file_refs({"axes": [{"type": "linear", "param": "f",
                                           "start": 0, "stop": 1, "num": 3}]})


def test_a_definition_from_another_pc_that_reads_a_file_is_refused(tmp_path):
    f = tmp_path / "values.txt"
    f.write_text("1\n2\n3\n", encoding="utf-8")
    r = ScanServer._parse_entries([{"recipe": _recipe(f)}], {}, remote=True)
    assert isinstance(r, dict) and r["refused"] == "own_pc"
    ok = ScanServer._parse_entries([{"recipe": _recipe(f)}], {}, remote=False)
    assert isinstance(ok, list)                    # the own PC: as before


def test_the_client_puts_the_values_in(tmp_path):
    f = tmp_path / "values.txt"
    f.write_text("1\n2\n3.5\n", encoding="utf-8")
    d = inline_files(_recipe(f))
    ax = d["axes"][0]
    assert "path" not in ax and ax["type"] == "array" and ax["values"] == [1.0, 2.0, 3.5]
    assert not recipe_file_refs(d)
    assert isinstance(ScanServer._parse_entries([{"recipe": d}], {}, remote=True), list)


# ---- action arguments (2026-12-05) -------------------------------------------
# The scan server sends a routine's actions to the modules with ITS OWN PC's
# key, so a module takes a folder in them as coming from its own PC. A
# definition from another PC must therefore not carry one (camera's
# save_picture would create any folder, a network share included, and write
# into it).

def _with_step(step, when="after_point"):
    return {"name": "t", "detectors": ["lockin_r"],
            "axes": [{"type": "linear", "param": "field", "start": 0, "stop": 1, "num": 3}],
            "hooks": [{"when": when, "action": "call", "args": {"steps": [step]}}]}


def test_an_action_folder_or_address_from_another_pc_is_found():
    for args in ({"folder": "C:/Users/someone/Startup"},
                 {"folder": r"\\somehost\share"},
                 {"out_dir": "D:/x"},
                 {"camera_host": "10.0.0.9"},
                 {"endpoint": "tcp://10.0.0.9:5569"},
                 {"filename": "x.png"}):
        refs = recipe_file_refs(_with_step({"action": "camera.save_picture", "args": args}))
        assert refs and "camera.save_picture" in refs[0], args
    # the same as a hook of its own (not inside a routine)
    d = _with_step({"set": {"field": 0}})
    d["hooks"].append({"when": "after_scan", "action": "camera.save_picture",
                       "args": {"folder": "C:/elsewhere"}})
    assert recipe_file_refs(d)


def test_defaults_and_the_data_dir_placeholder_pass():
    for args in ({}, {"folder": ""}, {"folder": "{data_dir}"},
                 {"folder": " {data_dir} ", "name": "{data_stem}_{moment}_camera"},
                 {"name": "C:/not/a/path/arg"}, {"ix": 2}):
        assert not recipe_file_refs(_with_step({"action": "camera.save_picture",
                                                "args": args})), args
    # "{data_dir}/.." would leave the data folder again
    assert recipe_file_refs(_with_step({"action": "camera.save_picture",
                                        "args": {"folder": "{data_dir}/../.."}}))
    # the routine's own `call` args (set / steps) are not an action's arguments
    assert not recipe_file_refs(_with_step({"set": {"field": 0}}))


def test_the_server_refuses_it_from_another_pc_only():
    d = _with_step({"action": "camera.save_picture", "args": {"folder": "C:/x"}})
    r = ScanServer._parse_entries([{"recipe": d}], {}, remote=True)
    assert isinstance(r, dict) and r["refused"] == "own_pc"
    assert "folder" in r["error"]
    assert isinstance(ScanServer._parse_entries([{"recipe": d}], {}, remote=False), list)
