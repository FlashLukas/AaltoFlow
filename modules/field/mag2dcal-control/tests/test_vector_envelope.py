"""set_bx / set_by against the |B| envelope: REFUSED, never quietly shortened.

The bug (2026-12-03 rounded-echo audit): describe gives bx and by EACH the range
[-envelope, +envelope] (field_envelope_mT(): the configured limit, narrowed by
a loaded calibration). With a 150 mT calibration and By at 110 mT a scan may
legally ask for Bx = 110 mT; that pair is |B| = 155.6 mT, and set_bx used to
shorten the vector (direction kept) to Bx = By = 106.07 mT. scan-core waits
until the status echoes the 110 it sent (within 1e-6) before it trusts
field_stable, so the scan sat out the whole settle timeout on that point -- and
the shortened By was then wrong for every later point. Now the service answers
ok:false with a clear message and changes nothing; set_vector keeps its
shortening.

The brain runs on SIMULATED TIME (FakeClock, as in test_controller.py); the
wire test uses a NON-default port pair (15972/15973, next to test_net's
15960-15971) so it never collides with a service running in the lab.
"""

import math
import time

import pytest

from mag2dcal.backends.sim import FakeClock
from mag2dcal.calibration import AxisCalibration, Calibration
from mag2dcal.config import Config
from mag2dcal.controller import Refused
from mag2dcal.sim_system import build_sim_system

WIRE_CMD, WIRE_PUB = 15972, 15973


def _cal_150():
    """A toy calibration that reaches exactly +-150 mT on both axes (30 mT/V
    over +-5 V, no hysteresis), so field_envelope_mT() is 150 mT."""
    up = [(-5.0 + 2.5 * i, 30.0 * (-5.0 + 2.5 * i)) for i in range(5)]
    axis = lambda: AxisCalibration(up=list(up), down=list(up))      # noqa: E731
    return Calibration(axes=[axis(), axis()])


def _cfg(tmp_path):
    cfg = Config()
    # Opt in: these runs regulate from a magnet that starts OFF.
    cfg.control.energize_on_start = True
    # Never touch the project's real Calibrations folder from a test.
    cfg.calibration.directory = str(tmp_path)
    cfg.calibration.load_newest_on_start = False
    return cfg


@pytest.fixture
def rig(tmp_path):
    cfg = _cfg(tmp_path)
    clock = FakeClock()
    ctrl, sim = build_sim_system(cfg, clock=clock, sleep=clock.sleep, seed=7)
    events = []
    ctrl._on_event = lambda level, msg: events.append((level, msg))
    ctrl.start(run_thread=False)
    run(ctrl, clock, 1.0)
    return cfg, clock, ctrl, sim, events


def run(ctrl, clock, seconds):
    dt = 1.0 / ctrl.cfg.control.loop_hz
    for _ in range(int(round(seconds / dt))):
        clock.advance(dt)
        ctrl.tick()


def _setpoints(s):
    return (s.setpoint_bx_mT, s.setpoint_by_mT, s.setpoint_field_mT, s.setpoint_angle_deg)


def test_set_bx_past_the_calibration_envelope_is_refused_and_changes_nothing(rig):
    cfg, clock, ctrl, sim, events = rig
    ctrl.set_calibration(_cal_150())
    assert ctrl.field_envelope_mT() == pytest.approx(150.0)
    ctrl.set_by(110.0)
    run(ctrl, clock, 0.5)
    before = _setpoints(ctrl.status())
    assert before[1] == 110.0

    events.clear()
    with pytest.raises(Refused) as exc:
        ctrl.set_bx(110.0)                              # |B| 155.6 mT > 150 mT
    msg = str(exc.value)
    assert "bx 110 mT" in msg and "by 110 mT" in msg
    assert "155.6" in msg and "150 mT" in msg
    msg.encode("ascii")                                 # printed text is ASCII

    # nothing changed, now or in any later snapshot: the echo never shows a
    # value that was not accepted (the old code showed 106.066 here)
    assert _setpoints(ctrl.status()) == before
    for _ in range(20):
        run(ctrl, clock, 0.05)
        s = ctrl.status()
        assert _setpoints(s) == before
        assert s.setpoint_bx_mT != pytest.approx(150.0 / math.sqrt(2), abs=1e-3)
    assert not any("clamped" in m for _, m in events)

    # the mirror case, set_by with a large Bx
    ctrl.set_vector(110.0, 0.0)
    before = _setpoints(ctrl.status())
    with pytest.raises(Refused, match="set a smaller bx first"):
        ctrl.set_by(110.0)
    run(ctrl, clock, 0.2)
    assert _setpoints(ctrl.status()) == before


def test_uncalibrated_the_configured_limit_is_the_envelope(rig):
    cfg, clock, ctrl, sim, events = rig
    assert ctrl.field_envelope_mT() == 180.0
    ctrl.set_by(150.0)
    with pytest.raises(Refused, match="212.1"):
        ctrl.set_bx(150.0)
    assert ctrl.status().setpoint_by_mT == 150.0
    ctrl.set_vector(0.0, 0.0)
    with pytest.raises(Refused, match="alone is outside"):
        ctrl.set_bx(200.0)
    assert ctrl.status().setpoint_bx_mT == 0.0


def test_in_envelope_components_still_echo_exactly(rig):
    cfg, clock, ctrl, sim, events = rig
    ctrl.set_calibration(_cal_150())
    ctrl.set_by(100.0)
    ctrl.set_bx(111.123456789)                          # |B| 149.5 mT: inside
    run(ctrl, clock, 0.2)
    s = ctrl.status()
    assert s.setpoint_bx_mT == 111.123456789 and s.setpoint_by_mT == 100.0


def test_set_vector_still_shortens_keeping_the_direction(rig):
    cfg, clock, ctrl, sim, events = rig
    ctrl.set_calibration(_cal_150())
    ctrl.set_vector(110.0, 110.0)
    s = ctrl.status()
    assert s.setpoint_bx_mT == pytest.approx(150.0 / math.sqrt(2))
    assert s.setpoint_by_mT == pytest.approx(150.0 / math.sqrt(2))
    assert any(lvl == "warn" and "clamped" in m for lvl, m in events)


def test_refusal_over_the_wire_is_ok_false_with_the_message(tmp_path):
    pytest.importorskip("zmq")
    from mag2dcal.net.client import Mag2dcalClient
    from mag2dcal.net.service import Mag2dcalService

    cfg = _cfg(tmp_path)
    ctrl, sim = build_sim_system(cfg, seed=8)
    ctrl.set_calibration(_cal_150())
    svc = Mag2dcalService(ctrl, host="127.0.0.1", cmd_port=WIRE_CMD, pub_port=WIRE_PUB)
    svc.start()
    client = Mag2dcalClient(host="127.0.0.1", cmd_port=WIRE_CMD, pub_port=WIRE_PUB)
    try:
        client.start()
        client.set_by(110.0)
        rep = client._cmd({"cmd": "set_bx", "bx_mT": 110.0})
        assert rep["ok"] is False
        assert "155.6" in rep["error"] and "150 mT" in rep["error"]
        time.sleep(0.2)                                 # a few control ticks
        st = client.status()
        assert st.setpoint_by_mT == 110.0 and st.setpoint_bx_mT == 0.0
        # the service is fine afterwards and an in-envelope set echoes exactly
        client.set_bx(30.5)
        t0 = time.monotonic()
        while client.status().setpoint_bx_mT != 30.5 and time.monotonic() - t0 < 5.0:
            time.sleep(0.03)
        assert client.status().setpoint_bx_mT == 30.5
        assert client.status().setpoint_by_mT == 110.0
    finally:
        client.shutdown()
        svc.stop()
