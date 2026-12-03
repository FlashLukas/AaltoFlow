"""How a GM08 reply becomes a field in mT (backends/base.py).

The numbers are gm0_convertvalue from the GPL Hirst driver; the anchor is what
the real meter on the MO rig answered on 2026-12-03: raw 10, range 1, tesla,
probe 'T' -> 1 mT."""

import math

import pytest

from gm08.backends.base import (FLAG_OK, FLAG_OVERLOAD, MODES, PROBES, UNITS,
                                convert, decode, from_units_to_mT_factor,
                                is_auto_range, mode_name, probe_letters,
                                probe_name, probe_offset, to_mT)


def test_the_reading_seen_on_the_real_meter_is_one_millitesla():
    r = decode(10, 1, 0, ord("T"))
    assert r["unit"] == "T"
    assert r["value"] == pytest.approx(0.001)
    assert r["field_mT"] == pytest.approx(1.0)
    assert r["resolution_mT"] == pytest.approx(0.1)
    assert r["range"] == 1 and r["auto_range"] is False and r["flag"] == FLAG_OK


@pytest.mark.parametrize("rng,mT_per_count", [(0, 1.0), (1, 0.1), (2, 0.01), (3, 0.001)])
def test_tesla_ranges_step_by_decades(rng, mT_per_count):
    assert decode(1, rng, 0, ord("T"))["resolution_mT"] == pytest.approx(mT_per_count)


@pytest.mark.parametrize("units", range(4))
def test_one_field_reads_the_same_mT_in_every_display_unit(units):
    """The meter can show T, G, A/m or Oe; on the wire it is always mT. The
    same physical count on range 1 must decode to (nearly) the same field --
    A/m differs by the driver's 0.7957747 vs 1/(4 pi 1e-4) rounding only."""
    mT = decode(1000, 1, units, ord("T"))["field_mT"]
    ref = decode(1000, 1, 0, ord("T"))["field_mT"]
    assert mT == pytest.approx(ref, rel=1e-3), UNITS[units]


def test_gauss_and_oersted_are_a_tenth_of_a_millitesla():
    assert to_mT(10.0, "G") == pytest.approx(1.0)
    assert to_mT(10.0, "Oe") == pytest.approx(1.0)
    assert to_mT(1.0, "T") == 1000.0
    assert from_units_to_mT_factor(1) == pytest.approx(0.1)
    with pytest.raises(ValueError):
        to_mT(1.0, "furlong")


def test_negative_counts_give_negative_fields():
    assert decode(-25, 1, 0, ord("T"))["field_mT"] == pytest.approx(-2.5)


def test_pinned_counts_are_flagged_as_overload():
    assert decode(32767, 1, 0, ord("T"))["flag"] == FLAG_OVERLOAD
    assert decode(-32768, 1, 0, ord("T"))["flag"] == FLAG_OVERLOAD
    assert decode(32766, 1, 0, ord("T"))["flag"] == FLAG_OK


def test_auto_range_bit_and_range_mask():
    assert is_auto_range(0x05) and not is_auto_range(0x01)
    r = decode(10, 0x05, 0, ord("T"))
    assert r["range"] == 1 and r["auto_range"] is True
    assert r["field_mT"] == pytest.approx(1.0)       # the auto bit does not scale


def test_low_field_and_fluxgate_probes_shift_the_column():
    hall = decode(10, 1, 0, ord("T"))["field_mT"]
    low = decode(10, 1, 0, 0x6C54)["field_mT"]       # 'lT'
    flux = decode(10, 1, 0, 0x6654)["field_mT"]      # 'fT'
    assert probe_offset(0x6C54) == 1 and probe_offset(0x6654) == 5
    assert low == pytest.approx(hall / 10)
    assert flux < low


def test_columns_past_the_table_are_clamped_not_an_index_error():
    v = convert(10, 3, 0, 5)             # fluxgate on range 3: column 8, the last
    assert math.isfinite(v)
    v = convert(10, 7, 0, 5)             # nonsense byte -> still a number
    assert math.isfinite(v)


def test_probe_names_and_letters():
    assert probe_letters(ord("T")) == "T"
    assert probe_letters(0x6C54) == "lT"
    assert probe_letters(0x6641) == "fA"
    assert probe_name(ord("T")) == "Hall transverse"
    assert "0x1234" in probe_name(0x1234)
    assert probe_offset(0x1234) == 0                 # unknown: like the driver
    assert set(PROBES) >= {ord("T"), ord("A")}


def test_mode_bytes_and_the_drivers_fallback_to_dc():
    assert [mode_name(i) for i in range(6)] == list(MODES)
    assert mode_name(9) == "dc" and mode_name(-1) == "dc"



@pytest.mark.parametrize("rng, full_mT", [(0, 3000.0), (1, 300.0), (2, 30.0), (3, 3.0)])
def test_full_scale_of_each_range_with_a_transverse_probe(rng, full_mT):
    """Lukas, 2026-12-03: the GM08's ranges are 3 T, 300 mT, 30 mT, 3 mT."""
    r = decode(1, rng, 0, ord("T"))
    assert r["full_scale_mT"] == pytest.approx(full_mT)
