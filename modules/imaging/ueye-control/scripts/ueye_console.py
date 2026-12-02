"""A tiny external console for the uEye camera service (real or simulator).

It speaks the raw wire protocol -- only `pyzmq` and `json`, NO `ueye` imports --
so this one file can be copied to any machine with pyzmq.

    uv run scripts/ueye_console.py                       # interactive, localhost
    uv run scripts/ueye_console.py --connect 192.168.1.42
    uv run scripts/ueye_console.py snap                  # one command, then exit

Commands
    snap                    take a snapshot, wait for it, print mean / max
    save [folder] [name]    save the latest frame as PNG (+ .json)
    abort                   cancel a running snapshot
    exp <ms>                exposure
    gain <0..100>           master gain
    fps <frames/s>          frame rate (bounds the longest exposure)
    live on|off             live view
    bin <b>                 scan image binning
    status                  print one status snapshot
    watch [seconds]         stream mean / max / fps from the status broadcast (default 5 s)
    help                    show this list
    quit / exit             leave

Control (who may change things -- docs/DEVELOPER_NOTES.md, "Control"):
    take                    take control if nobody has it
    take!                   take it over from whoever has it (they become a viewer)
    release                 give it back
    clients                 who holds control, who is connected
  While a GUI on another PC holds control, this console can read and use the
  safety verb (abort) but change nothing until it takes control.
"""

from __future__ import annotations

import argparse
import getpass
import json
import socket
import threading
import time
import uuid

import zmq


def _load_secure():
    """The module's secure.py (encryption, README "Encryption and keys"),
    loaded straight from its file when this console sits in its module folder
    -- so the console still imports no package and runs anywhere. A copy
    taken elsewhere has no secure.py and talks plain; a secured ueye will not
    answer it."""
    import importlib.util
    import sys
    from pathlib import Path
    path = Path(__file__).resolve().parents[1] / "src" / "ueye" / "secure.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("ueye_console_secure", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod          # its dataclasses look themselves up there
    spec.loader.exec_module(mod)
    return mod


_SECURE = _load_secure()


def _secure(sock, host: str) -> None:
    """Make `sock` a CurveZMQ client when the lab's policy secures ueye."""
    if _SECURE is not None:
        _SECURE.secure_client(sock, host, "ueye")

CMD_PORT = 5645
PUB_PORT = 5646
TIMEOUT_MS = 3000

# Who this console is to the service (the same fields as control.py's
# make_identity, written out here because this file imports no package).
IDENTITY = {"id": uuid.uuid4().hex, "kind": "script", "name": "ueye console",
            "host": f"{getpass.getuser()}@{socket.gethostname()}"}
HEARTBEAT_S = 2.0          # control.py: a holder silent for 10 s loses control


def _f(v, fmt=".4f"):
    return "--" if v is None else format(v, fmt)


def _on(word: str) -> bool:
    return word.lower() in ("on", "1", "true", "yes")


class Console:
    def __init__(self, host, cmd_port, pub_port):
        self.host, self.cmd_port, self.pub_port = host, cmd_port, pub_port
        self.ctx = zmq.Context.instance()
        self.req = self._new_req()

    def _new_req(self):
        s = self.ctx.socket(zmq.REQ)
        s.setsockopt(zmq.RCVTIMEO, TIMEOUT_MS)
        s.setsockopt(zmq.SNDTIMEO, TIMEOUT_MS)   # a refused handshake must not block send
        s.setsockopt(zmq.LINGER, 0)
        _secure(s, self.host)
        s.connect(f"tcp://{self.host}:{self.cmd_port}")
        return s

    def cmd(self, **msg) -> dict:
        msg.setdefault("client", IDENTITY)      # say who we are (control)
        for attempt in (1, 2):
            try:
                self.req.send_json(msg)
                return self.req.recv_json()
            except zmq.Again:
                self.req.close(0)
                # ueye may run in the other mode than the policy now says
                # (started before it changed): try that mode once
                # (secure.no_answer; a wrong-mode request never reaches ueye)
                flipped = (attempt == 1 and _SECURE is not None
                           and _SECURE.no_answer(self.host, "ueye"))
                self.req = self._new_req()
                if not flipped:
                    return {"ok": False, "error": "service did not respond (timeout)"}

    def start_heartbeat(self):
        """"Still here" in the background, on its OWN socket (a ZeroMQ socket
        belongs to one thread): while you think, control stays yours."""
        self._hb_stop = threading.Event()

        def beat():
            hb = self._new_req()
            while not self._hb_stop.wait(HEARTBEAT_S):
                try:
                    hb.send_json({"cmd": "heartbeat", "client": IDENTITY})
                    hb.recv_json()
                except zmq.Again:                 # stuck REQ: rebuild it
                    hb.close(0)
                    hb = self._new_req()
            hb.close(0)
        threading.Thread(target=beat, daemon=True).start()

    def run(self, words: list[str]) -> bool:
        """Execute one command line. Returns False to quit."""
        if not words:
            return True
        w, args = words[0].lower(), words[1:]
        num = lambda i=0: float(args[i])          # noqa: E731
        simple = {
            "exp": lambda: self.cmd(cmd="set_exposure", exposure_ms=num()),
            "gain": lambda: self.cmd(cmd="set_gain", gain=int(num())),
            "fps": lambda: self.cmd(cmd="set_frame_rate", fps=num()),
            "live": lambda: self.cmd(cmd="set_live", on=_on(args[0])),
            "bin": lambda: self.cmd(cmd="set_image_binning", binning=int(num())),
            "abort": lambda: self.cmd(cmd="abort"),
            "save": lambda: self.cmd(cmd="save_frame", folder=args[0] if args else "",
                                     name=args[1] if len(args) > 1 else ""),
            "take": lambda: self.cmd(cmd="take_control", force=False),
            "take!": lambda: self.cmd(cmd="take_control", force=True),
            "release": lambda: self.cmd(cmd="release_control"),
            "clients": lambda: json.dumps(self.cmd(cmd="clients"), indent=1),
        }
        try:
            if w in ("quit", "exit"):
                return False
            if w == "help":
                print(__doc__)
            elif w in simple:
                print(simple[w]())
            elif w == "status":
                print(json.dumps(self.cmd(cmd="status").get("status"), indent=1))
            elif w == "snap":
                self.snap()
            elif w == "watch":
                self.watch(float(args[0]) if args else 5.0)
            else:
                print(f"unknown command {w!r}; try help")
        except (IndexError, ValueError):
            print(f"bad arguments for {w!r}; try help")
        return True

    def snap(self):
        r = self.cmd(cmd="snapshot")
        if not r.get("ok"):
            print(r)
            return
        n = r["acq_id"]
        # Wait for THIS id to be finished: the status right after the trigger
        # may still be the frame from before it (gotcha #17).
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            st = self.cmd(cmd="status").get("status") or {}
            if st.get("acq_id") == n and not st.get("acquiring"):
                smp = st.get("sample") or {}
                if smp.get("aborted"):
                    print(f"#{n}: aborted")
                    return
                print(f"#{n}: {_f(smp.get('exposure_ms'), '.3f')} ms, gain {smp.get('gain')}, "
                      f"mean {_f(smp.get('mean'), '.2f')}, max {smp.get('max')}"
                      f"{'  SATURATED' if smp.get('saturated') else ''}")
                return
            time.sleep(0.05)
        print(f"snapshot {n} did not finish")

    def watch(self, seconds: float):
        sub = self.ctx.socket(zmq.SUB)
        sub.setsockopt(zmq.LINGER, 0)
        _secure(sub, self.host)                  # telemetry is encrypted too
        sub.connect(f"tcp://{self.host}:{self.pub_port}")
        sub.setsockopt(zmq.SUBSCRIBE, b"")
        end = time.monotonic() + seconds
        try:
            while time.monotonic() < end:
                if sub.poll(300):
                    topic, payload = sub.recv_multipart()
                    d = json.loads(payload)
                    if topic == b"event":
                        print(f"  [{d.get('level')}] {d.get('msg')}")
                    else:
                        print(f"  mean {_f(d.get('mean'), '7.2f')}  max {d.get('max')}  "
                              f"{_f(d.get('fps_measured'), '.1f')} fps  frames "
                              f"{d.get('frames_received')}"
                              f"{'  SATURATED' if d.get('saturated') else ''}")
        finally:
            sub.close(0)


def main() -> int:
    ap = argparse.ArgumentParser(description="console for the uEye camera service")
    ap.add_argument("--connect", default="localhost", metavar="HOST")
    ap.add_argument("--cmd-port", type=int, default=CMD_PORT)
    ap.add_argument("--pub-port", type=int, default=PUB_PORT)
    ap.add_argument("words", nargs="*", help="one command to run, then exit")
    args = ap.parse_args()
    con = Console(args.connect, args.cmd_port, args.pub_port)
    if args.words:
        con.run(args.words)
        return 0
    con.start_heartbeat()
    print(f"ueye console -> {args.connect}:{args.cmd_port}   (help for commands)")
    while True:
        try:
            line = input("ueye> ")
        except (EOFError, KeyboardInterrupt):
            break
        if not con.run(line.split()):
            break
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
