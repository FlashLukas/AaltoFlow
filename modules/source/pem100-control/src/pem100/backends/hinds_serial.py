"""The real Hinds Instruments PEM-100 controller, over RS-232.

This is the ONLY file that touches the serial port, and it imports pyserial
inside `open()`, so the package (and every test) works on a PC without it.
Install on the lab PC with  `uv sync --extra gui --extra real`.

Source of the protocol: the old lab driver HINDSPEM100control.py (credited
there to github.com/laserlab), which ran the two lab PEMs for years. What it
tells us:

  * serial: 2400 baud, 8 data bits, no parity, 1 stop bit, NO handshake, no
    null-modem cable. These are fixed in the controller (not settable).
  * every command ends in CR ("\\r"); every reply ends in "\\n\\r*" (the "*"
    is the controller's prompt).
  * W:nnnnnn  set the wavelength in 0.1 nm, SIX digits, zero-padded, no
    decimal point (632.8 nm -> "W:006328"); the old driver allowed
    0 <= nm < 20000.
    W         read it back. The value is the second-last "\\n\\r"-separated
              field of the reply; int / 10 = nm.
  * R:nnnn    set the retardation in THOUSANDTHS of a wave, four digits,
              zero-padded (250 = quarter wave, 1000 = one wave; 0..1000).
    R         read it back (same reply layout as W; the value is in 0.001 wave).
  * I:0 / I:1 normal / inhibited (modulation off).

What the old driver did NOT do, and this file does: refuse a value it cannot
encode (instead of print()ing and carrying on), time out with an error instead
of returning half a reply, and parse a reply defensively (a garbled field is
an error with the raw bytes in the message, not an IndexError).

RUN ON THE INSTRUMENTS (the MO PC's two PEM-100s, 2026-12-02):
  * W, R, W:nnnnnn and R:nnnn work as above; a set is confirmed by reading it
    back (the reply to a SET is only the prompt).
  * "I" (no argument) is NOT a query: the inhibit state cannot be read back
    (open() learns that; the brain then shows the state it commanded).
  * the FIRST command after the port opens can be answered "?" (stray
    characters in the controller's line): open() sends an empty line first,
    and _query retries a "?" once.
  * a retardation the head cannot reach at the current wavelength is SILENTLY
    NOT APPLIED -- no "?"; the controller keeps its old value. The maximum
    falls with the wavelength: at 1400 nm 0.383 waves held, 0.5 and 1.0 not;
    at 800 nm 0.3 and 0.4 fine. The brain's read-back turns that into a fault.
What is still marked `# VERIFY` below was not exercised.
"""

from __future__ import annotations

import time

from .. import hwlock

#: The name written into the lock file, so a second service pointed at the
#: same COM port is told WHO holds it.
MODULE = "pem100"

#: The controller's reply terminator: newline, carriage return, prompt.
TERMINATOR = b"\n\r*"

BAUD = 2400

#: What the six-digit W field and the old driver allow (nm). The configured
#: limits (config.Limits) are checked first, in the brain; this is the
#: backend's own guard against a value it cannot ENCODE.
WAVELENGTH_MAX_NM = 20000.0
#: R:nnnn, thousandths of a wave
RETARDATION_MAX_MILLI = 1000


# ---- pure encoders / parsers (unit-tested byte for byte) ----------------------

def wavelength_command(nm: float) -> bytes:
    """632.8 -> b"W:006328\\r". Rounds to the controller's 0.1 nm step.
    Raises ValueError for anything the field cannot hold."""
    nm = float(nm)
    if not (0.0 <= nm < WAVELENGTH_MAX_NM):           # also catches NaN
        raise ValueError(f"wavelength {nm!r} nm is outside 0 .. <{WAVELENGTH_MAX_NM:g} nm "
                         f"(what the PEM-100's W field takes)")
    tenths = int(round(nm * 10))
    return f"W:{tenths:06d}\r".encode("ascii")


def retardation_command(waves: float) -> bytes:
    """0.383 -> b"R:0383\\r" (thousandths of a wave). Raises ValueError
    outside 0 .. 1 wave."""
    waves = float(waves)
    milli = round(waves * 1000) if waves == waves else -1   # NaN -> refused below
    if not (0 <= milli <= RETARDATION_MAX_MILLI):
        raise ValueError(f"retardation {waves!r} waves is outside 0 .. 1 wave "
                         f"(the PEM-100's R:0000 .. R:1000)")
    return f"R:{int(milli):04d}\r".encode("ascii")


def inhibit_command(inhibited: bool) -> bytes:
    """True -> b"I:1\\r" (modulation off), False -> b"I:0\\r"."""
    return b"I:1\r" if inhibited else b"I:0\r"


def reply_value(raw: bytes, command: bytes) -> int:
    """The integer a read command answered with.

    The old driver: `int(reply.decode().split("\\n\\r")[-2])`. A complete
    reply ends in TERMINATOR, so splitting on "\\n\\r" leaves "*" as the last
    field and the value as the second-last. Here every way that can go wrong
    is an error that SAYS so (with the raw bytes), never an IndexError."""
    if not raw.endswith(TERMINATOR):
        raise TimeoutError(f"PEM-100: no complete reply to {command!r} "
                           f"(got {raw!r}; is the controller on and the cable in?)")
    text = raw.decode("ascii", errors="replace")
    fields = text.split("\n\r")
    if len(fields) < 2:
        raise RuntimeError(f"PEM-100: cannot read the reply to {command!r}: {raw!r}")
    field = fields[-2].strip()
    # VERIFY: the old driver shows the value as the bare second-last field. A
    # firmware that echoes "W:006328" in that field is accepted too (the part
    # after the colon), so an echo cannot be mistaken for a garbled reply.
    if ":" in field:
        field = field.rsplit(":", 1)[1].strip()
    try:
        return int(field)
    except ValueError:
        raise RuntimeError(f"PEM-100: expected a number in the reply to {command!r}, "
                           f"got {field!r} (raw {raw!r})") from None


def _is_unknown(raw: bytes) -> bool:
    """True for the controller's "I did not understand that" reply,
    b"\\n\\r?\\n\\r*" (seen on the MO PC's PEM-100s, 2026-12-02)."""
    if not raw.endswith(TERMINATOR):
        return False
    fields = raw.decode("ascii", errors="replace").split("\n\r")
    return len(fields) >= 2 and fields[-2].strip() == "?"


class HindsPEM100:
    """Drives a physical PEM-100 controller. Implements PEMController."""

    simulated = False

    def __init__(self, port: str = "COM1", timeout_s: float = 1.0,
                 serial_factory=None):
        """`serial_factory(port, baud, timeout)` builds the port; tests pass a
        FAKE one. Normally None, and `open()` imports pyserial."""
        self.port = str(port)
        self.timeout_s = float(timeout_s)
        self._factory = serial_factory
        self._ser = None
        self._lock = None                     # hwlock claim, held while open
        # Learned at open(): can this controller report its inhibit state?
        self.inhibit_readable = False

    # ---- lifecycle -------------------------------------------------------

    def open(self) -> None:
        """Claim the COM port, open it, prove the link with one read. Nothing
        is SET (adopt-on-start). A failure after the claim closes the port and
        releases the claim, so a failed start never leaves it marked busy."""
        # ONE instrument, ONE service: the COM port IS this controller's
        # physical address. Claim it BEFORE the first byte, so a second service
        # (say the Faraday-arm instance pointed at the Kerr arm's port by
        # mistake) is refused with HardwareBusy naming the holder.
        self._lock = hwlock.claim(self.port, MODULE)
        try:
            self._open_claimed()
        except BaseException:
            self.close()
            raise

    def _open_claimed(self) -> None:
        factory = self._factory
        if factory is None:
            try:
                import serial                 # lazy: only the real backend needs it
            except ImportError as exc:
                raise RuntimeError(
                    "pyserial is not installed. In pem100-control run: "
                    "uv sync --extra gui --extra real") from exc

            def factory(port, baud, timeout):
                return serial.Serial(port=port, baudrate=baud, bytesize=8, parity="N",
                                     stopbits=1, timeout=timeout, xonxoff=False,
                                     rtscts=False, dsrdtr=False)
        try:
            self._ser = factory(self.port, BAUD, self.timeout_s)
        except Exception as exc:
            raise RuntimeError(f"could not open {self.port}: {exc}") from exc
        # Clear the controller's input line first. Found on the MO PC
        # (2026-12-02): the FIRST command after the port opened was sometimes
        # answered b"\n\r?\n\r*" -- stray characters were still in the
        # controller's line, so it read "<junk>W" as an unknown command -- and
        # the service refused to start, on both PEMs. An empty line is no
        # command (the controller just answers its prompt), so it changes
        # nothing and leaves the line clean for the first real query.
        self._clear_line()
        # prove the link with a real reading before calling ourselves connected
        self.read_wavelength_nm()
        # Can the inhibit state be read back? The old driver never asked; "I"
        # with no argument is the natural guess in this command set.  # VERIFY
        # A controller that does not know it times out once here (that costs
        # timeout_s, once) and the brain then shows the state it commanded.
        try:
            self.read_inhibit_raw()
            self.inhibit_readable = True
        except Exception:
            self.inhibit_readable = False

    def close(self) -> None:
        """Close the port WITHOUT sending anything: the PEM keeps modulating as
        it was, and the next start adopts it."""
        s, self._ser = self._ser, None
        if s is not None:
            try:
                s.close()
            except Exception:
                pass
        lk, self._lock = self._lock, None     # release last, once the port is closed
        if lk is not None:
            lk.release()

    def idn(self) -> str:
        # The old driver knows no identify command; say what we are talking to.
        return f"Hinds PEM-100 on {self.port}" if self._ser is not None else ""

    # ---- one exchange ----------------------------------------------------

    def _transact(self, command: bytes) -> bytes:
        """Write one command, read up to the prompt. A reply that does not end
        in the terminator within timeout_s is a TimeoutError (pyserial's
        read_until returns what it has when its timeout runs out)."""
        if self._ser is None:
            raise RuntimeError("PEM-100 is not open")
        # drop leftovers of an earlier, timed-out exchange, so this reply is
        # not read as that one's
        try:
            self._ser.reset_input_buffer()
        except Exception:
            pass
        self._ser.write(command)
        t0 = time.monotonic()
        raw = self._ser.read_until(TERMINATOR)
        if not raw.endswith(TERMINATOR):
            raise TimeoutError(
                f"PEM-100 on {self.port}: no reply to {command!r} within "
                f"{time.monotonic() - t0:.2f} s (got {raw!r})")
        return raw

    def _clear_line(self) -> None:
        """Send an empty line and wait for the prompt (b"\\n\\r*"), so stray
        characters in the controller's input line cannot spoil the next
        command. Best effort: a silent line is reported by the query after it."""
        try:
            self._transact(b"\r")
        except Exception:
            pass

    def _query(self, command: bytes) -> int:
        """A read command's integer. A "?" answer (the controller did not
        understand the line -- stray characters, MO PC 2026-12-02) is retried
        ONCE after clearing the line; a second "?" is a real error."""
        raw = self._transact(command)
        if _is_unknown(raw):
            self._clear_line()
            raw = self._transact(command)
        return reply_value(raw, command)

    # ---- wavelength ------------------------------------------------------
    def set_wavelength_nm(self, nm: float) -> None:
        # VERIFY what a set answers with (the old driver only waited for the
        # prompt and ignored the content); the read-back in the brain is the check
        self._transact(wavelength_command(nm))

    def read_wavelength_nm(self) -> float:
        return self._query(b"W\r") / 10.0

    # ---- retardation -----------------------------------------------------
    def set_retardation_waves(self, waves: float) -> None:
        self._transact(retardation_command(waves))   # VERIFY reply, as for W

    def read_retardation_waves(self) -> float:
        # VERIFY: the old driver returns the raw integer (thousandths of a wave)
        return self._query(b"R\r") / 1000.0

    # ---- inhibit ---------------------------------------------------------
    def set_inhibit(self, inhibited: bool) -> None:
        self._transact(inhibit_command(inhibited))   # VERIFY reply, as for W

    def read_inhibit_raw(self) -> bool:
        # VERIFY that "I\r" is a query on the PEM-100, and that 1 = inhibited
        # (the same meaning as the I:1 set)
        return self._query(b"I\r") != 0

    def read_inhibit(self) -> bool | None:
        if not self.inhibit_readable:
            return None
        return self.read_inhibit_raw()
