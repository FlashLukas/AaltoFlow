"""The arithmetic of the ANALOG programming chain -- no hardware, no nidaqmx.

    NI DAQ analog output (volts)  --->  BOP programming input  --->  BOP output
           V_ao, |V_ao| <= ao_limit_V        x gain                 A or V

Shared by the real backend (backends/bop_analog.py) and its simulator (sim.py), so the
two can never disagree about what a programming volt means.

Why a separate file: bop_analog.py must stay the ONLY file that imports
nidaqmx, but the brain, the simulator and the tests all need the same few
numbers (the gain of the active mode, the envelope it gives, the clamp).
"""

from __future__ import annotations

import math
from dataclasses import replace

from .config import Hardware, MODES


# The analog settings a RUNNING service may take over from the Settings
# dialog: they only change what a programming volt means, and the brain lets
# them change only while the output rests at 0 (nothing is written by the
# change itself). The rest -- the channels, the AO clamp the DAQmx task was
# created with, the driver -- are fixed when the service opens the card and
# take effect at the next start.
LIVE_FIELDS = ("analog_mode", "analog_amps_per_volt", "analog_volts_per_volt",
               "analog_monitor_amps_per_volt", "analog_monitor_volts_per_volt")
RESTART_FIELDS = ("driver", "analog_ao_channel", "analog_ao_limit_V",
                  "analog_ai_current", "analog_ai_voltage")


def adopted(current: Hardware, new: Hardware) -> Hardware:
    """A copy of `current` with the LIVE_FIELDS of `new`, checked (mode and
    gain must make sense) -- raises ValueError and changes nothing if not."""
    out = replace(current, **{k: getattr(new, k) for k in LIVE_FIELDS})
    analog_mode(out)
    gain(out)
    return out


def analog_mode(hw: Hardware) -> str:
    """The mode the supply is switched to (hardware.analog_mode), checked."""
    mode = str(hw.analog_mode).strip().lower()
    if mode not in MODES:
        raise ValueError(f"hardware.analog_mode must be one of {MODES}, got {hw.analog_mode!r}")
    return mode


def gain(hw: Hardware) -> float:
    """Supply output per programming volt in the configured mode: A/V in
    current mode, V/V in voltage mode. Must be a finite non-zero number (its
    SIGN may be negative if the wiring inverts)."""
    g = float(hw.analog_amps_per_volt if analog_mode(hw) == "current"
              else hw.analog_volts_per_volt)
    if not math.isfinite(g) or g == 0.0:
        raise ValueError(f"the analog programming gain must be a finite non-zero "
                         f"number, got {g!r}")
    return g


def ao_limit(hw: Hardware) -> float:
    """The AO clamp in volts (absolute; the NI 6001's range is +-10 V)."""
    v = abs(float(hw.analog_ao_limit_V))
    if not math.isfinite(v):
        raise ValueError("hardware.analog_ao_limit_V must be finite")
    return min(v, 10.0)


def envelope(hw: Hardware) -> dict:
    """The largest |output| the chain can produce in the configured mode:
    {"current": A} or {"voltage": V}. The brain intersects its safety
    envelope (cfg.limits) with this, so describe and every clamp show the
    REAL range: min(supply limit, ao_limit_V x gain)."""
    span = ao_limit(hw) * abs(gain(hw))
    return {analog_mode(hw): span}


def to_ao_volts(hw: Hardware, value: float) -> tuple[float, bool]:
    """Output value (A or V) -> AO volts, clamped to +-ao_limit_V.
    Returns (volts, was_clamped). The brain has clamped already; this is the
    last line of defence, right where the volts leave the computer."""
    v = float(value) / gain(hw)
    lim = ao_limit(hw)
    if not math.isfinite(v):
        raise ValueError(f"not a finite programming value: {value!r}")
    if v > lim:
        return lim, True
    if v < -lim:
        return -lim, True
    return v, False


def readback(hw: Hardware) -> dict:
    """Which monitor inputs are wired (non-empty AI channel)."""
    return {"current": bool(str(hw.analog_ai_current).strip()),
            "voltage": bool(str(hw.analog_ai_voltage).strip())}


def daq_devices(hw: Hardware) -> list[str]:
    """The DAQmx device names (physical cards) the analog chain uses:
    "Dev1/ao0" -> "Dev1". Sorted, de-duplicated case-insensitively (DAQmx
    ignores case), so two processes claim in the same order (mag2d does the
    same)."""
    found: dict[str, str] = {}
    for spec in (hw.analog_ao_channel, hw.analog_ai_current, hw.analog_ai_voltage):
        for part in str(spec).split(","):
            dev = part.strip().lstrip("/").partition("/")[0].strip()
            if dev:
                found.setdefault(dev.upper(), dev)
    return [found[k] for k in sorted(found)]


def serial_address(serial) -> str:
    """The hwlock address of an NI card by its serial number. MUST stay the
    exact spelling usb6001-control uses (its backends/nidaq.serial_address),
    so the two modules recognise the same box even under different DAQmx
    aliases (Dev1 here, Dev2 there)."""
    if isinstance(serial, int):
        serial = f"{serial:X}"          # NI MAX shows the serial in hex
    return f"NI-DAQ-SN:{str(serial).strip().upper()}"
