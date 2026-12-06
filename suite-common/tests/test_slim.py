"""slim.py / tools/pick_modules.py: a git copy with only the modules a PC needs.

Each test builds a tiny suite as a git repository in a temp folder (the
suite's folders, a catalog.json, three modules) and clones it the way the
install manual says (--sparse). Offline: git only, no network.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from suite_common import slim

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")

ROOT = Path(__file__).resolve().parents[2]

MODULES = [("magnet", "field", 5555), ("lockin", "detector", 5557),
           ("stage", "motion", 5559)]


def _git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t",
                    *args], check=True, capture_output=True)


@pytest.fixture
def origin(tmp_path):
    o = tmp_path / "origin"
    for d in slim.BASE + ("docs",):
        (o / d).mkdir(parents=True)
        (o / d / "README.md").write_text(d, encoding="utf-8")
    entries = []
    for key, cat, cmd in MODULES:
        d = o / "modules" / cat / f"{key}-control"
        d.mkdir(parents=True)
        (d / "module.toml").write_text(f'[module]\nkey = "{key}"\n', encoding="utf-8")
        entries.append({"key": key, "category": cat, "folder": f"{key}-control",
                        "name": key.title(), "ports": {"cmd": cmd, "pub": cmd + 1}})
    (o / "catalog.json").write_text(json.dumps({"modules": entries}), encoding="utf-8")
    (o / "README.md").write_text("top", encoding="utf-8")
    _git(o, "init", "-q")
    _git(o, "add", "-A")
    _git(o, "commit", "-q", "-m", "suite")
    return o


def _clone(origin, dest, sparse=True):
    subprocess.run(["git", "clone", "-q", *(["--sparse"] if sparse else []),
                    str(origin), str(dest)], check=True, capture_output=True)
    return dest


def here(root):
    return sorted(k for k, v in slim.present(root).items() if v)


def test_a_sparse_clone_gets_the_suite_and_only_the_modules_asked_for(origin, tmp_path):
    pc = _clone(origin, tmp_path / "pc")
    assert slim.is_slim(pc) and here(pc) == []
    assert (pc / "catalog.json").is_file()            # top-level files always come
    slim.choose(pc, add=["magnet", "LOCKIN"])         # case does not matter
    assert here(pc) == ["lockin", "magnet"]
    assert all((pc / b).is_dir() for b in slim.BASE)
    assert not (pc / "docs").exists()
    slim.choose(pc, add=["stage-control", "docs"])    # a folder name, an extra
    assert here(pc) == ["lockin", "magnet", "stage"] and (pc / "docs").is_dir()


def test_remove_keeps_the_rigs_own_files_and_only_replaces(origin, tmp_path):
    pc = _clone(origin, tmp_path / "pc")
    slim.choose(pc, add=["magnet", "lockin", "docs"])
    ini = pc / "modules" / "field" / "magnet-control" / "magnet_local.ini"
    ini.write_text("[x]\n", encoding="utf-8")         # untracked: the rig's settings
    slim.choose(pc, remove=["magnet"])
    assert here(pc) == ["lockin"]
    assert ini.read_text(encoding="utf-8") == "[x]\n"
    slim.choose(pc, add=["stage"], start=True)        # "only these"
    assert here(pc) == ["stage"] and not (pc / "docs").exists()


def test_a_full_copy_is_not_made_slim_by_accident(origin, tmp_path):
    pc = _clone(origin, tmp_path / "pc", sparse=False)
    assert not slim.is_slim(pc) and here(pc) == ["lockin", "magnet", "stage"]
    with pytest.raises(slim.SlimError, match="every module already"):
        slim.choose(pc, add=["magnet"])
    assert here(pc) == ["lockin", "magnet", "stage"]
    slim.choose(pc, add=["magnet"], start=True)
    assert here(pc) == ["magnet"]
    slim.full(pc)
    assert here(pc) == ["lockin", "magnet", "stage"] and not slim.is_slim(pc)


def test_unknown_names_change_nothing(origin, tmp_path):
    pc = _clone(origin, tmp_path / "pc")
    slim.choose(pc, add=["magnet"])
    with pytest.raises(slim.SlimError, match="nonsense"):
        slim.choose(pc, add=["lockin", "nonsense"])
    with pytest.raises(slim.SlimError):
        slim.choose(pc, remove=["scan-core"])         # the suite itself stays
    assert here(pc) == ["magnet"]


def test_not_a_git_copy_says_so(tmp_path):
    (tmp_path / "catalog.json").write_text('{"modules": []}', encoding="utf-8")
    assert not slim.is_slim(tmp_path)
    with pytest.raises(slim.SlimError, match="not a git copy"):
        slim.choose(tmp_path, add=["x"])


def _tool(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_a_new_module_never_takes_the_ports_of_one_not_checked_out(origin, tmp_path):
    pc = _clone(origin, tmp_path / "pc")
    slim.choose(pc, add=["magnet"])
    # only magnet (5555) is on disk; lockin and stage hold 5557 and 5559
    assert _tool("new_module").next_free_ports(pc) == (5561, 5562)


def test_the_tools_refuse_what_a_slim_copy_cannot_do(origin, tmp_path, capsys):
    pc = _clone(origin, tmp_path / "pc")
    assert _tool("new_module").main(["probe", "--root", str(pc)]) == 2
    assert "full copy" in capsys.readouterr().out
    pick = _tool("pick_modules")
    assert pick.main(["add", "lockin", "--root", str(pc)]) == 0
    assert "added   lockin" in capsys.readouterr().out
    assert pick.main(["--root", str(pc)]) == 0
    out = capsys.readouterr().out
    assert "[x] lockin" in out and "[ ] stage" in out and "5559/5560" in out
