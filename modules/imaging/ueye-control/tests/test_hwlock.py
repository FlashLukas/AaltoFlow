"""One camera, one service: the real backend claims CAMERA::<serial> (the same
spelling as camera-control) BEFORE is_InitCamera, and gives it back on close or
on a failed open. The simulator claims nothing. Runs offline against the fake
pyueye; the lock folder is a per-test temp folder (conftest)."""

import sys

import pytest

from fake_pyueye import FakeUeye, install
from ueye import hwlock
from ueye.backends.sim import SimulatedCamera
from ueye.backends.ueye import UeyeCamera, UeyeError
from ueye.config import Config


def test_second_open_of_the_same_camera_is_refused(monkeypatch):
    fake = FakeUeye()
    install(monkeypatch, fake)
    a = UeyeCamera()
    a.open()
    fake.calls.clear()
    b = UeyeCamera(serial="4002000001")
    with pytest.raises(hwlock.HardwareBusy, match="ueye"):
        b.open()
    assert "is_InitCamera" not in fake.calls       # not one byte went to the camera
    a.close()


def test_the_claim_is_the_camera_modules_spelling(monkeypatch):
    install(monkeypatch, FakeUeye())
    other = hwlock.claim("CAMERA::4002000001", "camera")    # camera-control holds it
    with pytest.raises(hwlock.HardwareBusy, match="camera"):
        UeyeCamera().open()
    other.release()


def test_a_different_camera_is_not_blocked(monkeypatch):
    install(monkeypatch, FakeUeye(cameras=[(1, "4002000001", "A"), (2, "4002000002", "B")]))
    a, b = UeyeCamera(serial="4002000001"), UeyeCamera(serial="4002000002")
    a.open()
    b.open()
    a.close()
    b.close()


def test_close_releases_the_claim(monkeypatch):
    fake = FakeUeye()
    install(monkeypatch, fake)
    a = UeyeCamera()
    a.open()
    assert len(hwlock.held()) == 1
    a.close()
    assert hwlock.held() == []
    assert fake.calls[-2:] == ["is_FreeImageMem", "is_ExitCamera"]
    b = UeyeCamera()
    b.open()                                       # free again
    b.close()


def test_a_failed_init_releases_the_claim_and_writes_nothing(monkeypatch):
    fake = FakeUeye(fail_init=True)
    install(monkeypatch, fake)
    with pytest.raises(UeyeError, match="IS_CANT_OPEN_DEVICE"):
        UeyeCamera().open()
    assert hwlock.held() == []
    assert "is_SetColorMode" not in fake.calls and "is_AllocImageMem" not in fake.calls
    assert not any(c in fake.calls for c in FakeUeye.WRITES)


def test_a_failure_after_init_exits_the_camera_and_releases(monkeypatch):
    fake = FakeUeye()
    install(monkeypatch, fake)

    def boom(*a):
        raise RuntimeError("no memory")
    monkeypatch.setattr(sys.modules["pyueye.ueye"], "is_AllocImageMem", boom)
    with pytest.raises(RuntimeError):
        UeyeCamera().open()
    assert fake.calls[-1] == "is_ExitCamera"
    assert hwlock.held() == []


def test_the_simulator_claims_nothing():
    s = SimulatedCamera(Config())
    s.open()
    assert hwlock.held() == []
    s.close()


def test_the_module_copy_of_hwlock_is_the_master():
    # tools/check_modules.py checks this too; here it fails fast in the module's
    # own test run if someone edits the copy instead of the master.
    from pathlib import Path
    master = Path(__file__).resolve().parents[4] / "suite-common" / "src" / "suite_common" / "hwlock.py"
    if not master.is_file():
        pytest.skip("module installed on its own, no suite-common next to it")
    copy = Path(hwlock.__file__)
    assert copy.read_bytes() == master.read_bytes()
