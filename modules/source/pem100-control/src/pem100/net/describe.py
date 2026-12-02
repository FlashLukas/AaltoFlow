"""describe.py -- this service's self-description: what can be shown and driven.

The `describe` verb answers "what knobs do you have?" in a form generic enough
that a client can build a control panel for a module it has never heard of.

Two consumers, two projections of one source: the reconfigurable control screen
reads this manifest DIRECTLY (it wants buttons, their arguments, their danger
flags and the group/order layout hints), while scan-core projects it into
Settables and Gettables. Full contract: INSTRUMENT_MODULE_GUIDE.md section 6b.

THE RULE THAT KEEPS THIS HONEST: nothing here restates a value that lives
somewhere else. Every limit is looked up from cfg or from live status when the
manifest is built, never copied into a literal. A manifest that restates a limit
is a limit with two homes, and the wrong one does not announce itself -- it just
draws a slider with the wrong range.

The limits come from the config (config.Limits) and only change when
someone edits it. `revision` still
travels in every status frame as `describe_rev`, so a client notices an
edited envelope without polling the whole manifest.
"""

from __future__ import annotations

import json
import zlib

#: Bumped only if the descriptor FORMAT changes in a way clients must notice.
SCHEMA_VERSION = 1

def _p(id, label, kind, type, *, unit="", group="", order=0, value=None,
       min=None, max=None, step=None, decimals=None, options=None,
       writable=None, plottable=False, read_path=None, scale=None, set=None,
       settle=None, args=None, danger=False, help="", ramp=None):
    """One descriptor. See INSTRUMENT_MODULE_GUIDE.md for the field contract."""
    d = {
        "id": id, "label": label, "kind": kind, "type": type,
        "unit": unit, "group": group, "order": order,
        "writable": (kind == "control") if writable is None else writable,
        "plottable": plottable,
        "read_path": read_path,      # keys/indices into the status dict, or None
    }
    for k, v in (("value", value), ("min", min), ("max", max), ("step", step),
                 ("decimals", decimals), ("options", options), ("scale", scale),
                 ("set", set), ("settle", settle), ("args", args), ("ramp", ramp),
                 ("help", help)):
        if v is not None and v != "":
            d[k] = v
    if danger:
        d["danger"] = True
    return d


def manifest_revision(manifest: dict) -> int:
    """A checksum over the parts of the manifest a client must react to.

    Derived, not hand-bumped -- a counter someone has to remember to increment
    is a counter that will eventually be wrong. `value` is excluded on purpose:
    it changes many times a second and travels in the status stream anyway, so
    including it would tell clients to re-fetch constantly and mean nothing.
    """
    skeleton = [
        {k: v for k, v in p.items() if k != "value"}
        for p in manifest.get("parameters", [])
    ]
    blob = json.dumps(skeleton, sort_keys=True, separators=(",", ":"))
    return zlib.crc32(blob.encode("utf-8"))


def read_path(status: dict, path):
    """Resolve a descriptor's `read_path` against a status dict.

    A list of keys rather than a dotted string, because channel names and ids
    can contain dots and a dotted path could not be split back apart. An int
    element indexes into a per-axis list.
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


def build_manifest(mod) -> dict:
    """The PEM-100: three settings a scan can drive, read back by the service.

    Settle rule for wavelength and retardation: `adopt_then_flag` on the
    TARGET ECHO plus `busy` (modulator.py, "HOW A SCAN KNOWS"): the target
    is stored with busy=True before the command is answered, and busy only
    clears after the worker wrote the value, READ IT BACK equal, and waited
    hardware.settle_s for the amplitude servo. The target is rounded to the
    controller's step (0.1 nm, 0.001 wave), hence `tol` of half a step plus
    a hair for float rounding. A scan that zips wavelength with the laser
    therefore waits for a confirmed, settled PEM at every point.
    """
    lim = mod.cfg.limits
    hw = mod.cfg.hardware
    busy_settle = {"policy": "adopt_then_flag", "flag_key": "busy", "invert": True}
    params = [
        _p("wavelength", "Wavelength", "control", "float", unit="nm",
           group="Modulator", order=10, decimals=1, step=0.1, plottable=True,
           min=lim.wavelength_min_nm, max=lim.wavelength_max_nm,
           read_path=["wavelength_nm"],
           set={"verb": "set_wavelength", "arg": "wavelength_nm"},
           settle=dict(busy_settle, setpoint_key="wavelength_target_nm", tol=0.051),
           help="Optical wavelength the controller computes the retardation for, "
                "in nm (0.1 nm steps). Set it to the wavelength of the light "
                "going through the PEM; in a wavelength scan zip it with the "
                "laser. The reading is the controller's setting read back over "
                "RS-232 (refreshed about once a second), not a measurement of "
                "the light."),
        _p("retardation", "Retardation", "control", "float", unit="waves",
           group="Modulator", order=20, decimals=3, step=0.001, plottable=True,
           min=lim.retardation_min_waves, max=lim.retardation_max_waves,
           read_path=["retardation_waves"],
           set={"verb": "set_retardation", "arg": "retardation_waves"},
           settle=dict(busy_settle, setpoint_key="retardation_target_waves", tol=0.00051),
           help="Peak retardation amplitude of the modulation, in waves "
                "(0.25 = quarter wave, 0.5 = half wave; 0.001 steps). For MOKE "
                "the lab uses 0.383 waves (2.405 rad), where the Bessel "
                "function J0 is zero, so the DC signal carries no "
                "modulation-dependent offset. Read back from the controller."),
        _p("inhibit", "Inhibit", "control", "bool", group="Modulator", order=30,
           read_path=["inhibited"],
           set={"verb": "set_inhibit", "arg": "inhibited"},
           settle={"policy": "echoes", "key": "inhibited"},
           help="True = modulation stopped (the controller's INHIBIT), False = "
                "the PEM modulates. Read back from the controller where it can "
                "report it; otherwise the state last set from here "
                "(see 'Inhibit read back')."),

        _p("follow", "Follow the laser", "control", "bool", group="Follow", order=40,
           read_path=["follow_enabled"],
           set={"verb": "set_follow", "arg": "on"},
           settle={"policy": "echoes", "key": "follow_enabled"},
           help=f"True = this PEM sets its own wavelength to the laser's: it "
                f"listens to {mod.cfg.follow.source} (formula "
                f"{mod.cfg.follow.formula}) and follows every change larger than "
                f"{mod.cfg.follow.tolerance_nm:g} nm; it is there and settled about "
                f"1-1.5 s after the laser. A wavelength set here by hand stays "
                f"until the laser changes again. For the panel and manual use: a "
                f"SCAN does not wait for following -- in a scan put the PEM "
                f"wavelength in a zip axis with the laser, so the scan waits for "
                f"the PEM's own settle at every point"),
        _p("follow_laser_nm", "Laser wavelength heard", "indicator", "float", unit="nm",
           group="Follow", order=41, decimals=1, read_path=["follow_laser_nm"],
           help="The wavelength the PEM follows, in nm: the followed laser "
                "line's value as its status reports it (the RF driver's "
                "read-back), through the follow formula. Not a measurement of "
                "the light. NaN when not following or not heard yet."),
        _p("follow_error", "Follow problem", "indicator", "string", group="Follow",
           order=43, read_path=["follow_error"],
           help="Empty while following works. Otherwise why not: the laser "
                "service cannot be found (start this service from Mission "
                "Control, or give follow.endpoint), the status has no such "
                "value, or the formula failed."),
        _p("follow_ok", "Following: PEM there", "indicator", "bool", group="Follow",
           order=42, read_path=["follow_ok"],
           help="True when following is on, the laser was heard lately, and the "
                "PEM is set to the laser's wavelength, confirmed and settled. "
                "False while the PEM is still getting there, or when the laser "
                "is silent or at a wavelength outside this PEM's limits."),
        _p("retardation_rad", "Retardation (rad)", "indicator", "float",
           unit="rad", group="Modulator", order=25, decimals=3,
           read_path=["retardation_rad"],
           help="The same retardation amplitude in radians (2 pi x waves): the "
                "argument of the Bessel functions J0, J1, J2 that weight the DC, "
                "1f and 2f signals. 2.405 rad is the first zero of J0. Derived "
                "from the read-back value."),
        _p("busy", "Settling", "indicator", "bool", group="Status", order=1,
           read_path=["busy"],
           help="True while a new setting is queued, being written to the "
                f"controller, read back, or settling (about {hw.settle_s:g} s "
                "after the read-back). A scan waits for it to be False."),
        _p("connected", "Connected", "indicator", "bool", group="Status",
           order=2, read_path=["connected"],
           help="True while the service has the controller's serial port open."),
        _p("inhibit_readable", "Inhibit read back", "indicator", "bool",
           group="Status", order=3, read_path=["inhibit_readable"],
           help="True when the controller reports its inhibit state; False when "
                "'Inhibit' shows the state last set from this service."),
        _p("hw_error", "Hardware error", "indicator", "string", group="Status",
           order=4, read_path=["hw_error"],
           help="Empty when the last serial read worked. Otherwise what failed "
                "(timeout, garbled reply): the values shown are the last good "
                "ones, not fresh. A scan pauses while this is set."),
        _p("fault", "Fault", "indicator", "string", group="Status", order=5,
           read_path=["fault"],
           help="Empty when every setting was confirmed. Otherwise a set the "
                "controller did not confirm after several tries: the PEM is "
                "not where it was asked to be. Cleared by the next confirmed set."),
        _p("idn", "Instrument", "indicator", "string", group="Status", order=6,
           read_path=["idn"],
           help="Which controller this is and on which serial port."),
    ]
    manifest = {"schema": SCHEMA_VERSION, "module": "pem100",
                "label": "Photoelastic modulator", "parameters": params}
    manifest["revision"] = manifest_revision(manifest)
    return manifest
