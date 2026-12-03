"""The real Lake Shore Model 331 temperature controller, through pyvisa.

THIS IS THE ONLY FILE THAT TALKS TO THE INSTRUMENT. pyvisa is imported lazily
inside open(), so the package imports on a PC without VISA.

Source: the Lake Shore Model 331 user's manual, chapter 6 (remote operation):
the command summary and the reading / heater status codes. Interface: both
work through the same VISA calls --
    GPIB    "GPIB0::12::INSTR"   (factory address 12, terminator CR LF)
    RS-232  "ASRL5::INSTR"       (COM5; 9600 baud, 7 data bits, ODD parity,
                                  1 stop bit, terminator CR LF -- fixed)
Install the `real` extra (pyvisa + pyvisa-py + pyserial). With NI-VISA or
Keysight IO Libraries installed pyvisa uses those; otherwise the pure-Python
pyvisa-py, which handles serial but needs a GPIB driver for GPIB.

The 331's serial interface is SLOW: the manual asks for at least 50 ms between
commands, so every write AND query here waits for `command_gap_s` after the
previous one (both interfaces, it costs little on GPIB).

Every call that has NOT been tried on a real 331 carries `# VERIFY`. The
command names come from the manual; what is unverified is mostly the exact
reply FORMAT (field counts, leading '+', how a missing reading looks) and the
loop 2 / analog output commands (ANALOG has more fields than the others).

START-UP RULE (Lukas, 2026-09-27): open() only ASKS. It sends no command that
changes the controller -- no *RST, no RANGE, no SETP -- so the module adopts
whatever the 331 is doing. Every `write()` below is reached only from a setter
the user called. tests/test_lakeshore331.py checks this with a fake instrument
that records every write.

ONE INSTRUMENT, ONE SERVICE: open() claims the VISA address with hwlock
before the first byte (GPIB0::12::INSTR and GPIB::12, or COM5 and
ASRL5::INSTR, are the same key), close() releases it.
"""

from __future__ import annotations

import time

from .. import hwlock
from .base import ZONE_COUNT, ControlSetup, Zone


class Ls331Error(RuntimeError):
    pass


def parse_float(reply: str) -> float:
    """'+004.231' -> 4.231. Raises ValueError on anything else."""
    return float(str(reply).strip())


def _fields(reply: str, n: int, cmd: str) -> list[str]:
    parts = [p.strip() for p in str(reply).strip().split(",")]
    if len(parts) < n:
        raise ValueError(f"{cmd} replied {reply!r}, expected {n} fields")
    return parts


def _input(inp: str) -> str:
    s = str(inp).strip().upper()
    if s not in ("A", "B"):
        raise ValueError(f"input must be A or B, got {inp!r}")
    return s


def _loop(loop: int) -> int:
    n = int(loop)
    if n not in (1, 2):
        raise ValueError(f"loop must be 1 or 2, got {loop!r}")
    return n


def _zone(zone: int) -> int:
    n = int(zone)
    if not 1 <= n <= ZONE_COUNT:
        raise ValueError(f"zone must be 1..{ZONE_COUNT}, got {zone!r}")
    return n


class LakeShore331:
    def __init__(self, resource: str = "GPIB0::12::INSTR", baud_rate: int = 9600,
                 timeout_ms: int = 2000, command_gap_s: float = 0.05,
                 expected_model: str = "MODEL331", resource_manager=None):
        self.resource = str(resource)
        self.baud_rate = int(baud_rate)
        self.timeout_ms = int(timeout_ms)
        self.command_gap_s = float(command_gap_s)
        self.expected_model = str(expected_model)
        self._rm = resource_manager          # tests inject a fake one
        self._inst = None
        self._lock = None                    # the hwlock claim on the address
        self._idn = ""
        self._last = 0.0

    simulated = False

    # ---- low level ---------------------------------------------------------
    def _need(self):
        if self._inst is None:
            raise Ls331Error("Lake Shore 331 is not open")
        return self._inst

    def _pace(self):
        # manual: >= 50 ms between commands on the serial interface
        wait = self._last + self.command_gap_s - time.monotonic()
        if wait > 0:
            time.sleep(wait)

    def write(self, cmd: str) -> None:
        inst = self._need()
        self._pace()
        try:
            inst.write(cmd)
        finally:
            self._last = time.monotonic()

    def query(self, cmd: str) -> str:
        inst = self._need()
        self._pace()
        try:
            reply = inst.query(cmd)
        finally:
            self._last = time.monotonic()
        return str(reply).strip()

    # ---- lifecycle -----------------------------------------------------------
    def open(self) -> None:
        # Claim the address BEFORE anything reaches the instrument. HardwareBusy
        # propagates: the 331 is someone else's, we have not sent it a byte.
        if self._lock is None:
            self._lock = hwlock.claim(self.resource, "ls331")
        try:
            self._open_claimed()
        except BaseException:
            # a failed open must not leave the port open or the address claimed
            self.close()
            raise

    def _open_claimed(self) -> None:
        if self._rm is None:
            try:
                import pyvisa                      # lazy: only the real backend needs it
            except ImportError as exc:
                raise Ls331Error("pyvisa is not installed: "
                                 "uv sync --extra gui --extra real") from exc
            try:
                self._rm = pyvisa.ResourceManager()          # NI-VISA / Keysight if present
            except (OSError, ValueError):
                self._rm = pyvisa.ResourceManager("@py")     # pure-Python fallback
        inst = self._rm.open_resource(self.resource)
        self._inst = inst                          # so a failure below still closes it
        inst.timeout = self.timeout_ms
        inst.read_termination = "\r\n"            # the 331 ends every reply with CR LF
        inst.write_termination = "\r\n"
        if self.resource.upper().startswith("ASRL"):
            # the 331's serial frame is FIXED: 7 data bits, odd parity, 1 stop bit
            from pyvisa import constants           # VERIFY: attribute names on this pyvisa
            inst.baud_rate = self.baud_rate
            inst.data_bits = 7
            inst.parity = constants.Parity.odd
            inst.stop_bits = constants.StopBits.one
        # QUERY ONLY: who is this? Refuse anything that is not a 331 -- a 332,
        # a 340 or a gaussmeter on the same GPIB address would take some of
        # these commands with a different meaning.
        idn = self.query("*IDN?")                  # VERIFY 'LSCI,MODEL331S,<serial>,<fw>'
        parts = [p.strip() for p in idn.split(",")]
        model = parts[1] if len(parts) > 1 else ""
        if not parts or parts[0].upper() != "LSCI" or \
                self.expected_model.upper() not in model.upper():
            raise Ls331Error(f"the instrument at {self.resource} answered *IDN? with "
                             f"{idn!r}, which is not a Lake Shore 331 (expected "
                             f"LSCI,{self.expected_model}...). Wrong address?")
        self._idn = idn

    def close(self) -> None:
        # Close the port FIRST, then give the address back: releasing earlier
        # would let another service in while our session is still open.
        inst, self._inst = self._inst, None
        try:
            if inst is not None:
                try:
                    inst.close()
                except Exception:
                    pass
        finally:
            lock, self._lock = self._lock, None
            if lock is not None:
                lock.release()

    def idn(self) -> str:
        return self._idn or self.query("*IDN?")

    # ---- inputs ----------------------------------------------------------------
    def read_kelvin(self, inp: str) -> float:
        return parse_float(self.query(f"KRDG? {_input(inp)}"))        # VERIFY '+004.231'

    def read_sensor_units(self, inp: str) -> float:
        return parse_float(self.query(f"SRDG? {_input(inp)}"))        # VERIFY '+1.62345'

    def read_reading_status(self, inp: str) -> int:
        return int(self.query(f"RDGST? {_input(inp)}"))               # VERIFY '000' -> 0

    # ---- loops -------------------------------------------------------------------
    def read_setpoint(self, loop: int) -> float:
        # VERIFY: while the 331 ramps, is this the final or the moving setpoint?
        return parse_float(self.query(f"SETP? {_loop(loop)}"))

    def set_setpoint(self, loop: int, value: float) -> None:
        self.write(f"SETP {_loop(loop)},{float(value):.3f}")          # VERIFY resolution

    def read_control_setup(self, loop: int) -> ControlSetup:
        # VERIFY: 'A,1,0,1' -- loop 2 may answer without the 4th field
        parts = [p.strip() for p in self.query(f"CSET? {_loop(loop)}").split(",")]
        if len(parts) < 3:
            raise ValueError(f"CSET? replied {','.join(parts)!r}, expected >= 3 fields")
        htr = int(parts[3]) if len(parts) > 3 and parts[3] else 1
        return ControlSetup(input=_input(parts[0]), units=int(parts[1]),
                            powerup=int(parts[2]), htr_display=htr)

    def set_control_setup(self, loop: int, setup: ControlSetup) -> None:
        n = _loop(loop)
        # VERIFY: loop 2 takes (and ignores) the current/power field
        self.write(f"CSET {n},{_input(setup.input)},{int(setup.units)},"
                   f"{int(setup.powerup)},{int(setup.htr_display)}")

    def read_ramp(self, loop: int) -> tuple[bool, float]:
        on, rate = _fields(self.query(f"RAMP? {_loop(loop)}"), 2, "RAMP?")[:2]  # VERIFY '1,+1.0'
        return on == "1", parse_float(rate)

    def set_ramp(self, loop: int, on: bool, rate_K_per_min: float) -> None:
        self.write(f"RAMP {_loop(loop)},{1 if on else 0},{float(rate_K_per_min):.1f}")

    def read_ramp_status(self, loop: int) -> bool:
        return self.query(f"RAMPST? {_loop(loop)}").strip() == "1"     # VERIFY '0'/'1'

    def read_mode(self, loop: int) -> int:
        return int(self.query(f"CMODE? {_loop(loop)}"))                # VERIFY '1'

    def set_mode(self, loop: int, mode: int) -> None:
        m = int(mode)
        if not 1 <= m <= 6:
            raise ValueError(f"CMODE {m} out of range 1..6")
        self.write(f"CMODE {_loop(loop)},{m}")

    def read_pid(self, loop: int) -> tuple[float, float, float]:
        p, i, d = _fields(self.query(f"PID? {_loop(loop)}"), 3, "PID?")[:3]  # VERIFY
        return parse_float(p), parse_float(i), parse_float(d)

    def set_pid(self, loop: int, p: float, i: float, d: float) -> None:
        self.write(f"PID {_loop(loop)},{float(p):.1f},{float(i):.1f},{float(d):.0f}")

    def read_manual_output(self, loop: int) -> float:
        return parse_float(self.query(f"MOUT? {_loop(loop)}"))         # VERIFY '+00.00'

    def set_manual_output(self, loop: int, percent: float) -> None:
        self.write(f"MOUT {_loop(loop)},{float(percent):.2f}")

    # ---- the zone table -------------------------------------------------------------
    # Manual, chapter 6 (ZONE / ZONE?):
    #   ZONE <loop>,<zone>,<top value>,<P>,<I>,<D>,<mout>,<range>
    #     format n,nn,+-nnnnnn x5,n; zone 1..10; P, I 0.1..1000; D 0..200 %;
    #     mout 0..100 %; range 0..3 "if <loop> = 1" (loop 2 has no ranges)
    #   ZONE? <loop>,<zone>  ->  <top>,<P>,<I>,<D>,<mout>,<range>
    # Example from the manual: "ZONE 1,1,25.0,10,20,0,0,2".
    def read_zone(self, loop: int, zone: int) -> Zone:
        z = _zone(zone)
        # VERIFY the reply on the real unit: six fields, '+025.000,+0010.0,
        # +0020.0,+000,+000.00,2'-like; what loop 2 answers in the range field
        f = _fields(self.query(f"ZONE? {_loop(loop)},{z}"), 6, "ZONE?")
        return Zone(top_K=parse_float(f[0]), p=parse_float(f[1]), i=parse_float(f[2]),
                    d=parse_float(f[3]), mout_pct=parse_float(f[4]),
                    range=int(parse_float(f[5])))

    def set_zone(self, loop: int, zone: int, top_K: float, p: float, i: float,
                 d: float, mout_pct: float, rng: int) -> None:
        z, r = _zone(zone), int(rng)
        if not 0 <= r <= 3:
            raise ValueError(f"zone range {r} out of range 0..3")
        # VERIFY: the number formats (the manual's own example sends
        # "25.0,10,20,0,0,2"; the same resolutions as SETP / PID / MOUT are used
        # here) and that the 331 takes the range field for loop 2 (it ignores it)
        self.write(f"ZONE {_loop(loop)},{z},{float(top_K):.3f},{float(p):.1f},"
                   f"{float(i):.1f},{float(d):.0f},{float(mout_pct):.2f},{r}")

    # ---- loop 1 heater -------------------------------------------------------------
    def read_heater_range(self) -> int:
        return int(self.query("RANGE?"))                               # VERIFY '0'..'3'

    def set_heater_range(self, rng: int) -> None:
        r = int(rng)
        if not 0 <= r <= 3:
            raise ValueError(f"RANGE {r} out of range 0..3")
        self.write(f"RANGE {r}")

    def read_heater_output(self) -> float:
        return parse_float(self.query("HTR?"))                         # VERIFY '+045.2'

    def read_heater_status(self) -> int:
        # VERIFY: does HTRST? clear the error once read (latched) or report it
        # while it lasts? The brain treats any non-zero as a fault NOW.
        return int(self.query("HTRST?"))

    # ---- loop 2 = the analog output as a second heater ---------------------------
    # ANALOG? -> <bipolar enable>,<mode>,<input>,<source>,<high>,<low>,<manual>
    # mode 0 off, 1 input, 2 manual, 3 loop. Loop 2 drives the output only in
    # mode 3, so "loop 2 on" = mode 3 and "off" = mode 0, the other fields
    # written back exactly as read. # VERIFY the whole ANALOG field list and
    # that mode 3 is "Loop" on this firmware before trusting loop 2.
    def _analog(self) -> list[str]:
        return _fields(self.query("ANALOG?"), 2, "ANALOG?")

    def read_loop2_enabled(self) -> bool:
        return self._analog()[1] == "3"                                  # VERIFY

    def set_loop2_enabled(self, on: bool) -> None:
        f = self._analog()
        f[1] = "3" if on else "0"
        self.write("ANALOG " + ",".join(f))                              # VERIFY

    def read_loop2_output(self) -> float:
        return parse_float(self.query("AOUT?"))                          # VERIFY percent
