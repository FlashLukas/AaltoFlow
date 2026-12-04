"""Faraday rotation and ellipticity loops from an MO-spectrometer scan file.

Usage (from scan-core):

    .venv\\Scripts\\python.exe analysis\\mo_faraday.py out\\2026-12-04\\<scan>.nc --plot
    .venv\\Scripts\\python.exe analysis\\mo_faraday.py <scan>.nc --substrate <GGG>.nc --plot

Writes, next to the scan (or into --out-dir):
    <stem>_faraday.nc   the loops and the per-loop results (AaltoView opens it)
    <stem>_faraday.csv  one row per loop: theta_F, eta_F, offsets, slopes, ...
    <stem>_faraday.png  the loops and theta_F / eta_F vs temperature (--plot)

THE OPTICS (MO spectrometer, December 2026)
-------------------------------------------
SuperK -> polariser (horizontal) -> sample -> PEM (axis horizontal, peak
retardation delta0 = 2 pi * 0.383 waves = 2.405 rad, where J0(delta0) = 0)
-> lambda/2 Fresnel rhomb (turns the polarisation by 45 deg, so the Wollaston
analyses at 45 deg to the PEM axis) -> Wollaston -> balanced detector.

For a small rotation theta and ellipticity eta the field after the sample is
E ~ (1, theta + i eta). The PEM delays the vertical part by
delta(t) = delta0 sin(w t), and the balanced detector gives

    difference / sum = 2 theta cos(delta) - 2 eta sin(delta)

With cos(delta) = J0 + 2 J2 cos(2wt) + ... and sin(delta) = 2 J1 sin(wt) + ...
and J0 = 0:

    2f amplitude / sum = 4 J2 theta     -> SR830 on harmonic 2 (rotation)
    1f amplitude / sum = 4 J1 eta       -> Signaloc on 1f      (ellipticity)

A lock-in reports the RMS of its component, amplitude / sqrt(2), so

    theta = sqrt(2) V_2f / (4 J2 V_sum)
    eta   = sqrt(2) V_1f / (4 J1 V_sum)

V_sum is the detector's sum (DC) output, read on the SR830's AUX IN 1.

WHAT IS NOT YET CALIBRATED
--------------------------
These are the gain of the detector's difference output relative to its sum
output, each lock-in's own scale (the Signaloc's "gain" setting is not yet
understood), and the overall sign (which Wollaston port is "+", and the
lock-in phase convention). All of them sit in --cal-theta and --cal-eta.
Both default to 1, and the output says calibrated = 0 until you set them.
To calibrate the rotation, rotate the polariser by a known +-0.5 deg and read
the change of theta.

THE STEPS
---------
1. Dark: subtract the recipe's dark point (the "*_dark" scalars) from X, Y and
   AUX1. A file without darks gets 0 and a note.
2. Signal axis: a lock-in phase is never perfect, so the field-dependent part
   of (X, Y) lies along some angle phi. phi is the principal axis of the
   (X, Y) cloud with each loop's mean removed, and the signal is
   V = X cos(phi) + Y sin(phi). phi is folded into (-90, 90] deg, so the sign
   follows X. Keep the lock-in phase so the signal sits in X, or the sign may
   flip between files (a warning is printed when |phi| > 60 deg). Override it
   with --phase-sr830 / --phase-signaloc.
3. Normalise: divide by V_sum as above (points with |V_sum| < --min-sum,
   i.e. no light, become NaN). This is "theta_raw" / "eta_raw" in degrees.
3b. Cross-talk: the 1f (eta) also follows a pure rotation, by k (static
   birefringence, most likely in the PEM; the calibration's polariser
   rotation measured -0.095 in raw units on 2026-12-04, which is +0.095 in
   calibrated units because cal_theta and cal_eta have opposite signs). With
   a calibration file eta - k*theta is taken out point by point here;
   --eta-crosstalk K sets k directly (0 = off). See eta_crosstalk().
4. Substrate (optional, --substrate GGG.nc): the GGG substrate is
   paramagnetic, so it adds a rotation linear in B. The bare-GGG file goes
   through steps 1-3, a straight line is fitted to each of its loops, and the
   slope is subtracted from the sample at the same wavelength (interpolated)
   and temperature (interpolated, if the GGG file has a temperature axis).
   GGG is a Curie paramagnet, so its slope grows about as 1/(T - theta_CW)
   on cooling (about 40x from 300 K to 5 K). A slope measured at one
   temperature is only applied elsewhere with --substrate-cw THETA_CW
   (GGG: about -2 K); otherwise those loops are left uncorrected and marked
   substrate_used = 0.
   Several --substrate files (a temperature series measured in parts) are
   merged into one table. With --substrate-map the slope is taken from a
   smooth MAP instead: a dispersion fit k + a/L^2 + c/L^4 per temperature
   step, linear in T between steps, noisy steps left out (SubstrateMap).
   The bare-substrate scan goes through the same cryostat windows, so the
   map removes the window rotation together with the substrate's.
5. Offset and saturation: on the high-field points
   (|B| >= --sat-frac * max|B|), fit  y = offset + y_F * sign(B)
   (+ slope * B with --fit-slope, for a background with no substrate file).
   y_F is the saturation value: theta_F = [theta(+B_sat) - theta(-B_sat)]/2.
   The output loop is y - offset - slope*B, and "*_loop" is that divided by
   y_F (-1 .. +1, to compare loop shapes).

B is the measured field (gm08.field, mT). Without a gaussmeter the scan's
field axis (Kepco volts) is used and the units say so.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import warnings
from dataclasses import dataclass, field as dc_field
from pathlib import Path

import numpy as np
import xarray as xr

# ---- the channels of the MO spectrometer (service.variable names) ---------
ROT_X, ROT_Y = "sr830_T.x", "sr830_T.y"          # 2f: rotation
ELL_X, ELL_Y = "signaloc_T.x", "signaloc_T.y"    # 1f: ellipticity
SUM = "sr830_T.aux1"                              # detector sum (DC) output
FIELD = "gm08.field"                              # measured field, mT
TEMP = "ls331.temperature_a"                      # measured sample temperature, K
PEM_SNAPSHOT = "snapshot_pem100_T"

RETARDATION_WAVES_DEFAULT = 0.383                 # J0 = 0: the PEM setting used


def bessel_j(n: int, x: float) -> float:
    """J_n(x) from its power series (exact to ~1e-15 for x ~ 2.4; no scipy)."""
    return float(sum((-1) ** k / (math.factorial(k) * math.factorial(k + n))
                     * (x / 2.0) ** (2 * k + n) for k in range(40)))


@dataclass
class Settings:
    cal_theta: float = 1.0          # multiplies theta (gain ratio, scale, sign)
    cal_eta: float = 1.0            # multiplies eta
    retardation_waves: float | None = None   # None: the PEM snapshot, else 0.383
    sat_frac: float = 0.8           # "saturated" = |B| >= sat_frac * max|B|
    fit_slope: bool = False         # also fit a linear background on the branches
    min_sum_v: float = 1e-3         # |V_sum| below this = no light -> NaN
    phase_sr830_deg: float | None = None     # signal axis overrides (deg in X-Y)
    phase_signaloc_deg: float | None = None
    field_dim: str | None = None    # None: guessed (see field_dim_of)
    wavelength_nm: float | None = None       # for a file with no wavelength axis
    substrate_cw_k: float | None = None      # Curie-Weiss theta to scale the GGG
    substrate_scale: float = 1.0    # GGG reference thickness -> sample substrate
    # eta-theta CROSS-TALK (see eta_crosstalk): the measured eta follows a pure
    # rotation by this much. eta_per_theta is in CALIBRATED deg/deg (the
    # command line's --eta-crosstalk); crosstalk_raw the same in RAW units, as
    # the calibration file's polariser rotation measures it.
    eta_per_theta: float | None = None
    crosstalk_raw: float | None = None
    wavelength_tol_nm: float = 1.0
    temperature_tol_k: float = 3.0
    notes: list = dc_field(default_factory=list)

    def note(self, text: str) -> None:
        if text not in self.notes:
            self.notes.append(text)
            print("note: " + text)


# ---- reading the file -------------------------------------------------------

def field_dim_of(ds: xr.Dataset, s: Settings) -> str:
    """The sweep dimension of the magnet: --field-dim, a dim called "field",
    the dim the recipe swept a kepco variable along, or the last dim."""
    if s.field_dim:
        return s.field_dim
    dims = list(ds["sr830_T.x"].dims) if ROT_X in ds else list(ds.sizes)
    if "field" in dims:
        return "field"
    for d in dims:
        if d.startswith("kepco"):
            return d
    try:
        for ax in json.loads(ds.attrs.get("recipe_json", "{}")).get("axes", []):
            if str(ax.get("param", "")).startswith("kepco") and ax.get("name") in dims:
                return ax["name"]
    except ValueError:
        pass
    return dims[-1]


def _dim_like(dims, word: str):
    for d in dims:
        if word in d:
            return d
    return None


def _dark(ds: xr.Dataset, name: str, s: Settings) -> float:
    key = name + "_dark"
    if key in ds:
        return float(np.ravel(ds[key].values)[0])
    s.note(f"no {key} in the file: no dark correction for {name}")
    return 0.0


def _snapshot_status(ds: xr.Dataset, key: str) -> dict:
    try:
        return json.loads(ds.attrs.get(key, "{}")).get("status", {}) or {}
    except ValueError:
        return {}


def retardation_waves(ds: xr.Dataset, s: Settings) -> float:
    if s.retardation_waves is not None:
        return s.retardation_waves
    st = _snapshot_status(ds, PEM_SNAPSHOT)
    for k in ("retardation_target_waves", "retardation_waves"):
        if st.get(k) is not None:
            return float(st[k])
    s.note(f"no PEM snapshot: assuming {RETARDATION_WAVES_DEFAULT} waves")
    return RETARDATION_WAVES_DEFAULT


def fixed_wavelength(ds: xr.Dataset, s: Settings) -> float:
    """The wavelength of a file with no wavelength axis: --wavelength, the
    single superk.wavelength_1 the recipe's hooks set, or the PEM snapshot."""
    if s.wavelength_nm is not None:
        return s.wavelength_nm
    found = set()

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k == "superk.wavelength_1" and isinstance(v, (int, float)):
                    found.add(float(v))
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    try:
        r = json.loads(ds.attrs.get("recipe_json", "{}"))
        walk(r.get("hooks", []))
        walk(r.get("fixed", {}))
    except ValueError:
        pass
    if len(found) == 1:
        return found.pop()
    wl = _snapshot_status(ds, PEM_SNAPSHOT).get("wavelength_nm")
    if wl is not None:
        s.note(f"wavelength taken from the PEM snapshot: {wl} nm")
        return float(wl)
    s.note("wavelength unknown (pass --wavelength)")
    return float("nan")


def signal_axis_deg(x: np.ndarray, y: np.ndarray) -> float:
    """Angle (deg) of the field-dependent signal in the lock-in's X-Y plane:
    the principal axis of the points with each loop's mean removed, folded
    into (-90, 90] so that the projection keeps the sign of X."""
    with warnings.catch_warnings():           # loops not yet measured: all NaN
        warnings.simplefilter("ignore", RuntimeWarning)
        dx = x - np.nanmean(x, axis=-1, keepdims=True)
        dy = y - np.nanmean(y, axis=-1, keepdims=True)
    ok = np.isfinite(dx) & np.isfinite(dy)
    if ok.sum() < 3:
        return 0.0
    _, vec = np.linalg.eigh(np.cov(np.vstack([dx[ok], dy[ok]])))
    ang = math.degrees(math.atan2(vec[1, -1], vec[0, -1]))
    while ang <= -90.0:
        ang += 180.0
    while ang > 90.0:
        ang -= 180.0
    return ang


def _project(ds, xname, yname, outer, fdim, override, label, s):
    """Dark-corrected lock-in signal projected onto its signal axis."""
    x = ds[xname].transpose(*outer, fdim).values.astype(float) - _dark(ds, xname, s)
    if yname in ds:
        y = ds[yname].transpose(*outer, fdim).values.astype(float) - _dark(ds, yname, s)
    else:
        y = np.zeros_like(x)
    phi = override if override is not None else signal_axis_deg(x, y)
    if abs(phi) > 60.0 and override is None:
        s.note(f"{label}: the signal is mostly in Y (axis {phi:.1f} deg); its sign "
               "follows the fold to (-90, 90]. Put it in X with the lock-in phase "
               "(or fix it with --phase-" + label + ") to keep the sign the same "
               "across files")
    r = math.radians(phi)
    return x * math.cos(r) + y * math.sin(r), phi


@dataclass
class Normalised:
    """theta_raw / eta_raw in degrees, shape (outer..., field)."""
    outer: list
    fdim: str
    B: np.ndarray
    B_units: str
    V_sum: np.ndarray
    theta: np.ndarray
    eta: np.ndarray
    wavelength: np.ndarray          # nm, shape (outer...)
    temperature: np.ndarray         # K, shape (outer...)
    attrs: dict


def normalise(ds: xr.Dataset, s: Settings) -> Normalised:
    fdim = field_dim_of(ds, s)
    dims = list(ds[ROT_X].dims)
    outer = [d for d in dims if d != fdim]
    shape_outer = tuple(ds.sizes[d] for d in outer)

    def arr(name):
        return ds[name].transpose(*outer, fdim).values.astype(float)

    # field: measured, or the swept coordinate
    if FIELD in ds:
        B, B_units = arr(FIELD), "mT"
    else:
        B = np.broadcast_to(ds[fdim].values.astype(float),
                            shape_outer + (ds.sizes[fdim],)).copy()
        B_units = str(ds[fdim].attrs.get("units", "V (Kepco setpoint)"))
        s.note(f"no {FIELD}: B is the swept axis '{fdim}' in {B_units}")

    v_sum = np.abs(arr(SUM) - _dark(ds, SUM, s))
    v_sum[v_sum < s.min_sum_v] = np.nan

    v2f, phi_rot = _project(ds, ROT_X, ROT_Y, outer, fdim, s.phase_sr830_deg, "sr830", s)
    v1f, phi_ell = _project(ds, ELL_X, ELL_Y, outer, fdim, s.phase_signaloc_deg,
                            "signaloc", s)

    waves = retardation_waves(ds, s)
    delta0 = 2.0 * math.pi * waves
    j1, j2 = bessel_j(1, delta0), bessel_j(2, delta0)
    theta = s.cal_theta * math.sqrt(2.0) * v2f / (4.0 * j2 * v_sum)
    eta = s.cal_eta * math.sqrt(2.0) * v1f / (4.0 * j1 * v_sum)
    # the 1f follows a pure rotation by k (static birefringence, most likely
    # in the PEM): eta_measured = eta_true + k * theta. Taken out point by
    # point, before the offset and saturation fit.
    k = eta_crosstalk(s)
    if k:
        eta = eta - k * theta

    # wavelength and temperature of every loop
    wdim = _dim_like(outer, "wavelength")
    if wdim is not None:
        wl = ds[wdim].values.astype(float)
        wavelength = np.broadcast_to(
            wl.reshape([-1 if d == wdim else 1 for d in outer]), shape_outer).copy()
    else:
        wavelength = np.full(shape_outer, fixed_wavelength(ds, s))
    if TEMP in ds:
        with warnings.catch_warnings():       # loops not yet measured: all NaN
            warnings.simplefilter("ignore", RuntimeWarning)
            temperature = np.nanmean(arr(TEMP), axis=-1)
    else:
        tdim = _dim_like(outer, "temperature") or _dim_like(outer, "setpoint")
        if tdim is not None:
            tv = ds[tdim].values.astype(float)
            temperature = np.broadcast_to(
                tv.reshape([-1 if d == tdim else 1 for d in outer]), shape_outer).copy()
        else:
            temperature = np.full(shape_outer, np.nan)
    temperature = np.asarray(temperature, float).reshape(shape_outer)

    attrs = {
        "pem_retardation_waves": waves, "pem_delta0_rad": delta0,
        "J1": j1, "J2": j2,
        "signal_axis_sr830_deg": phi_rot, "signal_axis_signaloc_deg": phi_ell,
        "eta_per_theta_removed": k,
    }
    for name in (ROT_X, ROT_Y, ELL_X, ELL_Y, SUM):
        if name + "_dark" in ds:
            attrs["dark_" + name] = float(np.ravel(ds[name + "_dark"].values)[0])
    return Normalised(outer, fdim, B, B_units, v_sum,
                      np.degrees(theta), np.degrees(eta),
                      wavelength, temperature, attrs)


# ---- fits -------------------------------------------------------------------

def saturation_fit(B, y, sat_frac=0.8, fit_slope=False):
    """Fit y = offset + y_F*sign(B) [+ slope*B] on the saturated points.

    Returns (offset, y_F, slope, n_pos, n_neg); NaN when either side has no
    saturated point (e.g. a loop that is still being measured)."""
    B = np.asarray(B, float)
    y = np.asarray(y, float)
    ok = np.isfinite(B) & np.isfinite(y)
    nan = float("nan")
    if not ok.any():
        return nan, nan, 0.0, 0, 0
    cut = sat_frac * np.max(np.abs(B[ok]))
    hi = ok & (np.abs(B) >= cut) & (B != 0)
    n_pos, n_neg = int((hi & (B > 0)).sum()), int((hi & (B < 0)).sum())
    if n_pos == 0 or n_neg == 0:
        return nan, nan, 0.0, n_pos, n_neg
    cols = [np.ones(hi.sum()), np.sign(B[hi])]
    if fit_slope:
        cols.append(B[hi])
    A = np.column_stack(cols)
    if np.linalg.matrix_rank(A) < A.shape[1]:   # one |B| per side: no slope
        A = A[:, :2]
    coef = np.linalg.lstsq(A, y[hi], rcond=None)[0]
    slope = float(coef[2]) if coef.size > 2 else 0.0
    return float(coef[0]), float(coef[1]), slope, n_pos, n_neg


def line_slope(B, y) -> float:
    """Slope of a straight line through a whole loop (the bare substrate)."""
    ok = np.isfinite(B) & np.isfinite(y)
    if ok.sum() < 2 or np.ptp(B[ok]) == 0:
        return float("nan")
    return float(np.polyfit(B[ok], y[ok], 1)[0])


def _interp_nan(x, xp, fp, tol):
    """np.interp, but NaN outside [min - tol, max + tol] and NaN-safe."""
    xp, fp = np.asarray(xp, float), np.asarray(fp, float)
    good = np.isfinite(xp) & np.isfinite(fp)
    xp, fp = xp[good], fp[good]
    if xp.size == 0 or not np.isfinite(x):
        return float("nan")
    order = np.argsort(xp)
    xp, fp = xp[order], fp[order]
    if x < xp[0] - tol or x > xp[-1] + tol:
        return float("nan")
    return float(np.interp(x, xp, fp))


@dataclass
class Substrate:
    """Slopes (deg/mT) of the bare substrate on a (temperature, wavelength) grid."""
    temperatures: np.ndarray        # K, sorted
    wavelengths: np.ndarray         # nm, sorted
    theta_slope: np.ndarray         # (n_T, n_wl)
    eta_slope: np.ndarray
    source: str = ""
    #: every fitted loop: (T K measured, wl nm, theta slope, eta slope), flat
    points: tuple = ()
    #: a fitted temperature / wavelength map (fit_substrate_map), or None:
    #: then slopes_at interpolates the measured table
    model: "SubstrateMap | None" = None

    def slopes_at(self, wl, T, s: Settings):
        """(theta_slope, eta_slope, used) for a loop at wl nm and T K."""
        if self.model is not None:
            th, et = self.model(wl, T)
            if not (np.isfinite(th) and np.isfinite(et)):
                return 0.0, 0.0, False
            return th * s.substrate_scale, et * s.substrate_scale, True

        def along_wl(table_row):
            return _interp_nan(wl, self.wavelengths, table_row, s.wavelength_tol_nm)

        if self.temperatures.size > 1:
            th = [along_wl(self.theta_slope[i]) for i in range(self.temperatures.size)]
            et = [along_wl(self.eta_slope[i]) for i in range(self.temperatures.size)]
            th = _interp_nan(T, self.temperatures, th, s.temperature_tol_k)
            et = _interp_nan(T, self.temperatures, et, s.temperature_tol_k)
        else:
            th, et = along_wl(self.theta_slope[0]), along_wl(self.eta_slope[0])
            T0 = float(self.temperatures[0])
            if np.isfinite(T0) and np.isfinite(T) and abs(T - T0) > s.temperature_tol_k:
                if s.substrate_cw_k is None:
                    return 0.0, 0.0, False
                # Curie-Weiss: the paramagnetic rotation goes as 1/(T - theta_CW)
                k = (T0 - s.substrate_cw_k) / (T - s.substrate_cw_k)
                th, et = th * k, et * k
        if not (np.isfinite(th) and np.isfinite(et)):
            return 0.0, 0.0, False
        return th * s.substrate_scale, et * s.substrate_scale, True


def substrate_from(ds: xr.Dataset, s: Settings) -> Substrate:
    """Normalise a bare-substrate scan and fit a line to every loop."""
    sub_settings = Settings(**{**s.__dict__, "phase_sr830_deg": None,
                               "phase_signaloc_deg": None, "field_dim": None,
                               "wavelength_nm": None, "notes": []})
    n = normalise(ds, sub_settings)
    for t in sub_settings.notes:
        s.note("substrate: " + t)
    shape = n.theta.shape[:-1]
    th = np.full(shape, np.nan)
    et = np.full(shape, np.nan)
    for idx in np.ndindex(shape):
        th[idx] = line_slope(n.B[idx], n.theta[idx])
        et[idx] = line_slope(n.B[idx], n.eta[idx])
    # collapse to a (temperature, wavelength) grid. A row = one temperature
    # STEP of the scan: loops are grouped by the setpoint axis when there is
    # one. Rounding the MEASURED temperature instead split a step into rows
    # 97, 98, 99, 100 K (the stage settles during the first wavelengths of a
    # step, 2026-12-04), each with a few wavelengths only -- and 550 nm was
    # then interpolated from far-apart neighbours. The row's temperature is
    # the mean MEASURED one of its loops.
    T_meas = n.temperature.ravel()
    tdim = _dim_like(n.outer, "temperature") or _dim_like(n.outer, "setpoint")
    if tdim is not None:
        sp = ds[tdim].values.astype(float)
        key = np.broadcast_to(sp.reshape([-1 if d == tdim else 1 for d in n.outer]),
                              shape).ravel()
    else:
        key = np.round(T_meas, 0)
    Wr = np.round(n.wavelength, 1).ravel()
    measured = np.isfinite(th.ravel()) | np.isfinite(et.ravel())
    keys = np.unique(key[measured & np.isfinite(key)]) if (measured & np.isfinite(key)).any() \
        else np.array([np.nan])
    Ws = np.unique(Wr[np.isfinite(Wr)]) if np.isfinite(Wr).any() else np.array([np.nan])
    Ts = np.full(keys.size, np.nan)
    gt = np.full((keys.size, Ws.size), np.nan)
    ge = np.full((keys.size, Ws.size), np.nan)
    with warnings.catch_warnings(), np.errstate(all="ignore"):
        warnings.simplefilter("ignore", RuntimeWarning)
        for i, K in enumerate(keys):
            row = ((key == K) | (np.isnan(K) & np.isnan(key))) & measured
            Ts[i] = np.nanmean(T_meas[row]) if np.isfinite(T_meas[row]).any() else K
            for j, W in enumerate(Ws):
                sel = row & ((Wr == W) | (np.isnan(W) & np.isnan(Wr)))
                if sel.any():
                    gt[i, j] = np.nanmean(th.ravel()[sel])
                    ge[i, j] = np.nanmean(et.ravel()[sel])
    order = np.argsort(Ts)
    ok = measured & np.isfinite(T_meas) & np.isfinite(Wr)
    points = (T_meas[ok], Wr[ok], th.ravel()[ok], et.ravel()[ok])
    return Substrate(Ts[order], Ws, gt[order], ge[order],
                     source=str(ds.attrs.get("name", "")), points=points)


def merge_substrates(subs: list) -> Substrate:
    """One slope table from several bare-substrate scans -- a temperature
    series measured in parts (2026-12-04: 300..100 K in one file, 50..5 K in
    another). Wavelengths are the union; a cell a file did not measure is
    NaN (slopes_at interpolates across it); a temperature in two files is
    averaged."""
    if len(subs) == 1:
        return subs[0]
    Ws = np.unique(np.concatenate([s.wavelengths for s in subs]))
    Ws = Ws[np.isfinite(Ws)] if np.isfinite(Ws).any() else np.array([np.nan])
    rows = {}
    for sub in subs:
        for i, T in enumerate(sub.temperatures):
            th = np.full(Ws.size, np.nan)
            et = np.full(Ws.size, np.nan)
            for j, W in enumerate(Ws):
                hit = np.nonzero(np.isclose(sub.wavelengths, W)
                                 | (np.isnan(sub.wavelengths) & np.isnan(W)))[0]
                if hit.size:
                    th[j], et[j] = sub.theta_slope[i, hit[0]], sub.eta_slope[i, hit[0]]
            rows.setdefault(float(T), []).append((th, et))
    Ts = np.array(sorted(rows))
    with warnings.catch_warnings():         # a cell NaN in every file stays NaN
        warnings.simplefilter("ignore", RuntimeWarning)
        gt = np.array([np.nanmean([r[0] for r in rows[T]], axis=0) for T in Ts])
        ge = np.array([np.nanmean([r[1] for r in rows[T]], axis=0) for T in Ts])
    pts = [s.points for s in subs if s.points]
    points = tuple(np.concatenate([p[k] for p in pts]) for k in range(4)) if pts else ()
    return Substrate(Ts, Ws, gt, ge, source=" + ".join(s.source for s in subs),
                     points=points)


# ---- the substrate as a smooth temperature / wavelength MAP ------------------

#: fewest wavelengths a temperature step needs for its own dispersion fit
MAP_MIN_POINTS = 4
#: a step whose fit residual is this many times the median step's is noisy
MAP_OUTLIER = 3.0


@dataclass
class SubstrateMap:
    """The substrate + window Faraday background as a smooth function of
    wavelength and temperature, from the bare-substrate scans
    (fit_substrate_map). The substrate response is linear in field, so one
    slope per loop describes it; this map gives that slope anywhere.

    WAVELENGTH: at every temperature step a dispersion fit

        slope(wl) = k + a / L^2 + c / L^4,    L = wl in um

    (a Cauchy-type expansion: away from absorption lines a Faraday rotation
    disperses like 1/L^2 with a 1/L^4 correction; k takes up what the
    two-term form leaves). On the MO rig (2026-12-04) it matches every step
    to the scatter of the data (~0.01 mdeg/mT), so it fills wavelengths a step
    did not measure and lies between the grid points.

    TEMPERATURE: the fitted coefficients are interpolated LINEARLY between
    the steps, no law assumed. A Curie-Weiss form was tried and rejected:
    the measured slope does not grow as 1/(T + 2) on cooling (5, 20 and 50 K
    are alike, so are 100-300 K). Below the coldest or above the warmest
    step the nearest step is used within temperature_tol_k, else NaN.
    """
    temperatures: np.ndarray        # K, the steps (mean measured), sorted
    theta_coef: np.ndarray          # (n_T, 3): k, a, c per step
    eta_coef: np.ndarray
    theta_rms: np.ndarray           # residual RMS per step, slope unit
    eta_rms: np.ndarray
    n_points: np.ndarray            # wavelengths fitted per step
    wl_range: tuple                 # nm, of all fitted data
    tol_k: float = 3.0
    dropped: list = dc_field(default_factory=list)   # noisy steps left out, K

    @staticmethod
    def basis(wl) -> np.ndarray:
        L2 = (np.asarray(wl, float) / 1000.0) ** 2
        return np.stack(np.broadcast_arrays(np.ones_like(L2), 1 / L2, 1 / L2 ** 2), axis=-1)

    def coef_at(self, T):
        Ts = self.temperatures
        if not np.isfinite(T) or T < Ts[0] - self.tol_k or T > Ts[-1] + self.tol_k:
            return None, None
        return (np.array([np.interp(T, Ts, self.theta_coef[:, k]) for k in range(3)]),
                np.array([np.interp(T, Ts, self.eta_coef[:, k]) for k in range(3)]))

    def __call__(self, wl, T):
        ct, ce = self.coef_at(float(T))
        if ct is None:
            nan = np.full(np.shape(wl), np.nan)
            return nan, nan
        A = self.basis(wl)
        return A @ ct, A @ ce


def fit_substrate_map(sub: Substrate, tol_k: float = 3.0) -> SubstrateMap:
    """Fit each temperature step of the slope table in wavelength (see
    SubstrateMap). A step with fewer than MAP_MIN_POINTS wavelengths is left
    out (its temperature is then interpolated from its neighbours)."""
    W = np.asarray(sub.wavelengths, float)
    keep, ct, ce, rt, re, npt = [], [], [], [], [], []
    for i, T in enumerate(sub.temperatures):
        ok = np.isfinite(sub.theta_slope[i]) & np.isfinite(sub.eta_slope[i]) & np.isfinite(W)
        if ok.sum() < MAP_MIN_POINTS or not np.isfinite(T):
            continue
        A = SubstrateMap.basis(W[ok])
        cth = np.linalg.lstsq(A, sub.theta_slope[i][ok], rcond=None)[0]
        cet = np.linalg.lstsq(A, sub.eta_slope[i][ok], rcond=None)[0]
        keep.append(float(T))
        ct.append(cth)
        ce.append(cet)
        rt.append(float(np.sqrt(np.mean((A @ cth - sub.theta_slope[i][ok]) ** 2))))
        re.append(float(np.sqrt(np.mean((A @ cet - sub.eta_slope[i][ok]) ** 2))))
        npt.append(int(ok.sum()))
    if not keep:
        raise ValueError(f"no temperature step has {MAP_MIN_POINTS} wavelengths: no map")
    keep, ct, ce, rt, re, npt = map(np.array, (keep, ct, ce, rt, re, npt))
    # A NOISY STEP is left out: residual > MAP_OUTLIER x the median of the
    # steps, in theta or eta. Seen 2026-12-04: the 150 K GGG step lost a third
    # of its light (intensity check); its slopes scatter 5-9x more than the
    # other steps and bent the whole map around 150 K. Its temperature is
    # then interpolated from the neighbouring steps instead.
    dropped = []
    if keep.size >= 3:
        bad = (rt > MAP_OUTLIER * np.median(rt)) | (re > MAP_OUTLIER * np.median(re))
        if bad.any() and not bad.all():
            dropped = keep[bad].tolist()
            keep, ct, ce, rt, re, npt = (v[~bad] for v in (keep, ct, ce, rt, re, npt))
    fin = W[np.isfinite(W)]
    return SubstrateMap(keep, ct, ce, rt, re, npt, (float(fin.min()), float(fin.max())),
                        tol_k, dropped)


# ---- calibration (from analysis/mo_calibrate.py) ------------------------------

def apply_calibration(s: Settings, path) -> dict:
    """Read mo_calibrate.py's file: its cal_theta / cal_eta go into `s` (where
    the file has them), and the return value is {wavelength_nm: V_sum per W
    of light on the detector}, for the light in mW."""
    with open(path, encoding="utf-8") as f:
        cal = json.load(f)
    summary = cal.get("summary", {})
    if summary.get("cal_theta") is not None:
        s.cal_theta = float(summary["cal_theta"])
    if summary.get("cal_eta") is not None:
        s.cal_eta = float(summary["cal_eta"])
    raw = crosstalk_raw_of(cal)
    if raw is not None:
        s.crosstalk_raw = raw
    for text in summary.get("notes", []):
        s.note("calibration: " + text)
    return {float(k): float(v) for k, v in summary.get("sum_V_per_W", {}).items()}


def crosstalk_raw_of(cal: dict) -> float | None:
    """The eta-theta cross-talk the polariser rotation measured, in RAW units
    (d eta_raw / d theta_raw): its fitted slopes (mo_calibrate's rotation
    step), else an `eta_per_theta` entered with hand-read readings. None when
    the file has neither."""
    pol = cal.get("rotation", {}).get("polariser", {})
    if pol.get("eta_slope") is not None and pol.get("theta_slope"):
        return float(pol["eta_slope"]) / float(pol["theta_slope"])
    if pol.get("eta_per_theta") is not None:
        return float(pol["eta_per_theta"])
    return None


def eta_crosstalk(s: Settings) -> float:
    """k in eta_measured = eta_true + k * theta, in CALIBRATED deg per deg.

    The calibration measures it in raw units. cal_theta and cal_eta then scale
    the two sides differently -- and on the MO rig (2026-12-04) with OPPOSITE
    SIGNS (-0.263 / +0.263), so the raw -0.095 is +0.095 in the calibrated
    angles. Converting here, after any --cal-theta / --cal-eta override, keeps
    the two consistent."""
    if s.eta_per_theta is not None:
        return float(s.eta_per_theta)
    if s.crosstalk_raw is not None and s.cal_theta:
        return float(s.crosstalk_raw) * s.cal_eta / s.cal_theta
    return 0.0


def sum_v_per_w_at(table: dict, wl: float) -> float:
    """V_sum per W at `wl`, interpolated between the calibrated wavelengths
    (the photodiode responsivity is smooth); NaN outside them."""
    if not table:
        return float("nan")
    return _interp_nan(wl, list(table), list(table.values()), 1.0)


# ---- the analysis -----------------------------------------------------------

def analyse(ds: xr.Dataset, s: Settings | None = None,
            substrate: Substrate | None = None, sum_v_per_w: dict | None = None) -> xr.Dataset:
    s = s or Settings()
    n = normalise(ds, s)
    shape = n.theta.shape[:-1]
    per = {k: np.full(shape, np.nan) for k in (
        "theta_F_deg", "eta_F_deg", "theta_offset_deg", "eta_offset_deg",
        "theta_slope_deg_per_unit", "eta_slope_deg_per_unit",
        "substrate_theta_slope", "substrate_eta_slope")}
    per["n_sat_pos"] = np.zeros(shape, int)
    per["n_sat_neg"] = np.zeros(shape, int)
    per["substrate_used"] = np.zeros(shape, int)
    theta = np.full_like(n.theta, np.nan)
    eta = np.full_like(n.eta, np.nan)
    skipped = []

    for idx in np.ndindex(shape):
        B = n.B[idx]
        th_sub = et_sub = 0.0
        if substrate is not None:
            th_sub, et_sub, used = substrate.slopes_at(
                float(n.wavelength[idx]), float(n.temperature[idx]), s)
            per["substrate_used"][idx] = int(used)
            if not used and np.isfinite(n.theta[idx]).any():
                skipped.append((float(n.wavelength[idx]), float(n.temperature[idx])))
        per["substrate_theta_slope"][idx] = th_sub
        per["substrate_eta_slope"][idx] = et_sub
        for name, raw, sub_slope, out in (("theta", n.theta[idx], th_sub, theta),
                                          ("eta", n.eta[idx], et_sub, eta)):
            y = raw - sub_slope * B
            off, yF, slope, npos, nneg = saturation_fit(B, y, s.sat_frac, s.fit_slope)
            per[f"{name}_F_deg"][idx] = yF
            per[f"{name}_offset_deg"][idx] = off
            per[f"{name}_slope_deg_per_unit"][idx] = sub_slope + slope
            per["n_sat_pos"][idx], per["n_sat_neg"][idx] = npos, nneg
            out[idx] = y - off - slope * B
    if skipped:
        s.note(f"substrate: no slope for {len(skipped)} loop(s) (wavelength or "
               f"temperature outside the substrate file; the first: "
               f"{skipped[0][0]:g} nm, {skipped[0][1]:.1f} K). Left uncorrected "
               "(substrate_used = 0); for one GGG temperature pass --substrate-cw")

    dims = n.outer + [n.fdim]
    coords = {d: ds[d] for d in n.outer if d in ds.coords}
    coords[n.fdim] = ds[n.fdim]
    for c in ds.coords:
        if c not in coords and set(ds[c].dims) <= set(dims) and ds[c].dims:
            coords[c] = ds[c]
    out = xr.Dataset(coords=coords)
    u = n.B_units

    def put(name, data, d, units, help_):
        out[name] = (d, data)
        out[name].attrs.update(units=units, help=help_)

    with np.errstate(all="ignore"):
        loop_t = theta / per["theta_F_deg"][..., None]
        loop_e = eta / per["eta_F_deg"][..., None]
    put("B", n.B, dims, u, "measured field at each point (gm08.field)")
    put("V_sum", n.V_sum, dims, "V", "detector sum output minus dark (light intensity)")
    if sum_v_per_w:
        vw = np.vectorize(lambda wl: sum_v_per_w_at(sum_v_per_w, wl))(n.wavelength)
        with np.errstate(all="ignore"):
            put("P_detector_mW", n.V_sum / vw[..., None] * 1e3, dims, "mW",
                "light on the two photodiodes together (V_sum / calibrated V per W)")
    put("theta_raw_deg", n.theta, dims, "deg",
        "rotation, normalised to the intensity, before offset/background removal")
    put("eta_raw_deg", n.eta, dims, "deg",
        "ellipticity, normalised to the intensity, before offset/background removal")
    put("theta_deg", theta, dims, "deg", "rotation loop: offset and linear background removed")
    put("eta_deg", eta, dims, "deg", "ellipticity loop: offset and linear background removed")
    put("theta_loop", loop_t, dims, "1", "rotation loop divided by its saturation value")
    put("eta_loop", loop_e, dims, "1", "ellipticity loop divided by its saturation value")
    o = n.outer
    put("wavelength_nm", n.wavelength, o, "nm", "wavelength of the loop")
    put("temperature_K", n.temperature, o, "K", "mean measured temperature over the loop")
    put("theta_F_deg", per["theta_F_deg"], o, "deg",
        "saturation rotation [theta(+B_sat) - theta(-B_sat)]/2")
    put("eta_F_deg", per["eta_F_deg"], o, "deg",
        "saturation ellipticity [eta(+B_sat) - eta(-B_sat)]/2")
    put("theta_offset_deg", per["theta_offset_deg"], o, "deg", "field-independent rotation offset removed")
    put("eta_offset_deg", per["eta_offset_deg"], o, "deg", "field-independent ellipticity offset removed")
    put("theta_slope_deg_per_unit", per["theta_slope_deg_per_unit"], o, f"deg/{u}",
        "linear background removed from the rotation (substrate + fitted)")
    put("eta_slope_deg_per_unit", per["eta_slope_deg_per_unit"], o, f"deg/{u}",
        "linear background removed from the ellipticity (substrate + fitted)")
    put("substrate_theta_slope", per["substrate_theta_slope"], o, f"deg/{u}",
        "rotation slope of the bare substrate applied to this loop")
    put("substrate_eta_slope", per["substrate_eta_slope"], o, f"deg/{u}",
        "ellipticity slope of the bare substrate applied to this loop")
    put("substrate_used", per["substrate_used"], o, "1", "1 = a substrate slope was subtracted")
    put("n_sat_pos", per["n_sat_pos"], o, "1", "saturated points at +B used in the fit")
    put("n_sat_neg", per["n_sat_neg"], o, "1", "saturated points at -B used in the fit")

    calibrated = not (s.cal_theta == 1.0 and s.cal_eta == 1.0)
    out.attrs.update(n.attrs)
    out.attrs.update({
        "name": f"{ds.attrs.get('name', 'scan')}_faraday",
        "source_name": str(ds.attrs.get("name", "")),
        "sample": str(ds.attrs.get("sample", "")),
        "cal_theta": s.cal_theta, "cal_eta": s.cal_eta,
        "calibrated": int(calibrated),
        "sat_frac": s.sat_frac, "fit_slope": int(s.fit_slope),
        "substrate": substrate.source if substrate is not None else "",
        "substrate_scale": s.substrate_scale,
        "substrate_cw_K": s.substrate_cw_k if s.substrate_cw_k is not None else "",
        "notes": "\n".join(s.notes),
        "comment": ("theta = sqrt2 V2f/(4 J2 Vsum), eta = sqrt2 V1f/(4 J1 Vsum), times "
                    "cal_theta / cal_eta"
                    + (f"; eta - {n.attrs['eta_per_theta_removed']:.4f} theta (cross-talk)"
                       if n.attrs["eta_per_theta_removed"] else "")
                    + ("" if calibrated else " -- NOT CALIBRATED (cal = 1)")),
    })
    return out


# ---- output -----------------------------------------------------------------

PER_LOOP = ["wavelength_nm", "temperature_K", "theta_F_deg", "eta_F_deg",
            "theta_offset_deg", "eta_offset_deg", "theta_slope_deg_per_unit",
            "eta_slope_deg_per_unit", "substrate_used", "n_sat_pos", "n_sat_neg"]


def write_csv(out: xr.Dataset, path: Path) -> None:
    outer = list(out["theta_F_deg"].dims)
    shape = out["theta_F_deg"].shape
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(",".join(outer + PER_LOOP) + "\n")
        for idx in np.ndindex(shape):
            vals = [str(out[d].values[i]) for d, i in zip(outer, idx)]
            vals += [f"{float(out[k].values[idx]):.6g}" for k in PER_LOOP]
            f.write(",".join(vals) + "\n")


# the ordinal blue ramp (dataviz reference palette, steps 250..700): one hue,
# light -> dark, every step clears 2:1 on a white page
RAMP = ["#84b9f3", "#519ced", "#257de0", "#1b64be", "#1757ac", "#0f4a96", "#0e3d7e"]


def _ramp_colour(i, n):
    if n <= 1:
        return RAMP[3]
    return RAMP[round(i * (len(RAMP) - 1) / (n - 1))]


def _broken(B, y, seg):
    """Insert NaN where the field segment changes, so the line from the end
    of the coarse loop (-B_max) to the start of the fine loop is not drawn."""
    if seg is None:
        return B, y
    cut = np.nonzero(np.diff(seg) != 0)[0] + 1
    return np.insert(B.astype(float), cut, np.nan), np.insert(y.astype(float), cut, np.nan)


def loop_groups(out: xr.Dataset) -> list:
    """The loops of one field sweep, grouped by size: [(amplitude, [segment,
    ...]), ...], LARGEST first. A recipe with a coarse loop -A..+A..-A and a
    fine loop -a..+a..-a gives [(A, [0, 1]), (a, [2, 3])]: the major loop and
    the minor one. The amplitude is that of the swept axis (Kepco volts on
    the MO rig). One group (or no segment coordinate) = nothing to split."""
    outer = list(out["theta_F_deg"].dims)
    fdim = [d for d in out["theta_deg"].dims if d not in outer][0]
    segc = fdim + "_segment"
    if segc not in out.coords:
        return []
    seg = out[segc].values
    x = np.abs(out[fdim].values.astype(float))
    amp = {}
    for k in np.unique(seg):
        a = float(np.nanmax(x[seg == k]))
        # segments of one loop reach the same end value (to the step size)
        key = next((b for b in amp if abs(b - a) <= 1e-6 * max(1.0, a)), a)
        amp.setdefault(key, []).append(int(k))
    return sorted(amp.items(), key=lambda kv: -kv[0])


def plot(out: xr.Dataset, path: Path, segments=None, summary: bool = True,
         title: str = "") -> None:
    """The loops (theta, eta) per wavelength, coloured by temperature; with
    `summary` a third row, theta_F / eta_F vs temperature. `segments` = only
    these field segments (one loop group of loop_groups), None = all."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    outer = list(out["theta_F_deg"].dims)
    fdim = [d for d in out["theta_deg"].dims if d not in outer][0]
    tdim = _dim_like(outer, "temperature")
    wdim = _dim_like(outer, "wavelength")
    th = out["theta_deg"].transpose(*outer, fdim).values.copy()
    et = out["eta_deg"].transpose(*outer, fdim).values.copy()
    B = out["B"].transpose(*outer, fdim).values
    segc0 = fdim + "_segment"
    if segments is not None and segc0 in out.coords:
        # the other loops become gaps (NaN): matplotlib neither draws nor
        # autoscales on them, so a minor loop gets its own zoomed axes
        drop = ~np.isin(out[segc0].values, list(segments))
        th[..., drop] = np.nan
        et[..., drop] = np.nan
    keep = [i for i in np.ndindex(th.shape[:-1]) if np.isfinite(th[i]).any()]
    if not keep:
        print("nothing measured yet: no plot")
        return
    wls = sorted({i[outer.index(wdim)] for i in keep}) if wdim else [None]
    ts = sorted({i[outer.index(tdim)] for i in keep}) if tdim else [None]
    ncol = len(wls)
    nrow = 3 if summary else 2
    fig, axes = plt.subplots(nrow, ncol, figsize=(max(6.0, 3.2 * ncol + 1.5), 3.4 * nrow),
                             squeeze=False)
    unit = out["B"].attrs.get("units", "")
    segc = fdim + "_segment"
    seg = out[segc].values if segc in out.coords else None
    for c, w in enumerate(wls):
        for r, (data, lab) in enumerate(((th, "theta (deg)"), (et, "eta (deg)"))):
            ax = axes[r, c]
            for i in keep:
                if wdim and i[outer.index(wdim)] != w:
                    continue
                k = ts.index(i[outer.index(tdim)]) if tdim else 0
                T = float(out["temperature_K"].values[i])
                ax.plot(*_broken(B[i], data[i], seg), "-", lw=1.5, marker="o", ms=3,
                        color=_ramp_colour(len(ts) - 1 - k, len(ts)),
                        label=f"{T:.0f} K" if np.isfinite(T) else "")
            ax.axhline(0, color="#c8c8c8", lw=0.8, zorder=0)
            ax.axvline(0, color="#c8c8c8", lw=0.8, zorder=0)
            ax.grid(color="#eeeeee", lw=0.6)
            if c == 0:
                ax.set_ylabel(lab)
            ax.set_xlabel(f"B ({unit})")
            if w is not None and r == 0:
                ax.set_title(f"{float(out[wdim].values[w]):g} nm")
        axes[0, c].legend(fontsize=7, frameon=False)
    # bottom row: saturation values vs temperature (one panel per wavelength)
    for c, w in enumerate(wls if summary else []):
        ax = axes[2, c]
        sel = [i for i in keep if not wdim or i[outer.index(wdim)] == w]
        T = np.array([out["temperature_K"].values[i] for i in sel])
        o = np.argsort(T)
        for key, col, lab in (("theta_F_deg", "#257de0", "theta_F"),
                              ("eta_F_deg", "#f47230", "eta_F")):
            v = np.array([out[key].values[i] for i in sel])
            ax.plot(T[o], v[o], "-o", lw=1.5, ms=4, color=col, label=lab)
        ax.axhline(0, color="#c8c8c8", lw=0.8, zorder=0)
        ax.grid(color="#eeeeee", lw=0.6)
        ax.set_xlabel("T (K)")
        if c == 0:
            ax.set_ylabel("saturation value (deg)")
        ax.legend(fontsize=7, frameon=False)
    cal = "" if out.attrs.get("calibrated") else "  [NOT CALIBRATED]"
    head = f"{out.attrs.get('sample', '')}{cal}" + (f"  --  {title}" if title else "")
    fig.suptitle(f"{head}\n{out.attrs.get('source_name', '')}",
                 fontsize=10)
    fig.tight_layout()
    fig.savefig(path, dpi=130)
    plt.close(fig)


def plot_substrate_map(sub: Substrate, path: Path) -> None:
    """The substrate map: top, the measured slope of every temperature step
    (points) with its dispersion fit (lines) for theta and eta; bottom, the
    map over wavelength and temperature (colour), steps marked."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    m = sub.model
    W = np.asarray(sub.wavelengths, float)
    wl = np.linspace(m.wl_range[0], m.wl_range[1], 200)
    Tg = np.linspace(m.temperatures[0], m.temperatures[-1], 200)
    fig, axes = plt.subplots(2, 2, figsize=(11.0, 8.0))
    n = m.temperatures.size
    for c, (tab, col, lab) in enumerate(((sub.theta_slope, 0, "theta"),
                                         (sub.eta_slope, 1, "eta"))):
        ax = axes[0, c]
        for i, T in enumerate(m.temperatures):
            colour = _ramp_colour(n - 1 - i, n)
            r = int(np.argmin(np.abs(sub.temperatures - T)))
            ax.plot(W, 1e3 * tab[r], "o", ms=4, color=colour)
            ax.plot(wl, 1e3 * m(wl, T)[col], "-", lw=1.3, color=colour, label=f"{T:.0f} K")
        for T in m.dropped:                  # shown, but not part of the map
            r = int(np.argmin(np.abs(sub.temperatures - T)))
            ax.plot(W, 1e3 * tab[r], "x", ms=5, color="#9a9a9a",
                    label=f"{T:.0f} K left out")
        ax.set_xlabel("wavelength (nm)")
        ax.set_ylabel(f"{lab} slope (mdeg/mT)")
        ax.grid(color="#eeeeee", lw=0.6)
        ax.legend(fontsize=7, frameon=False, ncol=2)
        ax = axes[1, c]
        grid = np.array([1e3 * m(wl, T)[col] for T in Tg])
        im = ax.pcolormesh(wl, Tg, grid, shading="auto", cmap="viridis")
        fig.colorbar(im, ax=ax, label=f"{lab} slope (mdeg/mT)")
        for T in m.temperatures:
            ax.axhline(T, color="white", lw=0.5, alpha=0.6)
        ax.set_xlabel("wavelength (nm)")
        ax.set_ylabel("T (K)")
    fig.suptitle(f"substrate + window background map\n{sub.source}", fontsize=10)
    fig.tight_layout()
    fig.savefig(path, dpi=130)
    plt.close(fig)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("scan", type=Path, help="the MO scan file (.nc)")
    p.add_argument("--substrate", type=Path, action="append", default=[],
                   help="bare-substrate (GGG) scan file (.nc); repeat it for a "
                        "temperature series measured in several files")
    p.add_argument("--substrate-cw", type=float, default=None, metavar="THETA_CW_K",
                   help="scale a one-temperature substrate slope by Curie-Weiss "
                        "(T0 - theta)/(T - theta); GGG ~ -2 K")
    p.add_argument("--substrate-map", action="store_true",
                   help="subtract a smooth temperature/wavelength MAP of the substrate "
                        "slope (a dispersion fit per temperature step, linear in T "
                        "between steps) instead of interpolating the measured grid")
    p.add_argument("--substrate-scale", type=float, default=1.0,
                   help="sample-substrate thickness / reference thickness (default 1)")
    p.add_argument("--calibration", type=Path, default=None,
                   help="calibration file from analysis/mo_calibrate.py (cal_theta, "
                        "cal_eta, and V per W for the light in mW)")
    p.add_argument("--cal-theta", type=float, default=None,
                   help="rotation calibration factor (overrides the file; default 1)")
    p.add_argument("--cal-eta", type=float, default=None,
                   help="ellipticity calibration factor (overrides the file; default 1)")
    p.add_argument("--eta-crosstalk", type=float, default=None, metavar="K",
                   help="remove eta = eta - K*theta, K in calibrated deg/deg (default: "
                        "from the calibration file's polariser rotation; 0 = off)")
    p.add_argument("--retardation", type=float, default=None,
                   help="PEM peak retardation in waves (default: from the file, else 0.383)")
    p.add_argument("--sat-frac", type=float, default=0.8,
                   help="saturated = |B| >= this fraction of max|B| (default 0.8)")
    p.add_argument("--fit-slope", action="store_true",
                   help="also fit a linear background on the saturated branches")
    p.add_argument("--min-sum", type=float, default=1e-3,
                   help="|V_sum| below this (V) counts as no light (default 1 mV)")
    p.add_argument("--phase-sr830", type=float, default=None,
                   help="signal axis of the SR830 in deg (default: found from the data)")
    p.add_argument("--phase-signaloc", type=float, default=None,
                   help="signal axis of the Signaloc in deg (default: found from the data)")
    p.add_argument("--field-dim", default=None, help="name of the field sweep dimension")
    p.add_argument("--wavelength", type=float, default=None,
                   help="wavelength (nm) of a scan with no wavelength axis")
    p.add_argument("--out-dir", type=Path, default=None, help="default: next to the scan")
    p.add_argument("--plot", action="store_true", help="also write a .png")
    a = p.parse_args(argv)

    s = Settings(retardation_waves=a.retardation,
                 sat_frac=a.sat_frac, fit_slope=a.fit_slope, min_sum_v=a.min_sum,
                 phase_sr830_deg=a.phase_sr830, phase_signaloc_deg=a.phase_signaloc,
                 field_dim=a.field_dim, wavelength_nm=a.wavelength,
                 substrate_cw_k=a.substrate_cw, substrate_scale=a.substrate_scale)
    sum_vw = apply_calibration(s, a.calibration) if a.calibration else None
    if a.cal_theta is not None:          # an explicit factor beats the file
        s.cal_theta = a.cal_theta
    if a.cal_eta is not None:
        s.cal_eta = a.cal_eta
    if a.eta_crosstalk is not None:
        s.eta_per_theta = a.eta_crosstalk
    k = eta_crosstalk(s)
    if k:
        s.note(f"eta cross-talk removed: eta - {k:+.4f} x theta (calibrated deg/deg)")
    # load_dataset reads it all and closes the file: the scan may still be
    # writing to it
    ds = xr.load_dataset(a.scan)
    # load_dataset: a substrate scan may still be running too
    sub = (merge_substrates([substrate_from(xr.load_dataset(f), s) for f in a.substrate])
           if a.substrate else None)
    if sub is not None and a.substrate_map:
        sub.model = fit_substrate_map(sub, s.temperature_tol_k)
    out = analyse(ds, s, sub, sum_vw)
    if a.calibration:
        out.attrs["calibration_file"] = str(a.calibration)
    if sub is not None and sub.model is not None:
        m = sub.model
        # the map itself, so the subtraction can be checked from the file
        out.attrs["substrate_map"] = json.dumps({
            "form": "slope(wl) = k + a/L^2 + c/L^4, L = wl/um; linear in T between steps",
            "temperatures_K": m.temperatures.round(3).tolist(),
            "theta_coef_kac": m.theta_coef.tolist(), "eta_coef_kac": m.eta_coef.tolist(),
            "theta_rms": m.theta_rms.tolist(), "eta_rms": m.eta_rms.tolist(),
            "n_wavelengths": m.n_points.tolist(), "wl_range_nm": list(m.wl_range),
            "steps_left_out_K": [round(float(T), 3) for T in m.dropped]})

    folder = a.out_dir or a.scan.parent
    folder.mkdir(parents=True, exist_ok=True)
    stem = a.scan.stem + "_faraday"
    out.to_netcdf(folder / f"{stem}.nc", engine="h5netcdf")
    write_csv(out, folder / f"{stem}.csv")
    print(f"J1 = {out.attrs['J1']:.4f}, J2 = {out.attrs['J2']:.4f} "
          f"(PEM {out.attrs['pem_retardation_waves']} waves)")
    print(f"signal axis: SR830 {out.attrs['signal_axis_sr830_deg']:.1f} deg, "
          f"Signaloc {out.attrs['signal_axis_signaloc_deg']:.1f} deg")
    if sub is not None:
        print(f"substrate grid: T {np.round(sub.temperatures, 1).tolist()} K, "
              f"wavelengths {sub.wavelengths.tolist()} nm")
        if sub.model is not None:
            m = sub.model
            print("substrate map (per temperature step: wavelengths fitted, residual "
                  "RMS theta / eta per field unit):")
            for T, n_, r1, r2 in zip(m.temperatures, m.n_points, m.theta_rms, m.eta_rms):
                print(f"  {T:6.1f} K: {n_:2d} wl, rms {r1:.2e} / {r2:.2e}")
            for T in m.dropped:
                print(f"  {T:6.1f} K: LEFT OUT (residual > {MAP_OUTLIER:g}x the median "
                      "step: noisy); interpolated from its neighbours")
            if a.plot:
                plot_substrate_map(sub, folder / f"{stem}_substrate_map.png")
                print(f"wrote {folder / (stem + '_substrate_map.png')}")
    print(f"wrote {folder / (stem + '.nc')} and .csv")
    if a.plot:
        groups = loop_groups(out)
        if len(groups) <= 1:
            plot(out, folder / f"{stem}.png")
            print(f"wrote {folder / (stem + '.png')}")
        else:
            # the major loop (with theta_F / eta_F vs T) in the usual file, each
            # smaller loop in a figure of its own, zoomed to its own field range
            fdim = [d for d in out["theta_deg"].dims if d not in out["theta_F_deg"].dims][0]
            u = str(out[fdim].attrs.get("units", "")) if fdim in out.coords else ""
            amp, segs = groups[0]
            plot(out, folder / f"{stem}.png", segments=segs,
                 title=f"major loop (+-{amp:g} {u})".replace(" )", ")"))
            print(f"wrote {folder / (stem + '.png')} (major loop)")
            for j, (amp, segs) in enumerate(groups[1:], start=1):
                name = f"{stem}_minor.png" if len(groups) == 2 else f"{stem}_minor{j}.png"
                plot(out, folder / name, segments=segs, summary=False,
                     title=f"minor loop (+-{amp:g} {u})".replace(" )", ")"))
                print(f"wrote {folder / name} (minor loop)")
    if not out.attrs["calibrated"]:
        print("NOT CALIBRATED: --cal-theta / --cal-eta are 1")
    return 0


if __name__ == "__main__":
    sys.exit(main())
