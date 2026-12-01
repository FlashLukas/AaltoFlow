"""Service + client over real ZeroMQ sockets, on scratch ports 19120/19121
(never the module's 5641/5642, so a running service is not disturbed)."""

import math
import time

import pytest

from signaloc.config import Config
from signaloc.sim_system import build_sim_system

zmq = pytest.importorskip("zmq")
CMD, PUB = 19120, 19121


@pytest.fixture
def service_and_client():
    from signaloc.net.client import SignalocClient
    from signaloc.net.service import SignalocService
    cfg = Config()
    cfg.hardware.poll_hz = 50.0
    li, sim = build_sim_system(cfg, seed=3)
    svc = SignalocService(li, host="127.0.0.1", cmd_port=CMD, pub_port=PUB, status_hz=20)
    svc.start()
    cli = SignalocClient(host="127.0.0.1", cmd_port=CMD, pub_port=PUB, timeout_ms=3000)
    cli.start()
    yield svc, cli, sim
    cli.shutdown()
    svc.stop()
    svc._cmd_t.join(timeout=2.0)
    svc._pub_t.join(timeout=2.0)


def _wait(pred, timeout=5.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        v = pred()
        if v:
            return v
        time.sleep(0.03)
    return None


def test_round_trip(service_and_client):
    svc, cli, sim = service_and_client
    info = cli.info()
    assert len(info["gains"]) == 6 and len(info["time_constants"]) == 8
    assert cli.describe()["module"] == "signaloc"
    st = cli.status()
    assert st.connected and st.gain is None and st.time_constant is None

    assert cli.set_gain("6 dB")["ok"]
    assert cli.set_time_constant("10 ms")["ok"]
    assert cli.set_reference("2f")["ok"]
    assert cli.set_phase(-30.0)["ok"]
    st = _wait(lambda: (lambda s: s if s.gain == "6 dB" and s.reference == "2f" else None)(
        cli.status()))
    assert st and st.time_constant == "10 ms" and st.harmonic == 2
    assert st.phase_set_deg == pytest.approx(-30.0)
    assert (sim.gain, sim.tc, sim.ref) == (2, 1, 1)


def test_bad_requests_are_refused_not_fatal(service_and_client):
    svc, cli, sim = service_and_client
    assert cli._cmd({"cmd": "set_gain", "gain": "7 dB"})["ok"] is False
    assert cli._cmd({"cmd": "set_phase"})["ok"] is False          # missing argument
    assert cli._cmd({"cmd": "nonsense"})["ok"] is False
    assert cli._cmd({"cmd": "set_phase", "phase_deg": "abc"})["ok"] is False
    assert cli.status().connected                                  # still alive


def test_acquire_blocking_and_actions(service_and_client):
    svc, cli, sim = service_and_client
    cli.set_time_constant("2 ms")
    smp = cli.acquire_blocking(timeout_s=10)
    assert smp["acq_id"] >= 1 and smp["time_constant"] == "2 ms"
    assert math.isfinite(smp["x"]) and smp["freq_Hz"] == pytest.approx(50e3, rel=1e-3)
    n = cli.autophase()
    st = cli.wait_auto(n, timeout_s=15)
    assert "autophase" in st["auto_note"]
    n = cli.calibrate()
    st = cli.wait_auto(n, timeout_s=15)
    assert "calibrated" in st["auto_note"]
    assert cli.status().hw_error == ""


def test_set_config_over_the_wire(service_and_client):
    svc, cli, sim = service_and_client
    cli.get_config()
    cli.cfg.demod.gain = "12 dB"
    cli.cfg.acquisition.average_tc = 3.0
    cli.apply_config()
    assert svc.lockin.cfg.acquisition.average_tc == 3.0
    assert svc.lockin.status().gain == "12 dB" and sim.gain == 4


def test_shutdown_verb_stops_the_service(service_and_client):
    svc, cli, sim = service_and_client
    r = cli._cmd({"cmd": "shutdown", "keep_outputs": True})
    assert r["ok"] and r["stopping"]
    assert svc._stop.is_set()
