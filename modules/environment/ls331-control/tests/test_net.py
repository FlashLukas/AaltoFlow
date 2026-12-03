"""Service <-> client round trip over real ZeroMQ sockets, on loopback. Uses
ports 19162/19163 and 19168/19169 only (inside this module's test block
19160..19169) so it never collides with a service Lukas has running."""

import json
import math
import time

import pytest

from ls331.config import Config
from ls331.sim_system import build_sim_system
from ls331.net.service import Ls331Service
from ls331.net.client import Ls331Client

CMD_PORT = 19162
PUB_PORT = 19163


@pytest.fixture
def service_and_client():
    cfg = Config()
    cfg.hardware.poll_s = 0.05
    cfg.hardware.ramp_poll_s = 0.05
    cfg.temperature.stable_time_s = 0.3      # short hold, so a test can wait it out
    cfg.temperature.tolerance_K = 0.2
    ctrl, sim = build_sim_system(cfg, start_K=10.0, setpoint_1_K=10.0, heater_range=2,
                                 seed=3)
    svc = Ls331Service(ctrl, host="127.0.0.1", cmd_port=CMD_PORT, pub_port=PUB_PORT,
                       status_hz=20.0)
    svc.start()
    cli = Ls331Client(host="127.0.0.1", cmd_port=CMD_PORT, pub_port=PUB_PORT, timeout_ms=2000)
    time.sleep(0.3)                 # let PUB/SUB connect so status frames flow
    cli.start()
    try:
        yield svc, cli, sim
    finally:
        cli.shutdown()
        svc.stop()
        time.sleep(0.1)


def _wait(pred, timeout=10.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.05)
    return False


def test_info_and_config(service_and_client):
    svc, cli, sim = service_and_client
    info = cli.info()
    assert info["simulated"] is True and info["setpoint_max_K"] == 325.0
    assert info["heater_off_on_shutdown"] is False
    assert cli.cfg.temperature.tolerance_K == 0.2       # pulled by start()


def test_set_setpoint_and_wait_like_a_scan(service_and_client):
    """adopt_then_flag over the wire: first OUR setpoint, then stable."""
    svc, cli, sim = service_and_client
    assert cli.set_setpoint(1, 12.0)["ok"]
    assert _wait(lambda: cli.status().setpoint_1_K == 12.0 and cli.status().stable_1)
    s = cli.status()
    assert abs(s.temperature_a_K - 12.0) < 0.2 and s.heater_range == "medium"


def test_outputs_and_the_safety_verb(service_and_client):
    svc, cli, sim = service_and_client
    assert cli.set_loop2_output(True)["ok"] and sim.loop2_on is True
    assert cli.set_heater_range("high")["ok"] and sim.range == 3
    assert cli.heater_off()["ok"]
    assert sim.range == 0 and sim.loop2_on is False


def test_loop_settings_over_the_wire(service_and_client):
    svc, cli, sim = service_and_client
    assert cli.set_pid(2, 30.0, 10.0, 5.0)["ok"]
    assert sim.loops[2].p == 30.0 and sim.loops[2].d == 5.0
    assert cli._cmd({"cmd": "set_p", "loop": 2, "value": 40.0})["ok"]
    assert sim.loops[2].p == 40.0 and sim.loops[2].i == 10.0   # the others kept
    assert cli.set_mode(1, "open_loop")["ok"] and sim.loops[1].mode == 3
    assert cli.set_manual_output(1, 12.5)["ok"] and sim.loops[1].mout == 12.5
    assert cli.set_control_input(2, "A")["ok"] and sim.loops[2].setup.input == "A"
    assert cli.set_ramp(1, True, 2.0)["ok"]
    assert sim.loops[1].ramp_on is True and sim.loops[1].ramp_rate == 2.0
    assert cli.set_ramp_rate(1, 3.0)["ok"] and sim.loops[1].ramp_on is True
    assert sim.loops[1].ramp_rate == 3.0


def test_refusals_come_back_as_errors(service_and_client):
    svc, cli, sim = service_and_client
    events = []
    cli._on_event = lambda level, msg: events.append((level, msg))
    sim.load_fault = 2
    assert _wait(lambda: cli.status().heater_fault == "short")
    r = cli.set_heater_range("low")
    assert r["ok"] is False and "fault" in r["error"]
    assert any(level == "error" and "HEATER FAULT" in m for level, m in events)
    r = cli._cmd({"cmd": "set_setpoint", "loop": 3, "setpoint_K": 5.0})
    assert r["ok"] is False and "loop" in r["error"]
    assert cli._cmd({"cmd": "no_such_verb"})["ok"] is False


def test_zone_table_over_the_wire(service_and_client):
    """get_zones / read_zones / set_zone / set_zones: the reply carries the
    table as the 331 holds it (read back); a refusal is {"ok": false} on the
    wire and an exception in the client; the status shows the zone number."""
    svc, cli, sim = service_and_client
    t = cli.get_zones(1)
    assert len(t["zones"]) == 10 and t["used"] == 0 and t["loop"] == 1
    rows = [{"top_K": 20.0, "p": 30.0, "i": 10.0, "d": 0.0, "mout_pct": 0.0, "range": "low"},
            {"top_K": 80.0, "p": 50.0, "i": 20.0, "d": 0.0, "mout_pct": 0.0,
             "range": "medium"}]
    r = cli.set_zones(1, rows)
    assert r["written"] == [1, 2] and r["used"] == 2 and r["active_zone"] == 1
    assert sim.loops[1].zones[1].range == 2
    r = cli.set_zone(1, 3, 325.0, 80.0, 40.0, 5.0, 2.5, "high")
    assert r["zones"][2]["range"] == "high" and sim.loops[1].zones[2].top_K == 325.0
    sim.loops[1].zones[2].p = 99.0                       # "front panel"
    assert cli.read_zones(1)["zones"][2]["p"] == 99.0
    assert cli.get_zones(1)["zones"][2]["p"] == 99.0
    # refusals: raw reply and client exception
    raw = cli._cmd({"cmd": "set_zone", "loop": 1, "zone": 11, "top_K": 1.0, "p": 1.0,
                    "i": 1.0, "d": 0.0, "mout_pct": 0.0, "range": "low"})
    assert raw["ok"] is False and "zone" in raw["error"]
    raw = cli._cmd({"cmd": "set_zones", "loop": 1, "zones": [rows[1], rows[0]]})
    assert raw["ok"] is False and "must rise" in raw["error"]
    with pytest.raises(RuntimeError, match="must rise"):
        cli.set_zones(1, [rows[1], rows[0]])
    json.dumps(cli._cmd({"cmd": "get_zones", "loop": 2}), allow_nan=False)
    # zone mode: the 331 picks the range from the setpoint's zone
    assert cli.set_mode(1, "zone")["ok"]
    assert cli.set_setpoint(1, 50.0)["ok"] and sim.range == 2
    assert _wait(lambda: cli.status().zone_1 == 2 and cli.status().heater_range == "medium")


def test_hardware_sweep_over_the_wire(service_and_client):
    """The fly-scan contract: ramp_id from the start reply, done = status shows
    that id and ramping False; the stream recorded the temperature."""
    svc, cli, sim = service_and_client
    sid = cli.stream_start()
    rid = cli.ramp_setpoint(1, 10.2, 12.0 / 60.0)       # 0.2 K at 12 K/min = 1 s
    assert rid == 1
    assert sim.loops[1].ramp_on is True and sim.loops[1].ramp_rate == 12.0
    assert _wait(lambda: cli.status().ramp_id_1 >= rid and not cli.status().ramping_1)
    chunk = cli.stream_stop()
    assert chunk["id"] == sid and len(chunk["values"]["temperature_a"]) >= 2
    assert cli.ramp_stop(1) is False                    # nothing running now


def test_status_json_has_no_nan(service_and_client):
    svc, cli, sim = service_and_client
    sim.input_bits["B"] = 1                             # an invalid reading -> NaN
    assert _wait(lambda: cli.status().reading_b == "invalid")
    raw = cli._cmd({"cmd": "status"})["status"]
    json.dumps(raw, allow_nan=False)                    # null, never NaN on the wire
    assert raw["temperature_b_K"] is None
    assert math.isnan(cli.status().temperature_b_K)


def test_shutdown_verb_stops_the_service_and_leaves_the_331():
    import threading
    cfg = Config()
    cfg.hardware.poll_s = 0.05
    ctrl, sim = build_sim_system(cfg, heater_range=1)
    svc = Ls331Service(ctrl, host="127.0.0.1", cmd_port=19168, pub_port=19169)
    t = threading.Thread(target=svc.serve_forever, daemon=True)
    t.start()
    time.sleep(0.3)
    cli = Ls331Client(host="127.0.0.1", cmd_port=19168, pub_port=19169, timeout_ms=2000)
    try:
        r = cli._cmd({"cmd": "shutdown"})
        assert r["ok"] and r["stopping"]
        t.join(timeout=5.0)
        assert not t.is_alive()
        assert sim._open is False and sim.range == 1      # still regulating
    finally:
        cli.shutdown()
