"""scan_server_view.py -- the measurement suite WATCHING a scan server.

The scan server (scan_core/scan_server.py) runs scans in its own process on
the lab PC. This file is the GUI half of watching one: a QObject that keeps
a connection, polls the server off the GUI thread, and hands the GUI what it
needs as Qt signals -- the status (progress, ETA, where, faults, the operator
question), new log lines, and the live dataset whenever the server has a newer
one. The Measurement tab then shows the server's scan with the SAME widgets it
shows its own scans with (ScanBuilder.attach_server).

Two connections, on purpose: a POLL client (status, log, live data -- a big
live map can take a moment to transfer) and a COMMAND client (Abort, Stop
queue, answers, take control). An Abort must never wait behind a transfer.

Nothing here owns the scan: closing the window closes the connections, and the
scan goes on (that is the point of the server).
"""

from __future__ import annotations

import threading
import time

from PySide6 import QtCore

from scan_core.scan_server import DEFAULT_CMD_PORT
from scan_core.scan_server_client import ScanServerClient, ScanServerError
from suite_common.control import ControlRefused, describe_holder, same_pc

#: seconds between two polls of the server
POLL_S = 0.5
_LOCAL = {"localhost", "127.0.0.1", "::1", ""}


def parse_target(text: str) -> tuple[str, int, int | None]:
    """'lab-pc', 'lab-pc:5551' or 'lab-pc:5551:5552' -> (host, cmd, pub|None)."""
    parts = [p.strip() for p in str(text or "").strip().split(":")]
    host = parts[0] or "localhost"
    cmd = int(parts[1]) if len(parts) > 1 and parts[1] else DEFAULT_CMD_PORT
    pub = int(parts[2]) if len(parts) > 2 and parts[2] else None
    return host, cmd, pub


class ServerWatch(QtCore.QObject):
    """One watched scan server. Signals arrive on the GUI thread."""

    status = QtCore.Signal(object)          # the status dict
    log_lines = QtCore.Signal(object)       # [str, ...] new lines, in order
    live = QtCore.Signal(object)            # an xarray.Dataset
    connection = QtCore.Signal(bool, str)   # answering?, why not
    scan_info = QtCore.Signal(object)       # get_scan: the submitted definitions
    view = QtCore.Signal(object)            # get_view: the server PC's plot choice
    design = QtCore.Signal(object)          # the server PC's Navigator design, as a local copy
    #: get_registry: the parameters the server's scans can use (a registry
    #: manifest, scan_core/registry_wire.py); emitted when registry_rev moves.
    #: Never emitted by a server older than 2026-10-11 (no registry_rev).
    registry_info = QtCore.Signal(object)

    def __init__(self, host: str = "localhost", cmd_port: int = DEFAULT_CMD_PORT,
                 pub_port: int | None = None, parent=None, poll_s: float = POLL_S):
        super().__init__(parent)
        self.host, self.cmd_port = host, int(cmd_port)
        self.pub_port = int(pub_port) if pub_port else self.cmd_port + 1
        self.poll_s = float(poll_s)
        self.last: dict = {}
        self.answering = False
        self.why = "connecting ..."
        self._log_next = None                # None = only the tail on the first poll
        self._scan_rev = -1                  # what get_scan / get_view were last
        self._queue_rev = -1                 # (queue_rev: any change of the list)
        self._view_rev = -1                  # fetched at (-1: fetch on first contact)
        self._design_rev = 0                 # 0 = none shared yet
        self.design_meta: dict | None = None  # the last design fetched (+ "path" here)
        self.scan: dict = {}                 # the last get_scan reply
        self.last_view: dict = {}            # the last get_view reply
        self._registry_rev = None            # the registry_rev last fetched
        #: the last get_registry reply ({registry_rev, registry, ...}), or None
        self.registry_reply: dict | None = None
        self._stop = threading.Event()
        self._poll = ScanServerClient(host, self.cmd_port, self.pub_port, timeout_ms=4000,
                                      kind="gui", name="measurement suite (watching)")
        self.client = ScanServerClient(host, self.cmd_port, self.pub_port, timeout_ms=4000,
                                       kind="gui", name="measurement suite")
        self._started = False
        #: fetch the live dataset again at the next poll, even at a revision
        #: already fetched (refetch_live)
        self._refetch_live = False
        # the plot choice to publish (set_view), sent from the poll thread so
        # dragging a slider never waits on the network; newest one wins
        self._view_out: dict | None = None
        self._design_out: tuple | None = None   # (path, kind, cell, width_um) to upload
        self._view_lock = threading.Lock()
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name="scanserver-watch")
        self._thread.start()

    # ------------------------------------------------------------------ #
    @property
    def label(self) -> str:
        return f"{self.host}:{self.cmd_port}"

    def is_local(self) -> bool:
        """True when the server runs on THIS PC: this suite is then the lab's
        own (it publishes its view and Navigator design; it submits only with
        "Run scans on this PC's scan server" ticked)."""
        if self.host.lower() in _LOCAL:
            return True
        pc = str(self.last.get("pc") or "")
        return bool(pc) and same_pc({"host": f"x@{pc}"}, self.client.identity)

    def refetch_live(self) -> None:
        """Hand over the server's live dataset once more at the next poll.
        The run pane asks for it when it set aside a dataset it could not yet
        tell from the previous scan's (ScanBuilder.show_server_dataset)."""
        self._refetch_live = True

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2.0)
        for c in (self._poll, self.client):
            try:
                c.close()
            except Exception:
                pass

    # ------------------------------------------------------------------ #
    def _loop(self):
        while not self._stop.is_set():
            try:
                if not self._started:
                    st = self._poll.start()
                    self.client.start()               # identity + heartbeat
                    self._started = True
                else:
                    st = self._poll.status()
                if not self.answering:
                    self.answering, self.why = True, ""
                    self.connection.emit(True, "")
                self.last = st
                self.status.emit(st)
                self._send_view()
                self._fetch_log(st)
                self._fetch_registry(st)
                self._fetch_scan_and_view(st)
                refetch, self._refetch_live = self._refetch_live, False
                if refetch or int(st.get("live_rev") or 0) > self._poll.live_rev \
                        or self._poll.live_notice > self._poll.live_rev:
                    ds = self._poll.get_live(force=refetch)
                    if ds is not None:
                        self.live.emit(ds)
            except Exception as exc:          # not answering: say so, keep trying
                if self.answering or self.why != str(exc):
                    self.answering, self.why = False, str(exc)
                    self.connection.emit(False, str(exc))
                self._started = False
                for c in (self._poll, self.client):
                    try:
                        c.close()
                    except Exception:
                        pass
            self._stop.wait(self.poll_s)

    def _fetch_scan_and_view(self, st: dict):
        """Definitions and view are fetched only when their revision moved:
        a definition is a few kB, not something to send twice a second."""
        rev = st.get("scan_rev")
        qrev = st.get("queue_rev")
        if (rev is not None and int(rev) != self._scan_rev) or                 (qrev is not None and int(qrev) != self._queue_rev):
            # a new submission, or an edit of the running queue (phase 2:
            # added / removed / moved scans, a scan that finished)
            r = self._poll.get_scan()
            self._scan_rev = int(r.get("scan_rev", rev if rev is not None else -1))
            self._queue_rev = int(r.get("queue_rev", qrev if qrev is not None else -1))
            self.scan = r
            self.scan_info.emit(r)
        rev = st.get("design_rev")
        if rev and int(rev) != self._design_rev:
            self._fetch_design(int(rev))
        rev = st.get("view_rev")
        if rev is not None and int(rev) != self._view_rev:
            r = self._poll.get_view()
            self._view_rev = int(r.get("view_rev", rev))
            self.last_view = r
            self.view.emit(r)

    def _fetch_registry(self, st: dict):
        """The server's parameter manifest, when its revision moved. A server
        from before 2026-10-11 has no registry_rev: nothing is fetched and the
        suite keeps its old behaviour (its own connections decide)."""
        rev = st.get("registry_rev")
        if rev is None or rev == self._registry_rev:
            return
        try:
            r = self._poll.get_registry()
        except ScanServerError:
            self._registry_rev = rev          # refused: do not ask again for it
            return
        if not isinstance(r.get("registry"), dict):
            self._registry_rev = rev
            return
        self._registry_rev = r.get("registry_rev", rev)
        self.registry_reply = r
        self.registry_info.emit(r)

    def _fetch_design(self, rev: int):
        """The server PC's design file, written to a local cache folder (the
        Navigator opens files), then announced with its kind / cell / width."""
        import base64
        import hashlib
        import tempfile
        from pathlib import Path
        r = self._poll.get_design()
        self._design_rev = int(r.get("design_rev") or rev)
        d = r.get("design")
        if not d or not d.get("data"):
            return
        raw = base64.b64decode(d["data"])
        folder = Path(tempfile.gettempdir()) / "aaltoflow-watched-designs"
        folder.mkdir(parents=True, exist_ok=True)
        name = Path(str(d.get("name") or "design")).name           # a name, never a path
        path = folder / f"{hashlib.sha1(raw).hexdigest()[:12]}_{name}"
        if not path.exists():
            path.write_bytes(raw)
        meta = {k: d.get(k) for k in ("name", "kind", "cell", "width_um")}
        meta["path"] = str(path)
        self.design_meta = meta
        self.design.emit(meta)

    def _fetch_log(self, st: dict):
        n = int(st.get("log_n") or 0)
        if self._log_next is None:
            # first contact: the last lines, not a whole night's log
            self._log_next = max(0, n - 30)
        if n <= self._log_next:
            return
        r = self._poll.get_log(self._log_next)
        lines = r.get("lines") or []
        self._log_next = int(r.get("next", n))
        if lines:
            self.log_lines.emit(list(lines))

    # ---- commands (GUI thread; short, own connection) -----------------
    def _do(self, fn, *a, **k) -> tuple[bool, str]:
        try:
            fn(*a, **k)
            return True, ""
        except ControlRefused as exc:
            return False, str(exc)
        except (ScanServerError, TimeoutError) as exc:
            return False, str(exc)
        except Exception as exc:
            return False, f"{type(exc).__name__}: {exc}"

    def abort(self):
        return self._do(self.client.abort)

    def stop_queue(self):
        return self._do(self.client.stop_queue)

    def pause(self):
        return self._do(self.client.pause)

    def resume(self):
        return self._do(self.client.resume)

    def answer(self, value):
        return self._do(self.client.answer_pause, value)

    def clear_fault(self, module: str):
        return self._do(self.client.clear_fault, module)

    def submit(self, recipe, attrs=None):
        return self._do(self.client.submit, recipe, attrs=attrs)

    def submit_queue(self, entries, attrs=None):
        return self._do(self.client.submit_queue, entries, attrs=attrs)

    # editing the RUNNING queue (phase 2): control, like submit
    def queue_add(self, entries, index=None, attrs=None):
        return self._do(self.client.queue_add, entries, index=index, attrs=attrs)

    def queue_remove(self, entry_id: int):
        return self._do(self.client.queue_remove, id=entry_id)

    def queue_move(self, entry_id: int, to: int):
        return self._do(self.client.queue_move, to, id=entry_id)

    def may_submit(self) -> bool:
        """Would the server take a scan (or a queue edit) from this suite?
        Phase 2: whoever holds control of the server, or anyone while nobody
        holds it -- from any PC (the ControlLease rule of every module)."""
        return self.answering and self.control_text()[0] in ("you", "free")

    def set_view(self, view: dict) -> None:
        """Publish this suite's plot choice (sent at the next poll; only the
        suite on the server's own PC is allowed to)."""
        with self._view_lock:
            self._view_out = dict(view)

    def set_design(self, path, kind: str = "gds", cell: str = "",
                   width_um: float = 0.0) -> None:
        """Share the Navigator's design file (uploaded at the next poll; only
        the suite on the server's own PC is allowed to)."""
        with self._view_lock:
            self._design_out = (str(path), kind, cell, float(width_um))

    def _send_view(self):
        with self._view_lock:
            up, self._design_out = self._design_out, None
        if up is not None:
            try:
                self._poll.set_design(*up)
            except Exception:
                pass                      # sharing a drawing is never an error
        with self._view_lock:
            v, self._view_out = self._view_out, None
        if v is not None:
            try:
                self._poll.set_view(v)            # the poll connection: never delays an Abort
            except Exception:
                pass                      # a view is a convenience, never an error

    def take_control(self, force: bool = False):
        try:
            return (self.client.take_control(force=force), "")
        except Exception as exc:
            return False, str(exc)

    def release_control(self):
        return self._do(self.client.release_control)

    # ---- control, from the last status ----------------------------------
    def control_text(self) -> tuple[str, str]:
        """(state, text): state 'you' / 'other' / 'free'."""
        c = (self.last or {}).get("control") or {}
        h = c.get("holder")
        if not h:
            return "free", "control: nobody (anyone may act)"
        if h.get("id") == self.client.identity["id"] or same_pc(h, self.client.identity):
            return "you", "control: this PC"
        since = time.strftime("%H:%M", time.localtime(h.get("since", 0) or 0))
        return "other", f"control: {describe_holder(h)} since {since} -- you are watching"


class ServerFaults:
    """What the PAUSED banner asks of a 'fault lab' (ScanBuilder._on_paused):
    can this module's fault be cleared, and clear it -- answered from the
    server's status and sent to the server."""

    def __init__(self, watch: ServerWatch):
        self.watch = watch

    def can_clear_fault(self, name: str) -> bool:
        for f in (self.watch.last or {}).get("faults") or []:
            if f.get("module") == name:
                return bool(f.get("can_clear"))
        return False

    def clear_fault(self, name: str):
        ok, why = self.watch.clear_fault(name)
        if not ok:
            raise RuntimeError(why)
        return {"ok": True}


# ───────────────── a submitted definition, as lines to read ──────────────────

def _num(v) -> str:
    try:
        return f"{float(v):g}"
    except (TypeError, ValueError):
        return str(v)


def _axis_text(ax: dict) -> str:
    """One axis of a recipe dict, the way the Scan tab would say it."""
    t = ax.get("type", "linear")
    if t in ("grid", "raster"):
        x, y = ax.get("x") or {}, ax.get("y") or {}
        return (f"2-D grid  {x.get('param', '?')} {_num(x.get('start'))} -> "
                f"{_num(x.get('stop'))} ({x.get('num', '?')})  x  {y.get('param', '?')} "
                f"{_num(y.get('start'))} -> {_num(y.get('stop'))} ({y.get('num', '?')})") + _zz(ax)
    if t == "zip":
        parts = [f"{m.get('param', '?')} {_num(m.get('start'))} -> {_num(m.get('stop'))}"
                 for m in ax.get("params") or ax.get("members") or []]
        return f"together ({ax.get('num', '?')} pts):  " + ",  ".join(parts) + _zz(ax)
    if t == "repeat":
        how = "averaged" if ax.get("mode") == "average" else "every run kept"
        every = f", every {_num(ax['interval_s'])} s" if ax.get("interval_s") else ""
        return f"repeat x{ax.get('num', '?')} ({how}{every})"
    if t == "array":
        vals = ax.get("values") or []
        # a short list is shown as it is (an enum's options read better than
        # a count); options and text are never formatted as numbers
        shown = (": " + ", ".join(_num(v) for v in vals)) if 0 < len(vals) <= 6 else ""
        return (f"{ax.get('param', '?')}: {len(vals)} listed values{shown}") + _zz(ax)
    if t == "file":
        return f"{ax.get('param', '?')}: values from {ax.get('path') or ax.get('file', '?')}" + _zz(ax)
    if isinstance(ax.get("segments"), list) and ax["segments"]:
        # up and down (2026-10-14): the path the runs take
        segs = [s for s in ax["segments"] if isinstance(s, dict)]
        path = " -> ".join([_num(segs[0].get("start"))] + [_num(s.get("stop")) for s in segs])
        return f"{ax.get('param', '?')}  {path}  ({len(segs)} segments)" + _zz(ax)
    text = (f"{ax.get('param', '?')}  {_num(ax.get('start'))} -> {_num(ax.get('stop'))}, "
            f"{ax.get('num', '?')} pts" + (", log" if ax.get("spacing") == "log" else ""))
    if t == "fly":
        text += f"  (fly at {_num(ax.get('speed'))}/s" + (
            f", moving {ax['move']}" if ax.get("move") else "") + ")"
    return text + _zz(ax)


def _zz(ax: dict) -> str:
    """The axis's own zig-zag (per axis since 2026-10-11)."""
    return "  zig-zag" if ax.get("zigzag") is True else ""


def _routine_text(hook: dict) -> str:
    """One hook: when, and what it does."""
    when = hook.get("when", "?")
    if when == "each_sweep":
        when = f"{hook.get('edge', 'start')} of each {hook.get('axis', '?')} sweep"
        if int(hook.get("every") or 1) > 1:
            when += f" (every {hook['every']})"
    elif when == "every_n_points":
        when = f"every {hook.get('n', '?')} points"
    else:
        when = when.replace("_", " ")
    action = hook.get("action", "?")
    if action != "call":
        return f"{when}: {action}"
    from scan_core.hooks import routine_steps
    try:
        steps = routine_steps(hook.get("args") or {})
    except Exception:
        steps = []
    parts = []
    for s in steps:                      # ("set", id, v) / ("action", id) / (kind, spec)
        if s[0] == "set":
            parts.append(f"{s[1]} = {_num(s[2])}")
        elif s[0] == "action":
            from scan_core.hooks import args_text
            parts.append(f"run {s[1]}" + (f" ({args_text(s[2])})" if len(s) > 2 else ""))
        else:
            parts.append(str(s[0]).replace("_", " "))
    return f"{when}: " + ("; ".join(parts) if parts else "(routine)")


def definition_lines(recipe: dict, attrs: dict | None = None) -> list[tuple[str, str]]:
    """(section, text) lines describing a submitted scan: run info, axes
    (outer first), conditions, routines, detectors. Plain data -> testable."""
    out: list[tuple[str, str]] = []
    attrs = attrs or {}
    from scan_core.run_info import from_attrs
    for k, v in from_attrs(attrs).items():           # standard + the lab's own
        out.append(("run info", f"{k}: {v}"))
    axes = recipe.get("axes") or []
    if recipe.get("zigzag") is True:
        # an older definition with the removed scan-wide switch: shown as the
        # per-axis flags it runs as (recipe.upgrade_scan_wide_zigzag)
        from scan_core.recipe import upgrade_scan_wide_zigzag
        axes = upgrade_scan_wide_zigzag(axes)
    for i, ax in enumerate(axes):
        out.append(("axes", f"{i + 1}. " + _axis_text(ax)))
    for k, v in (recipe.get("fixed") or {}).items():
        out.append(("conditions", f"{k} = {_num(v)}"))
    for h in recipe.get("hooks") or []:
        out.append(("routines", _routine_text(h)))
    dets = recipe.get("detectors") or []
    if dets:
        out.append(("detectors", ", ".join(dets)))
    if recipe.get("diagonal"):
        out.append(("axes", "diagonal row change"))
    # the scout pass (and an older definition's XY mask, which is the same thing)
    m = recipe.get("scout") or recipe.get("mask")
    if isinstance(m, dict):
        src = m.get("from")
        if isinstance(src, dict):
            src = src.get("file")
        axes = m.get("axes")
        where = (", ".join(f"{n} every {k}" for n, k in axes.items())
                 if isinstance(axes, dict) else f"every {m.get('step', 3)}. point")
        out.append(("axes", f"scout pass: mask from {src}" if src
                    else f"scout pass: {m.get('detector')}, {where}"))
    return out
