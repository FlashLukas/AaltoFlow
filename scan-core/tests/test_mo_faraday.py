"""analysis/mo_faraday.py recovers a known loop from synthetic lock-in data.

The synthetic scan is built FORWARD from the optics in the module docstring:
a sample with saturation rotation theta_F and ellipticity eta_F (tanh loops),
a field-independent offset, a paramagnetic substrate slope, a dark level on
every channel, and the Signaloc's signal turned 79 deg into Y (as on the rig,
2026-12-04). The analysis must give theta_F and eta_F back.
"""

from __future__ import annotations

import importlib.util
import json
import math
import sys
from pathlib import Path

import numpy as np
import pytest
import xarray as xr

_SPEC = importlib.util.spec_from_file_location(
    "mo_faraday", Path(__file__).resolve().parents[1] / "analysis" / "mo_faraday.py")
mf = importlib.util.module_from_spec(_SPEC)
sys.modules["mo_faraday"] = mf          # dataclasses look their module up there
_SPEC.loader.exec_module(mf)

DELTA0 = 2 * math.pi * 0.383
J1, J2 = mf.bessel_j(1, DELTA0), mf.bessel_j(2, DELTA0)


def test_bessel_values_at_the_pem_setting():
    assert mf.bessel_j(0, DELTA0) == pytest.approx(0.0, abs=2e-3)   # J0 = 0
    assert J1 == pytest.approx(0.5191, abs=1e-3)
    assert J2 == pytest.approx(0.4317, abs=1e-3)


def _scan(theta_F, eta_F, temps=(5.0, 300.0), wls=None, slope_deg_per_mT=0.0,
          offset_deg=0.02, ell_axis_deg=79.0, v_sum=0.2, darks=True, name="LuBiIG"):
    """Lock-in voltages a scan would record for the given loops (degrees)."""
    B = np.concatenate([np.linspace(-270, 270, 21), np.linspace(270, -270, 21)])
    outer = [("temperature", np.array(temps))]
    if wls is not None:
        outer.append(("wavelength", np.array(wls, float)))
    shape = tuple(len(v) for _, v in outer) + (B.size,)
    Bf = np.broadcast_to(B, shape)
    # theta_F / eta_F may depend on temperature (first outer axis)
    tF = np.asarray(theta_F, float).reshape((-1,) + (1,) * (len(shape) - 1))
    eF = np.asarray(eta_F, float).reshape((-1,) + (1,) * (len(shape) - 1))
    th = np.radians(tF * np.tanh(Bf / 60.0) + offset_deg + slope_deg_per_mT * Bf)
    et = np.radians(eF * np.tanh(Bf / 60.0) - offset_deg + slope_deg_per_mT * Bf)
    d = dict(x=1e-4, y=-2e-5, aux=0.002) if darks else dict(x=0.0, y=0.0, aux=0.0)
    # forward model: V = 4 J |V_sum| angle / sqrt(2); the sum output is negative
    v2f = 4 * J2 * v_sum * th / math.sqrt(2)
    v1f = 4 * J1 * v_sum * et / math.sqrt(2)
    r = math.radians(ell_axis_deg)
    dims = [n for n, _ in outer] + ["field"]
    ds = xr.Dataset(
        {
            "sr830_T.x": (dims, v2f + d["x"]),
            "sr830_T.y": (dims, np.zeros(shape) + d["y"]),
            "signaloc_T.x": (dims, v1f * math.cos(r) + d["x"]),
            "signaloc_T.y": (dims, v1f * math.sin(r) + d["y"]),
            "sr830_T.aux1": (dims, np.full(shape, -v_sum) + d["aux"]),
            "gm08.field": (dims, Bf.copy()),
            "ls331.temperature_a": (dims, np.broadcast_to(
                np.array(temps).reshape((-1,) + (1,) * (len(shape) - 1)), shape).copy()),
        },
        coords={**{n: v for n, v in outer}, "field": B},
    )
    if darks:
        for k, v in (("sr830_T.x", d["x"]), ("sr830_T.y", d["y"]),
                     ("signaloc_T.x", d["x"]), ("signaloc_T.y", d["y"]),
                     ("sr830_T.aux1", d["aux"])):
            ds[k + "_dark"] = ((), v)
    ds.attrs["name"] = name
    ds.attrs["snapshot_pem100_T"] = json.dumps(
        {"status": {"retardation_target_waves": 0.383, "wavelength_nm": 550.0}})
    return ds


def test_recovers_theta_F_and_eta_F_with_dark_offset_and_tilted_axis():
    out = mf.analyse(_scan(theta_F=[0.5, -0.2], eta_F=[0.1, 0.05]), mf.Settings())
    np.testing.assert_allclose(out["theta_F_deg"].values, [0.5, -0.2], rtol=1e-3)
    np.testing.assert_allclose(out["eta_F_deg"].values, [0.1, 0.05], rtol=1e-3)
    np.testing.assert_allclose(out["theta_offset_deg"].values, 0.02, atol=1e-6)
    assert out.attrs["signal_axis_signaloc_deg"] == pytest.approx(79.0, abs=0.1)
    assert out.attrs["calibrated"] == 0
    # the loop is centred: +-theta_F at the ends
    assert out["theta_loop"].values[0, 20] == pytest.approx(1.0, abs=1e-3)


def test_the_sign_of_theta_F_survives():
    # a sign change with temperature is physics (compensation): never forced positive
    out = mf.analyse(_scan(theta_F=[-0.3, 0.3], eta_F=[0.1, 0.1]), mf.Settings())
    assert out["theta_F_deg"].values[0] < 0 < out["theta_F_deg"].values[1]


def test_substrate_slope_is_removed_and_matched_by_wavelength():
    slope = 2e-4   # deg/mT
    sample = _scan(theta_F=[0.4, 0.4], eta_F=[0.1, 0.1], wls=[520, 560],
                   slope_deg_per_mT=slope)
    # without the substrate the saturation fit alone is biased by the slope
    plain = mf.analyse(sample, mf.Settings())
    assert not np.allclose(plain["theta_F_deg"].values, 0.4, rtol=1e-2)
    ggg = _scan(theta_F=[0.0, 0.0], eta_F=[0.0, 0.0], wls=[500, 540, 580],
                slope_deg_per_mT=slope, name="GGG")
    s = mf.Settings()
    out = mf.analyse(sample, s, mf.substrate_from(ggg, s))
    np.testing.assert_allclose(out["theta_F_deg"].values, 0.4, rtol=1e-3)
    np.testing.assert_allclose(out["eta_F_deg"].values, 0.1, rtol=1e-3)
    assert out["substrate_used"].values.all()


def test_one_temperature_substrate_is_not_applied_elsewhere_without_curie_weiss():
    sample = _scan(theta_F=[0.4, 0.4], eta_F=[0.1, 0.1], temps=(5.0, 300.0))
    ggg = _scan(theta_F=[0.0], eta_F=[0.0], temps=(300.0,), slope_deg_per_mT=1e-4)
    s = mf.Settings()
    out = mf.analyse(sample, s, mf.substrate_from(ggg, s))
    assert list(out["substrate_used"].values) == [0, 1]   # 5 K left uncorrected
    s = mf.Settings(substrate_cw_k=-2.0)
    out = mf.analyse(sample, s, mf.substrate_from(ggg, s))
    assert list(out["substrate_used"].values) == [1, 1]
    # Curie-Weiss: the slope at 5 K is (300 + 2)/(5 + 2) times the 300 K one
    assert out["substrate_theta_slope"].values[0] == pytest.approx(
        1e-4 * 302 / 7, rel=1e-3)


def test_a_loop_still_being_measured_gives_nan_not_an_error():
    ds = _scan(theta_F=[0.5, 0.5], eta_F=[0.1, 0.1])
    for k in ("sr830_T.x", "signaloc_T.x", "signaloc_T.y", "gm08.field"):
        ds[k].values[1, 15:] = np.nan        # 300 K: only the way up so far
    ds["sr830_T.x"].values[1, :] = np.nan
    out = mf.analyse(ds, mf.Settings())
    assert out["theta_F_deg"].values[0] == pytest.approx(0.5, rel=1e-3)
    assert np.isnan(out["theta_F_deg"].values[1])


def test_command_line_writes_nc_csv_and_png(tmp_path):
    src = tmp_path / "scan.nc"
    _scan(theta_F=[0.5, 0.2], eta_F=[0.1, 0.05], wls=[520, 560]).to_netcdf(src)
    assert mf.main([str(src), "--plot", "--cal-theta", "2"]) == 0
    with xr.open_dataset(tmp_path / "scan_faraday.nc") as back:
        np.testing.assert_allclose(back["theta_F_deg"].values[:, 0], [1.0, 0.4], rtol=1e-3)
        assert back.attrs["calibrated"] == 1
    lines = (tmp_path / "scan_faraday.csv").read_text(encoding="utf-8").splitlines()
    assert lines[0].startswith("temperature,wavelength,wavelength_nm")
    assert len(lines) == 1 + 4
    assert (tmp_path / "scan_faraday.png").stat().st_size > 0
