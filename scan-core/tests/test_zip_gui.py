"""STEP TOGETHER: a zip axis made in the Scan tab (2026-12-02).

MO PC, Lukas: "we should add the zip axis from the gui". Until now a zip axis
(several knobs stepped together, e.g. the SuperK's wavelength with both PEMs')
could only be loaded from a hand-edited .yaml and was shown read-only. Now an
axis row takes other parameters along: they get the row's OWN values at every
point, the row is saved as a zip named after its parameter, and such a zip
loads back as the same editable row.
"""

from __future__ import annotations

import math
import os
import sys
from pathlib import Path

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6 import QtWidgets                                    # noqa: E402

from scan_core import Recipe, build_sim_registry, run            # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def _builder():
    from apps.scan_builder import ScanBuilder
    return ScanBuilder(registry=build_sim_registry())


def test_linked_zip_recognises_a_zip_with_one_set_of_values():
    from apps.scan_builder import linked_zip
    same = {"type": "zip", "name": "pos_x", "members": [
        {"param": "pos_x", "start": 0, "stop": 10, "num": 3},
        {"param": "pos_y", "start": 0, "stop": 10, "num": 3}]}
    main, linked = linked_zip(same)
    assert main == {"type": "linear", "param": "pos_x", "start": 0, "stop": 10, "num": 3}
    assert linked == ["pos_y"]
    listed = {"type": "zip", "members": [{"param": "a", "values": [1, 2]},
                                         {"param": "b", "values": [1, 2]}], "zigzag": True}
    main, _ = linked_zip(listed)
    assert main["type"] == "array" and main["zigzag"] is True
    differ = {"type": "zip", "members": [{"param": "a", "start": 0, "stop": 1, "num": 2},
                                         {"param": "b", "start": 5, "stop": 6, "num": 2}]}
    assert linked_zip(differ) is None                # stays a pass-through row
    assert linked_zip({"type": "linear", "param": "a"}) is None


def test_a_row_with_linked_parameters_is_saved_as_a_zip(qapp):
    b = _builder()
    b.add_axis("pos_x")
    row = b.rows[0]
    row.start.setValue(0); row.stop.setValue(20); row.num.setValue(5)
    row.add_linked("pos_y")
    row.add_linked("pos_z")
    ax = b.build_recipe().to_dict()["axes"][0]
    assert ax["type"] == "zip" and ax["name"] == "pos_x"
    assert [m["param"] for m in ax["members"]] == ["pos_x", "pos_y", "pos_z"]
    for m in ax["members"]:
        assert (m["start"], m["stop"], m["num"]) == (0, 20, 5)
    r = b.build_recipe()
    assert r.validate(build_sim_registry()) == []
    (d,) = r.compile(build_sim_registry()).dims
    assert d.name == "pos_x" and d.size == 5 and len(d.params) == 3
    assert "with pos_y, pos_z" in row.tag_texts()


def test_log_list_and_segments_values_go_to_every_member(qapp):
    b = _builder()
    b.add_axis("rf_freq")
    row = b.rows[0]
    row.add_linked("rf_phase")
    row.set_spacing("list")
    row.set_list_values([100, 200, 400])
    ms = b.build_recipe().to_dict()["axes"][0]["members"]
    assert ms[0]["values"] == ms[1]["values"]
    assert [float(v) for v in ms[0]["values"]] == [100.0, 200.0, 400.0]
    row.set_spacing("log")
    row.start.setValue(10); row.stop.setValue(1000); row.num.setValue(3)
    ms = b.build_recipe().to_dict()["axes"][0]["members"]
    assert all(m.get("spacing") == "log" for m in ms)


def test_it_loads_back_as_the_same_editable_row(qapp):
    b = _builder()
    b.add_axis("pos_x")
    b.rows[0].add_linked("pos_y")
    b.rows[0].set_zigzag(True)
    saved = b.build_recipe()
    b2 = _builder()
    assert b2.load_recipe(Recipe.from_dict(saved.to_dict())) == []
    row = b2.rows[0]
    assert row.raw is None                            # editable, not a pass-through
    assert row.linked == ["pos_y"] and row.is_zigzag()
    assert b2.build_recipe().to_dict()["axes"] == saved.to_dict()["axes"]


def test_a_zip_with_different_values_stays_read_only(qapp):
    b = _builder()
    z = {"type": "zip", "members": [{"param": "pos_x", "start": 0, "stop": 1, "num": 2},
                                    {"param": "pos_y", "start": 5, "stop": 6, "num": 2}]}
    assert b.load_recipe(Recipe(axes=[z], detectors=["lockin_r"])) == []
    assert b.rows[0].raw is not None
    assert b.build_recipe().to_dict()["axes"][0] == z


def test_fly_scout_and_linking_exclude_each_other(qapp):
    b = _builder()
    b.add_axis("pos_x")                               # a knob that can fly
    row = b.rows[0]
    assert row.fly.isEnabled() and row.link_btn.isEnabled()
    row.fly.setChecked(True)
    assert not row.link_btn.isEnabled()               # flown: nothing to take along
    row.fly.setChecked(False)
    row.add_linked("pos_y")
    assert not row.fly.isEnabled() and not row.scout.isEnabled()
    row.remove_linked("pos_y")
    assert row.fly.isEnabled() and row.scout.isEnabled()
    row.add_linked("pos_y")
    row.reset_advanced()                              # Reset: steps alone again
    assert row.linked == [] and b.build_recipe().to_dict()["axes"][0]["type"] == "linear"


def test_the_add_menu_offers_the_same_unit_first_and_not_what_is_swept(qapp):
    b = _builder()
    b.add_axis("pos_x")
    b.add_axis("field")
    row = b.rows[0]
    cands = [p.id for p in row._link_candidates()]
    assert "pos_x" not in cands and "field" not in cands     # itself / another axis
    assert "pos_y" in cands and "rf_freq" in cands
    menu = QtWidgets.QMenu()
    row._fill_link_menu(menu)
    texts = [a.text() for a in menu.actions()]
    assert texts[0] == "same unit (um)"
    assert any("pos_y" in t for t in texts[1:4])
    assert any(a.menu() is not None and a.text() == "other units" for a in menu.actions())


def test_the_engine_sets_every_member_at_every_point(qapp):
    reg = build_sim_registry()
    b = _builder()
    b.add_axis("pos_x")
    row = b.rows[0]
    row.start.setValue(0); row.stop.setValue(4); row.num.setValue(3)
    row.add_linked("pos_y")
    r = b.build_recipe()
    r.detectors = [p.id for p in reg.gettables()][:1]
    ds = run(r, reg)
    assert list(ds["pos_x"].values) == [0.0, 2.0, 4.0]
    assert np.allclose(ds["pos_y"].values, [0.0, 2.0, 4.0])   # rode along
    assert math.isclose(reg.get("pos_y").get(), 4.0)


def test_a_linked_row_still_lays_out_side_by_side(qapp):
    # FLY, SCOUT, POINT and STEP TOGETHER side by side in the Scan tab of a
    # 1500 px suite window. The width they need follows the fonts (it was
    # 3 px under 1100 on one PC, ~140 px over on another), so the test asks
    # the panel what it needs and checks the rule against that.
    from test_axis_advanced import _pump
    b = _builder()
    from PySide6 import QtCore
    for it in b._det_items():
        it.setCheckState(0, QtCore.Qt.Unchecked)
    b.resize(1500, 950)
    b.show()
    b.add_axis("pos_x")
    row = b.rows[0]
    row.add_linked("pos_y")
    row.add_linked("stage_speed")
    b.open_advanced(row)
    _pump()
    need = row.advanced.width_side_by_side()
    assert need <= 1400
    row.advanced.resize(need, row.advanced.height())
    row.advanced.arrange()
    assert row.advanced.groups_box.direction() == QtWidgets.QBoxLayout.LeftToRight
    assert row.linked_group.sizeHint().width() <= row.LINKED_W + 20
    b.close()
