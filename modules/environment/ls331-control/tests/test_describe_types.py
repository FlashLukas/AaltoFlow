"""The declared TYPE of every detector is how scan-core STORES it (developer
notes 4b). An enum value outside its options is stored as "not measured", so
each enum must cover every value status can show -- here forced through the
states the brain can be in."""

from ls331.backends.base import HEATER_FAULTS, READING_STATES, reading_state
from ls331.config import CONTROL_MODES, HEATER_RANGES, Config
from ls331.net.describe import build_manifest
from ls331.sim_system import build_sim_system


def _brain():
    ctrl, sim = build_sim_system(Config(), seed=1)
    ctrl.start(poll=False)
    return ctrl, sim


def test_enums_cover_every_value_status_can_show():
    ctrl, sim = _brain()
    try:
        p = {d["id"]: d for d in build_manifest(ctrl)["parameters"]}
        # every RDGST bit combination maps onto an option
        assert {reading_state(b) for b in range(256)} | {"unknown"} <= \
            set(p["reading_a"]["options"])
        assert set(p["reading_b"]["options"]) == set(READING_STATES)
        assert set(p["heater_fault"]["options"]) == set(HEATER_FAULTS.values())
        assert set(p["heater_range"]["options"]) == set(HEATER_RANGES)
        assert set(p["mode_1"]["options"]) == set(CONTROL_MODES)
        assert set(p["input_2"]["options"]) == {"A", "B"}
        seen = set()
        for code in (0, 1, 2):
            sim.load_fault = code
            ctrl.poll_once()
            seen.add(ctrl.status().heater_fault)
        assert seen == set(p["heater_fault"]["options"])
    finally:
        ctrl.shutdown()


def test_flags_are_bools_and_no_indicator_is_an_int():
    ctrl, _ = _brain()
    try:
        p = {d["id"]: d for d in build_manifest(ctrl)["parameters"]}
        for flag in ("stable_1", "stable_2", "ramping_1", "ramping_2", "connected",
                     "ramp_on_1", "output_2"):
            assert p[flag]["type"] == "bool", flag
        assert not [d["id"] for d in p.values()
                    if d["kind"] == "indicator" and d["type"] == "int"]
    finally:
        ctrl.shutdown()
