"""The AI access window (ai_access_window.py), offscreen, on a scratch suite
folder: the level is stored at once (and "run" only after a yes), limits and
folders are saved, Claude Desktop's entry is added and removed in a temporary
configuration file -- never the real one of the PC running the tests."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6 import QtWidgets  # noqa: E402

from suite_common import ai_access as AI  # noqa: E402


@pytest.fixture
def app():
    import theme
    theme.set_theme("dark")
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def _window(root, yes=True):
    import ai_access_window as W
    log, changed, asked = [], [], []
    dlg = W.AiAccessDialog(root=root, log=lambda m, level="info": log.append((level, m)),
                           on_change=lambda: changed.append(1))
    dlg.config_path = root / "Claude" / "claude_desktop_config.json"
    dlg.confirm = lambda title, text: asked.append(text) or yes
    dlg.refresh()
    return dlg, log, changed, asked


def test_opens_off_and_a_level_applies_at_once(app, tmp_path):
    dlg, log, changed, asked = _window(tmp_path)
    assert dlg.level_buttons["off"].isChecked()
    dlg.level_buttons["read"].setChecked(True)          # a click
    assert AI.load(tmp_path).level == "read" and changed and not asked
    assert "Read only" in dlg.msg.text()
    dlg.level_buttons["off"].setChecked(True)
    assert AI.load(tmp_path).level == "off"


def test_run_asks_first_and_a_no_keeps_the_old_level(app, tmp_path):
    dlg, _, _, asked = _window(tmp_path, yes=False)
    dlg.set_level("propose")
    dlg.level_buttons["run"].setChecked(True)
    assert asked and "START scans" in asked[0]
    assert AI.load(tmp_path).level == "propose"
    assert dlg.level_buttons["propose"].isChecked()     # the radio went back
    dlg.confirm = lambda t, x: True
    assert dlg.set_level("run") and AI.load(tmp_path).level == "run"


def test_limits_and_folders_are_saved(app, tmp_path):
    dlg, _, _, _ = _window(tmp_path)
    dlg.server.setText("lab-pc:5551")
    dlg.max_points.setValue(1234)
    dlg.max_scans.setValue(3)
    dlg.pick_dir = lambda title, start="": str(tmp_path / "recipes")
    dlg.add_dir()
    dlg.add_dir()                                       # the same folder once only
    assert dlg.save_limits()
    s = AI.load(tmp_path)
    assert (s.server, s.max_points, s.max_scans, s.recipe_dirs) == \
        ("lab-pc:5551", 1234, 3, [str(tmp_path / "recipes")])
    dlg.server.setText("lab-pc:port")
    assert not dlg.save_limits() and "host:port" in dlg.msg.text()


def test_claude_desktop_entry_is_added_and_removed(app, tmp_path):
    dlg, _, _, _ = _window(tmp_path)
    cfg = dlg.config_path
    assert "Not added" in dlg.desktop_state.text() and not dlg.btn_remove.isEnabled()
    assert dlg.add_desktop()
    entry = json.loads(cfg.read_text("utf-8"))["mcpServers"]["aaltoflow"]
    assert entry == AI.server_entry(tmp_path)
    assert dlg.desktop_state.text().startswith("Added") and dlg.btn_remove.isEnabled()
    assert dlg.remove_desktop()
    assert json.loads(cfg.read_text("utf-8"))["mcpServers"] == {}
    # a broken file is said, never overwritten
    cfg.write_text("{oops", encoding="utf-8")
    dlg.refresh()
    assert "not valid JSON" in dlg.desktop_state.text()
    assert not dlg.add_desktop() and cfg.read_text("utf-8") == "{oops"


def test_the_claude_code_command_is_offered(app, tmp_path):
    dlg, _, _, _ = _window(tmp_path)
    assert dlg.code_cmd.text().startswith("claude mcp add --scope user")
    assert "run_mcp.py" in dlg.code_cmd.text()
    dlg.copy_command()
    assert QtWidgets.QApplication.clipboard().text() == dlg.code_cmd.text()


def test_the_badge_follows_the_level(app, tmp_path):
    import ai_access_window as W
    lbl = QtWidgets.QLabel()
    W.style_badge(lbl, AI.AccessSettings(level="run"))
    assert lbl.text() == "AI: run scans"
    W.style_badge(lbl, AI.AccessSettings())
    assert lbl.text() == "AI: off"
