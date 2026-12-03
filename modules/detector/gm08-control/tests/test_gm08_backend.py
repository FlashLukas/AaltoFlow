"""The real USB-HID backend against a FAKE Windows HID layer (offline).

FakeWin stands in for backends/gm08.py's _Win: it answers each 9-byte OUTPUT
report the way the GM08 does (byte [1] of one INPUT report; a value's low
byte to its command, the high byte to the following 0x00) and logs every
command byte that would have reached the meter. So these tests check the
protocol AND the read-only promise: nothing but the query bytes ever leaves,
except set range (12 + its data byte), the one setter Lukas asked for.
"""

import ctypes
import types

import pytest

from gm08 import hwlock
from gm08.backends import gm08 as real
from gm08.backends.base import Gm08Backend

PRODUCT = "Pic16C745/765 USB Support Firmware, Ver. 2.00"

#: Every setter in the GM08 command set (gm0.h). None may go out as a query
#: (_xfer); of them only set range (12) may go out, through set_range: setdata,
#: EEPROM write (7!), simulated key (14; 'O' = off), lock, units, mode,
#: language, reset peak, null, auto-zero, clock, register pointer, save setup,
#: interval, filter, address must NEVER be sent.
FORBIDDEN = {2, 3, 7, 8, 9, 12, 14, 15, 18, 19, 20, 21, 22, 23, 24,
             *range(26, 37), 38, 39, 40, 45}


class FakeMeter:
    """What the GM08's firmware answers (the part of it these tests need)."""

    def __init__(self, raw=10, range_byte=1, units=0, mode=0, probe=ord("T"),
                 firmware=0x01B4):
        self.values = {real.CMD_READING: raw & 0xFFFF, real.CMD_RANGE: range_byte,
                       real.CMD_UNITS: units, real.CMD_MODE: mode,
                       real.CMD_PROBE: probe, real.CMD_FIRMWARE: firmware}
        self.sent = []              # every command byte that reached the meter
        self._high = 0
        self._set = None            # a setter command waiting for its data report
        self.answer = 0
        self.silent = False         # True: never answers a read

    def write(self, cmd):
        self.sent.append(cmd)
        if self._set is not None:
            # the data report of a setter (gm0_gmcmd): the range + 128
            setter, self._set = self._set, None
            if setter == real.CMD_SET_RANGE:
                r = cmd - 128
                old = self.values[real.CMD_RANGE]
                self.values[real.CMD_RANGE] = (4 | (old & 3)) if r == 4 else r
            self.answer = cmd
            return
        if cmd == real.CMD_SET_RANGE:
            self._set = cmd
            self.answer = cmd
            return
        if cmd == real.CMD_DATA:
            self.answer = self._high
        elif cmd == real.CMD_ATTENTION:
            self.answer = real.CMD_ATTENTION
        else:
            v = self.values.get(cmd, 0)
            self.answer, self._high = v & 0xFF, (v >> 8) & 0xFF


class FakeWin:
    """The few Windows calls HirstGM08 makes, backed by a FakeMeter."""

    INVALID = -1

    def __init__(self, meter, product=PRODUCT, present=True):
        self.meter, self.product, self.present = meter, product, present
        self.last_error = 0
        self.opened = []
        self.closed = []
        self.wt = types.SimpleNamespace(DWORD=ctypes.c_uint32)
        self.ct = types.SimpleNamespace(
            c_ubyte=ctypes.c_ubyte, byref=lambda x: x, sizeof=ctypes.sizeof,
            create_unicode_buffer=ctypes.create_unicode_buffer,
            get_last_error=lambda: self.last_error)

        class OVERLAPPED:
            hEvent = None
        self.OVERLAPPED = OVERLAPPED
        w = self

        class K32:
            def CreateFileW(self, path, access, share, sa, disp, flags, tmpl):
                w.opened.append((path, access))
                return 1234

            def CloseHandle(self, h):
                w.closed.append(h)
                return True

            def CreateEventW(self, *a):
                return 99

            def ResetEvent(self, h):
                return True

            def WriteFile(self, h, buf, n, _, ov):
                assert n == real.REPORT_LEN and buf[0] == 0
                w.meter.write(int(buf[1]))
                return True

            def ReadFile(self, h, buf, n, _, ov):
                if w.meter.silent:
                    w.last_error = 997               # ERROR_IO_PENDING ...
                    return False
                buf[1] = w.meter.answer
                return True

            def WaitForSingleObject(self, h, ms):
                return 258                           # ... WAIT_TIMEOUT

            def GetOverlappedResult(self, *a):
                return True

            def CancelIo(self, h):
                return True

        class Hid:
            def HidD_GetProductString(self, h, buf, size):
                buf.value = w.product
                return True

            def HidD_FlushQueue(self, h):
                return True

        self.k32, self.hid = K32(), Hid()

    def paths(self, vid, pid):
        return [r"\\?\hid#vid_04d8&pid_0002#fake"] if self.present else []


@pytest.fixture
def fake(monkeypatch):
    """A FakeMeter behind a FakeWin, patched in for real._Win."""
    box = types.SimpleNamespace(meter=FakeMeter(), product=PRODUCT, present=True)

    def make():
        box.win = FakeWin(box.meter, box.product, box.present)
        return box.win
    monkeypatch.setattr(real, "_Win", make)
    return box


def test_satisfies_the_protocol():
    assert isinstance(real.HirstGM08(), Gm08Backend)


def test_open_reads_firmware_and_claims_the_device(fake):
    m = real.HirstGM08()
    m.open()
    try:
        assert "firmware code 0x01B4" in m.idn()
        assert [h["address"] for h in hwlock.held()] == ["HID::04D8:0002"]
        # attention twice, then the firmware query
        assert fake.meter.sent[:2] == [0x2A, 0x2A]
        assert real.CMD_FIRMWARE in fake.meter.sent
    finally:
        m.close()
    assert hwlock.held() == []


def test_reading_range_units_mode_probe(fake):
    fake.meter = FakeMeter(raw=-25, range_byte=0x05, units=1, mode=2, probe=0x6C54)
    m = real.HirstGM08()
    m.open()
    try:
        assert m.read_reading() == (-25, 5, 1)       # signed count, range with the auto bit
        assert m.read_mode() == 2
        assert m.read_probe() == 0x6C54              # 'lT': low byte + 256 x high byte
    finally:
        m.close()


def test_only_query_bytes_ever_reach_the_meter(fake):
    m = real.HirstGM08()
    m.open()
    try:
        for _ in range(3):
            m.read_reading()
        m.read_mode()
        m.read_probe()
    finally:
        m.close()
    sent = set(fake.meter.sent)
    assert sent <= real._SENDABLE
    assert not sent & FORBIDDEN


@pytest.mark.parametrize("cmd", sorted(FORBIDDEN))
def test_a_setter_is_refused_before_it_is_sent(fake, cmd):
    m = real.HirstGM08()
    m.open()
    try:
        before = list(fake.meter.sent)
        with pytest.raises(real.Gm08Error, match="not a query"):
            m._xfer(cmd)
        assert fake.meter.sent == before
    finally:
        m.close()


def test_the_sendable_set_is_queries_only():
    assert real._SENDABLE == {0x2A, 0x31, 0x30, 0x2F, 0x2E, 0x29, 0x2B, 0x00}


def test_the_only_setter_is_range_with_five_data_bytes():
    assert real._SETTERS == {12: {128, 129, 130, 131, 132}}


@pytest.mark.parametrize("rng, data", [(0, 128), (2, 130), (3, 131), (4, 132)])
def test_set_range_sends_attention_then_12_then_the_range_plus_128(fake, rng, data):
    """gm0_setrange on USB: '*' (sent as a command AND as its data report),
    then GMC_RANGE in one report and range+128 in the next."""
    m = real.HirstGM08()
    m.open()
    try:
        before = len(fake.meter.sent)
        m.set_range(rng)
        assert fake.meter.sent[before:] == [0x2A, 0x2A, 12, data]
        _raw, rbyte, _u = m.read_reading()
        assert (rbyte & 3, bool(rbyte & 4)) == ((rng, False) if rng < 4 else (1, True))
    finally:
        m.close()


@pytest.mark.parametrize("rng", [-1, 5, 7, 128])
def test_a_range_out_of_bounds_is_refused_before_anything_is_sent(fake, rng):
    m = real.HirstGM08()
    m.open()
    try:
        before = list(fake.meter.sent)
        with pytest.raises(real.Gm08Error):
            m.set_range(rng)
        assert fake.meter.sent == before
    finally:
        m.close()


@pytest.mark.parametrize("cmd", sorted(FORBIDDEN - {12}))
def test_no_other_setter_can_go_out_as_a_setting(fake, cmd):
    m = real.HirstGM08()
    m.open()
    try:
        before = list(fake.meter.sent)
        with pytest.raises(real.Gm08Error, match="only sets the range"):
            m._send_setting(cmd, 128)
        with pytest.raises(real.Gm08Error, match="only sets the range"):
            m._send_setting(12, 0x85)              # range 5: not a range
        assert fake.meter.sent == before
    finally:
        m.close()


def test_a_different_gadget_with_the_same_ids_is_not_taken_for_a_meter(fake):
    fake.product = "Some PIC demo board"
    m = real.HirstGM08()
    with pytest.raises(real.Gm08Error, match="not a GM08"):
        m.open()
    assert fake.meter.sent == []                     # not one report sent to it
    assert hwlock.held() == []


def test_no_meter_plugged_in(fake):
    fake.present = False
    with pytest.raises(real.Gm08Error, match="no GM08 found"):
        real.HirstGM08().open()
    assert hwlock.held() == []


def test_a_silent_meter_times_out_instead_of_hanging(fake):
    m = real.HirstGM08(timeout_ms=10)
    m.open()
    try:
        fake.meter.silent = True
        with pytest.raises(real.Gm08Error, match="did not answer"):
            m.read_reading()
    finally:
        m.close()


def test_queries_on_a_closed_meter_fail_cleanly(fake):
    m = real.HirstGM08()
    with pytest.raises(real.Gm08Error, match="not open"):
        m.read_reading()
    m.close()
    m.close()                                         # harmless twice


def test_list_products_opens_query_only(fake):
    rows = real.list_products()
    assert rows == [(r"\\?\hid#vid_04d8&pid_0002#fake", PRODUCT)]
    assert [acc for _p, acc in fake.win.opened] == [0]   # access 0: no reports possible
    assert fake.meter.sent == []


def test_hid_address_round_trip():
    assert real.hid_address() == "HID::04D8:0002"
    assert real.parse_hid_address("HID::04D8:0002") == (0x04D8, 0x0002)
    assert real.parse_hid_address("04d8:0002") == (0x04D8, 0x0002)
    with pytest.raises(ValueError):
        real.parse_hid_address("COM3")


def test_probe_lists_the_meter_and_marks_strangers(fake):
    from gm08.probe import probe
    out = probe()
    assert out["devices"] == [{"address": "HID::04D8:0002",
                               "identity": "Hirst GM08 gaussmeter",
                               "detail": f"USB HID, product '{PRODUCT}'"}]
    fake.product = "Some PIC demo board"
    d = probe()["devices"][0]
    assert d["other"] is True
    fake.present = False
    out = probe()
    assert out["devices"] == [] and "plugged in" in out["note"]


def test_probe_reports_a_held_meter(fake):
    held = hwlock.claim("HID::04D8:0002", "gm08")
    try:
        from gm08.probe import HELD, probe
        assert HELD in probe()["devices"][0]["detail"]
    finally:
        held.release()
