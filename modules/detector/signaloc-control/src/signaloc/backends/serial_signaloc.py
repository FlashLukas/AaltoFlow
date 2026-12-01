"""The real Hinds Instruments Signaloc 2100, over its serial port (pyserial).

This is the ONLY file that imports `serial`, and it does so LAZILY (inside
open()), so the package imports and the simulator runs on a PC without it.
Install on the lab PC with  `uv sync --extra gui --extra real`.

SOURCE. There is no manual here. Everything below comes from the lab's old
Python driver (HINDSLOCKINcontrol.py), which worked well enough to measure
with: 115200 baud, 2 s timeout, single ASCII characters as commands, replies
ending in CR. Anything that driver did not demonstrate is marked `# VERIFY`.

The conversation, byte for byte:

    "<"            once on connect: poll mode (answer only when asked)
    "?"            -> ">f,x,y,dc\\r"   ("!f,x,y,dc\\r" while OVERLOADED)
    "I".."N"       AC gain 0..15 dB             (no reply expected)  # VERIFY
    "U".."Z","O","P"  time constant 2..516 ms   (no reply expected)  # VERIFY
    "k" / "l"      reference 1f / 2f            (no reply expected)  # VERIFY
    "m"            calibrate, ~0.5 s            (no reply expected)  # VERIFY
    "T"            -> "<px,py\\r"      phase registers
    "o"            -> "<pxcal,pycal\\r" calibration registers
    "R" b1 b2      shift the phase by (b1 << 8 | b2) steps of 360/4096 deg

Robustness the old driver did not have (a stray or half reply used to raise
inside its GUI's worker and stop the readings):

  * every query starts by emptying the input buffer, so a reply left over
    from an earlier, timed-out exchange cannot be read as this one's answer;
  * a reply is parsed strictly (marker + exactly the expected number of
    integers); anything else raises ValueError, after the line has been
    drained once more -- the next query then starts in step ("resync");
  * a reply that does not end in CR within the timeout raises TimeoutError.
The brain catches all of these, shows `hw_error` and keeps polling.
"""

from __future__ import annotations

import re
import time

from .. import hwlock, tables

# The name this module registers its claim under -- the holder another service
# is told about when it tries to open the same COM port.
MODULE_KEY = "signaloc"

_INT = re.compile(r"^[+-]?\d+$")


# ---- pure parsing (unit-tested against the old driver's formats) ----------------------

def _ints(csv: str, n: int, what: str) -> list[int]:
    parts = [p.strip() for p in csv.split(",")]
    if len(parts) != n or not all(_INT.match(p) for p in parts):
        raise ValueError(f"Signaloc: bad {what} reply {csv!r} (expected {n} integers)")
    return [int(p) for p in parts]


def parse_values(text: str) -> dict:
    """'>f,x,y,dc' (or '!f,x,y,dc' while overloaded) -> physical values.

    The LAST marker in the text counts: if the line starts with left-over
    bytes from an earlier reply, they are skipped. The old driver checked
    "!" first and then let a ">" anywhere override it; with one marker per
    reply that is the same thing.  # VERIFY that '!' really replaces '>'
    (and is not, say, sent in addition to it)."""
    s = text.replace("\r", "").replace("\n", "")
    i = max(s.rfind(">"), s.rfind("!"))
    if i < 0:
        raise ValueError(f"Signaloc: no '>' or '!' in reply {text!r}")
    f, x, y, dc = _ints(s[i + 1:], 4, "'?'")
    return {"freq_Hz": tables.freq_from_count(f),       # 0 -> NaN: no reference
            "x": tables.xy_from_count(x),
            "y": tables.xy_from_count(y),
            "dc": tables.dc_from_count(dc),
            "overload": s[i] == "!"}


def parse_pair(text: str, what: str) -> tuple[int, int]:
    """'<a,b' -> (a, b), the reply to 'T' and to 'o'."""
    s = text.replace("\r", "").replace("\n", "")
    i = s.rfind("<")
    if i < 0:
        raise ValueError(f"Signaloc: no '<' in {what} reply {text!r}")
    a, b = _ints(s[i + 1:], 2, what)
    return a, b


class SerialSignaloc:
    """Drives a physical Signaloc 2100. Implements SignalocBackend."""

    simulated = False

    def __init__(self, port: str = "COM1", baud: int = 115200, timeout_s: float = 2.0,
                 command_delay_s: float = 0.1, serial_factory=None, sleep=time.sleep):
        """`serial_factory(port, baud, timeout)` builds the port; tests pass a
        FAKE one, normally it is None and open() imports pyserial."""
        self._port = str(port)
        self._baud = int(baud)
        self._timeout = float(timeout_s)
        self._delay = float(command_delay_s)
        self._factory = serial_factory
        self._sleep = sleep
        self._ser = None
        # The claim on the COM port (hwlock). One Signaloc = one COM port, so
        # the port IS the instrument's physical address. Two Signalocs in the
        # lab = two services, each on its own port (suite instances).
        self._lock = None

    # ---- lifecycle ---------------------------------------------------------------------

    def open(self) -> None:
        """Claim the COM port, open it, switch to poll mode, prove the link
        with one reading. Any failure after the claim closes the port and
        releases the claim, so a failed start never leaves it "busy"."""
        # Claim BEFORE opening: HardwareBusy (naming the holder) propagates and
        # not a byte has gone to the box.
        self._lock = hwlock.claim(self._port, MODULE_KEY)
        try:
            self._open_claimed()
        except BaseException:
            self.close()
            raise

    def _open_claimed(self) -> None:
        factory = self._factory
        if factory is None:
            try:
                import serial                       # lazy: only the real backend needs it
            except ImportError as exc:
                raise RuntimeError(
                    "pyserial is not installed. In signaloc-control run: "
                    "uv sync --extra gui --extra real") from exc

            def factory(port, baud, timeout):
                return serial.Serial(port=port, baudrate=baud, bytesize=8, parity="N",
                                     stopbits=1, timeout=timeout)   # VERIFY 8N1
        try:
            self._ser = factory(self._port, self._baud, self._timeout)
        except Exception as exc:
            raise RuntimeError(f"could not open {self._port}: {exc}") from exc
        # Poll mode: from now on the instrument answers only when asked. This
        # changes no measurement setting. NOT "m": the old program calibrated
        # on every connect; here calibrate is an explicit action.
        self._write(tables.CMD_POLL_MODE.encode("ascii"))
        self._sleep(self._delay)
        self._drain()                                 # anything it streamed before "<"
        # Prove the link with a reading. Three tries: a line still in flight
        # from before "<" may spoil the first one (each failure resyncs).
        for attempt in range(3):
            try:
                self.read_values()
                break
            except (ValueError, TimeoutError):
                if attempt == 2:
                    raise

    def close(self) -> None:
        s, self._ser = self._ser, None
        if s is not None:
            try:
                s.close()
            except Exception:
                pass
        # release the COM-port claim last, once the port really is closed
        lk, self._lock = self._lock, None
        if lk is not None:
            lk.release()

    def idn(self) -> str:
        return f"Hinds Signaloc 2100 on {self._port}"   # no identification query known

    # ---- low level -------------------------------------------------------------------------

    def _write(self, data: bytes) -> None:
        if self._ser is None:
            raise RuntimeError("Signaloc: port not open")
        self._ser.write(data)

    def _drain(self) -> None:
        """Throw away whatever is waiting on the line (stale or stray bytes)."""
        try:
            self._ser.reset_input_buffer()
        except Exception:
            pass

    def _query(self, cmd: str) -> str:
        """Send one character, read up to the CR. Empties the input first."""
        self._drain()
        self._write(cmd.encode("ascii"))
        raw = self._ser.read_until(b"\r")
        if not raw or not raw.endswith(b"\r"):
            self._drain()
            raise TimeoutError(f"Signaloc: no complete reply to {cmd!r} "
                               f"within {self._timeout:g} s (got {raw!r})")
        try:
            return raw.decode("ascii")
        except UnicodeDecodeError as exc:
            self._drain()
            raise ValueError(f"Signaloc: non-ASCII reply to {cmd!r}: {raw!r}") from exc

    def _command(self, cmd: str) -> None:
        """A setting: one character, no reply expected, then the old driver's
        pause.  # VERIFY that the unit sends nothing back (a reply would be
        drained by the next query anyway)."""
        self._drain()
        self._write(cmd.encode("ascii"))
        self._sleep(self._delay)

    # ---- the backend interface ---------------------------------------------------------

    def read_values(self) -> dict:
        reply = self._query(tables.CMD_READ)
        try:
            return parse_values(reply)
        except ValueError:
            self._drain()                              # resync for the next query
            raise

    def set_gain(self, i: int) -> None:
        self._command(tables.GAIN_CMDS[int(i)])

    def set_time_constant(self, i: int) -> None:
        self._command(tables.TC_CMDS[int(i)])

    def set_reference(self, i: int) -> None:
        self._command(tables.REF_CMDS[int(i)])

    def calibrate(self) -> None:
        # Returns at once; the BRAIN waits hardware.calibrate_s without
        # querying (a query meanwhile would probably go unanswered).  # VERIFY
        self._drain()
        self._write(tables.CMD_CALIBRATE.encode("ascii"))

    def read_phase(self) -> float:
        try:
            px, _py = parse_pair(self._query(tables.CMD_PHASE), "'T'")
            pxcal, _pycal = parse_pair(self._query(tables.CMD_PHASE_CAL), "'o'")
        except ValueError:
            self._drain()
            raise
        return tables.phase_angle_deg(px, pxcal)

    def shift_phase(self, steps: int) -> None:
        self._drain()
        self._write(tables.shift_bytes(steps))
        self._sleep(self._delay)
