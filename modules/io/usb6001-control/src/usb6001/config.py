"""Configuration: every tunable of the NI USB-6001 module in one place.

Same idea as the other modules -- Python dataclasses with defaults, saved to /
loaded from a plain-text .ini file. What is new here: a DAQ has MANY identical
channels, so three groups hold a LIST of per-channel settings:

    [ai]            samples per read, sample rate (one ADC, one clock: shared)
    [ai.ai0] ...    per analog input: enabled, name, terminal, unit, slope, offset
    [ao.ao0] ...    per analog output: name, min_V, max_V (safety limits)
    [dio.p0.0] ...  per digital line: direction in/out/unused, name, initial, safe_state

Units are explicit in field names (volts _V, hertz _Hz, seconds _s).

WHAT APPLIES WHEN (Lukas, 2026-09-28: "define some digital ports as ins and
some as outs ... reconfigured upon restart"):
  * The LAYOUT -- which AI channels are enabled, their terminal configuration,
    and the direction of every digital line -- is applied ONCE, when the
    service starts, because it decides which DAQmx tasks exist. Change it in
    Settings (or the .ini) and restart the service. There is no live
    direction switch on purpose: a line must never flip from "input" to
    "driven output" in the middle of a measurement.
  * Everything else (names, scales, AO limits, rate, samples) applies at once.

NI USB-6001 facts used below (VERIFY against NI's spec sheet / NI MAX):
  8 AI single-ended or 4 differential (ai0/ai4, ai1/ai5, ai2/ai6, ai3/ai7),
  14 bit, +-10 V only, 20 kS/s AGGREGATE (shared by all enabled channels);
  2 AO (ao0, ao1), +-10 V; 13 DIO: port0 line0..7, port1 line0..3, port2 line0.
"""

from __future__ import annotations

import configparser
import math
from dataclasses import asdict, dataclass, field, fields

# ---- the fixed hardware map of a USB-6001 ------------------------------------

AI_CHANNELS = tuple(f"ai{i}" for i in range(8))
AO_CHANNELS = ("ao0", "ao1")
#: The 13 digital lines, in the order they appear in every per-line list.
#: "p1.2" = port1/line2, the NI MAX spelling "Dev1/port1/line2".
DIO_LINES = tuple([f"p0.{i}" for i in range(8)] + [f"p1.{i}" for i in range(4)] + ["p2.0"])

# NRSE is not offered: the USB-6001 refuses it ("Possible Values: DAQmx_Val_Diff,
# DAQmx_Val_RSE"), checked on the real card 2026-11-09.
TERMINALS = ("RSE", "DIFF")
LAWS = ("linear", "log10")
SMOOTH_MAX = 1000                  # running-mean length cap (readings)
DIRECTIONS = ("in", "out", "unused")
LEVELS = ("leave", "low", "high")


# ---- per-channel settings -------------------------------------------------------

@dataclass
class AIChannel:
    """One analog input. The reading is shown in volts AND in the unit you give
    it, through a scale law:

      law "linear" (default)  scaled = slope * volts + offset
                              -- a Hall probe reads mT, a thermometer K.
      law "log10"             scaled = 10 ** (slope * volts + offset)
                              -- a logarithmic vacuum gauge: with slope 1 and
                              offset -5, p [mbar] = 10^(U - 5).

    With the defaults (V, linear, 1, 0) the scaled value is just the voltage.

    smooth_reads  the LIVE value (front panel, status) is the running mean of
                  the last N readings, in volts, BEFORE the scale law -- the
                  same order as the old LabVIEW vacuum display. 1 = no
                  smoothing. A scan's FRESH sample (acquire) is never smoothed:
                  a running mean would mix in readings from before the scan
                  point was set.
    lamp_above    a threshold in the SCALED unit; NaN = no lamp. The live
                  status then says per channel whether the value is at or
                  above it -- e.g. an "ATM" lamp at 1100 mbar on the vacuum
                  gauge. Information only: nothing is switched.
    lamp_name     the lamp's label ("ATM").
    """

    enabled: bool = False
    name: str = ""
    terminal: str = "RSE"          # RSE | DIFF (DIFF only on ai0..ai3, see sanitise)
    unit: str = "V"
    law: str = "linear"            # linear | log10 (see above)
    slope: float = 1.0             # unit per volt (linear); 1/V inside the exponent (log10)
    offset: float = 0.0            # unit (linear); added inside the exponent (log10)
    smooth_reads: int = 1          # live value = running mean of this many readings
    lamp_above: float = float("nan")   # lamp threshold in the scaled unit, NaN = none
    lamp_name: str = ""


@dataclass
class AOChannel:
    """One analog output. min_V/max_V are YOUR safety envelope (e.g. what the
    amplifier behind it tolerates), inside the card's own +-10 V."""

    name: str = ""
    min_V: float = -10.0
    max_V: float = 10.0


@dataclass
class DIOLine:
    """One digital line.

    direction   "in" (read it), "out" (drive it) or "unused" (no task, the
                line is left completely alone). Applied at service start.
    initial     for an OUTPUT line: what to drive when the service starts.
                "leave" (default) writes nothing -- Lukas's adopt-on-start rule.
                "low"/"high" write that level once, right after the task is
                created (the only way to KNOW the level from the start, because
                creating an output task may already drive the line -- VERIFY).
    safe_state  for an OUTPUT line: what to drive on a CLEAN shutdown of the
                service. "leave" (default) keeps the last level; a killed
                process never gets to write it (DAQmx keeps the last level).
    """

    direction: str = "in"
    name: str = ""
    initial: str = "leave"
    safe_state: str = "leave"


def _ai_defaults() -> list:
    # ai0..ai3 on by default: four single-ended inputs is the common case, and
    # an enabled-but-unconnected input only costs a little sample rate.
    return [AIChannel(enabled=i < 4, name=f"AI {i}") for i in range(8)]


def _ao_defaults() -> list:
    return [AOChannel(name=f"AO {i}") for i in range(2)]


def _dio_defaults() -> list:
    # Every line an INPUT by default: an input is high impedance and drives
    # nothing, so a fresh install can never push a level into whatever is
    # wired to the connector. Outputs are something you choose deliberately.
    return [DIOLine(direction="in", name=line.upper()) for line in DIO_LINES]


# ---- the groups -----------------------------------------------------------------

@dataclass
class AI:
    """Settings shared by all analog inputs. The USB-6001 has ONE converter that
    visits the enabled channels in turn, so one sample clock serves them all:
    `rate_Hz` is per channel, and rate x (enabled channels) must stay within
    the card's aggregate 20 kS/s (limits.ai_aggregate_max_Hz)."""

    samples_per_read: int = 100    # one reading = the mean of this many samples
    rate_Hz: float = 1000.0        # per channel -> 100 samples = 0.1 s per reading
    channels: list = field(default_factory=_ai_defaults)


@dataclass
class AO:
    channels: list = field(default_factory=_ao_defaults)


@dataclass
class DIO:
    lines: list = field(default_factory=_dio_defaults)


@dataclass
class Limits:
    """The card's own envelope (VERIFY against the USB-6001 spec sheet). The
    per-channel AO limits are clamped inside these."""

    ao_hw_min_V: float = -10.0
    ao_hw_max_V: float = 10.0
    ai_aggregate_max_Hz: float = 20000.0
    samples_max: int = 10000
    read_time_max_s: float = 1.0   # one averaged reading may take at most this long


@dataclass
class Hardware:
    """Where the card lives and how often it is polled.

    device       the DAQmx device name shown in NI MAX ("Dev1"). The service
                 claims the card by its SERIAL number, read from DAQmx, so two
                 services pointed at one card collide whatever alias NI MAX gave it.
    driver       "sim" or "nidaq"; the --real flag of run_service selects nidaq.
    poll_hz      how often the poll thread reads every AI and DI (the live values).
    """

    device: str = "Dev1"
    driver: str = "sim"
    poll_hz: float = 5.0
    timeout_s: float = 2.0
    # simulator only: ai0/ai1 read back ao0/ao1 (a wire from AO to AI), and the
    # n-th input line reads the n-th output line -- so a scan AO -> AI can be tested.
    sim_ai_loopback: bool = True
    sim_di_loopback: bool = False


@dataclass
class Resistance:
    """A two-wire RESISTANCE measurement on one AO + one AI (Lukas, Blue Box,
    2026-11-10: the antenna's DC resistance, ~15 ohm, through a bias tee).

    Wiring: AO --- R_ref --- bias-tee DC port --- antenna --- ground,
            with the sense AI on the bias-tee DC port (RSE, i.e. to AI GND).
    The AO drives +V, then -V; R = R_ref * dVs / (2V - dVs) - r_leads, where
    dVs is the sense-voltage difference between the two polarities. The
    difference cancels the card's input offset (and a thermal EMF), the
    ratio to R_ref makes the AO's exact level and the current unimportant.
    Current flows ONLY while measuring: the AO goes back to 0 V afterwards.

    r_leads_ohm  the bias tee's DC path + cables, measured once with the
                 antenna end SHORTED ("Zero leads") and subtracted after.
    The USB-6001 drives at most 5 mA per AO: excitation_V / r_ref_ohm is kept
    below that (sanitise). At ~4 mA a 15-ohm antenna gives ~60 mV, about 50
    steps of the 6001's 14-bit +-10 V input: average (reads x samples).
    """

    enabled: bool = False
    name: str = "Antenna"
    ao: str = "ao0"                 # the excitation output
    ai: str = "ai4"                 # the sense input (enabled automatically)
    r_ref_ohm: float = 2200.0       # the series reference resistor (measure it!)
    excitation_V: float = 9.0       # +-this on the AO (9 V / 2.2 kohm = 4.1 mA)
    r_leads_ohm: float = 0.0        # subtracted; set by "Zero leads"
    settle_ms: float = 20.0         # after each AO step, before reading
    reads: int = 5                  # readings per polarity (each = samples_per_read samples)


@dataclass
class UI:
    theme: str = "dark"            # "dark" or "light", applied at GUI start


# ---- the whole configuration ------------------------------------------------------

#: group name -> (dataclass, name of its per-channel list or None, item class, item ids)
#: EVERY place that walks the groups reads this table (gotcha #4: a group listed
#: in one place and forgotten in another silently does not travel).
_GROUPS = {
    "ai": ("channels", AIChannel, AI_CHANNELS),
    "ao": ("channels", AOChannel, AO_CHANNELS),
    "dio": ("lines", DIOLine, DIO_LINES),
    "limits": (None, None, None),
    "hardware": (None, None, None),
    "resistance": (None, None, None),
    "ui": (None, None, None),
}
_CLASSES = {"ai": AI, "ao": AO, "dio": DIO, "limits": Limits,
            "hardware": Hardware, "resistance": Resistance, "ui": UI}


@dataclass
class Config:
    ai: AI = None
    ao: AO = None
    dio: DIO = None
    limits: Limits = None
    hardware: Hardware = None
    resistance: Resistance = None
    ui: UI = None

    def __post_init__(self):
        for name, klass in _CLASSES.items():
            if getattr(self, name) is None:
                setattr(self, name, klass())

    # ---- plain-text persistence --------------------------------------------------

    def save(self, path: str) -> None:
        parser = configparser.ConfigParser()
        for name, (list_attr, _item, ids) in _GROUPS.items():
            grp = getattr(self, name)
            parser[name] = {f.name: str(getattr(grp, f.name))
                            for f in fields(grp) if f.name != list_attr}
            if list_attr:
                for cid, item in zip(ids, getattr(grp, list_attr)):
                    parser[f"{name}.{cid}"] = {k: str(v) for k, v in asdict(item).items()}
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("# usb6001-control configuration -- edit values, keep keys.\n"
                     "# [ai.aiN] / [ao.aoN] / [dio.pP.L]: one section per channel / line.\n"
                     "# enabled/terminal/direction apply at the NEXT service start.\n")
            parser.write(fh)

    @classmethod
    def load(cls, path: str) -> "Config":
        parser = configparser.ConfigParser()
        parser.read(path, encoding="utf-8-sig")  # -sig: a BOM (Notepad, PowerShell) is skipped, not a parse error
        cfg = cls()
        for name, (list_attr, item_cls, ids) in _GROUPS.items():
            grp = getattr(cfg, name)
            if name in parser:
                _fill(grp, parser[name], skip=list_attr)
            if list_attr:
                items = getattr(grp, list_attr)
                for i, cid in enumerate(ids):
                    sec = f"{name}.{cid}"
                    if sec in parser:
                        _fill(items[i], parser[sec])
        sanitise(cfg)
        return cfg


def _fill(obj, section, skip=None) -> None:
    for f in fields(obj):
        if f.name == skip or f.name not in section:
            continue
        # with `from __future__ import annotations`, f.type is a string like
        # "bool"/"float", so every value goes through _cast
        setattr(obj, f.name, _cast(section[f.name], f.type))


def _cast(raw, type_name):
    """Cast a string read from the .ini to the field's declared type.

    The bool case is the classic trap (gotcha #3): bool("False") is True in
    Python, because any non-empty string is "true". So the TEXT is parsed.
    """
    if type_name in ("bool", bool):
        if isinstance(raw, bool):
            return raw
        return str(raw).strip().lower() in ("1", "true", "yes", "on")
    if type_name in ("int", int):
        return int(float(raw))
    if type_name in ("float", float):
        return float(raw)
    return str(raw)


# ---- validation ------------------------------------------------------------------

def sanitise(cfg: Config) -> list[str]:
    """Bring cfg into a state the card can actually run, IN PLACE.

    Returns one message per fix, so the brain can report them as warnings --
    a silently corrected config is a config nobody understands later.
    """
    msgs: list[str] = []
    lim = cfg.limits

    # -- analog inputs -------------------------------------------------------------
    chans = cfg.ai.channels
    for i, ch in enumerate(chans):
        ch.enabled = _cast(ch.enabled, "bool")
        t = str(ch.terminal).strip().upper()
        if t not in TERMINALS:
            why = ("the USB-6001 has no NRSE mode" if t == "NRSE"
                   else f"unknown terminal {ch.terminal!r}")
            msgs.append(f"ai{i}: {why}, using RSE")
            t = "RSE"
        if t == "DIFF" and i >= 4:
            # In differential mode ai0..ai3 are the + inputs and ai4..ai7 the
            # matching - inputs, so ai4..ai7 cannot be differential themselves.
            msgs.append(f"ai{i}: DIFF is only possible on ai0..ai3 "
                        f"(ai{i} is the - input of ai{i - 4}); using RSE")
            t = "RSE"
        ch.terminal = t
        for attr in ("slope", "offset"):
            v = float(getattr(ch, attr))
            if not math.isfinite(v):
                msgs.append(f"ai{i}: {attr} {v} is not a number, using "
                            f"{1.0 if attr == 'slope' else 0.0}")
                v = 1.0 if attr == "slope" else 0.0
            setattr(ch, attr, v)
        law = str(ch.law).strip().lower()
        if law not in LAWS:
            msgs.append(f"ai{i}: unknown scale law {ch.law!r}, using linear")
            law = "linear"
        ch.law = law
        n = int(float(ch.smooth_reads))
        if not 1 <= n <= SMOOTH_MAX:
            msgs.append(f"ai{i}: smooth_reads {n} outside 1..{SMOOTH_MAX}, using "
                        f"{min(max(n, 1), SMOOTH_MAX)}")
            n = min(max(n, 1), SMOOTH_MAX)
        ch.smooth_reads = n
        # NaN is the deliberate "no lamp"; only an infinite threshold is nonsense
        lamp = float(ch.lamp_above)
        if math.isinf(lamp):
            msgs.append(f"ai{i}: lamp threshold {lamp} is not usable, no lamp")
            lamp = float("nan")
        ch.lamp_above = lamp
        ch.lamp_name = str(ch.lamp_name)
    for i in range(4):
        if chans[i].enabled and chans[i].terminal == "DIFF" and chans[i + 4].enabled:
            chans[i + 4].enabled = False
            msgs.append(f"ai{i + 4} disabled: it is the - input of ai{i}, which is DIFF")

    n = max(1, sum(1 for ch in chans if ch.enabled))
    a = cfg.ai
    a.samples_per_read = int(min(max(1, int(a.samples_per_read)), int(lim.samples_max)))
    rate = float(a.rate_Hz)
    rate_max = float(lim.ai_aggregate_max_Hz) / n
    if not math.isfinite(rate) or rate <= 0:
        msgs.append(f"ai rate {a.rate_Hz} Hz is not usable, using 1000 Hz")
        rate = 1000.0
    if rate > rate_max:
        msgs.append(f"ai rate {rate:g} Hz x {n} channels exceeds the card's "
                    f"{lim.ai_aggregate_max_Hz:g} S/s; using {rate_max:g} Hz")
        rate = rate_max
    a.rate_Hz = rate
    if a.samples_per_read / a.rate_Hz > float(lim.read_time_max_s):
        new = max(1, int(float(lim.read_time_max_s) * a.rate_Hz))
        msgs.append(f"{a.samples_per_read} samples at {a.rate_Hz:g} Hz take longer than "
                    f"{lim.read_time_max_s:g} s; using {new} samples")
        a.samples_per_read = new

    # -- analog outputs --------------------------------------------------------------
    for i, ch in enumerate(cfg.ao.channels):
        lo, hi = float(ch.min_V), float(ch.max_V)
        if lo > hi:
            lo, hi = hi, lo
            msgs.append(f"ao{i}: min > max, swapped")
        clo = min(max(lo, lim.ao_hw_min_V), lim.ao_hw_max_V)
        chi = min(max(hi, lim.ao_hw_min_V), lim.ao_hw_max_V)
        if (clo, chi) != (lo, hi):
            msgs.append(f"ao{i}: limits {lo:g}..{hi:g} V narrowed to the card's "
                        f"{clo:g}..{chi:g} V")
        ch.min_V, ch.max_V = clo, chi

    # -- digital lines -------------------------------------------------------------------
    for line, d in zip(DIO_LINES, cfg.dio.lines):
        v = str(d.direction).strip().lower()
        if v not in DIRECTIONS:
            # "unused" touches nothing -- the only safe guess for a typo.
            msgs.append(f"{line}: unknown direction {d.direction!r}, using 'unused'")
            v = "unused"
        d.direction = v
        for attr in ("initial", "safe_state"):
            v = str(getattr(d, attr)).strip().lower()
            if v not in LEVELS:
                msgs.append(f"{line}: unknown {attr} {getattr(d, attr)!r}, using 'leave'")
                v = "leave"
            setattr(d, attr, v)

    _sanitise_resistance(cfg, msgs)
    return msgs


#: the USB-6001's AO drive limit (spec sheet: 5 mA)
AO_MAX_CURRENT_A = 0.005


def _sanitise_resistance(cfg: Config, msgs: list) -> None:
    r = cfg.resistance
    r.enabled = _cast(r.enabled, "bool")
    ao, ai = str(r.ao).strip().lower(), str(r.ai).strip().lower()
    if ao not in AO_CHANNELS:
        msgs.append(f"resistance: unknown excitation output {r.ao!r}, using ao0")
        ao = "ao0"
    if ai not in AI_CHANNELS:
        msgs.append(f"resistance: unknown sense input {r.ai!r}, using ai4")
        ai = "ai4"
    r.ao, r.ai = ao, ai
    if not (math.isfinite(float(r.r_ref_ohm)) and r.r_ref_ohm > 0):
        msgs.append(f"resistance: r_ref_ohm {r.r_ref_ohm!r} is not a resistance, using 2200")
        r.r_ref_ohm = 2200.0
    v = abs(float(r.excitation_V)) if math.isfinite(float(r.excitation_V)) else 0.0
    if v == 0:
        msgs.append("resistance: excitation_V 0 drives no current, using 1 V")
        v = 1.0
    v_max = min(10.0, AO_MAX_CURRENT_A * float(r.r_ref_ohm))
    if v > v_max:
        msgs.append(f"resistance: {v:g} V through {r.r_ref_ohm:g} ohm would exceed the "
                    f"6001's 5 mA (or 10 V); using {v_max:.3g} V")
        v = v_max
    r.excitation_V = v
    if not math.isfinite(float(r.r_leads_ohm)):
        r.r_leads_ohm = 0.0
    r.settle_ms = min(max(float(r.settle_ms), 0.0), 2000.0)
    r.reads = min(max(int(r.reads), 1), 100)
    if not r.enabled:
        return
    k = AI_CHANNELS.index(ai)
    if k >= 4 and cfg.ai.channels[k - 4].enabled and cfg.ai.channels[k - 4].terminal == "DIFF":
        msgs.append(f"resistance: {ai} is the minus input of ai{k - 4} (DIFF); "
                    "pick another sense input -- resistance switched off")
        r.enabled = False
        return
    ch = cfg.ai.channels[k]
    if not ch.enabled or ch.terminal != "RSE":
        # the sense node is measured against AI GND, the antenna's ground side
        msgs.append(f"resistance: {ai} enabled as RSE for the sense voltage "
                    "(a running service needs a restart for it)")
        ch.enabled, ch.terminal = True, "RSE"
        if not ch.name or ch.name.upper() == f"AI {k}":
            ch.name = f"{r.name} sense"


# ---- helpers used by brain, describe and GUI ------------------------------------

def scale_value(ch: AIChannel, volts: float) -> float:
    """Volts -> the channel's unit, by its scale law (see AIChannel).

    NaN stays NaN (a channel with no reading). A log10 exponent too large for a
    float gives inf rather than an exception: a gauge reading a broken cable at
    +10 V must not take the poll thread down.
    """
    v = float(volts)
    if not math.isfinite(v):
        return float("nan")
    x = ch.slope * v + ch.offset
    if ch.law == "log10":
        try:
            return 10.0 ** x
        except OverflowError:
            return float("inf")
    return x


def is_scaled(ch: AIChannel) -> bool:
    """True when the scaled value differs from plain volts (then both are shown)."""
    return (ch.unit.strip() not in ("", "V") or ch.law != "linear"
            or ch.slope != 1.0 or ch.offset != 0.0)


def lamp_state(ch: AIChannel, scaled: float):
    """The channel's lamp: True (at or above), False (below), None (no lamp
    configured, or no reading to compare)."""
    threshold, value = float(ch.lamp_above), float(scaled)
    if math.isnan(threshold) or math.isnan(value):
        return None
    return bool(value >= threshold)      # +inf (gauge off scale) counts as above

def line_index(line) -> int:
    """'p0.4', 'P0.4', 'port0/line4', 'Dev1/port0/line4' or 4 -> 4."""
    if isinstance(line, bool):
        raise ValueError(f"not a digital line: {line!r}")
    if isinstance(line, int):
        if 0 <= line < len(DIO_LINES):
            return line
        raise ValueError(f"digital line index {line} out of range 0..{len(DIO_LINES) - 1}")
    s = str(line).strip().lower()
    if s.isdigit():
        return line_index(int(s))
    if "port" in s:
        parts = s.split("/")
        port = [p for p in parts if p.startswith("port")]
        ln = [p for p in parts if p.startswith("line")]
        if port and ln:
            s = f"p{port[-1][4:]}.{ln[-1][4:]}"
    if s in DIO_LINES:
        return DIO_LINES.index(s)
    raise ValueError(f"unknown digital line {line!r} (use p0.0..p0.7, p1.0..p1.3, p2.0)")


def line_id(index: int) -> str:
    """4 -> 'p0_4': the spelling used in describe ids (no dot inside an id)."""
    return DIO_LINES[index].replace(".", "_")


def daqmx_line(device: str, index: int) -> str:
    """4 -> 'Dev1/port0/line4' (the physical channel name DAQmx expects)."""
    port, ln = DIO_LINES[index][1:].split(".")
    return f"{device}/port{port}/line{ln}"
