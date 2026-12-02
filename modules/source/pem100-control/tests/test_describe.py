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

from pem100.config import Config
from pem100.sim_system import build_sim_system
from pem100.net.describe import build_manifest, read_path
from pem100.net.service import Pem100Service
from pem100.net.client import Pem100Client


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
        assert m["module"] == "pem100"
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
        cfg.limits.wavelength_max_nm = 1100.0
        assert build_manifest(brain)["revision"] != rev0,             "revision ignored a limit change"
        cfg.limits.wavelength_max_nm = 19999.9
        assert build_manifest(brain)["revision"] == rev0,             "revision is a counter, not derived from the manifest"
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
    svc = Pem100Service(brain, host="127.0.0.1", cmd_port=19106, pub_port=19107)
    svc.start()
    client = None
    try:
        client = Pem100Client(host="127.0.0.1", cmd_port=19106, pub_port=19107)
        client.start()
        m = client.describe()
        assert m["module"] == "pem100"

        direct = client._cmd({"cmd": "status"})["status"]
        assert direct["describe_rev"] == m["revision"], \
            "the status command reply and the manifest disagree"
    finally:
        if client is not None:
            client.shutdown()
        svc.stop()


def test_limits_come_from_the_config():
    cfg, brain = _brain()
    try:
        m = _by_id(build_manifest(brain))
        assert (m["wavelength"]["min"], m["wavelength"]["max"]) ==             (cfg.limits.wavelength_min_nm, cfg.limits.wavelength_max_nm)
        assert (m["retardation"]["min"], m["retardation"]["max"]) ==             (cfg.limits.retardation_min_waves, cfg.limits.retardation_max_waves)
    finally:
        brain.shutdown()


def test_every_descriptor_has_help():
    cfg, brain = _brain()
    try:
        for p in build_manifest(brain)["parameters"]:
            assert len(p.get("help", "")) > 20, p["id"]
    finally:
        brain.shutdown()


def test_scannable_knobs_wait_on_the_target_echo_and_busy():
    """wavelength is zipped with the laser in a scan: its settle rule must be
    the target echo + busy, with a tol that covers the 0.1 nm rounding."""
    cfg, brain = _brain()
    try:
        m = _by_id(build_manifest(brain))
        for pid, key, step in (("wavelength", "wavelength_target_nm", 0.1),
                               ("retardation", "retardation_target_waves", 0.001)):
            st = m[pid]["settle"]
            assert st["policy"] == "adopt_then_flag"
            assert st["setpoint_key"] == key
            assert st["flag_key"] == "busy" and st["invert"] is True
            assert step / 2 <= st["tol"] < step
    finally:
        brain.shutdown()


def test_settle_rule_holds_against_the_live_status():
    """Replay scan-core's adopt_then_flag on our own status frames: it must
    not pass before the read-back, and must pass after."""
    import time
    from pem100.net.protocol import status_to_dict
    cfg, brain = _brain()
    try:
        st = _by_id(build_manifest(brain))["wavelength"]["settle"]

        def settled(target):
            d = status_to_dict(brain.status())
            return (abs(d[st["setpoint_key"]] - target) <= st["tol"]
                    and not d[st["flag_key"]])
        target = 700.04                          # rounds to 700.0 on the box
        brain.set_wavelength(target)
        assert not settled(target)               # right after the reply: busy
        t0 = time.monotonic()
        while not settled(target) and time.monotonic() - t0 < 5:
            time.sleep(0.01)
        assert settled(target)
        assert brain.status().wavelength_nm == 700.0   # and the box IS there
    finally:
        brain.shutdown()


# ---- declared types: how scan-core STORES each detector (developer notes 4b) ---

def _fits(d, v):
    """Does status value `v` fit descriptor `d` the way scan-core stores it?
    (bool a bool, int a whole number inside an INDICATOR's min/max, enum one
    of its options; None = not measured always fits.)"""
    if v is None:
        return True
    t = d["type"]
    if t == "bool":
        return isinstance(v, bool)
    if t == "int":
        if isinstance(v, bool) or not isinstance(v, int):
            return False
        if d["kind"] == "indicator":
            return d.get("min", v) <= v <= d.get("max", v)
        return True
    if t == "enum":
        return v in d["options"]
    if t == "string":
        return isinstance(v, str)
    if t == "float":
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    return True


def _check_types(brain):
    """Every indicator/control read from status fits its declared type."""
    from pem100.net.protocol import status_to_dict
    st = status_to_dict(brain.status())
    for d in build_manifest(brain)["parameters"]:
        if d.get("read_path") and d["kind"] in ("indicator", "control"):
            v = read_path(st, d["read_path"])
            assert _fits(d, v), f"{d['id']}: {v!r} does not fit {d}"
    return st


def test_every_status_value_fits_its_declared_type():
    """Before and after a set: flags are bools, texts strings, values floats."""
    import time
    cfg, brain = _brain()
    try:
        _check_types(brain)
        brain.set_inhibit(True)
        brain.set_wavelength(800.0)
        time.sleep(0.5)
        _check_types(brain)
    finally:
        brain.shutdown()
