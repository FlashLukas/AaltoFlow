"""The Kepco BOP driven through its ANALOG PROGRAMMING input by an NI DAQ.

The setup (the magneto-optical spectrometer, Lukas 2026-12-01): one analog
output of an NI DAQ card ("Dev1/ao0", e.g. a USB-6001) is wired to the BOP's
programming input; the BOP feeds an electromagnet. No GPIB, no Hall probe. The
old program wrote a voltage to Dev1/ao0 with nidaqmx, clamped to +-4.9 V, and
wrote 0 V when it closed.

This is the ONLY file that imports `nidaqmx`, and it imports it LAZILY (inside
open()), so the package still imports and the simulator still runs on a PC
without NI-DAQmx. On the lab PC:
    uv sync --extra gui --extra analog       (gotcha #29: name every extra)
plus the NI-DAQmx runtime. Nothing here has run on the instrument: every
hardware call is marked # VERIFY.

What the analog chain CAN and CANNOT do -- and how this backend stays honest
about it while keeping the one BipolarSupplyBackend interface:

  * MODE is set on the supply (front panel / rear mode switch), not by
    software. set_mode() accepts only hardware.analog_mode and refuses the
    other mode with a sentence saying why (the brain refuses it earlier still).
  * The LIMIT channel (compliance) is the BOP's front-panel limit controls;
    the programming input cannot set it. `limit_programmable = False`: the
    brain refuses limit setters and reports the limit as unknown (null).
  * There is NO OUTPUT SWITCH on this path. The supply's output follows the
    programming input. The brain's output OFF still ramps to zero first, then
    set_output(False) programs 0 V (again) and leaves it there; output ON
    writes nothing (the brain has already programmed 0 just before). So "off"
    on this setup means "0 V on the programming input", and says so.
  * An NI analog output CANNOT BE READ BACK (the USB-6001 has no internal
    "_ao0_vs_aognd" channel). At start nothing is written, so the brain does
    not know what the AO is putting out: read_state() reports "known": False
    and the brain shows `output_unknown` until its first write. It assumes
    0 (an NI AO powers up at 0 V, and the old program, like this one, writes
    0 V when it closes) -- an ASSUMPTION, flagged as one.
  * No measurement unless the BOP's monitor outputs are wired to NI analog
    inputs (hardware.analog_ai_current / analog_ai_voltage). Without them
    measure_*() return NaN -- "not measured" travels as null -- never the
    commanded value dressed up as a reading. `programmed` in status is the
    commanded value, labelled as such.

ONE INSTRUMENT, ONE SERVICE (docs gotcha #37). The physical address of an NI
card is its DAQmx DEVICE NAME, the part of a channel before "/" ("Dev1"), and
-- independent of the alias -- its SERIAL NUMBER. open() claims both, under
module "kepco", BEFORE the first task is created. usb6001-control claims the
SAME two strings for its card (device name + "NI-DAQ-SN:<hex>") and mag2d /
mag2dcal claim the device name, so whichever starts second is refused: the
two can never drive Dev1/ao0 at the same time. The claim is for the WHOLE card,
not one channel, on purpose: that is what the other modules claim (a claim of
"Dev1/ao0" would not collide with their "Dev1" at all), and two processes
sharing one USB-6001's AO is not something DAQmx promises to arbitrate anyway.
"""

from __future__ import annotations

import math
import re
from dataclasses import replace

from .. import hwlock
from ..config import Hardware
from .. import analog_chain as chain

MODULE = "kepco"
_NAN = float("nan")


class AnalogBOP:
    """A Kepco BOP programmed by one NI AO. Implements BipolarSupplyBackend."""

    # capabilities the brain asks for (getattr with GPIB-like defaults)
    limit_programmable = False
    has_output_switch = False

    def __init__(self, hw: Hardware):
        # A COPY: the Settings dialog edits the service's config in place, and
        # a gain or mode that changed under a running backend would silently
        # rescale every write (a "current" written with the voltage gain).
        # Changes come in only through reconfigure(), which the brain calls
        # when the output is at rest.
        self.hw = replace(hw)
        self.fixed_mode = chain.analog_mode(hw)      # checked at construction
        chain.gain(hw)                               # ...and the gain
        self._nidaqmx = None
        self._ao = None
        self._ai = None
        self._ai_order: list[str] = []               # "current"/"voltage" per AI channel
        self._locks: list[hwlock.HardwareLock] = []
        self._idn = ""
        self.last_ao_V: float | None = None          # what THIS session last wrote
        self.clamped = 0                             # how often the AO clamp acted

    # ---- capabilities -------------------------------------------------------

    def output_envelope(self) -> dict:
        return chain.envelope(self.hw)

    @property
    def readback(self) -> dict:
        return chain.readback(self.hw)

    # ---- lifecycle ----------------------------------------------------------

    def open(self) -> None:
        hw = self.hw
        # 1. Claim the card by NAME before anything else -- no hardware needed.
        try:
            for dev in chain.daq_devices(hw):
                self._locks.append(hwlock.claim(dev, MODULE))
        except BaseException:
            self._release()
            raise
        try:
            try:
                import nidaqmx                           # lazy: real hardware only
                import nidaqmx.system                    # VERIFY: needed for .system.Device
            except ImportError as exc:                   # pragma: no cover
                raise RuntimeError("nidaqmx is not installed: run "
                                   "`uv sync --extra gui --extra analog` "
                                   "(and install the NI-DAQmx runtime)") from exc
            self._nidaqmx = nidaqmx
            ao_ch = str(hw.analog_ao_channel).strip()
            dev_name = ao_ch.lstrip("/").partition("/")[0]
            # 2. Claim the SERIAL too: the physical box, whatever its alias.
            #    A query, not a task: nothing on the card changes.
            product, serial_txt = "", "?"
            try:
                dev = nidaqmx.system.Device(dev_name)     # VERIFY
                serial = dev.serial_num                   # VERIFY: int on real cards
                product = str(getattr(dev, "product_type", "") or "")
            except Exception:
                serial = None   # a simulated NI device may not report one
            if serial not in (None, 0, ""):
                addr = chain.serial_address(serial)
                self._locks.append(hwlock.claim(addr, MODULE))
                serial_txt = addr.split(":", 1)[1]
            # 3. The AO task. Creating it and adding the channel does NOT write
            #    (VERIFY on the card: the output keeps its value until the first
            #    write) -- start-up reads, it does not write (Lukas 2026-09-27).
            lim = chain.ao_limit(hw)
            self._ao = nidaqmx.Task("kepco_ao")
            self._ao.ao_channels.add_ao_voltage_chan(     # VERIFY: min/max = clamp
                ao_ch, min_val=-lim, max_val=lim)
            # 4. Optional monitor inputs, ONE task (one AI timing engine per card).
            ai = [(k, str(getattr(hw, f"analog_ai_{k}")).strip())
                  for k in ("current", "voltage")]
            ai = [(k, ch) for k, ch in ai if ch]
            if ai:
                self._ai = nidaqmx.Task("kepco_monitor")
                for kind, ch in ai:
                    # +-10 V: the BOP monitors span +-10 V at full scale. VERIFY
                    # the terminal configuration (default = what NI MAX says).
                    self._ai.ai_channels.add_ai_voltage_chan(ch, min_val=-10.0,
                                                             max_val=10.0)
                    self._ai_order.append(kind)
            self._idn = (f"Kepco BOP via analog programming: NI {product or 'DAQ'} "
                         f"SN {serial_txt}, {ao_ch} (+-{lim:g} V, "
                         f"{chain.gain(hw):g} {'A' if self.fixed_mode == 'current' else 'V'}/V)")
        except BaseException:
            self._close_tasks()
            self._release()
            raise

    def read_state(self) -> dict:
        """What can be known WITHOUT writing: the mode (it is fixed by the
        supply's switch, so it is the configured one) -- and nothing else.
        The AO value cannot be read back, so the main channel is ASSUMED 0
        ("known": False); the limit channel is the front panel's, unknown
        (NaN). "output": False = this service has not driven the AO yet."""
        main_key, lim_key = (("current_A", "voltage_V") if self.fixed_mode == "current"
                             else ("voltage_V", "current_A"))
        return {"mode": self.fixed_mode, "output": False,
                main_key: 0.0, lim_key: _NAN, "known": False}

    def close(self, output_off: bool = True) -> None:
        """Leave 0 V on the programming input, then let go of the card.

        The brain has already RAMPED to 0 (shutdown); this write is the
        backstop (a crash). It is written also when this session never drove
        the AO -- the old program zeroed on close too, and a magnet should not
        be left driven by a value nobody here knows. (Open question for Lukas.)
        output_off=False never happens for this module (a restart is a safe
        stop, net/service.py), but if it did: write nothing."""
        try:
            if output_off and self._ao is not None:
                try:
                    self._write_ao(0.0)
                except Exception:
                    pass
        finally:
            self._close_tasks()
            self._release()

    def disconnect(self) -> None:
        """Let go WITHOUT writing (the brain's "could not read state" path)."""
        self._close_tasks()
        self._release()

    def reconfigure(self, hw: Hardware) -> None:
        """Take over the LIVE analog settings (mode switch, gains) from `hw`.
        Writes NOTHING: the brain calls it only with the output resting at 0,
        and a declared mode / gain is just how the next value is scaled."""
        self.hw = chain.adopted(self.hw, hw)
        self.fixed_mode = chain.analog_mode(self.hw)
        unit = "A" if self.fixed_mode == "current" else "V"
        self._idn = re.sub(r", [-+0-9.eE]+ [AV]/V\)$",
                           f", {chain.gain(self.hw):g} {unit}/V)", self._idn)

    # ---- programming ----------------------------------------------------------

    def set_mode(self, mode: str) -> None:
        if mode != self.fixed_mode:
            raise ValueError(_mode_refusal(self.fixed_mode))
        # nothing to write: the supply is already in this mode (its switch)

    def program_current(self, amps: float) -> None:
        self._program("current", amps)

    def program_voltage(self, volts: float) -> None:
        self._program("voltage", volts)

    def set_output(self, on: bool) -> None:
        # No switch on this path. OFF = 0 V on the programming input (the
        # brain has ramped there already); ON = nothing to do (the brain
        # programmed 0 just before and ramps from there).
        if not on:
            self._write_ao(0.0)

    # ---- measurement ------------------------------------------------------------

    def measure_current(self) -> float:
        return self._monitor("current", self.hw.analog_monitor_amps_per_volt)

    def measure_voltage(self) -> float:
        return self._monitor("voltage", self.hw.analog_monitor_volts_per_volt)

    def idn(self) -> str:
        return self._idn

    # ---- internals ------------------------------------------------------------------

    def _program(self, quantity: str, value: float) -> None:
        if quantity != self.fixed_mode:
            # the LIMIT channel: front-panel controls, not the programming input
            raise RuntimeError(f"the {quantity} limit cannot be set through the "
                               f"analog programming input (front-panel limit)")
        volts, was = chain.to_ao_volts(self.hw, value)
        if was:
            self.clamped += 1
        self._write_ao(volts)

    def _write_ao(self, volts: float) -> None:
        if self._ao is None:
            raise RuntimeError("the analog output is not open")
        v = float(volts)
        lim = chain.ao_limit(self.hw)
        v = max(-lim, min(lim, v))                 # never beyond the clamp
        self._ao.write(v)                          # VERIFY: on-demand write, auto-start
        self.last_ao_V = v

    def _monitor(self, kind: str, per_volt: float) -> float:
        if self._ai is None or kind not in self._ai_order:
            return _NAN                            # not wired: NOT measured
        data = self._ai.read()                     # VERIFY: float for 1 ch, list for 2
        if isinstance(data, (list, tuple)):
            v = float(data[self._ai_order.index(kind)])
        else:
            v = float(data)
        out = v * float(per_volt)
        return out if math.isfinite(out) else _NAN

    def _close_tasks(self) -> None:
        for t in (self._ai, self._ao):
            if t is not None:
                try:
                    t.close()      # VERIFY: closing leaves the AO at its last value
                except Exception:
                    pass
        self._ai = self._ao = None
        self._ai_order = []

    def _release(self) -> None:
        locks, self._locks = self._locks, []
        for lock in locks:
            try:
                lock.release()
            except Exception:
                pass


def _mode_refusal(fixed: str) -> str:
    return (f"the supply is in {fixed} mode, set by its own mode switch (analog "
            f"programming: software cannot change it). Switch the BOP itself "
            f"and set hardware.analog_mode to match.")
