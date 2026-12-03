"""set_bx / set_by against the |B| limit: REFUSED, never quietly shortened.

The bug (2026-12-03 rounded-echo audit): describe gives bx and by EACH the range
[-field_max_mT, +field_max_mT], so with By at 150 mT a scan may legally ask for
Bx = 150 mT. That pair is |B| = 212 mT > 180 mT, and set_bx used to shorten the
vector (direction kept) to Bx = By = 127.279 mT. scan-core waits until the
status echoes the 150 it sent (within 1e-6) before it trusts field_stable, so
the scan sat out the whole settle timeout on that point -- and the shortened By
was then wrong for every later point. Now the service answers ok:false with a
clear message and changes nothing; set_vector keeps its shortening.

The brain runs on SIMULATED TIME (FakeClock, as in test_controller.py); the
wire test uses a NON-default port pair (15958/15959, next to test_net's
15950-15957) so it never collides with a service running in the lab.
"""

import math
import time

import pytest

from mag2d.backends.sim import FakeClock
from mag2d.config import Config
from mag2d.controller import Refused
from mag2d.sim_system import build_sim_system

WIRE_CMD, WIRE_PUB = 15958, 15959


@pytest.fixture
def rig():
    cfg = Config()
    clock = FakeClock()
    ctrl, sim = build_sim_system(cfg, clock=clock, sleep=clock.sleep, seed=7)
    events = []
    ctrl._on_event = lambda level, msg: events.append((level, msg))
    ctrl.start(run_thread=False)
    ctrl.set_output(True)
    run(ctrl, clock, 1.0)
    return cfg, clock, ctrl, sim, events


def run(ctrl, clock, seconds):
    dt = 1.0 / ctrl.cfg.control.loop_hz
    for _ in range(int(round(seconds / dt))):
        clock.advance(dt)
        ctrl.tick()


def _setpoints(s):
    return (s.setpoint_bx_mT, s.setpoint_by_mT, s.setpoint_field_mT, s.setpoint_angle_deg)


def test_set_bx_that_would_exceed_the_limit_is_refused_and_changes_nothing(rig):
    cfg, clock, ctrl, sim, events = rig
    assert cfg.limits.field_max_mT == 180.0             # the case from the audit
    ctrl.set_by(150.0)
    run(ctrl, clock, 0.5)
    before = _setpoints(ctrl.status())
    assert before[1] == 150.0

    events.clear()
    with pytest.raises(Refused) as exc:
        ctrl.set_bx(150.0)                              # |B| 212.1 mT > 180 mT
    msg = str(exc.value)
    assert "bx 150 mT" in msg and "by 150 mT" in msg
    assert "212.1" in msg and "180 mT" in msg
    msg.encode("ascii")                                 # printed text is ASCII

    # nothing changed, now or in any later snapshot: the echo never shows a
    # value that was not accepted (the old code showed 127.279 here)
    assert _setpoints(ctrl.status()) == before
    for _ in range(20):
        run(ctrl, clock, 0.05)
        s = ctrl.status()
        assert _setpoints(s) == before
        assert s.setpoint_bx_mT != pytest.approx(150.0 / math.sqrt(2), abs=1e-3)
    assert not any("clamped" in m for _, m in events)

    # the mirror case, set_by with a large Bx
    ctrl.set_vector(150.0, 0.0)
    before = _setpoints(ctrl.status())
    with pytest.raises(Refused, match="set a smaller bx first"):
        ctrl.set_by(150.0)
    run(ctrl, clock, 0.2)
    assert _setpoints(ctrl.status()) == before


def test_a_component_alone_beyond_the_limit_is_refused_too(rig):
    cfg, clock, ctrl, sim, events = rig
    ctrl.set_vector(0.0, 0.0)
    with pytest.raises(Refused, match="alone is outside"):
        ctrl.set_bx(200.0)
    assert ctrl.status().setpoint_bx_mT == 0.0


def test_in_envelope_components_still_echo_exactly(rig):
    cfg, clock, ctrl, sim, events = rig
    ctrl.set_by(100.0)
    ctrl.set_bx(149.123456789)                          # |B| 179.7 mT: inside
    run(ctrl, clock, 0.2)
    s = ctrl.status()
    assert s.setpoint_bx_mT == 149.123456789 and s.setpoint_by_mT == 100.0
    # exactly ON the limit is allowed (the same `>` test as set_vector)
    ctrl.set_vector(0.0, 0.0)
    ctrl.set_by(180.0)
    assert ctrl.status().setpoint_by_mT == 180.0


def test_set_vector_still_shortens_keeping_the_direction(rig):
    cfg, clock, ctrl, sim, events = rig
    ctrl.set_vector(150.0, 150.0)
    s = ctrl.status()
    assert s.setpoint_bx_mT == pytest.approx(180.0 / math.sqrt(2))
    assert s.setpoint_by_mT == pytest.approx(180.0 / math.sqrt(2))
    assert any(lvl == "warn" and "clamped" in m for lvl, m in events)


def test_refusal_over_the_wire_is_ok_false_with_the_message():
    pytest.importorskip("zmq")
    from mag2d.net.client import Mag2dClient
    from mag2d.net.service import Mag2dService

    cfg = Config()
    ctrl, sim = build_sim_system(cfg, seed=8)
    svc = Mag2dService(ctrl, host="127.0.0.1", cmd_port=WIRE_CMD, pub_port=WIRE_PUB)
    svc.start()
    client = Mag2dClient(host="127.0.0.1", cmd_port=WIRE_CMD, pub_port=WIRE_PUB)
    try:
        client.start()
        client.set_by(150.0)
        rep = client._cmd({"cmd": "set_bx", "bx_mT": 150.0})
        assert rep["ok"] is False
        assert "212.1" in rep["error"] and "180 mT" in rep["error"]
        time.sleep(0.2)                                 # a few control ticks
        st = client.status()
        assert st.setpoint_by_mT == 150.0 and st.setpoint_bx_mT == 0.0
        # the service is fine afterwards and an in-envelope set echoes exactly
        client.set_bx(30.5)
        t0 = time.monotonic()
        while client.status().setpoint_bx_mT != 30.5 and time.monotonic() - t0 < 5.0:
            time.sleep(0.03)
        assert client.status().setpoint_bx_mT == 30.5
        assert client.status().setpoint_by_mT == 150.0
    finally:
        client.shutdown()
        svc.stop()
