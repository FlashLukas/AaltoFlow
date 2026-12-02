"""The describe manifest: ids, help texts, live limits, the image detector,
one acquire group, and a revision that moves when a limit does."""

import json

import pytest

from ueye.config import Config
from ueye.net.describe import build_manifest, read_path
from ueye.net.protocol import status_to_dict
from ueye.sim_system import build_sim_system


@pytest.fixture
def cam():
    cfg = Config()
    cfg.view.live_at_start = False
    c, _ = build_sim_system(cfg, realtime=False, seed=1)
    c.start(run=False)
    yield c
    c.shutdown()


def _params(c):
    return {p["id"]: p for p in build_manifest(c)["parameters"]}


def test_manifest_is_strict_json_and_names_the_module(cam):
    m = build_manifest(cam)
    json.dumps(m, allow_nan=False)
    assert m["module"] == "ueye" and m["schema"] == 1
    ids = [p["id"] for p in m["parameters"]]
    assert len(ids) == len(set(ids))


def test_every_variable_has_help_and_the_right_blocks(cam):
    st = status_to_dict(cam.status())
    for p in build_manifest(cam)["parameters"]:
        assert len(p.get("help", "")) > 20, p["id"]
        if p["kind"] == "control":
            assert p["set"]["verb"].startswith("set_") and p["read_path"], p["id"]
            assert p["settle"]["policy"] in ("adopt_then_flag", "echoes"), p["id"]
        if p["kind"] == "indicator" and p["id"] != "image":
            assert p["read_path"], p["id"]
        if p.get("read_path") and p["id"] not in ("mean", "max", "saturated"):
            assert read_path(st, p["read_path"]) is not None or p["id"] in (
                "live_mean", "live_max", "fps_measured"), p["id"]


def test_live_limits_and_settle(cam):
    p = _params(cam)
    # the longest exposure at the slowest frame rate (0.5 fps): a longer
    # exposure lowers the frame rate by itself (MO PC, 2026-12-02)
    assert p["exposure"]["max"] == pytest.approx(1999.95)
    assert (p["frame_rate"]["min"], p["frame_rate"]["max"]) == (0.5, 25.0)
    assert (p["gain"]["min"], p["gain"]["max"]) == (0, 100)
    s = p["exposure"]["settle"]
    assert s["setpoint_key"] == "exposure_set_ms" and s["flag_key"] == "settings_pending"


def test_image_detector_and_one_acquire_group(cam):
    p = _params(cam)
    img = p["image"]
    assert img["type"] == "int" and img["max"] == 255 * 16 and img["bits"] == 12
    assert [d["name"] for d in img["dims"]] == ["image_y", "image_x"]
    assert [d["length"] for d in img["dims"]] == [256, 320]
    assert img["read"] == {"verb": "get_image", "key": "image", "args": {"which": "sample"},
                           "binary": True}
    groups = {p[k]["acquire"]["group"] for k in ("image", "mean", "max", "saturated")}
    assert groups == {"frame"}
    acq = img["acquire"]
    assert acq["trigger_verb"] == "snapshot" and acq["target_key"] == "acq_id"
    assert p["snapshot"]["wait"]["target_key"] == "acq_id"
    sf = p["save_frame"]
    assert [a["default"] for a in sf["args"]][:2] == ["{data_dir}", "{data_stem}_{moment}_ueye"]
    assert sf["wait"]["ready"]["policy"] == "immediate"


def test_revision_moves_with_limits_not_with_values(cam):
    rev0 = build_manifest(cam)["revision"]
    cam.set_gain(40)
    cam.step()
    assert build_manifest(cam)["revision"] == rev0          # a value, not a limit
    cam.set_frame_rate(10.0)
    cam.step()
    rev1 = build_manifest(cam)["revision"]
    # the exposure range no longer follows the frame rate (it reaches the
    # slowest frame rate's longest exposure), so no limit moved
    assert rev1 == rev0
    cam.set_image_binning(2)
    p = _params(cam)
    assert build_manifest(cam)["revision"] != rev1
    assert [d["length"] for d in p["image"]["dims"]] == [512, 640] and p["image"]["max"] == 1020
