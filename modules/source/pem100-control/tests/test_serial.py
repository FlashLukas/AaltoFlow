"""The real backend against a FAKE serial port: the exact bytes it sends and
how it reads the controller's replies. No pyserial, no hardware.

The fake answers the way the old lab driver expects: every reply ends in
LF CR "*", and a read's value is the second-last LF-CR-separated field.
"""

from __future__ import annotations

import math
import time

import pytest

from pem100 import hwlock
from pem100.backends import hinds_serial as hs
from pem100.backends.hinds_serial import HindsPEM100
from pem100.config import Config
from pem100.modulator import Modulator

END = b"\n\r*"


class FakeSerial:
    """Records every write; answers from a tiny model of the controller."""

    def __init__(self, wl_tenths=6328, ret_milli=383, inhibit=0,
                 inhibit_query=True, silent=False, junk=0):
        self.writes: list[bytes] = []
        self.wl, self.ret, self.inh = wl_tenths, ret_milli, inhibit
        self.inhibit_query = inhibit_query
        self.silent = silent           # a dead line: read_until returns b""
        self._out = b""
        self.closed = False
        self.resets = 0
        # stray characters in the controller's input line: the next `junk`
        # commands are answered "?" (MO PC, 2026-12-02); an empty line clears it
        self.junk = junk

    def reset_input_buffer(self):
        self.resets += 1

    def write(self, data: bytes):
        self.writes.append(data)
        cmd = data.decode("ascii").rstrip("\r")
        echo = data.rstrip(b"\r")
        if cmd == "":
            self.junk = 0                  # an empty line: just the prompt
            self._out = END
        elif self.junk > 0:
            self.junk -= 1
            self._out = b"?" + END
        elif cmd == "W":
            self._out = b"W\n\r" + str(self.wl).encode() + END
        elif cmd == "R":
            self._out = b"R\n\r" + str(self.ret).encode() + END
        elif cmd == "I":
            self._out = (b"I\n\r" + str(self.inh).encode() + END) if self.inhibit_query else b""
        elif cmd.startswith("W:"):
            self.wl = int(cmd[2:]); self._out = echo + END
        elif cmd.startswith("R:"):
            self.ret = int(cmd[2:]); self._out = echo + END
        elif cmd.startswith("I:"):
            self.inh = int(cmd[2:]); self._out = echo + END
        else:
            self._out = b"?" + END

    def read_until(self, terminator):
        assert terminator == END
        if self.silent:
            return b""
        out, self._out = self._out, b""
        return out

    def close(self):
        self.closed = True


def _backend(fake, port="COM9"):
    opened = []

    def factory(p, baud, timeout):
        opened.append((p, baud, timeout))
        return fake
    b = HindsPEM100(port, timeout_s=0.5, serial_factory=factory)
    b.opened = opened
    return b


# ---- the encoders, byte for byte ---------------------------------------------

@pytest.mark.parametrize("nm, expect", [
    (632.8, b"W:006328\r"), (0.0, b"W:000000\r"), (1550.0, b"W:015500\r"),
    (19999.9, b"W:199999\r"), (632.84, b"W:006328\r"), (632.86, b"W:006329\r")])
def test_wavelength_bytes(nm, expect):
    assert hs.wavelength_command(nm) == expect


@pytest.mark.parametrize("bad", [-0.1, 20000.0, 25000.0, math.nan, math.inf])
def test_wavelength_out_of_field_is_refused(bad):
    with pytest.raises(ValueError, match="wavelength"):
        hs.wavelength_command(bad)


@pytest.mark.parametrize("waves, expect", [
    (0.25, b"R:0250\r"), (0.383, b"R:0383\r"), (1.0, b"R:1000\r"), (0.0, b"R:0000\r")])
def test_retardation_bytes(waves, expect):
    assert hs.retardation_command(waves) == expect


@pytest.mark.parametrize("bad", [-0.01, 1.001, math.nan])
def test_retardation_out_of_range_is_refused(bad):
    with pytest.raises(ValueError, match="retardation"):
        hs.retardation_command(bad)


def test_inhibit_bytes():
    assert hs.inhibit_command(False) == b"I:0\r"
    assert hs.inhibit_command(True) == b"I:1\r"


# ---- reply parsing ------------------------------------------------------------

def test_reply_value_takes_the_second_last_field():
    assert hs.reply_value(b"W\n\r6328" + END, b"W\r") == 6328
    assert hs.reply_value(b"\n\r006328" + END, b"W\r") == 6328      # zero-padded
    assert hs.reply_value(b"W:006328" + END, b"W\r") == 6328        # an echo in the field


def test_incomplete_reply_is_a_timeout_not_a_crash():
    with pytest.raises(TimeoutError, match="no complete reply"):
        hs.reply_value(b"W\n\r63", b"W\r")
    with pytest.raises(TimeoutError):
        hs.reply_value(b"", b"W\r")


def test_garbled_reply_is_a_clear_error():
    with pytest.raises(RuntimeError, match="expected a number"):
        hs.reply_value(b"W\n\rabc" + END, b"W\r")


# ---- the backend on the fake port -------------------------------------------

def test_open_reads_only_and_learns_inhibit_readback():
    fake = FakeSerial()
    b = _backend(fake)
    b.open()
    assert b.opened == [("COM9", 2400, 0.5)]           # 2400 baud, fixed
    assert fake.writes == [b"\r", b"W\r", b"I\r"]     # an empty line + queries: nothing SET
    assert b.inhibit_readable is True
    assert b.read_wavelength_nm() == 632.8
    assert b.read_retardation_waves() == 0.383
    assert b.read_inhibit() is False
    b.close()
    assert fake.closed


def test_sets_send_the_exact_bytes():
    fake = FakeSerial()
    b = _backend(fake)
    b.open()
    fake.writes.clear()
    b.set_wavelength_nm(632.8)
    b.set_retardation_waves(0.25)
    b.set_inhibit(True)
    b.set_inhibit(False)
    assert fake.writes == [b"W:006328\r", b"R:0250\r", b"I:1\r", b"I:0\r"]
    b.close()


def test_controller_without_inhibit_query():
    fake = FakeSerial(inhibit_query=False)
    b = _backend(fake)
    b.open()
    assert b.inhibit_readable is False
    assert b.read_inhibit() is None
    b.close()


def test_dead_line_times_out_and_releases_the_port():
    fake = FakeSerial(silent=True)
    b = _backend(fake)
    with pytest.raises(TimeoutError, match="no reply"):
        b.open()
    assert hwlock.held() == []                          # claim given back
    assert fake.closed


def test_every_exchange_flushes_leftovers_first():
    fake = FakeSerial()
    b = _backend(fake)
    b.open()
    n = fake.resets
    b.read_wavelength_nm()
    assert fake.resets == n + 1
    b.close()


def test_same_com_port_twice_is_refused():
    a = _backend(FakeSerial(), "COM9")
    a.open()
    with pytest.raises(hwlock.HardwareBusy, match="pem100"):
        _backend(FakeSerial(), "COM9").open()
    other = _backend(FakeSerial(), "COM10")             # the second PEM: fine
    other.open()
    other.close()
    a.close()
    assert hwlock.held() == []


def test_sim_claims_nothing():
    from pem100.sim_system import build_sim_system
    mod, _ = build_sim_system(Config())
    mod.start()
    assert hwlock.held() == []
    mod.shutdown()


def test_modulator_on_the_real_backend_end_to_end():
    """Brain + real backend + fake port: adopt (no writes), set, read back."""
    fake = FakeSerial(wl_tenths=5320, ret_milli=250, inhibit=1)
    cfg = Config()
    cfg.hardware.settle_s = 0.0
    mod = Modulator(_backend(fake), cfg)
    mod.start()
    s = mod.status()
    assert (s.wavelength_nm, s.retardation_waves, s.inhibited) == (532.0, 0.25, True)
    assert not any(b":" in w for w in fake.writes)     # adopt: nothing set
    mod.set_wavelength(632.8)
    t0 = time.monotonic()
    while mod.status().busy and time.monotonic() - t0 < 3:
        time.sleep(0.01)
    assert b"W:006328\r" in fake.writes
    assert mod.status().wavelength_nm == 632.8
    mod.shutdown()
    assert hwlock.held() == []


def test_stray_characters_at_open_do_not_stop_the_start():
    # MO PC, 2026-12-02: the first command after the port opened was answered
    # b"\n\r?\n\r*" and the service refused to start, on both PEMs. open()
    # now sends an empty line first, which clears the controller's input line.
    fake = FakeSerial(junk=1)
    b = _backend(fake)
    b.open()
    assert fake.writes[0] == b"\r"
    assert b.read_wavelength_nm() == 632.8
    b.close()


def test_a_question_mark_is_retried_once_then_an_error():
    fake = FakeSerial()
    b = _backend(fake)
    b.open()
    fake.junk = 1                          # one "?" -> cleared and asked again
    fake.writes.clear()
    assert b.read_retardation_waves() == 0.383
    assert fake.writes == [b"R\r", b"\r", b"R\r"]
    fake.writes.clear()

    def always_unknown(data):
        fake.writes.append(data)
        fake._out = END if data == b"\r" else b"?" + END
    fake.write = always_unknown            # a command it really does not know
    with pytest.raises(RuntimeError, match=r"expected a number.*'\?'"):
        b.read_wavelength_nm()
    assert fake.writes == [b"W\r", b"\r", b"W\r"]      # one retry, no more
    b.close()
