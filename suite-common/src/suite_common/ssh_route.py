"""Reaching a PC of the lab through ONE SSH connection.

Why: every module listens on two ports, and a network that filters ports needs
a rule for each of them. SSH needs one port (22) and is what network people
know. The SSH connection is opened as a SOCKS proxy on this PC,

    ssh -N -D 127.0.0.1:<proxy port> <user>@<PC>

and every ZeroMQ client sends its connections through it. Nothing else
changes: the client still connects to the far PC's REAL address, so the
encryption keys (looked up by host), the identities and the control rules stay
as they are. That is why it is a proxy and not one port forward per module:
with forwards every PC would be called "localhost", the client would look for
its own key there, and every new module would need another line.

Two halves:
  * using a route: ``secure.route_client`` (called by ``secure.secure_client``
    for every client socket, in every module) reads ``ssh_routes.json``;
  * THIS file: writes that list, and keeps the SSH connections open
    (``Tunnel``, ``Tunnels``). Mission Control runs them while it is open
    ("SSH..."); started by hand, the same command works just as well.

Logging in is by SSH KEY only (``BatchMode=yes``): nothing here ever asks for,
sees or stores a password. The far PC's fingerprint is never accepted
silently either -- the first login is done once by hand, in a console window
(``login_command``), where the person sees it and says yes.

The connection also forwards the far PC's web page (scan_core/web_view.py,
which listens on that PC only) to a port of this PC: ``web_url``.

Standard library only, no Qt.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from . import secure
from .fileio import replace_retry

#: this PC's end of the first connection; the next PC gets 21082, ... The odd
#: port next to it is where that PC's web page appears on this PC.
FIRST_PROXY_PORT = 21080
#: where the web page listens on the far PC (scan_core.web_view.DEFAULT_PORT)
WEB_PORT = 8650

# What may stand in a user or host name. Both become arguments of ssh, and an
# argument that starts with "-" would be read as an OPTION (ssh has some that
# run programs), so the first character is a letter or a digit.
_HOST = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
_USER = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._\\@-]*$")


# ------------------------------------------------------------- the list ---

def routes_path() -> Path:
    return secure.security_dir() / secure.ROUTES_FILE


def routes() -> dict[str, dict]:
    """{host: {"user", "ssh_port", "key_file", "proxy_port", "web_port"}}"""
    return {h: r for h, r in secure._read_json(routes_path()).items()
            if secure.ssh_route(h) is not None}


def _save(data: dict) -> None:
    path = routes_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # written to the side and renamed: a client may be reading it right now
    fd, tmp = tempfile.mkstemp(prefix=".ssh_routes.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        replace_retry(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def set_route(host: str, user: str, ssh_port: int = 22, key_file: str = "",
              web_port: int = WEB_PORT) -> dict:
    """Reach `host` through SSH from now on (a running client follows when it
    next makes a socket). Changing one keeps its ports on this PC."""
    h = str(host or "").strip().lower()
    user = str(user or "").strip()
    if not _HOST.match(h):
        raise ValueError(f"'{host}' is not a PC name or address")
    if h in secure.LOCAL_HOSTS:
        raise ValueError("this PC itself needs no SSH connection")
    if not _USER.match(user):
        raise ValueError(f"'{user}' is not a user name on that PC")
    ssh_port, web_port = int(ssh_port), int(web_port)
    if not (0 < ssh_port < 65536 and 0 < web_port < 65536):
        raise ValueError("a port is a number from 1 to 65535")
    key_file = str(key_file or "").strip().strip('"')
    if key_file and not Path(key_file).is_file():
        raise ValueError(f"there is no key file {key_file}")
    data = routes()
    if h in data:
        proxy = int(data[h]["proxy_port"])
    else:
        taken = {int(r["proxy_port"]) for r in data.values()}
        proxy = FIRST_PROXY_PORT
        while proxy in taken:
            proxy += 2
    data[h] = {"user": user, "ssh_port": ssh_port, "key_file": key_file,
               "proxy_port": proxy, "web_port": web_port}
    _save(data)
    return data[h]


def remove_route(host: str) -> bool:
    """Go direct to `host` again."""
    data = routes()
    if data.pop(str(host or "").strip().lower(), None) is None:
        return False
    _save(data)
    return True


# ---------------------------------------------------------- the commands ---

def find_ssh() -> str | None:
    """Windows' own ssh.exe (part of Windows 10/11), else the one on the PATH.

    Windows' own first: Git brings another one, which may be earlier on the
    PATH and cannot use the keys held by Windows' ssh-agent."""
    p = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "OpenSSH" / "ssh.exe"
    return str(p) if p.is_file() else shutil.which("ssh")


def _who(host: str, r: dict) -> list[str]:
    args = ["-p", str(r.get("ssh_port") or 22)]
    if r.get("key_file"):
        args += ["-i", str(r["key_file"])]
    return args + [f"{r['user']}@{host}"]


def ssh_command(host: str, r: dict) -> list[str]:
    """The command that opens the connection and keeps it."""
    proxy = int(r["proxy_port"])
    return [find_ssh() or "ssh", "-N",
            "-D", f"127.0.0.1:{proxy}",
            "-L", f"127.0.0.1:{proxy + 1}:127.0.0.1:{int(r.get('web_port') or WEB_PORT)}",
            "-o", "BatchMode=yes",               # never ask: no password, no yes/no
            "-o", "ExitOnForwardFailure=yes",    # no half-working connection
            "-o", "ConnectTimeout=10",
            "-o", "ServerAliveInterval=10",      # notice a dead line within ~30 s
            "-o", "ServerAliveCountMax=3",
            *_who(host, r)]


def login_command(host: str, r: dict) -> list[str]:
    """The first login, by hand: shows the far PC's fingerprint to accept and
    whether the key works."""
    return [find_ssh() or "ssh", *_who(host, r)]


def web_url(r: dict) -> str:
    """Where the far PC's web page is on THIS PC while the connection is up."""
    return f"http://localhost:{int(r['proxy_port']) + 1}/"


def explain(stderr: str) -> str:
    """ssh's last words -> what to do, in one sentence."""
    low = stderr.lower()
    last = next((x.strip() for x in reversed(stderr.splitlines()) if x.strip()), "")
    if "remote host identification has changed" in low:
        return ("that PC's fingerprint is not the one accepted before: either it was "
                "reinstalled or something else answers at its address. Check before "
                "you log in again.")
    if "host key verification failed" in low:
        return "log in once by hand first, to check and accept that PC's fingerprint"
    if "permission denied" in low:
        return "that PC refused the login: is this PC's public SSH key on it, for this user?"
    if "could not resolve" in low:
        return "no PC of that name"
    if "timed out" in low or "unreachable" in low:
        return "no answer on the SSH port: PC off, no SSH server, or the network blocks it"
    if "connection refused" in low:
        return "that PC has no SSH server running"
    if "cannot listen" in low or "address already in use" in low or "forwarding failed" in low:
        return "a port of the connection is taken on this PC: " + last
    return last or "the SSH connection ended"


def listening(port: int, timeout: float = 0.3) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def probe_through(proxy_port: int, host: str, port: int, timeout: float = 2.0) -> bool:
    """Is a service up on host:port, seen through the SSH connection?

    The plain probe (modules.probe) asks "does the port accept?". Through a
    proxy that says nothing: ssh answers "connected" before it has tried. So
    this waits for the first byte -- a ZeroMQ service greets at once, with
    0xFF -- and a closed port ends the connection instead."""
    try:
        with socket.create_connection(("127.0.0.1", int(proxy_port)), timeout=0.5) as s:
            s.settimeout(timeout)
            s.sendall(b"\x05\x01\x00")                       # SOCKS 5, no login
            if _read(s, 2) != b"\x05\x00":
                return False
            name = host.encode("idna")
            s.sendall(b"\x05\x01\x00\x03" + bytes([len(name)]) + name
                      + int(port).to_bytes(2, "big"))
            head = _read(s, 4)
            if len(head) < 4 or head[1] != 0:
                return False
            n = {1: 4, 4: 16}.get(head[3])
            _read(s, (n if n is not None else _read(s, 1)[0]) + 2)
            return s.recv(1) == b"\xff"
    except (OSError, UnicodeError, IndexError):
        return False


def _read(s: socket.socket, n: int) -> bytes:
    out = b""
    while len(out) < n:
        got = s.recv(n - len(out))
        if not got:
            break
        out += got
    return out


# ------------------------------------------------------ keeping it open ---

class Tunnel:
    """One SSH connection, reopened whenever it ends.

    state: "connecting", "up", "down" (trying again), "stopped". `message`
    says why it is down. `external` = the proxy port was already served by an
    ssh somebody else started (by hand, or another Mission Control): then that
    one is used, and this one only takes over when it is gone."""

    RETRY_S = (2.0, 5.0, 15.0, 60.0)

    def __init__(self, host: str, route: dict, on_change=None, command=ssh_command):
        self.host, self.route = host, dict(route)
        self.state, self.message, self.external = "connecting", "", False
        self._on_change = on_change or (lambda t: None)
        self._command = command
        self._stop, self._kick = threading.Event(), threading.Event()
        self._proc: subprocess.Popen | None = None
        self._thread = threading.Thread(target=self._loop, daemon=True, name=f"ssh-{host}")
        self._thread.start()

    def retry_now(self) -> None:
        """Do not wait for the next try (the person just fixed something)."""
        self._kick.set()

    def stop(self) -> None:
        self._stop.set()
        self._kick.set()
        self._end()
        self._thread.join(timeout=3.0)
        self._set("stopped")

    # ---- the thread ------------------------------------------------------
    def _set(self, state: str, message: str = "", external: bool = False) -> None:
        if (state, message, external) == (self.state, self.message, self.external):
            return
        self.state, self.message, self.external = state, message, external
        try:
            self._on_change(self)
        except Exception:
            pass                                  # a closing window must not stop us

    def _end(self) -> None:
        p = self._proc
        if p is not None and p.poll() is None:
            p.kill()                              # ssh -N holds nothing to save

    def _loop(self) -> None:
        tries = 0
        port = int(self.route["proxy_port"])
        while not self._stop.is_set():
            if listening(port):
                self._set("up", "an SSH connection opened elsewhere on this PC", True)
                self._stop.wait(5.0)
                continue
            was_up, why = self._run_once(port)
            if self._stop.is_set():
                return
            tries = 0 if was_up else tries + 1
            self._set("down", why)
            self._kick.clear()
            self._kick.wait(self.RETRY_S[min(tries, len(self.RETRY_S) - 1)])

    def _run_once(self, port: int) -> tuple[bool, str]:
        """Run ssh until it ends -> (was it ever up, why it ended)."""
        if self.state != "down":                  # a retry keeps saying why it is down
            self._set("connecting")
        # stderr to a file, not a pipe: nobody reads a pipe while ssh runs for
        # days, and a full pipe would block it
        with tempfile.TemporaryFile() as err:
            try:
                self._proc = subprocess.Popen(
                    self._command(self.host, self.route), stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=err,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except OSError as exc:
                return False, f"could not start ssh: {exc}"
            if self._stop.is_set():               # stop() came while we started it
                self._end()
            up = False
            while self._proc.poll() is None:
                # ssh opens the port only after the login succeeded
                if not up and listening(port):
                    up = True
                    self._set("up")
                time.sleep(0.2)
            err.seek(0)
            return up, explain(err.read().decode("utf-8", errors="replace"))


class Tunnels:
    """The connections of every route in the list. ``sync()`` follows the list."""

    def __init__(self, on_change=None, command=ssh_command):
        self._on_change, self._command = on_change, command
        self._open: dict[str, Tunnel] = {}

    def sync(self) -> None:
        want = routes()
        for h in list(self._open):
            if want.get(h) != self._open[h].route:
                self._open.pop(h).stop()
        for h, r in want.items():
            if h not in self._open:
                self._open[h] = Tunnel(h, r, on_change=self._on_change, command=self._command)

    def get(self, host: str) -> Tunnel | None:
        return self._open.get(str(host or "").strip().lower())

    def stop(self) -> None:
        for h in list(self._open):
            self._open.pop(h).stop()
