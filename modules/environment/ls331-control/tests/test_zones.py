"""The ZONE TABLE (control mode "zone"): the brain against the simulator, and
the real backend's ZONE / ZONE? strings against a fake instrument. Offline.

What matters:
  * start READS both tables and writes nothing;
  * a table written is read back, so what is shown is what the 331 holds;
  * every row is checked before ANY is written, and a value outside the
    limits is REFUSED, never clamped (a table acts later, unattended);
  * limits.max_heater_range also holds in zone mode, where the 331 sets the
    range itself;
  * in zone mode the (simulated) 331 takes the gains and range from the zone
    the setpoint falls in.
"""

import pytest

from ls331.backends.base import Zone, used_zones, zone_for
from ls331.backends.lakeshore331 import LakeShore331
from ls331.config import Config
from ls331.sim_system import build_sim_system


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _make(cfg=None, **kw):
    clock = FakeClock()
    cfg = cfg or Config()
    kw.setdefault("seed", 1)
    ctrl, sim = build_sim_system(cfg, clock=clock, **kw)
    events = []
    ctrl._on_event = lambda level, msg: events.append((level, msg))
    ctrl.start(poll=False)
    return ctrl, sim, events


def _spy_zone_writes(sim):
    sim.zone_writes = []
    real = sim.set_zone

    def spy(*a):
        sim.zone_writes.append(a[:2])
        return real(*a)
    sim.set_zone = spy


def _row(top, rng="low", p=50.0, i=20.0, d=0.0, mout=0.0, **kw):
    return dict(top_K=top, p=p, i=i, d=d, mout_pct=mout, range=rng, **kw)


#: the MO cryostat's plan: low below 20 K, medium to 80 K, high above
PLAN = [_row(20.0, "low", p=30.0), _row(80.0, "medium", p=50.0, i=30.0),
        _row(325.0, "high", p=80.0, i=40.0, d=5.0, mout=2.5)]


# ---- the helpers both the brain and the simulator use -------------------------------

def test_zone_for_and_used_zones():
    tops = [20.0, 80.0, 325.0] + [0.0] * 7
    assert used_zones(tops) == 3
    assert zone_for(tops, 0.0) == 1 and zone_for(tops, 4.2) == 1
    assert zone_for(tops, 20.0) == 1            # the top belongs to its zone
    assert zone_for(tops, 20.001) == 2 and zone_for(tops, 300.0) == 3
    assert zone_for(tops, 400.0) == 0           # above the table
    assert zone_for([0.0] * 10, 10.0) == 0      # empty table
    assert zone_for([20.0, 0.0, 300.0] + [0.0] * 7, 100.0) == 0   # stops at the 0
    assert zone_for(tops, float("nan")) == 0


# ---- the brain -----------------------------------------------------------------------

def test_start_reads_both_tables_and_writes_nothing():
    clock = FakeClock()
    ctrl, sim = build_sim_system(Config(), clock=clock, seed=1)
    sim.loops[1].zones[0] = Zone(15.0, 40.0, 10.0, 0.0, 0.0, 1)    # set on the front panel
    _spy_zone_writes(sim)
    ctrl.start(poll=False)
    try:
        assert sim.zone_writes == []
        t1, t2 = ctrl.get_zones(1), ctrl.get_zones(2)
        assert len(t1["zones"]) == 10 and len(t2["zones"]) == 10
        assert t1["zones"][0] == {"zone": 1, "top_K": 15.0, "p": 40.0, "i": 10.0, "d": 0.0,
                                  "mout_pct": 0.0, "range": "low"}
        assert t1["used"] == 1 and t2["used"] == 0
        assert t1["active_zone"] == 1            # setpoint 4.2 K is in zone 1
        assert ctrl.status().zone_1 == 1 and ctrl.status().zone_2 == 0
    finally:
        ctrl.shutdown()


def test_round_trip_whole_table_and_one_zone():
    ctrl, sim, events = _make()
    try:
        rev0 = ctrl.status().zones_rev
        r = ctrl.set_zones(1, PLAN)
        assert r["written"] == [1, 2, 3] and r["mismatch"] == []
        assert r["used"] == 3
        assert [z["range"] for z in r["zones"][:3]] == ["low", "medium", "high"]
        assert sim.loops[1].zones[2] == Zone(325.0, 80.0, 40.0, 5.0, 2.5, 3)
        assert ctrl.status().zones_rev > rev0
        # one zone, rounded like the 331 stores it
        r = ctrl.set_zone(1, 2, 79.99949, 55.04, 30.0, 4.4, 1.234, "medium")
        assert r["zones"][1]["top_K"] == 79.999 and r["zones"][1]["p"] == 55.0
        assert r["zones"][1]["d"] == 4.0 and r["zones"][1]["mout_pct"] == 1.23
        assert r["written"] == [2]
        # what is shown is what the 331 holds: re-reading changes nothing
        assert ctrl.read_zones(1)["zones"] == r["zones"]
        assert any("wrote zone" in m for _, m in events)
    finally:
        ctrl.shutdown()


def test_only_rows_that_differ_are_sent():
    ctrl, sim, events = _make()
    try:
        ctrl.set_zones(1, PLAN)
        _spy_zone_writes(sim)
        rows = ctrl.get_zones(1)["zones"]
        rows[1] = dict(rows[1], p=60.0)
        r = ctrl.set_zones(1, rows)
        assert sim.zone_writes == [(1, 2)] and r["written"] == [2]
        r = ctrl.set_zones(1, rows)
        assert sim.zone_writes == [(1, 2)] and r["written"] == []
    finally:
        ctrl.shutdown()


@pytest.mark.parametrize("row, words", [
    (_row(20.0, "high"), "max_heater_range"),           # above the cap (medium)
    (_row(400.0), "setpoint limit"),                     # top above setpoint_max_K
    (_row(-1.0), "negative"),
    (_row(20.0, p=0.0), "P 0"),                          # outside 0.1..1000
    (_row(20.0, i=2000.0), "I 2000"),
    (_row(20.0, d=250.0), "D 250"),
    (_row(20.0, mout=60.0), "manual output"),            # above manual_output_max_pct 50
    (_row(20.0, rng="extreme"), "heater range"),
    (_row(20.0, rng=None), "missing"),
    (_row(float("nan")), "finite"),
])
def test_out_of_limits_is_refused_and_nothing_is_written(row, words):
    cfg = Config()
    cfg.limits.max_heater_range = "medium"
    cfg.limits.manual_output_max_pct = 50.0
    ctrl, sim, events = _make(cfg)
    try:
        _spy_zone_writes(sim)
        before = ctrl.get_zones(1)
        # a good row 1 FIRST: the bad row 2 must stop it from being written too
        with pytest.raises((ValueError, RuntimeError)) as exc:
            ctrl.set_zones(1, [_row(10.0), row])
        assert words in str(exc.value)
        assert sim.zone_writes == []
        assert ctrl.get_zones(1)["zones"] == before["zones"]
    finally:
        ctrl.shutdown()


@pytest.mark.parametrize("zone", [0, 11, 2.5, "x", None])
def test_bad_zone_numbers_are_refused(zone):
    ctrl, sim, events = _make()
    try:
        _spy_zone_writes(sim)
        with pytest.raises(ValueError, match="zone"):
            ctrl.set_zone(1, zone, 10.0, 50.0, 20.0, 0.0, 0.0, "low")
        with pytest.raises(ValueError):
            ctrl.set_zone(3, 1, 10.0, 50.0, 20.0, 0.0, 0.0, "low")   # no loop 3
        assert sim.zone_writes == []
    finally:
        ctrl.shutdown()


def test_tops_must_rise():
    ctrl, sim, events = _make()
    try:
        _spy_zone_writes(sim)
        with pytest.raises(ValueError, match="must rise"):
            ctrl.set_zones(1, [_row(80.0), _row(20.0)])
        with pytest.raises(ValueError, match="given twice"):
            ctrl.set_zones(1, [_row(20.0, zone=1), _row(30.0, zone=1)])
        assert sim.zone_writes == []
        ctrl.set_zones(1, PLAN)
        # one zone: checked against its neighbours (20 < top <= ... < 325)
        with pytest.raises(ValueError, match="must rise"):
            ctrl.set_zone(1, 2, 10.0, 50.0, 20.0, 0.0, 0.0, "medium")
        with pytest.raises(ValueError, match="must rise"):
            ctrl.set_zone(1, 2, 400.0 - 75.0, 50.0, 20.0, 0.0, 0.0, "medium")
        ctrl.set_zone(1, 2, 100.0, 50.0, 20.0, 0.0, 0.0, "medium")
        assert sim.loops[1].zones[1].top_K == 100.0
    finally:
        ctrl.shutdown()


def test_a_single_zone_write_is_not_blocked_by_an_untidy_row_elsewhere():
    ctrl, sim, events = _make()
    try:
        # made on the front panel: zone 3 below zone 2
        for k, (top, rng) in enumerate(((20.0, 1), (80.0, 2), (50.0, 3)), start=1):
            sim.loops[1].zones[k - 1] = Zone(top, 50.0, 20.0, 0.0, 0.0, rng)
        ctrl.read_zones(1)
        assert any("must rise" in m for lvl, m in events if lvl == "warn")
        ctrl.set_zone(1, 1, 10.0, 50.0, 20.0, 0.0, 0.0, "low")     # zone 1 is fine
        assert sim.loops[1].zones[0].top_K == 10.0
        # ... but the whole table, as it is, cannot be written back
        with pytest.raises(ValueError, match="must rise"):
            ctrl.set_zones(1, ctrl.get_zones(1)["zones"])
    finally:
        ctrl.shutdown()


def test_zones_after_an_unused_zone_are_announced():
    ctrl, sim, events = _make()
    try:
        ctrl.set_zones(1, [_row(20.0), _row(0.0), _row(80.0)])
        assert any("ignores zone 3" in m for lvl, m in events if lvl == "warn")
        assert ctrl.get_zones(1)["used"] == 1
    finally:
        ctrl.shutdown()


def test_loop2_has_no_ranges_and_keeps_what_the_331_holds():
    ctrl, sim, events = _make()
    try:
        r = ctrl.set_zones(2, [dict(_row(50.0), range="high")])
        assert sim.loops[2].zones[0].range == 0          # range ignored for loop 2
        assert r["zones"][0]["top_K"] == 50.0
        assert ctrl.set_zone(2, 2, 90.0, 10.0, 5.0, 0.0, 0.0)["written"] == [2]
    finally:
        ctrl.shutdown()


def test_zone_mode_switches_gains_and_range_by_the_setpoint():
    ctrl, sim, events = _make(start_K=10.0, setpoint_1_K=10.0, heater_range=1)
    try:
        ctrl.set_zones(1, PLAN)
        ctrl.set_mode(1, "zone")
        assert sim.loops[1].mode == 2
        assert sim.range == 1 and sim.loops[1].p == 30.0        # zone 1: low
        ctrl.set_setpoint(1, 50.0)
        assert sim.range == 2 and sim.loops[1].p == 50.0        # zone 2: medium
        ctrl.poll_once()
        s = ctrl.status()
        assert s.zone_1 == 2 and s.heater_range == "medium"
        ctrl.set_setpoint(1, 200.0)
        assert sim.range == 3 and sim.loops[1].mout == 2.5      # zone 3: high
    finally:
        ctrl.shutdown()


def test_the_heater_cap_holds_in_zone_mode():
    """A table set on the front panel with "high" in zone 3, the limit at
    medium: zone mode is allowed while the setpoint is low, but a setpoint
    (or a sweep) into zone 3 is refused -- the 331 would switch to high."""
    cfg = Config()
    cfg.limits.max_heater_range = "medium"
    ctrl, sim, events = _make(cfg, start_K=10.0, setpoint_1_K=10.0, heater_range=1)
    try:
        for k, (top, rng) in enumerate(((20.0, 1), (80.0, 2), (325.0, 3)), start=1):
            sim.loops[1].zones[k - 1] = Zone(top, 50.0, 20.0, 0.0, 0.0, rng)
        ctrl.read_zones(1)
        assert any("above limits.max_heater_range" in m for lvl, m in events if lvl == "warn")
        ctrl.set_mode(1, "zone")
        ctrl.set_setpoint(1, 50.0)                       # zone 2: medium, fine
        assert sim.range == 2
        with pytest.raises(RuntimeError, match="zone 3"):
            ctrl.set_setpoint(1, 100.0)
        assert sim.loops[1].target == 50.0 and sim.range == 2
        with pytest.raises(RuntimeError, match="zone 3"):
            ctrl.ramp_setpoint(1, 150.0, 0.1)
        ctrl.ramp_setpoint(1, 70.0, 0.1)                 # stays inside zone 2
        # switching to zone mode with the setpoint already in zone 3: refused
        ctrl.set_mode(1, "manual_pid")
        ctrl.set_setpoint(1, 100.0)                      # manual PID: no zone rule
        with pytest.raises(RuntimeError, match="zone 3"):
            ctrl.set_mode(1, "zone")
        assert sim.loops[1].mode == 1
    finally:
        ctrl.shutdown()


def test_no_zone_with_the_heater_on_while_the_heater_faults_in_zone_mode():
    ctrl, sim, events = _make(heater_range=1)
    try:
        ctrl.set_zones(1, PLAN)
        ctrl.set_mode(1, "zone")
        sim.load_fault = 1
        ctrl.poll_once()
        with pytest.raises(RuntimeError, match="heater fault"):
            ctrl.set_zone(1, 1, 20.0, 31.0, 20.0, 0.0, 0.0, "low")
        ctrl.set_zone(1, 1, 20.0, 31.0, 20.0, 0.0, 0.0, "off")    # off is always fine
        assert sim.loops[1].zones[0].p == 31.0
    finally:
        ctrl.shutdown()


def test_a_table_that_cannot_be_read_does_not_stop_the_start():
    clock = FakeClock()
    ctrl, sim = build_sim_system(Config(), clock=clock, seed=1)
    events = []
    ctrl._on_event = lambda level, msg: events.append((level, msg))
    real = sim.read_zone

    def broken(loop, zone):
        raise ValueError("ZONE? replied ''")
    sim.read_zone = broken
    ctrl.start(poll=False)
    try:
        assert ctrl.status().connected
        assert any("could not read the zone table" in m for lvl, m in events if lvl == "warn")
        assert ctrl.get_zones(1)["zones"] == [] and ctrl.status().zone_1 == 0
        sim.read_zone = real
        r = ctrl.set_zones(1, PLAN)                 # reads the table first, then writes
        assert r["written"] == [1, 2, 3] and len(r["zones"]) == 10
    finally:
        ctrl.shutdown()


def test_a_write_the_331_does_not_keep_is_reported():
    ctrl, sim, events = _make()
    try:
        real = sim.set_zone

        def lossy(loop, zone, top, p, i, d, mout, rng):
            real(loop, zone, top, p + 1.0, i, d, mout, rng)     # "the box rounds"
        sim.set_zone = lossy
        r = ctrl.set_zone(1, 1, 20.0, 50.0, 20.0, 0.0, 0.0, "low")
        assert r["mismatch"] == [1] and r["zones"][0]["p"] == 51.0
        assert any("the 331 holds" in m for lvl, m in events if lvl == "warn")
    finally:
        ctrl.shutdown()


# ---- the real backend: the exact strings ----------------------------------------------

class FakeInst:
    def __init__(self):
        self.writes, self.queries = [], []
        self.timeout = self.read_termination = self.write_termination = None

    def query(self, cmd):
        self.queries.append(cmd)
        if cmd == "*IDN?":
            return "LSCI,MODEL331S,123456,1.8"
        if cmd == "ZONE? 1,3":
            return "+025.000,+0010.0,+0020.0,+000,+000.00,2"
        if cmd.startswith("ZONE?"):
            return "+000.000,+0050.0,+0020.0,+000,+000.00,0"
        raise KeyError(cmd)

    def write(self, cmd):
        self.writes.append(cmd)

    def close(self):
        pass


class FakeRM:
    def __init__(self, inst):
        self.inst = inst

    def open_resource(self, name):
        return self.inst


def test_real_backend_zone_strings():
    inst = FakeInst()
    b = LakeShore331("GPIB0::12::INSTR", command_gap_s=0.0, resource_manager=FakeRM(inst))
    b.open()
    try:
        assert b.read_zone(1, 3) == Zone(25.0, 10.0, 20.0, 0.0, 0.0, 2)
        assert inst.queries[-1] == "ZONE? 1,3"
        b.set_zone(1, 3, 25.0, 10.0, 20.0, 0.0, 0.0, 2)
        assert inst.writes == ["ZONE 1,3,25.000,10.0,20.0,0,0.00,2"]
        b.set_zone(2, 10, 300.0, 100.0, 5.5, 12.0, 1.25, 0)
        assert inst.writes[-1] == "ZONE 2,10,300.000,100.0,5.5,12,1.25,0"
        for bad in ((1, 0), (1, 11), (3, 1)):
            with pytest.raises(ValueError):
                b.read_zone(*bad)
        with pytest.raises(ValueError):
            b.set_zone(1, 1, 10.0, 50.0, 20.0, 0.0, 0.0, 4)
    finally:
        b.close()


def test_real_backend_zone_reply_too_short_is_an_error():
    inst = FakeInst()
    inst.query = lambda cmd: "LSCI,MODEL331S,1,1" if cmd == "*IDN?" else "+025.0,+10"
    b = LakeShore331("GPIB0::12::INSTR", command_gap_s=0.0, resource_manager=FakeRM(inst))
    b.open()
    try:
        with pytest.raises(ValueError, match="ZONE"):
            b.read_zone(1, 1)
    finally:
        b.close()
