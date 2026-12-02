"""End-to-end over ZeroMQ: a service (simulated camera) and a client on
loopback. Ports 19180/19181 -- this module's own test range, so it never
collides with a running service or a sibling module's tests."""

import json
import time

import numpy as np
import pytest
import zmq

from ueye import imaging
from ueye.config import Config
from ueye.sim_system import build_sim_system
from ueye.net.service import UeyeService
from ueye.net.client import UeyeClient

CMD_PORT = 19180
PUB_PORT = 19181


@pytest.fixture
def service_and_client():
    cfg = Config()
    cam, _ = build_sim_system(cfg, realtime=True, seed=4)    # real pace: ~70 fps at most
    svc = UeyeService(cam, host="127.0.0.1", cmd_port=CMD_PORT, pub_port=PUB_PORT,
                      status_hz=20.0)
    svc.start()
    cli = UeyeClient(host="127.0.0.1", cmd_port=CMD_PORT, pub_port=PUB_PORT, timeout_ms=3000)
    time.sleep(0.3)                 # let PUB/SUB connect so status frames flow
    yield svc, cli
    cli.shutdown()
    svc.stop()
    svc._cmd_t.join(timeout=2.0)
    svc._pub_t.join(timeout=2.0)
    time.sleep(0.2)


def _wait(pred, cli, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        s = cli.status()
        if pred(s):
            return s
        time.sleep(0.03)
    return cli.status()


def test_info_and_adopted_settings(service_and_client):
    _, cli = service_and_client
    info = cli.start()
    assert info["simulated"] is True and (info["width"], info["height"]) == (1280, 1024)
    s = cli.status()
    assert s.exposure_ms == 12.5 and s.gain == 0 and s.frame_rate_fps == 20.0


def test_live_frames_arrive_and_a_viewer_frame_decodes(service_and_client):
    _, cli = service_and_client
    s = _wait(lambda s: s.frames_received > 3, cli)
    assert s.live and s.frames_received > 3 and s.mean > 0
    f = cli.get_frame("latest", "raw", 0.25)
    assert imaging.array_from_wire(f["image"]).shape == (256, 320)
    f = cli.get_frame("latest", "png", 0.5)
    import base64
    assert imaging.decode_png(base64.b64decode(f["png_b64"])).shape == (512, 640)


def test_snapshot_is_fresh_and_the_wire_frame_is_the_brain_frame(service_and_client):
    svc, cli = service_and_client
    cli.set_live(False)
    _wait(lambda s: not s.live, cli)
    frame = cli.snapshot_blocking(timeout_s=5)
    local, meta = svc.ueye._frame("sample")
    assert np.array_equal(frame, local) and meta["acq_id"] == cli.status().acq_id
    img = cli.image_array("sample")
    assert img.shape == (256, 320) and np.array_equal(img, svc.ueye.image_array("sample"))


def test_a_setting_settles_by_echo_and_pending_flag(service_and_client):
    _, cli = service_and_client
    cli.set_exposure(4.0)
    s = _wait(lambda s: s.exposure_set_ms == 4.0 and not s.settings_pending, cli)
    assert s.exposure_ms == pytest.approx(4.0)
    a = cli.snapshot_blocking(timeout_s=5)
    st = cli.status()
    assert st.sample["exposure_ms"] == pytest.approx(4.0)
    assert a.shape == (1024, 1280)


def test_get_image_binary_reply_matches_the_json_one(service_and_client):
    _, cli = service_and_client
    cli.snapshot_blocking(timeout_s=5)
    ctx = zmq.Context.instance()
    s = ctx.socket(zmq.REQ)
    s.setsockopt(zmq.RCVTIMEO, 3000)
    s.setsockopt(zmq.LINGER, 0)
    s.connect(f"tcp://127.0.0.1:{CMD_PORT}")
    try:
        s.send_json({"cmd": "get_image", "which": "sample", "binary": True})
        parts = s.recv_multipart()
        head = json.loads(parts[0])
        assert head["ok"] and head["binary"][0]["key"] == "image" and len(parts) == 2
        spec = head["binary"][0]
        arr = np.frombuffer(parts[1], dtype=spec["dtype"]).reshape(spec["shape"])
        s.send_json({"cmd": "get_image", "which": "sample"})
        plain = s.recv_json()
    finally:
        s.close(0)
    assert np.array_equal(arr, imaging.array_from_wire(plain["image"]))
    coords = cli._cmd({"cmd": "image_coords"})
    assert len(coords["x"]) == spec["shape"][1] and len(coords["y"]) == spec["shape"][0]


def test_save_frame_over_the_wire(service_and_client, tmp_path):
    _, cli = service_and_client
    _wait(lambda s: s.frames_received > 0, cli)
    p = cli.save_frame(str(tmp_path), "wire")["path"]
    assert p.endswith("wire.png") and imaging.decode_png(open(p, "rb").read()).shape == (1024, 1280)


def test_describe_rev_follows_a_limit(service_and_client):
    # the binning sets the image's shape and maximum. (The frame rate no
    # longer moves a limit: the exposure range reaches the slowest frame
    # rate's longest exposure, MO PC 2026-12-02.)
    _, cli = service_and_client
    rev0 = cli.describe()["revision"]
    cli.set_image_binning(2)
    s = _wait(lambda s: s.describe_rev not in (None, rev0), cli, timeout=3.0)
    assert s.describe_rev != rev0
    assert s.describe_rev == cli.describe()["revision"]


def test_refusals_are_errors_not_crashes(service_and_client):
    _, cli = service_and_client
    with pytest.raises(ValueError):
        cli.set_sim("gravity", 9.81)
    assert cli._cmd({"cmd": "set_exposure"})["ok"] is False             # missing argument
    assert cli._cmd({"cmd": "get_frame", "which": "later"})["ok"] is False
    assert cli._cmd({"cmd": "get_image", "which": "sample"})["ok"] is False   # none yet
    assert cli._cmd({"cmd": "nonsense"})["ok"] is False
    assert cli._cmd({"cmd": "status"})["ok"] is True                    # the loop survived


def test_string_bools_are_parsed_not_truthy(service_and_client):
    _, cli = service_and_client
    assert cli._cmd({"cmd": "set_live", "on": "off"})["ok"] is True
    assert _wait(lambda s: s.live is False, cli).live is False


def test_shutdown_verb_replies_then_stops(service_and_client):
    svc, cli = service_and_client
    r = cli._cmd({"cmd": "shutdown"})
    assert r == {"ok": True, "stopping": True, "kept_outputs": True}
    assert svc._stop.is_set()
