"""The declared TYPE of every detector is how scan-core STORES it (2026-10-04,
developer notes 4b). An enum value outside its options is stored as "not
measured"; an int outside its declared min/max STOPS a scan. So each enum must
cover every value the module can report -- checked against the decode tables,
not one snapshot -- and the acquisition counter promises only what it keeps
(>= 0, no upper bound)."""

import pytest

from gm08.backends.base import MODES, UNITS, mode_name, units_name
from gm08.config import Config
from gm08.net.describe import build_manifest
from gm08.sim_system import build_sim_system


def _meter(**kw):
    cfg = Config()
    cfg.acquisition.settle_s = 0.0
    m, sim = build_sim_system(cfg, realtime=False, **kw)
    m.start(poll=False)
    m.poll_once()
    return m, sim


def _by_id(m):
    return {p["id"]: p for p in build_manifest(m)["parameters"]}


def test_enums_cover_every_byte_the_meter_can_send():
    m, _ = _meter()
    try:
        p = _by_id(m)
        assert set(p["mode"]["options"]) == set(MODES) >= {mode_name(b) for b in range(256)}
        assert set(p["unit"]["options"]) == set(UNITS) >= {units_name(b) for b in range(256)}
    finally:
        m.shutdown()


@pytest.mark.parametrize("units", range(4))
def test_the_reported_unit_is_always_one_of_the_options(units):
    m, _ = _meter(units=units)
    try:
        assert m.status().unit in _by_id(m)["unit"]["options"]
    finally:
        m.shutdown()


def test_range_is_an_int_inside_its_declared_bounds():
    m, _ = _meter()
    try:
        d = _by_id(m)["range"]
        assert d["type"] == "int"
        lo, hi = d.get("min", 0), d.get("max", 3)
        assert lo <= m.status().range <= hi
    finally:
        m.shutdown()


def test_acq_id_is_a_non_negative_counter_without_an_upper_bound():
    m, _ = _meter()
    try:
        d = _by_id(m)["acq_id"]
        assert d["type"] == "int" and d["min"] == 0 and "max" not in d
        first = m.acquire()
        assert first >= 1 and m.status().acq_id == first
    finally:
        m.shutdown()
