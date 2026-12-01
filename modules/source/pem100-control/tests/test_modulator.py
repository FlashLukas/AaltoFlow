"""The brain (modulator.py) against the simulated controller: adopt-on-start,
the worker's set -> read back -> settle cycle, refusals, and the loud errors.
Offline; the simulator's exchange time is shortened so the suite stays quick.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from pem100 import hwlock
from pem100.backends.sim import SimulatedPEM100
from pem100.config import Config, Sim
from pem100.modulator import Modulator

# a state that differs from the defaults in every field
PRE = Sim(wavelength_nm=532.0, retardation_waves=0.25, inhibited=True, delay_s=0.01)


def _mod(startup=PRE, settle_s=0.05, poll_s=0.1, **hw):
    cfg = Config()
    cfg.hardware.settle_s = settle_s
    cfg.hardware.poll_s = poll_s
    for k, v in hw.items():
        setattr(cfg.hardware, k, v)
    backend = SimulatedPEM100(startup)
    m = Modulator(backend, cfg)
    m.events = []
    m._on_event = lambda lvl, msg: m.events.append((lvl, msg))
    return m, backend


def _wait(pred, timeout=3.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.01)
    return False


# ---- adopt on start -----------------------------------------------------------

def test_start_adopts_and_writes_nothing():
    m, b = _mod()
    m.start()
    try:
        s = m.status()
        assert (s.wavelength_nm, s.retardation_waves, s.inhibited) == (532.0, 0.25, True)
        assert (s.wavelength_target_nm, s.retardation_target_waves, s.inhibit_target) == \
            (532.0, 0.25, True)
        assert not s.busy and s.connected and s.hw_error == "" and s.fault == ""
        time.sleep(0.3)                                 # a few polls too
        assert not any(":" in x for x in b.log), b.log  # only reads, ever
        assert any("adopted" in msg for _, msg in m.events)
    finally:
        m.shutdown()


def test_shutdown_writes_nothing_and_leaves_the_pem_as_it_is():
    m, b = _mod(startup=Sim(inhibited=False, delay_s=0.01))
    m.start()
    m.shutdown()
    assert not any(":" in x for x in b.log)
    assert b._inhibit is False                         # still modulating
    m.shutdown()                                       # twice is fine


# ---- sets ----------------------------------------------------------------------

def test_set_is_confirmed_by_read_back_then_busy_clears():
    m, b = _mod(settle_s=0.2)
    m.start()
    try:
        assert m.set_wavelength(632.8) == 632.8
        s = m.status()
        # the SAME frame that shows the new target says busy (scan settle rule)
        assert s.wavelength_target_nm == 632.8 and s.busy
        assert _wait(lambda: m.status().wavelength_nm == 632.8)
        assert m.status().busy                          # still settling
        assert _wait(lambda: not m.status().busy)
        # write immediately followed by the read-back of the same knob
        i = b.log.index("W:006328")
        assert b.log[i + 1] == "W"
    finally:
        m.shutdown()


def test_target_and_busy_never_disagree_in_any_frame():
    """Sampled from another thread: no frame may show the new target with
    busy False before the read-back confirmed it (gotcha #2 / #17)."""
    m, b = _mod(settle_s=0.0)
    m.start()
    bad = []
    try:
        for target in (600.0, 700.0, 800.0):
            m.set_wavelength(target)
            while True:
                s = m.status()
                if s.wavelength_target_nm == target and not s.busy:
                    if s.wavelength_nm != target:
                        bad.append(s)
                    break
                time.sleep(0.001)
        assert bad == []
    finally:
        m.shutdown()


def test_rounding_to_the_controllers_step():
    m, b = _mod()
    m.start()
    try:
        assert m.set_wavelength(632.86) == 632.9
        assert m.set_retardation(0.3834) == 0.383
        assert _wait(lambda: not m.status().busy)
        s = m.status()
        assert (s.wavelength_nm, s.retardation_waves) == (632.9, 0.383)
    finally:
        m.shutdown()


@pytest.mark.parametrize("call, value", [
    ("set_wavelength", -1.0), ("set_wavelength", 20000.0),
    ("set_wavelength", float("nan")), ("set_wavelength", "abc"),
    ("set_retardation", 1.5), ("set_retardation", -0.1),
    ("set_retardation", float("inf"))])
def test_out_of_range_is_refused_not_clamped(call, value):
    m, b = _mod()
    m.start()
    try:
        before = m.status()
        with pytest.raises(ValueError):
            getattr(m, call)(value)
        after = m.status()
        assert after.wavelength_target_nm == before.wavelength_target_nm
        assert after.retardation_target_waves == before.retardation_target_waves
        assert not after.busy
    finally:
        m.shutdown()


def test_configured_limits_apply():
    m, b = _mod()
    m.cfg.limits.wavelength_min_nm = 400.0
    m.cfg.limits.wavelength_max_nm = 1100.0
    m.start()
    try:
        with pytest.raises(ValueError, match="400"):
            m.set_wavelength(350.0)
        m.set_wavelength(1000.0)
    finally:
        m.shutdown()


def test_inhibit_round_trip():
    m, b = _mod()
    m.start()
    try:
        m.set_inhibit(False)
        assert _wait(lambda: m.status().inhibited is False and not m.status().busy)
        assert b._inhibit is False
        m.set_inhibit(True)
        assert _wait(lambda: m.status().inhibited is True and not m.status().busy)
    finally:
        m.shutdown()


def test_a_newer_set_supersedes_a_pending_one():
    m, b = _mod(startup=Sim(delay_s=0.05), settle_s=0.0)
    m.start()
    try:
        for nm in (600.0, 610.0, 620.0, 630.0):
            m.set_wavelength(nm)
        assert _wait(lambda: not m.status().busy)
        assert m.status().wavelength_nm == 630.0
        assert "W:006300" in b.log
        # the intermediate values were not all written: the queue holds the newest
        assert sum(x.startswith("W:") for x in b.log) < 4
    finally:
        m.shutdown()


def test_not_connected_refuses():
    m, b = _mod()
    with pytest.raises(RuntimeError, match="not connected"):
        m.set_wavelength(600.0)


# ---- loud errors ----------------------------------------------------------------

def test_failed_read_keeps_last_good_value_and_sets_hw_error():
    m, b = _mod(poll_s=0.05)
    m.start()
    try:
        b.fail_reads = 10**6                            # the cable fell out
        assert _wait(lambda: m.status().hw_error != "")
        s = m.status()
        assert s.wavelength_nm == 532.0                 # last good value kept
        assert "wavelength" in s.hw_error
        assert any(lvl == "error" for lvl, _ in m.events)
        b.fail_reads = 0                                # plugged back in
        assert _wait(lambda: m.status().hw_error == "")
    finally:
        m.shutdown()


def test_a_set_that_cannot_be_confirmed_becomes_a_fault():
    m, b = _mod(settle_s=0.0, set_attempts=2)
    m.start()
    try:
        b.fail_writes = 10**6
        m.set_retardation(0.5)
        assert _wait(lambda: m.status().fault != "" and not m.status().busy)
        assert "retardation" in m.status().fault
        assert any(lvl == "error" and "FAILED after 2" in msg for lvl, msg in m.events)
        b.fail_writes = 0
        m.set_retardation(0.5)                          # the next good set clears it
        assert _wait(lambda: m.status().fault == "" and not m.status().busy)
        assert m.status().retardation_waves == 0.5
    finally:
        m.shutdown()


def test_a_read_back_that_disagrees_is_retried_then_a_fault():
    class Stubborn(SimulatedPEM100):
        def set_wavelength_nm(self, nm):
            self._exchange("W:ignored", write=True)    # the box ignores it

    m = Modulator(Stubborn(PRE), Config())
    m.cfg.hardware.settle_s = 0.0
    m.cfg.hardware.set_attempts = 3
    m.start()
    try:
        m.set_wavelength(700.0)
        assert _wait(lambda: m.status().fault != "" and not m.status().busy)
        assert "reads back 532" in m.status().fault
        assert m.backend.log.count("W:ignored") == 3
    finally:
        m.shutdown()


def test_front_panel_change_is_adopted_with_a_warning():
    m, b = _mod(poll_s=0.05)
    m.start()
    try:
        b._tenths = 8000                               # someone turned the knob
        assert _wait(lambda: m.status().wavelength_target_nm == 800.0)
        assert any(lvl == "warn" and "outside this service" in msg
                   for lvl, msg in m.events)
    finally:
        m.shutdown()


def test_controller_that_cannot_report_inhibit():
    class NoInhibitRead(SimulatedPEM100):
        def read_inhibit(self):
            self._exchange("I", write=False)
            return None

    m = Modulator(NoInhibitRead(PRE), Config())
    m.cfg.hardware.settle_s = 0.0
    m.start()
    try:
        s = m.status()
        assert s.inhibit_readable is False
        m.set_inhibit(False)
        assert _wait(lambda: m.status().inhibited is False and not m.status().busy)
    finally:
        m.shutdown()


def test_the_module_copy_of_hwlock_is_the_master():
    master = (Path(__file__).resolve().parents[4] / "suite-common" / "src"
              / "suite_common" / "hwlock.py")
    if not master.exists():
        pytest.skip("suite-common not next to this module (installed on its own)")
    assert Path(hwlock.__file__).read_bytes() == master.read_bytes()
