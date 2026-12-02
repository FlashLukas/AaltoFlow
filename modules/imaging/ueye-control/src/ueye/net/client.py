"""The client: talk to a UeyeService, present a Camera-compatible facade.

A GUI or script can hold a UeyeClient exactly where it would hold a Camera:
same method names, same status() attributes, same get_config()/apply_config()
and `_on_event` hook. Only the address changes.

It adds `snapshot_blocking()` for scripts: trigger, wait for THIS snapshot,
return its frame as a numpy array.
"""

from __future__ import annotations

import json
import threading
import time

import numpy as np
import zmq

from ..config import Config
from ..control import ControlClient
from .. import secure
from .protocol import (DEFAULT_CMD_PORT, DEFAULT_PUB_PORT, TOPIC_STATUS,
                       TOPIC_EVENT, config_to_dict, apply_config_dict)
from .. import imaging

_NAN = float("nan")


class RemoteStatus:
    """Same attributes a caller reads off the Camera's Status. JSON null (no
    value) comes back as NaN, so arithmetic and formatting just work."""

    _DEFAULTS = {"connected": False, "simulated": True, "hw_error": "", "model": "",
                 "serial": "", "sensor": "", "width": 0, "height": 0, "color": False,
                 "gain_set": 0, "gain": 0, "settings_pending": False, "image_binning": 4,
                 "live": False, "grabbing": False, "frames_received": 0,
                 "saturated": False, "acq_id": 0, "acquiring": False}

    def __init__(self, d: dict):
        for k, default in self._DEFAULTS.items():
            v = d.get(k, default)
            setattr(self, k, default if v is None else v)
        for k, v in d.items():
            if k not in self._DEFAULTS and k != "sample":
                setattr(self, k, _NAN if v is None else v)
        self.sample = {k: (_NAN if v is None else v) for k, v in (d.get("sample") or {}).items()}
        self.describe_rev = d.get("describe_rev")

    def __getattr__(self, name):
        # A number the service has not sent yet (first frame) reads as NaN
        # rather than crashing the GUI's first refresh.
        if name.endswith(("_ms", "_fps", "_MHz")) or name in ("mean", "max", "fps_measured"):
            return _NAN
        raise AttributeError(name)


class UeyeClient(ControlClient):
    """``kind`` / ``name``: who this client is to the service (control.py) --
    "gui" for a window, "script" (default) for a script or console, "machine"
    only for a program that must not be locked out (scan-core, another
    module). While a GUI on another PC holds control, a script must
    ``take_control()`` before it may change anything; a refused command
    raises ``ControlRefused``."""

    def __init__(self, host: str = "localhost",
                 cmd_port: int = DEFAULT_CMD_PORT,
                 pub_port: int = DEFAULT_PUB_PORT,
                 timeout_ms: int = 3000,
                 kind: str = "script",
                 name: str = "ueye client"):
        self._control_setup(kind, name)
        self._ctx = zmq.Context.instance()
        self._timeout_ms = timeout_ms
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

    # ---- Camera-compatible surface -----------------------------------------------

    def start(self) -> dict:
        """Fetch static info and pull the service's config into self.cfg."""
        info = self.info()
        self.start_heartbeat()   # "still here": counted as a viewer / keeps control
        self.get_config()
        return info

    def get_config(self) -> Config:
        r = self._cmd({"cmd": "get_config"})
        if r.get("ok") and "config" in r:
            apply_config_dict(self.cfg, r["config"])
        return self.cfg

    def apply_config(self) -> None:
        self._cmd({"cmd": "set_config", "config": config_to_dict(self.cfg)})

    def describe(self) -> dict:
        r = self._cmd({"cmd": "describe"})
        return r.get("describe", {}) if r.get("ok") else {}

    def status(self) -> RemoteStatus:
        return RemoteStatus(self._status_dict())

    def set_exposure(self, ms):        return self._cmd({"cmd": "set_exposure", "exposure_ms": float(ms)})
    def set_gain(self, g):             return self._cmd({"cmd": "set_gain", "gain": int(g)})
    def set_frame_rate(self, fps):     return self._cmd({"cmd": "set_frame_rate", "fps": float(fps)})
    def set_live(self, on):            return self._cmd({"cmd": "set_live", "on": bool(on)})
    def set_image_binning(self, b):    return self._cmd({"cmd": "set_image_binning", "binning": int(b)})
    def abort(self):                   return self._cmd({"cmd": "abort"})

    def set_sim(self, name: str, value: float):
        return self._checked({"cmd": "set_sim", "name": str(name), "value": float(value)})

    def snapshot(self) -> int:
        """Start a snapshot; returns its id."""
        return int(self._checked({"cmd": "snapshot"})["acq_id"])

    def get_frame(self, which: str = "latest", fmt: str = "raw", scale: float = 1.0) -> dict:
        """A frame for a viewer, exactly as Camera.get_frame returns it."""
        r = self._checked({"cmd": "get_frame", "which": which, "format": fmt,
                           "scale": float(scale)})
        r.pop("ok", None)
        return r

    def image_array(self, which: str = "sample", binning: int | None = None) -> np.ndarray:
        """The scan detector's binned intensity image (uint16)."""
        d = {"cmd": "get_image", "which": which}
        if binning:
            d["binning"] = int(binning)
        return imaging.array_from_wire(self._checked(d)["image"])

    def save_frame(self, folder: str = "", name: str = "", which: str = "latest") -> dict:
        r = self._checked({"cmd": "save_frame", "folder": folder, "name": name, "which": which})
        return {"path": r.get("path")}

    def snapshot_blocking(self, timeout_s: float | None = None, poll_s: float = 0.02) -> np.ndarray:
        """Trigger, wait for THIS snapshot, return the full frame (uint8).

        The wait checks the id before the flag: right after the trigger the
        cached status can still be the frame from BEFORE it, saying "not
        acquiring", and trusting that would return the previous picture."""
        n = self.snapshot()
        limit = timeout_s if timeout_s is not None else self.cfg.acquisition.timeout_s
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            st = self._status_dict()
            if st.get("acq_id") == n and not st.get("acquiring", True):
                f = self.get_frame("sample")
                if f.get("acq_id") == n:
                    return imaging.array_from_wire(f["image"])
            time.sleep(poll_s)
        raise TimeoutError(f"snapshot {n} did not finish within {limit:g} s")

    def shutdown(self):
        """Close the client. Does NOT stop the remote service."""
        self.stop_heartbeat()
        self._stop.set()
        time.sleep(0.25)
        self._req.close(0)
        self._sub.close(0)

    # ---- internals ------------------------------------------------------------

    def info(self) -> dict:
        return self._cmd({"cmd": "info"}).get("info", {})

    def _checked(self, d: dict) -> dict:
        r = self._cmd(d)
        if not r.get("ok"):
            raise ValueError(r.get("error", f"{d.get('cmd')} refused"))
        return r

    def _status_dict(self) -> dict:
        with self._lock:
            d = dict(self._latest)
        if not d:                       # no PUB frame yet -> ask directly
            d = self._cmd({"cmd": "status"}).get("status", {})
        return d

    def _new_req(self):
        s = self._ctx.socket(zmq.REQ)
        s.setsockopt(zmq.RCVTIMEO, self._timeout_ms)
        # a send that cannot be delivered (no connection: a CurveZMQ handshake
        # refused in the wrong mode) must time out too, not wait forever
        s.setsockopt(zmq.SNDTIMEO, self._timeout_ms)
        s.setsockopt(zmq.LINGER, 0)
        # encrypted, and the service's key checked, when the lab's policy
        # secures ueye (secure.py); plain otherwise
        secure.secure_client(s, self._host, "ueye")
        s.connect(self._endpoint)
        return s

    def _new_sub(self):
        """The status/event subscriber, in the same mode as the REQ socket.
        Returns it with the secure.flip_generation() it was made under, so
        the listener can tell when it has to be rebuilt."""
        s = self._ctx.socket(zmq.SUB)
        secure.secure_client(s, self._host, "ueye")      # telemetry too
        s.connect(self._pub_endpoint)
        s.setsockopt(zmq.SUBSCRIBE, b"")
        return s, secure.flip_generation()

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
                    flipped = secure.no_answer(self._host, "ueye")
                    self._req = self._new_req()
                    if not (flipped and attempt == 1):
                        return {"ok": False, "error": "service did not respond (timeout)"}
        # Refused because another PC holds control: RAISE (ControlRefused),
        # never a quiet {"ok": false} -- a script must not believe the camera
        # took a setting it refused. Other failures keep their error-dict shape.
        if not reply.get("ok", False):
            self._raise_refusal(reply)
        return reply

    def _rpc(self, **req) -> dict:
        """The name control.py's ControlClient calls (heartbeat, take_control)."""
        return self._cmd(req)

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
