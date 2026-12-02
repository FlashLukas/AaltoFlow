"""End-to-end over ZeroMQ: a service (simulated PEM-100) and a client on
loopback. Ports 19100/19101 -- never the suite's defaults."""

import time

import pytest

from pem100.config import Config
from pem100.sim_system import build_sim_system
from pem100.net.service import Pem100Service
from pem100.net.client import Pem100Client

CMD_PORT = 19100
PUB_PORT = 19101


@pytest.fixture
def service_and_client():
    cfg = Config()
    cfg.sim.delay_s = 0.01
    cfg.hardware.settle_s = 0.05
    mod, _ = build_sim_system(cfg)
    svc = Pem100Service(mod, host="127.0.0.1", cmd_port=CMD_PORT, pub_port=PUB_PORT,
                        status_hz=20.0)
    svc.start()
    cli = Pem100Client(host="127.0.0.1", cmd_port=CMD_PORT, pub_port=PUB_PORT, timeout_ms=2000)
    time.sleep(0.3)                 # let PUB/SUB connect so status frames flow
    yield svc, cli
    cli.shutdown()
    svc.stop()
    svc._cmd_t.join(timeout=2.0)
    svc._pub_t.join(timeout=2.0)


def _wait(pred, timeout=3.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.03)
    return False


def test_info_and_config(service_and_client):
    _, cli = service_and_client
    info = cli.start()
    assert info["wavelength_max_nm"] == Config().limits.wavelength_max_nm
    assert cli.get_config().hardware.port == "COM1"


def test_commands_take_effect(service_and_client):
    _, cli = service_and_client
    assert cli.set_wavelength(800.04) == 800.0       # the reply says what is written
    assert cli.set_retardation(0.5) == 0.5
    cli.set_inhibit(True)
    assert _wait(lambda: (cli.status().wavelength_nm, cli.status().retardation_waves,
                          cli.status().inhibited, cli.status().busy)
                 == (800.0, 0.5, True, False))
    s = cli.status()
    assert s.connected and s.hw_error == "" and s.fault == ""


def test_out_of_range_is_refused_over_the_wire(service_and_client):
    _, cli = service_and_client
    with pytest.raises(RuntimeError, match="refused"):
        cli.set_wavelength(30000.0)
    r = cli._cmd({"cmd": "set_retardation", "retardation_waves": 2})
    assert r["ok"] is False and "outside the limits" in r["error"]
    r = cli._cmd({"cmd": "set_wavelength"})
    assert r["ok"] is False and "missing" in r["error"]


def test_inhibit_text_false_means_false(service_and_client):
    """bool("false") is True (gotcha #3): a typed command must not invert."""
    svc, cli = service_and_client
    cli.set_inhibit(True)
    assert _wait(lambda: cli.status().inhibited is True)
    assert cli._cmd({"cmd": "set_inhibit", "inhibited": "false"})["ok"]
    assert _wait(lambda: svc.mod.backend._inhibit is False)


def test_status_carries_the_settle_keys_and_radians(service_and_client):
    _, cli = service_and_client
    st = cli._cmd({"cmd": "status"})["status"]
    for key in ("wavelength_nm", "wavelength_target_nm", "retardation_waves",
                "retardation_target_waves", "inhibited", "busy", "connected",
                "hw_error", "fault", "retardation_rad", "describe_rev", "control"):
        assert key in st, key
    assert st["retardation_rad"] == pytest.approx(2 * 3.141592653589793 * st["retardation_waves"])


def test_set_config_over_wire(service_and_client):
    _, cli = service_and_client
    cli.start()
    cli.cfg.limits.wavelength_max_nm = 1000.0
    cli.apply_config()            # no encryption here: the own-PC rule does not apply
    with pytest.raises(RuntimeError):
        cli.set_wavelength(1200.0)


def test_shutdown_verb(service_and_client):
    svc, cli = service_and_client
    r = cli._cmd({"cmd": "shutdown", "keep_outputs": True})
    assert r["ok"] and r["stopping"] and r["kept_outputs"] is True
    backend = svc.mod.backend
    svc.stop()
    assert backend._open is False
    assert not any(":" in x for x in backend.log)    # nothing written, ever
