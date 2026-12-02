"""AUTO CRYSTAL (filters.auto_switch, 2026-12-02) and the settle after a
crystal switch.

The problem it fixes: a magneto-optical spectrum scan 500 -> 1000 nm used to
clamp every point beyond the active crystal's edge AT that edge (a warn event
nobody sees in a scan) and record the WRONG wavelength. Now a set outside the
active crystal selects the crystal that covers it, and the scan's settle waits
filters.switch_settle_s for the light after the switch.

The settle is evaluated here exactly as scan-core does it (adopt_then_flag,
from the manifest's own settle block): the read-back must echo the request AND
the per-line settled flag must be True.
"""

import time

import pytest

from superk.config import Config, N_LINES
from superk.net.describe import build_manifest, read_path
from superk.net.protocol import status_to_dict
from superk.sim_system import build_sim_system

SETTLE_S = 0.6          # small, so the tests are quick; default is 10 s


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
    """scan-core's adopt_then_flag, driven by the manifest's settle block."""
    d = _by_id(build_manifest(laser))[pid]
    s = d["settle"]
    assert s["policy"] == "adopt_then_flag"
    st = status_to_dict(laser.status())
    idx = s.get("index")
    sp_path = [s["setpoint_key"]] + ([idx] if idx is not None else [])
    fl_path = [s["flag_key"]] + ([idx] if idx is not None else [])
    sp = read_path(st, sp_path)
    if isinstance(target, str):
        adopted = sp == target
    else:
        adopted = sp is not None and abs(sp - target) <= s.get("tol", 1e-6)
    return adopted and bool(read_path(st, fl_path))


def test_auto_crystal_is_on_by_default():
    assert Config().filters.auto_switch is True
    assert Config().filters.switch_settle_s == 10.0


def test_set_across_the_edge_switches_crystal_and_does_not_clamp(rig):
    laser, backend, events = rig
    assert laser.active_filter() == "VIS-nIR"
    laser.set_wavelength(1, 1000.0)
    assert laser.active_filter() == "nIR2"
    assert backend.read_crystal() == 2
    assert backend.read_wavelength(0) == 1000.0          # not 900
    assert laser.wavelength_range() == (800.0, 1400.0)
    assert not any(lvl == "warn" and "line 1" in m for lvl, m in events)
    assert any("(auto)" in m for _, m in events)
    assert wait_for(lambda: laser.status().filter == "nIR2")


def test_overlap_prefers_the_active_crystal(rig):
    laser, backend, _ = rig
    laser.set_wavelength(1, 850.0)                      # in VIS-nIR AND nIR2
    assert laser.active_filter() == "VIS-nIR"
    assert ("select_crystal", 2) not in backend.writes
    laser.set_wavelength(1, 1000.0)                     # -> nIR2
    laser.set_wavelength(1, 850.0)                      # still nIR2: no switch back
    assert laser.active_filter() == "nIR2"
    assert backend.writes.count(("select_crystal", 1)) == 0


def test_a_wavelength_no_crystal_covers_is_still_clamped(rig):
    laser, backend, events = rig
    laser.set_wavelength(1, 3000.0)
    assert laser.active_filter() == "VIS-nIR"
    assert backend.read_wavelength(0) == 900.0
    assert any(lvl == "warn" and "clamped" in m for lvl, m in events)
    laser.set_wavelength(1, 300.0)
    assert backend.read_wavelength(0) == 500.0


def test_other_lines_are_reclamped_and_warned(rig):
    laser, backend, events = rig
    laser.set_line(2, 600.0, 40.0)                      # a lit line in VIS-nIR only
    laser.set_wavelength(1, 1200.0)                     # -> nIR2 (800..1400)
    assert backend.read_wavelength(1) == 800.0
    assert any(lvl == "warn" and "line 2" in m and "outside" in m for lvl, m in events)


def test_auto_off_keeps_the_old_clamp(rig):
    laser, backend, _ = rig
    laser.cfg.filters.auto_switch = False
    laser.set_wavelength(1, 1000.0)
    assert laser.active_filter() == "VIS-nIR"
    assert backend.read_wavelength(0) == 900.0


def test_rf_off_select_on_order_around_an_auto_switch(rig):
    """The SELECT's RF switch must not move under RF power (SDK 6.10): RF off,
    select, lines re-sent, RF back on -- the sim raises if the order is wrong."""
    laser, backend, _ = rig
    laser.set_rf(True)
    n0 = len(backend.writes)
    laser.set_wavelength(1, 1000.0)
    w = backend.writes[n0:]
    names = [x[0] for x in w]
    i_off = w.index(("set_rf", False))
    i_sel = w.index(("select_crystal", 2))
    i_on = w.index(("set_rf", True))
    assert i_off < i_sel < i_on
    # every line re-sent between the select and RF on, line 1 at its NEW value
    sent = [x for x in w[i_sel:i_on] if x[0] == "set_wavelength"]
    assert len(sent) == N_LINES and ("set_wavelength", 0, 1000.0) in sent
    assert names.count("select_crystal") == 1
    assert backend.read_rf() is True


def test_failed_auto_switch_keeps_crystal_and_line(rig):
    laser, backend, _ = rig
    del backend._ranges[4]                               # IR cable not there
    before = laser.status().wavelength_set_nm[0]
    with pytest.raises(Exception, match="not connected"):
        laser.set_wavelength(1, 1600.0)                  # only IR covers it
    assert laser.active_filter() == "VIS-nIR"
    assert laser._wl[0] == before


def test_describe_limits_are_the_union_in_auto_mode_and_per_crystal_otherwise(rig):
    laser, _, _ = rig
    m_auto = build_manifest(laser)
    wl = _by_id(m_auto)["wavelength_1"]
    assert (wl["min"], wl["max"]) == (500.0, 2000.0)
    assert "selects the crystal" in wl["help"]
    laser.cfg.filters.auto_switch = False
    m_off = build_manifest(laser)
    wl = _by_id(m_off)["wavelength_1"]
    assert (wl["min"], wl["max"]) == (500.0, 900.0)
    assert m_off["revision"] != m_auto["revision"]
    laser.set_filter("IR")
    m_ir = build_manifest(laser)
    assert (_by_id(m_ir)["wavelength_1"]["min"]) == 1100.0
    assert m_ir["revision"] != m_off["revision"]


def test_settle_timeout_outlasts_the_switch_settle(rig):
    laser, _, _ = rig
    laser.cfg.filters.switch_settle_s = 45.0
    d = _by_id(build_manifest(laser))
    for pid in ("wavelength_1", "wavelength_8", "filter"):
        assert d[pid]["timeout_s"] > 45.0
        assert d[pid]["settle"]["policy"] == "adopt_then_flag"


def test_settle_waits_for_the_switch(rig):
    laser, _, _ = rig
    t0 = time.monotonic()
    laser.set_wavelength(1, 1000.0)
    # the read-back echoes at once, but the light is not settled yet
    assert wait_for(lambda: laser.status().wavelength_nm[0] == 1000.0)
    st = laser.status()
    assert st.crystal_settled is False and st.wavelength_settled == [False] * N_LINES
    assert 0 < st.switch_remaining_s <= SETTLE_S
    assert not settled(laser, "wavelength_1", 1000.0)
    assert wait_for(lambda: settled(laser, "wavelength_1", 1000.0), timeout=3.0)
    assert time.monotonic() - t0 >= SETTLE_S - 0.02
    assert laser.status().switch_remaining_s == 0.0


def test_settle_is_immediate_without_a_switch(rig):
    laser, _, _ = rig
    t0 = time.monotonic()
    laser.set_wavelength(1, 700.0)
    assert wait_for(lambda: settled(laser, "wavelength_1", 700.0))
    assert time.monotonic() - t0 < SETTLE_S / 2
    assert laser.status().crystal_settled is True


def test_no_frame_shows_the_new_wavelength_as_settled(rig):
    """gotcha #2 / #28: from the moment the read-back echoes the new value,
    the settled flag must already be False -- sample status() fast."""
    laser, _, _ = rig
    seen = []
    import threading
    stop = threading.Event()

    def watch():
        while not stop.is_set():
            st = laser.status()
            seen.append((st.wavelength_nm[0], st.crystal_settled, time.monotonic()))

    th = threading.Thread(target=watch, daemon=True)
    th.start()
    t0 = time.monotonic()
    laser.set_wavelength(1, 1000.0)
    wait_for(lambda: laser.status().crystal_settled, timeout=3.0)
    stop.set(); th.join()
    early = [s for wl, s, t in seen if wl == 1000.0 and t < t0 + SETTLE_S - 0.05]
    assert early and not any(early)


def test_explicit_crystal_switch_settles_too(rig):
    laser, _, _ = rig
    laser.set_filter("nIR2")
    assert not settled(laser, "filter", "nIR2")
    assert wait_for(lambda: settled(laser, "filter", "nIR2"), timeout=3.0)
    # selecting the crystal that is already active is not a switch
    laser.set_filter("nIR2")
    assert laser.status().crystal_settled is True


def test_sweep_refuses_to_cross_a_crystal_edge_in_auto_mode(rig):
    laser, _, _ = rig
    with pytest.raises(ValueError, match="cannot switch crystals.*nIR2"):
        laser.ramp_wavelength(1, 1000.0, 10.0)
    assert laser.active_filter() == "VIS-nIR"


def test_adopt_on_start_writes_nothing_and_is_settled():
    cfg = Config()
    laser, backend = build_sim_system(cfg)
    backend.preset(crystal=2, rf=True, wavelengths_nm=[1000.0] * N_LINES,
                   amplitudes_pct=[0.0] * N_LINES, watchdog_s=cfg.hardware.watchdog_s)
    laser.start()
    try:
        assert backend.writes == []
        assert laser.active_filter() == "nIR2"
        st = laser.status()
        assert st.crystal_settled is True and st.auto_crystal is True
        assert (st.limit_min_nm, st.limit_max_nm) == (500.0, 2000.0)
    finally:
        laser.shutdown()


# ---- a GAP between two crystals (the MO laser, 2026-12-02) ----------------------

@pytest.fixture
def gap_rig():
    # The MO setup's SELECT: VIS/nIR 500-810 nm, nIR/IR 830-1400 nm -- no overlap.
    cfg = Config()
    cfg.hardware.sim_warmup_s = 0.0
    cfg.hardware.poll_hz = 20.0
    cfg.filters.switch_settle_s = SETTLE_S
    cfg.filters.names = "VIS-nIR,nIR-IR"
    cfg.filters.min_nm = "500,830"
    cfg.filters.max_nm = "810,1400"
    cfg.filters.crystal = "1,2"
    laser, backend = build_sim_system(cfg)
    events = []
    laser._on_event = lambda lvl, msg: events.append((lvl, msg))
    laser.start()
    yield laser, backend, events
    laser.shutdown()


def test_a_wavelength_in_the_gap_between_crystals_is_refused(gap_rig):
    # Lukas: refuse, do not clamp -- 820 nm clamped to 810 would be filed as 820.
    laser, backend, events = gap_rig
    laser.set_wavelength(1, 700)
    before = list(laser.status().wavelength_nm)
    with pytest.raises(ValueError, match="gap between VIS-nIR .*810.* and nIR-IR .*830"):
        laser.set_wavelength(1, 820)
    assert list(laser.status().wavelength_nm) == before     # nothing written
    assert laser.active_filter() == "VIS-nIR"
    # the edges themselves are fine, and the switch across the gap still works
    laser.set_wavelength(1, 810)
    laser.set_wavelength(1, 830)
    assert laser.active_filter() == "nIR-IR"
    with pytest.raises(ValueError, match="gap"):
        laser.ramp_wavelength(1, 815, 1.0)


def test_outside_the_whole_table_is_still_clamped_not_refused(gap_rig):
    laser, backend, events = gap_rig
    laser.set_wavelength(1, 700)
    laser.set_wavelength(1, 300)                              # below every crystal
    assert any(lvl == "warn" and "clamped" in m for lvl, m in events)


def test_a_gap_wavelength_reply_asks_a_scan_to_skip_the_point(gap_rig):
    # Lukas, MO PC 2026-12-02: a scan through the gap should warn and leave
    # that point out, not stop. The laser still refuses (nothing written); the
    # service marks the reply "skip_point" and scan-core skips just that point.
    # Any other refusal carries no such mark.
    from superk.laser import WavelengthInGap
    from superk.net.service import SuperkService
    laser, backend, events = gap_rig
    laser.set_wavelength(1, 700)
    with pytest.raises(WavelengthInGap):
        laser.set_wavelength(1, 820)
    before = list(laser.status().wavelength_set_nm)
    svc = SuperkService(laser, host="127.0.0.1", cmd_port=29611, pub_port=29612)
    r = svc._dispatch({"cmd": "set_wavelength", "line": 1, "wavelength_nm": 820})
    assert r["ok"] is False and r["skip_point"] is True and "gap" in r["error"]
    assert list(laser.status().wavelength_set_nm) == before     # nothing written
    r = svc._dispatch({"cmd": "set_wavelength", "line": 9, "wavelength_nm": 700})
    assert r["ok"] is False and "skip_point" not in r           # an ordinary refusal
