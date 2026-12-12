"""The scan server in a browser (scan_core/web_view.py): what the page gets,
what its buttons do, and what a stranger's page must not be able to do.

Over real HTTP and real sockets, on the simulator."""

from __future__ import annotations

import http.client
import io
import json
import sys
import time
from pathlib import Path

import numpy as np
import pytest
import xarray as xr

pytest.importorskip("zmq")
pytest.importorskip("matplotlib")
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_scan_server import (client, pause_step, recipe, server,  # noqa: E402,F401
                              slow_registry, wait_for, OTHER_PC, raw)
from scan_core import web_view as W                                 # noqa: E402

PNG = b"\x89PNG"


class Page:
    """A browser: one connection per request, as a phone's may be."""

    def __init__(self, port):
        self.port = port
        status, headers, body = self.get("/")
        assert status == 200
        self.headers, self.html = headers, body.decode("utf-8")
        self.secret = self.html.split('const SECRET = "')[1].split('"')[0]

    def _ask(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            h = {"Host": f"localhost:{self.port}", **(headers or {})}
            c.request(method, path, body=body, headers=h)
            r = c.getresponse()
            return r.status, dict(r.getheaders()), r.read()
        finally:
            c.close()

    def get(self, path, **headers):
        return self._ask("GET", path, headers=headers)

    def state(self):
        # not connected (yet): the page gets no scan fields at all
        return {"busy": None, "done": 0, "scan": "", "state": "", "pause_message": "",
                "live": {"detectors": []}, **json.loads(self.get("/api/state")[2])}

    def press(self, action, seen, secret=None, **more):
        body = json.dumps({"action": action, "scan": seen["scan"],
                           "pos": seen["queue"]["pos"], **more})
        status, _, reply = self._ask("POST", "/api/act", body, {
            "Content-Type": "application/json",
            "X-AaltoFlow": self.secret if secret is None else secret})
        return status, json.loads(reply)


@pytest.fixture
def page():
    import threading
    made = []

    def make(srv):
        watcher = W.Watcher("127.0.0.1", srv.cmd_port, srv.pub_port, timeout_ms=1500)
        web = W.WebView(watcher, 0, say=lambda msg: None)
        threading.Thread(target=web.serve_forever, args=(0.05,), daemon=True).start()
        made.append((web, watcher))
        p = Page(web.server_address[1])
        p.watcher = watcher
        return p
    yield make
    for web, watcher in made:
        web.shutdown()
        web.server_close()
        watcher.close()


# ------------------------------------------------------------ watching ------

def test_the_page_follows_a_scan(server, client, page):
    srv = server()
    p = page(srv)
    s = wait_for(lambda: (lambda s: s if s["connected"] else None)(p.state()))
    assert s["state"] == "idle" and s["live"]["detectors"] == []
    assert p.get("/api/live.png")[0] == 404                  # nothing to draw yet

    client(srv).submit(recipe("my map", num=60))
    s = wait_for(lambda: (lambda s: s if s["live"]["detectors"] else None)(p.state()))
    assert s["busy"] and s["scan"] == "my map" and s["total"] == 60
    assert s["live"]["shown"] == ["lockin_r", "field", None]
    assert {"name": "slow", "dims": ["field"]} in s["live"]["detectors"]
    status, headers, body = p.get("/api/live.png?w=400&s=2&det=slow&theme=light")
    assert status == 200 and headers["Content-Type"] == "image/png" and body[:4] == PNG
    lines = json.loads(p.get("/api/log")[2])["lines"]
    assert any("my map" in line for line in lines)


def test_the_picture_of_the_last_scan_goes_when_the_next_one_starts(server, client, page):
    srv = server()
    c, p = client(srv), page(srv)
    c.submit(recipe("first", num=4))
    wait_for(lambda: (lambda s: s["live"]["detectors"] and not s["busy"])(p.state()))
    c.submit(recipe("second", num=4, hooks_=[pause_step()]))
    wait_for(lambda: p.state()["pause_message"])
    wait_for(lambda: p.state()["live"]["detectors"] == [])
    assert p.get("/api/live.png")[0] == 404


def test_no_scan_server_then_there_is_one(page):
    """Started before the scan server: the page says so, then finds it."""
    from types import SimpleNamespace
    p = page(SimpleNamespace(cmd_port=18730, pub_port=18731))
    wait_for(lambda: "did not answer" in p.state().get("problem", ""))
    assert p.state()["connected"] is False
    status, reply = p.press("abort", {"scan": "x", "queue": {"pos": 1}})
    assert status == 503 and "nothing was sent" in reply["error"]
    from scan_core.scan_server import ScanServer
    srv = ScanServer(host="127.0.0.1", cmd_port=18730, pub_port=18731,
                     registry=slow_registry(), echo=False)
    srv.start()
    try:
        wait_for(lambda: p.state()["connected"])
    finally:
        srv.stop()


# ------------------------------------------------------------ the buttons ---

def running(p, name):
    return wait_for(lambda: (lambda s: s if s["scan"] == name and s["busy"] and s["done"]
                             else None)(p.state()))


def test_pause_resume_abort(server, client, page):
    srv = server()
    client(srv).submit_queue([{"name": n, "recipe": recipe(n, num=200).to_dict()}
                              for n in ("one", "two")])
    p = page(srv)
    seen = running(p, "one")
    assert p.press("pause", seen)[0] == 200
    wait_for(lambda: p.state()["state"] == "paused")
    assert p.press("resume", seen)[0] == 200
    wait_for(lambda: p.state()["state"] == "running")
    status, reply = p.press("abort", seen)
    assert status == 200 and "'one'" in reply["said"]
    now = running(p, "two")                                   # only that scan
    assert now["queue"]["results"][0][1] == "aborted"
    # the same page, a little behind, presses Abort again: meant for "one"
    status, reply = p.press("abort", seen)
    assert status == 409 and "nothing was sent" in reply["error"]
    assert p.state()["busy"]
    assert p.press("stop_queue", now)[0] == 200
    wait_for(lambda: not p.state()["busy"])
    assert p.press("abort", now) == (409, {"error": "nothing is running any more"})
    assert any("ABORT pressed by web view" in line for line in
               json.loads(p.get("/api/log")[2])["lines"])


def test_answering_the_scans_question(server, client, page):
    srv = server()
    client(srv).submit(recipe("ask", num=200, hooks_=[pause_step("Insert the polariser")]))
    p = page(srv)
    seen = wait_for(lambda: (lambda s: s if s["pause_message"] else None)(p.state()))
    assert seen["state"] == "waiting_operator"
    assert p.press("answer", seen, answer="continue", message="another question")[0] == 409
    assert p.press("answer", seen, answer="maybe", message=seen["pause_message"])[0] == 400
    assert p.press("answer", seen, answer="continue", message=seen["pause_message"])[0] == 200
    running(p, "ask")
    p.press("abort", seen)


def test_abort_works_while_another_pc_holds_control_resume_does_not(server, client, page):
    srv = server()
    client(srv).submit(recipe("long", num=400))
    p = page(srv)
    seen = running(p, "long")
    assert raw(srv, {"cmd": "take_control", "client": OTHER_PC})["ok"]
    assert p.press("pause", seen)[0] == 200
    status, reply = p.press("resume", seen)
    assert status == 502 and "control" in reply["error"].lower()
    assert p.press("abort", seen)[0] == 200
    wait_for(lambda: not p.state()["busy"])


# ------------------------------------------------------------ strangers -----

def test_a_foreign_page_can_neither_press_nor_read(server, client, page):
    srv = server()
    client(srv).submit(recipe("long", num=300))
    p = page(srv)
    seen = running(p, "long")
    for wrong in ("", "x", "é"):
        assert p.press("abort", seen, secret=wrong)[0] == 403
    # its own name pointed at 127.0.0.1: the browser would call that same-origin
    for path in ("/", "/api/state"):
        status, _, body = p.get(path, Host="evil.example:8650")
        assert status == 403 and p.secret.encode() not in body
    assert p.headers["X-Frame-Options"] == "DENY"
    assert "frame-ancestors 'none'" in p.headers["Content-Security-Policy"]
    assert p.state()["busy"]
    p.press("abort", seen)


def test_only_this_pc_and_only_known_requests(server, page):
    p = page(server())
    assert p.get("/../web_view.py")[0] == 404
    assert p.press("submit", {"scan": "", "queue": {"pos": 0}})[0] == 400
    status, _, body = p._ask("POST", "/api/act", "x" * 9000, {"X-AaltoFlow": p.secret})
    assert status == 413
    status, _, body = p._ask("POST", "/api/act", "[]", {"X-AaltoFlow": p.secret})
    assert status == 400


def test_it_listens_on_this_pc_only():
    class NoWatcher:
        pass
    web = W.WebView(NoWatcher(), 0)
    try:
        assert web.server_address[0] == "127.0.0.1"
        with pytest.raises(OSError):                          # a second copy says so
            W.WebView(NoWatcher(), web.server_address[1])
    finally:
        web.server_close()


def test_the_page_never_writes_html_from_the_server():
    html = W.PAGE.read_text(encoding="utf-8")
    assert "innerHTML" not in html and "insertAdjacentHTML" not in html
    assert "onclick=" not in html.replace(".onclick =", "")


# ------------------------------------------------------------ the picture ---

def cube():
    data = np.full((3, 4, 5), np.nan)
    data[0] = 1.0
    data[1, :2] = 2.0
    return xr.Dataset(
        {"r": (("t", "y", "x"), data, {"units": "V"}),
         "s_real": (("t", "x"), np.ones((3, 5)), {"complex_pair": "s", "complex_part": "real"}),
         "s_imag": (("t", "x"), np.ones((3, 5)), {"complex_pair": "s", "complex_part": "imag"}),
         "n": ((), 3.0)},
        coords={"t": ("t", [10.0, 20.0, 30.0], {"units": "K"}), "y": np.arange(4.0),
                "x": np.arange(5.0)})


def test_what_is_drawn():
    ds = cube()
    assert W.choose(ds)[:3] == ("s", "x", "t")
    assert W.choose(ds, "r")[:3] == ("r", "x", "y")
    assert W.choose(ds, "r", "t", "-")[:3] == ("r", "t", None)       # a curve
    # nothing chosen: as the lab's suite shows it, colour range included
    plot = {"detector": "r", "x": "y", "y": "t", "part": "abs", "z": [0, 5]}
    assert W.choose(ds, plot=plot) == ("r", "y", "t", "abs", [0, 5])
    # a suite showing something this data does not have
    assert W.choose(ds, plot={"detector": "gone", "x": "gone"})[0] in W.V.detector_names(ds)


def test_the_other_axes_are_held_where_the_scan_is():
    da = cube()["r"]
    assert W.held_at(da, ["x", "y"], None)["t"].i0 == 1              # the last with data
    where = {"axes": [{"name": "t", "i": 0}, {"name": "y", "i": 2}]}
    assert W.held_at(da, ["x", "y"], where)["t"].i0 == 0
    held = W.held_at(da, ["x"], None)                                # the row being filled
    assert (held["t"].i0, held["y"].i0) == (1, 1)


@pytest.mark.parametrize("what", [
    {}, {"det": "r"}, {"det": "r", "x": "x", "y": "-"}, {"det": "s"}, {"det": "r", "theme": "light"},
    {"det": "r", "plot": {"detector": "r", "x": "x", "y": "y", "z": [0.0, 2.0]}}])
def test_every_choice_is_drawn(what):
    import matplotlib.image as mi
    png = W.draw(cube(), width=400, scale=2.0, **what)
    assert mi.imread(io.BytesIO(png)).shape[1] == 800


def test_a_detector_that_is_one_number_cannot_be_drawn():
    with pytest.raises(W.PageError):
        W.draw(cube(), det="n")
