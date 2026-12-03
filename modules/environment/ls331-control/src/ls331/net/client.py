"""The client: talk to a Ls331Service, present a controller-compatible facade.

A GUI, a script, or a coordinator can hold a Ls331Client exactly where it would
hold a Ls331Controller: same method names (set_setpoint, set_heater_range,
set_pid, ...), same status() shape, same get_config()/apply_config(), same
`_on_event` hook. So the caller does not care whether the brain is in-process
or in the service -- only the address changes.

A background thread owns the SUB socket and keeps the latest status; commands go
out on a REQ socket guarded by a lock (REQ is strict request/reply, one at a time).
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import fields

import zmq

from ..config import Config
from ..controller import Status
from .. import secure
from ..control import ControlClient
from .protocol import (DEFAULT_CMD_PORT, DEFAULT_PUB_PORT, TOPIC_STATUS,
                       TOPIC_EVENT, config_to_dict, apply_config_dict)

_NAN = float("nan")


class RemoteStatus:
    """Same attributes a caller reads off the controller's Status. Built from
    the Status dataclass's own field list, so the two can never drift apart:
    a float that arrives as null ("no reading") becomes NaN, a missing key
    (an older service) its dataclass default."""

    def __init__(self, d: dict):
        for f in fields(Status):
            default = f.default
            v = d.get(f.name, default)
            if v is None:
                v = _NAN if isinstance(default, float) else default
            setattr(self, f.name, v)
        # None from a service that predates `describe`.
        self.describe_rev = d.get("describe_rev")


class Ls331Client(ControlClient):
    """``kind`` / ``name``: who this client is to the service (control.py) --
    "gui" for a window, "script" (default) for a script or console, "machine"
    only for a program that must not be locked out (scan-core). While a GUI on
    another PC holds control, a script must ``take_control()`` before it may
    change anything; a refused command raises ``ControlRefused``."""

    def __init__(self, host: str = "localhost",
                 cmd_port: int = DEFAULT_CMD_PORT,
                 pub_port: int = DEFAULT_PUB_PORT,
                 timeout_ms: int = 3000,
                 kind: str = "script",
                 name: str = "ls331 client"):
        self._control_setup(kind, name)
        self._ctx = zmq.Context.instance()
        self._timeout_ms = timeout_ms
        # the host is kept: the encryption keys are looked up per host
        # (secure.py), and a socket rebuilt after a timeout needs it again
        self._host = host
        self._endpoint = f"tcp://{host}:{cmd_port}"
        self._pub_endpoint = f"tcp://{host}:{pub_port}"
        self._req = self._new_req()
        self._sub, self._sub_gen = self._new_sub()

        self._latest: dict = {}
        self._lock = threading.Lock()
        self._req_lock = threading.Lock()
        self._stop = threading.Event()
        self.cfg = Config()          # kept in sync with the service via get/set_config
        self._on_event = lambda level, msg: None

        self._sub_t = threading.Thread(target=self._listen, name="cli-sub", daemon=True)
        self._sub_t.start()

    # ---- controller-compatible surface -------------------------------------

    def start(self) -> dict:
        """Fetch static info and pull the service's config into self.cfg."""
        info = self.info()
        self.start_heartbeat()   # "still here": counted as a viewer / keeps control
        self.get_config()
        return info

    def get_config(self) -> Config:
        """Pull the service's live config into self.cfg (in place) and return it."""
        r = self._cmd({"cmd": "get_config"})
        if r.get("ok") and "config" in r:
            apply_config_dict(self.cfg, r["config"])
        return self.cfg

    def apply_config(self) -> None:
        """Push self.cfg to the service (it re-checks it; nothing is commanded)."""
        self._cmd({"cmd": "set_config", "config": config_to_dict(self.cfg)})

    def describe(self) -> dict:
        """The service's parameter manifest (see `net/describe.py`)."""
        r = self._cmd({"cmd": "describe"})
        return r.get("describe", {}) if r.get("ok") else {}

    def status(self) -> RemoteStatus:
        with self._lock:
            d = dict(self._latest)
        if not d:                       # no PUB frame yet -> ask directly
            r = self._cmd({"cmd": "status"})
            d = r.get("status", {})
        return RemoteStatus(d)

    def setpoint_limits(self) -> tuple[float, float]:
        lim = self.cfg.limits
        lo = float(lim.setpoint_min_K)
        return lo, max(lo, float(lim.setpoint_max_K))

    def ramp_rate_limits(self) -> tuple[float, float]:
        """(min, max) ramp rate in K/min, from the service's config as last fetched."""
        lim = self.cfg.limits
        lo = max(0.1, float(lim.ramp_rate_min_K_per_min))
        return lo, max(lo, min(100.0, float(lim.ramp_rate_max_K_per_min)))

    def set_setpoint(self, loop: int, setpoint_K: float):
        return self._checked({"cmd": "set_setpoint", "loop": int(loop),
                              "setpoint_K": float(setpoint_K)})

    def ramp_setpoint(self, loop: int, setpoint_K: float, rate_K_per_s: float):
        """Sweep a setpoint with the 331's own ramp; returns the sweep's number."""
        return self._checked({"cmd": "ramp_setpoint", "loop": int(loop),
                              "setpoint_K": float(setpoint_K),
                              "rate_K_per_s": float(rate_K_per_s)}).get("ramp_id")

    def ramp_stop(self, loop: int | None = None):
        """End a ramp where the temperature is (a safety verb: allowed also while viewing)."""
        d = {"cmd": "ramp_stop"}
        if loop is not None:
            d["loop"] = int(loop)
        return self._checked(d).get("stopped")

    def set_ramp(self, loop: int, on: bool, rate_K_per_min: float | None = None):
        d = {"cmd": "set_ramp", "loop": int(loop), "on": bool(on)}
        if rate_K_per_min is not None:
            d["rate_K_per_min"] = float(rate_K_per_min)
        return self._checked(d)

    def set_ramp_rate(self, loop: int, rate_K_per_min: float):
        return self._checked({"cmd": "set_ramp_rate", "loop": int(loop),
                              "rate_K_per_min": float(rate_K_per_min)})

    def set_heater_range(self, rng):
        return self._checked({"cmd": "set_heater_range", "range": rng})

    def set_loop2_output(self, on: bool):
        return self._checked({"cmd": "set_loop2_output", "on": bool(on)})

    def heater_off(self):
        """Both outputs off -- the safety verb, allowed also while viewing."""
        return self._checked({"cmd": "heater_off"})

    def set_mode(self, loop: int, mode):
        return self._checked({"cmd": "set_mode", "loop": int(loop), "mode": mode})

    def set_pid(self, loop: int, p: float, i: float, d: float):
        return self._checked({"cmd": "set_pid", "loop": int(loop), "p": float(p),
                              "i": float(i), "d": float(d)})

    def set_manual_output(self, loop: int, percent: float):
        return self._checked({"cmd": "set_manual_output", "loop": int(loop),
                              "percent": float(percent)})

    def set_control_input(self, loop: int, inp: str):
        return self._checked({"cmd": "set_control_input", "loop": int(loop),
                              "input": str(inp)})

    # ---- the zone table: same names and return shape as the brain's, so the
    # Zones dialog works on either. A refusal RAISES here (unlike the setters
    # above, which return the reply): the dialog must know the write failed.

    def get_zones(self, loop: int = 1) -> dict:
        """The service's copy of `loop`'s zone table (no hardware access)."""
        return self._zone_cmd({"cmd": "get_zones", "loop": int(loop)})

    def read_zones(self, loop: int = 1) -> dict:
        """Ask the 331 for `loop`'s zone table again and return it."""
        return self._zone_cmd({"cmd": "read_zones", "loop": int(loop)})

    def set_zone(self, loop: int, zone: int, top_K: float, p: float, i: float, d: float,
                 mout_pct: float = 0.0, range=None) -> dict:
        return self._zone_cmd({"cmd": "set_zone", "loop": int(loop), "zone": int(zone),
                               "top_K": float(top_K), "p": float(p), "i": float(i),
                               "d": float(d), "mout_pct": float(mout_pct), "range": range})

    def set_zones(self, loop: int, zones) -> dict:
        return self._zone_cmd({"cmd": "set_zones", "loop": int(loop), "zones": list(zones)})

    def _zone_cmd(self, d: dict) -> dict:
        r = self._cmd(d)
        if not r.get("ok"):
            raise RuntimeError(r.get("error", f"{d['cmd']} failed"))
        r = dict(r)
        r.pop("ok", None)
        return r

    def stream_start(self):
        return self._checked({"cmd": "stream_start"}).get("stream_id")

    def stream_stop(self):
        return self._checked({"cmd": "stream_stop"}).get("stream")

    def shutdown(self):
        """Close the client. Does NOT stop the remote service."""
        self.stop_heartbeat()
        self._stop.set()
        time.sleep(0.25)
        self._req.close(0)
        self._sub.close(0)

    # ---- internals -------------------------------------------------------------

    def info(self) -> dict:
        return self._cmd({"cmd": "info"}).get("info", {})

    def _checked(self, d: dict) -> dict:
        """Send a command; a refusal becomes an event, so a GUI shows it."""
        r = self._cmd(d)
        if not r.get("ok"):
            self._on_event("error", r.get("error", "command failed"))
        return r

    def _cmd(self, d: dict) -> dict:
        self._with_identity(d)           # say who we are (control.py)
        with self._req_lock:
            for attempt in (1, 2):
                try:
                    self._req.send_json(d)
                    reply = self._req.recv_json()
                    break
                except zmq.Again:
                    # timed out; a REQ socket is now stuck mid-exchange -> rebuild it
                    self._req.close(0)
                    # The service may speak the other mode than the policy now
                    # says (it was started before the policy changed): the new
                    # socket tries that mode, once. Safe to resend: a request
                    # in the wrong mode never reaches the service.
                    flipped = secure.no_answer(self._host, "ls331")
                    self._req = self._new_req()
                    if not (flipped and attempt == 1):
                        return {"ok": False, "error": "service did not respond (timeout)"}
        # Refused because another PC holds control: RAISE (ControlRefused),
        # never a quiet {"ok": false} -- a script must not believe the 331
        # did what it asked. Other failures keep their old error-dict shape.
        if not reply.get("ok", False):
            self._raise_refusal(reply)
        return reply

    def _rpc(self, **req) -> dict:
        """The name control.py's ControlClient calls (heartbeat, take_control)."""
        return self._cmd(req)

    def _new_req(self):
        s = self._ctx.socket(zmq.REQ)
        s.setsockopt(zmq.RCVTIMEO, self._timeout_ms)
        # a send that cannot be delivered (no connection: a CurveZMQ handshake
        # refused in the wrong mode) must time out too, not wait forever
        s.setsockopt(zmq.SNDTIMEO, self._timeout_ms)
        s.setsockopt(zmq.LINGER, 0)
        # encrypted, and the service's key checked, when the lab's policy
        # secures ls331 (secure.py); plain otherwise
        secure.secure_client(s, self._host, "ls331")
        s.connect(self._endpoint)
        return s

    def _new_sub(self):
        """The status/event subscriber, in the mode the policy says now; also
        returns the flip generation it was made in (see _listen)."""
        s = self._ctx.socket(zmq.SUB)
        secure.secure_client(s, self._host, "ls331")      # telemetry too
        s.connect(self._pub_endpoint)
        s.setsockopt(zmq.SUBSCRIBE, b"")
        return s, secure.flip_generation()

    def _listen(self):
        poller = zmq.Poller()
        poller.register(self._sub, zmq.POLLIN)
        while not self._stop.is_set():
            if self._sub_gen != secure.flip_generation():
                # a request found the service in the other mode
                # (secure.no_answer): telemetry follows
                poller.unregister(self._sub)
                self._sub.close(0)
                self._sub, self._sub_gen = self._new_sub()
                poller.register(self._sub, zmq.POLLIN)
            if poller.poll(200):
                topic, payload = self._sub.recv_multipart()
                d = json.loads(payload)
                if topic == TOPIC_STATUS:
                    with self._lock:
                        self._latest = d
                    self._control_from_status(d)
                elif topic == TOPIC_EVENT:
                    self._on_event(d.get("level", "info"), d.get("msg", ""))
