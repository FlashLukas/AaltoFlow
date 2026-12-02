"""The real uEye backend against a FAKE pyueye (fake_pyueye.py): which camera
it picks, what open() sends (and, above all, what it does NOT send), how it
reads ranges, and that a frame survives a padded image-memory pitch."""

import numpy as np
import pytest

from fake_pyueye import FakeUeye, install
from ueye.backends.ueye import UeyeCamera, UeyeError
from ueye.camera import Camera
from ueye.config import Config


def _cfg():
    cfg = Config()
    cfg.view.live_at_start = False
    return cfg


def test_open_sequence_and_nothing_written(monkeypatch):
    fake = FakeUeye()
    install(monkeypatch, fake)
    cam = UeyeCamera()
    cam.open()
    assert fake.calls == ["is_GetNumberOfCameras", "is_GetCameraList", "is_InitCamera",
                          "is_GetSensorInfo", "is_SetColorMode", "is_AllocImageMem",
                          "is_SetImageMem"]
    assert fake.opened_device == 100               # by DEVICE id, from the list
    assert fake.mode == 6                          # MONO8 on a mono sensor
    info = cam.info()
    assert info["serial"] == "4002000001" and (info["width"], info["height"]) == (64, 48)
    assert info["color"] is False
    cam.close()


def test_the_brain_adopts_and_writes_nothing_at_start(monkeypatch):
    fake = FakeUeye(exposure=7.5, gain=12, fps=15.0)
    install(monkeypatch, fake)
    brain = Camera(UeyeCamera(), _cfg())
    brain.start(run=False)
    st = brain.status()
    assert (st.exposure_ms, st.gain, st.frame_rate_fps) == (7.5, 12, 15.0)
    assert (st.exposure_set_ms, st.gain_set) == (7.5, 12)   # adopted as the echo too
    assert st.pixel_clock_MHz == 24                # the driver's, untouched
    assert not any(c in fake.calls for c in FakeUeye.WRITES)
    brain.shutdown()


def test_exposure_range_comes_from_the_camera_and_follows_fps(monkeypatch):
    fake = FakeUeye(fps=10.0)
    install(monkeypatch, fake)
    brain = Camera(UeyeCamera(), _cfg())
    brain.start(run=False)
    # the longest exposure at the slowest frame rate: 1/0.5 fps minus the
    # camera's read-out overhead (100 ms frame - 99.9 ms exposure = 0.1 ms)
    assert brain.exposure_limits()[1] == pytest.approx(1999.9)
    assert brain.frame_rate_limits() == pytest.approx((0.5, 25.0))
    brain.set_exposure(80.0)
    brain.set_frame_rate(20.0)               # 80 ms no longer fits in a 50 ms frame
    brain.step()
    st = brain.status()
    assert st.frame_rate_fps == 20.0
    assert st.exposure_ms == pytest.approx(49.9)    # re-clamped to the new range
    assert st.exposure_set_ms == pytest.approx(49.9)
    assert not st.settings_pending
    assert fake.calls.count("is_SetFrameRate(SET)") == 1
    brain.shutdown()


def test_select_by_serial_and_by_id_and_unknown_serial(monkeypatch):
    fake = FakeUeye(cameras=[(1, "4002000001", "A"), (5, "4002000005", "B")])
    install(monkeypatch, fake)
    cam = UeyeCamera(serial="4002000005")
    cam.open()
    assert fake.opened_device == 101 and cam.info()["model"] == "B"
    cam.close()
    cam = UeyeCamera(camera_id=5)
    cam.open()
    assert fake.opened_device == 101
    cam.close()
    with pytest.raises(UeyeError, match="found: A S/N 4002000001"):
        UeyeCamera(serial="nope").open()


def test_no_camera(monkeypatch):
    install(monkeypatch, FakeUeye(cameras=[]))
    with pytest.raises(UeyeError, match="no uEye camera found"):
        UeyeCamera().open()


def test_grab_drops_the_pitch_padding(monkeypatch):
    fake = FakeUeye()
    install(monkeypatch, fake)
    cam = UeyeCamera()
    cam.open()
    f = cam.grab(1.0)
    assert f.shape == (48, 64) and f.dtype == np.uint8
    assert np.array_equal(f, fake.expected())
    assert "is_FreezeVideo" in fake.calls
    cam.close()


def test_colour_sensor_gives_rgb_and_mono_on_request(monkeypatch):
    fake = FakeUeye(color=True)
    install(monkeypatch, fake)
    cam = UeyeCamera()
    cam.open()
    assert fake.mode == 0x81 and cam.info()["color"] is True
    f = cam.grab(1.0)
    assert f.shape == (48, 64, 3)
    assert np.array_equal(f[:, :, 1], fake.expected())
    cam.close()
    cam = UeyeCamera(color="mono")
    cam.open()
    assert fake.mode == 6 and cam.grab(1.0).shape == (48, 64)
    cam.close()


def test_setters_go_through_and_read_back(monkeypatch):
    fake = FakeUeye()
    install(monkeypatch, fake)
    cam = UeyeCamera()
    cam.open()
    assert cam.set_exposure_ms(10.004) == pytest.approx(10.0)   # quantised by the camera
    assert cam.set_gain(40) == 40
    assert cam.set_frame_rate(12.0) == 12.0
    cam.close()


def test_a_full_snapshot_through_the_brain(monkeypatch):
    fake = FakeUeye()
    install(monkeypatch, fake)
    brain = Camera(UeyeCamera(), _cfg())
    brain.start(run=False)
    n = brain.snapshot()
    brain.step()
    st = brain.status()
    assert st.acq_id == n and not st.acquiring and st.sample["acq_id"] == n
    assert np.array_equal(brain._frame("sample")[0], fake.expected())
    brain.shutdown()


def test_colour_mode_byte_from_a_pyueye_c_char():
    # Found on the MO PC's UI124xSE-C (2026-12-02): pyueye hands
    # SENSORINFO.nColorMode back as its own c_char OBJECT whose .value is
    # bytes (b'\x02' = Bayer colour). _byte() turned that into int(b'\x02')
    # and the real service could not start.
    from ueye.backends.ueye import _byte

    class CChar:                                   # what pyueye returns
        def __init__(self, raw):
            self.value = raw
    assert _byte(CChar(b"\x02")) == 2              # colour (Bayer)
    assert _byte(CChar(b"\x01")) == 1              # monochrome
    assert _byte(b"\x02") == 2                     # plain bytes still work
    assert _byte(3) == 3                           # and a plain int
