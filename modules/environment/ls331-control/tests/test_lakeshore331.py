"""The REAL backend (backends/lakeshore331.py) against a FAKE pyvisa instrument.

Offline: the fake resource manager hands out a FakeLs331 that answers the
331's queries from a small state dict and records every write. That pins down
  * the exact command strings (SETP 1,12.500 ...),
  * the parsing of each reply format,
  * the *IDN? model check (a different instrument is refused clearly),
  * the RS-232 frame (7 data bits, odd parity),
  * the start-up rule: open() + the brain's start send NO write at all,
  * the hwlock claim on the address, and its release on close / failure.
"""

import pytest

from ls331 import hwlock
from ls331.backends.base import ControlSetup
from ls331.backends.lakeshore331 import LakeShore331, Ls331Error
from ls331.config import Config
from ls331.controller import Ls331Controller


class FakeLs331:
    """Answers like a 331 (reply formats as the manual shows them; # VERIFY
    on the real unit is noted in the backend)."""

    def __init__(self, idn="LSCI,MODEL331S,123456,1.8"):
        self.idn = idn
        self.writes = []
        self.queries = []
        self.closed = False
        self.timeout = None
        self.read_termination = self.write_termination = None
        self.s = {
            "KRDG? A": "+004.231", "KRDG? B": "+004.302",
            "SRDG? A": "+1.62345", "SRDG? B": "+1.62100",
            "RDGST? A": "000", "RDGST? B": "000",
            "SETP? 1": "+004.200", "SETP? 2": "+010.000",
            "CSET? 1": "A,1,0,1", "CSET? 2": "B,1,1,1",
            "RAMP? 1": "0,+01.0", "RAMP? 2": "1,+05.0",
            "RAMPST? 1": "0", "RAMPST? 2": "0",
            "CMODE? 1": "1", "CMODE? 2": "3",
            "PID? 1": "+0050.0,+0020.0,+000", "PID? 2": "+0100.0,+0010.0,+005",
            "MOUT? 1": "+000.00", "MOUT? 2": "+012.50",
            "RANGE?": "2", "HTR?": "+031.6", "HTRST?": "0",
            "ANALOG?": "0,3,A,1,+100.0,+000.0,+000.0", "AOUT?": "+012.5",
        }
        # the zone tables: loop 1 zone 1 up to 20 K on low, the rest unused
        for loop in (1, 2):
            for z in range(1, 11):
                self.s[f"ZONE? {loop},{z}"] = "+000.000,+0050.0,+0020.0,+000,+000.00,0"
        self.s["ZONE? 1,1"] = "+020.000,+0030.0,+0010.0,+000,+000.00,1"

    def query(self, cmd):
        self.queries.append(cmd)
        if cmd == "*IDN?":
            return self.idn + "\r\n"
        return self.s[cmd]

    def write(self, cmd):
        self.writes.append(cmd)

    def close(self):
        self.closed = True


class FakeRM:
    def __init__(self, inst):
        self.inst = inst
        self.opened = []

    def open_resource(self, name):
        self.opened.append(name)
        return self.inst


def _backend(resource="GPIB0::12::INSTR", inst=None):
    inst = inst or FakeLs331()
    rm = FakeRM(inst)
    return LakeShore331(resource, command_gap_s=0.0, resource_manager=rm), inst


def test_open_checks_the_model_and_only_asks():
    b, inst = _backend()
    b.open()
    try:
        assert inst.queries == ["*IDN?"] and inst.writes == []
        assert inst.read_termination == "\r\n" and inst.write_termination == "\r\n"
        assert b.idn() == "LSCI,MODEL331S,123456,1.8"
    finally:
        b.close()
    assert inst.closed


@pytest.mark.parametrize("idn", ["LSCI,MODEL332S,1,1", "LSCI,MODEL455,1,1",
                                 "Keysight,N5222A,1,1", ""])
def test_a_different_instrument_is_refused_and_released(idn):
    b, inst = _backend(inst=FakeLs331(idn=idn))
    with pytest.raises(Ls331Error, match="not a Lake Shore 331"):
        b.open()
    assert inst.closed and inst.writes == []
    assert hwlock.held() == []                  # the failed open gave the address back


def test_serial_frame_is_seven_odd_one():
    pytest.importorskip("pyvisa")
    from pyvisa import constants
    b, inst = _backend("ASRL5::INSTR")
    b.open()
    try:
        assert inst.baud_rate == 9600 and inst.data_bits == 7
        assert inst.parity == constants.Parity.odd
        assert inst.stop_bits == constants.StopBits.one
    finally:
        b.close()


def test_replies_are_parsed():
    b, inst = _backend()
    b.open()
    try:
        assert b.read_kelvin("a") == 4.231 and b.read_sensor_units("B") == 1.621
        assert b.read_reading_status("A") == 0
        assert b.read_setpoint(2) == 10.0
        assert b.read_control_setup(2) == ControlSetup("B", 1, 1, 1)
        assert b.read_ramp(1) == (False, 1.0) and b.read_ramp(2) == (True, 5.0)
        assert b.read_ramp_status(1) is False
        assert b.read_mode(2) == 3
        assert b.read_pid(2) == (100.0, 10.0, 5.0)
        assert b.read_manual_output(2) == 12.5
        assert b.read_heater_range() == 2 and b.read_heater_output() == 31.6
        assert b.read_heater_status() == 0
        assert b.read_loop2_enabled() is True and b.read_loop2_output() == 12.5
        inst.s["RDGST? A"] = "033"
        assert b.read_reading_status("A") == 33
        inst.s["CSET? 2"] = "A,2,0"                  # loop 2 without the 4th field
        assert b.read_control_setup(2) == ControlSetup("A", 2, 0, 1)
        with pytest.raises(ValueError):
            b.read_kelvin("C")
        with pytest.raises(ValueError):
            b.read_setpoint(3)
    finally:
        b.close()


def test_command_strings():
    b, inst = _backend()
    b.open()
    try:
        b.set_setpoint(1, 12.5)
        b.set_ramp(2, True, 2.25)
        b.set_mode(1, 4)
        b.set_pid(1, 50, 20.04, 3.4)
        b.set_manual_output(2, 7.5)
        b.set_heater_range(3)
        b.set_control_setup(1, ControlSetup("B", 1, 0, 2))
        b.set_loop2_enabled(False)
        assert inst.writes == ["SETP 1,12.500", "RAMP 2,1,2.2", "CMODE 1,4",
                               "PID 1,50.0,20.0,3", "MOUT 2,7.50", "RANGE 3",
                               "CSET 1,B,1,0,2", "ANALOG 0,0,A,1,+100.0,+000.0,+000.0"]
        with pytest.raises(ValueError):
            b.set_heater_range(4)
        with pytest.raises(ValueError):
            b.set_mode(1, 7)
    finally:
        b.close()


def test_brain_start_and_polls_send_no_write():
    """The adopt-on-start rule end to end: the real backend under the brain,
    through start, several polls and stop -- not one write."""
    b, inst = _backend()
    cfg = Config()
    ctrl = Ls331Controller(b, cfg)
    ctrl.start(poll=False)
    try:
        for _ in range(3):
            ctrl.poll_once()
        s = ctrl.status()
        assert s.temperature_a_K == 4.231 and s.setpoint_2_K == 10.0
        assert s.heater_range == "medium" and s.mode_2 == "open_loop"
        assert s.ramp_on_2 and s.output_2_on and s.input_2 == "B"
        assert not s.simulated
        # both zone tables were READ at start (20 ZONE? queries) ...
        assert sum(q.startswith("ZONE? ") for q in inst.queries) == 20
        assert ctrl.get_zones(1)["zones"][0]["top_K"] == 20.0
        assert s.zone_1 == 1                       # setpoint 4.2 K is in zone 1
        # ... and are NOT re-read by the polls (10 queries per loop is too slow)
        n = len(inst.queries)
        ctrl.poll_once()
        assert not any(q.startswith("ZONE?") for q in inst.queries[n:])
    finally:
        ctrl.shutdown()
    assert inst.writes == []
    assert hwlock.held() == []


def test_brain_turns_rdgst_and_htrst_into_nan_and_a_fault():
    b, inst = _backend()
    ctrl = Ls331Controller(b, Config())
    ctrl.start(poll=False)
    try:
        inst.s["RDGST? B"] = "001"
        inst.s["KRDG? B"] = "+000.000"
        inst.s["HTRST?"] = "1"
        inst.s["RANGE?"] = "0"
        ctrl.poll_once()
        s = ctrl.status()
        assert s.reading_b == "invalid" and s.temperature_b_K != s.temperature_b_K
        assert s.heater_fault == "open load"
        with pytest.raises(RuntimeError, match="fault"):
            ctrl.set_heater_range("low")
        assert "RANGE 1" not in inst.writes
    finally:
        ctrl.shutdown()


def test_hwlock_claim_and_release():
    a, _ = _backend("GPIB0::12::INSTR")
    a.open()
    try:
        assert len(hwlock.held()) == 1
        b, inst_b = _backend("GPIB::12")         # the same address, spelled differently
        with pytest.raises(hwlock.HardwareBusy) as ei:
            b.open()
        assert "ls331" in str(ei.value)
        assert inst_b.queries == []              # not a byte sent to the busy 331
        c, _ = _backend("GPIB0::13::INSTR")      # another address is fine
        c.open()
        c.close()
    finally:
        a.close()
    assert hwlock.held() == []
    d, _ = _backend("GPIB0::12::INSTR")
    d.open()                                     # free again after close
    d.close()


def test_com_port_and_asrl_are_one_address():
    a, _ = _backend("ASRL5::INSTR")
    a.open()
    try:
        b, _ = _backend("COM5")
        with pytest.raises(hwlock.HardwareBusy):
            b.open()
    finally:
        a.close()


def test_no_pyvisa_message_is_clear(monkeypatch):
    import builtins
    real_import = builtins.__import__

    def fake_import(name, *a, **kw):
        if name == "pyvisa":
            raise ImportError("no pyvisa")
        return real_import(name, *a, **kw)
    monkeypatch.setattr(builtins, "__import__", fake_import)
    b = LakeShore331("GPIB0::12::INSTR")
    with pytest.raises(Ls331Error, match="extra real"):
        b.open()
    assert hwlock.held() == []
