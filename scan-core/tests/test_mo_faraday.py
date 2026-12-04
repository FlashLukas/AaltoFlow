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


# ---- the eta-theta cross-talk (calibration 2026-12-04) -----------------------

def test_the_eta_crosstalk_is_removed_point_by_point():
    k = 0.095                                # eta_measured = eta_true + k theta
    ds = _scan(theta_F=[1.5, -1.0], eta_F=[0.4, 0.2])
    for n in ("signaloc_T.x", "signaloc_T.y"):
        # what the 1f would also carry: k times the rotation, on its own axis
        th = ds["sr830_T.x"] - ds["sr830_T.x_dark"]            # 4 J2 Vs theta / sqrt2
        ax = math.radians(79.0)
        ds[n] = ds[n] + k * th * (J1 / J2) * (math.cos(ax) if n.endswith(".x")
                                              else math.sin(ax))
    plain = mf.analyse(ds, mf.Settings())
    assert plain["eta_F_deg"].values[0] == pytest.approx(0.4 + k * 1.5, rel=1e-3)
    out = mf.analyse(ds, mf.Settings(eta_per_theta=k))
    np.testing.assert_allclose(out["eta_F_deg"].values, [0.4, 0.2], rtol=1e-3)
    np.testing.assert_allclose(out["theta_F_deg"].values, [1.5, -1.0], rtol=1e-3)
    assert out.attrs["eta_per_theta_removed"] == k


def test_a_raw_crosstalk_changes_sign_with_opposite_calibration_signs():
    # the MO rig: cal_theta -0.263, cal_eta +0.263, raw cross-talk -0.095
    s = mf.Settings(cal_theta=-0.263, cal_eta=0.263, crosstalk_raw=-0.095)
    assert mf.eta_crosstalk(s) == pytest.approx(+0.095)
    s.eta_per_theta = 0.0                    # --eta-crosstalk 0: off
    assert mf.eta_crosstalk(s) == 0.0
    assert mf.eta_crosstalk(mf.Settings()) == 0.0


def test_the_calibration_file_carries_the_crosstalk(tmp_path):
    f = tmp_path / "cal.json"
    f.write_text(json.dumps({
        "summary": {"cal_theta": -0.263, "cal_eta": 0.263},
        "rotation": {"polariser": {"theta_slope": -3.64, "eta_per_theta": -0.0947}}}),
        encoding="utf-8")
    s = mf.Settings()
    mf.apply_calibration(s, f)
    assert s.crosstalk_raw == pytest.approx(-0.0947)
    assert mf.eta_crosstalk(s) == pytest.approx(0.0947)
    # fitted slopes (mo_calibrate's rotation step) take precedence
    f.write_text(json.dumps({"rotation": {"polariser": {
        "theta_slope": -4.0, "eta_slope": 0.4, "eta_per_theta": 9.9}}}), encoding="utf-8")
    s = mf.Settings()
    mf.apply_calibration(s, f)
    assert s.crosstalk_raw == pytest.approx(-0.1)


# ---- major and minor loops ---------------------------------------------------------

def _scan_with_minor():
    """A coarse loop +-270 mT (segments 0, 1) and a fine one +-54 mT (2, 3),
    on a Kepco axis of +-50 V / +-10 V, as the MO recipes sweep them."""
    major = _scan(theta_F=[0.5, 0.2], eta_F=[0.1, 0.05])
    minor = _scan(theta_F=[0.5, 0.2], eta_F=[0.1, 0.05])
    minor["gm08.field"] = minor["gm08.field"] * 0.2
    ds = xr.concat([major, minor], dim="field", data_vars="minimal",
                   coords="minimal", compat="override")
    volts = np.concatenate([np.linspace(-50, 50, 21), np.linspace(50, -50, 21),
                            np.linspace(-10, 10, 21), np.linspace(10, -10, 21)])
    ds = ds.assign_coords(field=volts, field_segment=("field", np.repeat([0, 1, 2, 3], 21)))
    ds["field"].attrs["units"] = "V"
    return ds


def test_loops_are_grouped_by_size_largest_first():
    out = mf.analyse(_scan_with_minor(), mf.Settings())
    assert mf.loop_groups(out) == [(50.0, [0, 1]), (10.0, [2, 3])]
    # the saturation fit uses the major loop's high-field points only
    np.testing.assert_allclose(out["theta_F_deg"].values, [0.5, 0.2], rtol=1e-3)
    assert mf.loop_groups(mf.analyse(_scan(theta_F=[0.5], eta_F=[0.1], temps=(5.0,)),
                                     mf.Settings())) == []


def test_the_minor_loop_gets_its_own_figure(tmp_path):
    src = tmp_path / "scan.nc"
    _scan_with_minor().to_netcdf(src)
    assert mf.main([str(src), "--plot"]) == 0
    assert (tmp_path / "scan_faraday.png").stat().st_size > 0
    assert (tmp_path / "scan_faraday_minor.png").stat().st_size > 0


# ---- the substrate background as a temperature / wavelength map --------------

def _ggg(temps, wls, slope_of, settle_K=0.0, seed=0):
    """A bare-GGG scan: no loop, only a slope slope_of(wl, T) (deg/mT). The
    MEASURED temperature lags the setpoint by settle_K at the first half of
    the wavelengths of each step, as the stage settles on the rig."""
    ds = _scan(theta_F=[0.0] * len(temps), eta_F=[0.0] * len(temps), temps=temps,
               wls=wls, offset_deg=0.0, name="GGG")
    B = ds["gm08.field"].values
    th = np.zeros_like(B)
    for i, T in enumerate(temps):
        for j, w in enumerate(wls):
            th[i, j] = slope_of(w, T) * B[i, j]
    v = 0.2
    ds["sr830_T.x"].values[:] = 4 * J2 * v * np.radians(th) / math.sqrt(2) + 1e-4
    r = math.radians(79.0)
    e = 4 * J1 * v * np.radians(-0.05 * th) / math.sqrt(2)   # a small eta, -0.05 x theta
    ds["signaloc_T.x"].values[:] = e * math.cos(r) + 1e-4
    ds["signaloc_T.y"].values[:] = e * math.sin(r) - 2e-5
    Tm = ds["ls331.temperature_a"].values
    Tm[:, : len(wls) // 2, :] -= settle_K
    return ds


def _cauchy(w, T):
    L2 = (w / 1000.0) ** 2
    return 1e-3 * (0.3 + 0.4 / L2 + (0.01 if T < 75 else 0.0) / L2 ** 2)


def test_a_settling_step_stays_one_row_of_the_table():
    ds = _ggg((50.0, 100.0), [500, 560, 620, 680, 740, 800], _cauchy, settle_K=2.0)
    sub = mf.substrate_from(ds, mf.Settings())
    assert sub.temperatures.size == 2                # not 48, 50, 98, 100
    np.testing.assert_allclose(sub.temperatures, [49.0, 99.0])   # mean measured
    assert np.isfinite(sub.theta_slope).all()


def test_substrate_files_merge_into_one_table():
    wls = [500, 600, 700, 800]
    a = mf.substrate_from(_ggg((300.0, 100.0), wls, _cauchy), mf.Settings())
    b = mf.substrate_from(_ggg((50.0, 5.0), wls, _cauchy), mf.Settings())
    m = mf.merge_substrates([a, b])
    np.testing.assert_allclose(m.temperatures, [5, 50, 100, 300])
    assert len(m.points[0]) == 16 and m.source == "GGG + GGG"


def test_the_map_reproduces_the_dispersion_and_fills_unmeasured_wavelengths():
    wls = [500, 530, 560, 590, 620, 650, 680, 710, 740, 770, 800]
    sub = mf.merge_substrates([
        mf.substrate_from(_ggg((300.0, 100.0), wls, _cauchy), mf.Settings()),
        # the cold step measured only up to 620 nm so far
        mf.substrate_from(_ggg((5.0,), wls[:5], _cauchy), mf.Settings())])
    m = mf.fit_substrate_map(sub)
    for w, T in ((550.0, 300.0), (550.0, 100.0), (800.0, 5.0), (650.0, 200.0)):
        assert m(w, T)[0] == pytest.approx(_cauchy(w, T if T != 200.0 else 300.0),
                                           rel=1e-6), (w, T)
        assert m(w, T)[1] == pytest.approx(-0.05 * m(w, T)[0], rel=1e-6)
    assert np.isnan(m(550.0, 400.0)[0])              # outside the steps: none
    s = mf.Settings()
    sub.model = m
    th, et, used = sub.slopes_at(550.0, 100.0, s)
    assert used and th == pytest.approx(_cauchy(550.0, 100.0), rel=1e-6)


def test_a_noisy_step_is_left_out_of_the_map():
    wls = [500, 560, 620, 680, 740, 800]
    ds = _ggg((50.0, 150.0, 250.0), wls, _cauchy)
    rng = np.random.default_rng(1)
    ds["sr830_T.x"].values[1] *= 1 + 0.3 * rng.standard_normal((len(wls), 1))
    m = mf.fit_substrate_map(mf.substrate_from(ds, mf.Settings()))
    assert m.dropped == [150.0]
    # 150 K comes from 50 and 250 K instead (linear in T)
    expect = 0.5 * (_cauchy(620.0, 50.0) + _cauchy(620.0, 250.0))
    assert m(620.0, 150.0)[0] == pytest.approx(expect, rel=1e-6)


def test_command_line_subtracts_a_map_from_two_substrate_files(tmp_path):
    wls = [500, 530, 560, 590, 620]
    sample = _scan(theta_F=[0.4, 0.4], eta_F=[0.1, 0.1], temps=(5.0, 300.0), wls=[550],
                   slope_deg_per_mT=0.0)
    # the sample sits on the same substrate: add its background
    for i, T in enumerate((5.0, 300.0)):
        B = sample["gm08.field"].values[i, 0]
        sample["sr830_T.x"].values[i, 0] += (4 * J2 * 0.2 * np.radians(_cauchy(550.0, T) * B)
                                             / math.sqrt(2))
    sample.to_netcdf(tmp_path / "s.nc")
    _ggg((300.0,), wls, _cauchy).to_netcdf(tmp_path / "g1.nc")
    _ggg((5.0,), wls, _cauchy).to_netcdf(tmp_path / "g2.nc")
    assert mf.main([str(tmp_path / "s.nc"), "--substrate", str(tmp_path / "g1.nc"),
                    "--substrate", str(tmp_path / "g2.nc"), "--substrate-map",
                    "--plot"]) == 0
    with xr.open_dataset(tmp_path / "s_faraday.nc") as out:
        np.testing.assert_allclose(out["theta_F_deg"].values.ravel(), [0.4, 0.4], rtol=2e-3)
        assert json.loads(out.attrs["substrate_map"])["temperatures_K"] == [5.0, 300.0]
    assert (tmp_path / "s_faraday_substrate_map.png").stat().st_size > 0
