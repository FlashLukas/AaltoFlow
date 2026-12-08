"""AI access (suite_common.ai_access): the level fails closed, settings are
stored with this PC's other choices, and Claude Desktop's configuration keeps
every other server when ours is added or removed."""

from __future__ import annotations

import json

from suite_common import ai_access as AI


def test_never_set_means_off_and_an_unknown_level_means_off(tmp_path):
    s = AI.load(tmp_path)
    assert s.level == "off" and not s.allows("read")
    assert AI.from_dict({"level": "RUN"}).level == "off"         # a typo never grants more
    assert AI.from_dict({"level": "admin"}).level == "off"
    assert AI.from_dict("garbage").level == "off"


def test_levels_include_the_ones_before_them():
    run = AI.from_dict({"level": "run"})
    assert run.allows("read") and run.allows("propose") and run.allows("run")
    prop = AI.from_dict({"level": "propose"})
    assert prop.allows("read") and prop.allows("propose") and not prop.allows("run")
    read = AI.from_dict({"level": "read"})
    assert read.allows("read") and not read.allows("propose")
    assert not read.allows("off") and not read.allows("bogus")


def test_settings_round_trip_and_odd_values_fall_back(tmp_path):
    AI.save(AI.AccessSettings(level="propose", server="lab-pc:5551", max_points=500,
                              max_scans=2, recipe_dirs=["D:/recipes"]), tmp_path)
    s = AI.load(tmp_path)
    assert (s.level, s.server, s.max_points, s.max_scans, s.recipe_dirs) == \
        ("propose", "lab-pc:5551", 500, 2, ["D:/recipes"])
    # stored under "settings", next to this PC's other choices
    data = json.loads((tmp_path / "suite_local.json").read_text("utf-8"))
    assert data["settings"]["ai_access"]["level"] == "propose"
    odd = AI.from_dict({"level": "read", "max_points": "many", "max_scans": -4,
                        "recipe_dirs": "not a list"})
    assert odd.max_points == AI.DEFAULT_MAX_POINTS and odd.max_scans == 1
    assert odd.recipe_dirs == []


def test_the_entry_starts_this_suites_server(tmp_path):
    (tmp_path / "scan-core" / "scripts").mkdir(parents=True)
    e = AI.server_entry(tmp_path)
    assert e["env"]["AALTOFLOW_ROOT"] == str(tmp_path.resolve())
    assert e["args"][-1].endswith("run_mcp.py")
    # no .venv yet: through uv in scan-core
    assert "--project" in e["args"]
    py = tmp_path / "scan-core" / ".venv" / "bin" / "python"
    py.parent.mkdir(parents=True)
    py.write_text("")
    e = AI.server_entry(tmp_path)
    assert e["command"] == str(py) and len(e["args"]) == 1
    cmd = AI.claude_code_command(tmp_path)
    # the name BEFORE -e: -e is variadic and would swallow a name after it
    assert cmd.startswith(f"claude mcp add --scope user {AI.SERVER_NAME} -e AALTOFLOW_ROOT=")
    assert cmd.index(f" {AI.SERVER_NAME} ") < cmd.index(" -e ") < cmd.index(" -- ")


def test_install_keeps_other_servers_and_remove_takes_only_ours(tmp_path):
    cfg = tmp_path / "Claude" / "claude_desktop_config.json"
    cfg.parent.mkdir()
    cfg.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}},
                               "theme": "dark"}), encoding="utf-8")
    assert AI.desktop_status(tmp_path, cfg) == "absent"
    AI.install_desktop(tmp_path, cfg)
    data = json.loads(cfg.read_text("utf-8"))
    assert data["theme"] == "dark" and data["mcpServers"]["other"] == {"command": "x"}
    assert data["mcpServers"]["aaltoflow"] == AI.server_entry(tmp_path)
    assert AI.desktop_status(tmp_path, cfg) == "current"
    assert AI.desktop_status(tmp_path / "elsewhere", cfg) == "different"
    # the file as it was before, kept once
    assert json.loads((cfg.parent / (cfg.name + ".before-aaltoflow")).read_text("utf-8")) \
        == {"mcpServers": {"other": {"command": "x"}}, "theme": "dark"}
    assert AI.remove_desktop(cfg) is True
    assert json.loads(cfg.read_text("utf-8"))["mcpServers"] == {"other": {"command": "x"}}
    assert AI.remove_desktop(cfg) is False


def test_a_missing_config_is_created_and_a_broken_one_is_never_overwritten(tmp_path):
    cfg = tmp_path / "new" / "claude_desktop_config.json"
    AI.install_desktop(tmp_path, cfg)
    assert "aaltoflow" in json.loads(cfg.read_text("utf-8"))["mcpServers"]
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert AI.desktop_status(tmp_path, bad) == "unreadable"
    try:
        AI.install_desktop(tmp_path, bad)
    except AI.ConfigError as exc:
        assert "not valid JSON" in str(exc)
    else:
        raise AssertionError("a broken file must not be overwritten")
    assert bad.read_text("utf-8") == "{not json"


def test_windows_store_app_private_copy_only_when_it_exists(tmp_path, monkeypatch):
    # gotcha #49: the Claude desktop app (MSIX) reads its PRIVATE copy once it
    # has one, else the real %APPDATA% file. A new private file would hide the
    # user's real configuration, so one is never created.
    monkeypatch.setattr(AI.sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    real = tmp_path / "Roaming" / "Claude" / "claude_desktop_config.json"
    private_dir = (tmp_path / "Local" / "Packages" / "Claude_pzs8sxrjxfjjc" / "LocalCache"
                   / "Roaming" / "Claude")
    private_dir.mkdir(parents=True)                 # the package folder, no file yet
    assert AI.desktop_config_path() == real
    (private_dir / "claude_desktop_config.json").write_text("{}", encoding="utf-8")
    assert AI.desktop_config_path() == private_dir / "claude_desktop_config.json"


def test_a_moved_security_folder_travels_with_the_entry(tmp_path, monkeypatch):
    monkeypatch.setenv("AALTOFLOW_SECURITY_DIR", str(tmp_path / "sec"))
    assert AI.server_entry(tmp_path)["env"]["AALTOFLOW_SECURITY_DIR"] == str(tmp_path / "sec")
    monkeypatch.delenv("AALTOFLOW_SECURITY_DIR")
    assert "AALTOFLOW_SECURITY_DIR" not in AI.server_entry(tmp_path)["env"]
