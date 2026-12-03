"""Demagnetise (supply.demag, 2026-12-03): decaying alternating setpoints down
to 0, walked by the worker with the ordinary ramp. Brain tests on the fake
clock (conftest's `rig`); one end-to-end test over ZeroMQ on this module's own
test ports (17000..17019: 17004/17005 here)."""

import time

import pytest

from kepco.config import Config
from kepco.net.client import KepcoClient
from kepco.net.describe import build_manifest
from kepco.net.service import KepcoService
from kepco.sim_system import build_sim_system

from conftest import run_for

CMD_PORT = 17004
PUB_PORT = 17005


def _mains(spy):
    return [c[1] for c in spy.calls if c[0] == "program_current"]


def _turning_points(values):
    """The values where the programmed current turned round (+ the last one):
    the setpoints the ramp actually reached, in order."""
    v = [x for i, x in enumerate(values) if i == 0 or x != values[i - 1]]
    pts = [v[i] for i in range(1, len(v) - 1)
           if (v[i] - v[i - 1]) * (v[i + 1] - v[i]) < 0]
    return pts + [v[-1]]


def test_the_sequence_alternates_and_decays_linearly_to_zero(rig):
    supply, *_ = rig
    seq = supply.demag_sequence(2.0, 4)
    assert seq == pytest.approx([2.0, -1.5, 1.0, -0.5, 0.0])


def test_demag_from_output_off_visits_every_setpoint_and_switches_off(rig):
    supply, spy, clock, events = rig
    supply.cfg.ramp.rate_A_per_s = 5.0
    spy.calls.clear()
    rid = supply.demag(1.0, steps=4, dwell_s=0.2)
    supply.step()
    s = supply.status()
    assert s.demagnetising and s.demag_id == rid and s.demag_result == "running"
    assert s.output_request is True                 # it switched the output on
    run_for(supply, clock, 5.0, dt=0.05)
    s = supply.status()
    assert not s.demagnetising and s.demag_result == "OK"
    assert s.demag_step == s.demag_steps == 5
    assert s.programmed == 0.0 and s.current_set_A == 0.0
    assert s.output is False and s.output_request is False   # off again
    vals = [0.0] + _mains(spy)
    assert _turning_points(vals) == pytest.approx([1.0, -0.75, 0.5, -0.25, 0.0])
    # never a step: every write within one ramp step of the previous one
    steps = [abs(b - a) for a, b in zip(vals, vals[1:])]
    assert max(steps) <= 5.0 * 0.05 + 1e-9
    assert any("demagnetise #1 done" in m for _, m in events)


def test_each_setpoint_is_held_for_the_dwell(rig):
    supply, spy, clock, _ = rig
    supply.cfg.ramp.rate_A_per_s = 5.0
    supply.demag(1.0, steps=2, dwell_s=0.5)
    supply.step()
    # 0 -> 1 A at 5 A/s = 0.2 s (plus the switch-on step); then 0.5 s at 1 A
    run_for(supply, clock, 0.5, dt=0.05)
    assert supply.status().programmed == 1.0
    assert supply.status().current_set_A == 1.0       # still holding
    run_for(supply, clock, 0.5, dt=0.05)
    assert supply.status().current_set_A == pytest.approx(-0.5)


def test_an_output_that_was_on_stays_on_at_zero(rig):
    supply, spy, clock, _ = rig
    supply.cfg.ramp.rate_A_per_s = 5.0
    supply.set_current(0.3)
    supply.set_output(True)
    run_for(supply, clock, 0.5)
    supply.demag(0.5, steps=2, dwell_s=0.0)
    run_for(supply, clock, 3.0)
    s = supply.status()
    assert s.demag_result == "OK"
    assert s.output is True and s.output_request is True and s.programmed == 0.0


def test_a_new_setpoint_cancels_the_demag(rig):
    supply, spy, clock, events = rig
    supply.cfg.ramp.rate_A_per_s = 5.0
    supply.demag(1.0, steps=10, dwell_s=0.2)
    run_for(supply, clock, 0.5)
    supply.set_current(0.2)
    supply.step()                       # the snapshot follows one worker step later
    s = supply.status()
    assert not s.demagnetising
    assert s.demag_result == "cancelled: a current set"
    run_for(supply, clock, 2.0)
    assert supply.status().programmed == pytest.approx(0.2)   # the new value wins
    assert any(lvl == "warn" and "cancelled" in m for lvl, m in events)


def test_output_off_cancels_and_ramps_down(rig):
    supply, spy, clock, _ = rig
    supply.cfg.ramp.rate_A_per_s = 5.0
    supply.demag(1.0, steps=10, dwell_s=0.2)
    run_for(supply, clock, 0.5)
    supply.set_output(False)
    run_for(supply, clock, 2.0)
    s = supply.status()
    assert s.demag_result == "cancelled: output off"
    assert s.output is False and s.programmed == 0.0


def test_abort_ramps_to_zero_and_leaves_the_output_on(rig):
    supply, spy, clock, _ = rig
    supply.cfg.ramp.rate_A_per_s = 5.0
    supply.demag(1.0, steps=10, dwell_s=0.2)
    run_for(supply, clock, 0.5)
    assert supply.demag_abort() is True
    assert supply.demag_abort() is False             # nothing left to stop
    run_for(supply, clock, 2.0)
    s = supply.status()
    assert s.demag_result == "cancelled: aborted"
    assert s.programmed == 0.0 and s.current_set_A == 0.0
    assert s.output is True


def test_amplitude_is_clamped_to_the_smaller_side_of_the_envelope(rig):
    supply, spy, clock, events = rig
    supply.cfg.limits.current_min_A = -1.0
    supply.cfg.limits.current_max_A = 3.0
    supply.demag(5.0, steps=4)
    supply.step()
    assert supply.status().current_set_A == pytest.approx(1.0)
    assert any(lvl == "warn" and "clamped to 1 A" in m for lvl, m in events)


def test_bad_arguments_are_refused(rig):
    supply, *_ = rig
    for args in [(float("nan"),), (0.0,), (1.0, 1), (1.0, 201), (1.0, 20, -1.0),
                 (1.0, 20, 11.0)]:
        with pytest.raises(ValueError):
            supply.demag(*args)
    assert supply.status().demagnetising is False


def test_describe_offers_a_waitable_demag_and_a_safety_stop(rig):
    supply, *_ = rig
    by_id = {p["id"]: p for p in build_manifest(supply)["parameters"]}
    d = by_id["demag"]
    assert d["kind"] == "action" and d["danger"] is True
    assert {a["name"] for a in d["args"]} == {"amplitude", "steps", "dwell_s"}
    amp = next(a for a in d["args"] if a["name"] == "amplitude")
    assert amp["unit"] == "A" and amp["max"] > 0
    w = d["wait"]
    assert w["target_key"] == "demag_id"
    assert w["ready"]["flag_key"] == "demagnetising"
    assert w["check"] == {"key": "demag_result", "equals": "OK"}
    assert w["timeout_s"] > 60
    assert by_id["demag_abort"]["group"] == "Safety"
    for key in ("demagnetising", "demag_step", "demag_id", "demag_result"):
        assert by_id[key]["help"]


def test_demag_over_the_wire():
    cfg = Config()
    cfg.ramp.rate_A_per_s = 5.0
    supply, sim = build_sim_system(cfg, seed=0)
    svc = KepcoService(supply, host="127.0.0.1", cmd_port=CMD_PORT,
                       pub_port=PUB_PORT, status_hz=20.0)
    svc.start()
    cli = KepcoClient(host="127.0.0.1", cmd_port=CMD_PORT, pub_port=PUB_PORT,
                      timeout_ms=2000)
    try:
        time.sleep(0.3)
        assert "demag_abort" in svc.control.safety   # a viewer may stop it
        rid = cli.demag(0.5, steps=3, dwell_s=0.05)
        assert rid == 1
        t_end = time.monotonic() + 10.0
        while time.monotonic() < t_end:
            st = cli._checked({"cmd": "status"})["status"]
            if st["demag_id"] == rid and not st["demagnetising"]:
                break
            time.sleep(0.05)
        assert st["demag_result"] == "OK"
        assert st["programmed"] == 0.0 and st["output_request"] is False
        with pytest.raises(ValueError):
            cli.demag(1.0, steps=1)
    finally:
        cli.shutdown()
        svc.stop()


def test_demag_on_the_analog_interface_in_voltage_mode():
    """The MO rig drives its Kepco through the analog programming input
    (kepco#analog), possibly switched to VOLTAGE mode: the demag then walks
    volts, within the analog envelope, and ends with 0 V on the input."""
    cfg = Config()
    cfg.hardware.driver = "analog"
    cfg.hardware.analog_mode = "voltage"
    cfg.ramp.rate_V_per_s = 20.0
    supply, sim = build_sim_system(cfg, seed=0)
    supply.start(poll=False)
    try:
        assert supply.mode == "voltage"
        vlo, vhi = supply.voltage_range()
        supply.demag(100.0, steps=3, dwell_s=0.0)      # far beyond: clamped
        supply.step()
        first = supply.status().voltage_set_V
        assert first == pytest.approx(min(abs(vlo), abs(vhi)))
        for _ in range(400):
            time.sleep(0.005)
            supply.step()
            if supply.status().demag_result == "OK":
                break
        s = supply.status()
        assert s.demag_result == "OK" and s.programmed == 0.0
        assert s.output_request is False
        assert by_id(supply)["demag"]["args"][0]["unit"] == "V"
    finally:
        supply.shutdown()


def by_id(supply):
    return {p["id"]: p for p in build_manifest(supply)["parameters"]}
