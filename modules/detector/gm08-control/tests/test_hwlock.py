"""One physical meter, one service (Lukas: "the same instrument has to be
defined by the same physical address").

The real backend claims "HID::04D8:0002" in open() through hwlock.py, before a
single report goes to the meter. These tests use the fake Windows HID layer
from test_gm08_backend.py, so they run offline; the lock folder is a temp
folder (conftest.py sets AALTOFLOW_LOCK_DIR)."""

import os
import subprocess
import sys

import pytest

from gm08 import hwlock
from gm08.backends import gm08 as real
from gm08.config import Config
from gm08.sim_system import build_sim_system

from test_gm08_backend import fake  # noqa: F401  (the fixture)

HERE = os.path.dirname(__file__)
ROOT = os.path.abspath(os.path.join(HERE, ".."))


def test_copy_is_identical_to_the_master():
    master = os.path.join(ROOT, "..", "..", "..", "suite-common", "src",
                          "suite_common", "hwlock.py")
    if not os.path.isfile(master):
        pytest.skip("suite-common not next to this module (installed on its own)")
    with open(master, "rb") as a, open(hwlock.__file__, "rb") as b:
        assert a.read() == b.read()


def test_second_open_is_refused_before_it_reaches_the_meter(fake):
    a = real.HirstGM08()
    a.open()
    try:
        sent = len(fake.meter.sent)
        with pytest.raises(hwlock.HardwareBusy, match="gm08"):
            real.HirstGM08().open()
        assert len(fake.meter.sent) == sent
    finally:
        a.close()


def test_close_releases_the_address(fake):
    a = real.HirstGM08()
    a.open()
    assert [h["module"] for h in hwlock.held()] == ["gm08"]
    a.close()
    assert hwlock.held() == []
    b = real.HirstGM08()
    b.open()                                # would raise if the claim leaked
    b.close()
    a.close()                               # a second close is harmless


def test_a_failing_brain_start_releases_the_address(fake, monkeypatch):
    """The brain reads probe and mode after open(); if that fails half way
    the backend is closed, so the claim does not outlive the failed start."""
    from gm08.gaussmeter import Gaussmeter
    backend = real.HirstGM08()

    def boom():
        raise real.Gm08Error("probe query failed")
    monkeypatch.setattr(backend, "read_probe", boom)
    with pytest.raises(real.Gm08Error):
        Gaussmeter(backend, Config()).start(poll=False)
    assert hwlock.held() == []


def test_the_simulator_claims_nothing():
    meter, _ = build_sim_system(Config(), realtime=False)
    meter.start(poll=False)
    try:
        assert hwlock.held() == []
    finally:
        meter.shutdown()


def test_service_refuses_busy_meter_with_one_clean_line(_private_lock_dir):
    """run_service.py --real on a claimed meter: exit code 4, one ASCII line
    on stderr naming the address and the holder, no traceback. The claim
    fails before any HID call, so this runs offline."""
    held = hwlock.claim("HID::04D8:0002", "gm08")
    try:
        env = dict(os.environ, AALTOFLOW_LOCK_DIR=str(_private_lock_dir),
                   PYTHONIOENCODING="cp1252")   # a pipe on Windows (gotcha #14)
        p = subprocess.run(
            [sys.executable, os.path.join(ROOT, "scripts", "run_service.py"), "--real",
             "--device", "HID::04D8:0002", "--cmd-port", "17390", "--pub-port", "17391"],
            capture_output=True, text=True, env=env, timeout=60)
    finally:
        held.release()
    assert p.returncode == 4
    assert "Traceback" not in p.stderr
    err = [ln for ln in p.stderr.splitlines() if ln.strip()]
    assert len(err) == 1, p.stderr
    assert "04D8:0002" in err[0] and "gm08" in err[0] and f"pid {os.getpid()}" in err[0]
    assert err[0].isascii()
