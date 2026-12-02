"""The MO spectrometer's scan definitions (recipes/mo_*.yaml) stay loadable.

A recipe names parameters by id ("signaloc_kerr.dc"), and those ids belong to
the MODULES. So every rig recipe is validated against a registry built from
the modules' own `describe` -- a snapshot of it in tests/data/mo_describe.json,
taken from the real services by `run_mo_check.py --save-describe` (run that
again when a module's describe changes; `run_mo_check.py` alone checks against
the live services). Offline: nothing is started, no port is opened.

Besides "it validates", the tests pin what the procedure must keep from the old
program (docs/MO_SPECTROMETER_PROCEDURE.md): the field loop has exactly the old
B_array_generator's points, the laser and its PEMs get the same wavelength at
every step, the dark current is recorded once per field sweep with the light
off, and the magnet is brought to 0 at the end.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from scan_core import Recipe, build_sim_registry                     # noqa: E402
from scan_core.manifest import register_manifest                     # noqa: E402
from scan_core.registry import Registry                              # noqa: E402

HERE = Path(__file__).resolve().parent
RECIPES = sorted((HERE.parent / "recipes").glob("mo_*.yaml"))
SIM_ONLY = {"mo_dark_current.yaml"}                  # the simulator example
RIG = [p for p in RECIPES if p.name not in SIM_ONLY]

# the MO PC's instances: parameter prefix -> module key (two PEMs, two Signalocs)
INSTANCES = {"superk": "superk", "pem100": "pem100", "pem100_T": "pem100",
             "signaloc_kerr": "signaloc", "signaloc_far": "signaloc",
             "kepco": "kepco"}


class _Offline:
    """Stands in for a connected Instrument: registering needs no traffic."""

    def __init__(self, name):
        self.name = name
        self.alias = name

    def status(self):
        return {}


@pytest.fixture(scope="module")
def mo_registry():
    manifests = json.loads((HERE / "data" / "mo_describe.json").read_text(encoding="utf-8"))
    reg = Registry()
    for slug, key in INSTANCES.items():
        register_manifest(reg, _Offline(slug), manifests[key], prefix=True,
                          module_name=slug)
    return reg


def _old_b_array(b_max, b_sat, sat_np, mid_np):
    """MOWindow4.B_array_generator of the old program, verbatim in numpy."""
    sat = np.linspace(b_max, b_sat, sat_np)
    mid = np.linspace(b_sat, 0, mid_np)
    quarter = np.append(sat, mid[1:])
    half = np.append(quarter, -quarter[::-1][1:])
    return np.append(half, -half[1:])


def _dim(compiled, name):
    return next(d for d in compiled.dims if d.name == name)


def _steps(recipe, when):
    out = []
    for h in recipe.hooks:
        if h["when"] == when:
            out += h["args"]["steps"]
    return out


def test_there_are_rig_recipes():
    names = {p.name for p in RIG}
    assert {"mo_spectrum.yaml", "mo_loop.yaml", "mo_mcd_spectrum.yaml"} <= names


@pytest.mark.parametrize("path", RIG, ids=lambda p: p.name)
def test_validates_against_the_modules_describe(path, mo_registry):
    recipe = Recipe.load(path, registry=mo_registry)
    assert recipe.validate(mo_registry) == []
    recipe.compile(mo_registry)                     # and it compiles


@pytest.mark.parametrize("path", RIG, ids=lambda p: p.name)
def test_matches_the_schema(path):
    jsonschema = pytest.importorskip("jsonschema")
    yaml = pytest.importorskip("yaml")
    schema = json.loads((HERE.parent / "schema" / "scan.schema.json").read_text(encoding="utf-8"))
    jsonschema.validate(yaml.safe_load(path.read_text(encoding="utf-8")), schema)


def test_the_simulator_example_still_validates_on_the_simulator():
    reg = build_sim_registry()
    for p in RECIPES:
        if p.name in SIM_ONLY:
            assert Recipe.load(p, registry=reg).validate(reg) == []


@pytest.mark.parametrize("name, old", [
    ("mo_spectrum.yaml", (2.0, 1.0, 11, 3)),        # MOWindow4 defaults
    ("mo_loop.yaml", (2.0, 1.0, 11, 3)),
    ("mo_mcd_spectrum.yaml", (4.9, 3.9, 11, 21)),   # MCDWindow defaults
])
def test_the_field_loop_is_the_old_programs(name, old, mo_registry):
    compiled = Recipe.load(HERE.parent / "recipes" / name, registry=mo_registry).compile(mo_registry)
    field = _dim(compiled, "field")
    (pid, values), = field.params
    assert pid == "kepco.current"
    np.testing.assert_allclose(values, _old_b_array(*old), atol=1e-12)
    # a closed loop: back where it started, so the next wavelength needs no jump
    assert values[0] == values[-1] == old[0]


@pytest.mark.parametrize("name, members", [
    ("mo_spectrum.yaml", {"superk.wavelength_1", "pem100.wavelength", "pem100_T.wavelength"}),
    ("mo_mcd_spectrum.yaml", {"superk.wavelength_1", "pem100.wavelength"}),
])
def test_laser_and_pems_step_together(name, members, mo_registry):
    compiled = Recipe.load(HERE.parent / "recipes" / name, registry=mo_registry).compile(mo_registry)
    wl = _dim(compiled, "wavelength")
    assert {pid for pid, _ in wl.params} == members
    first = wl.params[0][1]
    for _pid, values in wl.params:
        np.testing.assert_allclose(values, first)
    # the gap between the two crystals (811-829 nm) is not in the default list
    assert not np.any((first > 810) & (first < 830))


def test_one_wavelength_for_the_loop(mo_registry):
    fixed = Recipe.load(HERE.parent / "recipes" / "mo_loop.yaml", registry=mo_registry).fixed
    assert (fixed["superk.wavelength_1"] == fixed["pem100.wavelength"]
            == fixed["pem100_T.wavelength"])


@pytest.mark.parametrize("path", RIG, ids=lambda p: p.name)
def test_dark_current_then_light_back_then_magnet_to_zero(path, mo_registry):
    recipe = Recipe.load(path, registry=mo_registry)
    dark = [h for h in recipe.hooks if h["when"] == "each_sweep"]
    assert len(dark) == 1 and dark[0]["axis"] == "field" and dark[0]["edge"] == "start"
    steps = dark[0]["args"]["steps"]
    kinds = [next(iter(s)) for s in steps]
    assert kinds == ["set", "delay", "record", "set", "delay"]
    assert steps[0]["set"] == {"superk.rf": 0}                  # light off ...
    assert steps[3]["set"] == {"superk.rf": 1}                  # ... and on again
    assert set(steps[2]["record"]["detectors"]) == {"signaloc_kerr.dc", "signaloc_far.dc"}
    assert steps[2]["record"]["name"] == "dark"
    # the light is on for the measurement itself
    assert recipe.fixed["superk.rf"] == 1
    # safe state at the end: field to 0 first, then the output off
    end = _steps(recipe, "after_scan")
    assert end[0]["set"] == {"kepco.current": 0.0}
    assert end[1]["set"] == {"kepco.output": 0}


@pytest.mark.parametrize("path", RIG, ids=lambda p: p.name)
def test_the_lock_in_settings_the_signaloc_cannot_report_are_set(path, mo_registry):
    # Without them the Signaloc's settle wait is unknown (it assumes 516 ms,
    # 3.4 s per point) and the file would not say what was measured. The GAIN
    # too: X, Y, R scale with it, and a substrate run and a film run made with
    # the same file must be on the same scale to be subtracted (Lukas,
    # 2026-12-02: GGG reference first, then the GGG/LuBiIG films).
    fixed = Recipe.load(path, registry=mo_registry).fixed
    for li in ("signaloc_kerr", "signaloc_far"):
        assert fixed[f"{li}.reference"] == "1f"
        assert f"{li}.time_constant" in fixed
        assert f"{li}.gain" in fixed


@pytest.mark.parametrize("path", RIG, ids=lambda p: p.name)
def test_comments_are_ascii(path):
    # the header is read by people on Windows consoles too (gotcha #14)
    path.read_text(encoding="utf-8").encode("ascii")
