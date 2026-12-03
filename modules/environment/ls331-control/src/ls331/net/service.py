"""The service: wrap the Ls331Controller brain and expose it over ZeroMQ.

One process owns the Lake Shore 331's VISA session (or the simulator) and the
brain. It runs
two extra threads, like every service in the suite:
  * publisher  -- owns the PUB socket; sends a status frame at `status_hz` and
                  forwards brain events as they happen (one socket, because a
                  ZeroMQ socket must be used from a single thread).
  * commander  -- owns the REP socket; receives a JSON command, dispatches it to
                  the brain, and replies.

Bind to tcp://0.0.0.0:<port> and the same code serves a client on localhost or
across the lab network -- only the address the client dials changes.
"""

from __future__ import annotations

import json
import queue
import threading
import time

import zmq

from .. import secure
from ..control import ControlLease, config_refusal
from ..controller import Ls331Controller
from .describe import build_manifest
from .protocol import (DEFAULT_CMD_PORT, DEFAULT_PUB_PORT, TOPIC_STATUS,
                       TOPIC_EVENT, status_to_dict, config_to_dict,
                       apply_config_dict)


class PortInUse(RuntimeError):
    """A command or status port is already taken (a second copy of this
    service, or an orphan still holding it -- gotcha #7). Raised by start()
    BEFORE the instrument is opened, so there is nothing to close; the
    run_service script turns it into one line on stderr and exit code 2."""


class Ls331Service:
    def __init__(self, ctrl: Ls331Controller,
                 host: str = "0.0.0.0",
                 cmd_port: int = DEFAULT_CMD_PORT,
                 pub_port: int = DEFAULT_PUB_PORT,
                 status_hz: float = 5.0):
        self.ctrl = ctrl
        self._rev = 0
        self._rev_at = 0.0
        self.cmd_addr = f"tcp://{host}:{cmd_port}"
        self.pub_addr = f"tcp://{host}:{pub_port}"
        self.status_dt = 1.0 / status_hz
        self._stop = threading.Event()
        # set by shutdown{keep_outputs: true}: a RESTART (code update) that must
        # not change what the instrument outputs; the next start adopts it
        self._keep_outputs = False
        self._events: "queue.Queue[dict]" = queue.Queue()
        self._ctx = zmq.Context.instance()
        self._guard = None                   # secure.Guard while secured
        # One controller, many viewers (control.py, docs/DEVELOPER_NOTES.md
        # section 4 "Control"): the gate every command passes.
        #   SAFETY = verbs a VIEWER may always send. For a temperature
        #   controller the "make it safe" actions are switching the heater
        #   off (`heater_off`: range off and loop 2 off) and ending a ramp
        #   where it is (`ramp_stop`): a viewer who sees the sample run away
        #   must be able to stop it. `set_heater_range` is NOT in the list
        #   even though it can switch off -- it can switch ON too.
        #   READ = `stream_read` only reads the poll thread's record.
        self.control = ControlLease(
            safety={"heater_off", "ramp_stop"},
            read={"stream_read"},
            on_event=lambda level, msg: self._events.put({"level": level, "msg": msg}))

    # -------------------------------------------------------------- lifecycle

    def start(self) -> None:
        # Bind BOTH sockets here, in the caller's thread, and BEFORE the
        # instrument is opened (gotcha #39). They used to be bound inside the
        # two daemon threads: a port already in use then killed only that
        # thread, with a traceback nobody reads, while the process lived on --
        # deaf, but holding the instrument and its hwlock claim. Now a taken
        # port raises PortInUse out of start(), before anything was opened or
        # claimed. (Handing a socket to the thread that will use it is allowed
        # in ZeroMQ; Thread.start() is the memory barrier it asks for.)
        self._pub_sock = self._ctx.socket(zmq.PUB)
        self._rep_sock = self._ctx.socket(zmq.REP)
        # Encryption and who-is-who (secure.py, README "Encryption and
        # keys"): when the lab's policy secures ls331, both sockets become
        # CurveZMQ servers -- only PCs in the keyring can connect, and every
        # request is checked against the key that sent it. Must happen before
        # bind. With security off (the default) nothing changes.
        try:
            self._guard = secure.secure_server(
                self._ctx, [self._rep_sock, self._pub_sock], "ls331",
                on_event=lambda level, msg: self._events.put({"level": level, "msg": msg}))
        except secure.SecurityError:
            self._pub_sock.close(0)
            self._rep_sock.close(0)
            raise
        try:
            self._pub_sock.bind(self.pub_addr)
            self._rep_sock.bind(self.cmd_addr)
        except zmq.ZMQError as exc:
            self._pub_sock.close(0)
            self._rep_sock.close(0)
            secure.release_server(self._guard)
            raise PortInUse(
                f"cannot listen on {self.cmd_addr} / {self.pub_addr} ({exc}); "
                f"is another service already using these ports?") from exc
        # route brain events into the publisher queue
        self.ctrl._on_event = self._event
        try:
            self.ctrl.start()
        except BaseException:
            # the instrument did not start (busy, unplugged, ...):
            # give the ports back before the exception leaves
            self._pub_sock.close(0)
            self._rep_sock.close(0)
            secure.release_server(self._guard)
            raise
        self._pub_t = threading.Thread(target=self._publisher, name="svc-pub", daemon=True)
        self._cmd_t = threading.Thread(target=self._commander, name="svc-cmd", daemon=True)
        self._pub_t.start()
        self._cmd_t.start()

    def _event(self, level: str, msg: str) -> None:
        """An event from the instrument: published to every subscriber, and a
        warning or error ALSO printed, so it lands in the launcher's log pane
        and its daily log file -- a warning raised while the service starts
        reaches no GUI (none has subscribed yet). Blue Box, 2026-11-11. ASCII
        only (gotcha #14: the launcher reads stdout through a cp1252 pipe)."""
        self._events.put({"level": level, "msg": msg})
        if level in ("warn", "error"):
            text = str(msg).encode("ascii", "replace").decode("ascii")
            print(f"ls331 {level.upper()}: {text}", flush=True)

    def serve_forever(self) -> None:
        self.start()
        print(f"ls331 service up  -  commands {self.cmd_addr}  -  status {self.pub_addr}")
        try:
            while not self._stop.is_set():
                time.sleep(0.2)
        except KeyboardInterrupt:
            print("\nstopping ...")
        finally:
            self.stop()

    def stop(self) -> None:
        self._stop.set()
        time.sleep(self.status_dt + 0.1)
        secure.release_server(self._guard)
        self._guard = None
        if self._keep_outputs:
            print("shutdown: outputs left as they are (restart)")
        self.ctrl.shutdown(keep_outputs=self._keep_outputs)

    # ---------------------------------------------------------------- threads

    def status_payload(self) -> dict:
        """The status dict, built in ONE place.

        The publisher and the `status` command reply must not drift: a client
        falls back to the REQ path whenever no PUB frame has arrived yet (ZeroMQ
        SUB is a slow joiner), so a field present in only one of them is a field
        that vanishes intermittently.
        """
        st = status_to_dict(self.ctrl.status())
        st["describe_rev"] = self.describe_rev()
        # who holds control, who is watching (every control bar reads this)
        st["control"] = self.control.status()
        return st

    def describe_rev(self, max_age_s: float = 1.0) -> int:
        """Current manifest revision, recomputed at most once per `max_age_s`.

        Every status frame carries it so a client can tell, for the cost of one
        integer compare, whether its cached manifest went stale.
        """
        now = time.monotonic()
        if now - self._rev_at >= max_age_s:
            self._rev = build_manifest(self.ctrl)["revision"]
            self._rev_at = now
        return self._rev

    def _publisher(self) -> None:
        pub = self._pub_sock                 # bound in start()
        last = 0.0
        while not self._stop.is_set():
            # forward any pending events immediately
            try:
                while True:
                    ev = self._events.get_nowait()
                    pub.send_multipart([TOPIC_EVENT, _json(ev)])
            except queue.Empty:
                pass
            now = time.monotonic()
            if now - last >= self.status_dt:
                pub.send_multipart([TOPIC_STATUS, _json(self.status_payload())])
                last = now
            time.sleep(0.01)
        pub.close(0)

    def _commander(self) -> None:
        rep = self._rep_sock                 # bound in start()
        poller = zmq.Poller()
        poller.register(rep, zmq.POLLIN)
        while not self._stop.is_set():
            if poller.poll(200):
                try:
                    # the raw frame, not recv_json(): its metadata carries
                    # the key that sent it (secure.user_id)
                    frame = rep.recv(copy=False)
                    msg = json.loads(frame.bytes.decode("utf-8"))
                    # security first: does the identity match the key that
                    # sent it? (None = yes, or security is off)
                    refused = None
                    if self._guard is not None and isinstance(msg, dict):
                        refused = self._guard.check(msg, secure.user_id(frame))
                    rep.send_json(refused or self._dispatch(msg))
                except Exception as exc:                       # never let the loop die
                    try:
                        rep.send_json({"ok": False, "error": str(exc)})
                    except zmq.ZMQError:
                        pass
        # linger, not 0: after `shutdown` the reply may still be queued, and
        # close(0) would drop it -- the launcher would then kill us anyway.
        rep.close(linger=500)

    # -------------------------------------------------------------- dispatch

    def _dispatch(self, msg: dict) -> dict:
        # Who may change what (control.py): the gate answers the control verbs
        # itself and refuses a change from a viewer; anything else goes on.
        gate = self.control.handle(msg)
        if gate is not None:
            return gate
        cmd = msg.get("cmd")
        c = self.ctrl
        try:
            if cmd == "set_setpoint":
                c.set_setpoint(_loop(msg), float(msg["setpoint_K"]))
            elif cmd == "ramp_setpoint":
                # the fly-scan SWEEP; the reply's ramp_id is what status
                # ramp_id_<loop> shows while and after this sweep runs
                return {"ok": True, "ramp_id": c.ramp_setpoint(
                    _loop(msg), float(msg["setpoint_K"]), float(msg["rate_K_per_s"]))}
            elif cmd == "ramp_stop":
                loop = msg.get("loop")
                return {"ok": True, "stopped": c.ramp_stop(None if loop is None else int(loop))}
            elif cmd == "stream_start":
                return {"ok": True, "stream_id": c.stream_start()}
            elif cmd == "stream_read":
                return {"ok": True, "stream": c.stream_read()}
            elif cmd == "stream_stop":
                return {"ok": True, "stream": c.stream_stop()}
            elif cmd == "set_ramp":
                rate = msg.get("rate_K_per_min")
                c.set_ramp(_loop(msg), _bool(msg["on"]), None if rate is None else float(rate))
            elif cmd == "set_ramp_rate":
                c.set_ramp_rate(_loop(msg), float(msg["rate_K_per_min"]))
            elif cmd == "set_heater_range":
                c.set_heater_range(msg["range"])
            elif cmd == "set_loop2_output":
                c.set_loop2_output(_bool(msg["on"]))
            elif cmd == "heater_off":
                # the SAFETY verb: both outputs off; a viewer may send it
                c.heater_off()
            elif cmd == "set_mode":
                c.set_mode(_loop(msg), msg["mode"])
            elif cmd == "set_pid":
                c.set_pid(_loop(msg), float(msg["p"]), float(msg["i"]), float(msg["d"]))
            elif cmd in ("set_p", "set_i", "set_d"):
                getattr(c, cmd)(_loop(msg), float(msg["value"]))
            elif cmd == "set_manual_output":
                c.set_manual_output(_loop(msg), float(msg["percent"]))
            elif cmd == "set_control_input":
                c.set_control_input(_loop(msg), str(msg["input"]))
            # ---- the zone table (control mode "zone"; README "Zones") ----
            # get_zones = the brain's copy (no hardware); read_zones = ask the
            # 331 again (10 queries). Both read-only by their get_/read_ names,
            # so a VIEWER may look (control.py READ_PREFIXES); writing is a
            # change like any setter and needs control.
            elif cmd == "get_zones":
                return {"ok": True, **c.get_zones(_loop(msg))}
            elif cmd == "read_zones":
                return {"ok": True, **c.read_zones(_loop(msg))}
            elif cmd == "set_zone":
                return {"ok": True, **c.set_zone(
                    _loop(msg), msg["zone"], msg["top_K"], msg["p"], msg["i"], msg["d"],
                    msg.get("mout_pct", 0.0), msg.get("range"))}
            elif cmd == "set_zones":
                return {"ok": True, **c.set_zones(_loop(msg), msg["zones"])}
            elif cmd == "status":
                return {"ok": True, "status": self.status_payload()}
            elif cmd == "describe":
                return {"ok": True, "describe": build_manifest(self.ctrl)}
            elif cmd == "info":
                return {"ok": True, "info": self._info()}
            elif cmd == "get_config":
                return {"ok": True, "config": config_to_dict(self.ctrl.cfg)}
            elif cmd == "set_config":
                # limits / hardware / file settings only from this PC
                # (control.config_refusal; security review 2026-11-26)
                refused = config_refusal(msg, config_to_dict(self.ctrl.cfg))
                if refused is not None:
                    return refused
                apply_config_dict(self.ctrl.cfg, msg["config"])
                self.ctrl.apply_config()
            elif cmd == "shutdown":
                # A CLEAN stop, asked for by the launcher before it would kill us: a
                # hard kill gives the brain no chance to close its hardware (it wedged
                # the PM16 until replugged, docs/DEVELOPER_NOTES.md gotcha #25). Setting _stop
                # ends serve_forever, whose finally: stop() shuts the brain down.
                # keep_outputs=true: a restart for a code update -- close and
                # release everything, but leave the outputs as they are.
                self._keep_outputs = _as_bool(msg.get("keep_outputs", False))
                self._stop.set()
                return {"ok": True, "stopping": True,
                        "kept_outputs": self._keep_outputs}
            else:
                return {"ok": False, "error": f"unknown command: {cmd!r}"}
            return {"ok": True}
        except (KeyError, ValueError, TypeError) as exc:
            return {"ok": False, "error": f"bad {cmd} request: {exc}"}
        except RuntimeError as exc:           # e.g. not connected, or a refused enable
            return {"ok": False, "error": str(exc)}

    def _info(self) -> dict:
        lo, hi = self.ctrl.setpoint_limits()
        rlo, rhi = self.ctrl.ramp_rate_limits()
        st = self.ctrl.status()
        return {
            "idn": st.idn,
            "simulated": st.simulated,
            "setpoint_min_K": lo,
            "setpoint_max_K": hi,
            "ramp_rate_min_K_per_min": rlo,
            "ramp_rate_max_K_per_min": rhi,
            "max_heater_range": self.ctrl.cfg.limits.max_heater_range,
            "heater_off_on_shutdown": bool(self.ctrl.cfg.hardware.heater_off_on_shutdown),
        }


def _loop(msg: dict) -> int:
    """The loop a command is for: 1 when not given (the main heater loop)."""
    return int(msg.get("loop", 1))


def _bool(v) -> bool:
    """A bool from JSON, tolerating "false"/"0" from hand-typed consoles
    (bool("false") would be True)."""
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return bool(v)


def _json(d: dict) -> bytes:
    return json.dumps(d).encode("utf-8")


def _as_bool(v) -> bool:
    """JSON true/false, but also "false"/0 from a hand-typed console command --
    bool("false") is True (the INI gotcha again, docs/DEVELOPER_NOTES.md #3)."""
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return bool(v)
