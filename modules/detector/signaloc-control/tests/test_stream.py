"""The fly-scan STREAM: every reading the poll thread takes, time stamped.
Recorder behaviour, the declared delays, and the three verbs over the wire on
scratch ports 19124/19125."""

import time

import pytest

from signaloc.config import Config
from signaloc.lockin import STREAM_CHANNELS
from signaloc.sim_system import build_sim_system
from signaloc.stream import StreamRecorder

CMD_PORT, PUB_PORT = 19124, 19125


def test_the_recorder_clears_on_start_and_drains_on_read():
    rec = StreamRecorder(["a", "b"])
    rec.append(1.0, (1, 2))                        # not running: ignored
    assert rec.read()["t"] == []
    sid = rec.start()
    rec.append(1.0, (1, 2))
    rec.append(2.0, (3, float("nan")))
    c = rec.read()
    assert c["id"] == sid and c["t"] == [1.0, 2.0]
    assert c["values"] == {"a": [1.0, 3.0], "b": [2.0, None]}   # NaN -> null
    assert rec.read()["t"] == []
    rec.append(3.0, (5, 6))
    assert rec.stop()["t"] == [3.0] and not rec.running


def test_the_delay_is_the_filter_group_delay():
    cfg = Config()
    li, _ = build_sim_system(cfg, seed=1)
    li.start(poll=False)
    try:
        li.set_time_constant("64 ms")
        d = li.stream_delays()
        assert d["x"] == d["theta"] == pytest.approx(2 * 0.064)   # order 2 x tau
        assert d["dc"] == 0.0
        assert set(d) == set(STREAM_CHANNELS)
    finally:
        li.shutdown()


def test_the_poll_thread_feeds_the_stream_only_while_it_runs():
    cfg = Config()
    cfg.hardware.poll_hz = 50.0
    li, _ = build_sim_system(cfg, seed=2)
    li.start()
    try:
        time.sleep(0.2)
        li.stream.start()
        time.sleep(1.0)
        n = len(li.stream.stop()["t"])
    finally:
        li.shutdown()
    assert 40 <= n <= 53                          # ~50 readings a second (gotcha #34)


def test_the_stream_verbs_over_the_wire():
    zmq = pytest.importorskip("zmq")
    from signaloc.net.service import SignalocService
    cfg = Config()
    cfg.hardware.poll_hz = 100.0
    li, _ = build_sim_system(cfg, seed=3)
    svc = SignalocService(li, host="127.0.0.1", cmd_port=CMD_PORT, pub_port=PUB_PORT,
                          status_hz=20.0)
    svc.start()
    ctx = zmq.Context.instance()
    req = ctx.socket(zmq.REQ)
    req.setsockopt(zmq.RCVTIMEO, 2000)
    req.setsockopt(zmq.LINGER, 0)
    req.connect(f"tcp://127.0.0.1:{CMD_PORT}")

    def cmd(verb):
        req.send_json({"cmd": verb})
        return req.recv_json()

    try:
        start = cmd("stream_start")
        assert start["ok"] and start["stream_id"] >= 1
        time.sleep(0.3)
        first = cmd("stream_read")["stream"]
        time.sleep(0.2)
        rest = cmd("stream_stop")["stream"]
        assert len(first["t"]) >= 10 and len(rest["t"]) >= 5
        assert first["t"][-1] < rest["t"][0]
        assert set(first["values"]) == set(STREAM_CHANNELS)
        assert first["delay_s"]["x"] > 0 and "now" in first
        assert cmd("stream_read")["stream"]["t"] == []
    finally:
        req.close(0)
        svc.stop()
        svc._cmd_t.join(timeout=2.0)
        svc._pub_t.join(timeout=2.0)
