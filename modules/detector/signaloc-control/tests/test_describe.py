"""The `describe` manifest (INSTRUMENT_MODULE_GUIDE.md section 6b) and the
config round trip."""

import pytest

from signaloc import tables
from signaloc.config import Config
from signaloc.lockin import STREAM_CHANNELS
from signaloc.net.describe import build_manifest, read_path
from signaloc.net.protocol import status_to_dict
from signaloc.sim_system import build_sim_system


@pytest.fixture
def li():
    li, _ = build_sim_system(seed=1)
    li.start(poll=False)
    li.poll_once()
    yield li
    li.shutdown()


def _params(li):
    return {p["id"]: p for p in build_manifest(li)["parameters"]}


def test_every_variable_has_a_help_text(li):
    for p in build_manifest(li)["parameters"]:
        assert str(p.get("help") or "").strip(), p["id"]


def test_module_key_and_ids_are_unique(li):
    m = build_manifest(li)
    assert m["module"] == "signaloc"
    ids = [p["id"] for p in m["parameters"]]
    assert len(ids) == len(set(ids))


def test_scan_detectors_share_one_acquire_block(li):
    p = _params(li)
    dets = ("x", "y", "r", "theta", "dc", "frequency", "overload")
    blocks = [p[d]["acquire"] for d in dets]
    assert all(b == blocks[0] for b in blocks)
    a = blocks[0]
    assert a["trigger_verb"] == "acquire" and a["target_key"] == "acq_id"
    assert a["ready"] == {"policy": "adopt_then_flag", "setpoint_key": "acq_id",
                          "flag_key": "acquiring", "invert": True}
    for d in dets:
        assert p[d]["read_path"][0] == "sample"


def test_streams_are_declared_for_the_stream_channels(li):
    streamed = {pid for pid, q in _params(li).items() if "stream" in q}
    assert streamed == set(STREAM_CHANNELS)


def test_controls_and_actions(li):
    p = _params(li)
    assert p["gain"]["options"] == list(tables.GAIN_LABELS)
    assert p["time_constant"]["options"] == list(tables.TC_LABELS)
    assert p["reference"]["options"] == ["1f", "2f"]
    assert p["phase"]["set"] == {"verb": "set_phase", "arg": "phase_deg"}
    for a in ("autophase", "calibrate"):
        assert p[a]["kind"] == "action"
        assert p[a]["wait"]["target_key"] == "auto_id"
    assert "output_off" not in p                 # nothing to switch off on a Signaloc


def test_read_paths_resolve_and_unknown_enums_are_null(li):
    st = status_to_dict(li.status())
    p = _params(li)
    for q in p.values():
        if q.get("read_path"):
            read_path(st, q["read_path"])        # must not raise
    for e in ("gain", "time_constant", "reference"):
        assert read_path(st, p[e]["read_path"]) is None     # unknown, "no value now"
    li.set_gain("6 dB")
    st = status_to_dict(li.status())
    assert read_path(st, p["gain"]["read_path"]) == "6 dB"


def test_the_revision_ignores_values_but_follows_the_description(li):
    r1 = build_manifest(li)["revision"]
    li.poll_once()
    li.set_time_constant("2 ms")                 # a value: same manifest
    assert build_manifest(li)["revision"] == r1
    li.cfg.demod.filter_order = 3                # the settle help text changes
    assert build_manifest(li)["revision"] != r1


def test_config_round_trip(tmp_path):
    cfg = Config()
    cfg.demod.gain = "9 dB"
    cfg.demod.filter_order = 3
    cfg.acquisition.average_tc = 2.5
    cfg.hardware.port = "COM12"
    cfg.ui.theme = "light"
    path = tmp_path / "signaloc.ini"
    cfg.save(str(path))
    back = Config.load(str(path))
    assert back.demod.gain == "9 dB" and back.demod.filter_order == 3
    assert back.acquisition.average_tc == 2.5 and back.hardware.port == "COM12"
    assert back.ui.theme == "light" and back.demod.time_constant == ""
    assert path.read_text(encoding="utf-8").startswith("# signaloc-control")
