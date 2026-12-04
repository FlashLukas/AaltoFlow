"""End-to-end over ZeroMQ: a service (simulated meter) and a client on loopback.
Ports 17380/17381 -- this module's private test range, so it never collides
with a running service or a sibling module's tests."""

import time

import pytest

from gm08.config import Config
from gm08.sim_system import build_sim_system
from gm08.net.service import Gm08Service
from gm08.net.client import Gm08Client

CMD_PORT = 17380
PUB_PORT = 17381


@pytest.fixture
def service_and_client():
    cfg = Config()
    cfg.acquisition.settle_s = 0.0                    # keep the test quick
    meter, sim = build_sim_system(cfg, realtime=False)
    cfg.hardware.poll_hz = 50.0
    svc = Gm08Service(meter, host="127.0.0.1", cmd_port=CMD_PORT, pub_port=PUB_PORT, status_hz=20.0)
    svc.start()
    cli = Gm08Client(host="127.0.0.1", cmd_port=CMD_PORT, pub_port=PUB_PORT, timeout_ms=2000)
    time.sleep(0.3)                 # let PUB/SUB connect so status frames flow
    yield svc, cli, sim
    cli.shutdown()
    svc.stop()
    time.sleep(0.2)


def _wait(pred, cli, timeout=2.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        s = cli.status()
        if pred(s):
            return s
        time.sleep(0.03)
    return cli.status()


def test_info_and_config(service_and_client):
    _, cli, sim = service_and_client
    info = cli.start()
    assert info["probe"] == "T" and info["unit"] == "mT"
    assert info["read_only"] is False and info["meter_settings"] == ["range"]
    assert info["meter_unit"] == "T"
    assert cli.cfg.acquisition.settle_s == 0.0


def test_live_readings_arrive_in_mT(service_and_client):
    _, cli, sim = service_and_client
    s = _wait(lambda s: s.readings > 3, cli)
    assert s.connected and s.field_mT == pytest.approx(sim.field_mT, abs=0.2)
    assert s.measured_field_mT == pytest.approx(s.field_mT)
    assert (s.unit, s.range, s.mode) == ("T", 1, "dc")


def test_set_acquisition_over_the_wire(service_and_client):
    _, cli, _ = service_and_client
    cli.set_acquisition(readings=5)
    s = _wait(lambda s: s.acq_readings == 5, cli)
    assert s.acq_readings == 5
    cli.set_acquisition(settle_s=0.25)           # either argument alone
    s = _wait(lambda s: s.settle_s == 0.25, cli)
    assert s.settle_s == 0.25 and s.acq_readings == 5


def test_acquire_blocking_returns_this_acquisition(service_and_client):
    _, cli, _ = service_and_client
    cli.set_acquisition(3, 0.0)
    a = cli.acquire_blocking(timeout_s=5)
    b = cli.acquire_blocking(timeout_s=5)
    assert b["acq_id"] == a["acq_id"] + 1
    assert a["n"] == 3 and a["field_mT"] > 0


def test_describe_rev_follows_the_meters_mode(service_and_client):
    _, cli, sim = service_and_client
    rev0 = cli.describe()["revision"]
    sim.mode = 2                                 # AC, set "on the keys"
    cli.reread_probe()
    s = _wait(lambda s: s.describe_rev not in (None, rev0), cli, timeout=3.0)
    assert s.describe_rev != rev0 and s.mode == "ac"
    assert s.describe_rev == cli.describe()["revision"]


def test_shutdown_verb_replies_then_stops(service_and_client):
    svc, cli, _ = service_and_client
    r = cli._cmd({"cmd": "shutdown"})
    assert r == {"ok": True, "stopping": True, "kept_outputs": True}
    assert svc._stop.is_set()


@pytest.mark.parametrize("verb", ["set_mode", "set_units", "set_display_unit",
                                  "zero", "null", "reset_peak", "set_relative"])
def test_the_service_has_no_setter_for_the_meter(service_and_client, verb):
    _, cli, sim = service_and_client
    before = (sim.units, sim.mode, sim.range_index, sim.auto_range)
    r = cli._cmd({"cmd": verb, "mode": "ac", "range": 0, "units": 1})
    assert r["ok"] is False
    assert (sim.units, sim.mode, sim.range_index, sim.auto_range) == before


def test_bad_request_is_an_error_not_a_crash(service_and_client):
    _, cli, _ = service_and_client
    assert cli._cmd({"cmd": "set_acquisition"})["ok"] is False     # missing argument
    assert cli._cmd({"cmd": "set_acquisition", "readings": "many"})["ok"] is False
    assert cli._cmd({"cmd": "nonsense"})["ok"] is False
    assert cli._cmd({"cmd": "status"})["ok"] is True                # the loop survived


def test_reread_probe_over_the_wire(service_and_client):
    _, cli, sim = service_and_client
    assert _wait(lambda s: s.probe == "T", cli).probe == "T"
    sim.probe_code = 0x6C54
    cli.reread_probe()
    s = _wait(lambda s: s.probe == "lT", cli)
    assert s.probe == "lT" and "low-field" in s.probe_desc


def test_field_factor_set_from_a_remote_settings_dialog(service_and_client):
    """The GUI over the wire: edit client.cfg, apply_config -> set_config.
    The status that comes back carries the factor and the scaled field."""
    svc, cli, sim = service_and_client
    cli.get_config()
    cli.cfg.calibration.field_factor = 2.5
    cli.apply_config()
    s = _wait(lambda s: s.field_factor == 2.5 and s.field_mT == pytest.approx(2.5, rel=0.05), cli)
    assert s.meter_field_mT == pytest.approx(1.0, rel=0.05)
    assert cli.get_config().calibration.field_factor == 2.5


def test_acquire_offset_over_the_wire(service_and_client):
    svc, cli, sim = service_and_client
    cli.get_config()
    cli.cfg.calibration.offset_readings = 2
    cli.apply_config()
    sim.field_mT = 0.3
    assert cli.acquire_offset() == 2
    s = _wait(lambda s: not s.offset_busy and s.offsets_mT[1] != 0.0, cli)
    assert s.offsets_mT[1] == pytest.approx(0.3, abs=0.05)
    assert cli.get_config().calibration.offset_range1_mT == pytest.approx(s.offsets_mT[1])
    s = _wait(lambda s: abs(s.field_mT) < 0.05, cli)
    assert s.field_offset_mT == pytest.approx(s.offsets_mT[1])


def test_set_range_over_the_wire(service_and_client):
    svc, cli, sim = service_and_client
    assert cli.set_range("auto") == "auto"
    _wait(lambda s: s.range_setting == "auto", cli)
    assert sim.auto_range is True
    assert cli.set_range(3) == "3"
    s = _wait(lambda s: s.range_setting == "3", cli)
    assert s.range == 3 and not s.auto_range
    with pytest.raises(ValueError):
        cli.set_range("7")
