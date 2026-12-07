"""make_catalog.py -- write <root>/catalog.json from the modules' module.toml.

The catalog is what a person SHOPPING for a module reads: what each module is
for (category), search words (tags), version, default ports. It is generated,
never edited: run this after changing any module.toml (a suite-common test
fails while it is stale).

    python tools/make_catalog.py
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "suite-common" / "src"))

from suite_common.catalog import CATALOG_FILE, catalog_text  # noqa: E402
from suite_common.modules import discover_local               # noqa: E402
from suite_common import slim                                 # noqa: E402


def main() -> int:
    # A slim copy (tools/pick_modules.py) has only SOME module folders: a
    # catalog written from it would drop every other module -- and with them
    # the record of which ports are taken suite-wide. Refuse.
    if slim.is_slim(ROOT):
        print("this is a slim copy (only some modules are checked out): write the "
              "catalog in a full copy, or run 'python tools/pick_modules.py all' first")
        return 2
    mods, problems = discover_local(ROOT)
    # a suite project (scan-core's scan server) is not a downloadable module
    mods = [m for m in mods if not m.suite_project]
    for p in problems:
        print("problem:", p)
    out = ROOT / CATALOG_FILE
    out.write_text(catalog_text(mods), encoding="utf-8", newline="\n")
    print(f"wrote {out.name}: {len(mods)} modules")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
