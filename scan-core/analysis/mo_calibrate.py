"""Calibrate the MO spectrometer's signal chain at the rig (run it after a scan).

    .venv\\Scripts\\python.exe analysis\\mo_calibrate.py detector --wavelengths 520 600 660
    .venv\\Scripts\\python.exe analysis\\mo_calibrate.py lockins
    .venv\\Scripts\\python.exe analysis\\mo_calibrate.py rotation --angles -1 -0.5 0 0.5 1
    .venv\\Scripts\\python.exe analysis\\mo_calibrate.py rotation --element qwp --angles -1 -0.5 0 0.5 1
    .venv\\Scripts\\python.exe analysis\\mo_calibrate.py show

Each step tells you the manual part (block a beam, put the PM400 head in a
beam, turn the polariser) and waits for Enter, then reads the instruments
through their services. Every reading is LIGHT MINUS DARK: the SuperK RF is
switched on, off and on again, so offsets and drifts cancel. The results go
into one calibration file (default out/calibration/<date>_mo_calibration.json),
which mo_faraday.py reads with --calibration.

The helper CHANGES the SuperK RF and wavelength, the PM400 wavelength and
(in "lockins") the SR830 harmonic, and puts each back afterwards. Never run
it while a scan is running.

WHAT IS CALIBRATED, AND WHY
---------------------------
The balanced detector (Thorlabs PDB250A2) gives
    RF output:  V_RF = G_RF (I+ - I-)        DC-coupled; 1 MHz bandwidth at gains 1-6
    monitors:   MONITOR+ and MONITOR-, one photodiode each, DC - 10 kHz
and the home-made PCB adds the two monitors: V_sum = -k G_mon (I+ + I-)
(on SR830 AUX IN 1, negative: an inverting summer). Following the optics
(mo_faraday.py's docstring) through with these gains:

    theta = sqrt2 V_2f / (4 J2 |V_sum|) * k G_mon / G_RF

so the detector's factor is cal_det = k G_mon / G_RF. With ONE beam blocked
only one photodiode is lit, and then |dV_sum / dV_RF| = k G_mon / G_RF
exactly: the "detector" step. The PM400 measures the power P in that beam,
which gives both chains in V/W at that wavelength. The photodiode
responsivity R(lambda) cancels in cal_det, so cal_det must come out the same
at every wavelength and on both diodes: a built-in check. V_sum/P lets
mo_faraday give the light on the detector in mW.

The RF output's DC is read by the Signaloc ("dc"). If its scale is in doubt,
put a BNC T on the RF output into SR830 AUX IN 2 and pass --rf-aux 2: the
SR830's AUX inputs read true volts.

The SR830 reports true RMS volts; the Signaloc's own scale is not known (its
"gain"). The "lockins" step switches the SR830 to harmonic 1 for a moment, so
both lock-ins read the SAME 1f signal:
    signaloc_scale = R_SR830 / R_Signaloc   (true volts per Signaloc volt)
and cal_eta = cal_det * signaloc_scale.

The SIGN is what gains cannot give. The "rotation" step turns the input
polariser by known angles; the polarisation turns with it, so theta must
follow with slope +1. Convention: theta > 0 is the sense in which the
polariser's dial increases. The fitted slope gives the sign of cal_theta and
an end-to-end check of its size: |slope| * cal_det should be 1 within the
dial's accuracy. With --element qwp (a quarter-wave plate after the
polariser, turned from its aligned position by alpha, which gives an
ellipticity of alpha), the same for eta; its sign convention is then "the
handedness a quarter-wave plate turned to +alpha produces".
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mo_faraday as mf  # noqa: E402  (the same formulas and the same axis fold)

# the launcher instances on the MO rig (override with --port name=NNNN)
PORTS = {"superk": 5611, "sr830": 5649, "signaloc": 5647, "pm400": 5617, "pem": 5653}
UNIT_W = {"W": 1.0, "mW": 1e-3, "uW": 1e-6, "nW": 1e-9}
DEFAULT_FILE = Path(__file__).resolve().parents[1] / "out" / "calibration"


class Rig:
    """The services the calibration talks to (ZeroMQ REQ/REP, JSON)."""

    def __init__(self, ports=None, settle_s=1.5, average_s=2.0, poll_s=0.1):
        import zmq
        from suite_common.control import make_identity
        self.zmq = zmq
        self.ctx = zmq.Context.instance()
        self.me = make_identity("script", "MO calibration")
        self.ports = dict(PORTS, **(ports or {}))
        self.settle_s, self.average_s, self.poll_s = settle_s, average_s, poll_s

    def ask(self, name, msg, timeout_ms=5000):
        zmq = self.zmq
        s = self.ctx.socket(zmq.REQ)
        s.setsockopt(zmq.RCVTIMEO, timeout_ms)
        s.setsockopt(zmq.LINGER, 0)
        s.connect(f"tcp://127.0.0.1:{self.ports[name]}")
        try:
            s.send_string(json.dumps(dict(msg, client=self.me)))
            try:
                reply = json.loads(s.recv_string())
            except zmq.Again:
                raise RuntimeError(f"{name} (port {self.ports[name]}) does not answer: "
                                   "is its service running?") from None
        finally:
            s.close()
        if not reply.get("ok"):
            raise RuntimeError(f"{name} refused {msg.get('cmd')}: {reply.get('error')}")
        return reply

    def status(self, name):
        return self.ask(name, {"cmd": "status"})["status"]

    def wait_for(self, name, test, timeout_s, what):
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout_s:
            st = self.status(name)
            if test(st):
                return st
            time.sleep(self.poll_s)
        raise TimeoutError(f"waited {timeout_s:g} s for {what}")

    # ---- actions ----
    def set_rf(self, on: bool):
        self.ask("superk", {"cmd": "set_rf", "on": bool(on)})
        self.wait_for("superk", lambda st: bool(st.get("rf_on")) == bool(on), 10,
                      f"the SuperK RF {'on' if on else 'off'}")

    def set_wavelength(self, nm: float, pm400=True):
        self.ask("superk", {"cmd": "set_wavelength", "wavelength_nm": nm, "line": 1})
        self.wait_for("superk", lambda st: abs(st["wavelength_nm"][0] - nm) < 0.01
                      and st["wavelength_settled"][0], 60, f"the SuperK at {nm} nm")
        # the PEM follows the SuperK by itself (pem100_T follow mode): wait for it,
        # so J1/J2 are right when we read
        self.wait_for("pem", lambda st: abs(float(st.get("wavelength_nm") or 0) - nm) < 0.1
                      and not st.get("busy"), 30, f"the PEM to follow to {nm} nm")
        if pm400:
            self.ask("pm400", {"cmd": "set_wavelength", "wavelength_nm": nm})

    def set_harmonic(self, n: int):
        self.ask("sr830", {"cmd": "set_harmonic", "harmonic": int(n)})
        self.wait_for("sr830", lambda st: int(st.get("harmonic") or 0) == n, 10,
                      f"the SR830 on harmonic {n}")

    def retardation_waves(self):
        st = self.status("pem")
        return float(st.get("retardation_target_waves") or mf.RETARDATION_WAVES_DEFAULT)

    # ---- readings ----
    def read_once(self, pm=False):
        sr = self.status("sr830")["live"]
        sl = self.status("signaloc")["live"]
        r = {"sr_x": sr["x"], "sr_y": sr["y"], "sr_r": sr["r"],
             "sl_x": sl["x"], "sl_y": sl["y"], "sl_r": sl["r"], "sl_dc": sl["dc"]}
        for i, v in enumerate(sr.get("aux_in", [])):
            r[f"aux{i + 1}"] = v
        if pm:
            st = self.status("pm400")
            r["pm_W"] = float(st["value"]) * UNIT_W.get(str(st.get("unit", "W")), 1.0)
        return r

    def average(self, pm=False):
        """Mean of the live values over average_s, after settle_s (the lock-ins
        need ~7 time constants: 0.7 s for the SR830 at 100 ms)."""
        time.sleep(self.settle_s)
        rows, t0 = [], time.monotonic()
        while not rows or time.monotonic() - t0 < self.average_s:
            rows.append(self.read_once(pm))
            time.sleep(self.poll_s)
        return {k: float(np.mean([row[k] for row in rows if row.get(k) is not None]))
                for k in rows[0]}

    def light_minus_dark(self, pm=False):
        """RF on, off, on: (mean of the two 'on') - 'off', for every value.
        The RF is switched on FIRST: a scan's end hook may have left it off."""
        self.set_rf(True)
        on1 = self.average(pm)
        self.set_rf(False)
        try:
            dark = self.average(pm)
        finally:
            self.set_rf(True)
        on2 = self.average(pm)
        on = {k: 0.5 * (on1[k] + on2[k]) for k in on1}
        return {k: on[k] - dark[k] for k in on}, on, dark


def ask_user(key, text):
    """The manual part. `key` names the state the step expects (the tests
    use it to drive a fake rig)."""
    answer = input(f"\n>>> {text}\n    [Enter = done, s = skip, q = quit] ").strip().lower()
    if answer == "q":
        raise KeyboardInterrupt
    return answer != "s"


# ---- the calibration file ---------------------------------------------------

def load(path: Path) -> dict:
    if path.exists():
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return {"created": dt.datetime.now().isoformat(timespec="seconds"),
            "detector": {}, "lockins": {}, "rotation": {}}


def save(cal: dict, path: Path) -> None:
    cal["summary"] = summarise(cal)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cal, f, indent=2)
    print(f"\nsaved {path}")


def summarise(cal: dict) -> dict:
    """The numbers mo_faraday needs, from whatever steps have been done."""
    s = {"notes": []}
    sides = [side for wl in cal.get("detector", {}).values()
             for side in wl.get("sides", {}).values() if side.get("cal_det")]
    if sides:
        c = np.array([side["cal_det"] for side in sides])
        s["cal_det"] = float(c.mean())
        s["cal_det_spread"] = float(c.std() / c.mean()) if c.size > 1 else 0.0
        if s["cal_det_spread"] > 0.03:
            s["notes"].append(f"cal_det varies by {100 * s['cal_det_spread']:.1f} % between "
                              "diodes/wavelengths (expected < 3 %): check the alignment")
    s["sum_V_per_W"] = {wl: float(np.mean([abs(sd["sum_V_per_W"])
                                           for sd in d["sides"].values()
                                           if sd.get("sum_V_per_W")]))
                        for wl, d in cal.get("detector", {}).items()
                        if any(sd.get("sum_V_per_W") for sd in d.get("sides", {}).values())}
    lk = cal.get("lockins", {})
    if lk.get("signaloc_scale"):
        s["signaloc_scale"] = lk["signaloc_scale"]
    rot = cal.get("rotation", {})
    pol, qwp = rot.get("polariser", {}), rot.get("qwp", {})
    # theta: size from the detector step (more precise than a hand-turned
    # dial), sign from the polariser rotation; the rotation alone if that is
    # all there is
    if "cal_det" in s:
        sign = math.copysign(1.0, pol["theta_slope"]) if pol.get("theta_slope") else 1.0
        s["cal_theta"] = sign * s["cal_det"]
        if pol.get("theta_slope"):
            s["theta_end_to_end_check"] = abs(pol["theta_slope"]) * s["cal_det"]
        else:
            s["notes"].append("theta sign not calibrated (no polariser rotation)")
    elif pol.get("theta_slope"):
        s["cal_theta"] = 1.0 / pol["theta_slope"]
    if "cal_det" in s and "signaloc_scale" in s:
        sign = math.copysign(1.0, qwp["eta_slope"]) if qwp.get("eta_slope") else 1.0
        s["cal_eta"] = sign * s["cal_det"] * s["signaloc_scale"]
        if qwp.get("eta_slope"):
            s["eta_end_to_end_check"] = abs(qwp["eta_slope"]) * abs(s["cal_eta"])
        else:
            s["notes"].append("eta sign not calibrated (no quarter-wave plate rotation)")
    elif qwp.get("eta_slope"):
        s["cal_eta"] = 1.0 / qwp["eta_slope"]
    # the eta-theta cross-talk, in the CALIBRATED angles mo_faraday gives
    # (it removes eta - k*theta; the raw ratio changes sign with cal_theta)
    raw = mf.crosstalk_raw_of(cal)
    if raw is not None and s.get("cal_theta") and "cal_eta" in s:
        s["eta_per_theta"] = raw * s["cal_eta"] / s["cal_theta"]
    return s


# ---- the steps --------------------------------------------------------------

def step_detector(rig: Rig, cal: dict, wavelengths, rf_key="sl_dc", ask=ask_user):
    start = rig.status("superk")["wavelength_nm"][0]
    try:
        for wl in wavelengths:
            print(f"\n=== {wl:g} nm ===")
            rig.set_wavelength(wl)
            entry = {"wavelength_nm": wl, "rf_reading": rf_key, "sides": {}}
            for side, other in (("+", "-"), ("-", "+")):
                if not ask(f"head:{side}", f"Put the PM400 head in the beam to the "
                           f"detector input marked {side}, just in front of it."):
                    continue
                d_pm, _, _ = rig.light_minus_dark(pm=True)
                if not ask(f"block:{other}", f"Take the head out and BLOCK the beam to "
                           f"input {other}: only input {side} is lit."):
                    continue
                d, on, dark = rig.light_minus_dark()
                p = d_pm["pm_W"]
                rf, sm = d[rf_key], d["aux1"]
                res = {"P_W": p, "dRF_V": rf, "dSum_V": sm,
                       "cal_det": abs(sm / rf) if rf else None,
                       "rf_V_per_W": rf / p if p else None,
                       "sum_V_per_W": sm / p if p else None,
                       "on": on, "dark": dark}
                entry["sides"][side] = res
                print(f"  input {side}: P = {p * 1e6:.2f} uW, dRF = {rf * 1e3:+.3f} mV, "
                      f"dSum = {sm * 1e3:+.2f} mV -> cal_det = {res['cal_det']:.4f}, "
                      f"RF {res['rf_V_per_W']:.4g} V/W, sum {res['sum_V_per_W']:.4g} V/W")
            ask("unblock", "Unblock both beams (and take the head out).")
            cal.setdefault("detector", {})[f"{wl:g}"] = entry
    finally:
        rig.set_wavelength(start, pm400=False)


def step_lockins(rig: Rig, cal: dict, ask=ask_user):
    if not ask("lockins", "Both beams free, the field at saturation (a steady 1f "
               "signal). The SR830 goes to harmonic 1 for a moment."):
        return
    h0 = int(rig.status("sr830").get("harmonic") or 2)
    try:
        rig.set_harmonic(1)
        d, _, _ = rig.light_minus_dark()
    finally:
        rig.set_harmonic(h0)
    sl_gain = rig.status("signaloc").get("gain")
    # light minus dark on X and Y, THEN the magnitude: R itself does not
    # subtract (|signal + offset| - |offset| is not |signal|)
    r_sr = math.hypot(d["sr_x"], d["sr_y"])
    r_sl = math.hypot(d["sl_x"], d["sl_y"])
    scale = r_sr / r_sl if r_sl else None
    cal["lockins"] = {"sr830_R_h1_V": r_sr, "signaloc_R_V": r_sl,
                      "signaloc_gain": sl_gain, "signaloc_scale": scale}
    print(f"  SR830 (h1) R = {r_sr * 1e3:.3f} mV, Signaloc R = {r_sl * 1e3:.3f} mV "
          f"(gain {sl_gain}) -> signaloc_scale = {scale:.4f}")
    print("  The scale belongs to this Signaloc gain: redo it after changing the gain.")


def raw_angles(rows, dark, waves):
    """theta_raw, eta_raw (deg, uncalibrated) for a list of readings, with the
    signal axes found from the readings themselves (mo_faraday's fold)."""
    d0 = 2 * math.pi * waves
    j1, j2 = mf.bessel_j(1, d0), mf.bessel_j(2, d0)

    def col(k):
        return np.array([r[k] - dark[k] for r in rows], float)
    vs = np.abs(col("aux1"))
    out = {}
    for name, xk, yk, j in (("theta", "sr_x", "sr_y", j2), ("eta", "sl_x", "sl_y", j1)):
        x, y = col(xk), col(yk)
        phi = mf.signal_axis_deg(x[None, :], y[None, :])
        v = x * math.cos(math.radians(phi)) + y * math.sin(math.radians(phi))
        out[name] = np.degrees(math.sqrt(2) * v / (4 * j * vs))
        out[name + "_axis_deg"] = phi
    return out


def step_rotation(rig: Rig, cal: dict, angles, element="polariser", ask=ask_user):
    what = "input polariser" if element == "polariser" else "quarter-wave plate"
    if not ask(f"{element}:start", f"Both beams free, NO field. Set the {what} to its "
               "zero (for the plate: aligned with the polariser)."):
        return
    rig.set_rf(False)
    try:
        dark1 = rig.average()
    finally:
        rig.set_rf(True)
    rows, done = [], []
    for a in angles:
        if not ask(f"{element}:{a:g}", f"Turn the {what} to {a:+g} deg."):
            continue
        rows.append(rig.average())
        done.append(a)
    ask(f"{element}:end", f"Put the {what} back to zero.")
    rig.set_rf(False)
    try:
        dark2 = rig.average()
    finally:
        rig.set_rf(True)
    if len(done) < 2:
        print("  fewer than two angles: nothing fitted")
        return
    dark = {k: 0.5 * (dark1[k] + dark2[k]) for k in dark1}
    ang = raw_angles(rows, dark, rig.retardation_waves())
    res = {"angles_deg": done, "theta_raw_deg": ang["theta"].tolist(),
           "eta_raw_deg": ang["eta"].tolist(),
           "theta_slope": float(np.polyfit(done, ang["theta"], 1)[0]),
           "eta_slope": float(np.polyfit(done, ang["eta"], 1)[0]),
           "axis_sr830_deg": ang["theta_axis_deg"], "axis_signaloc_deg": ang["eta_axis_deg"]}
    cal.setdefault("rotation", {})[element] = res
    print(f"  slopes (raw deg per deg): theta {res['theta_slope']:+.4f}, "
          f"eta {res['eta_slope']:+.4f}")


def show(cal: dict) -> None:
    s = summarise(cal)
    print(json.dumps({k: v for k, v in s.items() if k != "notes"}, indent=2))
    for n in s["notes"]:
        print("note: " + n)


def main(argv=None, rig=None, ask=ask_user) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("step", choices=["detector", "lockins", "rotation", "show"])
    p.add_argument("--file", type=Path, default=None,
                   help="calibration file (default out/calibration/<date>_mo_calibration.json)")
    p.add_argument("--wavelengths", type=float, nargs="+", default=[520.0, 600.0, 660.0])
    p.add_argument("--angles", type=float, nargs="+", default=[-1.0, -0.5, 0.0, 0.5, 1.0])
    p.add_argument("--element", choices=["polariser", "qwp"], default="polariser")
    p.add_argument("--rf-aux", type=int, default=None,
                   help="read the RF output's DC on this SR830 AUX IN (1-4) "
                        "instead of the Signaloc's dc")
    p.add_argument("--yes", action="store_true",
                   help="no prompts: the manual part is already done (e.g. the "
                        "lockins step with the field already set)")
    p.add_argument("--port", action="append", default=[], metavar="NAME=PORT",
                   help=f"service port override; defaults {PORTS}")
    a = p.parse_args(argv)

    if a.yes:
        def ask(key, text):            # noqa: F811 -- the prompt, printed only
            print(f"\n>>> {text}  [--yes: assumed done]")
            return True
    path = a.file or DEFAULT_FILE / f"{dt.date.today():%Y-%m-%d}_mo_calibration.json"
    cal = load(path)
    if a.step == "show":
        show(cal)
        return 0
    if rig is None:
        ports = {k: int(v) for k, v in (x.split("=", 1) for x in a.port)}
        rig = Rig(ports)
    rf_at_start = bool(rig.status("superk").get("rf_on"))   # put back at the end
    try:
        if a.step == "detector":
            step_detector(rig, cal, a.wavelengths,
                          f"aux{a.rf_aux}" if a.rf_aux else "sl_dc", ask)
        elif a.step == "lockins":
            step_lockins(rig, cal, ask)
        else:
            step_rotation(rig, cal, a.angles, a.element, ask)
    except KeyboardInterrupt:
        print("\nstopped: saving what was measured")
    finally:
        rig.set_rf(rf_at_start)
    save(cal, path)
    show(cal)
    return 0


if __name__ == "__main__":
    sys.exit(main())
