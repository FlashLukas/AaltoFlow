"""describe.py -- this service's self-description: what can be shown and driven.

The `describe` verb answers "what knobs do you have?" in a form generic enough
that a client can build a control panel for a module it has never heard of, and
scan-core can turn into Settables / Gettables / actions. Full contract:
INSTRUMENT_MODULE_GUIDE.md section 6b.

THE RULE THAT KEEPS THIS HONEST: nothing here restates a value that lives
somewhere else. Every limit is looked up from cfg or from the brain's live
state when the manifest is built, never copied into a literal.

DYNAMIC LIMITS: the wavelength range of every line IS the active AOTF crystal's
range (VIS-nIR, nIR2 or IR -- one RF driver, one crystal at a time). Switching
the crystal changes min/max of 8 wavelength controls, so `revision` (a CRC over
the manifest without values) moves and every status frame's `describe_rev`
tells clients to re-fetch. With AUTO CRYSTAL (filters.auto_switch, default on,
2026-12-02) the limits are the span of the whole crystal table instead -- a
set outside the active crystal selects the one that covers it -- so a scan
validated against them is not clamped at a crystal edge.

SETTLE AFTER A CRYSTAL SWITCH: the light is not usable for
filters.switch_settle_s after a switch. A wavelength (and the crystal) settles
with adopt_then_flag: the READ-BACK register must echo the request (so a stale
frame from before the command cannot pass, gotcha #2) AND the switch's settle
must be over. The brain starts that clock in the same lock section that
re-sends the lines, so no frame shows the new wavelength with "settled"
(gotchas #17/#28). With no switch the flag is simply True: as fast as before.

SAFETY: switching emission on is an ACTION flagged `danger` (a control panel
asks before firing it). It is not a sweepable control on purpose: nobody
should scan a class 4 laser's emission as an axis. A scan routine can still run
it (its `wait` block waits until the laser REPORTS emission).
"""

from __future__ import annotations

import json
import zlib

from ..config import N_LINES
from ..laser import EMISSION_STATES, OVERLAP_RULES

#: Bumped only if the descriptor FORMAT changes in a way clients must notice.
SCHEMA_VERSION = 1


def _p(id, label, kind, type, *, unit="", group="", order=0, value=None,
       min=None, max=None, step=None, decimals=None, options=None,
       writable=None, plottable=False, read_path=None, scale=None, set=None,
       settle=None, args=None, wait=None, danger=False, help="", bits=None,
       ramp=None, timeout_s=None):
    """One descriptor. See INSTRUMENT_MODULE_GUIDE.md for the field contract.

    `type` (and an indicator's min/max/bits) also tells scan-core how to STORE
    the value (developer notes 4b): an indicator's min/max/bits are a promise
    the instrument cannot break, so they are only given where that is true."""
    d = {
        "id": id, "label": label, "kind": kind, "type": type,
        "unit": unit, "group": group, "order": order,
        "writable": (kind == "control") if writable is None else writable,
        "plottable": plottable,
        "read_path": read_path,      # keys/indices into the status dict, or None
    }
    for k, v in (("value", value), ("min", min), ("max", max), ("step", step),
                 ("decimals", decimals), ("options", options), ("scale", scale),
                 ("set", set), ("settle", settle), ("args", args),
                 ("wait", wait), ("help", help), ("bits", bits), ("ramp", ramp),
                 ("timeout_s", timeout_s)):
        if v is not None and v != "":
            d[k] = v
    if danger:
        d["danger"] = True
    return d


def manifest_revision(manifest: dict) -> int:
    """A checksum over the parts of the manifest a client must react to.

    Derived, not hand-bumped -- a counter someone has to remember to increment
    is a counter that will eventually be wrong. `value` is excluded on purpose:
    it changes all the time and travels in the status stream anyway.
    """
    skeleton = [
        {k: v for k, v in p.items() if k != "value"}
        for p in manifest.get("parameters", [])
    ]
    blob = json.dumps(skeleton, sort_keys=True, separators=(",", ":"))
    return zlib.crc32(blob.encode("utf-8"))


def read_path(status: dict, path):
    """Resolve a descriptor's `read_path` against a status dict.

    A list of keys rather than a dotted string; an int element indexes into a
    per-line list (index 0 = line 1).
    """
    if not path:
        return None
    cur = status
    for key in path:
        if isinstance(key, int) and isinstance(cur, (list, tuple)):
            if not -len(cur) <= key < len(cur):
                return None
            cur = cur[key]
            continue
        if not isinstance(cur, dict) or key not in cur:
            return None
        cur = cur[key]
    return cur


#: The sweep pace a client is offered first (nm/s): 5 nm/s crosses a 50 nm
#: feature in 10 s -- slow enough for a lock-in at a few ms time constant.
SWEEP_RATE_DEFAULT_NM_PER_S = 5.0


def _settle_timeout_s(laser) -> float:
    """How long a scan may wait for a wavelength / crystal set: the usual
    60 s, and always well beyond the settle after a crystal switch."""
    return max(60.0, float(laser.cfg.filters.switch_settle_s) + 30.0)


def _line_params(laser, n: int) -> list[dict]:
    """Wavelength + amplitude controls of line n (1-based), expanded FLAT so a
    panel can place one and scan-core can sweep one (guide section 6b)."""
    lo, hi = laser.wavelength_limits()
    a_lo, a_hi = laser.wavelength_range()
    if laser.crystal_pinned():
        where = (f"Crystal {laser.active_filter()} is PINNED (crystal_index): "
                 f"only {lo:g}..{hi:g} nm, a wavelength outside it is refused "
                 f"until the pin is released.")
    elif laser.auto_crystal():
        if laser.overlap_rule() == "switch_at":
            rule = ("Where two crystals overlap, the crystal is fixed by the "
                    "crossover (" + ", ".join(f"{a}/{b} at {x:g} nm"
                                              for a, b, x in laser.crossovers()) + ").")
        else:
            rule = "Where two crystals overlap, the active one is kept."
        where = (f"Any wavelength of the crystal table ({lo:g}..{hi:g} nm): "
                 f"outside the active crystal ({laser.active_filter()}, "
                 f"{a_lo:g}..{a_hi:g} nm) a set selects the crystal that covers "
                 f"it, and the light counts as settled "
                 f"{float(laser.cfg.filters.switch_settle_s):g} s later. {rule} "
                 f"A gap between crystals is clamped.")
    else:
        where = f"Limited to the active crystal ({laser.active_filter()}, {lo:g}..{hi:g} nm)."

    lim = laser.cfg.limits
    r_lo, r_hi = laser.ramp_rate_limits()
    i = n - 1
    group = "Line 1 (scan)" if n == 1 else f"Line {n}"
    return [
        # Settle = the driver's wavelength register READ BACK equals the
        # command (the AOTF itself retunes in microseconds: only the RF
        # frequency changes) AND the settle after a crystal switch is over
        # (wavelength_settled[i], the same flag per line: the `index` applies
        # to both keys). Tolerance: the register stores whole picometres.
        _p(f"wavelength_{n}", f"Line {n} wavelength", "control", "float",
           unit="nm", group=group, order=10 * n, decimals=3, step=1.0,
           plottable=(n == 1), min=lo, max=hi,
           read_path=["wavelength_nm", i],
           set={"verb": "set_wavelength", "arg": "wavelength_nm",
                "extra": {"line": n}},
           settle={"policy": "adopt_then_flag", "setpoint_key": "wavelength_nm",
                   "flag_key": "wavelength_settled", "index": i, "tol": 0.002},
           timeout_s=_settle_timeout_s(laser),
           # A CONTINUOUS SWEEP for fly scans (2026-10-10; guide 6b,
           # "Ramps"): the SERVICE walks this line's wavelength register
           # (softramp.py) and records every value it sent; the fly scan bins
           # by that COMMANDED wavelength (the AOTF follows its RF frequency
           # in microseconds). One sweep at a time over all lines; the record
           # holds all 8 lines in one group, the unswept ones forward-filled.
           ramp={"kind": "software",
                 "start": {"verb": "ramp_wavelength",
                           "args": {"to": "wavelength_nm", "rate": "rate_nm_per_s"},
                           "extra": {"line": n}},
                 "stop": {"verb": "ramp_stop"},
                 "rate": {"unit": "nm/s", "min": r_lo, "max": r_hi,
                          "default": max(r_lo, min(r_hi, SWEEP_RATE_DEFAULT_NM_PER_S))},
                 "readback": {"stream": {"group": "ramp", "channel": f"wavelength_{n}"},
                              "measured": False},
                 "done": {"key": "ramping", "id_key": "ramp_id"}},
           help=f"Wavelength of AOTF line {n} in nm, as the RF driver reads it "
                f"back. " + where),
        _p(f"amplitude_{n}", f"Line {n} amplitude", "control", "float",
           unit="%", group=group, order=10 * n + 1, decimals=1, step=1.0,
           plottable=(n == 1), min=0.0, max=lim.amplitude_max_pct,
           read_path=["amplitude_pct", i],
           set={"verb": "set_amplitude", "arg": "amplitude_pct",
                "extra": {"line": n}},
           settle={"policy": "echoes", "key": "amplitude_pct", "index": i,
                   "tol": 0.051},
           help="RF amplitude of this AOTF channel; 0 % = line off. The "
                "diffraction efficiency saturates, so more is not always more light."),
    ]


def build_manifest(laser) -> dict:
    """The SuperK EXTREME + SELECT: a set-and-forget source with safety actions."""
    lim = laser.cfg.limits
    params = [
        # ---- laser -------------------------------------------------------
        # Action ids ARE the verbs (a control panel and scan-core send the id).
        _p("emission_on", "Emission ON", "action", "action", group="Laser",
           order=1, danger=True,
           wait={"ready": {"policy": "flag_only", "key": "emission_on"},
                 "timeout_s": 60},
           help="CLASS 4 LASER. Refused while the interlock is not OK. Finished "
                "when the laser reports emission."),
        _p("emission_off", "Emission OFF", "action", "action", group="Laser",
           order=2,
           wait={"ready": {"policy": "flag_only", "key": "emission_on",
                           "invert": True},
                 "timeout_s": 30},
           help="Switch the laser emission off. Finished when the laser reports "
                "emission off."),
        _p("reset_interlock", "Reset interlock", "action", "action",
           group="Laser", order=3, wait={"ready": {"policy": "immediate"}},
           help="Acknowledge a closed interlock. Does not switch emission on."),
        _p("power", "Power level", "control", "float", unit="%", group="Laser",
           order=10, decimals=1, step=1.0, plottable=True,
           min=lim.power_min_pct, max=lim.power_max_pct,
           read_path=["power_pct"],
           set={"verb": "set_power", "arg": "power_pct"},
           settle={"policy": "echoes", "key": "power_pct", "tol": 0.051},
           help="EXTREME power level. The ceiling is limits.power_max_pct in the "
                ".ini, deliberately below 100 %."),
        _p("emission", "Emission", "indicator", "bool", group="Laser", order=20,
           read_path=["emission_on"],
           help="True while the laser is emitting light (as reported by the laser)."),
        # an enum, not a string: the brain produces only these values
        # (laser.EMISSION_STATES), so scan-core can store a 1-byte code
        _p("emission_state", "Emission state", "indicator", "enum",
           group="Laser", order=21, options=list(EMISSION_STATES),
           read_path=["emission_state"],
           help="Emission state as the laser reports it: off, starting, on, "
                "interlock or error."),
        _p("emission_guarded", "Lost-client guard", "indicator", "bool",
           group="Laser", order=22, read_path=["emission_guarded"],
           help="True while a remote GUI owns the emission: if it falls silent "
                "for hardware.client_timeout_s the service switches emission "
                "off. Emission switched on by a scan routine is not guarded."),
        _p("interlock_ok", "Interlock OK", "indicator", "bool", group="Laser",
           order=22, read_path=["interlock_ok"],
           help="True when the interlock circuit is closed and emission is allowed."),
        _p("interlock", "Interlock", "indicator", "string", group="Laser",
           order=23, read_path=["interlock"],
           help="Interlock state as text, for the log and panels (see Interlock OK)."),
        _p("inlet_temp", "Inlet temperature", "indicator", "float", unit="C",
           group="Laser", order=24, decimals=1, plottable=True,
           read_path=["inlet_temp_C"],
           help="Inlet temperature reported by the laser, in deg C. Live status value."),

        # ---- AOTF --------------------------------------------------------
        _p("rf", "AOTF RF", "control", "bool", group="Filter", order=1,
           read_path=["rf_on"],
           set={"verb": "set_rf", "arg": "on"},
           # the driver must REPORT the new state (echo), and after an
           # off->on the light must be there plus hardware.light_holdoff_s
           # (light_settled; 2026-12-04). Switching on is settling, not a
           # fault, so a scan routine's "RF on" waits here instead of failing.
           settle={"policy": "adopt_then_flag", "setpoint_key": "rf_on",
                   "flag_key": "light_settled"},
           timeout_s=float(laser.cfg.hardware.light_start_timeout_s) + 30.0,
           help="RF drive of the active crystal. Off = no line comes out. "
                "Switching it on settles when the driver reports RF on and "
                "the light has had hardware.light_holdoff_s to settle."),
        _p("filter", "Crystal", "control", "enum", group="Filter", order=2,
           options=laser.filter_names(), read_path=["filter"],
           set={"verb": "set_filter", "arg": "filter"},
           # An enum control is a scan-core settable (exact match). Settled =
           # the crystal is echoed AND the light has had
           # filters.switch_settle_s since the switch (both scalar keys).
           settle={"policy": "adopt_then_flag", "setpoint_key": "filter",
                   "flag_key": "crystal_settled"},
           timeout_s=_settle_timeout_s(laser),
           help="Which AOTF crystal the single RF driver drives. Changes the "
                "wavelength limits of every line. A crystal in the other SELECT "
                "housing needs the RF cable moved by hand (refused otherwise). "
                "With auto crystal on, a line wavelength outside it selects "
                "another crystal by itself. A plain choice here does NOT pin "
                "the crystal (auto crystal keeps working) and ends a "
                "crystal_index pin; to hold a crystal through a scan use "
                "Crystal index."),
        # THE SCAN-FRIENDLY CRYSTAL CHOICE (2026-12-02): the same selection as
        # an INT (0..n-1), so a scan can sweep it as a plain numeric axis
        # (outer crystal x inner wavelength) as well as set it as a condition
        # or in a routine. Unlike `filter` it PINS the crystal: auto crystal
        # is suspended and a wavelength it does not cover is refused -- a
        # point can never land on another crystal than the one in the file.
        # Settle exactly like `filter`: the index is ECHOED by the poll
        # snapshot (a stale frame cannot pass) AND the switch's settle is over.
        _p("crystal_index", "Crystal index", "control", "int", group="Filter",
           order=11, step=1, min=0, max=max(len(laser.filter_names()) - 1, 0),
           read_path=["crystal_index"],
           set={"verb": "set_crystal_index", "arg": "index"},
           settle={"policy": "adopt_then_flag", "setpoint_key": "crystal_index",
                   "flag_key": "crystal_settled"},
           timeout_s=_settle_timeout_s(laser),
           help="Active AOTF crystal as a number in the filter table ("
                + ", ".join(f"{k} = {n} {a:g}-{b:g} nm" for k, (n, (a, b)) in
                            enumerate(zip(laser.filter_names(), laser.crystal_table())))
                + "). SETTING it selects that crystal and PINS it: auto crystal "
                "is suspended, a line wavelength the crystal covers (overlap "
                "included) is set on it and one it does not cover is REFUSED, "
                "until Release crystal. Use it to measure each crystal's full "
                "range, e.g. a zip axis crystal_index 0,0,..,1,1 with "
                "wavelength 500..900, 800..1300."),
        _p("crystal_pinned", "Crystal pinned", "indicator", "bool",
           group="Filter", order=12, read_path=["crystal_pinned"],
           help="True while the crystal is pinned by a Crystal index set: auto "
                "crystal is suspended and wavelengths outside the crystal are "
                "refused. A state of the service, not a reading of the laser."),
        _p("release_crystal", "Release crystal", "action", "action",
           group="Filter", order=13, wait={"ready": {"policy": "immediate"}},
           help="End a Crystal index pin: the crystal stays as it is and auto "
                "crystal works again. Writes nothing to the laser. Put it in an "
                "after_scan routine of a scan that set Crystal index."),
        # The OVERLAP RULE (2026-12-02, Lukas: "allow to select option"),
        # settable live by an operator holding control (filters is not a
        # protected config group). Echo settle on the service's own value.
        _p("crystal_overlap", "Overlap rule", "control", "enum", group="Filter",
           order=14, options=list(OVERLAP_RULES), read_path=["overlap"],
           set={"verb": "set_overlap", "arg": "overlap"},
           settle={"policy": "echoes", "key": "overlap"},
           help="Which crystal auto crystal uses where two crystals overlap: "
                "'keep' = the active crystal stays while it covers the "
                "wavelength (fewest switches); 'switch_at' = a fixed crossover "
                "at Switch wavelength (below it the lower crystal, at or above "
                "it the upper one), for a pair whose overlap does not contain "
                "it the middle of their overlap. Applies to the next set; "
                "suspended while the crystal is pinned."),
        _p("switch_wavelength", "Switch wavelength", "control", "float",
           unit="nm", group="Filter", order=15, decimals=1, step=1.0,
           min=laser.table_span()[0], max=laser.table_span()[1],
           read_path=["switch_nm"],
           set={"verb": "set_overlap", "arg": "switch_nm"},
           settle={"policy": "echoes", "key": "switch_nm", "tol": 1e-6},
           help="Crossover wavelength in nm of the 'switch_at' overlap rule "
                "(default 828 nm, the old MO program's): a line set below it "
                "uses the lower crystal, at or above it the upper one. Only "
                "used with Overlap rule = switch_at."),
        _p("auto_crystal", "Auto crystal", "indicator", "bool", group="Filter",
           order=8, read_path=["auto_crystal"],
           help="True when filters.auto_switch is on: a line wavelength outside "
                "the active crystal selects the crystal that covers it (set in "
                "Settings > Filters)."),
        _p("crystal_settled", "Crystal settled", "indicator", "bool",
           group="Filter", order=9, read_path=["crystal_settled"],
           help="False for filters.switch_settle_s after a crystal switch, while "
                "the light is not yet usable; True otherwise. A clock in the "
                "service, not a reading of the laser."),
        _p("switch_remaining", "Settle remaining", "indicator", "float",
           unit="s", group="Filter", order=10, decimals=1,
           read_path=["switch_remaining_s"],
           help="Seconds left of the settle after the last crystal switch "
                "(0 = settled). Live status value."),
        _p("filter_min", "Crystal min", "indicator", "float", unit="nm",
           group="Filter", order=3, decimals=1, read_path=["filter_min_nm"],
           help="Shortest wavelength the active crystal can select."),
        _p("filter_max", "Crystal max", "indicator", "float", unit="nm",
           group="Filter", order=4, decimals=1, read_path=["filter_max_nm"],
           help="Longest wavelength the active crystal can select."),
        # bits 8: the driver's "connected crystal" register is ONE byte
        # (nktp.read_crystal reads it with _r8), so 0..255 is everything it
        # can report -- a promise the hardware keeps, not a guess at NKT's
        # numbering (which a firmware might extend).
        _p("crystal_no", "Connected crystal", "indicator", "int",
           group="Filter", order=5, read_path=["crystal"], bits=8,
           help="NKT's number of the crystal the RF driver reaches, READ from "
                "the driver (1, 2 = the SELECT with the lower bus address, "
                "3, 4 = the other; 0 = none)."),
        # the sweep's stop is a SAFETY verb (a viewer may send it), and every
        # safety verb is also an action, so the suite's Control tab offers it
        _p("ramp_stop", "Stop sweep", "action", "action", group="Filter", order=7,
           wait={"ready": {"policy": "immediate"}},
           help="End a wavelength sweep (ramp_wavelength) where it is. The "
                "verb returns once no further step will be written."),
        _p("ramping", "Sweeping", "indicator", "bool", group="Filter", order=6,
           read_path=["ramping"],
           help="True while a wavelength sweep (ramp_wavelength) walks a line."),
        _p("crystal_temp", "Crystal temperature", "indicator", "float",
           unit="C", group="Filter", order=5, decimals=1, plottable=True,
           read_path=["crystal_temp_C"],
           help="Temperature of the active AOTF crystal, in deg C. Live status value."),
    ]
    for n in range(1, N_LINES + 1):
        params += _line_params(laser, n)
    params += [
        _p("connected", "Connected", "indicator", "bool", group="Status",
           order=1, read_path=["connected"],
           help="True while the service has a working link to the laser."),
        _p("idn", "Instrument", "indicator", "string", group="Status", order=2,
           read_path=["idn"],
           help="Identification string the instrument reports."),
        _p("hw_error", "Hardware error", "indicator", "string", group="Status",
           order=3, read_path=["hw_error"],
           help="Last hardware error text; empty when all is well."),
        _p("fault", "Light fault", "indicator", "string", group="Status",
           order=4, read_path=["fault"],
           help="Empty while the light is there as requested. Otherwise why it "
                "is not: the light was there and went away without a command "
                "(the laser paused emission to recalibrate, or stopped by "
                "itself), or came back less than hardware.light_holdoff_s "
                "ago, or a switch-on did not bring light within "
                "hardware.light_start_timeout_s. A scan pauses while this is "
                "set and measures the point again; it clears by itself. A "
                "switch-on still under way is NOT a fault (see Light settled)."),
        _p("light_settled", "Light settled", "indicator", "bool", group="Status",
           order=5, read_path=["light_settled"],
           help="False from a commanded switch-on (emission on, RF on, a "
                "crystal switch) until the light is there and has had "
                "hardware.light_holdoff_s to settle; True otherwise, also when "
                "no light is wanted. Live status value."),
    ]
    manifest = {"schema": SCHEMA_VERSION, "module": "superk",
                "label": "Supercontinuum laser", "parameters": params}
    manifest["revision"] = manifest_revision(manifest)
    return manifest
