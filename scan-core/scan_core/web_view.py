"""web_view.py -- the scan server in a browser: watch a scan, and stop it.

    python scripts/run_web_view.py            # http://localhost:8650

For a phone, or a PC without AaltoFlow. The page shows what runs, how far it
is, the live map or curve, the queue and the log, and has the buttons a person
needs from far away: Pause / Resume, Abort, Stop queue, and the answer to a
scan waiting for the operator. Scans are defined and started in the suite, and
no instrument is driven from here: somebody who cannot see the setup should be
able to stop it, not to move it.

It is a process of its own, next to the scan server and a client of it like
any measurement suite (ScanServerClient): drawing pictures for a phone must
never slow down a measurement, and a fault in here cannot touch one.

WHO CAN OPEN IT. The scan server checks every client's key; a browser has
none. So this listens on THIS PC ONLY (127.0.0.1, not configurable), and from
anywhere else it is reached through SSH, which checks the person instead:

    ssh -L 8650:localhost:8650 <user>@<this PC>      then http://localhost:8650

(a phone's SSH app has the same "local forwarding"; a PC with Mission Control
does it by itself, see suite_common/ssh_route.py). Whoever may log in to this
PC could press Abort in its suite, too.

What is left to guard against is ANOTHER WEB PAGE, open in the same browser,
that sends requests to localhost:
  * a button press must carry a secret that only our own page knows (a new one
    at every start), so a foreign page cannot press Abort;
  * the address asked for must be "localhost", so that a foreign site cannot
    point its own name at 127.0.0.1 and read the page that holds the secret;
  * the page cannot be shown inside another page (a frame with our buttons
    under its own picture).

Control: Pause, Abort and Stop queue are always allowed, for everyone.
Resume and the answer to a question need control of the scan server when
somebody holds it; held on this PC counts as ours (control belongs to a PC),
held elsewhere the server refuses and the page shows why. The scan server's
log names this client "web view (<this PC>)": it knows PCs, not which person
opened the page.

No Qt in here.
"""

from __future__ import annotations

import argparse
import io
import json
import secrets
import socket
import sys
import threading
import time
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import numpy as np

from . import view as V
from .scan_server import DEFAULT_CMD_PORT
from .scan_server_client import ScanServerClient

#: outside every range the modules' ports come from (5550-5650)
DEFAULT_PORT = 8650
PAGE = Path(__file__).with_name("web_view.html")
ICON = Path(__file__).resolve().parents[1] / "web_view.svg"

#: a status older than this is shown as "no connection"
STALE_S = 5.0
#: without a status for this long the connection is built anew (the server was
#: restarted in another security mode, say)
REBUILD_S = 10.0
#: live data is fetched only while some page asked within this time
WATCHED_S = 15.0
#: the status fields the page gets (not all of them: no file paths, no design)
FIELDS = ("state", "busy", "scan", "started_by", "queue", "done", "total", "progress", "eta_s",
          "queue_eta_s", "scan_elapsed_s", "where", "now", "faults", "pause_message",
          "user_paused", "save_error", "error", "pc", "setup_name", "live_rev", "log_tail",
          "log_n")
#: button -> is it bound to the scan the person was looking at?
ACTIONS = ("pause", "resume", "abort", "stop_queue", "answer")

# the suite's neutrals and amber (apps/theme.py), for the picture
_PALETTE = {"dark": {"bg": "#171a1f", "text": "#e8eaed", "muted": "#8b929c", "grid": "#2a2f37",
                     "line": "#ff9e2c"},
            "light": {"bg": "#ffffff", "text": "#1c1f24", "muted": "#5c636e", "grid": "#d9dde3",
                      "line": "#c26f0c"}}


class PageError(Exception):
    """An answer to the browser that is not 200: (status, one sentence)."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


# ------------------------------------------------------------ the picture ---

def choose(ds, det: str = "", x: str = "", y: str = "", plot: dict | None = None):
    """(detector, x, y, part, z) to draw. An empty choice follows what the
    suite on the scan server's PC shows (`plot`, its view_state), else the
    first detector over its innermost axes. y = None is a curve."""
    names = V.detector_names(ds)
    if not names:
        raise PageError(404, "no data yet")
    plot = plot if isinstance(plot, dict) else {}
    part, z = "abs", None
    follow = not det or det == plot.get("detector")
    if follow and plot.get("detector") in names:
        det = plot["detector"]
        part = plot.get("part") if plot.get("part") in V.PARTS else "abs"
        if not x:
            x = plot.get("x") or ""
            y = y or plot.get("y") or ""
            z = plot.get("z")
    if det not in names:
        det = names[0]
    da = V.detector(ds, det)
    if not da.dims:
        raise PageError(404, f"{det} is a single number")
    dx, dy = V.default_axes(da)
    if x not in da.dims:
        x, y = dx, dy
    if y not in da.dims or y == x:
        y = None
    return det, x, y, part, z


def held_at(da, keep, where: dict | None) -> dict:
    """Where to hold every axis that is not drawn: at the point being
    measured now, or else at the last one that has data."""
    now = {a["name"]: a["i"] for a in (where or {}).get("axes", ())
           if a.get("i") is not None and a.get("name")}
    out, rest = {}, da
    for d in da.dims:
        if d in keep:
            continue
        i = now.get(d)
        if i is None:
            vals = np.abs(rest.values) if np.iscomplexobj(rest.values) else rest.values
            axes = tuple(k for k, n in enumerate(rest.dims) if n != d)
            has = np.isfinite(np.asarray(vals, dtype=float)).any(axis=axes)
            i = int(np.flatnonzero(has)[-1]) if has.any() else 0
        i = max(0, min(int(i), da.sizes[d] - 1))
        out[d] = V.Slice("at", i)
        rest = rest.isel({d: slice(i, i + 1)})
    return out


def draw(ds, det: str = "", x: str = "", y: str = "", plot: dict | None = None,
         where: dict | None = None, theme: str = "dark", width: int = 720,
         scale: float = 1.0) -> bytes:
    """The live data as a PNG, `width` CSS pixels wide at `scale`.

    matplotlib's Agg canvas directly, no pyplot: safe outside the main
    thread (as eln.preview_png)."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    det, x, y, part, z = choose(ds, det, x, y, plot)
    da = V.detector(ds, det)
    held = held_at(da, [d for d in (x, y) if d], where)
    red = V.reduce_cube(da, x, y, held, part, runs={}, ds=ds)
    c = _PALETTE.get(theme, _PALETTE["dark"])

    def units(name):
        u = (ds[name].attrs.get("units", "") if name in ds.variables else
             da.attrs.get("units", "") if name == det else "")
        return f" [{u}]" if u else ""

    def coord(dim):
        v = red.data.coords[dim].values if dim in red.data.coords else None
        if v is not None and v.dtype.kind in "iuf" and np.isfinite(v).all():
            return np.asarray(v, dtype=float)
        return np.arange(red.data.sizes[dim], dtype=float)

    label = det
    if np.iscomplexobj(da.values):
        label = {"abs": f"|{det}|", "arg": f"arg {det}", "real": f"Re {det}",
                 "imag": f"Im {det}"}[part]
    label += "" if part == "arg" and np.iscomplexobj(da.values) else units(det)

    width = max(280, min(int(width), 1600))
    height = int(min(max(width * 0.62, 240), 620))
    dpi = 100.0 * max(1.0, min(float(scale), 3.0))
    fig = Figure(figsize=(width / 100, height / 100), dpi=dpi, facecolor=c["bg"],
                 layout="constrained")
    FigureCanvasAgg(fig)
    ax = fig.add_subplot(111, facecolor=c["bg"])
    vals = np.asarray(red.data.values, dtype=float)
    if y is None:
        ax.plot(coord(x), vals, lw=1.4, marker=".", ms=4, color=c["line"])
        ax.grid(color=c["grid"], lw=0.6)
        ax.set_ylabel(label, color=c["text"])
    else:
        lim = {}
        if isinstance(z, (list, tuple)) and len(z) == 2 and None not in z:
            lim = {"vmin": float(z[0]), "vmax": float(z[1])}
        mesh = ax.pcolormesh(coord(x), coord(y), np.ma.masked_invalid(vals), shading="nearest",
                             cmap="viridis", rasterized=True, **lim)
        bar = fig.colorbar(mesh, ax=ax)
        bar.set_label(label, color=c["text"])
        bar.ax.tick_params(colors=c["muted"], labelsize=8)
        bar.outline.set_edgecolor(c["grid"])
        ax.set_ylabel(y + units(y), color=c["text"])
    ax.set_xlabel(x + units(x), color=c["text"])
    ax.tick_params(colors=c["muted"], labelsize=8)
    for s in ax.spines.values():
        s.set_color(c["grid"])
    if held:
        ax.set_title("  ".join(f"{d} {V.coord_text(ds, d, s.i0)}" for d, s in held.items()),
                     color=c["muted"], fontsize=9)
    out = io.BytesIO()
    fig.savefig(out, format="png", facecolor=c["bg"])
    return out.getvalue()


# ------------------------------------------------------ the scan server side ---

class Watcher:
    """One connection to the scan server, shared by every open page.

    Two sockets on purpose: a live dataset can take seconds to arrive, and a
    button press must not wait behind it."""

    def __init__(self, host: str = "localhost", cmd_port: int = DEFAULT_CMD_PORT,
                 pub_port: int | None = None, timeout_ms: int = 4000):
        self._args = dict(host=host, cmd_port=cmd_port, pub_port=pub_port,
                          timeout_ms=timeout_ms, kind="gui", name="web view")
        self.client: ScanServerClient | None = None
        self.problem = "connecting to the scan server"
        self._data: ScanServerClient | None = None
        self._lock = threading.Lock()            # ds + view + pictures
        self._drawing = threading.Lock()         # one picture at a time
        self._ds, self._ds_rev = None, -1
        self._plot, self._view_rev = None, None
        self._pictures: OrderedDict = OrderedDict()
        self._asked = 0.0
        self._stop, self._wake = threading.Event(), threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="web-view")
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        self._wake.set()
        self._thread.join(timeout=6.0)

    # ---- the thread: connect, reconnect, fetch new data --------------------
    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._connect()
                if time.monotonic() - self._asked < WATCHED_S:
                    self._fetch()
            except Exception as exc:
                self.problem = f"{exc}" or type(exc).__name__
            self._wake.wait(1.0)
            self._wake.clear()
        self._drop()

    def _drop(self) -> None:
        for c in (self.client, self._data):
            if c is not None:
                c.close()
        self.client = self._data = None

    def _connect(self) -> None:
        c = self.client
        if c is not None and (c.status_age() or 0.0) < REBUILD_S:
            return
        self._drop()
        c = ScanServerClient(**self._args)
        try:
            c.start()
        except Exception:
            c.close()
            raise
        self._data = ScanServerClient(**self._args)      # only get_live / get_view
        self._view_rev = None
        self.client, self.problem = c, ""

    def _fetch(self) -> None:
        st = self.client.latest() or {}
        if st.get("view_rev") != self._view_rev:
            r = self._data.get_view()
            with self._lock:
                self._plot = (r.get("view") or {}).get("plot")
                self._pictures.clear()
            self._view_rev = st.get("view_rev")
        rev = int(st.get("live_rev") or 0)
        if rev < self._data.live_rev:
            self._data.live_rev = -1                     # the server was restarted
        if rev != self._data.live_rev:
            # None = the running scan has no point yet: the picture of the scan
            # before it must not stand under this one's name
            ds = self._data.get_live()
            with self._lock:
                self._ds, self._ds_rev = ds, self._data.live_rev
                self._pictures.clear()

    # ---- what the page asks ------------------------------------------------
    def state(self) -> dict:
        """Everything the page shows, except the picture."""
        first = time.monotonic() - self._asked > WATCHED_S
        self._asked = time.monotonic()
        if first:
            self._wake.set()                             # a page opened: data now
        c = self.client
        st = c.latest() if c is not None else None
        age = c.status_age() if c is not None else None
        if st is None or age is None or age > STALE_S:
            return {"connected": False,
                    "problem": self.problem or "the scan server does not answer"}
        out = {k: st.get(k) for k in FIELDS}
        out["connected"] = True
        out["holder"] = ((st.get("control") or {}).get("holder") or {}).get("host", "")
        with self._lock:
            ds, rev, plot = self._ds, self._ds_rev, self._plot
        live = {"rev": rev, "detectors": []}
        if ds is not None and rev > 0:
            live["detectors"] = [{"name": n, "dims": list(V.detector(ds, n).dims)}
                                 for n in V.detector_names(ds) if V.detector(ds, n).dims]
            try:
                live["shown"] = list(choose(ds, plot=plot)[:3])
            except PageError:
                pass
        out["live"] = live
        return out

    def picture(self, **what) -> bytes:
        with self._lock:
            ds, rev, plot = self._ds, self._ds_rev, self._plot
        if ds is None:
            raise PageError(404, "no data yet")
        key = (rev, tuple(sorted(what.items())))
        with self._drawing:
            with self._lock:
                if key in self._pictures:
                    return self._pictures[key]
            c = self.client
            where = ((c.latest() or {}).get("where_axes") if c is not None else None)
            png = draw(ds, plot=plot, where=where, **what)
            with self._lock:
                self._pictures[key] = png
                while len(self._pictures) > 8:
                    self._pictures.popitem(last=False)
            return png

    def log(self) -> list[str]:
        """The last 300 lines of the scan server's log."""
        c = self._need()
        n = int((c.latest() or {}).get("log_n") or 0)
        return c.get_log(max(0, n - 300)).get("lines") or []

    def _need(self) -> ScanServerClient:
        c = self.client
        if c is None or (c.status_age() or 99.0) > STALE_S:
            raise PageError(503, "no connection to the scan server: nothing was sent")
        return c

    def act(self, req: dict) -> str:
        """One button press -> what happened, in one sentence."""
        action = req.get("action")
        if action not in ACTIONS:
            raise PageError(400, "unknown button")
        c = self._need()
        st = c.command("status")["status"]               # now, not up to 0.5 s ago
        if not st.get("busy"):
            raise PageError(409, "nothing is running any more")
        # The page is a little behind, a phone's may be far behind: a press
        # meant for one scan must never hit the next one of the queue.
        pos = (st.get("queue") or {}).get("pos")
        if (req.get("scan"), req.get("pos")) != (st.get("scan"), pos):
            raise PageError(409, f"'{st.get('scan')}' is running now, not "
                                 f"'{req.get('scan')}': nothing was sent")
        if action == "answer":
            answer = req.get("answer")
            if answer not in ("continue", "abort", "all"):
                raise PageError(400, "unknown answer")
            if not st.get("pause_message") or req.get("message") != st["pause_message"]:
                raise PageError(409, "that question is not open any more")
            c.answer_pause(answer)
            return {"continue": "The scan carries on.", "abort": "This scan is aborted.",
                    "all": "This scan and the rest of the queue are aborted."}[answer]
        getattr(c, action)()
        return {"pause": "Pausing: the point being measured is finished first.",
                "resume": "The scan carries on.",
                "abort": f"Aborting '{st.get('scan')}'. Its data are kept.",
                "stop_queue": "Stopping this scan and the rest of the queue. "
                              "The data are kept."}[action]


# ------------------------------------------------------------ the web side ---

class WebView(ThreadingHTTPServer):
    """The page at http://localhost:<port>, for this PC only."""

    daemon_threads = True
    # On Windows "reuse" would let a second copy take the same port silently
    allow_reuse_address = False

    def __init__(self, watcher: Watcher, port: int = DEFAULT_PORT, say=print):
        self.watcher, self.say = watcher, say
        self.secret = secrets.token_urlsafe(24)
        super().__init__(("127.0.0.1", int(port)), _Handler)

    def handle_error(self, request, client_address):
        pass                                     # a phone that went out of reach


class _Handler(BaseHTTPRequestHandler):
    server: WebView
    protocol_version = "HTTP/1.1"
    timeout = 30                                 # a silent browser frees its thread

    def log_message(self, *args):                # not a line per request
        pass

    # ---- answering ---------------------------------------------------------
    def _send(self, body: bytes, kind: str, status: int = 200, **headers) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        for k, v in headers.items():
            self.send_header(k.replace("_", "-"), v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data: dict, status: int = 200) -> None:
        self._send(json.dumps(data).encode("utf-8"), "application/json", status)

    def _guarded(self, work) -> None:
        try:
            name = (self.headers.get("Host") or "").rsplit(":", 1)[0].lower()
            if name not in ("localhost", "127.0.0.1"):
                raise PageError(403, "open this page as http://localhost")
            work()
        except PageError as exc:
            self._json({"error": str(exc)}, exc.status)
        except (ConnectionError, socket.timeout):
            self.close_connection = True
        except Exception as exc:                 # the server's refusal, a timeout, ...
            self._json({"error": str(exc) or type(exc).__name__}, 502)

    # ---- requests ----------------------------------------------------------
    def do_GET(self):                            # noqa: N802 (http.server's name)
        self._guarded(self._get)

    def do_POST(self):                           # noqa: N802
        self._guarded(self._post)

    def _get(self) -> None:
        url = urlsplit(self.path)
        w = self.server.watcher
        if url.path == "/":
            # a fresh number in the page and in the header: only OUR script runs
            nonce = secrets.token_urlsafe(12)
            html = PAGE.read_text(encoding="utf-8").replace("{{nonce}}", nonce) \
                .replace("{{secret}}", self.server.secret)
            self._send(html.encode("utf-8"), "text/html; charset=utf-8",
                       Content_Security_Policy=(
                           f"default-src 'none'; script-src 'nonce-{nonce}'; "
                           f"style-src 'nonce-{nonce}'; img-src 'self' blob:; "
                           f"connect-src 'self'; base-uri 'none'; form-action 'none'; "
                           f"frame-ancestors 'none'"))
        elif url.path == "/api/state":
            self._json(w.state())
        elif url.path == "/api/log":
            self._json({"lines": w.log()})
        elif url.path == "/api/live.png":
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            try:
                width, scale = int(q.get("w", 720)), float(q.get("s", 1))
            except ValueError:
                raise PageError(400, "w and s are numbers") from None
            self._send(w.picture(det=q.get("det", ""), x=q.get("x", ""), y=q.get("y", ""),
                                 theme="light" if q.get("theme") == "light" else "dark",
                                 width=width, scale=scale), "image/png")
        elif url.path == "/icon.svg" and ICON.is_file():
            self._send(ICON.read_bytes(), "image/svg+xml")
        else:
            raise PageError(404, "no such page")

    def _post(self) -> None:
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if not 0 <= n <= 8192:
            self.close_connection = True
            raise PageError(413, "too long")
        body = self.rfile.read(n)
        # compared as bytes: a header may hold anything, and compare_digest
        # refuses text that is not ASCII
        given = (self.headers.get("X-AaltoFlow") or "").encode("utf-8", "replace")
        if not secrets.compare_digest(given, self.server.secret.encode("ascii")):
            raise PageError(403, "this page is from before a restart: reload it")
        if urlsplit(self.path).path != "/api/act":
            raise PageError(404, "no such page")
        try:
            req = json.loads(body.decode("utf-8"))
        except ValueError:
            req = None
        if not isinstance(req, dict):
            raise PageError(400, "not a request of this page")
        said = self.server.watcher.act(req)
        self.server.say(f"{req['action']} pressed in the browser ('{req.get('scan')}')")
        self._json({"said": said})


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="The scan server in a browser (this PC only)")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT,
                    help=f"port of the page (default {DEFAULT_PORT}); it always "
                         f"listens on this PC only")
    ap.add_argument("--connect", default="localhost", metavar="HOST",
                    help="PC of the scan server (default: this one)")
    ap.add_argument("--cmd-port", type=int, default=DEFAULT_CMD_PORT)
    ap.add_argument("--pub-port", type=int, default=None)
    a = ap.parse_args(argv)
    say = lambda msg: print(msg, flush=True)                              # noqa: E731
    watcher = Watcher(a.connect, a.cmd_port, a.pub_port)
    try:
        page = WebView(watcher, a.port, say=say)
    except OSError as exc:
        watcher.close()
        print(f"[ERROR] port {a.port} is taken: is the web view already running? ({exc})",
              file=sys.stderr)
        return 2
    say(f"web view at http://localhost:{a.port} (this PC only), scan server "
        f"{a.connect}:{a.cmd_port}")
    try:
        page.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        pass
    finally:
        page.server_close()
        watcher.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
