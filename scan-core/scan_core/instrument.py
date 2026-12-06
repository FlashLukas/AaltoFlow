"""instrument.py -- one ZeroMQ client that works for EVERY service in the suite.

The whole suite speaks one wire contract (see `docs/DEVELOPER_NOTES.md` section 4):

    commands   REQ/REP, JSON; every reply is {"ok": true, ...} or
               {"ok": false, "error": ...}
    telemetry  PUB/SUB, multipart [topic, json], topics b"status" and b"event"
    universal  every service answers status / info / get_config / set_config
    semantics  FIRE-AND-FORGET -- {"ok": true} means ACCEPTED, not DONE

Because that contract is uniform, scan-core does not need seven client classes
and does not import a single instrument package. It needs one generic client
plus, per knob, a short declaration of three things: which verb sets it, which
status field reads it back, and how you can tell it has arrived.

That last one is where naive code goes wrong -- see `adopt_then_flag`.

Keeping this generic is deliberate: scan-core knows the PROTOCOL, not the
instruments. Adding an instrument to a scan is then a declaration in `lab.py`,
not new code here.
"""

from __future__ import annotations

import json
import threading
import time

import zmq
from suite_common import secure
from suite_common.control import HEARTBEAT_S, make_identity


#: Defined in errors.py (which imports nothing) so the engine can catch it
#: without importing pyzmq; re-exported here because this is where callers
#: have always imported it from.
from .errors import ScanAborted  # noqa: E402,F401


class InstrumentError(RuntimeError):
    """A service replied {"ok": false}, or could not be reached at all."""


class InstrumentUnreachable(InstrumentError):
    """The service did not answer at all (no reply within the timeout).

    Not a refusal: the command may never have arrived. Most often the service
    is being restarted, and is back a few seconds later. The engine treats it
    as a fault (errors.faults_of_error): PAUSE, then measure the point again
    once the service answers -- instead of ending the scan."""

    #: how the engine (which cannot import pyzmq) recognises one
    unreachable = True

    def __init__(self, message: str, instrument: str = ""):
        super().__init__(message)
        self.instrument = instrument


class ScanBusy(InstrumentError):
    """Another scan is using this instrument (one scan at a time; control.py).

    Raised BEFORE the scan moves anything, so nothing needs undoing."""

    def __init__(self, message: str, instrument: str = ""):
        super().__init__(message)
        self.instrument = instrument


class InstrumentFault(InstrumentError):
    """The service answers, but its status says its readings are not trustworthy.

    Raised by `wait_until` when the status keeps carrying a non-empty
    `hw_error` (the last hardware read failed) or `fault` (the module itself
    says measuring now would give wrong data -- e.g. a tracker lost its
    reference).
    A settle wait must not declare a knob "arrived" on such a frame: the flag
    it would believe was computed from a read that failed. The engine treats
    this like any other fault: it pauses (GUI) or stops (headless).
    """

    #: how the engine (which cannot import pyzmq) recognises one
    is_fault = True

    def __init__(self, message: str, instrument: str = ""):
        super().__init__(message)
        self.instrument = instrument


#: Seconds a PUB status frame may be old before `status()` stops trusting it.
#: Services publish at 5-10 Hz, so 2 s is 10-20 missed frames: not a hiccup.
STALE_AFTER_S = 2.0

#: Seconds a settle wait tolerates `hw_error` / `fault` before it raises. One
#: failed read in a long magnet ramp should not end a point; a failure that
#: persists must. (The flag is never BELIEVED during that time -- only the
#: decision to give up waits.)
FAULT_GRACE_S = 1.0


def status_problem(st: dict) -> str:
    """The reason this status frame cannot be trusted, or "" when it can.

    Suite-wide convention (docs/DEVELOPER_NOTES.md section 4): `hw_error` is
    "" when fine and the error text when the last hardware read failed;
    `fault` is "" when fine and a message when the module says a measurement
    now would be wrong. A missing key means "fine" -- older modules do not
    publish them. Anything falsy (None, False, "") is fine.
    """
    if not isinstance(st, dict):
        return ""
    hw = st.get("hw_error")
    fault = st.get("fault")
    parts = []
    if fault:
        parts.append("fault" if fault is True else str(fault))
    if hw:
        parts.append("hardware read failed: " + ("?" if hw is True else str(hw)))
    return "; ".join(parts)


class Instrument:
    """A live connection to one instrument service.

    Holds a REQ socket for commands (guarded by a lock, since REQ is strictly
    one request at a time) and a background SUB thread that caches the latest
    status frame -- so polling `status()` costs nothing on the network.
    """

    def __init__(self, name: str, host: str = "localhost",
                 cmd_port: int = 5555, pub_port: int | None = None,
                 timeout_ms: int = 3000, stale_after_s: float = STALE_AFTER_S,
                 fault_grace_s: float = FAULT_GRACE_S):
        self.name = name
        # role "scan": one scan at a time per instrument (claim_scan below)
        self.identity = make_identity("machine", "scan-core", role="scan")
        self._gui_beat = False          # heartbeats for the Control tab's identity
        self._scan_beat = False         # ... and for a scan that holds a claim
        # the Control tab's clicks go as a person ("gui"), see gui_command
        self.gui_identity = make_identity("gui", "measurement suite")
        self._hb: threading.Thread | None = None
        #: the service's last word on control (from heartbeats), or None
        self.control: dict | None = None
        #: see STALE_AFTER_S / FAULT_GRACE_S; per instrument, so a test (or a
        #: service that publishes unusually slowly) can change them
        self.stale_after_s = float(stale_after_s)
        self.fault_grace_s = float(fault_grace_s)
        self.host = host
        self.cmd_port = cmd_port
        self.pub_port = pub_port if pub_port is not None else cmd_port + 1

        self._ctx = zmq.Context.instance()
        self._timeout_ms = timeout_ms
        self._req = self._ctx.socket(zmq.REQ)
        self._req.setsockopt(zmq.RCVTIMEO, timeout_ms)
        # a send that cannot be delivered (no connection: a CurveZMQ handshake
        # refused in the wrong mode) must time out too, not wait forever
        self._req.setsockopt(zmq.SNDTIMEO, timeout_ms)
        self._req.setsockopt(zmq.LINGER, 0)
        # encrypted, and the service's key checked, when the lab's policy
        # secures this module (suite_common/secure.py); plain otherwise
        secure.secure_client(self._req, host, name)
        self._req.connect(f"tcp://{host}:{self.cmd_port}")

        self._sub = self._ctx.socket(zmq.SUB)
        secure.secure_client(self._sub, host, name)
        self._sub.connect(f"tcp://{host}:{self.pub_port}")
        self._sub.setsockopt(zmq.SUBSCRIBE, b"")

        self._latest: dict = {}
        #: time.monotonic() of the last PUB status frame (None = none yet)
        self._latest_t: float | None = None
        #: malformed frames seen, and when one was last reported (rate limit)
        self.bad_frames = 0
        self._bad_logged_t = -1e9
        self._lock = threading.Lock()
        self._req_lock = threading.Lock()
        self._stop = threading.Event()
        self.on_event = lambda level, msg: None
        #: set by Lab.set_abort: checked inside every settle wait, so Abort does
        #: not have to wait for the timeout of a knob that will never settle
        self.should_abort = None

        self._t = threading.Thread(target=self._listen,
                                   name=f"scan-sub-{name}", daemon=True)
        self._t.start()

    # ---- lifecycle -------------------------------------------------------

    def start(self) -> dict:
        """Confirm the service is really there; return its `info` block.

        Call this before a scan starts. Failing here costs a second; failing on
        the first setpoint costs however long it took to prepare the sample.
        """
        return self.command("info").get("info", {})

    def close(self) -> None:
        self._stop.set()
        self._t.join(timeout=1.0)
        if self._hb is not None:
            self._hb.join(timeout=4.0)       # it may be inside one round trip
        self._req.close(0)
        self._sub.close(0)

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    # ---- commands and status --------------------------------------------

    def gui_command(self, verb: str, **kwargs) -> dict:
        """A command a PERSON sent from the measurement suite's Control tab.

        It travels as a "gui" client, not as the scan's "machine": a person at a
        panel is exactly who control exists for (a scan is not locked out, a
        trainee at another PC is). See suite_common/control.py.
        """
        return self.command(verb, _client=self.gui_identity, **kwargs)

    def start_gui_heartbeat(self) -> None:
        """Say "the suite is still here" every few seconds, as a GUI does, so
        the service lists it and a control it took does not lapse."""
        self._gui_beat = True
        self._ensure_heartbeat()

    def claim_scan(self, label: str, on_behalf_of: dict | None = None) -> bool:
        """Claim this instrument for ONE scan (suite_common/control.py).

        True = claimed; the claim is kept alive by heartbeats until
        `release_scan`. False = the service predates the claim (it answers
        "unknown command") -- it cannot be protected, the caller decides what
        to say. Raises ScanBusy when another scan holds it, or another PC holds
        control of it (when nobody does, the service gives this scan's PC
        control until release_scan).

        `on_behalf_of`: the client that ASKED for the scan (the scan server
        passes the submitter). Control held on THAT PC then counts as the
        scan's own -- the office tweaked an instrument, then submitted a scan
        to the lab's scan server. Older services ignore the extra field.
        """
        extra = {}
        if on_behalf_of:
            extra["on_behalf_of"] = {"name": str(on_behalf_of.get("name") or ""),
                                     "host": str(on_behalf_of.get("host") or "")}
        try:
            self.command("claim_scan", label=label, **extra)
        except InstrumentError as exc:
            text = str(exc)
            if "unknown command" in text:
                return False
            # another scan holds it, or another PC holds CONTROL (a scan
            # needs control too): refused before anything moved
            if "busy: scan" in text or "read-only:" in text:
                raise ScanBusy(text, self.name) from None
            raise
        self._scan_beat = True
        self._ensure_heartbeat()
        return True

    def release_scan(self) -> None:
        self._scan_beat = False
        try:
            self.command("release_scan")
        except Exception:
            pass           # down: the claim lapses by itself after the lease

    def _ensure_heartbeat(self) -> None:
        # ONE thread for both identities; it runs a REQ round trip, which must
        # never sit on the GUI thread
        if self._hb is not None:
            return

        def beat():
            while not self._stop.wait(HEARTBEAT_S):
                try:
                    if self._gui_beat:
                        r = self.gui_command("heartbeat")
                        self.control = r.get("control", self.control)
                    if self._scan_beat:
                        self.command("heartbeat")
                except Exception:
                    pass        # a service without control, or down for a moment
        self._hb = threading.Thread(target=beat, daemon=True,
                                    name=f"scan-heartbeat-{self.name}")
        self._hb.start()

    def command(self, verb: str, _timeout_ms: int | None = None,
                _client: dict | None = None, **kwargs) -> dict:
        """Send one command. Raises InstrumentError unless the reply says ok.

        `_timeout_ms` raises the receive timeout for this ONE call. Needed when
        a module chooses to block inside the verb rather than the suite's usual
        trigger-and-poll: a VNA sweep can take many seconds, and the default 3 s
        would time out, rebuild the socket and fail the scan. Prefer a module
        that returns immediately and reports readiness in status -- but a
        blocking read is sometimes all a driver gives you.
        """
        msg = {"cmd": verb}
        msg.update(kwargs)
        # Who we are to the service (suite_common/control.py): a MACHINE
        # client, so a scan keeps running while a person's GUI holds control
        # of the instrument (Lukas's choice, 2026-09-29).
        msg["client"] = _client or self.identity
        with self._req_lock:
            if _timeout_ms is not None:
                self._req.setsockopt(zmq.RCVTIMEO, int(_timeout_ms))
            try:
                for attempt in (1, 2):
                    try:
                        self._req.send_json(msg)
                        # recv_multipart, not recv_json: a reply may carry
                        # BINARY parts after its JSON header (a camera frame,
                        # 2026-10-10; decode_reply). A plain reply is one part.
                        reply = decode_reply(self._req.recv_multipart())
                        break
                    except zmq.Again:
                        # A timed-out REQ socket is stuck in the wrong half of its
                        # state machine and will never work again -- rebuild it, or
                        # every later command in the scan fails too.
                        # The service may also speak the other mode than the
                        # policy now says (started before it changed): the new
                        # socket tries that mode, once (secure.no_answer). Safe
                        # to resend: a wrong-mode request never reaches it.
                        flipped = secure.no_answer(self.host, self.name)
                        self._reset_req()
                        if _timeout_ms is not None:
                            self._req.setsockopt(zmq.RCVTIMEO, int(_timeout_ms))
                        if not (flipped and attempt == 1):
                            waited = _timeout_ms if _timeout_ms is not None else self._timeout_ms
                            raise InstrumentUnreachable(
                                f"{self.name}: no reply to {verb!r} within "
                                f"{waited} ms (is the service running on "
                                f"{self.host}:{self.cmd_port}?)", self.name) from None
            finally:
                if _timeout_ms is not None:
                    # Always put the default back, even on the error path, or
                    # one slow read silently changes the timeout of every later
                    # command on this socket.
                    self._req.setsockopt(zmq.RCVTIMEO, self._timeout_ms)
        if not reply.get("ok"):
            err = InstrumentError(
                f"{self.name}: {verb} refused: "
                f"{reply.get('error', 'no reason given')}")
            if reply.get("skip_point"):
                # The module says: this setpoint cannot be produced at all
                # (superk: a wavelength between two crystals), nothing was
                # written. The engine then leaves THIS point out -- not
                # measured, with a warning -- instead of ending the scan.
                err.skip_point = True
            raise err
        return reply

    def status(self) -> dict:
        """Latest status as a plain dict, from the PUB cache where possible.

        The cache is only trusted while it is FRESH (younger than
        `stale_after_s`). Before 2026-09-28 it was trusted forever: a service
        that crashed kept "answering" with its last frame -- stable flags,
        readings and all -- and a detector reading the status recorded that
        frozen number at every later point, with nothing raised. Now an old
        cache falls back to asking the service directly, and if that fails too
        this RAISES, naming how long the service has been silent (Lukas's
        decision A: a dead instrument must be loud).
        """
        with self._lock:
            d = dict(self._latest)
            t = self._latest_t
        age = None if t is None else time.monotonic() - t
        if d and age is not None and age <= self.stale_after_s:
            return d
        try:
            return self.command("status").get("status", {})
        except InstrumentError as exc:
            if age is None:
                raise                           # never heard from it at all
            # silent AND not answering = unreachable (a restart, usually);
            # silent but REFUSING the request stays an ordinary error
            cls = (InstrumentUnreachable if getattr(exc, "unreachable", False)
                   else InstrumentError)
            err = cls(
                f"{self.name}: the service has not published a status for "
                f"{age:.1f} s and does not answer a status request either "
                f"({exc}). Is it still running?")
            err.instrument = self.name
            raise err from exc

    def latest(self) -> dict | None:
        """The cached status if it is FRESH, else None -- never the network.

        For a GUI timer (the control panel polls every instrument a few times
        a second on the GUI thread): `status()` falls back to a request, which
        for a dead service blocks for the whole REQ timeout -- the window would
        freeze. A panel would rather show nothing new than a frozen window or
        a stale number presented as live.
        """
        with self._lock:
            d = dict(self._latest)
            t = self._latest_t
        if d and t is not None and time.monotonic() - t <= self.stale_after_s:
            return d
        return None

    def status_age(self) -> float | None:
        """Seconds since the last PUB status frame; None if none arrived yet."""
        with self._lock:
            t = self._latest_t
        return None if t is None else time.monotonic() - t

    def wait_until(self, predicate, timeout_s: float = 30.0,
                   poll_s: float = 0.05, what: str = "condition",
                   cancel=None) -> dict:
        """Block until `predicate(status_dict)` holds; return that status.

        Raises TimeoutError rather than returning a flag. A scan that quietly
        records points the hardware never reached produces data that looks
        perfectly fine and is wrong, so this failure has to be loud.

        `should_abort` (set by `Lab.set_abort`) is checked every poll, so the
        operator's Abort takes effect DURING a settle wait. Without it, Abort is
        only seen between points, and a knob that never settles makes the whole
        window look frozen for the length of the timeout.

        A frame carrying `hw_error` or `fault` (see `status_problem`) is NEVER
        accepted as settled: its done-flag was computed from a read that
        failed. If the problem lasts longer than `fault_grace_s` this raises
        InstrumentFault, which the engine turns into a PAUSE (or a clear stop
        when nobody is there to fix it) -- instead of silently accepting the
        point, as it did before 2026-09-28.

        `cancel()` -> True ends the wait at once, returning the current status:
        the knob has been SUPERSEDED by a newer command (see the manifest
        setter). A target-echo settle (gotcha #40) would otherwise wait for an
        echo of a target that no longer exists -- a fly row ended by a "stop
        here" setpoint left its own move waiting for up to its whole timeout.
        """
        deadline = time.monotonic() + timeout_s
        bad_since = None
        while True:
            st = self.status()
            if cancel is not None and cancel():
                return st
            problem = status_problem(st)
            if problem:
                now = time.monotonic()
                bad_since = now if bad_since is None else bad_since
                if now - bad_since >= self.fault_grace_s:
                    raise InstrumentFault(
                        f"{self.name}: {problem} (while waiting for {what})",
                        instrument=(getattr(self, "alias", None)
                                    or (getattr(self, "manifest", None) or {}).get("module")
                                    or self.name))
            else:
                bad_since = None
                if predicate(st):
                    return st
            if self.should_abort is not None and self.should_abort():
                raise ScanAborted(f"{self.name}: aborted while waiting for {what}")
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"{self.name}: waited {timeout_s:g} s for {what}; "
                    f"last status={_brief(st)}")
            time.sleep(poll_s)

    # ---- internals -------------------------------------------------------

    def _reset_req(self):
        endpoint = self._req.LAST_ENDPOINT
        self._req.close(0)
        self._req = self._ctx.socket(zmq.REQ)
        self._req.setsockopt(zmq.RCVTIMEO, self._timeout_ms)
        # a send that cannot be delivered (no connection: a CurveZMQ handshake
        # refused in the wrong mode) must time out too, not wait forever
        self._req.setsockopt(zmq.SNDTIMEO, self._timeout_ms)
        self._req.setsockopt(zmq.LINGER, 0)
        secure.secure_client(self._req, self.host, self.name)
        if endpoint:
            self._req.connect(
                endpoint.decode() if isinstance(endpoint, bytes) else endpoint)

    def _listen(self):
        """The SUB thread: keep the latest status frame and its arrival time.

        It must SURVIVE a bad frame. Before 2026-09-28 one malformed message
        (a module mid-restart, a stray publisher on the port, a non-JSON
        payload) killed this thread silently -- and the cache then held that
        instrument's last status forever. Now a bad frame is counted, reported
        through `on_event` (at most every 10 s, or a broken publisher at 10 Hz
        would flood the log), and skipped.
        """
        poller = zmq.Poller()
        poller.register(self._sub, zmq.POLLIN)
        gen = secure.flip_generation()
        while not self._stop.is_set():
            if gen != secure.flip_generation():
                # a request found the service in the other mode than the
                # policy says (secure.no_answer): telemetry follows it
                gen = secure.flip_generation()
                try:
                    poller.unregister(self._sub)
                    endpoint = self._sub.LAST_ENDPOINT
                    self._sub.close(0)
                    self._sub = self._ctx.socket(zmq.SUB)
                    secure.secure_client(self._sub, self.host, self.name)
                    self._sub.connect(endpoint.decode() if isinstance(endpoint, bytes)
                                      else endpoint)
                    self._sub.setsockopt(zmq.SUBSCRIBE, b"")
                    poller.register(self._sub, zmq.POLLIN)
                except zmq.ZMQError:
                    if self._stop.is_set():
                        break
            try:
                if not poller.poll(200):
                    continue
                parts = self._sub.recv_multipart()
            except zmq.ZMQError:
                if self._stop.is_set():
                    break                       # closing: the socket went away
                time.sleep(0.2)
                continue
            try:
                if len(parts) != 2:
                    raise ValueError(f"expected [topic, json], got {len(parts)} part(s)")
                topic, payload = parts
                d = json.loads(payload)
                if not isinstance(d, dict):
                    raise ValueError(f"payload is a {type(d).__name__}, not an object")
                if topic == b"status":
                    with self._lock:
                        self._latest = d
                        self._latest_t = time.monotonic()
                elif topic == b"event":
                    self._emit(d.get("level", "info"), d.get("msg", ""))
            except Exception as exc:
                self.bad_frames += 1
                now = time.monotonic()
                if now - self._bad_logged_t >= 10.0:
                    self._bad_logged_t = now
                    self._emit("warn", f"{self.name}: ignored a malformed "
                                       f"message ({exc}); {self.bad_frames} so far")

    def _emit(self, level, msg):
        """Call on_event without letting a broken callback kill the listener."""
        try:
            self.on_event(level, msg)
        except Exception:
            pass


def decode_reply(parts) -> dict:
    """A REP reply (one or more ZeroMQ message parts) -> the reply dict.

    The suite's replies are ONE JSON part. Since 2026-10-10 a reply may also
    carry BINARY parts -- a camera frame of 2 million 12-bit pixels is 4 MB as
    raw bytes, but ~6 MB as base64 inside JSON plus the time to encode and
    parse it. The JSON header then lists them, in order:

        part 0   {"ok": true, ..., "binary": [{"key": "image",
                                               "dtype": "<u2",
                                               "shape": [1096, 1936]}]}
        part 1   the raw bytes of "image" (C order, the dtype's byte order)

    and each one is put into the dict under its `key` as a numpy array, so a
    caller sees `reply["image"]` exactly as if it had come inside the JSON.
    A service sends this form only to a client that asked for it (the request
    says "binary": true), so a console speaking plain JSON never meets it.
    CurveZMQ encrypts every part of a message, so this works encrypted too.
    """
    if not parts:
        raise InstrumentError("empty reply")
    reply = json.loads(parts[0])
    if not isinstance(reply, dict):
        raise InstrumentError(f"reply is a {type(reply).__name__}, not an object")
    specs = reply.pop("binary", None) or []
    if len(parts) - 1 != len(specs):
        raise InstrumentError(
            f"reply header lists {len(specs)} binary part(s) but "
            f"{len(parts) - 1} arrived")
    if specs:
        import numpy as np
        for spec, raw in zip(specs, parts[1:]):
            dt = np.dtype(str(spec.get("dtype", "<f8")))
            shape = tuple(int(n) for n in spec.get("shape") or ())
            buf = memoryview(raw)
            if buf.nbytes != dt.itemsize * int(np.prod(shape, dtype=np.int64)):
                raise InstrumentError(
                    f"binary part {spec.get('key')!r}: {buf.nbytes} bytes, but "
                    f"{dt} x {list(shape)} needs "
                    f"{dt.itemsize * int(np.prod(shape, dtype=np.int64))}")
            # copy: the array must not depend on the ZeroMQ message buffer
            reply[str(spec.get("key", "value"))] = (
                np.frombuffer(buf, dtype=dt).reshape(shape).copy())
    return reply


def _brief(st: dict, keys: int = 6) -> str:
    """A short one-line status digest, for timeout messages."""
    items = list(st.items())[:keys]
    return "{" + ", ".join(f"{k}={v!r}" for k, v in items) + "}"


# --------------------------- settle policies --------------------------------
#
# "The command was accepted" and "the hardware got there" are different events,
# and the gap between them is where wrong data comes from. A settle policy is a
# factory: give it the target value, get back a predicate over a status dict.
#
# A `key` is either a top-level status field name, or a PATH (a list of keys
# and indices) for per-axis / per-channel values that a service publishes as
# lists: ["moving", 0] is axis X of a stage, ["tc_set_s", 1] channel 2 of a lock-in.

def _lookup(st: dict, key):
    """Resolve a status key or key path; None if any step is missing."""
    if not isinstance(key, (list, tuple)):
        return st.get(key)
    cur = st
    for k in key:
        if isinstance(k, int) and isinstance(cur, (list, tuple)):
            if not -len(cur) <= k < len(cur):
                return None
            cur = cur[k]
        elif isinstance(cur, dict) and k in cur:
            cur = cur[k]
        else:
            return None
    return cur


def _scalar(value, key):
    """Refuse a list or dict where a policy needs ONE value, loudly.

    The trap this closes: a per-axis flag published as a list is truthy even
    when every entry is False -- bool([False, False, False]) is True -- so a
    `moving` policy without an index never settles and a scan times out with
    no hint why. Better to say exactly that.
    """
    if isinstance(value, (list, tuple, dict)):
        raise TypeError(
            f"settle key {key!r} is a {type(value).__name__} in the status, "
            f"not a single value; the manifest must name an `index` for it")
    return value

def _matches(got, target, tol) -> bool:
    """Has the service adopted `target`? Numbers within `tol`; an enum
    option or text EXACTLY (2026-10-12: enum knobs are scannable) -- a
    float() of "AC" would crash the wait instead of answering it."""
    from .registry import same_value
    try:
        return same_value(got, target, float(tol))
    except (TypeError, ValueError):
        return False


def adopt_then_flag(setpoint_key: str, flag_key: str, invert: bool = False,
                    tol: float = 1e-6):
    """Settle predicate: adopt our setpoint FIRST, then trust the done-flag.

    The trap this avoids: commands are fire-and-forget, so for the first few
    polls after a set, the service is still describing the PREVIOUS point. If
    that point had settled, its done-flag is still True. Watching the flag alone
    therefore returns immediately, at the old value, and the scan records a
    whole grid measured one step behind. It looks like clean data.

    So the predicate requires two things in order: the service has ADOPTED our
    target (`status[setpoint_key]` matches), and only then is `status[flag_key]`
    believed.

    `invert=True` for services whose flag means "busy" rather than "done" (a
    stage's `moving`), which is how the set-and-forget half of the suite reports.

    Both keys may be PATHS (["target_um", 0], ["moving", 0]) for a multi-axis
    service that publishes per-axis lists -- the TARGET ECHO rule of the motion
    modules (docs/DEVELOPER_NOTES.md gotcha #40). `tol` is the manifest's `tol`:
    a module that stores the target it actually commanded (a stepper rounding
    um to whole steps) declares how far that may be from the requested value.
    """
    def make(target: float):
        def settled(st: dict) -> bool:
            sp = _scalar(_lookup(st, setpoint_key), setpoint_key)
            if sp is None or not _matches(sp, target, tol):
                return False              # not adopted yet -> status is stale
            flag = bool(_scalar(_lookup(st, flag_key), flag_key))
            return (not flag) if invert else flag
        return settled
    return make


def newer_then_flag(id_key, flag_key, invert: bool = False):
    """Acquire predicate: OUR acquisition -- or a LATER one -- has finished.

    For an `acquire` block whose trigger returns an acquisition number
    (`target_key`, normally `acq_id`). adopt_then_flag on that number waits for
    exactly ours, and that hangs a scan when someone else triggers the same
    instrument meanwhile: found on the rig 2026-12-04 -- an operator pressed
    Acquire on the gaussmeter's panel during a field loop; the GM08 (like the
    lock-ins and the camera) REPLACES a running acquisition with the new one,
    so ours never finished and the scan stopped after the timeout ("waited
    32 s for acquisition 'gm08.sample'").

    A LATER number was started after our trigger, so after this point's
    setpoints: its result belongs to this point just as much as ours would
    have (it is, if anything, fresher). So: settled when the status number is
    >= ours AND the instrument is not acquiring any more. The stale-frame trap
    adopt_then_flag closes stays closed: the frame from BEFORE the trigger
    carries an OLDER number, which is refused exactly as before.

    A number that is not a number (an enum, text) falls back to the exact
    match. A service restarted mid-scan counts from 0 again and is never
    "newer": the wait times out as it always did.
    """
    def make(target):
        def settled(st: dict) -> bool:
            got = _scalar(_lookup(st, id_key), id_key)
            if got is None:
                return False
            try:
                newer = float(got) >= float(target)
            except (TypeError, ValueError):
                newer = _matches(got, target, 1e-6)
            if not newer:
                return False              # an older frame: not ours yet
            flag = bool(_scalar(_lookup(st, flag_key), flag_key))
            return (not flag) if invert else flag
        return settled
    return make


def echoes(status_key: str, tol: float = 1e-6):
    """Settle predicate: wait until the service echoes our value back.

    This is the right policy for the set-and-forget half of the suite (an RF
    generator, a piezo voltage). Those instruments have no "settled" flag,
    because there is nothing to converge -- but their status does report the
    value they are currently holding. Waiting for that echo confirms the command
    was not just accepted but applied, which is strictly better than sleeping
    and hoping.
    """
    def make(target: float):
        def settled(st: dict) -> bool:
            v = _scalar(_lookup(st, status_key), status_key)
            return v is not None and _matches(v, target, tol)
        return settled
    return make


def flag_only(flag_key: str, invert: bool = False):
    """Settle predicate for knobs whose setpoint is not echoed in status.

    Weaker than `adopt_then_flag`: it cannot distinguish a stale status from a
    fresh one, so use it only where the service offers no setpoint to check.
    """
    def make(target: float):
        def settled(st: dict) -> bool:
            flag = bool(_scalar(_lookup(st, flag_key), flag_key))
            return (not flag) if invert else flag
        return settled
    return make


def immediate():
    """Settle predicate for genuinely set-and-forget knobs (e.g. RF power).

    Some instruments really do arrive as fast as they can be commanded. Saying
    so explicitly beats a sleep, and keeps the declaration honest about which
    knobs have never been verified to settle.
    """
    def make(target: float):
        return lambda st: True
    return make
