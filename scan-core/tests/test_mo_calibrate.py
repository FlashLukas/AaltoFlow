"""analysis/mo_calibrate.py recovers known detector gains from a simulated rig.

The fake rig answers the same status/verbs as the services and computes the
lock-in and AUX readings FORWARD from the optics (mo_faraday's docstring) and
the balanced detector's gains (PDB250A2: RF output G_RF (I+ - I-), the PCB
sum -k G_mon (I+ + I-)). The manual parts (block a beam, head in a beam, turn
the polariser) are applied to the fake by the `ask` hook. No ZeroMQ, no
hardware.
"""

from __future__ import annotations

import importlib.util
import math
import sys
from pathlib import Path

import pytest

_DIR = Path(__file__).resolve().parents[1] / "analysis"
for _name in ("mo_faraday", "mo_calibrate"):
    if _name not in sys.modules:
        _spec = importlib.util.spec_from_file_location(_name, _DIR / f"{_name}.py")
        _mod = importlib.util.module_from_spec(_spec)
        sys.modules[_name] = _mod                  # dataclasses look their module up there
        _spec.loader.exec_module(_mod)
mc = sys.modules["mo_calibrate"]

G_RF = 31e3          # V/A, the RF output at some gain step
KG_MON = 20e3        # V/A, PCB gain x monitor transimpedance
RESP = 0.3           # A/W at the wavelength
P_BEAM = 30e-6       # W per Wollaston beam
SL_SCALE = 2.8       # Signaloc volts per true volt
SL_AXIS = 79.0       # the Signaloc's signal axis, deg
ETA_SAT = 0.5        # deg, the sample's ellipticity in the lockins step
J = {n: mc.mf.bessel_j(n, 2 * math.pi * 0.383) for n in (1, 2)}


class FakeRig(mc.Rig):
    def __init__(self):                              # no ZeroMQ
        self.ports = dict(mc.PORTS)
        self.settle_s = self.average_s = self.poll_s = 0.0
        self.rf, self.wl, self.harmonic = True, 550.0, 2
        self.blocked, self.head = None, None         # "+" / "-"
        self.angle = {"polariser": 0.0, "qwp": 0.0}
        self.eta_sample = 0.0

    def ask(self, name, msg, timeout_ms=5000):
        cmd = msg["cmd"]
        if cmd == "status":
            return {"ok": True, "status": self._status(name)}
        if cmd == "set_rf":
            self.rf = msg["on"]
        elif cmd == "set_wavelength" and name == "superk":
            self.wl = msg["wavelength_nm"]
        elif cmd == "set_harmonic":
            self.harmonic = msg["harmonic"]
        return {"ok": True}

    def _powers(self):
        p = P_BEAM if self.rf else 0.0
        lit = {s: p if s not in (self.blocked, self.head) else 0.0 for s in "+-"}
        return lit, (p if self.head else 0.0)

    def _status(self, name):
        lit, pm = self._powers()
        th = math.radians(self.angle["polariser"] + self.angle["qwp"])
        et = math.radians(self.angle["qwp"] + self.eta_sample)
        i_p, i_m = RESP * lit["+"], RESP * lit["-"]
        # P+- = P (1 +- m), m = 2 theta cos(delta) - 2 eta sin(delta): the
        # modulated part of I+ - I- is (I+ + I-) m
        tot = i_p + i_m
        v2f = G_RF * tot * 2 * th * 2 * J[2] / math.sqrt(2)
        v1f = -G_RF * tot * 2 * et * 2 * J[1] / math.sqrt(2)
        dc = G_RF * (i_p - i_m) + 0.4e-3              # + an amplifier offset
        aux1 = -KG_MON * tot - 2e-3                   # inverting summer + offset
        if name == "superk":
            return {"rf_on": self.rf, "wavelength_nm": [self.wl], "wavelength_settled": [True]}
        if name == "pem":
            return {"wavelength_nm": self.wl, "busy": False, "retardation_target_waves": 0.383}
        if name == "pm400":
            return {"value": pm + 1e-9, "unit": "W"}
        if name == "sr830":
            x = v2f if self.harmonic == 2 else v1f
            return {"harmonic": self.harmonic, "live": {
                "x": x + 1e-6, "y": 0.0, "r": abs(x + 1e-6), "aux_in": [aux1, 0, 0, 0]}}
        if name == "signaloc":
            a = math.radians(SL_AXIS)
            return {"gain": "9 dB", "live": {
                "x": SL_SCALE * v1f * math.cos(a), "y": SL_SCALE * v1f * math.sin(a),
                "r": abs(SL_SCALE * v1f), "dc": dc}}
        raise KeyError(name)

    def act(self, key, text):                        # the operator
        what, _, arg = key.partition(":")
        if what == "head":
            self.head, self.blocked = arg, None
        elif what == "block":
            self.head, self.blocked = None, arg
        elif what == "unblock":
            self.head = self.blocked = None
        elif what == "lockins":
            self.eta_sample = ETA_SAT
        elif what in self.angle:
            self.eta_sample = 0.0
            self.angle[what] = 0.0 if arg in ("start", "end") else float(arg)
        return True


def test_detector_step_gives_the_gain_ratio_and_the_V_per_W():
    rig, cal = FakeRig(), mc.load(Path("nonexistent.json"))
    mc.step_detector(rig, cal, [520.0, 600.0], ask=rig.act)
    s = mc.summarise(cal)
    assert s["cal_det"] == pytest.approx(KG_MON / G_RF, rel=1e-6)
    assert s["cal_det_spread"] == pytest.approx(0.0, abs=1e-9)
    assert s["sum_V_per_W"]["520"] == pytest.approx(KG_MON * RESP, rel=1e-3)
    side = cal["detector"]["600"]["sides"]["+"]
    assert side["rf_V_per_W"] == pytest.approx(G_RF * RESP, rel=1e-3)
    assert rig.wl == 550.0 and rig.rf                 # put back as found
    assert "theta sign not calibrated" in " ".join(s["notes"])


def test_lockins_step_gives_the_signaloc_scale_and_restores_harmonic_2():
    rig, cal = FakeRig(), mc.load(Path("nonexistent.json"))
    mc.step_lockins(rig, cal, ask=rig.act)
    assert cal["lockins"]["signaloc_scale"] == pytest.approx(1 / SL_SCALE, rel=1e-4)
    assert rig.harmonic == 2


def test_polariser_rotation_gives_the_sign_and_closes_the_loop():
    rig, cal = FakeRig(), mc.load(Path("nonexistent.json"))
    mc.step_detector(rig, cal, [550.0], ask=rig.act)
    mc.step_lockins(rig, cal, ask=rig.act)
    mc.step_rotation(rig, cal, [-1, -0.5, 0, 0.5, 1], "polariser", ask=rig.act)
    mc.step_rotation(rig, cal, [-1, -0.5, 0, 0.5, 1], "qwp", ask=rig.act)
    s = mc.summarise(cal)
    # raw theta per degree of polariser = G_RF / (k G_mon) = 1 / cal_det
    assert cal["rotation"]["polariser"]["theta_slope"] == pytest.approx(G_RF / KG_MON, rel=1e-3)
    assert s["cal_theta"] == pytest.approx(KG_MON / G_RF, rel=1e-6)
    assert s["theta_end_to_end_check"] == pytest.approx(1.0, rel=1e-3)
    assert s["eta_end_to_end_check"] == pytest.approx(1.0, rel=1e-3)
    assert not s["notes"]


def test_command_line_writes_the_file_and_mo_faraday_reads_it(tmp_path):
    rig = FakeRig()
    f = tmp_path / "cal.json"
    assert mc.main(["detector", "--wavelengths", "540", "560", "--file", str(f)],
                   rig=rig, ask=rig.act) == 0
    rig.eta_sample = ETA_SAT                         # --yes: the field is already set
    assert mc.main(["lockins", "--file", str(f), "--yes"], rig=rig) == 0
    cal = mc.load(f)
    assert cal["summary"]["cal_det"] == pytest.approx(KG_MON / G_RF, rel=1e-6)
    s = mc.mf.Settings()
    sum_vw = mc.mf.apply_calibration(s, f)
    assert s.cal_theta == pytest.approx(KG_MON / G_RF, rel=1e-6)
    assert s.cal_eta == pytest.approx(KG_MON / G_RF / SL_SCALE, rel=1e-4)
    # 550 nm lies between the calibrated 540 and 560: interpolated
    assert mc.mf.sum_v_per_w_at(sum_vw, 550.0) == pytest.approx(KG_MON * RESP, rel=1e-3)
    assert mc.mf.sum_v_per_w_at(sum_vw, 600.0) != mc.mf.sum_v_per_w_at(sum_vw, 600.0)  # NaN
