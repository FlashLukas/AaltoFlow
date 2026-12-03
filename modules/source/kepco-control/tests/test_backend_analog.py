"""The ANALOG programming interface (backends/bop_analog.py), offline.

`nidaqmx` is replaced by a fake module in sys.modules that records every task,
channel and write, so these tests prove EXACTLY what would reach the NI card:
which channel, which limits, which volts, and that start-up writes nothing.
Lock files go to a temp folder (AALTOFLOW_LOCK_DIR). Ports 19140..19159 only.
"""

import math
import os
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

from conftest import FakeClock

from kepco import hwlock
from kepco import analog_chain as chain
from kepco.backends.bop_analog import AnalogBOP
from kepco.config import Config
from kepco.hwlock import HardwareBusy
from kepco.net.describe import build_manifest
from kepco.sim_system import build_sim_system
from kepco.supply import BipolarSupply

SERIAL = 0x1A2B3C


class FakeDaq:
    """A fake nidaqmx: tasks, channels, writes, reads."""

    def __init__(self):
        self.tasks = []
        self.ai_values = [0.0, 0.0]
        self.serial = SERIAL

        daq = self

        class Channels:
            def __init__(self, task, kind):
                self.task, self.kind = task, kind

            def add_ao_voltage_chan(self, ch, min_val=None, max_val=None):
                self.task.channels.append(("ao", ch, min_val, max_val))

            def add_ai_voltage_chan(self, ch, min_val=None, max_val=None):
                self.task.channels.append(("ai", ch, min_val, max_val))

        class Task:
            def __init__(self, name=""):
                self.name = name
                self.channels = []
                self.writes = []
                self.closed = False
                self.ao_channels = Channels(self, "ao")
                self.ai_channels = Channels(self, "ai")
                daq.tasks.append(self)

            def write(self, v):
                assert not self.closed
                self.writes.append(v)

            def read(self):
                n = sum(1 for c in self.channels if c[0] == "ai")
                return daq.ai_values[0] if n == 1 else list(daq.ai_values[:n])

            def close(self):
                self.closed = True

        class Device:
            def __init__(self, name):
                self.name = name
                self.serial_num = daq.serial
                self.product_type = "USB-6001"

        self.module = types.ModuleType("nidaqmx")
        self.module.Task = Task
        self.system = types.ModuleType("nidaqmx.system")
        self.system.Device = Device
        self.module.system = self.system

    def ao_task(self):
        return next(t for t in self.tasks if t.name == "kepco_ao")

    def all_writes(self):
        return [w for t in self.tasks for w in t.writes]


@pytest.fixture
def daq(monkeypatch, tmp_path):
    monkeypatch.setenv("AALTOFLOW_LOCK_DIR", str(tmp_path / "locks"))
    fake = FakeDaq()
    monkeypatch.setitem(sys.modules, "nidaqmx", fake.module)
    monkeypatch.setitem(sys.modules, "nidaqmx.system", fake.system)
    return fake


def analog_cfg(**hw):
    cfg = Config()
    cfg.hardware.driver = "analog"
    for k, v in hw.items():
        setattr(cfg.hardware, k, v)
    return cfg


def started(cfg, clock=None):
    clock = clock or FakeClock()
    supply = BipolarSupply(AnalogBOP(cfg.hardware), cfg, clock=clock)
    events = []
    supply._on_event = lambda lvl, msg: events.append((lvl, msg))
    supply.start(poll=False)
    return supply, clock, events


def run_for(supply, clock, seconds, dt=0.05):
    for _ in range(int(round(seconds / dt))):
        clock.advance(dt)
        supply.step()


# ---- the chain arithmetic ----------------------------------------------------

def test_chain_gain_envelope_and_clamp():
    hw = Config().hardware
    assert chain.envelope(hw) == {"current": pytest.approx(4.9)}     # 4.9 V x 1 A/V
    assert chain.to_ao_volts(hw, 2.0) == (2.0, False)
    assert chain.to_ao_volts(hw, 100.0) == (4.9, True)
    assert chain.to_ao_volts(hw, -100.0) == (-4.9, True)
    hw.analog_mode, hw.analog_volts_per_volt = "voltage", 2.0
    assert chain.envelope(hw) == {"voltage": pytest.approx(9.8)}
    assert chain.to_ao_volts(hw, 3.0) == (1.5, False)
    hw.analog_volts_per_volt = 0.0
    with pytest.raises(ValueError):
        chain.gain(hw)
    hw.analog_mode = "both"
    with pytest.raises(ValueError):
        chain.analog_mode(hw)


def test_serial_address_matches_usb6001_spelling():
    # the usb6001 module's backends/nidaq.serial_address -- same string, same box
    assert chain.serial_address(SERIAL) == "NI-DAQ-SN:1A2B3C"
    assert chain.serial_address("1a2b3c") == "NI-DAQ-SN:1A2B3C"


# ---- open: the exact channel and limits, no write ---------------------------

def test_open_creates_the_ao_task_on_the_configured_channel_and_writes_nothing(daq):
    b = AnalogBOP(analog_cfg().hardware)
    b.open()
    ao = daq.ao_task()
    assert ao.channels == [("ao", "Dev1/ao0", -4.9, 4.9)]
    assert len(daq.tasks) == 1                   # no monitor configured: no AI task
    st = b.read_state()
    assert st["mode"] == "current" and st["output"] is False
    assert st["current_A"] == 0.0 and math.isnan(st["voltage_V"])
    assert st["known"] is False
    assert daq.all_writes() == []                # start-up writes NOTHING
    assert math.isnan(b.measure_current()) and math.isnan(b.measure_voltage())
    assert "Dev1/ao0" in b.idn()
    b.close()


def test_brain_start_writes_nothing_and_says_the_output_is_unknown(daq):
    supply, clock, events = started(analog_cfg())
    run_for(supply, clock, 0.5)                  # several worker steps, measuring
    assert daq.all_writes() == []
    st = supply.status()
    assert st.output_unknown is True and st.interface == "analog"
    assert st.output is False and st.mode == "current"
    assert math.isnan(st.voltage_limit_V) and math.isnan(st.current_limit_A)
    assert math.isnan(st.current_A) and math.isnan(st.voltage_V)    # NOT measured
    assert supply.current_range() == (pytest.approx(-4.9), pytest.approx(4.9))
    assert any(lvl == "warn" and "cannot be read back" in m for lvl, m in events)
    supply.shutdown()


def test_setpoints_reach_the_ao_ramped_scaled_and_clamped(daq):
    cfg = analog_cfg(analog_amps_per_volt=2.0, analog_ao_limit_V=2.0)
    cfg.ramp.rate_A_per_s = 1.0
    supply, clock, _ = started(cfg)
    assert supply.current_range() == (pytest.approx(-4.0), pytest.approx(4.0))
    supply.set_current(3.0)
    supply.set_output(True)
    run_for(supply, clock, 4.0)
    w = daq.ao_task().writes
    assert w[0] == 0.0                           # ON programs 0 first
    assert all(b >= a for a, b in zip(w, w[1:]))  # a ramp, no step back
    assert max(abs(x) for x in w) <= 2.0         # never beyond the clamp
    assert w[-1] == pytest.approx(1.5)           # 3 A / 2 A/V
    st = supply.status()
    assert st.output_unknown is False and st.programmed == pytest.approx(3.0)
    # beyond the chain: clamped by the brain to 4 A (2 V x 2 A/V)
    supply.set_current(50.0)
    run_for(supply, clock, 2.0)
    assert daq.ao_task().writes[-1] == pytest.approx(2.0)
    # and the backend's own clamp, the last line of defence
    supply.backend.program_current(100.0)
    assert daq.ao_task().writes[-1] == pytest.approx(2.0)
    supply.shutdown()


def test_voltage_mode_uses_volts_per_volt(daq):
    cfg = analog_cfg(analog_mode="voltage", analog_volts_per_volt=2.0)
    cfg.output.mode = "current"                  # the .ini disagrees: the switch wins
    supply, clock, _ = started(cfg)
    assert supply.mode == "voltage"
    assert supply.voltage_range() == (pytest.approx(-9.8), pytest.approx(9.8))
    supply.set_voltage(4.0)
    supply.set_output(True)
    run_for(supply, clock, 4.0)
    assert daq.ao_task().writes[-1] == pytest.approx(2.0)
    with pytest.raises(ValueError, match="mode switch"):
        supply.set_mode("current")
    supply.shutdown()


def test_mode_switch_and_limits_are_refused(daq):
    supply, clock, _ = started(analog_cfg())
    with pytest.raises(ValueError, match="mode switch"):
        supply.set_mode("voltage")
    supply.set_mode("current")                   # the configured one: fine, no-op
    with pytest.raises(ValueError, match="front-panel"):
        supply.set_voltage_limit(5.0)
    with pytest.raises(ValueError, match="front-panel"):
        supply.set_current_limit(1.0)
    with pytest.raises(ValueError, match="mode switch"):
        supply.backend.set_mode("voltage")
    # apply_config (Settings / set_config) does not trip over the limits
    supply.apply_config()
    run_for(supply, clock, 0.3)
    assert daq.all_writes() == []
    supply.shutdown()


def test_shutdown_ramps_to_zero_and_leaves_zero_volts(daq):
    cfg = analog_cfg()
    cfg.ramp.rate_A_per_s = 2.0
    supply, clock, _ = started(cfg)
    supply.set_current(2.0)
    supply.set_output(True)
    run_for(supply, clock, 2.0)
    ao = daq.ao_task()
    n = len(ao.writes)
    assert ao.writes[-1] == pytest.approx(2.0)
    supply.shutdown()
    down = ao.writes[n:]
    assert down[-1] == 0.0 and ao.closed
    assert all(b <= a + 1e-12 for a, b in zip(down, down[1:]))   # a ramp, not a step
    assert len(down) > 3
    assert hwlock.held() == []


def test_shutdown_of_an_untouched_output_writes_the_zero_backstop(daq):
    """Never driven this session: no ramp, but 0 V on close (the old program
    zeroed too) -- a documented choice, an open question for Lukas."""
    supply, clock, _ = started(analog_cfg())
    run_for(supply, clock, 0.2)
    supply.shutdown()
    assert daq.ao_task().writes == [0.0]


def test_keep_outputs_restart_is_still_a_safe_stop(daq):
    """The service refuses keep_outputs for this module; the brain itself, if
    asked, writes nothing and releases the card."""
    supply, clock, _ = started(analog_cfg())
    supply.shutdown(keep_outputs=True)
    assert daq.ao_task().writes == []
    assert hwlock.held() == []


# ---- hwlock: one card, one service ------------------------------------------

def test_claims_the_card_by_name_and_serial_and_releases(daq):
    b = AnalogBOP(analog_cfg().hardware)
    b.open()
    held = sorted(h["normalized"] for h in hwlock.held())
    assert held == ["DEV1", "NI-DAQ-SN:1A2B3C"]
    assert all(h["module"] == "kepco" for h in hwlock.held())
    b.close()
    assert hwlock.held() == []


def test_usb6001_holding_the_card_refuses_us_before_any_task(daq):
    # what usb6001-control claims for its card: the device name...
    other = hwlock.claim("Dev1", "usb6001")
    with pytest.raises(HardwareBusy, match="usb6001"):
        AnalogBOP(analog_cfg().hardware).open()
    assert daq.tasks == [] and hwlock.held()[0]["module"] == "usb6001"
    other.release()
    # ...and its serial: the same box under another alias (Dev2) is refused too
    other = hwlock.claim("NI-DAQ-SN:1A2B3C", "usb6001")
    with pytest.raises(HardwareBusy, match="usb6001"):
        AnalogBOP(analog_cfg(analog_ao_channel="Dev2/ao0").hardware).open()
    assert daq.tasks == []
    assert [h["module"] for h in hwlock.held()] == ["usb6001"]   # ours rolled back
    other.release()


def test_we_hold_the_card_so_usb6001_is_refused(daq):
    b = AnalogBOP(analog_cfg().hardware)
    b.open()
    with pytest.raises(HardwareBusy, match="kepco"):
        hwlock.claim("dev1", "usb6001")
    b.close()


def test_a_failing_open_releases_and_writes_nothing(daq, monkeypatch):
    def boom(*a, **k):
        raise OSError("DAQmx error -200220: device not found")
    monkeypatch.setattr(daq.module, "Task", boom)
    with pytest.raises(OSError):
        AnalogBOP(analog_cfg().hardware).open()
    assert hwlock.held() == []


# ---- monitor read-back ----------------------------------------------------------

def test_monitor_inputs_are_read_and_scaled(daq):
    cfg = analog_cfg(analog_ai_current="Dev1/ai0", analog_ai_voltage="Dev1/ai1",
                     analog_monitor_amps_per_volt=1.0, analog_monitor_volts_per_volt=2.0)
    daq.ai_values = [0.5, 1.5]
    supply, clock, _ = started(cfg)
    ai = next(t for t in daq.tasks if t.name == "kepco_monitor")
    assert ai.channels == [("ai", "Dev1/ai0", -10.0, 10.0), ("ai", "Dev1/ai1", -10.0, 10.0)]
    run_for(supply, clock, 0.5)
    st = supply.status()
    assert st.current_A == pytest.approx(0.5) and st.voltage_V == pytest.approx(3.0)
    assert daq.all_writes() == []
    supply.shutdown()


# ---- the simulator of the chain, describe, the wire ------------------------------

def test_sim_analog_describe_is_honest(monkeypatch, tmp_path):
    monkeypatch.setenv("AALTOFLOW_LOCK_DIR", str(tmp_path / "locks"))
    supply, sim = build_sim_system(analog_cfg(), seed=0)
    supply.start(poll=False)
    supply.step()
    m = build_manifest(supply)
    by_id = {p["id"]: p for p in m["parameters"]}
    assert by_id["mode"]["options"] == ["current"]
    assert "voltage_limit" not in by_id and "current_limit" not in by_id
    assert by_id["current"]["max"] == pytest.approx(4.9)
    assert "NOT MEASURED" in by_id["live_current"]["help"]
    assert "NOT MEASURED" in by_id["measured_voltage"]["help"]
    assert "output_unknown" in by_id
    assert all(p.get("help") for p in m["parameters"])     # every variable described
    assert sim.writes == [] and hwlock.held() == []          # sim claims nothing
    supply.shutdown()


def test_gpib_describe_unchanged_in_shape(monkeypatch, tmp_path):
    supply, _ = build_sim_system(Config(), seed=0)
    supply.start(poll=False)
    by_id = {p["id"]: p for p in build_manifest(supply)["parameters"]}
    assert by_id["mode"]["options"] == ["current", "voltage"]
    assert "voltage_limit" in by_id and "NOT MEASURED" not in by_id["live_current"]["help"]
    assert supply.status().interface == "gpib" and not supply.status().output_unknown
    supply.shutdown()


def test_service_refuses_mode_switch_over_the_wire(monkeypatch, tmp_path):
    import json
    import zmq
    from kepco.net.service import KepcoService
    supply, _ = build_sim_system(analog_cfg(), seed=0)
    svc = KepcoService(supply, host="127.0.0.1", cmd_port=19140, pub_port=19141,
                       status_hz=20.0)
    svc.start()
    try:
        ctx = zmq.Context.instance()
        s = ctx.socket(zmq.REQ)
        s.setsockopt(zmq.RCVTIMEO, 3000)
        s.setsockopt(zmq.LINGER, 0)
        s.connect("tcp://127.0.0.1:19140")
        s.send(json.dumps({"cmd": "set_mode", "mode": "voltage"}).encode())
        r = json.loads(s.recv())
        assert r["ok"] is False and "mode switch" in r["error"]
        s.send(json.dumps({"cmd": "info"}).encode())
        info = json.loads(s.recv())["info"]
        assert info["interface"] == "analog"
        assert info["current_max_A"] == pytest.approx(4.9)
        s.send(json.dumps({"cmd": "status"}).encode())
        st = json.loads(s.recv())["status"]
        assert st["output_unknown"] is True and st["voltage_limit_V"] is None
        s.close()
    finally:
        svc.stop()


def test_run_service_analog_on_a_held_card_exits_4(monkeypatch, tmp_path):
    """--real --driver analog with the card held by usb6001: one stderr line,
    exit 4, no traceback. The claim comes before `import nidaqmx`, so no DAQmx
    is needed here."""
    monkeypatch.setenv("AALTOFLOW_LOCK_DIR", str(tmp_path / "locks"))
    other = hwlock.claim("Dev1", "usb6001")
    script = Path(__file__).resolve().parents[1] / "scripts" / "run_service.py"
    r = subprocess.run([sys.executable, str(script), "--real", "--driver", "analog",
                        "--ao", "Dev1/ao0", "--cmd-port", "19142", "--pub-port", "19143"],
                       capture_output=True, text=True, timeout=60, env=dict(os.environ))
    other.release()
    assert r.returncode == 4, r.stderr
    assert "Traceback" not in r.stderr
    err = r.stderr.strip().splitlines()
    assert len(err) == 1 and "DEV1" in err[0].upper() and "usb6001" in err[0]


# ---- the mode switch flipped while the service runs (2026-12-03) -------------
# Lukas set hardware.analog_mode = voltage in Settings on the running MO
# service; the GUI kept offering a CURRENT setpoint, because the backend had
# taken its mode once, at start. Worse, it read the edited config for the
# gain, so a current would have been scaled with the voltage gain.

def test_settings_mode_change_at_rest_is_adopted_and_writes_nothing(daq):
    cfg = analog_cfg(analog_amps_per_volt=1.0, analog_volts_per_volt=2.0)
    supply, clock, events = started(cfg)
    cfg.hardware.analog_mode = "voltage"         # what the Settings dialog does...
    supply.apply_config()                        # ...then Apply
    run_for(supply, clock, 0.3)
    assert daq.all_writes() == []                # declaring the switch writes nothing
    assert supply.mode == "voltage" and supply.status().mode == "voltage"
    assert cfg.output.mode == "voltage"
    assert supply.backend.fixed_mode == "voltage"
    assert supply.voltage_range() == (pytest.approx(-9.8), pytest.approx(9.8))
    assert any("now in voltage mode" in m for _, m in events)
    by_id = {p["id"]: p for p in build_manifest(supply)["parameters"]}
    assert by_id["mode"]["options"] == ["voltage"]
    assert by_id["voltage"]["max"] == pytest.approx(9.8) and "current" not in by_id
    with pytest.raises(ValueError, match="mode switch"):
        supply.set_mode("current")
    supply.set_voltage(4.0)
    supply.set_output(True)
    run_for(supply, clock, 4.0)
    assert daq.ao_task().writes[-1] == pytest.approx(2.0)     # 4 V / 2 V/V
    supply.shutdown()


def test_settings_mode_change_under_a_live_output_is_refused(daq):
    cfg = analog_cfg(analog_amps_per_volt=1.0, analog_volts_per_volt=2.0)
    cfg.ramp.rate_A_per_s = 10.0
    supply, clock, events = started(cfg)
    supply.set_current(2.0)
    supply.set_output(True)
    run_for(supply, clock, 1.0)
    assert daq.ao_task().writes[-1] == pytest.approx(2.0)
    cfg.hardware.analog_mode = "voltage"
    cfg.hardware.analog_amps_per_volt = 4.0
    supply.apply_config()
    assert supply.mode == "current"
    assert cfg.hardware.analog_mode == "current"             # Settings shows the truth again
    assert cfg.hardware.analog_amps_per_volt == 1.0
    assert any(lvl == "warn" and "output off first" in m for lvl, m in events)
    supply.set_current(3.0)
    run_for(supply, clock, 1.0)
    assert daq.ao_task().writes[-1] == pytest.approx(3.0)     # still 1 A/V
    supply.shutdown()


def test_config_edited_in_place_does_not_rescale_the_backend(daq):
    """The backend scales with ITS copy; an edit nobody applied changes nothing."""
    cfg = analog_cfg(analog_amps_per_volt=1.0)
    supply, clock, _ = started(cfg)
    cfg.hardware.analog_amps_per_volt = 4.0      # edited, not applied
    supply.backend.program_current(2.0)
    assert daq.ao_task().writes[-1] == pytest.approx(2.0)
    supply.shutdown()


def test_a_changed_channel_waits_for_a_restart(daq):
    cfg = analog_cfg()
    supply, clock, events = started(cfg)
    cfg.hardware.analog_ao_channel = "Dev2/ao1"
    supply.apply_config()
    supply.apply_config()                        # said once, not on every apply
    notes = [m for _, m in events if "restarted" in m]
    assert len(notes) == 1 and "analog_ao_channel" in notes[0]
    assert supply.backend.hw.analog_ao_channel == "Dev1/ao0"
    supply.shutdown()


def test_sim_analog_follows_the_mode_switch(monkeypatch, tmp_path):
    monkeypatch.setenv("AALTOFLOW_LOCK_DIR", str(tmp_path / "locks"))
    cfg = analog_cfg()
    supply, sim = build_sim_system(cfg, seed=0)
    supply.start(poll=False)
    supply.step()
    cfg.hardware.analog_mode = "voltage"
    supply.apply_config()
    supply.step()
    by_id = {p["id"]: p for p in build_manifest(supply)["parameters"]}
    assert by_id["mode"]["options"] == ["voltage"] and "voltage" in by_id
    assert [w for w in sim.writes if w[0] == "ao"] == []
    supply.set_voltage(3.0)
    supply.set_output(True)
    for _ in range(100):
        supply.step(dt=0.05)
    assert sim.ao_V == pytest.approx(1.5)                    # 3 V / 2 V/V
    supply.shutdown()
