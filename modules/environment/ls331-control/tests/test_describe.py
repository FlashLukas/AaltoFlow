"""Tests for the `describe` manifest -- this service's self-description.

Two properties matter most and are easy to get wrong:

  * every bound is read LIVE from cfg or from status, never copied into a
    literal (a manifest that restates a limit is a limit with two homes, and
    the wrong one does not announce itself -- it just draws a slider with the
    wrong range)
  * `revision` changes when the STRUCTURE or the BOUNDS change, and not when a
    measured value changes, or clients either cache a stale panel or re-fetch
    several times a second
"""

import pytest

pytest.importorskip("zmq")

from ls331.config import Config
from ls331.sim_system import build_sim_system
from ls331.net.describe import build_manifest, read_path
from ls331.net.service import Ls331Service
from ls331.net.client import Ls331Client


def _brain():
    cfg = Config()
    built = build_sim_system(cfg)
    brain = built[0] if isinstance(built, tuple) else built
    brain.start()
    return cfg, brain


def _by_id(manifest):
    return {p["id"]: p for p in manifest["parameters"]}


def test_manifest_shape_and_required_fields():
    cfg, brain = _brain()
    try:
        m = build_manifest(brain)
        assert m["module"] == "ls331"
        assert isinstance(m["revision"], int)
        assert m["parameters"], "manifest is empty"

        ids = [p["id"] for p in m["parameters"]]
        assert len(ids) == len(set(ids)), "duplicate parameter ids"

        for p in m["parameters"]:
            assert p["kind"] in ("control", "indicator", "action"), p["id"]
            assert p["type"] in ("float", "int", "bool", "enum", "string",
                                 "action"), p["id"]
            # a control a client cannot drive, or an indicator it cannot read,
            # is dead weight in a control screen
            if p["kind"] == "control":
                assert "set" in p and "verb" in p["set"] and "arg" in p["set"], p["id"]
            if p["kind"] == "indicator":
                assert p["read_path"], p["id"]
            if p["kind"] == "action" and p.get("args"):
                for a in p["args"]:
                    assert "name" in a and "type" in a, p["id"]
    finally:
        brain.shutdown()


def test_revision_tracks_bounds_but_not_values():
    cfg, brain = _brain()
    try:
        rev0 = build_manifest(brain)["revision"]
        cfg.limits.setpoint_max_K = 60.0
        assert build_manifest(brain)["revision"] != rev0, "revision ignored a limit change"
        cfg.limits.setpoint_max_K = 325.0
        assert build_manifest(brain)["revision"] == rev0,             "revision is a counter, not derived from the manifest"
        brain.poll_once()                   # new readings must not move it
        assert build_manifest(brain)["revision"] == rev0
    finally:
        brain.shutdown()


def test_the_sweep_readback_follows_the_control_input():
    """A loop's fly sweep is binned by its CONTROL input's temperature, so
    switching the input moves the stream channel and the revision."""
    cfg, brain = _brain()
    try:
        m0 = build_manifest(brain)
        rb = _by_id(m0)["setpoint_1"]["ramp"]["readback"]["stream"]
        assert rb == {"group": "temperature", "channel": "temperature_a"}
        brain.set_control_input(1, "B")
        m1 = build_manifest(brain)
        assert _by_id(m1)["setpoint_1"]["ramp"]["readback"]["stream"]["channel"] == "temperature_b"
        assert m1["revision"] != m0["revision"]
    finally:
        brain.shutdown()


def test_read_path_resolves_and_survives_a_missing_branch():
    cfg, brain = _brain()
    try:
        m = build_manifest(brain)
        ind = [p for p in m["parameters"] if p["kind"] == "indicator"][0]
        assert read_path({}, ind["read_path"]) is None   # must not raise
    finally:
        brain.shutdown()


def test_describe_over_the_wire_and_both_status_paths_agree():
    """A field in only one status path is a field that vanishes intermittently.

    A client uses the REQ reply whenever no PUB frame has arrived yet, since
    ZeroMQ SUB is a slow joiner.
    """
    cfg, brain = _brain()
    svc = Ls331Service(brain, host="127.0.0.1", cmd_port=19160, pub_port=19161)
    svc.start()
    client = None
    try:
        client = Ls331Client(host="127.0.0.1", cmd_port=19160, pub_port=19161)
        client.start()
        m = client.describe()
        assert m["module"] == "ls331"

        direct = client._cmd({"cmd": "status"})["status"]
        assert direct["describe_rev"] == m["revision"],             "the status command reply and the manifest disagree"
    finally:
        if client is not None:
            client.shutdown()
        svc.stop()


def test_limits_come_from_the_config():
    cfg, brain = _brain()
    try:
        m = _by_id(build_manifest(brain))
        for n in (1, 2):
            assert m[f"setpoint_{n}"]["min"] == cfg.limits.setpoint_min_K
            assert m[f"setpoint_{n}"]["max"] == cfg.limits.setpoint_max_K
        cfg.limits.setpoint_max_K = 80.0
        cfg.limits.ramp_rate_max_K_per_min = 10.0
        m = _by_id(build_manifest(brain))
        assert m["setpoint_1"]["max"] == 80.0
        assert m["ramp_rate_1"]["max"] == 10.0
        assert abs(m["setpoint_1"]["ramp"]["rate"]["max"] - 10.0 / 60.0) < 1e-12
    finally:
        brain.shutdown()


def test_setpoints_settle_adopt_then_flag_with_a_derived_timeout():
    """The scan-safe rule: status must show OUR setpoint before the flag counts,
    and the timeout must cover a slow warm-up / passive cool-down (scan-core's
    default 60 s would abort almost every point)."""
    cfg, brain = _brain()
    try:
        m = _by_id(build_manifest(brain))
        for n in (1, 2):
            t = m[f"setpoint_{n}"]
            # tol: the 331 rounds setpoints above 100 K (104.408 -> 104.40);
            # a scan must accept that echo (tests/test_setpoint_rounding.py)
            assert t["settle"] == {"policy": "adopt_then_flag",
                                   "setpoint_key": f"setpoint_{n}_K",
                                   "flag_key": f"stable_{n}", "tol": 0.02}
            assert t["set"] == {"verb": "set_setpoint", "arg": "setpoint_K",
                                "extra": {"loop": n}}
        t = m["setpoint_1"]
        span = t["max"] - t["min"]
        assert t["timeout_s"] > span / (cfg.temperature.slowest_rate_K_per_min / 60.0)
        rev = build_manifest(brain)["revision"]
        cfg.temperature.slowest_rate_K_per_min = 0.5
        m2 = _by_id(build_manifest(brain))
        assert m2["setpoint_1"]["timeout_s"] > t["timeout_s"]
        assert build_manifest(brain)["revision"] != rev
    finally:
        brain.shutdown()


def test_the_hardware_ramp_block():
    cfg, brain = _brain()
    try:
        r = _by_id(build_manifest(brain))["setpoint_2"]["ramp"]
        assert r["kind"] == "hardware"
        assert r["start"] == {"verb": "ramp_setpoint",
                              "args": {"to": "setpoint_K", "rate": "rate_K_per_s"},
                              "extra": {"loop": 2}}
        assert r["stop"] == {"verb": "ramp_stop", "extra": {"loop": 2}}
        assert r["rate"]["unit"] == "K/s"
        assert r["done"] == {"key": "ramping_2", "id_key": "ramp_id_2"}
        assert r["readback"]["measured"] is True
    finally:
        brain.shutdown()


def test_safety_action_and_help_on_everything():
    cfg, brain = _brain()
    try:
        m = _by_id(build_manifest(brain))
        # the heater-off action is usable in a scan routine
        assert m["heater_off"]["kind"] == "action"
        assert m["heater_off"]["wait"] == {"ready": {"policy": "immediate"}}
        assert m["heater_range"]["settle"] == {"policy": "echoes", "key": "heater_range"}
        # CLAUDE.md: every variable is described
        assert not [p["id"] for p in m.values() if not str(p.get("help", "")).strip()]
        # detectors say they are LIVE values, not fresh readings
        assert "LIVE" in m["temperature_a"]["help"]
    finally:
        brain.shutdown()


def test_every_read_path_exists_in_status():
    """A descriptor pointing at a key the status does not have is a blank widget."""
    from ls331.net.protocol import status_to_dict
    cfg, brain = _brain()
    try:
        st = status_to_dict(brain.status())
        for p in build_manifest(brain)["parameters"]:
            if p.get("read_path"):
                assert p["read_path"][0] in st, p["id"]
    finally:
        brain.shutdown()
