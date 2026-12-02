"""The OVERLAP RULE of auto crystal and the PINNED crystal (crystal_index),
2026-12-02.

Lukas, on the 800-900 nm overlap of VIS-nIR and nIR2: "allow to select
option. I see possibility to scan both full ranges for signal alignment."
So:
  * filters.overlap = "keep" (default: the active crystal stays) or
    "switch_at" (a fixed crossover filters.switch_nm, default 828 nm; a pair
    whose overlap does not contain it switches in the middle of its overlap),
    settable live (set_overlap);
  * crystal_index (an INT control a scan can set or sweep) selects AND PINS a
    crystal: a wavelength it covers is set on it, one it does not cover is
    REFUSED -- no point can be recorded under the wrong crystal or at a
    clamped wavelength.

Settles are evaluated from the manifest's own settle block, as scan-core does.
"""

import time

import pytest

from superk.config import Config, N_LINES
from superk.net.client import SuperkClient
from superk.net.describe import build_manifest, read_path
from superk.net.protocol import status_to_dict
from superk.net.service import SuperkService
from superk.sim_system import build_sim_system

SETTLE_S = 0.3          # small, so the tests are quick; default is 10 s
CMD_PORT, PUB_PORT = 17350, 17351      # this module's test range: 17340..17359


def wait_for(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def rig():
    cfg = Config()
    cfg.hardware.sim_warmup_s = 0.0
    cfg.hardware.poll_hz = 20.0
    cfg.filters.switch_settle_s = SETTLE_S
    laser, backend = build_sim_system(cfg)
    events = []
    laser._on_event = lambda lvl, msg: events.append((lvl, msg))
    laser.start()
    yield laser, backend, events
    laser.shutdown()


def _by_id(m):
    return {p["id"]: p for p in m["parameters"]}


def settled(laser, pid, target):
    """scan-core's adopt_then_flag / echoes, driven by the manifest."""
    d = _by_id(build_manifest(laser))[pid]
    s = d["settle"]
    st = status_to_dict(laser.status())
    idx = s.get("index")
    tail = [idx] if idx is not None else []

    def same(v):
        if isinstance(target, str):
            return v == target
        return v is not None and abs(v - target) <= s.get("tol", 1e-6)

    if s["policy"] == "echoes":
        return same(read_path(st, [s["key"]] + tail))
    assert s["policy"] == "adopt_then_flag"
    return (same(read_path(st, [s["setpoint_key"]] + tail))
            and bool(read_path(st, [s["flag_key"]] + tail)))


def selects(backend):
    return [w for w in backend.writes if w[0] == "select_crystal"]


# ---- the rule --------------------------------------------------------------

def test_defaults_keep_and_828():
    f = Config().filters
    assert f.overlap == "keep" and f.switch_nm == 828.0
    assert f.auto_switch is True and f.switch_settle_s == 10.0


def test_keep_is_unchanged(rig):
    laser, backend, _ = rig
    assert laser.overlap_rule() == "keep"
    laser.set_wavelength(1, 850.0)                       # overlap: stays VIS-nIR
    assert laser.active_filter() == "VIS-nIR" and selects(backend) == []
    laser.set_wavelength(1, 1000.0)                      # -> nIR2
    laser.set_wavelength(1, 820.0)                       # overlap: stays nIR2
    assert laser.active_filter() == "nIR2"
    assert selects(backend) == [("select_crystal", 2)]


def test_switch_at_upward(rig):
    laser, backend, _ = rig
    laser.set_overlap("switch_at")
    laser.set_wavelength(1, 827.9)                       # below: VIS-nIR, no switch
    assert laser.active_filter() == "VIS-nIR" and selects(backend) == []
    laser.set_wavelength(1, 828.0)                       # AT the crossover: upper
    assert laser.active_filter() == "nIR2"
    assert backend.read_wavelength(0) == 828.0
    laser.set_wavelength(1, 850.0)
    assert laser.active_filter() == "nIR2"
    assert selects(backend) == [("select_crystal", 2)]


def test_switch_at_downward(rig):
    laser, backend, _ = rig
    laser.set_filter("nIR2")
    n0 = len(selects(backend))
    laser.set_overlap("switch_at")
    laser.set_wavelength(1, 880.0)                       # above: stays nIR2
    assert laser.active_filter() == "nIR2" and len(selects(backend)) == n0
    laser.set_wavelength(1, 827.999)                     # below: back to VIS-nIR
    assert laser.active_filter() == "VIS-nIR"
    assert backend.read_wavelength(0) == pytest.approx(827.999, abs=0.001)
    assert selects(backend)[-1] == ("select_crystal", 1)


def test_switch_at_with_another_crossover(rig):
    laser, backend, _ = rig
    laser.set_overlap("switch_at", 860.0)
    laser.set_wavelength(1, 850.0)
    assert laser.active_filter() == "VIS-nIR"
    laser.set_wavelength(1, 860.0)
    assert laser.active_filter() == "nIR2"


def test_a_pair_without_the_switch_point_crosses_in_the_middle(rig):
    """nIR2 (800-1400) / IR (1100-2000): 828 nm is not in their overlap, so
    their crossover is the middle of 1100..1400 = 1250 nm."""
    laser, _, _ = rig
    laser.set_overlap("switch_at")
    assert ("nIR2", "IR", 1250.0) in laser.crossovers()
    assert ("VIS-nIR", "nIR2", 828.0) in laser.crossovers()
    laser.set_wavelength(1, 1249.0)
    assert laser.active_filter() == "nIR2"
    laser.set_wavelength(1, 1250.0)
    assert laser.active_filter() == "IR"
    laser.set_wavelength(1, 1200.0)                      # back below
    assert laser.active_filter() == "nIR2"


def test_rule_changed_at_runtime_applies_to_the_next_set(rig):
    laser, backend, _ = rig
    laser.set_wavelength(1, 1000.0)                      # -> nIR2
    n_writes = len(backend.writes)
    laser.set_overlap("switch_at")
    assert len(backend.writes) == n_writes               # nothing written to the laser
    assert laser.active_filter() == "nIR2"               # no switch by itself
    assert laser.status().overlap == "switch_at"
    laser.set_wavelength(1, 820.0)                       # now the crossover decides
    assert laser.active_filter() == "VIS-nIR"
    laser.set_overlap("keep")
    laser.set_wavelength(1, 1000.0)
    laser.set_wavelength(1, 820.0)
    assert laser.active_filter() == "nIR2"               # keep again
    assert laser.cfg.filters.overlap == "keep"


def test_set_overlap_validates_and_clamps(rig):
    laser, _, events = rig
    with pytest.raises(ValueError, match="keep, switch_at"):
        laser.set_overlap("sometimes", 850.0)
    assert laser.overlap_rule() == "keep" and laser.switch_nm() == 828.0   # untouched
    with pytest.raises(ValueError):
        laser.set_overlap(None, float("nan"))
    laser.set_overlap(None, 3000.0)
    assert laser.switch_nm() == 2000.0
    assert any(lvl == "warn" and "clamped" in m for lvl, m in events)


def test_unknown_rule_in_config_is_keep(rig):
    laser, _, events = rig
    laser.cfg.filters.overlap = "nonsense"
    assert laser.overlap_rule() == "keep"
    laser.apply_config()
    assert laser.cfg.filters.overlap == "keep"
    assert any("unknown" in m for _, m in events)


def test_sweep_inside_the_active_crystal_ignores_the_crossover(rig):
    """A sweep never switches; with switch_at it may still run past the
    crossover as long as the active crystal covers the target."""
    laser, _, _ = rig
    laser.set_overlap("switch_at")
    laser.set_wavelength(1, 800.0)                       # VIS-nIR
    laser.ramp_wavelength(1, 880.0, 100.0)               # past 828, still VIS-nIR
    assert wait_for(lambda: not laser.status().ramping, timeout=5.0)
    assert laser.active_filter() == "VIS-nIR"
    with pytest.raises(ValueError, match="cannot switch crystals"):
        laser.ramp_wavelength(1, 1000.0, 10.0)


# ---- crystal_index: select + pin ---------------------------------------------

def test_crystal_index_selects_pins_and_settles(rig):
    laser, backend, events = rig
    laser.set_crystal_index(1)
    assert laser.active_filter() == "nIR2" and laser.crystal_pinned()
    assert backend.read_crystal() == 2
    assert not settled(laser, "crystal_index", 1)        # light not usable yet
    assert wait_for(lambda: settled(laser, "crystal_index", 1), timeout=3.0)
    st = laser.status()
    assert st.crystal_index == 1 and st.crystal_pinned is True
    assert any("PINNED" in m for _, m in events)
    # the limits of the lines are now the pinned crystal's
    assert (st.limit_min_nm, st.limit_max_nm) == (800.0, 1400.0)


def test_crystal_index_rejects_bad_values(rig):
    laser, _, _ = rig
    for bad in (3, -1, 1.5, "x", True, float("nan")):
        with pytest.raises(ValueError):
            laser.set_crystal_index(bad)
    assert not laser.crystal_pinned() and laser.active_filter() == "VIS-nIR"
    laser.set_crystal_index(2.0)                         # a whole float is fine
    assert laser.active_filter() == "IR"


def test_pinned_crystal_refuses_what_it_does_not_cover(rig):
    laser, backend, _ = rig
    laser.set_crystal_index(0)                           # VIS-nIR 500..900
    laser.set_wavelength(1, 700.0)
    n = len(backend.writes)
    with pytest.raises(ValueError, match="PINNED"):
        laser.set_wavelength(1, 1000.0)                  # nIR2 would cover it
    with pytest.raises(ValueError, match="PINNED"):
        laser.set_wavelength(1, 3000.0)                  # nobody covers it
    with pytest.raises(ValueError, match="PINNED"):
        laser.ramp_wavelength(1, 1000.0, 10.0)
    assert len(backend.writes) == n                      # nothing written
    assert laser.active_filter() == "VIS-nIR" and backend.read_wavelength(0) == 700.0


def test_pin_wins_over_switch_at_in_the_overlap(rig):
    laser, backend, _ = rig
    laser.set_overlap("switch_at")
    laser.set_crystal_index(0)
    laser.set_wavelength(1, 890.0)                       # rule says nIR2; pin says no
    assert laser.active_filter() == "VIS-nIR"
    laser.set_crystal_index(1)
    laser.set_wavelength(1, 805.0)                       # rule says VIS-nIR; pin says no
    assert laser.active_filter() == "nIR2"
    assert backend.read_wavelength(0) == 805.0


def test_release_and_set_filter_end_the_pin(rig):
    laser, _, _ = rig
    laser.set_crystal_index(0)
    assert laser.release_crystal() is True
    assert laser.release_crystal() is False
    laser.set_wavelength(1, 1000.0)                      # auto crystal works again
    assert laser.active_filter() == "nIR2"
    laser.set_crystal_index(1)
    laser.set_filter("VIS-nIR")                          # a plain choice: no pin
    assert not laser.crystal_pinned()
    laser.set_wavelength(1, 1000.0)
    assert laser.active_filter() == "nIR2"


def test_failed_pin_switch_does_not_pin(rig):
    laser, backend, _ = rig
    del backend._ranges[4]                               # IR cable not there
    with pytest.raises(Exception, match="not connected"):
        laser.set_crystal_index(2)
    assert not laser.crystal_pinned() and laser.active_filter() == "VIS-nIR"


def _set_and_wait(laser, pid, setter, value):
    setter()
    assert wait_for(lambda: settled(laser, pid, value), timeout=5.0), (pid, value)


@pytest.mark.parametrize("rule", ["keep", "switch_at"])
def test_both_full_ranges_scan_pattern(rig, rule):
    """What a scan does with an outer crystal_index axis (or a zip of
    crystal_index 0,0,..,1,1 with wavelength 500..900, 800..1300): every
    point is measured on the CHOSEN crystal at the REQUESTED wavelength, the
    overlap on both crystals -- whatever the overlap rule."""
    laser, backend, _ = rig
    laser.set_overlap(rule)
    laser.set_line(1, 650.0, 50.0)
    plan = [(0, [500.0 + 50 * k for k in range(9)]),          # 500..900
            (1, [800.0 + 50 * k for k in range(11)])]         # 800..1300
    seen = []
    for idx, wls in plan:
        _set_and_wait(laser, "crystal_index", lambda: laser.set_crystal_index(idx), idx)
        for wl in wls:
            _set_and_wait(laser, "wavelength_1", lambda: laser.set_wavelength(1, wl), wl)
            st = laser.status()
            seen.append((idx, wl, st.crystal_index, st.filter, st.wavelength_nm[0]))
    for idx, wl, got_idx, name, got_wl in seen:
        assert got_idx == idx and name == laser.filter_names()[idx]
        assert got_wl == pytest.approx(wl, abs=0.002)
    overlap = {(idx, wl) for idx, wl, *_ in seen if 800.0 <= wl <= 900.0}
    assert overlap == {(i, w) for i in (0, 1) for w in (800.0, 850.0, 900.0)}
    # exactly one switch (VIS-nIR -> nIR2) in the whole pattern
    assert selects(backend) == [("select_crystal", 2)]
    laser.release_crystal()


def test_adopt_on_start_writes_nothing_and_pins_nothing():
    cfg = Config()
    cfg.filters.overlap = "switch_at"
    laser, backend = build_sim_system(cfg)
    backend.preset(crystal=2, rf=True, wavelengths_nm=[820.0] * N_LINES,
                   amplitudes_pct=[0.0] * N_LINES, watchdog_s=cfg.hardware.watchdog_s)
    laser.start()
    try:
        assert backend.writes == []                       # 820 nm on nIR2 is LEFT
        st = laser.status()
        assert st.filter == "nIR2" and st.crystal_pinned is False
        assert st.overlap == "switch_at" and st.switch_nm == 828.0
        assert wait_for(lambda: laser.status().crystal_index == 1)
    finally:
        laser.shutdown()


# ---- describe ---------------------------------------------------------------

NEW_IDS = ("crystal_index", "crystal_pinned", "release_crystal",
           "crystal_overlap", "switch_wavelength")


def test_describe_new_variables(rig):
    laser, _, _ = rig
    d = _by_id(build_manifest(laser))
    for pid in NEW_IDS:
        assert len(d[pid].get("help", "")) > 40, pid
    ci = d["crystal_index"]
    assert ci["kind"] == "control" and ci["type"] == "int"
    assert (ci["min"], ci["max"]) == (0, 2)
    assert ci["set"] == {"verb": "set_crystal_index", "arg": "index"}
    assert ci["settle"]["policy"] == "adopt_then_flag" and ci["timeout_s"] > SETTLE_S
    for txt in ("0 = VIS-nIR", "1 = nIR2", "2 = IR"):
        assert txt in ci["help"]
    ov = d["crystal_overlap"]
    assert ov["type"] == "enum" and ov["options"] == ["keep", "switch_at"]
    sw = d["switch_wavelength"]
    assert (sw["min"], sw["max"]) == (500.0, 2000.0) and sw["unit"] == "nm"
    assert d["release_crystal"]["kind"] == "action"


def test_describe_revision_moves_with_pin_rule_and_table(rig):
    laser, _, _ = rig
    r0 = build_manifest(laser)["revision"]
    laser.set_overlap("switch_at")
    r1 = build_manifest(laser)["revision"]
    assert r1 != r0
    assert "crossover" in _by_id(build_manifest(laser))["wavelength_1"]["help"]
    laser.set_crystal_index(0)
    m = build_manifest(laser)
    assert m["revision"] != r1
    wl = _by_id(m)["wavelength_1"]
    assert (wl["min"], wl["max"]) == (500.0, 900.0) and "PINNED" in wl["help"]
    laser.release_crystal()
    r3 = build_manifest(laser)["revision"]
    laser.cfg.filters.names = "VIS-nIR,nIR2"
    laser.cfg.filters.min_nm, laser.cfg.filters.max_nm = "500,800", "900,1400"
    laser.cfg.filters.crystal = "1,2"
    m = build_manifest(laser)
    assert m["revision"] != r3 and _by_id(m)["crystal_index"]["max"] == 1


# ---- over the wire --------------------------------------------------------------

def test_over_the_wire():
    cfg = Config()
    cfg.hardware.sim_warmup_s = 0.0
    cfg.hardware.poll_hz = 20.0
    cfg.filters.switch_settle_s = SETTLE_S
    laser, _ = build_sim_system(cfg)
    svc = SuperkService(laser, host="127.0.0.1", cmd_port=CMD_PORT, pub_port=PUB_PORT,
                        status_hz=20.0)
    svc.start()
    cli = SuperkClient(host="127.0.0.1", cmd_port=CMD_PORT, pub_port=PUB_PORT,
                       timeout_ms=2000)
    try:
        time.sleep(0.3)
        cli.set_overlap("switch_at", 850.0)
        assert wait_for(lambda: cli.status().overlap == "switch_at"
                        and cli.status().switch_nm == 850.0)
        assert cli.get_config().filters.overlap == "switch_at"
        cli.set_wavelength(1, 860.0)
        assert wait_for(lambda: cli.status().filter == "nIR2")
        cli.set_crystal_index(0)
        assert wait_for(lambda: cli.status().crystal_pinned
                        and cli.status().crystal_index == 0)
        with pytest.raises(ValueError, match="PINNED"):
            cli.set_wavelength(1, 1000.0)
        assert cli.release_crystal() is True
        assert wait_for(lambda: not cli.status().crystal_pinned)
        r = cli._cmd({"cmd": "set_overlap"})
        assert r["ok"] is False
        r = cli._cmd({"cmd": "set_overlap", "overlap": "maybe"})
        assert r["ok"] is False and "keep" in r["error"]
    finally:
        cli.shutdown()
        svc.stop()
        time.sleep(0.2)
