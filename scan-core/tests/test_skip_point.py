"""A setpoint the instrument cannot produce is left OUT, and the scan goes on.

MO PC, 2026-12-02: a 500..1200 nm scan in 21 points hit 815 nm, which lies
between the SuperK's two crystals (VIS/nIR up to 810 nm, nIR/IR from 830 nm).
superk refuses such a wavelength (nothing written) and, since then, marks the
reply "skip_point": true. Lukas: "change it so it warns and does not measure".
So that one point is stored as NOT measured (like a skip_if), listed in
`skipped_points`, a warning goes to the scan log -- and the rest is measured.
Any other refusal still ends the scan (test_error_keeps_points.py).
"""

from __future__ import annotations

import json
import math

import numpy as np
import pytest

from scan_core import Recipe, run
from scan_core.instrument import Instrument, InstrumentError
from scan_core.registry import Gettable, Registry, Settable


def _gap_error(v):
    err = InstrumentError(f"superk: set_wavelength refused: {v:g} nm lies in a gap")
    err.skip_point = True                  # what instrument.py sets for "skip_point"
    return err


def _registry(gap=(811.0, 829.0)):
    reg = Registry()
    state = {"wl": 500.0, "sets": []}

    def set_wl(v):
        if gap[0] <= v <= gap[1]:
            raise _gap_error(v)             # refused: the laser stays where it was
        state["wl"] = v
        state["sets"].append(v)
    reg.add(Settable("wl", "Wavelength", "nm", (500, 1400), set_wl, lambda: state["wl"]))
    reg.add(Gettable("det", "Detector", "V", lambda: state["wl"] / 1000.0))
    return reg, state


def test_a_point_the_instrument_cannot_produce_is_skipped_and_the_scan_goes_on():
    reg, state = _registry()
    logs = []
    recipe = Recipe(name="gap", axes=[{"type": "linear", "param": "wl",
                                       "start": 780, "stop": 850, "num": 3}],   # 780, 815, 850
                    detectors=["det"])
    ds = run(recipe, reg, on_log=logs.append)
    vals = ds["det"].values
    assert vals[0] == pytest.approx(0.780)
    assert math.isnan(vals[1])                          # 815 nm: NOT measured
    assert vals[2] == pytest.approx(0.850)              # ...and the scan went on
    assert state["sets"] == [780.0, 850.0]              # 815 was never applied
    assert json.loads(ds.attrs["skipped_points"]) == [[1]]
    assert ds.attrs["skipped_count"] == 1
    assert "stopped_by" not in ds.attrs or not str(ds.attrs["stopped_by"]).startswith("error")
    assert any("skipped, not measured" in m and "815" in m for m in logs)


def test_an_ordinary_refusal_still_ends_the_scan():
    reg = Registry()

    def set_p(v):
        if v > 1.5:
            raise InstrumentError("fake: set_p refused: out of range")   # no skip_point
    reg.add(Settable("p", "P", "", (0, 3), set_p, lambda: 0.0))
    reg.add(Gettable("det", "Det", "", lambda: 1.0))
    recipe = Recipe(name="err", axes=[{"type": "linear", "param": "p",
                                       "start": 0, "stop": 3, "num": 4}], detectors=["det"])
    with pytest.raises(InstrumentError):
        run(recipe, reg)


def test_a_skip_point_reply_marks_the_error(fake_service):
    # the wire half: {"ok": false, "skip_point": true} -> InstrumentError with
    # .skip_point, which is what the engine looks for
    svc = fake_service(15812)
    with Instrument("fake", host="127.0.0.1", cmd_port=svc.cmd_port) as inst:
        inst.start()
        with pytest.raises(InstrumentError) as exc:
            inst.command("set_impossible")
        assert getattr(exc.value, "skip_point", False) is True
        with pytest.raises(InstrumentError) as exc:
            inst.command("no_such_verb")                 # an ordinary refusal
        assert not getattr(exc.value, "skip_point", False)
