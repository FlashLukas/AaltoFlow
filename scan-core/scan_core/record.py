"""
record.py -- the `record` routine step: a FRESH reading kept in the data file.

Why (Lukas, 2026-12-02, the magneto-optical spectrometer): at every wavelength
the old program measured a DARK CURRENT -- laser RF off, wait 1 s, read the
lock-ins' DC level, RF on, wait 1 s, then sweep the field. A routine could
already switch the RF and wait; it could not keep a READING. Now it can:

    {when: each_sweep, axis: field, edge: start, action: call, args: {steps: [
        {set: {superk.rf: 0}}, {delay: {seconds: 1}},
        {record: {detectors: [signaloc_kerr.dc, signaloc_far.dc], name: dark}},
        {set: {superk.rf: 1}}, {delay: {seconds: 1}}]}}

THE READING is taken exactly as a scan point takes its detectors: every
acquire group involved is TRIGGERED, then WAITED for, then read (never the
status cache -- that would be the previous acquisition, gotchas #2 / #17),
and the instruments are checked for faults before and after the read. Only
SCALAR numbers (float, int, bool) at first: an array detector would need its
own axes in the file, and text has no NaN to mean "not measured".

WHERE IT GOES: one data variable per detector, `<detector>_<name>` (the
suffix convention of `<det>_measured`, `<det>_n`), float64, NaN = not
recorded. Its dims follow the moment of the routine:

    before_scan / after_scan     ()                      one value
    each_sweep {axis A}          the scan dims OUTSIDE A  one value per sweep of A
                                 (dims[:index of A])      ("per wavelength" when the
                                                          field is the inner axis)
    before_point / after_point   every scan dim          one value per point

Not at every_n_points (its firings fall on no dimension of the file) nor
before_axis / after_axis (they fire on the way into the next point, so which
cell they belong to is ambiguous). Not with an AVERAGED repeat among the
record's dims (the repeat is not a dimension of the file).

The cell is the index of the point the routine fires at (zig-zag already
applied), cut to the record's dims -- so zig-zag, the scout's visits and a
fly scan's rows all land in the right cell. A point measured AGAIN after a
fault pause records again into the SAME cell (the value is overwritten, never
duplicated). An aborted scan keeps what was recorded; the rest stays NaN.

Attributes on each variable: units (the detector's), long_name,
`routine_record` = the name, `record_of` = the detector, `record_moment`,
and for each_sweep `record_axis` / `record_edge` / `record_every`.
"""

from __future__ import annotations

import re

import numpy as np

#: The moments a record step can run at (hooks.STEP_MOMENTS).
RECORD_MOMENTS = ("before_scan", "after_scan", "before_point", "after_point",
                  "each_sweep")

#: The suffix the variable gets when the step names none.
DEFAULT_NAME = "record"

#: A name is a suffix of a netCDF variable name: letters, digits, underscore.
NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

#: The kinds of value a record can keep (storage.py kinds).
RECORDABLE_KINDS = ("float", "int", "bool")

#: Variable-name suffixes the engine itself gives a detector (a complex pair,
#: a fly pixel's count and spread, a detector that is also an axis).
_DET_SUFFIXES = ("", "_real", "_imag", "_n", "_std", "_measured")


def record_name(spec) -> str:
    """The suffix of this step's variables ("dark")."""
    name = spec.get("name") if isinstance(spec, dict) else None
    return DEFAULT_NAME if name in (None, "") else str(name)


def var_name(det: str, name: str) -> str:
    """`<detector>_<name>`, e.g. signaloc_kerr.dc_dark."""
    return f"{det}_{name}"


def unrecordable(p) -> str | None:
    """Why parameter `p` cannot be recorded, or None when it can."""
    if p is None:
        return "is not a parameter here (is its module connected?)"
    if not hasattr(p, "get"):
        return "cannot be read"
    if getattr(p, "axes", None):
        return ("is an ARRAY detector (a trace or an image); a record step keeps "
                "one number per firing -- record it as a scan detector instead")
    dtype = getattr(p, "dtype", "float")
    if dtype in ("complex", "text", "enum", "string"):
        return (f"is {dtype}, not a plain number; a record step keeps float, "
                f"int or bool readings only")
    try:
        from .storage import storage_of
        kind = storage_of(p).kind
    except Exception:
        kind = "float"
    if kind not in RECORDABLE_KINDS:
        return (f"is stored as {kind}; a record step keeps float, int or bool "
                f"readings only")
    return None


def recordable(registry) -> list:
    """Every parameter a record step can read, detectors first (the builder's
    list)."""
    if registry is None:
        return []
    out = [p for p in registry.gettables() if unrecordable(p) is None]
    out += [p for p in registry.settables() if unrecordable(p) is None]
    return out


def step_problems(spec: dict, registry=None) -> list[str]:
    """What is wrong with one record step on its own ([] = fine). The checks
    that need the whole scan (dims, name clashes) are in validate()."""
    errs: list[str] = []
    dets = spec.get("detectors")
    if "detectors" in spec:
        if not isinstance(dets, list) or not dets \
                or not all(isinstance(d, str) and d for d in dets):
            errs.append("record: detectors must be a list of one or more "
                        "parameter ids")
        else:
            if len(set(dets)) != len(dets):
                errs.append("record: a detector is listed twice")
            if registry is not None:
                for d in dets:
                    why = unrecordable(registry.get(d))
                    if why:
                        errs.append(f"record: '{d}' {why}")
    if "name" in spec:
        name = spec["name"]
        if not isinstance(name, str) or not NAME_RE.match(name):
            errs.append(f"record: name {name!r} must be letters, digits and _ "
                        f"(not starting with a digit), e.g. dark -- it becomes "
                        f"the end of a variable name")
    return errs


def _record_hooks(hooks):
    """(hook, spec) for every record step in these hooks, in order."""
    from .hooks import routine_steps
    for h in hooks or []:
        if not isinstance(h, dict):
            continue
        name = h.get("action")
        if name == "record":
            args = {"steps": [{"record": h.get("args") or {}}]}
        elif name == "call":
            args = h.get("args") or {}
        else:
            continue
        try:
            steps = routine_steps(args)
        except ValueError:
            continue                       # reported by recipe.validate
        for kind, spec, *_ in steps:
            if kind == "record" and isinstance(spec, dict):
                yield h, spec


def has_records(hooks) -> bool:
    return any(True for _ in _record_hooks(hooks))


def plan(recipe, dims, registry=None) -> tuple[list[dict], list[str]]:
    """Every variable the record steps of `recipe` will fill, and the problems.

    Each entry: {var, det, name, k (how many leading scan dims), dims (their
    names), hook}. `dims` = the compiled dims of the scan.
    """
    from .hooks import describe_trigger
    from .repeat import average_index
    dim_names = [d.name for d in dims]
    avg = average_index(dims)
    entries, errs = [], []
    for h, spec in _record_hooks(getattr(recipe, "hooks", None)):
        when = h.get("when")
        where = f"{describe_trigger(h)} routine"
        if when in ("before_scan", "after_scan"):
            k = 0
        elif when in ("before_point", "after_point"):
            k = len(dims)
        elif when == "each_sweep":
            if h.get("axis") not in dim_names:
                continue                   # reported by recipe.validate
            k = dim_names.index(h.get("axis"))
        else:
            continue                       # refused by step_problems (moment)
        if avg is not None and avg < k:
            errs.append(f"{where}: record cannot keep a value per "
                        f"'{dims[avg].name}', an AVERAGED repeat (it is not a "
                        f"dimension of the file); record at an axis outside it, "
                        f"or keep the repeats (mode keep)")
            continue
        dets = spec.get("detectors")
        if not isinstance(dets, list):
            continue
        name = record_name(spec)
        for det in dets:
            if not isinstance(det, str):
                continue
            entries.append({"var": var_name(det, name), "det": det, "name": name,
                            "k": k, "dims": dim_names[:k], "hook": h})
    return entries, errs


def validate(recipe, registry) -> list[str]:
    """The record steps against the whole scan: each variable must get a name
    of its own in the data file."""
    try:
        compiled = recipe.compile(registry)
    except Exception:
        return []                          # the compile check reports it
    entries, errs = plan(recipe, compiled.dims, registry)
    if not entries:
        return errs
    taken: dict[str, str] = {}
    for d in compiled.dims:
        taken[d.name] = f"the scan dimension '{d.name}'"
        taken[f"{d.name}_segment"] = taken[f"{d.name}_direction"] = \
            f"the segment record of '{d.name}'"
        for pid, _ in d.params:
            taken.setdefault(pid, f"the axis parameter '{pid}'")
    for pid in getattr(recipe, "fixed", None) or {}:
        taken.setdefault(pid, f"the condition '{pid}'")
    for det in compiled.detectors:
        for suf in _DET_SUFFIXES:
            taken.setdefault(det + suf, f"the scan's detector '{det}'")
        for ax in getattr(registry.get(det), "axes", None) or []:
            taken.setdefault(ax.name, f"the detector axis '{ax.name}'")
    if getattr(recipe, "scout", None):
        taken.setdefault("scan_mask", "the scout's mask")
    seen: set = set()
    for e in entries:
        v = e["var"]
        if v in seen:
            errs.append(f"record: '{v}' would be recorded twice -- give one of "
                        f"the record steps another name")
            continue
        seen.add(v)
        if v in taken:
            errs.append(f"record: the variable '{v}' has the same name as "
                        f"{taken[v]}; give the record step another name")
        elif v.startswith("mask_") and getattr(recipe, "scout", None):
            errs.append(f"record: the variable '{v}' could clash with the "
                        f"scout's variables; give the record step another name")
    return errs


def setup(recipe, compiled, registry, ctx) -> None:
    """Allocate every record variable (NaN) in ctx["ds_extra"]["vars"], so
    every dataset built from here on -- live, checkpoint, abort, the end --
    carries it; and ctx["records"] = {var: entry with its array} for take()."""
    entries, _ = plan(recipe, compiled.dims, registry)
    if not entries:
        return
    shape = tuple(compiled.shape)
    vars_ = ctx.setdefault("ds_extra", {}).setdefault("vars", {})
    records = ctx.setdefault("records", {})
    for e in entries:
        p = registry.get(e["det"])
        arr = np.full(shape[:e["k"]], np.nan)
        h = e["hook"]
        attrs = {"units": getattr(p, "unit", "") or "",
                 "long_name": f"{getattr(p, 'label', e['det']) or e['det']}, "
                              f"routine record '{e['name']}'",
                 "routine_record": e["name"], "record_of": e["det"],
                 "record_moment": str(h.get("when"))}
        if h.get("when") == "each_sweep":
            attrs.update(record_axis=str(h.get("axis")),
                         record_edge=str(h.get("edge") or "start"),
                         record_every=int(h.get("every") or 1))
        vars_[e["var"]] = (list(e["dims"]), arr, attrs)
        records[e["var"]] = {**e, "array": arr}


def take(ctx, spec) -> None:
    """Run one record step: trigger, wait, read every detector FRESH, then
    store the readings in their cells. Nothing is stored unless every reading
    succeeded and no instrument reported a fault."""
    from .errors import format_faults
    from .storage import storage_of
    registry = ctx["registry"]
    records = ctx.get("records")
    name = record_name(spec)
    dets = list(spec.get("detectors") or [])
    if records is None or any(var_name(d, name) not in records for d in dets):
        raise RuntimeError("record: this step only runs inside a scan the engine "
                           "has prepared for it (engine.run)")
    guard = ctx.get("guard")

    def check(when):
        faults = guard.faults() if guard is not None else []
        if faults:
            # at before_point the engine pauses and measures the point AGAIN
            # (this step included) once the fault clears; elsewhere on_error
            # decides
            raise RuntimeError(f"record '{name}' {when}: {format_faults(faults)}")

    # the same order as a scan point (engine._acquire_and_read): trigger every
    # group, then wait for every group -- they acquire concurrently, and
    # detectors sharing a group cost one acquisition
    groups, seen = [], set()
    for d in dets:
        a = getattr(registry.get(d), "acquire", None)
        if a is not None and a.group not in seen:
            seen.add(a.group)
            groups.append(a)
    for a in groups:
        a.trigger()
    for a in groups:
        a.wait()
    check("before the read")
    values = {}
    for d in dets:
        g = registry.get(d)
        v = storage_of(g).to_memory(g.get(), what=f"record '{name}' of {d}")
        values[d] = float(v)
    check("after the read")
    idx = tuple(int(i) for i in (ctx.get("index") or ()))
    parts = []
    for d, v in values.items():
        e = records[var_name(d, name)]
        cell = idx[:e["k"]]
        if len(cell) != e["k"]:
            raise RuntimeError(f"record '{name}': no current point to file "
                               f"{d} under")
        e["array"][cell] = v
        unit = getattr(registry.get(d), "unit", "") or ""
        parts.append(f"{d} = {v:g}{(' ' + unit) if unit else ''}")
    say = ctx.get("log_fn") or (lambda msg: None)
    label = ctx.get("hook_label") or ctx.get("moment") or ""
    say(f"{label + ': ' if label else ''}record {name}: " + ", ".join(parts))


def apply_to(ds, ctx) -> None:
    """Put the record variables into `ds` as they are NOW -- for a dataset
    built before the after-scan routine ran (its records come later)."""
    records = ctx.get("records")
    if ds is None or not records:
        return
    from .storage import COMPRESSION
    vars_ = (ctx.get("ds_extra") or {}).get("vars") or {}
    for var in records:
        if var in vars_:
            dims, vals, attrs = vars_[var]
            ds[var] = (list(dims), np.array(vals, copy=True), dict(attrs))
            ds[var].encoding.update(COMPRESSION)
