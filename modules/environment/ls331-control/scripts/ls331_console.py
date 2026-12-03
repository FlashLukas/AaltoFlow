"""A tiny external console to talk to the Lake Shore 331 service.

It speaks the raw wire protocol directly -- only `pyzmq` and `json`, NO `ls331`
imports -- so you can copy this one file to any machine (that has pyzmq) and
drive the controller with it. Meant for poking at the communication by hand.

Start the service first:
    uv run scripts/run_service.py

Then either use it interactively:
    uv run scripts/ls331_console.py                     # connects to localhost
        ls331> range medium
        ls331> setp 1 20
        ls331> wait 1 600
        ls331> status
        ls331> off
        ls331> quit

or fire a single command and exit (handy for scripts):
    uv run scripts/ls331_console.py setp 1 20
    uv run scripts/ls331_console.py status

Commands (<loop> is 1 or 2)
    setp <loop> <K>            new setpoint in kelvin
    sweep <loop> <K> <K/min>   ramp the setpoint there with the 331's own ramp
    stop [<loop>]              end a ramp where the temperature is (safety verb)
    ramp <loop> on|off [K/min] the loop's setpoint ramp
    range off|low|medium|high  loop 1 heater range
    out2 on|off                loop 2 drives the analog output
    off                        BOTH outputs off ('off' is the safety verb
                               heater_off: it works also while a GUI has control)
    input <loop> A|B           which input the loop regulates on (sets units K)
    mode <loop> <mode>         manual_pid | zone | open_loop | autotune_pid | ...
    pid <loop> <P> <I> <D>     the loop's PID gains
    mout <loop> <percent>      manual output
    zones [<loop>]             read the loop's ZONE TABLE from the 331 and print it
                               (default loop 1; used only in mode 'zone')
    zone <loop> <zone> <top K> <P> <I> <D> <mout %> [<range>]
                               write ONE zone (1..10), then read it back; range
                               off|low|medium|high (loop 1 only). A top of 0 =
                               unused, ends the table. Example:
                               zone 1 2 80 50 20 0 0 medium
    status                     print one status snapshot
    wait <loop> [s]            poll until the loop's setpoint is reached (default 3600 s)
    info                       print static info (limits, instrument)
    watch [seconds]            stream the live status broadcast (default 5 s)
    help                       show this list
    quit / exit                leave

Control (who may change things -- docs/DEVELOPER_NOTES.md, "Control"):
    take                       take control if nobody has it
    take!                      take it over from whoever has it (they become a viewer)
    release                    give it back
    clients                    who holds control, who is connected
  While a GUI on another PC holds control, this console can read, 'stop' a
  ramp and switch the heater 'off' but not change anything until it takes control.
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
    taken elsewhere has no secure.py and talks plain; a secured ls331 will not
    answer it."""
    import importlib.util
    import sys
    from pathlib import Path
    path = Path(__file__).resolve().parents[1] / "src" / "ls331" / "secure.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("ls331_console_secure", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod          # its dataclasses look themselves up there
    spec.loader.exec_module(mod)
    return mod


_SECURE = _load_secure()


def _secure(sock, host: str) -> None:
    """Make `sock` a CurveZMQ client when the lab's policy secures ls331."""
    if _SECURE is not None:
        _SECURE.secure_client(sock, host, "ls331")

CMD_PORT = 5643
PUB_PORT = 5644
TIMEOUT_MS = 3000

# Who this console is to the service (the same fields as control.py's
# make_identity, written out here because this file imports no package).
IDENTITY = {"id": uuid.uuid4().hex, "kind": "script", "name": "ls331 console",
            "host": f"{getpass.getuser()}@{socket.gethostname()}"}
HEARTBEAT_S = 2.0          # control.py: a holder silent for 10 s loses control


class Console:
    def __init__(self, host, cmd_port, pub_port):
        self.host = host
        self.cmd_port = cmd_port
        self.pub_port = pub_port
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

    # ---- send one command, get one reply --------------------------------

    def send(self, msg: dict) -> dict:
        msg.setdefault("client", IDENTITY)       # say who we are (control)
        for attempt in (1, 2):
            try:
                self.req.send_json(msg)
                return self.req.recv_json()
            except zmq.Again:
                # timed out -> REQ socket is stuck; rebuild it so the next call works
                self.req.close(0)
                # ls331 may run in the other mode than the policy now says
                # (started before it changed): try that mode once
                # (secure.no_answer; a wrong-mode request never reaches ls331)
                flipped = _SECURE is not None and _SECURE.no_answer(self.host, "ls331")
                self.req = self._new_req()
                if not (flipped and attempt == 1):
                    return {"ok": False, "error": "no reply (is the service running?)"}

    # ---- pretty printers -------------------------------------------------

    @staticmethod
    def _n(v, fmt):
        return "  --  " if v is None else format(v, fmt)

    def show_status(self, s: dict):
        n = self._n
        alarms = []
        if s.get("heater_fault") not in (None, "", "none"):
            alarms.append(f"HEATER FAULT ({s.get('heater_fault')})")
        for k in ("a", "b"):
            if s.get(f"reading_{k}") not in (None, "ok", "unknown"):
                alarms.append(f"input {k.upper()}: {s.get(f'reading_{k}')}")
        print(f"  A={n(s.get('temperature_a_K'), '8.3f')} K  B={n(s.get('temperature_b_K'), '8.3f')} K"
              f"   loop1 set {n(s.get('setpoint_1_K'), '.3f')} on {s.get('input_1')}"
              f" ({'REACHED' if s.get('stable_1') else 'ramping' if s.get('ramping_1') else 'not reached'})"
              f" range {s.get('heater_range')} {n(s.get('heater_1_pct'), '.1f')} %"
              f"   loop2 set {n(s.get('setpoint_2_K'), '.3f')} on {s.get('input_2')}"
              f" out {'ON' if s.get('output_2_on') else 'off'}"
              + ("   " + ", ".join(alarms) if alarms else "")
              + (f"   HW ERROR: {s['hw_error']}" if s.get("hw_error") else ""))

    def show_zones(self, r: dict):
        """A get/read/set_zones reply as a table. The zone the setpoint falls
        in is marked '>'; zones after the first top of 0 are ignored by the 331."""
        loop, used, active = r.get("loop"), r.get("used", 0), r.get("active_zone", 0)
        sp = r.get("setpoint_K")
        print(f"  loop {loop} zone table (mode {r.get('mode')}; the table acts only in mode "
              f"'zone'), setpoint {self._n(sp, '.3f')} K -> "
              + (f"zone {active}" if active else "no zone"))
        print("     zone   top (K)       P       I     D   mout %  range")
        for z in r.get("zones", []):
            k = z["zone"]
            mark = ">" if k == active else " "
            note = "" if k <= used else "   (unused)"
            print(f"  {mark}  {k:4d} {z['top_K']:9.3f} {z['p']:7.1f} {z['i']:7.1f} "
                  f"{z['d']:5.0f} {z['mout_pct']:8.2f}  {z['range']}{note}")
        if not r.get("zones"):
            print("  (not read yet)")
        if r.get("mismatch"):
            print(f"  WARNING: the 331 holds different values for zone(s) {r['mismatch']}")

    # ---- watch the live PUB stream --------------------------------------

    def watch(self, seconds: float):
        sub = self.ctx.socket(zmq.SUB)
        _secure(sub, self.host)              # telemetry too
        sub.connect(f"tcp://{self.host}:{self.pub_port}")
        sub.setsockopt(zmq.SUBSCRIBE, b"")
        poller = zmq.Poller(); poller.register(sub, zmq.POLLIN)
        print(f"  watching for {seconds:.0f} s (Ctrl-C to stop early) ...")
        end = time.monotonic() + seconds
        try:
            while time.monotonic() < end:
                if poller.poll(200):
                    topic, payload = sub.recv_multipart()
                    d = json.loads(payload)
                    if topic == b"status":
                        self.show_status(d)
                    elif topic == b"event":
                        print(f"  event [{d.get('level')}] {d.get('msg')}")
        except KeyboardInterrupt:
            print("  (stopped)")
        finally:
            sub.close(0)

    def wait(self, loop: int, timeout_s: float):
        """The set -> wait-until-reached loop, the way scan-core does it. Here
        the setpoint was sent earlier, so the flag alone is checked; a scan
        also checks that the status shows ITS setpoint first (adopt_then_flag)."""
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout_s:
            r = self.send({"cmd": "status"})
            s = r.get("status", {})
            if s.get(f"stable_{loop}"):
                print(f"  reached after {time.monotonic() - t0:.1f} s")
                self.show_status(s)
                return
            time.sleep(0.5)
        print(f"  gave up after {timeout_s:g} s")

    # ---- turn a typed line into a command -------------------------------

    def run_line(self, line: str) -> bool:
        """Return False to quit, True to keep going."""
        parts = line.split()
        if not parts:
            return True
        cmd, args = parts[0].lower(), parts[1:]

        if cmd in ("quit", "exit", "q"):
            return False
        if cmd in ("help", "?"):
            print(__doc__.split("Commands")[1])
            return True

        try:
            if cmd == "setp":
                print(self.send({"cmd": "set_setpoint", "loop": int(args[0]),
                                 "setpoint_K": float(args[1])}))
            elif cmd == "sweep":
                print(self.send({"cmd": "ramp_setpoint", "loop": int(args[0]),
                                 "setpoint_K": float(args[1]),
                                 "rate_K_per_s": float(args[2]) / 60.0}))
            elif cmd == "stop":
                # a SAFETY verb: allowed also while another PC has control
                d = {"cmd": "ramp_stop"}
                if args:
                    d["loop"] = int(args[0])
                print(self.send(d))
            elif cmd == "ramp":
                d = {"cmd": "set_ramp", "loop": int(args[0]), "on": args[1].lower() == "on"}
                if len(args) > 2:
                    d["rate_K_per_min"] = float(args[2])
                print(self.send(d))
            elif cmd == "range":
                print(self.send({"cmd": "set_heater_range", "range": args[0]}))
            elif cmd == "out2":
                print(self.send({"cmd": "set_loop2_output", "on": args[0].lower() == "on"}))
            elif cmd == "off":
                # the SAFETY verb: allowed also while another PC has control
                print(self.send({"cmd": "heater_off"}))
            elif cmd == "input":
                print(self.send({"cmd": "set_control_input", "loop": int(args[0]),
                                 "input": args[1]}))
            elif cmd == "mode":
                print(self.send({"cmd": "set_mode", "loop": int(args[0]), "mode": args[1]}))
            elif cmd == "mout":
                print(self.send({"cmd": "set_manual_output", "loop": int(args[0]),
                                 "percent": float(args[1])}))
            elif cmd in ("take", "take!"):
                print(self.send({"cmd": "take_control", "force": cmd == "take!"}))
            elif cmd == "release":
                print(self.send({"cmd": "release_control"}))
            elif cmd == "clients":
                r = self.send({"cmd": "clients"})
                print("  " + json.dumps(r, indent=2).replace("\n", "\n  "))
            elif cmd == "pid":
                print(self.send({"cmd": "set_pid", "loop": int(args[0]), "p": float(args[1]),
                                 "i": float(args[2]), "d": float(args[3])}))
            elif cmd == "zones":
                r = self.send({"cmd": "read_zones", "loop": int(args[0]) if args else 1})
                self.show_zones(r) if r.get("ok") else print(r)
            elif cmd == "zone":
                d = {"cmd": "set_zone", "loop": int(args[0]), "zone": int(args[1]),
                     "top_K": float(args[2]), "p": float(args[3]), "i": float(args[4]),
                     "d": float(args[5]), "mout_pct": float(args[6])}
                if len(args) > 7:
                    d["range"] = args[7]
                r = self.send(d)
                self.show_zones(r) if r.get("ok") else print(r)
            elif cmd == "status":
                r = self.send({"cmd": "status"})
                self.show_status(r.get("status", {})) if r.get("ok") else print(r)
            elif cmd == "wait":
                self.wait(int(args[0]) if args else 1,
                          float(args[1]) if len(args) > 1 else 3600.0)
            elif cmd == "info":
                r = self.send({"cmd": "info"})
                print("  " + json.dumps(r.get("info", r), indent=2).replace("\n", "\n  "))
            elif cmd == "watch":
                self.watch(float(args[0]) if args else 5.0)
            else:
                print(f"  unknown command: {cmd!r}  (try 'help')")
        except (IndexError, ValueError, KeyError) as exc:
            print(f"  bad arguments for '{cmd}': {exc}  (try 'help')")
        return True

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

    def close(self):
        if getattr(self, "_hb_stop", None) is not None:
            self._hb_stop.set()
        self.req.close(0)


def main() -> int:
    ap = argparse.ArgumentParser(description="External console for the Lake Shore 331 service")
    ap.add_argument("--connect", default="localhost", help="service host (default: localhost)")
    ap.add_argument("--cmd-port", type=int, default=CMD_PORT)
    ap.add_argument("--pub-port", type=int, default=PUB_PORT)
    ap.add_argument("words", nargs="*", help="a single command to run, then exit")
    args = ap.parse_args()

    con = Console(args.connect, args.cmd_port, args.pub_port)
    try:
        if args.words:                       # one-shot mode
            con.run_line(" ".join(args.words))
            return 0
        con.start_heartbeat()
        print(f"connected to tcp://{args.connect}:{args.cmd_port}   (type 'help' or 'quit')")
        while True:
            try:
                line = input("ls331> ")
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if not con.run_line(line):
                break
        return 0
    finally:
        con.close()


if __name__ == "__main__":
    raise SystemExit(main())
