"""The pixel clock set at open, and what happens when grabs keep failing.

Both come from the first run on a real camera (MO PC, 2026-12-02: a UI124xSE-C
behind a USB hub): at the driver's 24 MHz pixel clock EVERY grab failed with
178 (IS_TRANSFER_ERROR); at 7 MHz it worked. The module logged one error per
attempt and a snapshot retried for ever. Tested here against the fake pyueye
(the real backend's code) and the simulator.
"""

import math

import pytest

from fake_pyueye import FakeUeye, install
from ueye.backends import real_backend
from ueye.backends.ueye import UeyeCamera, UeyeError
from ueye.camera import Camera
from ueye.config import Config
from ueye.sim_system import build_sim_system


def _cfg(pclk=0.0):
    cfg = Config()
    cfg.view.live_at_start = False
    cfg.hardware.pixel_clock_MHz = pclk
    return cfg


def _brain(monkeypatch, fake, cfg):
    install(monkeypatch, fake)
    monkeypatch.setattr(Camera, "FAIL_BACKOFF_S", 0.0)      # tests do not wait
    brain = Camera(real_backend(cfg), cfg)
    events = []
    brain._on_event = lambda level, msg: events.append((level, msg))
    brain.start(run=False)
    return brain, events


# ---- pixel clock --------------------------------------------------------------------

def test_pixel_clock_0_sets_nothing_and_adopts_the_driver_default(monkeypatch):
    fake = FakeUeye(pixel_clock=24)
    brain, events = _brain(monkeypatch, fake, _cfg(0))
    assert not any(c.startswith("is_PixelClock(SET") for c in fake.calls)
    assert not any(c in fake.calls for c in FakeUeye.WRITES)   # adopt: nothing written
    assert brain.status().pixel_clock_MHz == 24
    assert not any(lvl == "warn" for lvl, _ in events)
    brain.shutdown()


def test_pixel_clock_7_is_set_before_the_ranges_are_read(monkeypatch):
    fake = FakeUeye(pixel_clock=24)
    brain, events = _brain(monkeypatch, fake, _cfg(7))
    assert fake.pixel_clock == 7
    i_set = fake.calls.index("is_PixelClock(SET)")
    assert i_set < fake.calls.index("is_SetColorMode")          # first, right after init
    assert fake.calls.index("is_InitCamera") < i_set
    assert i_set < fake.calls.index("is_Exposure(GET_RANGE)")   # the ranges come after
    assert brain.status().pixel_clock_MHz == 7
    assert not any(lvl == "warn" for lvl, _ in events)
    assert any("set from hardware.pixel_clock_MHz" in m for _, m in events)
    brain.shutdown()


def test_a_pixel_clock_not_in_the_list_snaps_to_the_nearest_and_warns(monkeypatch):
    fake = FakeUeye()                                  # offers 7, 10, 14, 18, 24, 30, 35
    brain, events = _brain(monkeypatch, fake, _cfg(26))
    assert fake.pixel_clock == 24
    warns = [m for lvl, m in events if lvl == "warn"]
    assert len(warns) == 1 and "26 MHz is not available: set 24 MHz" in warns[0]
    brain.shutdown()


def test_pixel_clock_from_a_range_when_the_camera_has_no_list(monkeypatch):
    fake = FakeUeye(pixel_clocks=())                  # range 5..35 step 1
    install(monkeypatch, fake)
    cam = UeyeCamera(pixel_clock_mhz=7.4)
    cam.open()
    assert fake.pixel_clock == 7 and cam.open_warnings     # whole MHz: snapped, said so
    cam.close()


def test_the_simulator_takes_the_pixel_clock_and_a_slower_clock_lowers_max_fps():
    cfg = _cfg(7)
    cam, sim = build_sim_system(cfg, realtime=False, seed=1)
    events = []
    cam._on_event = lambda level, msg: events.append((level, msg))
    cam.start(run=False)
    st = cam.status()
    assert st.pixel_clock_MHz == 7
    assert st.frame_rate_max_fps < 10 and st.frame_rate_fps <= st.frame_rate_max_fps
    cam.shutdown()
    cfg = _cfg(26)
    cam, sim = build_sim_system(cfg, realtime=False, seed=1)
    cam._on_event = lambda level, msg: events.append((level, msg))
    cam.start(run=False)
    assert cam.status().pixel_clock_MHz == 24
    assert any(lvl == "warn" and "not available" in m for lvl, m in events)
    cam.shutdown()


def test_a_bad_pixel_clock_value_in_the_config_means_default():
    cfg = _cfg(float("nan"))
    cam, _ = build_sim_system(cfg, realtime=False, seed=1)
    cam.start(run=False)
    assert cfg.hardware.pixel_clock_MHz == 0.0
    cam.shutdown()


# ---- failing grabs ------------------------------------------------------------------

def test_a_transfer_error_says_what_to_do(monkeypatch):
    fake = FakeUeye()
    install(monkeypatch, fake)
    cam = UeyeCamera()
    cam.open()
    fake.freeze_ret = 178
    with pytest.raises(UeyeError, match="IS_TRANSFER_ERROR") as e:
        cam.grab(1.0)
    msg = str(e.value)
    assert "lower hardware.pixel_clock_MHz (e.g. 7)" in msg
    assert "plug the camera directly into the PC" in msg
    cam.close()


def test_a_run_of_failing_grabs_gives_one_error_and_one_recovery(monkeypatch):
    fake = FakeUeye()
    cfg = _cfg()
    cfg.view.live_at_start = True
    brain, events = _brain(monkeypatch, fake, cfg)
    fake.freeze_ret = 178
    for _ in range(10):
        assert brain.step() is False
    assert "IS_TRANSFER_ERROR" in brain.status().hw_error
    errors = [m for lvl, m in events if lvl == "error"]
    assert len(errors) == 1 and "grab failed" in errors[0]        # not one per attempt
    fake.freeze_ret = 0                                           # the link is back
    assert brain.step() is True
    assert brain.status().hw_error == ""
    for _ in range(3):
        brain.step()
    assert [m for lvl, m in events if m == "grabbing again"] == ["grabbing again"]
    assert len([m for lvl, m in events if lvl == "error"]) == 1
    brain.shutdown()


def test_while_failing_it_keeps_trying_with_live_off_so_the_error_clears(monkeypatch):
    fake = FakeUeye()
    brain, events = _brain(monkeypatch, fake, _cfg())
    fake.freeze_ret = 178
    n = brain.snapshot()
    for _ in range(3):
        brain.step()
    assert brain.status().sample.get("failed") and brain.status().acq_id == n
    fake.freeze_ret = 0
    brain.step()                       # nothing asked for, but the error was set
    assert brain.status().hw_error == ""
    brain.step()                       # and now it is quiet again: nothing wanted
    assert fake.calls.count("is_FreezeVideo") == 4
    brain.shutdown()


def test_a_snapshot_during_failures_ends_failed_after_n_attempts(monkeypatch):
    fake = FakeUeye()
    cfg = _cfg()
    cfg.acquisition.snapshot_retries = 3
    brain, events = _brain(monkeypatch, fake, cfg)
    good = brain.snapshot()
    brain.step()
    assert brain.status().sample["acq_id"] == good and brain.status().sample["mean"] >= 0

    fake.freeze_ret = 178
    n = brain.snapshot()
    brain.step()
    brain.step()
    st = brain.status()
    assert st.acquiring and st.acq_id == n                 # 2 failures: still trying
    brain.step()                                           # the 3rd ends it
    st = brain.status()
    assert st.acq_id == n and not st.acquiring
    assert st.sample["acq_id"] == n and st.sample["failed"] is True
    assert "IS_TRANSFER_ERROR" in st.sample["error"] and st.sample["attempts"] == 3
    # the detectors read NaN, never the previous (good) frame
    assert math.isnan(st.sample["mean"]) and math.isnan(st.sample["max"])
    with pytest.raises(ValueError, match=f"snapshot #{n} failed"):
        brain.image_array("sample")
    assert st.hw_error                                      # scan-core pauses on it
    errs = [m for lvl, m in events if lvl == "error"]
    assert any(f"snapshot #{n} FAILED after 3 attempts" in m for m in errs)
    assert len(errs) == 2                                   # the stretch + the snapshot
    brain.shutdown()


def test_snapshot_retries_below_1_means_1():
    cfg = _cfg()
    cfg.acquisition.snapshot_retries = 0
    cam, _ = build_sim_system(cfg, realtime=False, seed=1)
    cam.start(run=False)
    assert cfg.acquisition.snapshot_retries == 1
    cam.shutdown()
