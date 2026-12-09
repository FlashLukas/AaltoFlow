"""The real backend against a FAKE serial port: the exact bytes it sends, how
it parses (and refuses) replies, the resync after garbage, the COM-port claim.

FakeSignaloc below plays the instrument as the old driver knew it: one ASCII
character per command, replies end in CR, "R" takes two more bytes. Nothing
here needs pyserial or a port.
"""

import math

import pytest

from signaloc import hwlock, tables
from signaloc.backends.serial_signaloc import (SerialSignaloc, parse_pair,
                                               parse_values)
from signaloc.config import Config
from signaloc.hwlock import HardwareBusy
from signaloc.lockin import SignalocLockIn

MID = 524288                       # converter mid-scale: 0 V


class FakeSignaloc:
    """The instrument end of the line."""

    def __init__(self):
        self.count = 5898                       # ~50.0 kHz
        self.x, self.y, self.dc = MID + 20000, MID - 10000, MID + 60000
        self.overload = False
        self.px, self.pxcal = 2048, 2048
        self.replies_override: list[bytes] = []  # next '?' replies, verbatim
        self._pending_r = None                  # bytes of an "R" argument so far
        self.reverse_shift = False              # a unit that shifts the other way
        self.silent = False

    def handle(self, data: bytes, port: "FakePort") -> None:
        for b in data:
            if self._pending_r is not None:
                self._pending_r.append(b)
                if len(self._pending_r) == 2:
                    n = int.from_bytes(bytes(self._pending_r), "big")
                    self.px = (self.px + (-n if self.reverse_shift else n)) % 4096
                    self._pending_r = None
                continue
            c = chr(b)
            if self.silent:
                continue
            if c == "R":
                self._pending_r = bytearray()
            elif c == "?":
                if self.replies_override:
                    port.inbuf += self.replies_override.pop(0)
                else:
                    mark = "!" if self.overload else ">"
                    port.inbuf += f"{mark}{self.count},{self.x},{self.y},{self.dc}\r".encode()
            elif c == "T":
                port.inbuf += f"<{self.px},17\r".encode()
            elif c == "o":
                port.inbuf += f"<{self.pxcal},99\r".encode()
            # every other letter is a setting: no reply (as the old driver assumed)


class FakePort:
    def __init__(self, dev: FakeSignaloc):
        self.dev = dev
        self.writes: list[bytes] = []
        self.inbuf = bytearray()
        self.resets = 0
        self.closed = False

    def write(self, data):
        self.writes.append(bytes(data))
        self.dev.handle(bytes(data), self)

    def read_until(self, term=b"\r"):
        i = self.inbuf.find(term)
        if i < 0:                               # a timeout: whatever came
            out, self.inbuf = bytes(self.inbuf), bytearray()
            return out
        out = bytes(self.inbuf[:i + 1])
        del self.inbuf[:i + 1]
        return out

    def reset_input_buffer(self):
        self.resets += 1
        self.inbuf.clear()

    def close(self):
        self.closed = True


@pytest.fixture
def rig():
    dev = FakeSignaloc()
    ports = []

    def factory(port, baud, timeout):
        assert (baud, timeout) == (115200, 2.0)         # the old driver's settings
        p = FakePort(dev)
        ports.append(p)
        return p

    be = SerialSignaloc("COM7", serial_factory=factory, sleep=lambda s: None)
    return dev, be, ports


# ---- parsing ---------------------------------------------------------------------------

def test_parse_values_normal_and_overloaded():
    v = parse_values(f">5898,{MID},{MID},{MID}\r")
    assert v["freq_Hz"] == pytest.approx(294912000 / 5898)
    assert v["x"] == v["y"] == v["dc"] == pytest.approx(0.0, abs=1e-12)
    assert v["overload"] is False
    assert parse_values(f"!5898,{MID},{MID},{MID}\r")["overload"] is True


def test_parse_values_skips_leftover_bytes_before_the_marker():
    v = parse_values(f"5,12\r>5898,{MID},{MID},{MID}\r")
    assert v["freq_Hz"] == pytest.approx(294912000 / 5898)


def test_no_reference_parses_to_nan():
    assert math.isnan(parse_values(f">0,{MID},{MID},{MID}\r")["freq_Hz"])


@pytest.mark.parametrize("bad", ["", "\r", "5898,1,2,3\r", ">5898,1,2\r",
                                 ">5898,1,2,3,4\r", ">5898,1,x,3\r", ">5898,1.5,2,3\r"])
def test_malformed_values_are_refused(bad):
    with pytest.raises(ValueError):
        parse_values(bad)


def test_parse_pair():
    assert parse_pair("<2048,17\r", "'T'") == (2048, 17)
    with pytest.raises(ValueError):
        parse_pair("2048,17\r", "'T'")
    with pytest.raises(ValueError):
        parse_pair("<2048\r", "'T'")


# ---- bytes on the wire -----------------------------------------------------------------

def test_open_sends_poll_mode_and_reads_but_never_calibrates(rig):
    dev, be, ports = rig
    be.open()
    try:
        assert ports[0].writes == [b"<", b"?"]
        assert b"m" not in ports[0].writes
    finally:
        be.close()
    assert ports[0].closed


def test_exact_bytes_of_every_command(rig):
    dev, be, ports = rig
    be.open()
    p = ports[0]
    p.writes.clear()
    be.set_gain(2)
    be.set_time_constant(7)
    be.set_reference(1)
    be.calibrate()
    be.shift_phase(3868)
    be.shift_phase(-1)
    be.read_phase()
    be.read_values()
    assert p.writes == [b"K", b"P", b"l", b"m", b"R\x0f\x1c", b"R\x0f\xff",
                        b"T", b"o", b"?"]
    be.close()


def test_read_values_converts(rig):
    dev, be, _ = rig
    be.open()
    v = be.read_values()
    assert v["x"] == pytest.approx(tables.xy_from_count(MID + 20000))
    assert v["y"] < 0 < v["dc"]
    dev.count = 0
    assert math.isnan(be.read_values()["freq_Hz"])
    dev.overload = True
    assert be.read_values()["overload"] is True
    be.close()


def test_garbage_raises_then_the_next_query_is_in_step_again(rig):
    dev, be, ports = rig
    be.open()
    p = ports[0]
    # a malformed line followed by a stray second line on the wire
    dev.replies_override = [b">58a8,1,2,3\r>1,2,3,4\r"]
    resets = p.resets
    with pytest.raises(ValueError):
        be.read_values()
    assert p.resets > resets                  # drained after the bad reply
    v = be.read_values()                      # the stray line is NOT read as the answer
    assert v["freq_Hz"] == pytest.approx(294912000 / 5898)
    be.close()


def test_no_reply_is_a_timeout(rig):
    dev, be, _ = rig
    be.open()
    dev.silent = True
    with pytest.raises(TimeoutError):
        be.read_values()
    dev.replies_override = [b">5898,1,2"]      # cut off: no CR
    dev.silent = False
    with pytest.raises(TimeoutError):
        be.read_values()
    be.close()


def test_phase_read_uses_both_registers(rig):
    dev, be, _ = rig
    be.open()
    dev.px, dev.pxcal = 2048 - 1024, 2048
    assert be.read_phase() == pytest.approx(90.0)
    be.close()


# ---- through the brain -------------------------------------------------------------------

def _brain(be):
    cfg = Config()
    li = SignalocLockIn(be, cfg)
    events = []
    li._on_event = lambda lvl, msg: events.append((lvl, msg))
    return li, events


def test_start_adopts_the_phase_and_writes_no_setting(rig):
    dev, be, ports = rig
    dev.px = 2048 - 512                          # +45 deg on the "front panel"
    li, _ = _brain(be)
    li.start(poll=False)
    try:
        assert ports[0].writes == [b"<", b"?", b"T", b"o"]
        st = li.status()
        assert st.phase_deg == pytest.approx(45.0)
        assert st.gain is None and st.time_constant is None and st.reference is None
    finally:
        li.shutdown()


def test_start_writes_the_ini_settings_after_reading_the_phase(rig):
    dev, be, ports = rig
    li, _ = _brain(be)
    li.cfg.demod.gain, li.cfg.demod.time_constant, li.cfg.demod.reference = (
        "9 dB", "64 ms", "1f")
    li.start(poll=False)
    try:
        w = ports[0].writes
        assert w[:4] == [b"<", b"?", b"T", b"o"]     # connect + phase read first
        sent = b"".join(w[4:])
        for cmd in (tables.GAIN_CMDS[tables.gain_index("9 dB")],
                    tables.TC_CMDS[tables.tc_index("64 ms")],
                    tables.REF_CMDS[tables.ref_index("1f")]):
            cmd = cmd if isinstance(cmd, bytes) else cmd.encode()
            assert cmd in sent
        assert b"m" not in sent                      # no calibration at start
        st = li.status()
        assert (st.gain, st.time_constant, st.reference) == ("9 dB", "64 ms", "1f")
    finally:
        li.shutdown()


@pytest.mark.parametrize("start, target", [(0.0, 30.0), (30.0, -150.0), (170.0, -170.0)])
def test_set_phase_lands_in_both_directions(rig, start, target):
    dev, be, ports = rig
    dev.px = (2048 - round(start / tables.DEG_PER_STEP)) % 4096
    li, _ = _brain(be)
    li.start(poll=False)
    try:
        li.set_phase(target)
        st = li.status()
        assert abs(tables.wrap_deg(st.phase_deg - target)) <= tables.DEG_PER_STEP
        assert st.phase_set_deg == pytest.approx(target)
        sent = [w for w in ports[0].writes if w.startswith(b"R")]
        assert sent == [tables.shift_bytes(tables.phase_shift_steps(start, target))]
    finally:
        li.shutdown()


def test_set_phase_refuses_loudly_when_the_phase_does_not_land(rig):
    dev, be, _ = rig
    dev.reverse_shift = True                     # a unit that turns the other way
    li, events = _brain(be)
    li.start(poll=False)
    try:
        with pytest.raises(RuntimeError, match="did not land"):
            li.set_phase(40.0)
        assert any(lvl == "error" for lvl, _ in events)
    finally:
        li.shutdown()


def test_a_malformed_reply_does_not_kill_polling(rig):
    dev, be, _ = rig
    li, events = _brain(be)
    li.start(poll=False)
    try:
        dev.replies_override = [b"#garbage\r"]
        li.poll_once()                            # must not raise
        assert "ValueError" in li.status().hw_error
        assert any(lvl == "error" and "hardware read failed" in m for lvl, m in events)
        li.poll_once()
        assert li.status().hw_error == ""
        assert li.status().ref_ok
    finally:
        li.shutdown()


def test_the_poll_thread_survives_bad_replies(rig):
    import time
    dev, be, _ = rig
    li, _ = _brain(be)
    li.cfg.hardware.poll_hz = 100.0
    li.start(poll=True)
    try:
        dev.replies_override = [b"junk\r"] * 5
        time.sleep(0.4)
        assert li._thread.is_alive()
        assert li.status().hw_error == "" and li.status().ref_ok
    finally:
        li.shutdown()


# ---- one COM port, one service (hwlock) ----------------------------------------------------

def test_the_com_port_is_claimed_and_released(rig):
    dev, be, ports = rig
    be.open()
    try:
        assert any(h.get("module") == "signaloc" for h in hwlock.held())
        other = SerialSignaloc("COM7", serial_factory=lambda *a: FakePort(dev),
                               sleep=lambda s: None)
        with pytest.raises(HardwareBusy):
            other.open()
        # the refused one never touched the port
        assert len(ports) == 1
    finally:
        be.close()
    again = SerialSignaloc("COM7", serial_factory=lambda *a: FakePort(dev),
                           sleep=lambda s: None)
    again.open()
    again.close()


def test_a_failed_open_releases_the_claim(rig):
    dev, be, _ = rig
    dev.silent = True                            # nothing answers the first '?'
    with pytest.raises(TimeoutError):
        be.open()
    assert not any(h.get("module") == "signaloc" for h in hwlock.held())


def test_without_pyserial_the_message_says_what_to_install(monkeypatch):
    import builtins
    real_import = builtins.__import__

    def fake_import(name, *a, **k):
        if name == "serial":
            raise ImportError("no serial")
        return real_import(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    be = SerialSignaloc("COM9")
    with pytest.raises(RuntimeError, match="--extra real"):
        be.open()
