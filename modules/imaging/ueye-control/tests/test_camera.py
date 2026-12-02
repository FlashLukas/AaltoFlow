"""The brain (camera.py) on the simulator, driven by hand with step()."""

import json
import math

import numpy as np
import pytest

from ueye import imaging
from ueye.backends.sim import SimulatedCamera
from ueye.camera import Camera
from ueye.config import Config
from ueye.sim_system import build_sim_system


def _cam(**kw):
    cfg = Config()
    cfg.view.live_at_start = kw.pop("live", False)
    cam, sim = build_sim_system(cfg, realtime=False, seed=2)
    events = []
    cam._on_event = lambda level, msg: events.append((level, msg))
    cam.start(run=False)
    return cam, sim, events


def _done(cam):
    for _ in range(20):
        if not cam.status().acquiring:
            return
        cam.step()
    raise AssertionError("snapshot never finished")


class _Spy(SimulatedCamera):
    """The simulator, logging every call that CHANGES the camera."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.writes = []

    def set_exposure_ms(self, ms):
        self.writes.append(("exposure", ms))
        return super().set_exposure_ms(ms)

    def set_gain(self, g):
        self.writes.append(("gain", g))
        return super().set_gain(g)

    def set_frame_rate(self, fps):
        self.writes.append(("fps", fps))
        return super().set_frame_rate(fps)


def test_start_adopts_the_camera_and_writes_nothing():
    cfg = Config()
    spy = _Spy(cfg, seed=1, time_scale=0.0)
    cam = Camera(spy, cfg)
    cam.start(run=False)
    st = cam.status()
    assert spy.writes == []
    assert (st.exposure_ms, st.gain, st.frame_rate_fps) == (12.5, 0, 20.0)   # the sim's own
    assert st.exposure_set_ms == 12.5 and st.live is True        # live_at_start default
    for _ in range(3):
        cam.step()                                              # grabbing writes nothing either
    assert spy.writes == [] and cam.status().frames_received == 3
    cam.shutdown()


def test_setters_only_request_the_grab_thread_applies():
    cam, sim, _ = _cam()
    cam.set_exposure(5.0)
    cam.set_gain(30)
    st = cam.status()
    assert st.settings_pending and st.exposure_set_ms == 5.0 and st.gain_set == 30
    assert sim.exposure_ms() == 12.5                  # not sent yet
    cam.step()
    st = cam.status()
    assert not st.settings_pending
    assert st.exposure_ms == pytest.approx(5.0) and st.gain == 30


def test_clamps_warn_and_nan_is_refused():
    cam, _, events = _cam()
    cam.set_exposure(1e6)
    # clamped to the camera's longest exposure: one frame at its slowest 0.5 fps
    assert cam.status().exposure_set_ms == pytest.approx(1999.95)
    assert cam.status().frame_rate_set_fps == pytest.approx(0.5)  # lowered for it
    cam.set_gain(150)
    cam.set_frame_rate(1000)
    cam.set_image_binning(99)
    assert cam.status().gain_set == 100 and cam.status().frame_rate_set_fps == 25.0
    assert cam.status().image_binning == 16
    warns = [m for lvl, m in events if lvl == "warn"]
    assert sum("clamped" in m for m in warns) == 4
    with pytest.raises(ValueError):
        cam.set_exposure(float("nan"))
    with pytest.raises(ValueError):
        cam.set_sim("gravity", 1.0)


def test_a_faster_frame_rate_shortens_the_exposure_and_says_so():
    cam, _, events = _cam()
    cam.set_frame_rate(10.0)
    cam.step()
    cam.set_exposure(90.0)
    cam.step()
    assert cam.status().exposure_ms == pytest.approx(90.0)
    cam.set_frame_rate(25.0)              # an EXPLICIT faster frame rate wins
    cam.step()
    st = cam.status()
    assert st.exposure_ms == pytest.approx(39.95)          # one frame at 25 fps
    assert st.frame_rate_fps == pytest.approx(25.0)
    assert any("limited" in m for _, m in events)


def test_a_long_exposure_lowers_the_frame_rate_and_a_short_one_restores_it():
    # Asked on the MO PC (2026-12-02): "I cannot get any higher exposure than
    # 200 ms ... this should automatically change fps then".
    cam, _, events = _cam()
    cam.set_frame_rate(5.0)               # the user's choice: 200 ms frames
    cam.step()
    assert cam.status().exposure_max_ms == pytest.approx(1999.95)   # at 0.5 fps
    cam.set_exposure(900.0)               # does not fit in a 200 ms frame
    st = cam.status()
    assert st.exposure_set_ms == 900.0
    assert st.frame_rate_set_fps < 1000.0 / 900.0          # lowered just enough
    assert st.frame_rate_set_fps > 1.0
    cam.step()
    st = cam.status()
    assert st.exposure_ms == pytest.approx(900.0)          # NOT clamped by the old 5 fps
    assert not st.settings_pending
    assert not any("limited" in m for _, m in events)
    assert any("frame rate lowered" in m for _, m in events)
    cam.set_exposure(50.0)                # fits in a 200 ms frame again
    cam.step()
    st = cam.status()
    assert st.exposure_ms == pytest.approx(50.0)
    assert st.frame_rate_fps == pytest.approx(5.0)         # the chosen rate is back
    assert any("frame rate back to 5 fps" in m for _, m in events)


def test_an_exposure_that_fits_leaves_the_frame_rate_alone():
    cam, _, events = _cam()
    cam.set_frame_rate(5.0)
    cam.step()
    n = len(events)
    cam.set_exposure(150.0)
    assert "fps" not in cam._pending                       # nothing to change
    cam.step()
    assert cam.status().frame_rate_fps == pytest.approx(5.0)
    assert not any("frame rate" in m for _, m in events[n:])


def test_snapshot_ids_count_up_and_latch_together():
    cam, _, _ = _cam()
    a = cam.snapshot()
    st = cam.status()
    assert st.acquiring and st.acq_id == a           # id and flag change together
    _done(cam)
    b = cam.snapshot()
    _done(cam)
    st = cam.status()
    assert b == a + 1 and st.sample["acq_id"] == b and not st.acquiring
    assert st.sample["exposure_ms"] == pytest.approx(12.5)


def test_a_frame_started_before_the_trigger_is_never_the_sample():
    """The trigger arrives WHILE a frame is being exposed: that frame began
    before it, so the snapshot must wait for the next one."""
    cam, sim, _ = _cam(live=True)
    real_grab = sim.grab
    box = {}

    def grab_with_trigger(timeout):
        f = real_grab(timeout)
        if "n" not in box:
            box["n"] = cam.snapshot()           # arrives mid-exposure
        return f
    sim.grab = grab_with_trigger
    cam.step()                                  # frame 1: started before the trigger
    st = cam.status()
    assert st.acquiring and st.sample == {}
    cam.step()                                  # frame 2: the fresh one
    st = cam.status()
    assert not st.acquiring and st.sample["acq_id"] == box["n"]
    assert st.sample["frame_id"] == 2


def test_a_setting_requested_during_the_grab_rejects_that_frame():
    cam, sim, _ = _cam()
    real_grab = sim.grab
    n = cam.snapshot()
    once = []

    def grab_and_change(timeout):
        f = real_grab(timeout)
        if not once:
            once.append(1)
            cam.set_exposure(3.0)               # the user changes the exposure meanwhile
        return f
    sim.grab = grab_and_change
    cam.step()
    assert cam.status().acquiring               # taken under the OLD exposure: not used
    cam.step()
    st = cam.status()
    assert st.sample["acq_id"] == n and st.sample["exposure_ms"] == pytest.approx(3.0)


def test_abort_latches_aborted_and_the_old_picture_is_not_served():
    cam, _, _ = _cam()
    cam.snapshot()
    _done(cam)
    n = cam.snapshot()
    cam.abort()
    st = cam.status()
    assert st.acq_id == n and not st.acquiring and st.sample == {**st.sample, "aborted": True}
    with pytest.raises(ValueError, match="aborted"):
        cam.get_frame("sample")


def test_brightness_follows_exposure_and_gain_and_saturates():
    cam, _, _ = _cam()
    means = []
    for ms, gain in ((2.0, 0), (4.0, 0), (4.0, 50)):
        cam.set_exposure(ms)
        cam.set_gain(gain)
        cam.snapshot()
        _done(cam)
        means.append(cam.status().sample["mean"])
    assert means[0] < means[1] < means[2]
    cam.set_exposure(40.0)
    cam.set_gain(100)
    cam.snapshot()
    _done(cam)
    s = cam.status().sample
    assert s["max"] == 255 and s["saturated"] is True


def test_get_frame_png_and_raw():
    cam, _, _ = _cam()
    cam.snapshot()
    _done(cam)
    full, _ = cam._frame("sample")
    import base64
    f = cam.get_frame("sample", "png", 1.0)
    assert np.array_equal(imaging.decode_png(base64.b64decode(f["png_b64"])), full)
    f = cam.get_frame("sample", "raw", 0.5)
    small = imaging.array_from_wire(f["image"])
    assert small.shape == (512, 640) and small.dtype == np.uint8
    assert f["acq_id"] == cam.status().acq_id
    with pytest.raises(ValueError):
        cam.get_frame("sample", "jpeg")


def test_image_detector_shape_binning_and_coords():
    cam, _, _ = _cam()
    cam.snapshot()
    _done(cam)
    full, _ = cam._frame("sample")
    img = cam.image_array("sample")
    assert img.shape == (256, 320) and img.dtype == np.uint16
    assert img[0, 0] == int(full[:4, :4].astype(int).sum())
    assert img.max() <= 255 * 16
    cam.set_image_binning(2)
    assert cam.image_array("sample").shape == (512, 640) == cam.image_shape()
    c = cam.image_coords()
    assert len(c["x"]) == 640 and c["x"][:2] == [0.5, 2.5]


def test_roi_restricts_mean_and_max():
    cam, _, _ = _cam()
    a = cam.cfg.analysis
    a.roi_x, a.roi_y, a.roi_w, a.roi_h = 0, 0, 40, 40     # a dark corner
    cam.snapshot()
    _done(cam)
    corner = cam.status().sample["mean"]
    a.roi_w = a.roi_h = 0
    cam.snapshot()
    _done(cam)
    assert corner < cam.status().sample["mean"]


def test_save_frame_writes_png_and_record_never_overwrites(tmp_path):
    cam, _, _ = _cam()
    cam.snapshot()
    _done(cam)
    p1 = cam.save_frame(str(tmp_path), "pic", "sample")["path"]
    p2 = cam.save_frame(str(tmp_path), "pic", "sample")["path"]
    assert p1 != p2 and p2.endswith("pic_1.png")
    full, _ = cam._frame("sample")
    assert np.array_equal(imaging.decode_png(open(p1, "rb").read()), full)
    rec = json.loads(open(p1[:-4] + ".json", encoding="utf-8").read())
    assert rec["acq_id"] == 1 and rec["exposure_ms"] == pytest.approx(12.5)
    with pytest.raises(ValueError):
        Camera(SimulatedCamera(Config()), Config()).save_frame(str(tmp_path))


def test_no_frame_yet_is_a_clear_error_and_status_never_touches_hardware():
    cam, sim, _ = _cam()
    with pytest.raises(ValueError, match="no frame yet"):
        cam.get_frame("latest")
    before = sim.grabs
    for _ in range(5):
        cam.status()
    assert sim.grabs == before


def test_a_grab_error_is_reported_and_the_thread_survives(monkeypatch):
    cam, sim, events = _cam(live=True)
    monkeypatch.setattr("time.sleep", lambda s: None)
    monkeypatch.setattr(Camera, "FAIL_BACKOFF_S", 0.0)

    def broken(timeout):
        raise RuntimeError("USB gone")
    sim.grab = broken
    assert cam.step() is False
    assert "USB gone" in cam.status().hw_error
    assert any(lvl == "error" for lvl, _ in events)
    del sim.grab                                   # the camera is back
    cam.step()
    assert cam.status().hw_error == ""


def test_shutdown_is_idempotent_and_closes():
    cam, sim, _ = _cam()
    cam.shutdown()
    cam.shutdown()
    assert sim._open is False and not cam.status().connected
    assert math.isnan(cam.status().mean)
