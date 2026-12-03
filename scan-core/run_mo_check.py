"""Check the MO spectrometer scan definitions (recipes/mo_*.yaml) against the
REAL modules' `describe`.

Why this exists: a recipe names parameters by id ("signaloc_kerr.dc"). Those
ids belong to the modules, not to scan-core, so the only honest check is to
ask the modules. This script starts every module the MO recipes use in
SIMULATION, on scratch ports (27000+, so a running suite is not disturbed),
builds the registry from their describe -- exactly as the measurement suite
does -- and validates each recipe.

    uv run python run_mo_check.py                  # validate only (~10 s)
    uv run python run_mo_check.py --run            # + run a SHORT copy of each
    uv run python run_mo_check.py --save-describe  # refresh the offline test's
                                                   # copy of the manifests

`--save-describe` rewrites tests/data/mo_describe.json, the snapshot of the
modules' describe that tests/test_mo_recipes.py validates against
offline. Run it after a module's describe changes, then re-run the tests.

Instance names follow the MO PC's (pem100_T = the PEM after the sample,
signaloc_T = the Hinds on 1f, sr830_T = the Stanford on 2f -- the
transmission arm, named _T by Lukas on 2026-12-03); in transmission only
(Lukas, 2026-12-02) the reflection arm (_R) is not used.
Printed text is ASCII only (gotcha #14).
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
# The modules are started from this checkout, or from AALTOFLOW_ROOT when it is
# set (a second checkout -- a git worktree -- has no module environments).
ROOT = Path(os.environ.get("AALTOFLOW_ROOT") or HERE.parent)
sys.path.insert(0, str(HERE))

from scan_core import Recipe, run                       # noqa: E402
from scan_core.lab import build_lab_registry            # noqa: E402

# slug (= parameter prefix in the recipes) -> (module key, folder, scratch cmd port, extra args)
SERVICES = {
    "superk": ("superk", "modules/source/superk-control", 27000, []),
    "pem100_T": ("pem100", "modules/source/pem100-control", 27004, []),
    "signaloc_T": ("signaloc", "modules/detector/signaloc-control", 27006, []),
    "sr830_T": ("sr830", "modules/detector/sr830-control", 27012, []),
    # the MO PC drives the magnet supply from an NI analog output:
    # instance kepco#analog on the MO PC (slug kepco_analog)
    "kepco_analog": ("kepco", "modules/source/kepco-control", 27010, ["--driver", "analog"]),
    # the Hall probe in the gap: the field really reached at every point, so a
    # loop can be plotted against it rather than against the current set
    "gm08": ("gm08", "modules/detector/gm08-control", 27014, []),
}
FIXTURE = HERE / "tests" / "data" / "mo_describe.json"
SIM_ONLY = {"mo_dark_current.yaml"}      # the simulator example, not for the rig


def _python(folder: Path) -> Path:
    """The module's own interpreter: .venv in the folder, else %LOCALAPPDATA%\\uv-venvs."""
    for p in (folder / ".venv" / "Scripts" / "python.exe",
              Path(os.environ.get("LOCALAPPDATA", "")) / "uv-venvs" / folder.name / "Scripts" / "python.exe"):
        if p.exists():
            return p
    raise SystemExit(f"no environment for {folder.name}: run `uv sync --extra gui` there")


def _start(logdir: Path) -> list:
    procs = []
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    for slug, (_key, folder, cmd, extra) in SERVICES.items():
        d = ROOT / folder
        log = open(logdir / f"{slug}.log", "w", encoding="utf-8")
        procs.append(subprocess.Popen(
            [str(_python(d)), "scripts/run_service.py", "--cmd-port", str(cmd),
             "--pub-port", str(cmd + 1), *extra],
            cwd=d, stdout=log, stderr=subprocess.STDOUT, env=env))
    return procs


def _connect(deadline_s: float = 30.0):
    """Build the registry once every service answers (they need a few s to start)."""
    eps = {s: ("localhost", c, c + 1) for s, (_k, _f, c, _e) in SERVICES.items()}
    t0 = time.time()
    while True:
        try:
            warns = []
            reg, lab = build_lab_registry(list(SERVICES), endpoints=eps, prefix=True,
                                          on_warn=warns.append, timeout_ms=3000)
            return reg, lab, warns
        except Exception as exc:                     # not up yet
            if time.time() - t0 > deadline_s:
                raise SystemExit(f"the services did not come up: {exc}")
            time.sleep(1.0)


def _shortened(recipe: Recipe, outdir: Path, stem: str) -> dict:
    """A copy with 2 wavelengths / 2 repeats, so --run takes minutes, not hours."""
    d = copy.deepcopy(recipe.to_dict())
    for ax in d["axes"]:
        if ax.get("type") == "zip":
            for m in ax["members"]:
                step = (m["stop"] - m["start"]) / max(1, m["num"] - 1)
                m["stop"], m["num"] = m["start"] + step, 2
        elif ax.get("type") == "repeat":
            ax["num"] = min(ax["num"], 2)
    d["output"] = {"dir": str(outdir), "basename": stem, "format": "netcdf"}
    return d


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--run", action="store_true", help="also run a short copy of each recipe")
    ap.add_argument("--save-describe", action="store_true",
                    help="rewrite tests/data/mo_describe.json from the running modules")
    a = ap.parse_args()

    logdir = Path(tempfile.mkdtemp(prefix="mo_check_"))
    procs = _start(logdir)
    failed = 0
    try:
        reg, lab, warns = _connect()
        for w in warns:
            print("registry warning:", w)
        if a.save_describe:
            # one manifest per module KEY (two instances describe the same)
            mans = {}
            for slug, (key, *_rest) in SERVICES.items():
                mans.setdefault(key, lab[slug].manifest)
            FIXTURE.parent.mkdir(parents=True, exist_ok=True)
            FIXTURE.write_text(json.dumps(mans, indent=1, sort_keys=True) + "\n",
                               encoding="utf-8")
            print(f"wrote {FIXTURE.relative_to(HERE)} ({', '.join(mans)})")
        for path in sorted((HERE / "recipes").glob("mo_*.yaml")):
            if path.name in SIM_ONLY:
                continue
            recipe = Recipe.load(path, registry=reg)
            problems = recipe.validate(reg)
            shape = recipe.compile(reg).shape
            print(f"{path.name}: {'OK' if not problems else 'PROBLEMS'}  shape {shape}")
            for p in problems:
                print("   -", p)
            failed += bool(problems)
            if a.run and not problems:
                short = Recipe.from_dict(_shortened(recipe, logdir, path.stem), registry=reg)
                t0 = time.time()
                ds = run(short, reg, data_path=str(logdir / f"{path.stem}.nc"))
                print(f"   short run: {dict(ds.sizes)} in {time.time() - t0:.0f} s; "
                      f"dark: {sorted(v for v in ds.data_vars if v.endswith('_dark'))}")
        lab.close()
    finally:
        for p in procs:
            p.terminate()
    print(f"logs and data: {logdir}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
