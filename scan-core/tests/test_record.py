"""The `record` routine step (2026-12-02): a FRESH reading kept in the file.

Lukas's MO spectrometer measures a dark current once per wavelength (light
off, wait, read the lock-ins' DC level, light on, wait, sweep the field). What
these tests pin down: the variable's shape follows the routine's moment
(scalar / per sweep / per point), `every` leaves unfired sweeps NaN, zig-zag
puts every value in its own cell, the reading is a NEW acquisition (a counter
that only moves on a trigger proves it), an abort keeps what was recorded, a
point redone after a fault pause overwrites its cell instead of adding one,
validation refuses what cannot be stored, and the builder round-trips the
step through .yaml and the recipe inside a .nc.
"""

import copy
import os
import sys
import threading
from pathlib import Path

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt":
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scan_core import Recipe, build_sim_registry, run                  # noqa: E402
from scan_core import hooks                                            # noqa: E402
from scan_core.errors import Fault, ScanAborted                        # noqa: E402
from scan_core.registry import AcquireSpec, Gettable                   # noqa: E402

RECIPES = Path(__file__).resolve().parent.parent / "recipes"


@pytest.fixture(autouse=True)
def fast_polls(monkeypatch):
    monkeypatch.setattr(hooks, "DELAY_POLL_S", 0.01)


def _counting(reg, pid="dark"):
    """A detector whose value is the number of times it was TRIGGERED: a read
    without a fresh acquisition returns the previous count."""
    state = {"n": 0}

    def trigger():
        state["n"] += 1
    reg.add(Gettable(pid, "Dark counter", "nA", lambda: float(state["n"]),
                     acquire=AcquireSpec(pid, trigger_fn=trigger)))
    return state


def _rec(when, dets=("dark",), name="dark", **extra):
    return {"when": when, "action": "call",
            "args": {"steps": [{"record": {"detectors": list(dets), "name": name}}]},
            **extra}


def _scan(hooks_, outer=3, inner=4, zz_inner=False, zz_outer=False, dets=("lockin_r",)):
    a = {"type": "linear", "param": "rf_freq", "start": 900, "stop": 1100, "num": outer}
    b = {"type": "linear", "param": "field", "start": 0, "stop": 30, "num": inner}
    if zz_outer:
        a["zigzag"] = True
    if zz_inner:
        b["zigzag"] = True
    return Recipe(name="rec", axes=[a, b], detectors=list(dets),
                  hooks=copy.deepcopy(list(hooks_)))


# ───────────────────────────── shapes per moment ─────────────────────────────

def test_before_and_after_scan_record_a_scalar():
    reg = build_sim_registry()
    _counting(reg)
    r = _scan([_rec("before_scan", name="start"), _rec("after_scan", name="end")])
    assert r.validate(reg) == []
    ds = run(r, reg)
    assert ds["dark_start"].dims == () and float(ds["dark_start"]) == 1.0
    assert ds["dark_end"].dims == () and float(ds["dark_end"]) == 2.0
    a = ds["dark_end"].attrs
    assert a["units"] == "nA" and a["routine_record"] == "end"
    assert a["record_of"] == "dark" and a["record_moment"] == "after_scan"


def test_each_sweep_records_one_value_per_outer_point():
    reg = build_sim_registry()
    _counting(reg)
    r = _scan([_rec("each_sweep", axis="field", edge="start")])
    ds = run(r, reg)
    v = ds["dark_dark"]
    assert v.dims == ("rf_freq",)
    assert list(v.values) == [1.0, 2.0, 3.0]           # a fresh trigger each time
    assert v.attrs["record_axis"] == "field" and v.attrs["record_edge"] == "start"
    assert v.attrs["record_every"] == 1


def test_each_sweep_of_the_outer_axis_is_a_scalar():
    reg = build_sim_registry()
    _counting(reg)
    ds = run(_scan([_rec("each_sweep", axis="rf_freq")]), reg)
    assert ds["dark_dark"].dims == () and float(ds["dark_dark"]) == 1.0


def test_each_sweep_every_m_leaves_the_unfired_sweeps_nan():
    reg = build_sim_registry()
    _counting(reg)
    ds = run(_scan([_rec("each_sweep", axis="field", every=2)], outer=5), reg)
    v = ds["dark_dark"].values
    assert v[0] == 1 and v[2] == 2 and v[4] == 3
    assert np.isnan(v[1]) and np.isnan(v[3])


def test_each_sweep_end_edge():
    """edge end fires after every sweep but the scan's last (after_scan's moment)."""
    reg = build_sim_registry()
    _counting(reg)
    ds = run(_scan([_rec("each_sweep", axis="field", edge="end")]), reg)
    v = ds["dark_dark"].values
    assert list(v[:2]) == [1.0, 2.0] and np.isnan(v[2])


def test_per_point_records_have_the_full_scan_shape():
    reg = build_sim_registry()
    _counting(reg)
    ds = run(_scan([_rec("after_point")]), reg)
    v = ds["dark_dark"]
    assert v.dims == ("rf_freq", "field")
    assert v.values.ravel().tolist() == [float(i) for i in range(1, 13)]


def test_zigzag_puts_every_record_in_its_own_cell():
    reg = build_sim_registry()
    _counting(reg)
    ds = run(_scan([_rec("each_sweep", axis="field", name="s"),
                    _rec("before_point", name="p")],
                   zz_inner=True), reg)
    p = ds["dark_p"].values
    # one record (s) at the start of each row, then one (p) per point
    # row 0 forwards, row 1 BACKWARDS: its first visit is the LAST column
    assert p[0].tolist() == [2.0, 3.0, 4.0, 5.0]
    assert p[1].tolist() == [10.0, 9.0, 8.0, 7.0]
    assert ds["dark_s"].values.tolist() == [1.0, 6.0, 11.0]


def test_the_reading_is_a_fresh_acquisition_not_the_last_value():
    """Recorded twice in one routine with nothing in between: two triggers,
    two different values. A cached read would give the same number twice."""
    reg = build_sim_registry()
    state = _counting(reg)
    r = _scan([{"when": "before_scan", "action": "call", "args": {"steps": [
        {"record": {"detectors": ["dark"], "name": "a"}},
        {"record": {"detectors": ["dark"], "name": "b"}}]}}])
    ds = run(r, reg)
    assert float(ds["dark_a"]) == 1.0 and float(ds["dark_b"]) == 2.0
    assert state["n"] == 2


def test_detectors_sharing_a_group_cost_one_acquisition():
    reg = build_sim_registry()
    state = {"n": 0}
    spec = AcquireSpec("pair", trigger_fn=lambda: state.__setitem__("n", state["n"] + 1))
    reg.add(Gettable("dc1", "DC 1", "V", lambda: float(state["n"]), acquire=spec))
    reg.add(Gettable("dc2", "DC 2", "V", lambda: 10.0 * state["n"], acquire=spec))
    ds = run(_scan([_rec("before_scan", dets=("dc1", "dc2"))]), reg)
    assert state["n"] == 1
    assert float(ds["dc1_dark"]) == 1.0 and float(ds["dc2_dark"]) == 10.0


def test_records_are_in_the_live_snapshots():
    reg = build_sim_registry()
    _counting(reg)
    seen = []
    run(_scan([_rec("each_sweep", axis="field")]), reg,
        on_point=lambda done, total, snap: seen.append(snap()["dark_dark"].values.copy()))
    assert np.isfinite(seen[0][0]) and np.isnan(seen[0][1])
    assert np.isfinite(seen[-1]).all()


def test_a_record_step_sets_nothing_and_the_restore_is_unchanged():
    reg = build_sim_registry()
    _counting(reg)
    r = _scan([{"when": "each_sweep", "axis": "field", "action": "call", "args": {"steps": [
        {"set": {"rf_power": -30.0}},
        {"record": {"detectors": ["dark"], "name": "dark"}}]}}])
    r.fixed = {"rf_power": 10.0}
    log = []
    run(r, reg, on_log=log.append)
    assert reg.get("rf_power").get() == 10.0       # put back by the restore
    assert sum("restore rf_power" in m and m.endswith("done") for m in log) == 3


# ───────────────────────────── abort / pause ─────────────────────────────────

def test_an_abort_keeps_what_was_recorded():
    reg = build_sim_registry()
    state = _counting(reg)
    stop = threading.Event()
    reg.get("dark").acquire._trigger = (
        lambda: (state.__setitem__("n", state["n"] + 1),
                 stop.set() if state["n"] >= 2 else None))
    # an Abort between two points ends the scan with the data so far
    ds = run(_scan([_rec("each_sweep", axis="field")], outer=5), reg,
             should_abort=stop.is_set)
    v = ds["dark_dark"].values
    assert v[0] == 1.0 and v[1] == 2.0 and np.isnan(v[2:]).all()


def test_an_abort_during_a_wait_keeps_what_was_recorded():
    """Abort pressed inside the routine's delay (the usual place on the rig):
    ScanAborted, with the dataset -- the record taken before it included."""
    reg = build_sim_registry()
    state = _counting(reg)
    stop = threading.Event()
    reg.get("dark").acquire._trigger = (
        lambda: (state.__setitem__("n", state["n"] + 1),
                 stop.set() if state["n"] >= 2 else None))
    r = _scan([{"when": "each_sweep", "axis": "field", "action": "call", "args": {"steps": [
        {"record": {"detectors": ["dark"], "name": "dark"}},
        {"delay": {"seconds": 5}}]}}], outer=5)
    with pytest.raises(ScanAborted) as err:
        run(r, reg, should_abort=stop.is_set)
    v = err.value.dataset["dark_dark"].values
    assert v[0] == 1.0 and v[1] == 2.0 and np.isnan(v[2:]).all()


def test_a_point_redone_after_a_fault_overwrites_its_record():
    reg = build_sim_registry()
    state = _counting(reg)
    fault = {"left": 0, "armed": True}

    def trigger():
        state["n"] += 1
        if state["n"] == 6 and fault["armed"]:       # the 6th point: a glitch
            fault["armed"] = False
            fault["left"] = 2                        # seen by the record + the engine

    reg.get("dark").acquire._trigger = trigger

    def check(ids):
        if fault["left"] > 0:
            fault["left"] -= 1
            return [Fault("meter", "glitch")]
        return []

    pauses = []
    ds = run(_scan([_rec("before_point")]), reg, fault_check=check,
             on_fault=pauses.append, pause_poll_s=0.01)
    v = ds["dark_dark"].values.ravel()
    assert pauses and pauses[0][0].message == "glitch"
    assert state["n"] == 13                          # 12 points + the redone one
    # 12 cells, one value each; the redone point holds its SECOND reading
    assert np.isfinite(v).all() and v.size == 12
    assert v[5] == 7.0 and v[4] == 5.0 and v[6] == 8.0


# ───────────────────────────── validation ────────────────────────────────────

@pytest.mark.parametrize("hook, text", [
    (_rec("before_scan", dets=("nope",)), "'nope' is not a parameter here"),
    (_rec("before_scan", dets=("s21",)), "ARRAY detector"),
    (_rec("before_scan", dets=("sample_region",)), "not a plain number"),
    (_rec("before_scan", dets=("lockin_state",)), "not a plain number"),
    (_rec("every_n_points", n=3), "record cannot run at every_n_points"),
    (_rec("before_axis", axis="field"), "record cannot run at before_axis"),
    (_rec("before_scan", name="1x"), "letters, digits and _"),
    (_rec("before_scan", name="a b"), "letters, digits and _"),
    ({"when": "before_scan", "action": "call",
      "args": {"steps": [{"record": {"detectors": []}}]}}, "one or more"),
    ({"when": "before_scan", "action": "call",
      "args": {"steps": [{"record": {"name": "x"}}]}}, "needs detectors"),
    ({"when": "before_scan", "action": "call",
      "args": {"steps": [{"record": {"detectors": ["dark"], "every": 2}}]}},
     "unknown key(s) every"),
])
def test_validation_refuses(hook, text):
    reg = build_sim_registry()
    _counting(reg)
    errs = _scan([hook]).validate(reg)
    assert any(text in e for e in errs), errs


def test_validation_refuses_a_name_clash_and_a_double_record():
    reg = build_sim_registry()
    _counting(reg)
    r = _scan([_rec("before_scan"), _rec("after_scan")])
    assert any("recorded twice" in e for e in r.validate(reg))
    # a record called like a scan detector's variable
    reg.add(Gettable("dark_x", "x", "", lambda: 1.0))
    r = _scan([_rec("before_scan", name="x")], dets=("dark_x",))
    assert any("same name as the scan's detector" in e for e in r.validate(reg))
    # ... or like a scan dimension
    r = _scan([_rec("before_scan")])
    r.axes[1]["name"] = "dark_dark"
    assert any("same name as the scan dimension" in e for e in r.validate(reg))


def test_validation_refuses_a_record_per_averaged_repeat():
    reg = build_sim_registry()
    _counting(reg)
    r = Recipe(name="avg", axes=[{"type": "repeat", "num": 3, "mode": "average"},
                                 {"type": "linear", "param": "field", "start": 0,
                                  "stop": 10, "num": 3}],
               detectors=["lockin_r"], hooks=[_rec("after_point")])
    assert any("AVERAGED repeat" in e for e in r.validate(reg))
    # outside the repeat it is fine (a scalar per scan)
    r.hooks = [_rec("before_scan")]
    assert r.validate(reg) == []


def test_the_single_step_hook_form_works():
    reg = build_sim_registry()
    _counting(reg)
    r = _scan([{"when": "each_sweep", "axis": "field", "action": "record",
                "args": {"detectors": ["dark"]}}])
    assert r.validate(reg) == []
    ds = run(r, reg)
    assert ds["dark_record"].values.tolist() == [1.0, 2.0, 3.0]


def test_the_schema_knows_the_record_step():
    jsonschema = pytest.importorskip("jsonschema")
    import json
    schema = json.loads((RECIPES.parent / "schema" / "scan.schema.json")
                        .read_text(encoding="utf-8"))
    r = Recipe.load(RECIPES / "mo_dark_current.yaml")
    jsonschema.validate(r.to_dict(), schema)
    bad = r.to_dict()
    bad["hooks"][0]["args"]["steps"][2]["record"]["name"] = "1 x"
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad, schema)


# ───────────────────────────── the example recipe ────────────────────────────

def test_the_example_recipe_runs_and_writes_the_dark_current(tmp_path):
    reg = build_sim_registry()
    r = Recipe.load(RECIPES / "mo_dark_current.yaml")
    assert r.validate(reg) == []
    ds = run(r, reg)
    for var in ("lockin_r_dark", "aux_in_dark"):
        assert ds[var].dims == ("rf_freq",) and np.isfinite(ds[var].values).all()
    assert ds["lockin_r_dark"].attrs["units"] == "V"
    path = tmp_path / "mo.nc"
    ds.to_netcdf(path)
    import xarray as xr
    with xr.open_dataset(path) as back:
        np.testing.assert_allclose(back["lockin_r_dark"].values,
                                   ds["lockin_r_dark"].values)
        assert back["lockin_r_dark"].attrs["routine_record"] == "dark"


# ───────────────────────────── the Scan Builder ──────────────────────────────

@pytest.fixture
def builder():
    pytest.importorskip("PySide6")
    pytest.importorskip("pyqtgraph")
    from PySide6 import QtWidgets
    from apps.scan_builder import ScanBuilder
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    win = ScanBuilder(build_sim_registry())
    yield win
    win.close()


def test_the_builder_adds_a_record_step(builder):
    from apps.scan_builder import STEP_CHOICES
    assert ("record a reading", "record") in STEP_CHOICES
    builder.add_axis("field")
    section = builder.routines["before_scan"]
    row = section.add_generic("record")
    assert row.problems() == ["pick the detectors to record"]
    assert "s21" not in row.rec_actions                # no traces offered
    assert "sample_region" not in row.rec_actions      # no text
    row.set_record_detectors(["lockin_r", "aux_in"])
    assert not row.problems()
    assert row.to_step() == {"record": {"detectors": ["lockin_r", "aux_in"]}}
    row.rec_name.setText("dark")
    assert row.to_step() == {"record": {"detectors": ["lockin_r", "aux_in"],
                                        "name": "dark"}}
    assert "record lockin_r, aux_in as _dark" in section.describe()
    row.rec_name.setText("1 x")
    assert row.problems() and "letters" in row.err_lbl.text()
    row.rec_name.setText("dark")
    assert builder.build_recipe().validate(builder.registry) == []


def test_the_builder_round_trips_the_example_through_yaml_and_nc(builder, tmp_path):
    r = Recipe.load(RECIPES / "mo_dark_current.yaml")
    assert builder.load_recipe(r) == []
    assert builder.build_recipe().hooks == r.hooks
    builder.build_recipe().save(tmp_path / "x.yaml")
    assert Recipe.load(tmp_path / "x.yaml").hooks == r.hooks
    builder.per_pt.setValue(0.0)
    builder.run_scan(block=True)
    assert "lockin_r_dark" in builder.dataset
    nc = tmp_path / "m.nc"
    builder.dataset.to_netcdf(nc)
    builder.load_recipe(Recipe(name="blank"))
    assert builder.load_recipe(builder.recipe_from_file(str(nc))) == []
    assert builder.build_recipe().hooks == r.hooks


def test_a_missing_record_detector_is_flagged_on_load(builder):
    r = _scan([_rec("before_scan", dets=("lockin_r", "signaloc_kerr.dc"))])
    missing = builder.load_recipe(r)
    assert "signaloc_kerr.dc" in missing
    # the step still loads, with the missing one kept and named
    assert builder.build_recipe().hooks == r.hooks
