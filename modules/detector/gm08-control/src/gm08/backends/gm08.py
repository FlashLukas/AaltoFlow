"""The real Hirst Magnetic Instruments GM08 gaussmeter, over USB HID.

THIS IS THE ONLY FILE THAT TALKS TO THE INSTRUMENT.

How the GM08 is connected: its USB port is a Microchip PIC16C745 running
Microchip's HID firmware, so Windows sees a HID device (VID 0x04D8, PID
0x0002, product "Pic16C745/765 USB Support Firmware, Ver. 2.00"), NOT a COM
port. No driver is installed: Windows' own HID driver serves it, and we talk
to it through Windows' own DLLs (hid.dll, setupapi.dll, kernel32.dll) with
ctypes -- no vendor library, no extra Python package. Those DLLs are loaded
lazily inside open(), so the package imports on any PC.

The protocol (the GPL driver for Hirst meters, sourceforge.net/projects/gm05,
lib/NTUSB.c and lib/gm0.c): every report is 9 bytes, [0x00 = report id,
command, 0 x 7]. The meter answers each OUTPUT report with one INPUT report;
the answer is byte [1]. A value is asked for with its command, then a 0x00
report; the first answer is the low byte, the second the high byte. Before a
group of commands the driver sends '*' (0x2A) twice ("attention").

    0x2A  attention                 0x31  reading (signed 16-bit count)
    0x30  range byte                0x2F  units byte
    0x2E  mode byte                 0x29  probe code
    0x2B  firmware

READ ONLY, EXCEPT THE RANGE (Lukas, 2026-12-03: first read-only; then "add
range setting"). The ONE command that changes the meter is set range (12),
sent the way the driver's gm0_setrange does it on USB: attention, a report
with 12, then a SEPARATE report whose byte is the range + 128 (128..131 =
range 0..3, 132 = auto, gm0.h's GM_RANGE_AUTO = 4). Nothing else that changes
the meter is ever sent -- not units (19), mode (20), language (21), reset peak
(22), null (23), auto-zero (24), simulated keys (14; 'O' switches the meter
OFF), sample interval (40), filter (45), data registers (8, 9), clock (26-36),
address / lock (2, 3, 15, 18), register pointer (38), save setup (39) and
above all EEPROM write (7: the driver warns it can destroy the meter). The
driver's own connect sequence writes the sample interval and a test pattern;
this module skips it. `_SENDABLE` below is the whole list of query bytes;
`_SETTERS` the whole list of (setter, data) pairs. _xfer and _send_setting
refuse anything else before it reaches USB.

Verified on the MO spectrometer PC, 2026-12-03 (PowerShell, same calls): the
device opens read/write, '*' answers, reading 10, range 1, units 0, mode 0,
probe 'T'; set range 0..3 and auto (2026-12-03, see set_range). Everything
else carries # VERIFY.
"""

from __future__ import annotations

import sys

from .. import hwlock

VID = 0x04D8
PID = 0x0002
REPORT_LEN = 9

CMD_ATTENTION = 0x2A
CMD_READING = 0x31
CMD_RANGE = 0x30
CMD_UNITS = 0x2F
CMD_MODE = 0x2E
CMD_PROBE = 0x29
CMD_FIRMWARE = 0x2B
CMD_DATA = 0x00          # the "second half" report that returns the high byte

#: The ONLY command bytes this module sends. Every one of them is a query.
_SENDABLE = frozenset({CMD_ATTENTION, CMD_READING, CMD_RANGE, CMD_UNITS,
                       CMD_MODE, CMD_PROBE, CMD_FIRMWARE, CMD_DATA})

CMD_SET_RANGE = 12       # GMC_RANGE: the only setter this module sends
RANGE_AUTO = 4           # gm0.h GM_RANGE_AUTO; read back as bit 2 of the range byte

#: The ONLY settings this module sends: setter command -> the data bytes it
#: may carry. Set range: 0..3 and auto, each + 128 as gm0_setrange sends them.
_SETTERS = {CMD_SET_RANGE: frozenset(r + 128 for r in (0, 1, 2, 3, RANGE_AUTO))}


class Gm08Error(RuntimeError):
    pass


def hid_address(vid: int = VID, pid: int = PID) -> str:
    """The hwlock key of a GM08: the HID ids (the meter reports no serial
    number, so two GM08s on one PC could not be told apart -- one is enough)."""
    return f"HID::{vid:04X}:{pid:04X}"


def parse_hid_address(address: str) -> tuple[int, int]:
    """'HID::04D8:0002' (what probe.py lists, run_service --device takes)
    -> (0x04D8, 0x0002). Also accepts '04D8:0002'."""
    text = str(address).strip()
    if text.upper().startswith("HID::"):
        text = text[5:]
    try:
        vid, pid = text.split(":")
        return int(vid, 16), int(pid, 16)
    except ValueError:
        raise ValueError(f"not a HID address: {address!r} (expected HID::04D8:0002)") from None


# ---- Windows HID through ctypes -------------------------------------------------

class _Win:
    """The few Windows calls we need, loaded on first use (Windows only)."""

    def __init__(self):
        if sys.platform != "win32":
            raise Gm08Error("the GM08 backend uses Windows' HID driver; "
                            "this PC is not Windows")
        import ctypes
        from ctypes import wintypes
        self.ct, self.wt = ctypes, wintypes

        class GUID(ctypes.Structure):
            _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                        ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]

        class IFDATA(ctypes.Structure):          # SP_DEVICE_INTERFACE_DATA
            _fields_ = [("cbSize", wintypes.DWORD), ("InterfaceClassGuid", GUID),
                        ("Flags", wintypes.DWORD), ("Reserved", ctypes.c_void_p)]

        class OVERLAPPED(ctypes.Structure):
            _fields_ = [("Internal", ctypes.c_void_p), ("InternalHigh", ctypes.c_void_p),
                        ("Offset", wintypes.DWORD), ("OffsetHigh", wintypes.DWORD),
                        ("hEvent", wintypes.HANDLE)]

        class ATTR(ctypes.Structure):            # HIDD_ATTRIBUTES
            _fields_ = [("Size", wintypes.ULONG), ("VendorID", wintypes.USHORT),
                        ("ProductID", wintypes.USHORT), ("VersionNumber", wintypes.USHORT)]

        self.GUID, self.IFDATA, self.OVERLAPPED, self.ATTR = GUID, IFDATA, OVERLAPPED, ATTR
        self.hid = ctypes.WinDLL("hid")
        self.setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        H, B, D = wintypes.HANDLE, wintypes.BOOL, wintypes.DWORD
        vp = ctypes.c_void_p
        self.setupapi.SetupDiGetClassDevsW.restype = vp
        self.setupapi.SetupDiGetClassDevsW.argtypes = [vp, vp, vp, D]
        self.setupapi.SetupDiEnumDeviceInterfaces.restype = B
        self.setupapi.SetupDiEnumDeviceInterfaces.argtypes = [vp, vp, vp, D, vp]
        self.setupapi.SetupDiGetDeviceInterfaceDetailW.restype = B
        self.setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [vp, vp, vp, D, vp, vp]
        self.setupapi.SetupDiDestroyDeviceInfoList.argtypes = [vp]
        self.k32.CreateFileW.restype = H
        self.k32.CreateFileW.argtypes = [wintypes.LPCWSTR, D, D, vp, D, D, H]
        self.k32.CloseHandle.argtypes = [H]
        self.k32.CreateEventW.restype = H
        self.k32.CreateEventW.argtypes = [vp, B, B, wintypes.LPCWSTR]
        self.k32.ResetEvent.argtypes = [H]
        self.k32.ReadFile.restype = B
        self.k32.ReadFile.argtypes = [H, vp, D, vp, vp]
        self.k32.WriteFile.restype = B
        self.k32.WriteFile.argtypes = [H, vp, D, vp, vp]
        self.k32.WaitForSingleObject.restype = D
        self.k32.WaitForSingleObject.argtypes = [H, D]
        self.k32.GetOverlappedResult.restype = B
        self.k32.GetOverlappedResult.argtypes = [H, vp, vp, B]
        self.k32.CancelIo.argtypes = [H]
        self.hid.HidD_GetHidGuid.argtypes = [vp]
        self.hid.HidD_GetAttributes.argtypes = [H, vp]
        self.hid.HidD_GetAttributes.restype = B
        self.hid.HidD_GetProductString.argtypes = [H, vp, wintypes.ULONG]
        self.hid.HidD_GetProductString.restype = B
        self.hid.HidD_FlushQueue.argtypes = [H]
        self.hid.HidD_FlushQueue.restype = B
        self.INVALID = ctypes.c_void_p(-1).value

    def paths(self, vid: int, pid: int) -> list[str]:
        """Device paths of every present HID interface with these ids. Lists
        only: nothing is opened."""
        ct = self.ct
        guid = self.GUID()
        self.hid.HidD_GetHidGuid(ct.byref(guid))
        DIGCF_PRESENT, DIGCF_DEVICEINTERFACE = 0x02, 0x10
        devs = self.setupapi.SetupDiGetClassDevsW(ct.byref(guid), None, None,
                                                  DIGCF_PRESENT | DIGCF_DEVICEINTERFACE)
        if not devs or devs == self.INVALID:
            return []
        want = f"vid_{vid:04x}&pid_{pid:04x}"
        out = []
        try:
            i = 0
            while True:
                ifd = self.IFDATA()
                ifd.cbSize = ct.sizeof(self.IFDATA)
                if not self.setupapi.SetupDiEnumDeviceInterfaces(devs, None, ct.byref(guid),
                                                                 i, ct.byref(ifd)):
                    break
                i += 1
                need = self.wt.DWORD(0)
                self.setupapi.SetupDiGetDeviceInterfaceDetailW(devs, ct.byref(ifd), None, 0,
                                                               ct.byref(need), None)
                buf = ct.create_string_buffer(max(int(need.value), 8) + 4)
                # SP_DEVICE_INTERFACE_DETAIL_DATA_W.cbSize: 8 on 64-bit, 6 on 32-bit
                ct.c_uint32.from_buffer(buf).value = 8 if ct.sizeof(ct.c_void_p) == 8 else 6
                if not self.setupapi.SetupDiGetDeviceInterfaceDetailW(
                        devs, ct.byref(ifd), buf, need, None, None):
                    continue
                path = ct.wstring_at(ct.addressof(buf) + 4)
                if want in path.lower():
                    out.append(path)
        finally:
            self.setupapi.SetupDiDestroyDeviceInfoList(devs)
        return out


def list_gm08(vid: int = VID, pid: int = PID) -> list[str]:
    """Device paths of the GM08s present (enumeration only; for probe.py)."""
    return _Win().paths(vid, pid)


def list_products(vid: int = VID, pid: int = PID) -> list[tuple[str, str]]:
    """(device path, USB product string) of every HID device with these ids.

    For probe.py. The device is opened with access 0 ("query only"): Windows
    then allows reading its descriptor strings but NO report can be sent, so
    this cannot reach the meter's firmware at all -- and it works even while
    the gm08 service holds the meter open."""
    w = _Win()
    out = []
    for path in w.paths(vid, pid):
        product = ""
        h = w.k32.CreateFileW(path, 0, 0x01 | 0x02, None, 3, 0, None)
        if h and h != w.INVALID:
            try:
                buf = w.ct.create_unicode_buffer(128)
                if w.hid.HidD_GetProductString(h, buf, w.ct.sizeof(buf)):
                    product = buf.value
            finally:
                w.k32.CloseHandle(h)
        out.append((path, product))
    return out


class HirstGM08:
    """One GM08 on USB. All I/O is one write + one read per command."""

    def __init__(self, vid: int = VID, pid: int = PID, timeout_ms: int = 1000,
                 product_match: str = "Pic16C745"):
        self.vid, self.pid = int(vid), int(pid)
        self.timeout_ms = int(timeout_ms)
        self.product_match = str(product_match)
        self._w: _Win | None = None
        self._h = None
        self._event = None
        self._lock = None            # hwlock claim, open() .. close()
        self._product = ""
        self._firmware = ""

    # ---- lifecycle -----------------------------------------------------------
    def open(self) -> None:
        # Claim the device BEFORE a byte reaches it (one instrument, one
        # service). HardwareBusy propagates: it is someone else's.
        if self._lock is None:
            self._lock = hwlock.claim(hid_address(self.vid, self.pid), "gm08")
        try:
            self._open_claimed()
        except BaseException:
            self.close()            # a failed open must not keep the claim
            raise

    def _open_claimed(self) -> None:
        w = self._w = _Win()
        paths = w.paths(self.vid, self.pid)
        if not paths:
            raise Gm08Error(f"no GM08 found (USB HID {self.vid:04X}:{self.pid:04X}): "
                            "is it plugged in and switched on?")
        GENERIC_RW = 0x80000000 | 0x40000000
        SHARE_RW = 0x01 | 0x02
        OPEN_EXISTING, FILE_FLAG_OVERLAPPED = 3, 0x40000000
        h = w.k32.CreateFileW(paths[0], GENERIC_RW, SHARE_RW, None, OPEN_EXISTING,
                              FILE_FLAG_OVERLAPPED, None)
        if not h or h == w.INVALID:
            raise Gm08Error(f"cannot open the GM08 (Windows error {w.ct.get_last_error()})")
        self._h = h
        self._event = w.k32.CreateEventW(None, True, False, None)
        buf = w.ct.create_unicode_buffer(128)
        if w.hid.HidD_GetProductString(h, buf, w.ct.sizeof(buf)):
            self._product = buf.value
        # 04D8:0002 is Microchip's generic HID id: check the product string so
        # another gadget with the same firmware ids is not mistaken for a meter
        if self.product_match and self.product_match.lower() not in self._product.lower():
            raise Gm08Error(f"the HID device {self.vid:04X}:{self.pid:04X} says it is "
                            f"{self._product!r}, not a GM08 ({self.product_match!r})")
        # Is anyone there? '*' must be answered (it changes nothing).
        self._attention()
        try:
            lo, hi = self._query2(CMD_FIRMWARE)      # VERIFY: what 43 returns
            self._firmware = f"0x{hi:02X}{lo:02X}"
        except Gm08Error:
            self._firmware = ""

    def close(self) -> None:
        w = self._w
        try:
            if w is not None:
                if self._h:
                    w.k32.CloseHandle(self._h)
                if self._event:
                    w.k32.CloseHandle(self._event)
        finally:
            self._h = None
            self._event = None
            lock, self._lock = self._lock, None
            if lock is not None:
                lock.release()

    def idn(self) -> str:
        s = f"Hirst GM08 (USB HID {self.vid:04X}:{self.pid:04X})"
        if self._firmware:
            s += f", firmware code {self._firmware}"
        return s

    # ---- queries -------------------------------------------------------------
    def read_probe(self) -> int:
        self._attention()
        lo, hi = self._query2(CMD_PROBE)
        return lo + 256 * hi

    def read_mode(self) -> int:
        self._attention()
        return self._query2(CMD_MODE)[0]

    def read_reading(self) -> tuple[int, int, int]:
        """(signed count, range byte, units byte). One attention, then three
        queries -- the driver's polling order. # VERIFY that one attention
        per group is enough (the PowerShell test sent it before each)."""
        self._attention()
        lo, hi = self._query2(CMD_READING)
        raw = int.from_bytes(bytes((lo, hi)), "little", signed=True)
        rng = self._query2(CMD_RANGE)[0] & 0x07
        units = self._query2(CMD_UNITS)[0] & 0x03
        return raw, rng, units

    # ---- the one setting ---------------------------------------------------------
    def set_range(self, rng: int) -> None:
        """Range 0..3 (0 = coarsest) or RANGE_AUTO (4). The answer the meter
        gives is not checked here: the next reading brings the range byte,
        which is the real confirmation.

        Verified on the MO PC, 2026-12-03: 0..3 switch and read back; auto
        sets bit 2 of the range byte, the meter starts on range 0 and steps
        to the finest range that fits within ~3 s; leaving auto shows in the
        read-back after up to ~0.5 s."""
        r = int(rng)
        if r not in (0, 1, 2, 3, RANGE_AUTO):
            raise Gm08Error(f"range {rng!r}: 0..3 or {RANGE_AUTO} (auto)")
        self._attention()
        self._send_setting(CMD_SET_RANGE, r + 128)

    def _send_setting(self, cmd: int, data: int) -> None:
        """A setter and its data, as two reports (gm0_gmcmd -> AMpacket ->
        WritepacketToDevice): only pairs listed in _SETTERS go out."""
        if data not in _SETTERS.get(cmd, ()):
            raise Gm08Error(f"setting 0x{cmd:02X} with data 0x{data:02X} is not allowed; "
                            "this module only sets the range")
        self._raw(cmd)
        self._raw(data)

    # ---- low level -------------------------------------------------------------
    def _attention(self) -> None:
        self._xfer(CMD_ATTENTION)
        self._xfer(CMD_ATTENTION)

    def _query2(self, cmd: int) -> tuple[int, int]:
        """A value: its command (answer = low byte), then 0x00 (answer = high
        byte / status)."""
        return self._xfer(cmd), self._xfer(CMD_DATA)

    def _xfer(self, cmd: int) -> int:
        """Send one QUERY report, read the answer, return its byte [1]."""
        if cmd not in _SENDABLE:
            # the read-only promise, enforced where the bytes leave (the range
            # setter goes through _send_setting, with its own allow-list)
            raise Gm08Error(f"command 0x{cmd:02X} is not a query; this module never sends it")
        return self._raw(cmd)

    def _raw(self, byte: int) -> int:
        """One report out, one answer in. Only _xfer and _send_setting call
        this, each after checking the byte against its allow-list."""
        w = self._w
        if w is None or not self._h:
            raise Gm08Error("the GM08 is not open")
        ct = w.ct
        # a late answer to an earlier, timed-out command must not be taken
        # for this one's
        w.hid.HidD_FlushQueue(self._h)
        out = (ct.c_ubyte * REPORT_LEN)()
        out[1] = byte
        self._io(w.k32.WriteFile, out, "write")
        inp = (ct.c_ubyte * REPORT_LEN)()
        self._io(w.k32.ReadFile, inp, "read")
        return int(inp[1])

    def _io(self, fn, buf, what: str) -> None:
        """One overlapped WriteFile / ReadFile with a timeout, so an unplugged
        or silent meter gives an error instead of a hung thread."""
        w = self._w
        ct = w.ct
        ov = w.OVERLAPPED()
        ov.hEvent = self._event
        w.k32.ResetEvent(self._event)
        if not fn(self._h, buf, REPORT_LEN, None, ct.byref(ov)):
            err = ct.get_last_error()
            if err != 997:                                  # ERROR_IO_PENDING
                raise Gm08Error(f"HID {what} failed (Windows error {err})")
            if w.k32.WaitForSingleObject(self._event, self.timeout_ms) != 0:
                w.k32.CancelIo(self._h)
                n = w.wt.DWORD(0)
                w.k32.GetOverlappedResult(self._h, ct.byref(ov), ct.byref(n), True)
                raise Gm08Error(f"the GM08 did not answer ({what} timed out after "
                                f"{self.timeout_ms} ms)")
        n = w.wt.DWORD(0)
        if not w.k32.GetOverlappedResult(self._h, ct.byref(ov), ct.byref(n), False):
            raise Gm08Error(f"HID {what} failed (Windows error {ct.get_last_error()})")


