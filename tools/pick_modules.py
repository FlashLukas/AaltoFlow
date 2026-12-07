"""pick_modules.py -- a git copy of AaltoFlow with only the modules this PC needs.

A lab PC drives five instruments, not fifty. With git's sparse checkout it
holds the suite itself (scan-core, suite-common, mission-control, tools,
installer) and only the module folders it was given; `git pull` updates
exactly those. The logic is suite_common/slim.py (Mission Control's
Add module > "From this repository" uses the same).

A NEW install that downloads only what it needs:

    git clone --filter=blob:none --sparse https://github.com/FlashLukas/AaltoFlow.git AaltoFlow
    cd AaltoFlow
    git sparse-checkout set tools suite-common
    uv run --no-project python tools/pick_modules.py only clMag hf2 kim

Then, any time:

    python tools/pick_modules.py                 # which modules, which are here
    python tools/pick_modules.py add vna docs    # fetch more (docs = the manuals)
    python tools/pick_modules.py remove kim      # its .ini / calibrations stay
    python tools/pick_modules.py all             # back to the whole suite

After `add`, build the new module's environment as for any module
(tools/deploy_lab.ps1, or `uv sync --extra gui` in its folder). Stop a
module's service before `remove` -- Windows cannot delete files in use.
Ports: every module keeps its suite-wide default ports (catalog.json), so a
module added later is where every other PC expects it.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "suite-common" / "src"))

from suite_common import slim  # noqa: E402


def _list(root: Path) -> int:
    here = slim.present(root)
    entries = sorted(slim.catalog_modules(root),
                     key=lambda e: (e.get("category", ""), e["key"].lower()))
    mode = "slim (only the modules ticked below)" if slim.is_slim(root) else "full (every module)"
    print(f"this copy: {mode}")
    cat = None
    for e in entries:
        if e.get("category") != cat:
            cat = e.get("category")
            print(f"\n{e.get('category_label') or cat}:")
        ports = e.get("ports") or {}
        mark = "[x]" if here.get(e["key"]) else "[ ]"
        print(f"  {mark} {e['key']:<12} {ports.get('cmd', '?')}/{ports.get('pub', '?')}  "
              f"{e.get('name', '')}")
    extras = [x for x in slim.EXTRAS if (root / x).is_dir()]
    print(f"\nalso here: {', '.join(extras) if extras else 'none of ' + ', '.join(slim.EXTRAS)}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", nargs="?", default="list",
                    choices=("list", "only", "add", "remove", "all"),
                    help="list (default); only = make this a slim copy with just these; "
                         "add / remove modules; all = every module again")
    ap.add_argument("names", nargs="*", help="module keys (hf2), folders (hf2-control), "
                                             f"or {', '.join(slim.EXTRAS)}")
    ap.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    root = args.root
    try:
        if args.action == "list":
            return _list(root)
        if args.action == "all":
            slim.full(root)
            print("every module is checked out again (git sparse-checkout disable)")
            return 0
        if not args.names and args.action != "only":
            print(f"say which modules to {args.action}, e.g. hf2 kim")
            return 2
        before = {k for k, v in slim.present(root).items() if v}
        if args.action == "only":
            slim.choose(root, add=args.names, start=True)
        elif args.action == "add":
            slim.choose(root, add=args.names)
        else:
            slim.choose(root, remove=args.names)
        after = {k for k, v in slim.present(root).items() if v}
        for k in sorted(after - before):
            print(f"added   {k}  (build it: uv sync --extra gui in its folder, or "
                  "tools/deploy_lab.ps1)")
        for k in sorted(before - after):
            print(f"removed {k}  (any .ini, calibrations or .venv in its folder stay)")
        if after == before:
            print("nothing changed")
        return 0
    except slim.SlimError as exc:
        print(f"pick_modules: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
