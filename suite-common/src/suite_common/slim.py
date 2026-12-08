"""A slim git install: only the modules THIS PC needs.

Lukas, 2026-12-06: "when you install AaltoFlow on a PC, it downloads the whole
repo with 100 instruments. It would make sense to install only the
necessary." The repository stays ONE repository (the shared files --
control.py, hwlock.py, secure.py -- are byte-identical copies that change
together, and check_modules.py compares them); a PC simply checks out part
of it, with git's own *sparse checkout*:

* always: the suite's own folders (BASE) and the files in the top folder,
  catalog.json included;
* plus the module folders asked for (modules/<category>/<folder>), by key
  ("hf2"), folder name ("hf2-control") or, for the docs, "docs" etc.

With a *partial clone* (``git clone --filter=blob:none --sparse``) git does
not even download the files of the modules left out -- nor the videos and
manuals in docs/ -- so a lab PC fetches a few MB instead of the whole history
of every module. ``git pull`` keeps working as before and updates exactly
the folders that are there.

Ports: each module's DEFAULT ports are in its module.toml AND in the
top-level catalog.json, which every slim copy has (tools/new_module.py and
make_catalog.py read the catalog, so a new module's default never repeats one
left out of this copy). Where a module really listens is chosen by each PC at
its first start, from the PC's port range (modules.claim_ports): another PC
learns it from the scan server, not from the default.

The logic is here so Mission Control (Add module > "From this repository")
and tools/pick_modules.py do the same thing. It only runs git; it never
deletes anything itself. Removing a module takes away git's files, and git
leaves the untracked ones -- the rig's .ini, calibrations, the .venv -- where
they are.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from .catalog import CATALOG_FILE
from .modules import MODULES_DIR

#: The suite's own folders: every slim copy has them. (The top folder's own
#: files -- README, catalog.json, ... -- come along anyway in git's "cone" mode.)
BASE = ("suite-common", "scan-core", "mission-control", "tools", "installer")

#: Top folders that are not needed to run the lab, but may be added by name.
#: docs/ holds the manuals AND the demo videos (~30 MB); front-panels/ the
#: screenshots; spikes/ old experiments.
EXTRAS = ("docs", "front-panels", "spikes")


class SlimError(RuntimeError):
    """What went wrong, in words a person can act on."""


def _git(root: Path, *args: str, check: bool = True) -> str:
    try:
        r = subprocess.run(["git", "-C", str(root), *args], capture_output=True,
                           text=True, encoding="utf-8", errors="replace")
    except FileNotFoundError:
        raise SlimError("git is not installed (or not on PATH)") from None
    if check and r.returncode != 0:
        text = (r.stderr or r.stdout).strip()
        raise SlimError(f"git {' '.join(args)} failed: {text}")
    return r.stdout


def is_git(root: Path) -> bool:
    """True when `root` is a git working copy (Setup.exe installs are not)."""
    return (Path(root) / ".git").exists()


def is_slim(root: Path) -> bool:
    """True when `root` is a git copy that checks out only part of the suite."""
    if not is_git(root):
        return False
    out = _git(root, "config", "--bool", "core.sparseCheckout", check=False)
    return out.strip() == "true"


def catalog_modules(root: Path) -> list[dict]:
    """Every module of the suite, from the top-level catalog.json -- also the
    ones that are not checked out (which is the point)."""
    f = Path(root) / CATALOG_FILE
    try:
        doc = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SlimError(f"cannot read {CATALOG_FILE}: {exc}") from None
    return [e for e in doc.get("modules", []) if e.get("key") and e.get("folder")]


def module_path(entry: dict) -> str:
    """Where a catalog entry lives in the repository (posix, relative)."""
    return f"{MODULES_DIR}/{entry.get('category') or 'other'}/{entry['folder']}"


def resolve(root: Path, names) -> list[str]:
    """Folders (relative, posix) for module keys, module folder names or EXTRAS.
    Case does not matter. Raises SlimError naming what it does not know."""
    known: dict[str, str] = {}
    for e in catalog_modules(root):
        for alias in (e["key"], e["folder"]):
            known[alias.lower()] = module_path(e)
    for x in EXTRAS:
        known[x] = x
    out, unknown = [], []
    for n in names:
        p = known.get(str(n).strip().lower())
        if p is None:
            unknown.append(str(n))
        elif p not in out:
            out.append(p)
    if unknown:
        raise SlimError(f"not a module of the suite: {', '.join(unknown)} (the keys are "
                        f"in {CATALOG_FILE}; python tools/pick_modules.py lists them)")
    return out


def current(root: Path) -> list[str]:
    """The folders this copy checks out ([] when it is a full copy)."""
    if not is_slim(root):
        return []
    return [ln.strip() for ln in _git(root, "sparse-checkout", "list").splitlines()
            if ln.strip()]


def present(root: Path) -> dict[str, bool]:
    """{module key: checked out here?} for every module in the catalog."""
    root = Path(root)
    return {e["key"]: (root / module_path(e) / "module.toml").is_file()
            for e in catalog_modules(root)}


def choose(root: Path, add=(), remove=(), start: bool = False) -> list[str]:
    """Check out `add` as well, and no longer `remove`. Returns the new list.

    ``start=True`` means "only these": BASE plus `add`, nothing else. A FULL
    copy only becomes slim that way: turning a working full install into a slim one takes every
    other module's code off this PC, so that must be asked for, not implied.
    """
    root = Path(root)
    if not is_git(root):
        raise SlimError(f"{root} is not a git copy (installed with Setup.exe?) -- add "
                        "modules with Mission Control > Add module instead")
    slim = is_slim(root)
    if not slim and not start:
        raise SlimError("this copy has every module already (a full git checkout); "
                        "'only' makes it a slim one")
    add_p, rm_p = resolve(root, add), resolve(root, remove)
    # start ("only these"): exactly BASE + `add`, whatever was here before
    folders = set(current(root)) if slim and not start else set()
    # BASE again every time: a folder the suite gained since (git pull) joins
    folders |= set(BASE) | set(add_p)
    folders -= set(rm_p)
    new = sorted(folders)
    # "cone" mode: whole folders, plus the files directly in the top folder
    _git(root, "sparse-checkout", "set", "--cone", *new)
    return new


def full(root: Path) -> None:
    """Back to a full copy: every module, as before."""
    _git(root, "sparse-checkout", "disable")
