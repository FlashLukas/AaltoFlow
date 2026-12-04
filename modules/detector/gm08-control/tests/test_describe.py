"""The `describe` manifest: read-only towards the meter except its range, every variable
described, the acquire block on the scan detectors, revision follows the
meter's mode."""

import json

import pytest

from gm08.config import Config
from gm08.net.describe import build_manifest, read_path
from gm08.net.protocol import status_to_dict
from gm08.sim_system import build_sim_system


@pytest.fixture
def meter_sim():
    cfg = Config()
    cfg.acquisition.settle_s = 0.0
    m, sim = build_sim_system(cfg, realtime=False)
    m.start(poll=False)
    m.poll_once()
    yield m, sim
    m.shutdown()


@pytest.fixture
def meter(meter_sim):
    return meter_sim[0]


def _by_id(manifest):
    return {p["id"]: p for p in manifest["parameters"]}


def test_manifest_is_json_and_ids_unique(meter):
    man = build_manifest(meter)
    json.dumps(man, allow_nan=False)                 # no NaN may leak into JSON
    ids = [p["id"] for p in man["parameters"]]
    assert len(ids) == len(set(ids))
    assert man["module"] == "gm08"


def test_every_variable_has_a_help_text(meter):
    for p in build_manifest(meter)["parameters"]:
        assert len(p.get("help", "").strip()) > 15, p["id"]


def test_fields_are_in_mT(meter):
    d = _by_id(build_manifest(meter))
    for pid in ("field", "field_std", "live_field", "measured_field", "resolution"):
        assert d[pid]["unit"] == "mT", pid


def test_only_the_range_of_the_meter_is_writable(meter):
    """The controls are this module's own acquisition settings and the
    meter's range -- nothing else of the meter; the only actions acquire
    and reread_probe."""
    params = build_manifest(meter)["parameters"]
    controls = {p["id"] for p in params if p["kind"] == "control"}
    actions = {p["id"] for p in params if p["kind"] == "action"}
    assert controls == {"acq_readings", "settle_s", "range_set"}
    assert actions == {"acquire", "reread_probe"}
    for pid in ("mode", "unit", "range", "auto_range", "probe"):
        assert _by_id(build_manifest(meter))[pid]["kind"] == "indicator"
    for p in params:
        verb = (p.get("set") or {}).get("verb")
        assert verb in (None, "set_acquisition", "set_range"), p["id"]


def test_range_control_is_an_enum_a_scan_can_wait_on(meter):
    d = _by_id(build_manifest(meter))["range_set"]
    assert d["options"] == ["auto", "0", "1", "2", "3"]
    assert d["set"] == {"verb": "set_range", "arg": "range"}
    assert d["settle"] == {"policy": "echoes", "key": "range_setting"}
    st = status_to_dict(meter.status())
    assert st["range_setting"] in d["options"]


def test_detectors_say_what_they_report(meter_sim):
    meter, sim = meter_sim
    dc = build_manifest(meter)
    assert _by_id(dc)["field"]["label"] == "Field (DC)"
    sim.mode = 2
    meter.reread_probe()
    ac = build_manifest(meter)
    assert _by_id(ac)["field"]["label"] == "Field (AC)"
    assert ac["revision"] != dc["revision"]


def test_detectors_share_one_acquire_keyed_on_the_trigger_reply(meter):
    d = _by_id(build_manifest(meter))
    for pid in ("field", "field_std"):
        acq = d[pid]["acquire"]
        assert acq["trigger_verb"] == "acquire" and acq["target_key"] == "acq_id"
        assert acq["ready"]["policy"] == "adopt_then_flag"
    assert d["field"]["acquire"] == d["field_std"]["acquire"]
    assert "acquire" not in d["live_field"]


def test_reread_probe_is_a_scan_usable_action(meter):
    d = _by_id(build_manifest(meter))
    assert d["reread_probe"]["wait"] == {"ready": {"policy": "immediate"}}


def test_read_paths_resolve_against_real_status(meter):
    meter.acquire()
    for _ in range(meter.cfg.acquisition.readings + 1):
        meter.poll_once()
    st = status_to_dict(meter.status())
    for p in build_manifest(meter)["parameters"]:
        if p.get("read_path"):
            assert read_path(st, p["read_path"]) is not None or p["id"] == "hw_error", p["id"]


def test_settle_keys_exist_in_status(meter):
    st = status_to_dict(meter.status())
    for p in build_manifest(meter)["parameters"]:
        settle = p.get("settle") or {}
        if "key" in settle:
            assert settle["key"] in st, p["id"]


def test_status_carries_the_field_source_key(meter):
    st = status_to_dict(meter.status())
    assert isinstance(st["measured_field_mT"], float)


def test_field_factor_is_reported_and_described(meter):
    d = _by_id(build_manifest(meter))
    assert d["field_factor"]["kind"] == "indicator"
    assert d["meter_field"]["unit"] == "mT" and d["meter_field"]["kind"] == "indicator"
    assert "factor" in d["field"]["help"] and "factor" in d["live_field"]["help"]
    st = status_to_dict(meter.status())
    assert st["field_factor"] == 1.0 and isinstance(st["meter_field_mT"], float)


def test_zero_offset_is_reported_and_described(meter):
    d = _by_id(build_manifest(meter))
    assert d["field_offset"]["kind"] == "indicator" and d["field_offset"]["unit"] == "mT"
    assert d["field_offset"]["read_path"] == ["field_offset_mT"]
    st = status_to_dict(meter.status())
    assert st["field_offset_mT"] == 0.0 and st["offsets_mT"] == [0.0] * 4
