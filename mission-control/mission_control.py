"""
AaltoFlow · Mission Control
========================

The launcher. It FINDS the suite's modules instead of listing them: every folder
modules/<category>/<folder> (and, for older installs, a folder next to this one)
that contains a `module.toml` is a module (see
suite-common/src/suite_common/modules.py). For each module it shows the name,
description and icon from that file, and -- once the service runs -- the
controls and measured variables the service reports through `describe`.

For each module you can:
  * start / stop its service (local modules), in real-hardware or simulator mode
  * open its GUI (connected to the live service when it is up)
  * change its ports on this PC
  * see its variables (fetched from the running service, remembered afterwards)

Services on OTHER PCs are added by hand ("Add remote...") and can be deleted
again. They get a card too, with a GUI button, but no Start/Stop: they belong
to whoever runs that PC.

A local module can also run TWICE (or more) on this PC: "Add instance..." on
its card (the + button, or right-click) adds a copy with its own name, ports
and extra service arguments -- e.g. the scope module once for the Siglent and
once with `--driver dwf` for an Analog Discovery. Each instance gets its own
card (Service / Stop / GUI / Ports / Edit... / Remove instance), its own place in the
profiles and its own parameter prefix in the measurement suite ("scope_dwf").

Everything this PC chooses -- ports, real/sim, remote services, instances -- is saved in
<root>/suite_local.json, which scan-core reads too. That file is how the
measurement suite "follows" the launcher.

Run it:
    cd mission-control
    uv run python mission_control.py [--theme light]
"""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import subprocess
import tempfile
import sys
import threading
import time
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from suite_common import get_setting, set_setting, set_setup_name
from suite_common import hwlock
from suite_common import secure
from suite_common import ai_access
from suite_common import slim
from suite_common import ssh_route
from suite_common import instruments as finder
from suite_common import (ENDPOINTS_ENV, PRODUCT, add_remote, default_root,
                          discover, endpoints_json, gui_args, probe,
                          remove_remote, service_args, set_address, set_ports, set_real,
                          setup_name, start_order, title as suite_title)
from suite_common import (RESERVED_ARGS, add_instance, args_text, claim_ports,
                          free_port_pair, parse_args_text, port_range, remove_instance,
                          split_id, update_instance)
from suite_common.catalog import (DEFAULT_CATALOG_URL, CatalogError, InstallPlan,
                                  ModuleSource, asset_url, download, env_steps,
                                  fetch_catalog, install, module_version,
                                  plan_install, search, spec_from_entry)
from suite_common.catalog import Step as catalog_Step  # noqa: F401  (tests build steps)
from suite_common.catalog import find_uv as _find_uv
from suite_common.settings_bundle import (ImportPlan, apply_import, default_bundle_name,
                                          export_bundle, read_bundle)
from suite_common.settings_bundle import summary as settings_summary
from suite_common.modules import (CATEGORIES, LOCAL_FILE, MANIFEST, ManifestError,
                                  ModuleSpec, manifest_paths, port_conflicts)

# All colours come from theme.COLORS (aliased C); set_theme() swaps the palette
# IN PLACE at startup, so every C[...] read follows the active theme.
from theme import COLORS as C, DARK, set_theme, build_stylesheet, apply_palette  # noqa: E402
from security_window import SecurityDialog, style_badge  # noqa: E402
from ai_access_window import AiAccessDialog  # noqa: E402
from ssh_window import SshDialog, state_text as ssh_state_text  # noqa: E402
from web_card import WebViewCard  # noqa: E402
from ai_access_window import style_badge as style_ai_badge  # noqa: E402
from datafile_start import plan_rows, run_helper  # noqa: E402
from datafile_dialog import DataFileDialog  # noqa: E402
import window_focus  # noqa: E402

DEFAULT_THEME = "dark"

# ───────────────────────────── configuration ──────────────────────────────

#: The suite root: where the <module> folders live. AALTOFLOW_ROOT (or the old TRMOKE_ROOT) overrides it.
ROOT = default_root()

#: The last `describe` seen from each module, so the variables stay visible
#: while a service is down. Local machine state, not committed.
CACHE_DIR = ROOT / ".suite_cache"
#: The log pane is also written here, one file per day (Blue Box, 2026-11-10: a
#: service had stopped by itself and WHY was lost with the window -- its last
#: lines and exit code only ever reached the log pane). Local, not committed.
LOG_DIR = CACHE_DIR / "logs"
LOG_KEEP_DAYS = 30
# suite_local.json settings key: this PC's display order of the module cards
CARD_ORDER_SETTING = "card_order"
# Modules installed here but not used on this setup (Lukas, 2026-11-10: "hide
# unused modules in case they are installed"): a list of card ids in
# suite_local.json settings.hidden_modules -- per PC, like the card order.
HIDDEN_SETTING = "hidden_modules"

# How we launch each project:
#   * SERVICES run with the project's OWN venv python (.venv\Scripts\python.exe)
#     when it exists, so the process we track IS the service and Stop can kill
#     it cleanly. `uv run` inserts a wrapper process, and killing the wrapper
#     can ORPHAN the real service, which keeps holding its port.
#   * GUIs run from the venv too when PySide6 is in it; otherwise `uv run
#     --extra gui`, which guarantees PySide6.
PREFER_VENV_PYTHON = False

PROBE_PERIOD_S = 1.2          # how often every service's port is checked
RESCAN_PERIOD_MS = 3000       # how often the folder is checked for new modules
SECURITY_BADGE_MS = 10000    # how often the security badge re-reads the policy
GUI_WAIT_S = 30.0             # how long "GUI" waits for a just-started service
                              # (some real instruments take several seconds to open)


def find_uv() -> str | None:
    """uv for THIS suite (suite_common.catalog.find_uv: PATH, <root>/uv, ~/.local/bin)."""
    return _find_uv(ROOT)


# ────────────────────────────────── profiles ──────────────────────────────
# A profile is a NAMED SUBSET of module ids you bring up together. The suite
# is for any lab, so the only BUILT-IN chip is "Full suite" (every discovered
# local module); a setup's own chips live in profiles.json next to this script
# (written by the Edit... dialog and by "Save as profile", and carried along
# by Export / Import settings). A profile is a list of names, so a chip none
# of whose members is installed here is HIDDEN -- a profiles.json copied from
# another PC does not fill the bar with buttons that do nothing. Members that
# are not discovered are KEPT (the module may just be missing on this PC
# today), skipped when the profile is activated, and greyed in the editor.

DEFAULT_PROFILES: list[dict] = []
FULL_SUITE = "Full suite"      # always present: every discovered local module

PROFILES_FILE = Path(__file__).resolve().parent / "profiles.json"


def _clean_profiles(raw) -> list[dict]:
    """Coerce arbitrary JSON into a safe list of {name, members} dicts."""
    out: list[dict] = []
    if not isinstance(raw, list):
        return out
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        members = item.get("members", [])
        if not name or name == FULL_SUITE or not isinstance(members, list):
            continue
        out.append(dict(name=name, members=[str(k) for k in members]))
    return out


def load_profiles() -> list[dict]:
    """profiles.json if present & valid, else the built-in defaults (none: only
    the "Full suite" chip, which the bar adds itself)."""
    if PROFILES_FILE.exists():
        try:
            data = _clean_profiles(json.loads(PROFILES_FILE.read_text("utf-8-sig")))
            if data:
                return data
        except (OSError, ValueError):
            pass
    return [dict(name=p["name"], members=list(p["members"])) for p in DEFAULT_PROFILES]


def save_profiles(profiles: list[dict]) -> None:
    PROFILES_FILE.write_text(json.dumps(_clean_profiles(profiles), indent=2) + "\n", "utf-8")


def migrate_launcher_json(log) -> None:
    """One-time move of the old per-card real flags into suite_local.json.

    Before discovery, real/sim lived in mission-control/launcher.json, which
    only the launcher could read. scan-core needs this PC's choices too, so they
    moved. launcher.json is left on disk untouched.
    """
    old = Path(__file__).resolve().parent / "launcher.json"
    if not old.exists() or (ROOT / LOCAL_FILE).exists():
        return
    try:
        flags = json.loads(old.read_text("utf-8-sig")).get("real", {})
    except (OSError, ValueError, AttributeError):
        return
    moved = [k for k, on in flags.items() if on]
    for key in moved:
        set_real(key, True, ROOT)
    if moved:
        log(f"moved real-hardware flags from launcher.json to {LOCAL_FILE}: {', '.join(moved)}")


# ─────────────────────────────────── icons ────────────────────────────────

def module_icon(spec: ModuleSpec, size: int = 40) -> QtGui.QPixmap:
    """The module's icon.svg in the ACTIVE theme, or a lettered placeholder.

    Icons are drawn in the dark palette's accent colours. Swapping those exact
    hex values for the active palette's makes one SVG work in both themes,
    without teaching every module author about theming.
    """
    pm = QtGui.QPixmap(size, size)
    pm.fill(QtCore.Qt.transparent)
    svg = None
    if spec.icon is not None:
        try:
            svg = spec.icon.read_text("utf-8")
        except OSError:
            svg = None
    if svg:
        for key in ("accent", "accent_hi", "text"):
            svg = re.sub(re.escape(DARK[key]), C[key], svg, flags=re.IGNORECASE)
        from PySide6.QtSvg import QSvgRenderer
        renderer = QSvgRenderer(QtCore.QByteArray(svg.encode("utf-8")))
        if renderer.isValid():
            p = QtGui.QPainter(pm)
            p.setRenderHint(QtGui.QPainter.Antialiasing)
            renderer.render(p, QtCore.QRectF(0, 0, size, size))
            p.end()
            return pm
    # placeholder: the first letter in a rounded square
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    p.setPen(QtGui.QPen(QtGui.QColor(C["accent"]), 2))
    p.drawRoundedRect(QtCore.QRectF(5, 5, size - 10, size - 10), 6, 6)
    f = p.font(); f.setBold(True); f.setPixelSize(int(size * 0.45)); p.setFont(f)
    p.drawText(QtCore.QRectF(0, 0, size, size), QtCore.Qt.AlignCenter,
               (spec.name or spec.key or "?")[:1].upper())
    p.end()
    return pm


def dot(color: str, d: int = 12) -> QtGui.QPixmap:
    pm = QtGui.QPixmap(d, d)
    pm.fill(QtCore.Qt.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    p.setPen(QtCore.Qt.NoPen)
    p.setBrush(QtGui.QColor(color))
    p.drawEllipse(1, 1, d - 2, d - 2)
    p.end()
    return pm


# ─────────────────────── launching project scripts ─────────────────────────

def venv_python(project_dir: Path) -> Path | None:
    """The project's own interpreter, if its .venv has been created."""
    for cand in (project_dir / ".venv" / "Scripts" / "python.exe",
                 project_dir / ".venv" / "bin" / "python"):
        if cand.exists():
            return cand
    return None


def has_pyside(project_dir: Path) -> bool:
    site = project_dir / ".venv" / "Lib" / "site-packages" / "PySide6"
    return site.exists() or any((project_dir / ".venv" / "lib").glob("python*/site-packages/PySide6"))


#: The coordinator is NOT a module: it has no service and no ports, so it gets no
#: card (a Service button and a port for it would mean nothing, and the module
#: contract check would rightly flag them). It is one application that CONNECTS to
#: whatever services the launcher has running, so it lives in the global bar.
SUITE_DIR = "scan-core"
SUITE_SCRIPT = "apps/suite.py"
#: The data viewer (AaltoView's successor) lives in scan-core too. It reads files
#: and talks to no instrument, so it can be open while nothing else runs.
VIEWER_SCRIPT = "apps/viewer.py"
CATALOGUE_SCRIPT = "apps/catalogue.py"


def build_command(project_dir: Path, script: str, extra: list[str], gui: bool,
                  prefer_venv: bool):
    """Return (program, args) to launch a project script."""
    py = venv_python(project_dir)
    if py is not None and (prefer_venv or PREFER_VENV_PYTHON or (gui and has_pyside(project_dir))):
        return str(py), [script, *extra]
    args = ["run", *(["--extra", "gui"] if gui else []), script, *extra]
    return find_uv() or "uv", args


# ───────────────────────── talking to services ────────────────────────────

def fetch_describe(host: str, port: int, timeout_ms: int = 1500,
                   module: str = "") -> dict | None:
    """Ask a service for its `describe` manifest; None if it does not answer.

    A fresh REQ socket per call, closed at once: a REQ socket that timed out is
    stuck for good, so reusing one would break every later request.

    `module` (key or module id): encrypted when the lab's policy secures it
    (suite_common/secure.py). Without it -- "Add a service on another PC",
    where the module is what we are asking about -- plain first, then, if the
    lab has security on, each secured module's way in turn.
    """
    if module:
        return _describe_once(host, port, timeout_ms, module)
    manifest = _describe_once(host, port, timeout_ms, "")
    pol = secure.policy()
    if manifest is None and pol["mode"] != "off":
        # The key is the HOST's, so one encrypted try per way of naming a
        # secured module is enough. "*" (every module) used to be skipped
        # here, so with the lab's policy at "*" an encrypted service was
        # never tried and the dialog said "No answer" (2026-10-06).
        names = [m for m in pol["modules"] if m != "*"]
        if "*" in pol["modules"]:
            names = ["remote"] + names       # any name counts as secured under "*"
        for m in names:
            manifest = _describe_once(host, port, timeout_ms, m)
            if manifest is not None:
                break
    return manifest


def _ask(host: str, port: int, timeout_ms: int, module: str, req: dict) -> dict | None:
    """One request on a fresh REQ socket; the reply, or None (no answer).

    With `module`, encrypted when the lab's policy secures it -- and when it
    gets no answer, once more in the OTHER mode (secure.no_answer): a service
    started before the policy changed still speaks the old one. The lab test
    of 2026-10-03 switched the policy off while kim and the camera ran
    encrypted, and Stop could not reach them any more (it would have killed
    them, gotcha #25)."""
    import zmq
    for attempt in (1, 2):
        sock = zmq.Context.instance().socket(zmq.REQ)
        sock.setsockopt(zmq.LINGER, 0)
        sock.setsockopt(zmq.RCVTIMEO, timeout_ms)
        sock.setsockopt(zmq.SNDTIMEO, timeout_ms)
        try:
            if module:
                secure.secure_client(sock, host, module)   # ... and through SSH, if so
            else:
                secure.route_client(sock, host)
            sock.connect(f"tcp://{host}:{int(port)}")
            sock.send_json(req)
            return sock.recv_json()
        except zmq.Again:
            if not (module and attempt == 1 and secure.no_answer(host, module)):
                return None
        except Exception:
            return None
        finally:
            sock.close(0)
    return None


def _describe_once(host: str, port: int, timeout_ms: int, module: str) -> dict | None:
    reply = _ask(host, port, timeout_ms, module, {"cmd": "describe"})
    return reply.get("describe") if reply and reply.get("ok") else None


def request_shutdown(host: str, port: int, timeout_ms: int = 1000,
                     module: str = "", keep_outputs: bool = False) -> bool:
    """Ask a service to stop ITSELF; True if it agreed.

    Why not just kill it: on Windows QProcess.terminate() cannot reach a console
    program, so Stop always ended in a hard kill, and a hard kill gives the
    service no chance to close its hardware. The PM16 power meter is inside a
    USB read almost all the time, and a kill there left it answering "I/O
    error" until it was unplugged (2026-09-15). A service that knows the
    `shutdown` verb closes its instrument and exits; one that does not answers
    "unknown command" and is killed as before.

    `keep_outputs` (a RESTART, Lukas 2026-10-06): the service closes cleanly
    but leaves what the instrument outputs as it is -- RF, a field, a
    waveform -- and the next start ADOPTS it. A plain Stop still makes a
    source safe. A service from before this option ignores it and switches
    off as it always did (the safe side).
    """
    req = {"cmd": "shutdown"}
    if keep_outputs:
        req["keep_outputs"] = True
    reply = _ask(host, port, timeout_ms, module, req)
    return bool(reply and reply.get("ok"))


def _cache_path(module_id: str) -> Path:
    return CACHE_DIR / (re.sub(r"[^A-Za-z0-9_.-]", "_", module_id) + ".json")


def save_cached_describe(module_id: str, manifest: dict) -> None:
    try:
        CACHE_DIR.mkdir(exist_ok=True)
        _cache_path(module_id).write_text(
            json.dumps({"time": time.time(), "describe": manifest}), "utf-8")
    except OSError:
        pass


def load_cached_describe(module_id: str) -> tuple[dict | None, float | None]:
    try:
        data = json.loads(_cache_path(module_id).read_text("utf-8"))
        return data.get("describe"), data.get("time")
    except (OSError, ValueError):
        return None, None


class Bridge(QtCore.QObject):
    """Background threads report here; Qt delivers it on the GUI thread."""
    probed = QtCore.Signal(dict)                  # id -> up?
    ssh_changed = QtCore.Signal(object)           # an ssh_route.Tunnel went up or down
    held = QtCore.Signal(list)                    # hwlock.held(): addresses claimed on this PC
    described = QtCore.Signal(str, object)        # id, manifest or None
    file_modules = QtCore.Signal(str, object)     # data file, scan-core helper's answer


# ───────────────────── physical addresses (hwlock) ─────────────────────────
# Every REAL backend claims its instrument's physical address (GPIB0::6, COM5,
# a USB serial number) with hwlock before it opens it, and a second service
# asking for the same address -- from ANY module -- is refused with a line
# "<address> is already in use by <module> (pid N) -- ...". The launcher does
# not enforce anything itself: it only SHOWS who holds what, and turns that
# refusal into a readable card state instead of "exited unexpectedly (code 1)".

BUSY_MARK = "is already in use by"
_BUSY_RE = re.compile(r"(\S+) is already in use by (.+?)(?: \(pid (\d+)\))?(?: --|$)")


def holdings_for(spec: ModuleSpec, entries: list[dict], pid: int | None = None) -> list[dict]:
    """The hwlock entries that belong to this card's service.

    Matched by module key (what the backend passes to claim()), or by pid when
    we know the service's pid. The pid alone is not enough: a venv's
    python.exe is a small LAUNCHER that starts the real interpreter as a child
    (gotcha #7), and it is the child that holds the lock -- so the pid we
    started is usually not the pid in the lock file. A remote card holds
    nothing on THIS PC: the lock is per PC.
    """
    if spec.remote:
        return []
    key = spec.key.lower()
    return [e for e in entries
            if str(e.get("module", "")).lower() == key or (pid and e.get("pid") == pid)]


def parse_busy(line: str) -> dict | None:
    """Pick apart hwlock's refusal: {"address", "holder", "pid"}, or None."""
    m = _BUSY_RE.search(line)
    if not m:
        return None
    return {"address": m.group(1), "holder": m.group(2).strip(),
            "pid": int(m.group(3)) if m.group(3) else None}


class Prober:
    """Checks every module's command port on a background thread.

    A probe of an unreachable REMOTE host can take the whole timeout, and eight
    of those on the GUI thread would freeze the window. So the window hands the
    list of (id, host, port) over, and gets the answers back as a signal.
    """

    def __init__(self, bridge: Bridge):
        self.bridge = bridge
        self._targets: list[tuple[str, str, int]] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._busy: set[str] = set()
        self._thread = threading.Thread(target=self._loop, name="probe", daemon=True)
        self._thread.start()

    def set_targets(self, targets):
        with self._lock:
            self._targets = list(targets)

    def probe_now(self):
        """Run one probe round at once (after a start / rescan)."""
        threading.Thread(target=self._round, daemon=True).start()

    def describe(self, module_id: str, host: str, port: int):
        """Fetch one manifest in the background (one request per module at a time)."""
        with self._lock:
            if module_id in self._busy:
                return
            self._busy.add(module_id)

        def run():
            manifest = fetch_describe(host, port, module=module_id)
            with self._lock:
                self._busy.discard(module_id)
            self.bridge.described.emit(module_id, manifest)
        threading.Thread(target=run, daemon=True).start()

    def stop(self):
        self._stop.set()

    def _round(self):
        with self._lock:
            targets = list(self._targets)
        if not targets:
            return
        # In PARALLEL: on Windows a probe of a closed port usually runs to the
        # full timeout, so eight modules one after another took ~2 s per round.
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(16, len(targets))) as pool:
            ups = list(pool.map(lambda t: probe(t[1], t[2], 0.3), targets))
        result = {t[0]: up for t, up in zip(targets, ups)}
        # Which physical addresses are claimed on this PC right now. Read here,
        # off the GUI thread, with the same rhythm as the port probes: it opens
        # one small file per address, which is quick, but a slow disk (or a
        # virus scanner) must never freeze the window.
        try:
            held = hwlock.held()
        except OSError:
            held = []
        if not self._stop.is_set():
            self.bridge.probed.emit(result)
            self.bridge.held.emit(held)

    def _loop(self):
        while not self._stop.wait(PROBE_PERIOD_S):
            self._round()


# ─────────────────────────────────── dialogs ──────────────────────────────

class PortsDialog(QtWidgets.QDialog):
    """Choose one local module's ports on this PC -- or leave them automatic.

    Automatic (the normal case since 2026-12-08): the module gets a free pair
    from this PC's port range the first time it starts, and keeps it
    (suite_common.claim_ports). Ports typed here are kept as typed; a pair
    OUTSIDE the range is marked as deliberate, so it is never moved back in.
    """

    def __init__(self, spec: ModuleSpec, others: list[ModuleSpec], parent=None):
        super().__init__(parent)
        self.spec = spec
        # only modules that HOLD their ports can clash: one that has not been
        # started here yet merely waits where it would listen, and moves aside
        self.others = [o for o in others if o.remote or o.ports_claimed or not o.is_instrument]
        self.lo, self.hi = port_range(ROOT)
        self.setWindowTitle(f"Ports - {spec.name}")
        form = QtWidgets.QFormLayout(self)
        self.cmd = QtWidgets.QSpinBox(); self.cmd.setRange(1024, 65535); self.cmd.setValue(spec.cmd)
        self.pub = QtWidgets.QSpinBox(); self.pub.setRange(1024, 65535); self.pub.setValue(spec.pub)
        # pub follows cmd + 1 until someone edits pub by hand
        self._pub_follows = spec.pub == spec.cmd + 1
        self.cmd.valueChanged.connect(self._cmd_changed)
        self.pub.editingFinished.connect(lambda: setattr(self, "_pub_follows", False))
        self.cmd.valueChanged.connect(self._check_range)
        self.pub.valueChanged.connect(self._check_range)
        form.addRow("command port (REQ/REP)", self.cmd)
        form.addRow("status port (PUB/SUB)", self.pub)
        state = ("chosen on this PC" if spec.ports_claimed else
                 "automatic: fixed when it is first started here")
        hint = QtWidgets.QLabel(
            f"Now: {state}. This PC gives its modules ports from {self.lo}-{self.hi} "
            f"(suite_local.json, settings.port_range); {MANIFEST} suggests "
            f"{spec.default_cmd} / {spec.default_pub}. Saved on this PC only "
            f"({LOCAL_FILE}); the service uses it on its next start, and scan-core "
            f"and the other modules follow.")
        hint.setWordWrap(True); hint.setObjectName("meta")
        form.addRow(hint)
        self.note = QtWidgets.QLabel(""); self.note.setWordWrap(True); self.note.setObjectName("meta")
        form.addRow(self.note)
        self.error = QtWidgets.QLabel(""); self.error.setWordWrap(True)
        self.error.setStyleSheet(f"color:{C['danger']};")
        form.addRow(self.error)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Save
                                        | QtWidgets.QDialogButtonBox.Cancel)
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        if not spec.instance:            # an instance always has its ports saved
            auto = bb.addButton("Automatic", QtWidgets.QDialogButtonBox.ResetRole)
            auto.setToolTip("Forget the ports chosen here: the module gets a free pair "
                            "from this PC's range at its next start.")
            auto.clicked.connect(self._automatic)
        form.addRow(bb)
        #: (cmd, pub, fixed), or (None, None, False) = automatic
        self.result_ports: tuple | None = None
        self._check_range()

    def _cmd_changed(self, v):
        if self._pub_follows:
            self.pub.setValue(min(65535, v + 1))

    def _outside(self) -> bool:
        return not all(self.lo <= p <= self.hi for p in (self.cmd.value(), self.pub.value()))

    def _check_range(self, *_):
        self.note.setText(
            f"Outside this PC's range {self.lo}-{self.hi}: kept as you set it, but other "
            f"PCs may not reach it through the lab network." if self._outside() else "")

    def _automatic(self):
        self.result_ports = (None, None, False)
        self.accept()

    def _save(self):
        cmd, pub = self.cmd.value(), self.pub.value()
        if cmd == pub:
            self.error.setText("The two ports must differ.")
            return
        probe_spec = ModuleSpec(id=self.spec.id, key=self.spec.key, name=self.spec.name,
                                host=self.spec.host, cmd=cmd, pub=pub)
        clashes = [c for c in port_conflicts([probe_spec] + self.others) if self.spec.id in c]
        if clashes:
            self.error.setText("; ".join(clashes))
            return
        self.result_ports = (cmd, pub, self._outside())
        self.accept()


class InstrumentsDialog(QtWidgets.QDialog):
    """Instruments on this PC: which addresses it can see, who each one is,
    which are taken by a running service, and which module each fits.

    The logic is suite_common/instruments.py (tested without Qt); this is the
    window. The scan runs in a thread: asking every GPIB address *IDN? takes
    a second or two per absent instrument, and the launcher must not freeze.
    A COM port is never sent a byte unless "Ask this port" is pressed.

    Instruments that are neither VISA nor COM (Kinesis, IDS cameras, NI DAQ,
    Signal Hound, Zurich, Thorlabs TLPMX) come from two LIST-ONLY sources run
    at the same time: each local module's probe (in that module's own venv --
    the launcher never installs a vendor SDK) and the operating system's USB
    device list. Neither opens a device.
    """

    COLS = ("Bus", "Address", "Who it is", "Details", "Found by", "Module", "In use by")
    #: how the Bus column names each kind of row
    BUS_LABEL = {"gpib": "GPIB", "usb": "USB", "tcpip": "LAN", "serial": "COM",
                 "device": "DEVICE", "usb-device": "USB DEV", "other": "OTHER"}
    _done = QtCore.Signal(object)                 # (rows, notes) from the thread
    _asked = QtCore.Signal(object)                # one Found from a click

    def __init__(self, modules: list[ModuleSpec], parent=None, log=None):
        super().__init__(parent)
        self.modules = [m for m in modules if not m.remote]
        self.log = log or (lambda msg, level="info": None)
        self.rows: list = []          # everything the last scan found
        self.shown: list = []         # the rows in the table (unknown USB devices may be hidden)
        self.setWindowTitle(suite_title("Instruments on this PC"))
        self.resize(1240, 580)
        lay = QtWidgets.QVBoxLayout(self)

        intro = QtWidgets.QLabel(
            "Every instrument this PC can reach over VISA (GPIB, USB, LAN), every COM "
            "port, the devices the modules' own vendor libraries list (their <i>probes</i>: "
            "Kinesis, IDS, NI-DAQmx, Signal Hound, LabOne, TLPMX) and the USB devices "
            "Windows knows. VISA instruments are asked who they are (*IDN?); everything "
            "else is only LISTED, and a COM port gets no byte until you press "
            "<b>Ask this port</b>. An address a running service holds is never opened.")
        intro.setWordWrap(True); intro.setObjectName("meta")
        lay.addWidget(intro)

        top = QtWidgets.QHBoxLayout()
        self.scan_btn = QtWidgets.QPushButton("Scan"); self.scan_btn.setObjectName("primary")
        self.scan_btn.clicked.connect(self.scan)
        self.ask_visa = QtWidgets.QCheckBox("ask VISA instruments who they are (*IDN?)")
        self.ask_visa.setChecked(True)
        self.run_probes = QtWidgets.QCheckBox("run module probes")
        self.run_probes.setChecked(True)
        self.run_probes.setToolTip("Each module that declares a probe (module.toml [hardware]) "
                                   "lists the devices its vendor library sees, in its own "
                                   "environment. A probe opens nothing.")
        self.all_usb = QtWidgets.QCheckBox("show every USB device")
        self.all_usb.setToolTip("Also list USB devices that are not a known instrument "
                                "(keyboards, cameras, hubs' children ...)")
        self.all_usb.toggled.connect(lambda _=False: self._fill())
        self.status = QtWidgets.QLabel(""); self.status.setObjectName("meta")
        top.addWidget(self.scan_btn); top.addWidget(self.ask_visa)
        top.addWidget(self.run_probes); top.addWidget(self.all_usb)
        top.addStretch(1); top.addWidget(self.status)
        lay.addLayout(top)

        self.table = QtWidgets.QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(2, QtWidgets.QHeaderView.Stretch)
        hh.setSectionResizeMode(3, QtWidgets.QHeaderView.Stretch)   # long: full text in the tooltip
        self.table.itemSelectionChanged.connect(self._selected)
        lay.addWidget(self.table, 1)

        self.notes = QtWidgets.QLabel(""); self.notes.setWordWrap(True)
        self.notes.setStyleSheet(f"color:{C['accent_hi']};")
        self.notes.hide()
        lay.addWidget(self.notes)

        act = QtWidgets.QHBoxLayout()
        self.use_btn = QtWidgets.QToolButton(); self.use_btn.setText("Use for module…")
        self.use_btn.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        self.use_btn.setMenu(QtWidgets.QMenu(self.use_btn))
        self.use_btn.setToolTip("Remember this address for a module on this PC: its service "
                                "gets it at the next start in real-hardware mode. A device "
                                "only a vendor library knows (a Kinesis serial, Dev1) is "
                                "offered to the module that found it.")
        self.copy_btn = QtWidgets.QPushButton("Copy address")
        self.copy_btn.clicked.connect(self._copy)
        self.baud = QtWidgets.QComboBox()
        self.baud.addItems(["9600", "19200", "38400", "57600", "115200"])
        self.baud.setToolTip("baud rate for 'Ask this port' (8 data bits, no parity, 1 stop bit)")
        self.ask_btn = QtWidgets.QPushButton("Ask this port")
        self.ask_btn.setToolTip("Send *IDN? to the selected COM port and read one line. "
                                "Only do this when you know what is connected: some "
                                "devices do not like unexpected bytes.")
        self.ask_btn.clicked.connect(self._ask_port)
        act.addWidget(self.use_btn); act.addWidget(self.copy_btn)
        act.addSpacing(16); act.addWidget(self.baud); act.addWidget(self.ask_btn)
        act.addStretch(1)
        self.manual = QtWidgets.QLineEdit()
        self.manual.setPlaceholderText("IP, IP:port or VISA address (an instrument that "
                                       "does not announce itself)")
        self.manual.setMinimumWidth(320)
        self.manual.returnPressed.connect(self._test_manual)
        test = QtWidgets.QPushButton("Test"); test.clicked.connect(self._test_manual)
        act.addWidget(self.manual); act.addWidget(test)
        lay.addLayout(act)

        self._done.connect(self._show)
        self._asked.connect(self._show_one)
        self._selected()

    # ---- scanning (in a thread) ------------------------------------------------

    def scan(self):
        self.scan_btn.setEnabled(False)
        self.status.setText("scanning… (an absent GPIB address takes a second, "
                            "a module probe a few)")
        ask = self.ask_visa.isChecked()
        probes = self.run_probes.isChecked()
        # an instance shares its module's folder and probe: probe it once
        modules = [m for m in self.modules if not m.instance]

        def run():
            # VISA + COM in this thread, the list-only sources (probes, USB
            # list) in a second one: they wait on different things
            vendor: dict = {}

            def other():
                try:
                    vendor["r"] = finder.scan_vendor(modules, probes=probes,
                                                     python_for=finder.module_python)
                except Exception as exc:
                    vendor["r"] = ([], [f"vendor scan failed: {exc}"])
            t = threading.Thread(target=other, daemon=True, name="instrument-vendor")
            t.start()
            try:
                rows, notes = finder.scan(ask_visa=ask)
            except Exception as exc:              # never take the launcher down
                rows, notes = [], [f"scan failed: {exc}"]
            t.join(finder.PROBE_TIMEOUT_S + 30)
            extra, more = vendor.get("r", ([], ["the vendor scan did not finish"]))
            try:
                rows = finder.merge(rows, extra)
            except Exception as exc:
                more = more + [f"merge failed: {exc}"]
            self._done.emit((rows, list(notes) + list(more)))
        threading.Thread(target=run, daemon=True, name="instrument-scan").start()

    def _show(self, result):
        rows, notes = result
        self.rows = list(rows)
        self._fill()
        self.scan_btn.setEnabled(True)
        n_held = sum(bool(f.held_by) for f in self.shown)
        hidden = len(self.rows) - len(self.shown)
        self.status.setText(f"{len(self.shown)} found" + (f", {n_held} in use" if n_held else "")
                            + (f", {hidden} other USB device(s) hidden" if hidden else ""))
        self.notes.setText("\n".join(notes)); self.notes.setVisible(bool(notes))
        for n in notes:
            self.log(f"instruments: {n}", "warn")

    def _show_one(self, f):
        """The answer to a click (Ask this port / Test): update or add its row."""
        for i, old in enumerate(self.rows):
            if old.key == f.key and old.bus == f.bus:
                f.aliases = old.aliases
                if not f.detail:
                    f.detail = old.detail
                if f.error and not f.identity:
                    f.identity = old.identity
                self.rows[i] = f
                break
        else:
            self.rows.append(f)
        self._fill()
        self.status.setText(f"{f.address}: " + (f.identity or f.error or "no answer"))

    def _module_label(self, key: str) -> str:
        """The suggested module as the cards name it ("Inertia stage 3D [kim]")."""
        if not key:
            return ""
        spec = next((m for m in self.modules if m.key == key), None)
        return f"{spec.name} [{key}]" if spec is not None else f"{key} (not installed)"

    def _fill(self):
        # an unrecognised USB device (keyboard, webcam ...) only on request
        self.shown = [f for f in self.rows if f.known or self.all_usb.isChecked()]
        self.table.setRowCount(len(self.shown))
        for r, f in enumerate(self.shown):
            who = f.identity or (f"({f.error})" if f.error else "")
            detail = f.detail + (("; VISA: " + ", ".join(f.aliases)) if f.aliases else "")
            cells = (self.BUS_LABEL.get(f.bus, f.bus.upper()), f.address, who, detail,
                     f.source, self._module_label(f.suggest), f.held_by)
            for c, text in enumerate(cells):
                item = QtWidgets.QTableWidgetItem(text)
                if c == 2 and ((f.error and not f.identity) or not f.known):
                    item.setForeground(QtGui.QColor(C["muted"]))
                if c == 6 and f.held_by:
                    item.setForeground(QtGui.QColor(C["accent_hi"]))
                if c == 3:
                    item.setToolTip(detail)
                self.table.setItem(r, c, item)
        self._selected()

    # ---- the selected row ------------------------------------------------------

    def current(self):
        r = self.table.currentRow()
        return self.shown[r] if 0 <= r < len(self.shown) and self.table.selectedItems() else None

    def _selected(self):
        f = self.current()
        self.copy_btn.setEnabled(f is not None)
        self.ask_btn.setEnabled(f is not None and f.bus == "serial" and not f.held_by)
        menu = self.use_btn.menu(); menu.clear()
        fits = finder.modules_for(f, self.modules) if f is not None else []
        for spec, address in fits:
            now = f"  (now: {spec.address})" if spec.address else ""
            a = menu.addAction(f"{spec.name} [{spec.id}]: {address}{now}")
            a.triggered.connect(lambda _=False, s=spec, ad=address: self.use_for(s, ad))
        self.use_btn.setEnabled(bool(fits))

    def use_for(self, spec: ModuleSpec, address: str):
        # by id: an instance ("scope#dwf") opens its OWN instrument
        set_address(spec.id, address, ROOT)
        spec.address = address
        self.log(f"[{spec.id}] instrument address on this PC: {address} -- used when the "
                 f"service starts with 'real' ticked ({spec.address_arg} {address})")
        self.status.setText(f"{spec.id} -> {address}")
        self._selected()

    def _copy(self):
        f = self.current()
        if f is not None:
            QtWidgets.QApplication.clipboard().setText(f.address)
            self.status.setText(f"copied {f.address}")

    def _ask_port(self):
        f = self.current()
        if f is None or f.bus != "serial":
            return
        port, baud = f.address, int(self.baud.currentText())
        self.status.setText(f"asking {port} at {baud} baud…")

        def run():
            try:
                self._asked.emit(finder.ask_serial(port, baud=baud))
            except Exception as exc:
                self._asked.emit(finder.Found(address=port, bus="serial", error=str(exc)))
        threading.Thread(target=run, daemon=True, name="instrument-ask").start()

    def _test_manual(self):
        text = self.manual.text().strip()
        if not text:
            return
        self.status.setText(f"asking {text}…")

        def run():
            try:
                self._asked.emit(finder.ask_address(text))
            except Exception as exc:
                self._asked.emit(finder.Found(address=text, bus=finder.bus_of(text),
                                              error=str(exc)))
        threading.Thread(target=run, daemon=True, name="instrument-test").start()


class AddRemoteDialog(QtWidgets.QDialog):
    """Add a service that runs on another PC.

    "Test connection" asks the service to `describe` itself, which tells us
    what KIND of module it is -- and so which icon, description and GUI of the
    same module on this PC belong to it. If the other PC is off right now, the
    type can still be chosen by hand.

    The question is also asked BY ITSELF a moment after host or port was
    typed (Lukas 2026-10-06: "simply fill ip and ports and it would identify
    the module itself"), in a thread: a switched-off PC makes the ask wait
    for its timeout, and the dialog must not freeze meanwhile.
    """

    #: (manifest or None, host, port) from the asking thread
    _answered = QtCore.Signal(object, str, int)
    #: ms after the last keystroke before asking by itself
    AUTO_ASK_MS = 700

    def __init__(self, local_modules: list[ModuleSpec], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Add a remote service")
        self.setMinimumWidth(460)
        # module TYPES: the modules themselves, never a remote copy or an instance
        local_modules = [m for m in local_modules if not m.remote and not m.instance]
        self.local = {m.key: m for m in local_modules}
        form = QtWidgets.QFormLayout(self)

        self.host = QtWidgets.QLineEdit(); self.host.setPlaceholderText("e.g. 192.168.1.20 or lab2-pc")
        self.cmd = QtWidgets.QSpinBox(); self.cmd.setRange(1024, 65535); self.cmd.setValue(5555)
        self.pub = QtWidgets.QSpinBox(); self.pub.setRange(1024, 65535); self.pub.setValue(5556)
        self._pub_follows = True
        self.cmd.valueChanged.connect(lambda v: self._pub_follows and self.pub.setValue(min(65535, v + 1)))
        self.pub.editingFinished.connect(lambda: setattr(self, "_pub_follows", False))
        self.kind = QtWidgets.QComboBox()
        for m in sorted(local_modules, key=lambda m: m.order):
            self.kind.addItem(f"{m.name}  ({m.key})", m.key)
        self.name = QtWidgets.QLineEdit(); self.name.setPlaceholderText("optional, e.g. Lock-in (lab 2)")

        test = QtWidgets.QPushButton("Test connection")
        test.clicked.connect(self._test)
        self._asking: tuple[str, int] | None = None   # what the thread is asking now
        self._name_auto = ""                          # a name WE filled in (replaceable)
        self._answered.connect(self._on_answer)
        self._auto = QtCore.QTimer(self); self._auto.setSingleShot(True)
        self._auto.setInterval(self.AUTO_ASK_MS)
        self._auto.timeout.connect(self._test)
        self.host.textEdited.connect(lambda *_: self._auto.start())
        self.cmd.valueChanged.connect(lambda *_: self._auto.start())
        self.result = QtWidgets.QLabel("Not tested yet."); self.result.setWordWrap(True)
        self.result.setObjectName("meta")

        form.addRow("host", self.host)
        form.addRow("command port", self.cmd)
        form.addRow("status port", self.pub)
        form.addRow("module type", self.kind)
        form.addRow("name", self.name)
        # the button on its own row and the message under it, full width: a
        # word-wrapping label beside a button in a form row is not given the
        # height of its second and third lines, and was cut off (2026-10-06)
        form.addRow(test)
        form.addRow(self.result)
        self.error = QtWidgets.QLabel(""); self.error.setWordWrap(True)
        self.error.setStyleSheet(f"color:{C['danger']};")
        form.addRow(self.error)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        form.addRow(bb)
        self.added_id: str | None = None

    def _test(self):
        """Ask host:port what it is, in a thread; _on_answer gets the reply."""
        self._auto.stop()
        host, port = self.host.text().strip(), self.cmd.value()
        if not host:
            self.result.setText("Type a host first.")
            return
        if self._asking == (host, port):
            return                               # already asking exactly this
        self._asking = (host, port)
        self.result.setText(f"Asking {host}:{port} what it is ...")

        def ask():
            try:
                manifest = fetch_describe(host, port)
            except Exception:
                manifest = None
            self._answered.emit(manifest, host, port)
        threading.Thread(target=ask, daemon=True, name="add-remote-ask").start()

    def _on_answer(self, manifest, host: str, port: int):
        if self._asking == (host, port):
            self._asking = None
        if (host, port) != (self.host.text().strip(), self.cmd.value()):
            return                               # typed on meanwhile: a stale answer
        if not manifest:
            self.result.setText(f"No answer from {host}:{self.cmd.value()}. Is the service "
                                f"running and the port open in that PC's firewall? You can "
                                f"still add it: choose the module type by hand.")
            return
        key = manifest.get("module", "")
        n = len(manifest.get("parameters", []))
        idx = self.kind.findData(key)
        if idx < 0:
            self.kind.addItem(f"{manifest.get('label', key)}  ({key}, not installed here)", key)
            idx = self.kind.count() - 1
        self.kind.setCurrentIndex(idx)
        self.result.setText(f"Found '{manifest.get('label', key)}' (module {key}), "
                            f"{n} variables.")
        self._manifest = manifest
        # a name to start from, unless one was typed: "<module> (<host>)"
        if not self.name.text().strip() or self.name.text() == self._name_auto:
            self._name_auto = f"{manifest.get('label') or key} ({host})"
            self.name.setText(self._name_auto)

    def _ok(self):
        key = self.kind.currentData()
        if not key:
            self.error.setText("Choose the module type.")
            return
        try:
            self.added_id = add_remote(self.host.text().strip(), self.cmd.value(),
                                       self.pub.value(), key, name=self.name.text().strip(),
                                       root=ROOT)
        except ValueError as exc:
            self.error.setText(str(exc))
            return
        manifest = getattr(self, "_manifest", None)
        if manifest:
            save_cached_describe(self.added_id, manifest)
        self.accept()


class AddInstanceDialog(QtWidgets.QDialog):
    """Add another copy (an INSTANCE) of a local module on this PC.

    Example: the scope module runs for the Siglent on 5633/5634; an instance
    "dwf" on 5635/5636 with the extra arguments `--driver dwf` runs for an
    Analog Discovery 2 at the same time. Saved in suite_local.json
    (modules.<key>.instances); see suite_common.modules.add_instance.

    Nothing here checks that the two copies open DIFFERENT instruments: the
    address lock does that when a real backend opens (hwlock, gotcha #37) --
    the second one is refused and its card says who holds the address.

    With `edit` (an instance's spec) the same dialog EDITS that instance: its
    extra arguments and its settings file (2026-12-09: before, a settings file
    could only be named when the instance was added). The name stays; the
    ports have their own button on the card.
    """

    def __init__(self, base: ModuleSpec, modules: list[ModuleSpec], parent=None,
                 edit: ModuleSpec | None = None):
        super().__init__(parent)
        self.base, self.modules, self.edit = base, list(modules), edit
        self.setWindowTitle(f"Edit instance - {edit.name}" if edit is not None
                            else f"Add an instance - {base.name}")
        self.setMinimumWidth(480)
        form = QtWidgets.QFormLayout(self)
        self.name = QtWidgets.QLineEdit()
        self.name.setPlaceholderText(f"e.g. dwf, b, lab2  (parameters become {base.key}_<name>.*)")
        # the first free pair in this PC's port range (suite_common.claim_ports)
        cmd, pub = free_port_pair(self.modules, ROOT)
        self.cmd = QtWidgets.QSpinBox(); self.cmd.setRange(1024, 65535); self.cmd.setValue(cmd)
        self.pub = QtWidgets.QSpinBox(); self.pub.setRange(1024, 65535); self.pub.setValue(pub)
        self._pub_follows = True
        self.cmd.valueChanged.connect(
            lambda v: self._pub_follows and self.pub.setValue(min(65535, v + 1)))
        self.pub.editingFinished.connect(lambda: setattr(self, "_pub_follows", False))
        self.args = QtWidgets.QLineEdit()
        self.args.setPlaceholderText("extra service arguments, e.g. --driver dwf")
        self.config = QtWidgets.QLineEdit()
        self.config_ok = takes_config(base)
        if self.config_ok:
            self.config.setPlaceholderText(f"optional, e.g. {base.key}-b.ini "
                                           f"(in the module folder; passed as --config)")
        else:
            self.config.setPlaceholderText("this module's service takes no --config")
            self.config.setEnabled(False)
        form.addRow("instance name", self.name)
        if edit is None:
            form.addRow("command port (REQ/REP)", self.cmd)
            form.addRow("status port (PUB/SUB)", self.pub)
        form.addRow("extra arguments", self.args)
        form.addRow("settings file", self.config)
        if edit is not None:
            self.name.setText(split_id(edit.id)[1] or edit.name)
            self.name.setReadOnly(True)
            self.args.setText(args_text(edit.extra_args))
            self.config.setText(edit.config or "")
            text = (f"Changes take effect at the next start of its service. An empty "
                    f"settings file means the module's own {base.key}.ini (in its "
                    f"folder, if there is one). The ports: the card's Ports button. "
                    f"Saved on this PC only ({LOCAL_FILE}).")
        else:
            text = (f"A second {base.name} service on this PC, with its own card, ports and "
                    f"real/sim switch. The extra arguments go to its service after the "
                    f"launcher's own ({', '.join(RESERVED_ARGS)} are set by the launcher). "
                    f"Without a settings file it reads the module's own {base.key}.ini. "
                    f"Two copies cannot open the same instrument: the second is refused its "
                    f"address. Saved on this PC only ({LOCAL_FILE}).")
        hint = QtWidgets.QLabel(text)
        hint.setWordWrap(True); hint.setObjectName("meta")
        form.addRow(hint)
        self.error = QtWidgets.QLabel(""); self.error.setWordWrap(True)
        self.error.setStyleSheet(f"color:{C['danger']};")
        form.addRow(self.error)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok
                                        | QtWidgets.QDialogButtonBox.Cancel)
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        form.addRow(bb)
        self.added_id: str | None = None

    def _ok(self):
        name = self.name.text().strip()
        cmd, pub = self.cmd.value(), self.pub.value()
        try:
            args = parse_args_text(self.args.text())
        except ValueError as exc:
            self.error.setText(str(exc))
            return
        if self.edit is not None:
            try:
                ok = update_instance(self.edit.id, args=args,
                                     config=self.config.text().strip() if self.config_ok else None,
                                     root=ROOT)
            except ValueError as exc:
                self.error.setText(str(exc))
                return
            if not ok:
                self.error.setText(f"{self.edit.id} is no longer in this PC's list")
                return
            self.added_id = self.edit.id
            self.accept()
            return
        if name and cmd != pub:
            # the same clash check as the Ports dialog, before anything is saved
            probe_spec = ModuleSpec(id=f"{self.base.key}#{name}", key=self.base.key,
                                    name=name, cmd=cmd, pub=pub)
            clashes = [c for c in port_conflicts([probe_spec] + self.modules)
                       if probe_spec.id in c]
            if clashes:
                self.error.setText("; ".join(clashes))
                return
        try:
            self.added_id = add_instance(
                self.base.key, name, cmd, pub, args=args,
                config=self.config.text().strip() if self.config_ok else "", root=ROOT)
        except ValueError as exc:
            self.error.setText(str(exc))
            return
        self.accept()


def takes_config(spec: ModuleSpec) -> bool:
    """Does the module's service script accept --config? (39 of 40 do.) Read
    from the script's text: the launcher never imports a module."""
    try:
        return '"--config"' in (spec.dir / spec.service).read_text("utf-8", errors="replace")
    except (OSError, TypeError):
        return False


class ProfileEditor(QtWidgets.QDialog):
    """Create / rename / delete profiles and toggle their members.

    Works on a private COPY; the caller reads it back only if accepted.
    """

    def __init__(self, profiles: list[dict], modules: list[ModuleSpec], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Edit profiles")
        self.resize(760, 560)
        self.profiles = [dict(name=p["name"], members=list(p["members"])) for p in profiles]
        self.modules = modules

        outer = QtWidgets.QVBoxLayout(self)
        body = QtWidgets.QHBoxLayout(); outer.addLayout(body, 1)

        left = QtWidgets.QVBoxLayout()
        left.addWidget(QtWidgets.QLabel("Profiles"))
        self.list = QtWidgets.QListWidget()
        self.list.currentRowChanged.connect(self._load_members)
        left.addWidget(self.list, 1)
        lbtns = QtWidgets.QHBoxLayout()
        for text, slot in (("Add", self._add), ("Rename", self._rename), ("Remove", self._remove)):
            b = QtWidgets.QPushButton(text); b.clicked.connect(slot); lbtns.addWidget(b)
        left.addLayout(lbtns)
        body.addLayout(left, 1)

        right = QtWidgets.QVBoxLayout()
        right.addWidget(QtWidgets.QLabel("Members"))
        # The member checkboxes sit in a scroll area: with 50+ modules and
        # instances the list is taller than the screen, and without one the
        # dialog grew past the bottom edge and the Save button was out of reach.
        self.checks: dict[str, QtWidgets.QCheckBox] = {}
        members_box = QtWidgets.QWidget()
        members_lay = QtWidgets.QVBoxLayout(members_box)
        members_lay.setContentsMargins(0, 0, 6, 0)    # room for the scroll bar
        for m in modules:
            where = f"remote {m.host}" if m.remote else (m.dir.name if m.dir else "")
            if m.instance:
                where += f"  ·  instance, ports {m.cmd}/{m.pub}"
            cb = QtWidgets.QCheckBox(f"{m.name}  ·  {where}")
            cb.toggled.connect(lambda on, k=m.id: self._toggle_member(k, on))
            self.checks[m.id] = cb
            members_lay.addWidget(cb)
        members_lay.addStretch(1)
        self.members_scroll = QtWidgets.QScrollArea()
        self.members_scroll.setWidgetResizable(True)
        self.members_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.members_scroll.setWidget(members_box)
        right.addWidget(self.members_scroll, 1)
        # Members that are not installed on this PC have no checkbox; list them
        # greyed so a profile from another PC shows what it would also start.
        self.missing_label = QtWidgets.QLabel("")
        self.missing_label.setWordWrap(True)
        self.missing_label.setEnabled(False)          # the palette's greyed text
        right.addWidget(self.missing_label)
        body.addLayout(right, 2)

        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Save | QtWidgets.QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept); bb.rejected.connect(self.reject)
        outer.addWidget(bb)

        self._reload_list()
        if self.profiles:
            self.list.setCurrentRow(0)
        else:
            self._set_checks_enabled(False)

    def _current(self) -> dict | None:
        row = self.list.currentRow()
        return self.profiles[row] if 0 <= row < len(self.profiles) else None

    def _reload_list(self):
        self.list.blockSignals(True)
        self.list.clear()
        for p in self.profiles:
            self.list.addItem(f"{p['name']}  ({len(p['members'])})")
        self.list.blockSignals(False)

    def _set_checks_enabled(self, on: bool):
        for cb in self.checks.values():
            cb.setEnabled(on)

    def _load_members(self, _row: int):
        prof = self._current()
        self._set_checks_enabled(prof is not None)
        members = set(prof["members"]) if prof else set()
        for mid, cb in self.checks.items():
            cb.blockSignals(True)
            cb.setChecked(mid in members)
            cb.blockSignals(False)
        missing = [k for k in (prof["members"] if prof else []) if k not in self.checks]
        self.missing_label.setText(
            "Not on this PC (kept, skipped when started): " + ", ".join(missing)
            if missing else "")

    def _toggle_member(self, mid: str, on: bool):
        prof = self._current()
        if prof is None:
            return
        if on and mid not in prof["members"]:
            prof["members"].append(mid)
        elif not on and mid in prof["members"]:
            prof["members"].remove(mid)
        row = self.list.currentRow()
        if 0 <= row < self.list.count():
            self.list.item(row).setText(f"{prof['name']}  ({len(prof['members'])})")

    def _add(self):
        name, ok = QtWidgets.QInputDialog.getText(self, "New profile", "Name:")
        name = name.strip()
        if ok and name and name != FULL_SUITE:
            self.profiles.append(dict(name=name, members=[]))
            self._reload_list()
            self.list.setCurrentRow(len(self.profiles) - 1)

    def _rename(self):
        prof = self._current()
        if prof is None:
            return
        name, ok = QtWidgets.QInputDialog.getText(self, "Rename profile", "Name:", text=prof["name"])
        name = name.strip()
        if ok and name and name != FULL_SUITE:
            prof["name"] = name
            row = self.list.currentRow()
            self._reload_list()
            self.list.setCurrentRow(row)

    def _remove(self):
        row = self.list.currentRow()
        if 0 <= row < len(self.profiles):
            del self.profiles[row]
            self._reload_list()
            if self.profiles:
                self.list.setCurrentRow(min(row, len(self.profiles) - 1))
            else:
                self._load_members(-1)

    def result_profiles(self) -> list[dict]:
        return self.profiles


# ──────────────────────────────── add module ───────────────────────────────

class AddModuleDialog(QtWidgets.QDialog):
    """Install modules from a folder, a module pack (.zip) or the ONLINE catalog.

    Online = the catalog.json of the newest GitHub release (tools/release_modules.py),
    or of a mirror of one (a copied release folder on a share). Nothing is
    downloaded until Install; every download is checked against the SHA-256 the
    catalog lists, then installed through the same path as a local pack.

    Pick a source, see what is in it -- what each module is FOR, and what
    installing it would do here (new / update / conflict) -- tick, Install. The
    code is copied at once; the Python environment is then built in the
    background, OFFLINE when the pack carries its packages (tools/pack_module.py
    --wheels), otherwise online with uv sync. The logic is all in
    suite_common.catalog; this dialog only shows it and runs the commands.

    An update never overwrites the rig's .ini / calibration files, and a new
    module whose ports are taken here gets a free pair on this PC.
    """

    installed = QtCore.Signal()                 # the launcher rescans on this
    # from worker threads (queued onto the GUI thread by Qt)
    _fetched = QtCore.Signal(object, str)        # catalog | None, error text
    _dl_note = QtCore.Signal(str)
    _dl_done = QtCore.Signal(object, object)     # [(key, zip path)], [errors]
    _git_done = QtCore.Signal(object, str)       # [InstallPlan], error text

    ACTION_TEXT = {"new": "new", "update": "update", "conflict": "cannot install",
                   "same": "already here"}

    def __init__(self, root: Path, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Add module")
        self.resize(900, 620)
        self.root = Path(root)
        self.source: ModuleSource | None = None
        self.plans: list[InstallPlan] = []
        self._queue: list = []                  # env build steps still to run
        self._proc: QtCore.QProcess | None = None
        self._failed: list[str] = []
        self.catalog: dict | None = None         # online mode when set
        self._busy_net = False                   # fetching or downloading
        self._cancel = False
        self._dl_tmp: tempfile.TemporaryDirectory | None = None
        self._fetched.connect(self._on_fetched)
        self._dl_note.connect(self.say)
        self._dl_done.connect(self._on_downloaded)
        self._git_done.connect(self._on_git_done)
        # "from this repository": a slim git copy (tools/pick_modules.py) takes
        # more of the suite's modules with git, so `git pull` keeps updating
        # them -- a copied pack inside a git copy would be outside git's view
        self.repo = False

        v = QtWidgets.QVBoxLayout(self)
        src_row = QtWidgets.QHBoxLayout()
        b_dir = QtWidgets.QPushButton("From folder…")
        b_dir.setToolTip("A module folder, or a folder of module folders")
        b_dir.clicked.connect(self._pick_folder)
        b_zip = QtWidgets.QPushButton("From module pack (.zip)…")
        b_zip.setToolTip("Made with tools/pack_module.py -- with --wheels it installs "
                         "without internet")
        b_zip.clicked.connect(self._pick_zip)
        b_web = QtWidgets.QPushButton("From online catalog…")
        b_web.setToolTip("The newest published release on GitHub, or a mirror of one")
        b_web.clicked.connect(self._pick_online)
        src_row.addWidget(b_dir); src_row.addWidget(b_zip); src_row.addWidget(b_web)
        self.b_git = QtWidgets.QPushButton("From this repository (git)…")
        self.b_git.setToolTip("This PC has a slim git copy of the suite (only some "
                              "modules): fetch more of them with git, so 'git pull' "
                              "updates them too (tools/pick_modules.py)")
        self.b_git.clicked.connect(self.open_repo)
        self.b_git.setVisible(slim.is_slim(self.root))
        src_row.addWidget(self.b_git)
        self.src_lbl = QtWidgets.QLabel("Choose where the modules come from.")
        self.src_lbl.setObjectName("meta"); self.src_lbl.setWordWrap(True)
        src_row.addWidget(self.src_lbl, 1)
        v.addLayout(src_row)

        flt = QtWidgets.QHBoxLayout()
        flt.addWidget(QtWidgets.QLabel("What do you need?"))
        self.cat_combo = QtWidgets.QComboBox()
        self.cat_combo.addItem("Anything", "")
        for key, (label, hint) in CATEGORIES.items():
            self.cat_combo.addItem(label, key)
            self.cat_combo.setItemData(self.cat_combo.count() - 1, hint, QtCore.Qt.ToolTipRole)
        self.cat_combo.currentIndexChanged.connect(self._fill)
        flt.addWidget(self.cat_combo)
        self.search = QtWidgets.QLineEdit()
        self.search.setPlaceholderText("search: lock-in, Thorlabs, RF…")
        self.search.textChanged.connect(self._fill)
        flt.addWidget(self.search, 1)
        v.addLayout(flt)

        self.tree = QtWidgets.QTreeWidget()
        self.tree.setHeaderLabels(["Module", "Function", "On this PC", "Description"])
        self.tree.setRootIsDecorated(False)
        self.tree.setIconSize(QtCore.QSize(28, 28))
        self.tree.itemChanged.connect(lambda *_: self._sync_buttons())
        v.addWidget(self.tree, 3)

        self.problems = QtWidgets.QLabel(); self.problems.setWordWrap(True)
        self.problems.setStyleSheet(f"color:{C['danger']};"); self.problems.hide()
        v.addWidget(self.problems)

        self.pkg_box = QtWidgets.QCheckBox(
            "Download the Python packages too (for a PC that cannot reach PyPI)")
        self.pkg_box.setToolTip("Downloads the '-offline' packs: much larger (PySide6 is "
                                "~250 MB), but the environment then builds with no internet")
        self.pkg_box.toggled.connect(lambda *_: self._sync_buttons())
        self.pkg_box.hide()
        v.addWidget(self.pkg_box)
        self.build_box = QtWidgets.QCheckBox("Build the Python environment now")
        self.build_box.setChecked(True)
        v.addWidget(self.build_box)
        self.build_lbl = QtWidgets.QLabel(); self.build_lbl.setObjectName("meta")
        self.build_lbl.setWordWrap(True)
        v.addWidget(self.build_lbl)
        # Security review 2026-11-26: a module is a PROGRAM -- installing it
        # (building its environment) already runs code from it. Say so here.
        trust = QtWidgets.QLabel(
            "A module is a program: building its environment and starting it run "
            "its code on this PC. Install modules only from a source you trust (the "
            "official release, or a pack from a colleague you know).")
        trust.setObjectName("meta"); trust.setWordWrap(True)
        v.addWidget(trust)

        self.logbox = QtWidgets.QPlainTextEdit(); self.logbox.setReadOnly(True)
        v.addWidget(self.logbox, 2)

        bb = QtWidgets.QHBoxLayout(); bb.addStretch(1)
        self.btn_install = QtWidgets.QPushButton("Install"); self.btn_install.setObjectName("primary")
        self.btn_install.clicked.connect(self.install_checked)
        self.btn_close = QtWidgets.QPushButton("Close"); self.btn_close.clicked.connect(self.close)
        bb.addWidget(self.btn_install); bb.addWidget(self.btn_close)
        v.addLayout(bb)
        self._sync_buttons()

    # ---- source -----------------------------------------------------------
    def _pick_folder(self):
        d = QtWidgets.QFileDialog.getExistingDirectory(self, "Folder with modules", str(Path.home()))
        if d:
            self.open_source(d)

    def _pick_zip(self):
        f, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Module pack", str(Path.home()),
                                                     "Module pack (*.zip)")
        if f:
            self.open_source(f)

    def _pick_online(self):
        url = get_setting("catalog_url", DEFAULT_CATALOG_URL, self.root)
        url, ok = QtWidgets.QInputDialog.getText(
            self, "Online catalog", "Catalog address (a GitHub release, or a mirror's "
            "catalog.json -- a URL or a path on a share):",
            QtWidgets.QLineEdit.Normal, url)
        if ok and url.strip():
            url = url.strip()
            # remembered on this PC only when it is not the default
            set_setting("catalog_url", None if url == DEFAULT_CATALOG_URL else url, self.root)
            self.open_catalog(url)

    def open_catalog(self, url: str) -> None:
        """Fetch a catalog in the background (a slow network must not freeze
        the launcher); the list fills when it arrives."""
        if self._busy_net:
            return
        self._busy_net = True
        self._sync_buttons()
        self.src_lbl.setText(f"fetching {url} …")

        def work():
            try:
                self._fetched.emit(fetch_catalog(url), "")
            except CatalogError as exc:
                self._fetched.emit(None, str(exc))
        threading.Thread(target=work, daemon=True).start()

    def _on_fetched(self, doc, error: str) -> None:
        self._busy_net = False
        if doc is None:
            self.src_lbl.setText("online catalog: not available")
            self.problems.setText(error)
            self.problems.show()
            self._sync_buttons()
            return
        if self.source is not None:
            self.source.close()
            self.source = None
        self.repo = False
        self.catalog = doc
        entries = [e for e in doc.get("modules", []) if e.get("downloads")]
        self.plans = self._sorted(plan_install([self._online_spec(e) for e in entries],
                                               self.root))
        self.src_lbl.setText(f"online  ·  {doc.get('release', '?')}  ·  "
                             f"{len(entries)} modules  ·  {doc['_url']}")
        self.problems.hide()
        self.pkg_box.setVisible(any("offline" in e["downloads"] for e in entries))
        self._fill()

    @staticmethod
    def _online_spec(entry: dict) -> ModuleSpec:
        """spec_from_entry + the icon the release catalog carries inline."""
        spec = spec_from_entry(entry)
        svg = entry.get("icon_svg")
        if svg:
            d = Path(tempfile.gettempdir()) / "aaltoflow_icons"
            d.mkdir(exist_ok=True)
            f = d / f"{spec.key}.svg"
            f.write_text(svg, encoding="utf-8")
            spec.icon = f
        return spec

    def _entry(self, key: str) -> dict:
        return next(e for e in self.catalog["modules"] if e["key"] == key)

    def _kind(self, key: str) -> str:
        dls = self._entry(key)["downloads"]
        return "offline" if self.pkg_box.isChecked() and "offline" in dls else "code"

    def open_repo(self) -> None:
        """The suite's modules from this git copy's own catalog.json: the ones
        not checked out can be added (git sparse-checkout), nothing is copied."""
        if self.source is not None:
            self.source.close()
            self.source = None
        self.catalog, self.repo = None, True
        self.pkg_box.hide()
        try:
            entries = slim.catalog_modules(self.root)
            here = slim.present(self.root)
        except slim.SlimError as exc:
            self.plans = []
            self.src_lbl.setText("this repository: cannot read its catalog")
            self.problems.setText(str(exc)); self.problems.show()
            self._fill()
            return
        plans = plan_install([spec_from_entry(e) for e in entries], self.root)
        for p in plans:
            if here.get(p.spec.key):
                p.action, p.reason = "same", "checked out here -- git pull updates it"
        self.plans = self._sorted(plans)
        self.src_lbl.setText(f"this git copy  ·  {sum(here.values())} of {len(entries)} "
                             "modules checked out")
        self.problems.hide()
        self._fill()

    def open_source(self, path) -> None:
        self.catalog = None
        self.repo = False
        self.pkg_box.hide()
        if self.source is not None:
            self.source.close()
        try:
            self.source = ModuleSource(path)
        except (ValueError, OSError) as exc:
            self.source, self.plans = None, []
            self.src_lbl.setText(f"Cannot read {Path(path).name}: {exc}")
            self._fill()
            return
        self.plans = self._sorted(plan_install(self.source.modules, self.root))
        pack = self.source.pack
        where = Path(path).name
        if pack:
            where += (f"  ·  pack of commit {pack.get('commit', '?')}"
                      + ("  ·  carries its packages (offline)" if pack.get("offline") else ""))
        self.src_lbl.setText(where)
        self.problems.setText("\n".join(self.source.problems))
        self.problems.setVisible(bool(self.source.problems))
        self._fill()

    # ---- list -------------------------------------------------------------
    @staticmethod
    def _sorted(plans):
        """Grouped by FUNCTION (the categories' own order), then the suite order:
        shopping for a detector, the detectors sit together."""
        rank = {k: i for i, k in enumerate(CATEGORIES)}
        return sorted(plans, key=lambda p: (rank[p.spec.category], p.spec.order, p.spec.name))

    def _fill(self):
        self.tree.blockSignals(True)
        self.tree.clear()
        shown = search([p.spec for p in self.plans], self.search.text(),
                       self.cat_combo.currentData() or "")
        for plan in self.plans:
            if plan.spec not in shown:
                continue
            m = plan.spec
            action = self.ACTION_TEXT[plan.action]
            it = QtWidgets.QTreeWidgetItem([m.name, CATEGORIES[m.category][0], action,
                                            m.description])
            it.setIcon(0, QtGui.QIcon(module_icon(m, 28)))
            it.setData(0, QtCore.Qt.UserRole, m.key)
            tip = "\n".join(x for x in (
                f"{m.key}  ·  {m.dir.name}  ·  version "
                f"{m.version or module_version(m.dir) or '?'}",
                "tags: " + ", ".join(m.tags) if m.tags else "",
                plan.reason, *plan.notes) if x)
            for c in range(4):
                it.setToolTip(c, tip)
            if plan.installable:
                # A pack or a release holds what you came for: its new modules
                # are pre-ticked. This repository holds EVERY module of the
                # suite -- nothing is ticked, you pick the ones you need.
                it.setCheckState(0, QtCore.Qt.Checked if plan.action == "new"
                                 and not self.repo else QtCore.Qt.Unchecked)
            else:
                it.setDisabled(True)
                it.setForeground(2, QtGui.QColor(C["danger"] if plan.action == "conflict"
                                                 else C["muted"]))
            self.tree.addTopLevelItem(it)
        for c in range(3):
            self.tree.resizeColumnToContents(c)
        self.tree.blockSignals(False)
        self._sync_buttons()

    def checked_keys(self) -> list[str]:
        out = []
        for i in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(i)
            if it.checkState(0) == QtCore.Qt.Checked and not it.isDisabled():
                out.append(it.data(0, QtCore.Qt.UserRole))
        return out

    def set_checked(self, keys) -> None:
        for i in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(i)
            if not it.isDisabled():
                it.setCheckState(0, QtCore.Qt.Checked if it.data(0, QtCore.Qt.UserRole) in keys
                                 else QtCore.Qt.Unchecked)

    @property
    def busy(self) -> bool:
        return self._proc is not None or self._busy_net

    def _sync_buttons(self):
        keys = self.checked_keys()
        self.btn_install.setEnabled(bool(keys) and not self.busy)
        self.btn_close.setEnabled(self._proc is None)   # a download can be cancelled
        if self.repo:
            self.build_lbl.setText(
                "fetched with git from where this copy was cloned; environments: online "
                "with uv sync -- needs PyPI" if keys else "")
            return
        if self.catalog is not None and keys:
            size = sum(self._entry(k)["downloads"][self._kind(k)]["size"] for k in keys)
            if self.pkg_box.isChecked():
                how = "offline, from the downloaded packages"
            elif not self.pkg_box.isHidden():
                how = ("online with uv sync -- needs PyPI; tick the box above if this "
                       "PC cannot reach it")
            else:
                how = ("online with uv sync -- needs PyPI (this release has no offline "
                       "packs; without PyPI, install from a module pack made with --wheels)")
            self.build_lbl.setText(f"download {size / 1e6:.1f} MB; environments: {how}")
            return
        if self.source is None or not keys:
            self.build_lbl.setText("")
            return
        offline = [k for k in keys if self.source.offline_for(k)]
        online = [k for k in keys if k not in offline]
        bits = []
        if offline:
            bits.append(f"{', '.join(offline)}: offline, from the pack's own packages")
        if online:
            bits.append(f"{', '.join(online)}: online with uv sync -- needs internet "
                        "(PyPI). Without it, untick and use Start menu > Rebuild "
                        "Python environments later.")
        self.build_lbl.setText("   ".join(bits))

    # ---- install ----------------------------------------------------------
    def say(self, msg: str) -> None:
        self.logbox.appendPlainText(msg)

    def install_checked(self, build: bool | None = None) -> None:
        """Copy every ticked module, then (optionally) build their environments.
        Online: download first (background), then the same."""
        keys = self.checked_keys()
        if not keys or self.busy:
            return
        self._build = self.build_box.isChecked() if build is None else build
        if self.repo:
            self._git_add(keys)
            return
        if self.catalog is not None:
            self._download(keys)
            return
        if self.source is None:
            return
        done = self._install_from(self.source, keys)
        self.plans = self._sorted(plan_install(self.source.modules, self.root))
        self._fill()
        self._after_copy(done)

    def _install_from(self, source: ModuleSource, keys) -> list:
        """Copy the ticked modules of one source; returns [(plan, offline?)]."""
        done = []
        for plan in plan_install(source.modules, self.root):
            if plan.spec.key not in keys:
                continue
            try:
                for line in install(plan, self.root, wheels=source.wheels):
                    self.say(line)
                done.append((plan, source.offline_for(plan.spec.key)))
            except (OSError, ValueError) as exc:
                self.say(f"{plan.spec.key}: FAILED -- {exc}")
        return done

    def _download(self, keys) -> None:
        jobs = []
        for k in keys:
            kind = self._kind(k)
            dl = self._entry(k)["downloads"][kind]
            try:
                # asset_url refuses a file name that is a path or another host
                jobs.append((k, asset_url(self.catalog, dl["file"]), dl))
            except CatalogError as exc:
                self._dl_note.emit(f"{k}: {exc}")
        if not jobs:
            return
        self._dl_tmp = tempfile.TemporaryDirectory(prefix="aaltoflow_dl_")
        tmp = Path(self._dl_tmp.name)
        self._busy_net, self._cancel = True, False
        self._sync_buttons()

        def work():
            got, errors = [], []
            for key, url, dl in jobs:
                self._dl_note.emit(f"downloading {dl['file']} ({dl['size'] / 1e6:.1f} MB)…")
                last = [-1]

                def progress(done, total, last=last):
                    if total:
                        pct = int(100 * done / total) // 25 * 25
                        if pct != last[0] and pct < 100:
                            last[0] = pct
                            self._dl_note.emit(f"   {pct} %")
                try:
                    got.append((key, download(url, tmp / Path(dl["file"]).name, dl["sha256"],
                                              dl["size"], progress,
                                              cancelled=lambda: self._cancel)))
                    self._dl_note.emit(f"   verified (SHA-256)")
                except CatalogError as exc:
                    errors.append(f"{key}: {exc}")
                    if self._cancel:
                        break
            self._dl_done.emit(got, errors)
        threading.Thread(target=work, daemon=True).start()

    def _git_add(self, keys) -> None:
        """git sparse-checkout add, in the background: with a partial clone
        git downloads the module's files now, which can take a while."""
        plans = [p for p in self.plans if p.spec.key in keys and p.installable]
        self._busy_net = True
        self._sync_buttons()
        self.say(f"git: fetching {', '.join(keys)}…")

        def work():
            try:
                slim.choose(self.root, add=keys)
                self._git_done.emit(plans, "")
            except slim.SlimError as exc:
                self._git_done.emit([], str(exc))
        threading.Thread(target=work, daemon=True).start()

    def _on_git_done(self, plans, error: str) -> None:
        self._busy_net = False
        if error:
            self.say(f"git: {error}")
        done = []
        for p in plans:
            if not (p.target / MANIFEST).is_file():
                self.say(f"{p.spec.key}: FAILED -- not in {p.target} after git")
                continue
            self.say(f"{p.spec.key}: checked out into "
                     f"{p.target.relative_to(self.root).as_posix()}")
            done.append((p, False))
        self.open_repo()                 # re-plan against what is now here
        self._after_copy(done)

    def _on_downloaded(self, got, errors) -> None:
        self._busy_net = False
        for e in errors:
            self.say(e)
        done = []
        for key, path in got:
            try:
                with ModuleSource(path) as src:
                    done += self._install_from(src, [key])
            except (ValueError, OSError) as exc:
                self.say(f"{key}: FAILED -- {exc}")
        if self._dl_tmp is not None:
            self._dl_tmp.cleanup()
            self._dl_tmp = None
        if self.catalog is not None:
            self._on_fetched(self.catalog, "")   # re-plan against what is now here
        self._after_copy(done)

    def _after_copy(self, done: list) -> None:
        """Rescan, then build the environments of what was copied."""
        build = getattr(self, "_build", True)
        self._sync_buttons()
        self.installed.emit()
        if not build or not done:
            if done:
                self.say("copied. Build the environment later: Start menu > Rebuild "
                         "Python environments (or uv sync in the module folder).")
            return
        uv = find_uv()
        if uv is None:
            self.say("uv not found -- cannot build the environment now.")
            return
        self._queue, self._failed = [], []
        for p, offline in done:
            try:
                self._queue += env_steps(p.target, self.root, uv, offline)
            except (FileNotFoundError, ManifestError) as exc:
                self.say(f"{p.spec.key}: {exc}")
        self._next_step()

    def _next_step(self) -> None:
        if not self._queue:
            self._proc = None
            self.say("environments: " + ("FAILED for " + ", ".join(self._failed)
                                         if self._failed else "all built."))
            self._sync_buttons()
            self.installed.emit()                # the card can now start its service
            return
        step = self._queue.pop(0)
        self.say(f"> {step.label}")
        proc = QtCore.QProcess(self)
        proc.setWorkingDirectory(str(step.cwd))
        env = QtCore.QProcessEnvironment.systemEnvironment()
        env.remove("UV_PROJECT_ENVIRONMENT")    # would make every project share one env
        env.insert("NO_COLOR", "1")
        proc.setProcessEnvironment(env)
        proc.setProcessChannelMode(QtCore.QProcess.MergedChannels)
        proc.readyReadStandardOutput.connect(
            lambda pr=proc: self.say(bytes(pr.readAllStandardOutput()).decode(
                "utf-8", "replace").rstrip()))
        proc.finished.connect(lambda code, _st, st=step: self._step_done(st, code))
        self._proc = proc
        self._sync_buttons()
        proc.start(step.argv[0], step.argv[1:])

    def _step_done(self, step, code: int) -> None:
        if code != 0:
            key = step.label.split(":")[0]
            self._failed.append(key)
            self.say(f"{step.label}: exit code {code}")
            self._queue = [s for s in self._queue if not s.label.startswith(key + ":")]
        self._next_step()

    def closeEvent(self, ev):
        if self._proc is not None:
            ev.ignore()                          # never abandon a half-built .venv
            return
        self._cancel = True                      # a running download stops at its next chunk
        if self.source is not None:
            self.source.close()
        super().closeEvent(ev)


# ──────────────────────────────── module card ─────────────────────────────

class ClampLabel(QtWidgets.QLabel):
    """A label that wraps to at most `lines` lines and ends the last one with
    "..." when the text still does not fit; the full text is its tooltip.

    Why (Lukas, 2026-09-29): a plain QLabel asks for the width of its whole
    text, so one long module description pushed the card's buttons out of the
    window. This one never asks for more width than it is given (horizontal
    policy Ignored, a small minimum), and re-wraps whenever it is resized.
    """

    def __init__(self, lines: int = 2, parent=None):
        super().__init__(parent)
        self._full = ""
        self._lines = max(1, int(lines))
        self.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)

    def setText(self, text: str) -> None:            # noqa: N802 (Qt name)
        self._full = text or ""
        self._relayout()

    def text(self) -> str:                             # the FULL text, as set
        return self._full

    def shown_text(self) -> str:
        """What is on screen now (wrapped, maybe elided)."""
        return super().text()

    def minimumSizeHint(self) -> QtCore.QSize:         # noqa: N802
        return QtCore.QSize(40, super().minimumSizeHint().height())

    def resizeEvent(self, event) -> None:              # noqa: N802
        super().resizeEvent(event)
        self._relayout()

    def _relayout(self) -> None:
        fm = self.fontMetrics()
        w = max(20, self.width())
        lines, cur = [], ""
        for word in self._full.split():
            trial = word if not cur else cur + " " + word
            if not cur or fm.horizontalAdvance(trial) <= w:
                cur = trial
            else:
                lines.append(cur)
                cur = word
        if cur:
            lines.append(cur)
        if len(lines) > self._lines:
            rest = " ".join(lines[self._lines - 1:])
            lines = lines[:self._lines - 1] + [rest]
        # a line still too wide (the last one after a cut, or one long word)
        # ends in "..." -- elidedText adds the ellipsis character itself
        lines = [fm.elidedText(l, QtCore.Qt.ElideRight, w) for l in lines]
        shown = "\n".join(lines)
        cut = shown.replace("\n", " ") != " ".join(self._full.split())
        if shown != super().text():
            super().setText(shown)
        self.setToolTip(self._full if cut else "")


def short_address(address: str) -> str:
    """A VISA / serial address short enough for a card: the bus and what tells
    this instrument apart.
        USB0::0x0699::0x0353::C012345::INSTR -> USB ...2345   (serial tail)
        TCPIP0::192.168.1.20::inst0::INSTR   -> TCPIP 192.168.1.20
        GPIB0::6::INSTR                      -> GPIB0::6
        ASRL3::INSTR / COM3                  -> ASRL3 / COM3
    The full address stays in the tooltip."""
    a = str(address or "").strip()
    parts = [x for x in a.split("::") if x]
    if parts and parts[-1].upper() == "INSTR":
        parts = parts[:-1]
    if not parts:
        return a
    bus = parts[0]
    up = bus.upper()
    if up.startswith("USB") and len(parts) >= 4:
        return f"USB …{parts[3][-4:]}"
    if up.startswith("TCPIP") and len(parts) >= 2:
        return f"TCPIP {parts[1]}"
    short = "::".join(parts)
    return short if len(short) <= 18 else short[:8] + "…" + short[-6:]


def _ask_gui_open(parent, name: str) -> str | None:
    """The GUI button pressed while that GUI is already open: "front" (bring
    the open window to the front -- the default, Enter), "new" (open another
    window) or None (Cancel / Esc). A function of its own so tests replace it."""
    box = QtWidgets.QMessageBox(parent)
    box.setIcon(QtWidgets.QMessageBox.Question)
    box.setWindowTitle("GUI already open")
    box.setText(f"The GUI of {name} is already open.")
    box.setInformativeText("Bring it to the front, or open another window? "
                           "A second window talks to the same service.")
    front = box.addButton("Bring to front", QtWidgets.QMessageBox.AcceptRole)
    new = box.addButton("Open another", QtWidgets.QMessageBox.ActionRole)
    box.addButton("Cancel", QtWidgets.QMessageBox.RejectRole)
    box.setDefaultButton(front)
    box.exec()
    clicked = box.clickedButton()
    return "front" if clicked is front else "new" if clicked is new else None


class ModuleCard(QtWidgets.QFrame):
    """One module: identity, live status, actions, and its variables."""

    def __init__(self, spec: ModuleSpec, win: "MainWindow"):
        super().__init__()
        self.spec = spec
        self.win = win
        self.up = False
        self.service_proc: QtCore.QProcess | None = None
        self.gui_procs: list[QtCore.QProcess] = []
        self._stopping = False        # True while WE are killing the service
        self._gui_waiting = False     # True while "GUI" waits for our service's port
        self.manifest: dict | None = None

        self.setObjectName("card")
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(14, 10, 14, 10); outer.setSpacing(6)
        row = QtWidgets.QHBoxLayout(); row.setSpacing(12)
        outer.addLayout(row)

        # Move the card up / down the list, so the modules used most sit at
        # the top. The order is this PC's choice (suite_local.json, see
        # MainWindow.move_card); right-click the card for top / bottom / reset.
        # Only the DISPLAY order changes: services still start in dependency
        # order (start_after), e.g. camera after kim.
        arrows = QtWidgets.QVBoxLayout(); arrows.setSpacing(2)
        self.btn_up = QtWidgets.QToolButton(); self.btn_up.setText("▲")
        self.btn_down = QtWidgets.QToolButton(); self.btn_down.setText("▼")
        self.btn_up.setToolTip("Move this module up (right-click the card: top / bottom / reset)")
        self.btn_down.setToolTip("Move this module down (right-click the card: top / bottom / reset)")
        for b, where in ((self.btn_up, "up"), (self.btn_down, "down")):
            b.setObjectName("move")                 # styled in theme.build_stylesheet
            b.setAutoRaise(True); b.setFixedSize(24, 22)
            b.setCursor(QtCore.Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, w=where: self.win.move_card(self.spec.id, w))
            arrows.addWidget(b)
        row.addLayout(arrows)

        self.icon = QtWidgets.QLabel(); self.icon.setFixedWidth(44)
        row.addWidget(self.icon)

        namebox = QtWidgets.QVBoxLayout(); namebox.setSpacing(1)
        # name and ports on one line, the description on at most two, each
        # ending in "..." when the card is too narrow (full text as tooltip)
        self.name = ClampLabel(1); self.name.setObjectName("name")
        # the name column always keeps room for a readable name (2026-10-07)
        self.name.setMinimumWidth(170)
        self.desc = ClampLabel(2); self.desc.setObjectName("meta")
        self.meta = ClampLabel(1); self.meta.setObjectName("meta")
        # The physical address(es) this service holds ("holds GPIB0::6"), or,
        # in red, why it could not start ("address busy: ... held by clMag").
        self.hw = QtWidgets.QLabel(); self.hw.setObjectName("meta")
        self.hw.setWordWrap(True); self.hw.hide()
        namebox.addWidget(self.name); namebox.addWidget(self.desc); namebox.addWidget(self.meta)
        namebox.addWidget(self.hw)
        row.addLayout(namebox, 1)
        self.holdings: list[dict] = []      # hwlock entries of this service
        self.busy: dict | None = None       # parse_busy() of the last refusal

        self.real_check = QtWidgets.QCheckBox("real")
        self.real_check.setToolTip("On: start the service with --real (drives the instrument).\n"
                                   "Off: simulated backend. Remembered on this PC.")
        self.real_check.clicked.connect(self._real_clicked)     # user clicks only
        # never wider than this: a full VISA address ("USB0::0x0699::0x0353::
        # <serial>::INSTR") squeezed the name column to nothing on a card whose
        # service was down (Lukas 2026-10-07: "too long address"). The label
        # shows short_address(); the tooltip has the whole thing.
        self.real_check.setMaximumWidth(150)
        row.addWidget(self.real_check)

        self.status_dot = QtWidgets.QLabel()
        self.status_txt = QtWidgets.QLabel(); self.status_txt.setObjectName("meta")
        self.status_txt.setFixedWidth(84)
        row.addWidget(self.status_dot); row.addWidget(self.status_txt)

        st = self.style()
        self.btn_service = QtWidgets.QPushButton("  Service"); self.btn_service.setObjectName("primary")
        self.btn_service.setIcon(st.standardIcon(QtWidgets.QStyle.SP_MediaPlay))
        self.btn_service.clicked.connect(self.start_service)
        self.btn_stop = QtWidgets.QPushButton("  Stop"); self.btn_stop.setObjectName("danger")
        self.btn_stop.setIcon(st.standardIcon(QtWidgets.QStyle.SP_MediaStop))
        self.btn_stop.clicked.connect(self.stop_service)
        # RESTART = stop WITHOUT switching the instrument off, then start again:
        # what a code update needs (Lukas 2026-10-06: an update restart of the
        # AFG switched off outputs he was using). Stop stays the safe stop.
        self.btn_restart = QtWidgets.QPushButton("  Restart")
        self.btn_restart.setIcon(st.standardIcon(QtWidgets.QStyle.SP_BrowserReload))
        self.btn_restart.setToolTip(
            "Stop this service and start it again, LEAVING THE INSTRUMENT AS IT IS\n"
            "(RF, outputs, field stay on); the new service reads its state at start.\n"
            "For a code update. 'Stop' switches sources off as before.")
        self.btn_restart.clicked.connect(self.restart_service)
        self.btn_gui = QtWidgets.QPushButton("  GUI")
        self.btn_gui.setIcon(st.standardIcon(QtWidgets.QStyle.SP_ComputerIcon))
        # a lambda: `clicked` passes a bool, which must not become `if_open`
        self.btn_gui.clicked.connect(lambda: self.open_gui())
        for b in (self.btn_service, self.btn_stop, self.btn_restart, self.btn_gui):
            b.setFixedWidth(92)
            row.addWidget(b)

        self.btn_ports = QtWidgets.QPushButton("Ports")
        self.btn_ports.setToolTip("Change this module's ports on this PC")
        self.btn_ports.clicked.connect(self.edit_ports)
        # "+" = Add instance...: run another copy of this module on this PC
        # (e.g. the scope module for a second instrument, `--driver dwf`)
        self.btn_instance = QtWidgets.QToolButton(); self.btn_instance.setText("+")
        self.btn_instance.setToolTip("Add instance… -- run another copy of this module on "
                                     "this PC, with its own ports and arguments")
        self.btn_instance.setFixedSize(28, 26)
        self.btn_instance.clicked.connect(self.add_instance)
        self.btn_remove = QtWidgets.QPushButton("Remove"); self.btn_remove.setObjectName("danger")
        self.btn_remove.setToolTip("Delete this remote service from the list "
                                   "(the service on the other PC is not touched)")
        self.btn_remove.clicked.connect(self.remove)
        # an instance's arguments and settings file (2026-12-09)
        self.btn_edit = QtWidgets.QPushButton("Edit…")
        self.btn_edit.setToolTip("Change this instance's extra arguments and settings "
                                 "file (.ini, passed as --config); used at the next start")
        self.btn_edit.clicked.connect(self.edit_instance)
        self.btn_vars = QtWidgets.QPushButton("Variables")
        self.btn_vars.setCheckable(True)
        self.btn_vars.toggled.connect(self._toggle_vars)
        for b in (self.btn_ports, self.btn_edit, self.btn_remove):
            b.setFixedWidth(84)
            row.addWidget(b)
        row.addWidget(self.btn_instance)
        self.btn_vars.setFixedWidth(112)          # "Variables 35" must fit
        row.addWidget(self.btn_vars)

        # the variables, from `describe`
        self.vars = QtWidgets.QTreeWidget()
        self.vars.setHeaderLabels(["variable", "unit", "range / type", "id"])
        self.vars.setRootIsDecorated(True)
        self.vars.setMinimumHeight(160); self.vars.setMaximumHeight(260)
        self.vars_note = QtWidgets.QLabel(); self.vars_note.setObjectName("meta")
        self.vars.hide(); self.vars_note.hide()
        outer.addWidget(self.vars_note)
        outer.addWidget(self.vars)

        self.set_spec(spec)
        manifest, seen = load_cached_describe(spec.id)
        if manifest:
            self.set_variables(manifest, cached_at=seen)
        self.set_up(False)

    # ---- identity ---------------------------------------------------------

    def contextMenuEvent(self, event):
        """Right-click on a card: move it to the top / bottom, or forget the
        custom order and go back to the modules' own order."""
        if not self.spec.is_instrument:
            return                      # pinned at the top: nothing to move
        menu = QtWidgets.QMenu(self)
        inst = menu.addAction("Add instance…") if self.can_add_instance else None
        edit = (menu.addAction("Edit instance… (arguments, settings file)")
                if self.spec.instance and self.spec.can_start else None)
        if inst is not None or edit is not None:
            menu.addSeparator()
        top = menu.addAction("Move to top")
        bottom = menu.addAction("Move to bottom")
        menu.addSeparator()
        reset = menu.addAction("Reset order (the modules' own order)")
        reset.setEnabled(self.win.has_custom_order())
        menu.addSeparator()
        hidden = self.win.is_hidden(self.spec.id)
        hide = menu.addAction("Show this module again" if hidden
                              else "Hide this module (not used here)")
        chosen = menu.exec(event.globalPos())
        if chosen is not None and chosen is inst:
            self.add_instance()
        elif chosen is not None and chosen is edit:
            self.edit_instance()
        elif chosen is hide:
            self.win.set_hidden(self.spec.id, not hidden)
        elif chosen is top:
            self.win.move_card(self.spec.id, "top")
        elif chosen is bottom:
            self.win.move_card(self.spec.id, "bottom")
        elif chosen is reset:
            self.win.reset_card_order()

    def set_move_enabled(self, can_up: bool, can_down: bool):
        self.btn_up.setEnabled(can_up)
        self.btn_down.setEnabled(can_down)

    @property
    def can_add_instance(self) -> bool:
        """Only a LOCAL instrument module (not a remote, not an instance of
        it, not the scan server) can be copied."""
        s = self.spec
        return s.can_start and s.is_instrument and not s.instance

    @property
    def owns_service(self) -> bool:
        return self.service_proc is not None and self.service_proc.state() != QtCore.QProcess.NotRunning

    def set_spec(self, spec: ModuleSpec):
        """(Re)apply a discovered spec: ports, flags and labels may have changed."""
        self.spec = spec
        self.icon.setPixmap(module_icon(spec))
        self.name.setText(spec.name + ("   [remote]" if spec.remote else
                                       "   [instance]" if spec.instance else ""))
        self.desc.setText(spec.description or "")
        where = f"{spec.host}" if spec.remote else (spec.dir.name if spec.dir else "")
        if spec.remote and ssh_route.secure.ssh_route(spec.host) is not None:
            where += "  ·  through SSH: " + ssh_state_text(self.win.tunnels.get(spec.host))[0]
        ports = f"cmd {spec.cmd} · pub {spec.pub}"
        if not spec.remote and not spec.ports_claimed and spec.is_instrument:
            # not started on this PC yet: chosen for good at its first start
            ports += "  (automatic)"
        elif spec.ports_fixed:
            ports += "  (set by hand, outside this PC's range)"
        elif spec.ports_overridden and not spec.instance:
            ports += f"  (chosen on this PC; {MANIFEST} suggests {spec.default_cmd}/{spec.default_pub})"
        extra = "" if spec.has_gui else ("  ·  no GUI (headless)" if spec.dir else
                                         "  ·  not installed on this PC (no GUI)")
        if spec.instance:
            # what makes this copy different from the module itself
            bits = ([args_text(spec.extra_args)] if spec.extra_args else []) + \
                   ([f"--config {spec.config}"] if spec.config else [])
            extra += "  ·  " + (" ".join(bits) if bits else "no extra arguments")
        self.meta.setText(f"{where}   ·   {ports}{extra}")
        # a coordinator (the scan server) drives no hardware of its own: no
        # "real" box, and it is pinned at the top, so no move arrows either
        self.real_check.setVisible(not spec.remote and spec.is_instrument)
        self.btn_up.setVisible(spec.is_instrument)
        self.btn_down.setVisible(spec.is_instrument)
        self.real_check.setChecked(spec.real)
        # which instrument it opens on real hardware (Instruments on this PC)
        tip = ("On: start the service with --real (drives the instrument).\n"
               "Off: simulated backend. Remembered on this PC.")
        if spec.address_arg:
            tip += ("\nInstrument on this PC: " + (spec.address or "from the module's own "
                    "config") + "  (set it with Instruments…)")
        self.real_check.setToolTip(tip)
        self.real_check.setText(f"real: {short_address(spec.address)}" if spec.address
                                else "real")
        for b in (self.btn_service, self.btn_stop, self.btn_restart, self.btn_ports):
            b.setVisible(not spec.remote)
        self.btn_remove.setVisible(spec.remote or bool(spec.instance))
        self.btn_edit.setVisible(bool(spec.instance) and spec.can_start)
        if spec.instance:
            self.btn_remove.setToolTip("Remove this instance from this PC's list "
                                       "(the module itself and its card stay)")
        else:
            self.btn_remove.setToolTip("Delete this remote service from the list "
                                       "(the service on the other PC is not touched)")
        self.btn_instance.setVisible(self.can_add_instance)
        self.btn_gui.setEnabled(spec.has_gui)
        self.btn_gui.setToolTip("" if spec.has_gui else "No GUI for this module on this PC.")
        self.set_up(self.up)

    # ---- launching --------------------------------------------------------

    def _spawn(self, script: str, extra: list[str], gui: bool, label: str) -> QtCore.QProcess:
        project_dir = self.spec.dir
        prog, args = build_command(project_dir, script, extra, gui, prefer_venv=not gui)
        proc = QtCore.QProcess(self)
        proc.setWorkingDirectory(str(project_dir))
        proc.setProgram(prog)
        proc.setArguments(args)
        # Every module learns where every other module listens (the camera
        # needs kim's port, which may have been changed on this PC).
        env = QtCore.QProcessEnvironment.systemEnvironment()
        env.insert(ENDPOINTS_ENV, endpoints_json(self.win.found.modules))
        # Python buffers print() when stdout is a pipe, so a service's messages
        # would reach the log only when it exits. Unbuffered = they arrive live.
        env.insert("PYTHONUNBUFFERED", "1")
        proc.setProcessEnvironment(env)
        proc.setProcessChannelMode(QtCore.QProcess.MergedChannels)
        proc.readyReadStandardOutput.connect(lambda p=proc, l=label: self._pipe(p, l))
        proc.errorOccurred.connect(lambda err, l=label, pr=prog: self._on_proc_error(err, l, pr))
        self.win.log(f"[{self.spec.id}] {label}: {prog} {' '.join(args)}  (cwd={project_dir.name})")
        proc.start()
        return proc

    def _on_proc_error(self, err, label: str, prog: str):
        # Only a genuine start failure is worth a red line. "Crashed" is what
        # QProcess reports when WE kill it on Stop.
        if err == QtCore.QProcess.ProcessError.FailedToStart:
            hint = ("uv not found (PATH or %USERPROFILE%\\.local\\bin)" if prog == "uv"
                    else "has this project been synced (uv sync --extra gui)?")
            self.win.log(f"[{self.spec.id}] {label}: failed to start '{prog}'. {hint}", "error")

    def _pipe(self, proc: QtCore.QProcess, label: str):
        text = bytes(proc.readAllStandardOutput()).decode(errors="replace")
        for line in text.splitlines():
            if not line.strip():
                continue
            if label == "service" and BUSY_MARK in line:
                self._address_busy(line.strip())
            else:
                self.win.log(f"[{self.spec.id}·{label}] {line.rstrip()}", line_level(line))

    def _address_busy(self, line: str):
        """The service's backend was refused its instrument: another service
        already holds that physical address. Say so plainly, in red, in the log
        and on the card -- the traceback around it is noise by comparison."""
        self.busy = parse_busy(line) or {"address": "?", "holder": "another service",
                                         "pid": None}
        self.win.log(f"[{self.spec.id}] ADDRESS BUSY -- {line}", "error")
        self.show_hw()

    def start_service(self):
        if not self.spec.can_start:
            return
        self._claim_ports()
        if probe(self.spec.host, self.spec.cmd):
            self.win.log(f"[{self.spec.id}] something already listens on {self.spec.cmd} "
                         f"-- not starting a second one.", "warn")
            return
        self._stopping = False
        self.busy = None                      # a new attempt: forget the last refusal
        self.show_hw()
        self.win.log(f"[{self.spec.id}] starting in {'REAL' if self.spec.real else 'SIM'} mode "
                     f"on {self.spec.cmd}/{self.spec.pub}")
        self.service_proc = self._spawn(self.spec.service, service_args(self.spec),
                                        gui=False, label="service")
        self.service_proc.finished.connect(self._service_finished)
        self.set_up(self.up)
        self.win.prober.probe_now()

    def _service_finished(self, code, _status):
        if self.service_proc is not None:
            self._pipe(self.service_proc, "service")     # the last lines, if any are left
        if self._stopping:
            self.win.log(f"[{self.spec.id}] service stopped.")
        elif self.busy is not None:
            b = self.busy
            self.win.log(f"[{self.spec.id}] NOT started: {b['address']} is held by "
                         f"{b['holder']}. Stop that service first, then press Service again.",
                         "error")
        elif code not in (0, None):
            self.win.log(f"[{self.spec.id}] service exited unexpectedly (code {code}).", "warn")
        else:
            self.win.log(f"[{self.spec.id}] service exited (code {code}).")
        self._stopping = False
        self.service_proc = None
        self.set_up(self.up)
        self.win.prober.probe_now()

    def _confirm_stop_scan_server(self) -> bool:
        """True to go on stopping the scan server: it is idle, does not answer,
        or the person says yes to aborting the scan it is running."""
        reply = _ask(self.spec.host, self.spec.cmd, 1500, self.spec.id, {"cmd": "status"})
        st = (reply or {}).get("status") or {}
        if not st.get("busy"):
            return True
        ans = QtWidgets.QMessageBox.question(
            self.win, "Stop the scan server?",
            f"The scan server is running '{st.get('scan', '')}' "
            f"({st.get('done', 0)} of {st.get('total', 0)} points).\n\n"
            "Stopping it ABORTS that scan (and the rest of its queue): the points so "
            "far are saved and the after-scan routine runs. Stop it anyway?")
        return ans == QtWidgets.QMessageBox.Yes

    def _claim_ports(self) -> None:
        """Fix this module's ports on this PC before its first start: a free
        pair from the PC's port range (suite_common.claim_ports). Started
        before, it keeps what it had -- unless that is now outside the range.
        Every module that is up keeps its ports, so none is handed out twice."""
        running = [mid for mid, c in self.win.cards.items() if c.up]
        try:
            notes = claim_ports([self.spec.id], running=running, root=ROOT)
        except (OSError, ValueError) as exc:
            self.win.log(f"[{self.spec.id}] could not save its ports: {exc}", "warn")
            return
        for line in notes:
            self.win.log(f"[{self.spec.id}] {line}", "warn" if "full" in line else "info")
        found = discover(ROOT)
        spec = found.get(self.spec.id)
        if spec is not None:
            self.set_spec(spec)
        if notes:
            # other cards' forecasts may have moved out of the way
            QtCore.QTimer.singleShot(0, lambda: self.win.rescan(force=True))

    def restart_service(self) -> bool:
        """Stop (keeping the instrument's outputs) and start again. True when
        the service was stopped and a new one started."""
        if not self.owns_service:
            return False
        # outputs are kept where the module allows it; the magnets, the chopper
        # and cs260 refuse and do a safe stop (Lukas 2026-10-11)
        self.win.log(f"[{self.spec.id}] restarting (outputs kept where the module allows)…")
        if not self.stop_service(keep_outputs=True):
            self.win.log(f"[{self.spec.id}] restart: the service did not stop by itself; "
                         f"not started again", "warn")
            return False
        self.start_service()
        return True

    def stop_service(self, graceful_wait_ms: int = 8000, keep_outputs: bool = False) -> bool:
        """True when the service stopped BY ITSELF (the shutdown verb), False
        when it had to be killed or nothing ran."""
        proc = self.service_proc
        if proc and proc.state() != QtCore.QProcess.NotRunning:
            if self.spec.key == "scanserver":
                # Stopping a scan server ABORTS the scan it runs (its points are
                # saved, the after-scan routine runs) -- ask first, and give it
                # time to save before a kill (scan_core/scan_server.py)
                if not self._confirm_stop_scan_server():
                    return False
                graceful_wait_ms = max(graceful_wait_ms, 30000)
            self._stopping = True
            pid = int(proc.processId() or 0)
            self.win.log(f"[{self.spec.id}] stopping service…")
            # First ask it to stop itself, so it can close its hardware.
            if request_shutdown(self.spec.host, self.spec.cmd, module=self.spec.id,
                                keep_outputs=keep_outputs) and \
                    proc.waitForFinished(graceful_wait_ms):
                self.win.prober.probe_now()
                return True
            proc.terminate()
            if not proc.waitForFinished(2000):
                proc.kill()
            # Backstop: via `uv run` the real python is a CHILD of what we killed.
            if sys.platform == "win32" and pid:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                               capture_output=True,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.win.prober.probe_now()
            return False
        elif not self.spec.remote:
            self.win.log(f"[{self.spec.id}] no launcher-owned service to stop "
                         f"(if it is up, it was started elsewhere -- close it in its own window).", "warn")
        return False

    def running_guis(self) -> list[QtCore.QProcess]:
        """The GUIs this card opened that are still open (closed ones are
        forgotten here)."""
        self.gui_procs = [p for p in self.gui_procs
                          if p.state() != QtCore.QProcess.NotRunning]
        return self.gui_procs

    def open_gui(self, if_open: str = "ask"):
        """Open this module's GUI.

        If a GUI opened from here is still open, a second click usually means
        "where is it?", not "I want two" (Lukas, 2026-12-07). `if_open`:
          "ask"   -- the GUI button: ask whether to bring the open one to the
                     front or to open another window;
          "raise" -- "Open all GUIs" and the profiles: bring it to the front,
                     never a duplicate and never a dialog per module;
          "new"   -- open another window without asking.
        """
        if not self.spec.has_gui:
            return
        running = self.running_guis()
        if running and if_open != "new":
            choice = "front" if if_open == "raise" else _ask_gui_open(self, self.spec.name)
            if choice is None:
                return
            if choice == "front":
                self.raise_gui()
                return
        if self.spec.remote and not self.up:
            self.win.log(f"[{self.spec.id}] {self.spec.host}:{self.spec.cmd} is not reachable; "
                         f"not opening a GUI (it would silently run a local simulator).", "warn")
            return
        # A service we have just started is not listening yet, and `self.up` is
        # the background prober's last answer (a few seconds old). Deciding from
        # it opened the GUI as a private SIMULATOR right after "Service" -- the
        # user sees a working window that is not connected to the instrument.
        # So when our own service is still coming up, wait for its port first.
        if not self.up and self._service_starting():
            if self._gui_waiting:
                return                          # a second click while we wait
            self._gui_waiting = True
            self.win.log(f"[{self.spec.id}] waiting for the service to answer before "
                         f"opening the GUI…")
            self._open_gui_when_up(time.monotonic() + GUI_WAIT_S)
            return
        self._launch_gui(self.up)

    def _service_starting(self) -> bool:
        p = self.service_proc
        return p is not None and p.state() != QtCore.QProcess.NotRunning

    def _open_gui_when_up(self, deadline: float):
        """Poll our own service's port; open the GUI connected once it answers."""
        if probe(self.spec.host, self.spec.cmd, 0.2):
            self._gui_waiting = False
            self._launch_gui(True)
            self.win.prober.probe_now()         # the card's lamp catches up too
        elif not self._service_starting():
            self._gui_waiting = False
            self.win.log(f"[{self.spec.id}] the service exited before it answered; "
                         f"not opening a GUI (see its output above).", "warn")
        elif time.monotonic() > deadline:
            self._gui_waiting = False
            self.win.log(f"[{self.spec.id}] the service did not answer within "
                         f"{GUI_WAIT_S:.0f} s; not opening a GUI. Press GUI again "
                         f"once its lamp is green.", "warn")
        else:
            QtCore.QTimer.singleShot(300, lambda: self._open_gui_when_up(deadline))

    def _launch_gui(self, connect: bool):
        mode = "connected to the live service" if connect else "standalone simulator"
        self.win.log(f"[{self.spec.id}] opening GUI ({mode})…")
        self.gui_procs.append(self._spawn(self.spec.gui, gui_args(self.spec, connect=connect),
                                          gui=True, label="gui"))

    def raise_gui(self) -> bool:
        """Bring the most recently opened, still open GUI to the front."""
        running = self.running_guis()
        if not running:
            return False
        if window_focus.bring_to_front(int(running[-1].processId() or 0)):
            self.win.log(f"[{self.spec.id}] GUI brought to the front.")
            return True
        self.win.log(f"[{self.spec.id}] the GUI is running, but its window was not "
                     f"found (still starting?). Look for it on the taskbar.", "warn")
        return False

    # ---- settings ---------------------------------------------------------

    def _real_clicked(self, on: bool):
        set_real(self.spec.id, on, ROOT)         # the id: an instance has its own flag
        self.spec.real = on
        self.win.sync_all_box()

    def edit_ports(self):
        if self.up:
            QtWidgets.QMessageBox.information(
                self, "Ports", "Stop the service first: a running service keeps the ports "
                               "it was started with.")
            return
        others = [m for m in self.win.found.modules if m.id != self.spec.id]
        dlg = PortsDialog(self.spec, others, self)
        if dlg.exec() == QtWidgets.QDialog.Accepted and dlg.result_ports is not None:
            cmd, pub, fixed = dlg.result_ports
            set_ports(self.spec.id, cmd, pub, ROOT, fixed=fixed)
            self.win.log(f"[{self.spec.id}] ports "
                         + ("automatic (chosen at its next start)" if cmd is None
                            else f"set to {cmd}/{pub}"
                            + (" (outside this PC's range, kept)" if fixed else "")))
            self.win.rescan(force=True)

    def add_instance(self) -> "AddInstanceDialog | None":
        if not self.can_add_instance:
            return None
        dlg = AddInstanceDialog(self.spec, self.win.found.modules, self)
        if dlg.exec() == QtWidgets.QDialog.Accepted and dlg.added_id:
            self.win.log(f"added instance {dlg.added_id}")
            self.win.rescan(force=True)
        return dlg

    def edit_instance(self) -> "AddInstanceDialog | None":
        """Change this instance's extra arguments or settings file. Saved at
        once; it takes effect at the next start of its service."""
        if not (self.spec.instance and self.spec.can_start):
            return None
        dlg = AddInstanceDialog(self.spec, self.win.found.modules, self, edit=self.spec)
        if dlg.exec() == QtWidgets.QDialog.Accepted and dlg.added_id:
            self.win.log(f"edited instance {dlg.added_id}"
                         + (" -- restart its service to use it" if self.owns_service else ""))
            self.win.rescan(force=True)
        return dlg

    def remove(self, confirm: bool = True):
        if self.spec.instance:
            self.remove_instance(confirm)
            return
        ok = QtWidgets.QMessageBox.question(
            self, "Remove remote service",
            f"Remove '{self.spec.name}' ({self.spec.host}:{self.spec.cmd}) from the list?\n\n"
            f"The service on the other PC keeps running; this only forgets it here.")
        if ok == QtWidgets.QMessageBox.Yes:
            remove_remote(self.spec.id, ROOT)
            self.win.log(f"removed remote {self.spec.id}")
            self.win.rescan(force=True)

    def remove_instance(self, confirm: bool = True) -> bool:
        """Forget this instance (not while its service runs from here)."""
        if self.owns_service:
            QtWidgets.QMessageBox.information(
                self, "Remove instance", "Stop its service first.")
            return False
        if confirm:
            ok = QtWidgets.QMessageBox.question(
                self, "Remove instance",
                f"Remove the instance '{self.spec.name}' (ports {self.spec.cmd}/"
                f"{self.spec.pub}) from this PC?\n\nThe module itself and its card stay.")
            if ok != QtWidgets.QMessageBox.Yes:
                return False
        remove_instance(self.spec.id, ROOT)
        self.win.log(f"removed instance {self.spec.id}")
        self.win.rescan(force=True)
        return True

    # ---- status + variables -----------------------------------------------

    def set_holdings(self, entries: list[dict]):
        """This PC's hwlock.held() list, from the prober: keep ours, show it."""
        pid = int(self.service_proc.processId() or 0) if self.owns_service else None
        mine = holdings_for(self.spec, entries, pid)
        if mine != self.holdings:
            self.holdings = mine
            self.show_hw()

    def show_hw(self):
        """Redraw the address line (and the status lamp, which depends on it)."""
        if self.busy is not None:
            b = self.busy
            who = b["holder"] + (f" (pid {b['pid']})" if b.get("pid") else "")
            self.hw.setText(f"address busy: {b['address']} held by {who}")
            self.hw.setStyleSheet(f"color: {C['danger']};")
            self.hw.setToolTip("Another service already drives this instrument (same physical "
                               "address). One instrument, one service: stop that one first.")
            self.hw.show()
        elif self.holdings:
            addrs = ", ".join(dict.fromkeys(str(e.get("normalized") or e.get("address"))
                                            for e in self.holdings))
            self.hw.setText(f"holds {addrs}")
            self.hw.setStyleSheet("")
            self.hw.setToolTip("\n".join(
                f"{e.get('normalized')} (as '{e.get('address')}') -- pid {e.get('pid')}, "
                f"since {e.get('since')}" for e in self.holdings)
                + "\nNo other service on this PC can open these while this one runs.")
            self.hw.show()
        else:
            self.hw.hide()
        self.set_up(self.up)

    def set_up(self, up: bool):
        was = self.up
        self.up = up
        if up and self.owns_service:
            self.busy = None                  # our own service is running after all
            self.status_dot.setPixmap(dot(C["ok"])); self.status_txt.setText("running")
        elif up:
            self.status_dot.setPixmap(dot(C["accent"]))
            self.status_txt.setText("reachable" if self.spec.remote else "up (external)")
        elif self.owns_service:
            self.status_dot.setPixmap(dot(C["accent_dim"])); self.status_txt.setText("starting…")
        elif self.busy is not None:
            self.status_dot.setPixmap(dot(C["danger"])); self.status_txt.setText("address busy")
        else:
            self.status_dot.setPixmap(dot(C["muted"])); self.status_txt.setText("down")
        self.btn_service.setEnabled(self.spec.can_start and not up and not self.owns_service)
        self.btn_stop.setEnabled(self.owns_service)
        self.btn_restart.setEnabled(self.owns_service)
        if up and not was:
            # just came up: ask what it can do (a restarted service may have changed)
            self.win.prober.describe(self.spec.id, self.spec.host, self.spec.cmd)

    def set_variables(self, manifest: dict | None, cached_at: float | None = None):
        if not manifest:
            return
        self.manifest = manifest
        params = manifest.get("parameters", [])
        groups = {"control": [], "indicator": [], "action": []}
        for p in params:
            groups.setdefault(p.get("kind", "indicator"), []).append(p)
        self.vars.clear()
        for kind, title in (("control", "Controls"), ("indicator", "Measured"),
                            ("action", "Actions")):
            items = groups.get(kind) or []
            if not items:
                continue
            top = QtWidgets.QTreeWidgetItem([f"{title} ({len(items)})"])
            self.vars.addTopLevelItem(top)
            for p in sorted(items, key=lambda d: (d.get("group", ""), d.get("order", 0))):
                if kind == "control" and ("min" in p or "max" in p):
                    rng = f"{p.get('min', '')} … {p.get('max', '')}"
                elif p.get("options"):
                    rng = " / ".join(map(str, p["options"]))
                else:
                    rng = p.get("type", "")
                top.addChild(QtWidgets.QTreeWidgetItem(
                    [p.get("label", p.get("id", "")), p.get("unit", ""), str(rng), p.get("id", "")]))
            top.setExpanded(kind != "action")
        for col in range(4):
            self.vars.resizeColumnToContents(col)
        n_c, n_m = len(groups["control"]), len(groups["indicator"])
        self.btn_vars.setText(f"Variables {n_c + n_m}")
        if cached_at:
            self.vars_note.setText("last seen " + time.strftime("%Y-%m-%d %H:%M", time.localtime(cached_at))
                                   + " (service not asked since)")
        else:
            self.vars_note.setText("live from the running service")

    def _toggle_vars(self, on: bool):
        if on and self.manifest is None:
            self.vars_note.setText("No variables yet: start the service once and they appear "
                                   "(and are remembered afterwards).")
        self.vars.setVisible(on and self.manifest is not None)
        self.vars_note.setVisible(on)

    def set_active(self, on: bool):
        """Briefly highlight this card (used when a profile is activated)."""
        self.setProperty("active", "true" if on else "false")
        self.style().unpolish(self)
        self.style().polish(self)


# ────────────────────────────── main window ───────────────────────────────

def log_path(day: str | None = None) -> Path:
    """Today's (or `day`'s, YYYY-MM-DD) log file of this launcher."""
    return LOG_DIR / f"mission-control-{day or time.strftime('%Y-%m-%d')}.log"


def write_log_line(msg, level: str = "info") -> None:
    """Append one log line to today's file. Never raises: a full disk or a
    read-only folder must not take the launcher down with it."""
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with open(log_path(), "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {level.upper():5} {msg}\n")
    except OSError:
        pass


#: a piped line that announces its own level: "vna WARN: ...", "ERROR: ...",
#: "kim WARNING: ..." (the vna service prints its warnings like that since
#: 2026-11-11, so they reach this log; Blue Box asked for them in colour and
#: filed as WARN, not INFO)
_LEVEL_RE = re.compile(r"^(?:[\w.-]+ )?(WARN|WARNING|ERROR):")


def line_level(line: str) -> str:
    """'warn' / 'error' for a piped line that says so, else 'info'."""
    m = _LEVEL_RE.match(line.strip())
    if not m:
        return "info"
    return "error" if m.group(1) == "ERROR" else "warn"


def prune_logs(keep_days: int = LOG_KEEP_DAYS) -> None:
    """Delete this launcher's log files older than `keep_days` (by name)."""
    cutoff = time.strftime("%Y-%m-%d", time.localtime(time.time() - keep_days * 86400))
    try:
        for f in LOG_DIR.glob("mission-control-*.log"):
            if f.stem[len("mission-control-"):] < cutoff:
                f.unlink(missing_ok=True)
    except OSError:
        pass


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self):
        super().__init__()
        prune_logs()
        write_log_line(f"Mission Control started (pid {os.getpid()})")
        # "<setup> · Mission Control" (e.g. "Cryostat 2 · ...") when the installer was told which setup
        # this PC drives, "AaltoFlow · Mission Control" otherwise
        self.setWindowTitle(suite_title("Mission Control"))
        self.resize(1180, 900)
        root = QtWidgets.QWidget(); root.setObjectName("root")
        self.setCentralWidget(root)
        col = QtWidgets.QVBoxLayout(root)
        col.setContentsMargins(18, 16, 18, 16); col.setSpacing(12)

        self.bridge = Bridge()
        self.bridge.probed.connect(self._on_probed)
        self.bridge.held.connect(self._on_held)
        self.bridge.described.connect(self._on_described)
        self.bridge.file_modules.connect(self._on_file_modules)
        self._file_reading: str | None = None   # the data file being read, if any
        self.setAcceptDrops(True)               # a .nc dropped on the window
        self.prober = Prober(self.bridge)
        # the SSH connections to the PCs listed in "SSH..." (none by default),
        # open as long as this window is. Their threads only emit a signal.
        self.bridge.ssh_changed.connect(self._on_ssh_changed)
        self.tunnels = ssh_route.Tunnels(on_change=self.bridge.ssh_changed.emit)
        self.tunnels.sync()
        self.suite_proc: QtCore.QProcess | None = None   # scan-core, opened at most once
        self.viewer_proc: QtCore.QProcess | None = None  # the data viewer, likewise
        self.catalogue_proc: QtCore.QProcess | None = None  # the run catalogue, likewise

        # header
        header = QtWidgets.QHBoxLayout()
        tbox = QtWidgets.QVBoxLayout(); tbox.setSpacing(2)
        title = QtWidgets.QLabel(suite_title("Mission Control").upper()); title.setObjectName("title")
        title.setToolTip("The setup name (e.g. Cryostat 2, Optical bench): set it with 'Setup name...'.\n"
                         "Every data file records it, and the Catalogue can filter by it.")
        self.title_lbl = title
        # the product name moves to the subtitle once a setup name leads the title
        lead = f"{PRODUCT} · " if setup_name() else ""
        sub = QtWidgets.QLabel(lead + "finds the modules · starts services · opens GUIs")
        sub.setObjectName("subtitle")
        tbox.addWidget(title); tbox.addWidget(sub)
        header.addLayout(tbox); header.addStretch(1)
        self.real_check = QtWidgets.QCheckBox("Real hardware: all")
        self.real_check.setToolTip("Sets every local module's 'real' box at once "
                                   f"(remembered in {LOCAL_FILE}).")
        self.real_check.clicked.connect(self._set_all_real)
        header.addWidget(self.real_check, 0, QtCore.Qt.AlignVCenter)
        col.addLayout(header)

        # global actions
        bar = QtWidgets.QHBoxLayout()
        start_all = QtWidgets.QPushButton("  Start all services"); start_all.setObjectName("primary")
        start_all.setIcon(self.style().standardIcon(QtWidgets.QStyle.SP_MediaPlay))
        start_all.clicked.connect(self.start_all)
        guis_all = QtWidgets.QPushButton("  Open all GUIs")
        guis_all.setIcon(self.style().standardIcon(QtWidgets.QStyle.SP_ComputerIcon))
        guis_all.clicked.connect(self.open_all_guis)
        self.suite_btn = QtWidgets.QPushButton("  Measurement suite")
        self.suite_btn.setIcon(self.style().standardIcon(QtWidgets.QStyle.SP_FileDialogDetailedView))
        self.suite_btn.setToolTip("scan-core: define and run scans. It connects to the "
                                  "services running here (Settings tab: follow the launcher).")
        # a lambda, not the method: clicked() passes checked=False, which
        # open_suite would take as the file to recall ("--recall False")
        self.suite_btn.clicked.connect(lambda: self.open_suite())
        self.viewer_btn = QtWidgets.QPushButton("  Data viewer")
        self.viewer_btn.setIcon(self.style().standardIcon(QtWidgets.QStyle.SP_DirOpenIcon))
        self.viewer_btn.setToolTip("scan-core: look at saved measurements -- maps, 1-D "
                                   "overlays, export to files, Origin and Jupyter.")
        self.viewer_btn.clicked.connect(self.open_viewer)
        self.catalogue_btn = QtWidgets.QPushButton("  Catalogue")
        self.catalogue_btn.setIcon(self.style().standardIcon(
            QtWidgets.QStyle.SP_FileDialogContentsView))
        self.catalogue_btn.setToolTip("scan-core: search every saved run -- by setup, sample, "
                                      "operator, project, tags, date or instrument values "
                                      "(e.g. <module>.temperature between 4 and 6).")
        self.catalogue_btn.clicked.connect(self.open_catalogue)
        stop_all = QtWidgets.QPushButton("  Stop all"); stop_all.setObjectName("danger")
        stop_all.setIcon(self.style().standardIcon(QtWidgets.QStyle.SP_MediaStop))
        stop_all.clicked.connect(self.stop_all)
        # A scan file records which modules it was measured with, so it can
        # bring them up again like a profile (datafile_start.py). Dropping a
        # .nc on the window does the same. Next to "Start all": it is a start.
        # (Not in the PROFILES row: a setup's own chips can fill that row,
        # and it would then set the window's minimum width.)
        self.file_btn = QtWidgets.QPushButton("  Start for a data file…")
        self.file_btn.setIcon(self.style().standardIcon(QtWidgets.QStyle.SP_FileIcon))
        self.file_btn.setToolTip("Start the modules a scan file (.nc) was measured with:\n"
                                 "shows them first, with what each card is doing now.\n"
                                 "You can also drop a .nc file on this window.")
        self.file_btn.clicked.connect(lambda: self.start_for_data_file())
        bar.addWidget(start_all); bar.addWidget(self.file_btn)
        bar.addWidget(guis_all); bar.addWidget(self.suite_btn)
        bar.addWidget(self.viewer_btn); bar.addWidget(self.catalogue_btn)
        bar.addStretch(1); bar.addWidget(stop_all)
        col.addLayout(bar)

        # profiles
        self.profiles = load_profiles()
        prow = QtWidgets.QHBoxLayout()
        ptag = QtWidgets.QLabel("PROFILES"); ptag.setObjectName("sectiontag"); ptag.setFixedWidth(84)
        prow.addWidget(ptag)
        self.profile_bar = QtWidgets.QHBoxLayout(); self.profile_bar.setSpacing(8)
        prow.addLayout(self.profile_bar)
        prow.addStretch(1)
        self.exclusive_check = QtWidgets.QCheckBox("Exclusive")
        self.exclusive_check.setToolTip("When on, activating a profile first STOPS every "
                                        "launcher-owned service that isn't in the profile.")
        prow.addWidget(self.exclusive_check, 0, QtCore.Qt.AlignVCenter)
        edit_btn = QtWidgets.QPushButton("Edit…"); edit_btn.setFixedWidth(70)
        edit_btn.clicked.connect(self.edit_profiles)
        prow.addWidget(edit_btn)
        col.addLayout(prow)

        # modules
        mrow = QtWidgets.QHBoxLayout()
        tag = QtWidgets.QLabel("MODULES"); tag.setObjectName("sectiontag")
        mrow.addWidget(tag)
        self.found_lbl = QtWidgets.QLabel(); self.found_lbl.setObjectName("meta")
        mrow.addWidget(self.found_lbl)
        mrow.addStretch(1)
        # Hidden modules (right-click a card > Hide): out of sight and out of
        # Start all / Open all GUIs / Full suite, but still installed. This box
        # shows them again (dimmed) to un-hide one; it only appears when some
        # module is hidden.
        self.show_hidden = QtWidgets.QCheckBox("Show hidden")
        self.show_hidden.setToolTip("Show the modules hidden on this PC (dimmed); "
                                    "right-click one > Show this module again")
        self.show_hidden.toggled.connect(lambda *_: self.layout_cards())
        self.show_hidden.hide()
        mrow.addWidget(self.show_hidden, 0, QtCore.Qt.AlignVCenter)
        rescan = QtWidgets.QPushButton("Rescan")
        rescan.setToolTip(f"Look for module folders again (also happens by itself "
                          f"when a {MANIFEST} or {LOCAL_FILE} changes)")
        rescan.clicked.connect(lambda: self.rescan(force=True))
        add_mod = QtWidgets.QPushButton("Add module…")
        add_mod.setToolTip("Install modules on this PC from a folder or a module pack (.zip)")
        add_mod.clicked.connect(self.add_module)
        add = QtWidgets.QPushButton("Add remote…")
        add.setToolTip("Add a service that runs on another PC")
        add.clicked.connect(self.add_remote)
        # Settings backup: every tuned .ini, calibration and launcher choice in
        # one .zip, to move to a new PC or keep safe (suite_common.settings_bundle).
        # The three rarely used entries share one menu, or this row is wider
        # than the window.
        settings_btn = QtWidgets.QPushButton("Settings")
        menu = QtWidgets.QMenu(settings_btn)
        menu.setToolTipsVisible(True)
        for text, tip, call in (
                ("Export settings…",
                 "Save every module's settings (.ini), calibrations, this PC's "
                 f"{LOCAL_FILE}, the profiles and the panel layouts into one .zip",
                 self.export_settings),
                ("Import settings…",
                 "Read a settings .zip back. Shows what would change first, "
                 "and keeps a backup of every file it replaces.", self.import_settings),
                ("Setup name…",
                 "Name this setup (Cryostat 2, Optical bench ...). Every scan file records it,\n"
                 "and the Catalogue can search by it.", self.edit_setup_name)):
            act = menu.addAction(text)
            act.setToolTip(tip)
            act.triggered.connect(lambda _=False, c=call: c())
        settings_btn.setMenu(menu)
        inst = QtWidgets.QPushButton("Instruments…")
        inst.setToolTip("Which instruments this PC can see (GPIB, USB, LAN, COM ports), "
                        "who each one is, and which module it fits")
        inst.clicked.connect(lambda: self.show_instruments())
        # Encryption (CurveZMQ): this PC's key, the lab keyring and the
        # lab-wide policy, without the command line (security_window.py).
        # The badge says the lab's mode at a glance.
        sec = QtWidgets.QPushButton("Security…")
        sec.setToolTip("Encryption: this PC's key, the lab keyring (the trusted PCs) "
                       "and the lab's policy (off / warn / enforce)")
        sec.clicked.connect(lambda: self.show_security())
        self.sec_badge = QtWidgets.QLabel()
        self.sec_badge.setToolTip("The lab's security policy as this PC reads it "
                                  "(Security… to change it)")
        ssh_btn = QtWidgets.QPushButton("SSH…")
        ssh_btn.setToolTip("PCs of the lab that this PC reaches through one SSH connection\n"
                           "(port 22) instead of a port per module")
        ssh_btn.clicked.connect(lambda: self.show_ssh())
        mrow.addWidget(rescan); mrow.addWidget(inst); mrow.addWidget(add_mod); mrow.addWidget(add)
        mrow.addWidget(ssh_btn)
        mrow.addWidget(settings_btn)
        mrow.addWidget(sec); mrow.addWidget(self.sec_badge)
        # AI access (MCP): what an AI assistant may do through the scan server,
        # and connecting Claude to it (ai_access_window.py). The badge says the
        # level at a glance -- "run" in red: it can move instruments.
        ai = QtWidgets.QPushButton("AI access…")
        ai.setToolTip("What an AI assistant (Claude) may do in this lab: off / read / "
                      "propose / run scans, its limits, and connecting Claude")
        ai.clicked.connect(lambda: self.show_ai_access())
        self.ai_badge = QtWidgets.QLabel()
        self.ai_badge.setToolTip("What an AI assistant may do on this PC "
                                 "(AI access… to change it)")
        mrow.addWidget(ai); mrow.addWidget(self.ai_badge)
        col.addLayout(mrow)

        self.problems_lbl = QtWidgets.QLabel(); self.problems_lbl.setWordWrap(True)
        self.problems_lbl.setStyleSheet(f"color:{C['danger']};")
        self.problems_lbl.hide()
        col.addWidget(self.problems_lbl)

        scroll = QtWidgets.QScrollArea(); scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        holder = QtWidgets.QWidget(); holder.setObjectName("root")
        self.vlist = QtWidgets.QVBoxLayout(holder)
        self.vlist.setContentsMargins(0, 0, 0, 0); self.vlist.setSpacing(10)
        # The scan server (and any other service that DRIVES the instruments)
        # sits above the instrument cards, pinned, under a label of its own
        # (Lukas, 2026-10-05: "always up there, visually slightly separated")
        self.instr_tag = QtWidgets.QLabel("INSTRUMENTS"); self.instr_tag.setObjectName("sectiontag")
        self.instr_tag.setContentsMargins(0, 8, 0, 0)
        self.web_card = WebViewCard(self, ROOT, ROOT / SUITE_DIR, module_icon, dot, build_command)
        self.vlist.addWidget(self.web_card)
        self.vlist.addWidget(self.instr_tag)
        self.vlist.addStretch(1)
        scroll.setWidget(holder)
        col.addWidget(scroll, 1)

        # log
        logtag = QtWidgets.QHBoxLayout()
        lt = QtWidgets.QLabel("LOG"); lt.setObjectName("sectiontag")
        clear = QtWidgets.QPushButton("Clear"); clear.setFixedWidth(80)
        clear.clicked.connect(lambda: self.logbox.clear())
        logtag.addWidget(lt); logtag.addStretch(1); logtag.addWidget(clear)
        col.addLayout(logtag)
        self.logbox = QtWidgets.QPlainTextEdit(); self.logbox.setObjectName("log")
        self.logbox.setReadOnly(True); self.logbox.setFixedHeight(160)
        self.logbox.setMaximumBlockCount(1000)
        col.addWidget(self.logbox)

        self.cards: dict[str, ModuleCard] = {}
        self._signature = None
        self.log(f"root = {ROOT}")
        migrate_launcher_json(self.log)
        self.rescan(force=True)
        real = [m.id for m in self.found.modules if m.real]
        self.log(f"real hardware: {', '.join(real) if real else 'none (all simulated)'}")
        self.log(f"uv: {find_uv() or 'NOT FOUND'}")

        self.rescan_timer = QtCore.QTimer(self)
        self.rescan_timer.timeout.connect(lambda: self.rescan(force=False))
        self.rescan_timer.start(RESCAN_PERIOD_MS)

        # The policy file sits in the keyring, often on a network share:
        # read it every SECURITY_BADGE_MS, not on every tick.
        self.refresh_security_badge()
        self.refresh_ai_badge()
        self.badge_timer = QtCore.QTimer(self)
        self.badge_timer.timeout.connect(self.refresh_security_badge)
        # the AI level may also be changed by another Mission Control on this PC
        self.badge_timer.timeout.connect(self.refresh_ai_badge)
        self.badge_timer.start(SECURITY_BADGE_MS)

    # ---- discovery --------------------------------------------------------

    def _folder_signature(self):
        """Cheap fingerprint of everything discovery depends on."""
        parts = []
        # the SAME search discovery does (modules/<category>/<folder> and the
        # old flat place), so a module added anywhere discovery looks is seen
        for path in manifest_paths(ROOT):
            try:
                parts.append((str(path), path.stat().st_mtime_ns))
            except OSError:
                pass
        try:
            parts.append((LOCAL_FILE, (ROOT / LOCAL_FILE).stat().st_mtime_ns))
        except OSError:
            parts.append((LOCAL_FILE, 0))
        return tuple(parts)

    def rescan(self, force: bool = False):
        """Re-read the modules. Keeps existing cards (they may own running
        processes) and only adds, updates and removes what changed."""
        sig = self._folder_signature()
        if not force and sig == self._signature:
            return
        first = self._signature is None
        self._signature = sig
        self.found = discover(ROOT)
        ids = [m.id for m in self.found.modules]

        for mid in list(self.cards):
            if mid not in ids:
                card = self.cards[mid]
                if card.owns_service:
                    self.log(f"[{mid}] its {MANIFEST} is gone, but its service is still "
                             f"running from here -- keeping the card until it stops.", "warn")
                    continue
                self.vlist.removeWidget(card)
                card.deleteLater()
                del self.cards[mid]
                if not first:
                    self.log(f"module gone: {mid}")

        for spec in self.found.modules:
            card = self.cards.get(spec.id)
            if card is None:
                card = ModuleCard(spec, self)
                self.cards[spec.id] = card
                if not first:
                    self.log(f"module found: {spec.id} ({spec.name})")
            else:
                card.set_spec(spec)
        self.layout_cards()

        self.prober.set_targets([(m.id, m.host, m.cmd) for m in self.found.modules])
        self.prober.probe_now()

        self._update_found_label()
        if self.found.problems:
            self.problems_lbl.setText("⚠  " + "\n⚠  ".join(self.found.problems))
            self.problems_lbl.show()
            if not first:
                for p in self.found.problems:
                    self.log(p, "warn")
        else:
            self.problems_lbl.hide()
        if first:
            for p in self.found.problems:
                self.log(p, "warn")
        self.build_profile_bar()
        self.sync_all_box()

    # ---- card order (Lukas: "the most commonly used modules up there") ------
    #
    # The order is a list of card ids kept in suite_local.json under
    # settings.card_order -- a per-PC choice (the lab PC and the office PC can
    # differ), carried along by Export / Import settings. Ids in the list come
    # first, in that order; every other module (new, or never moved) follows
    # in the modules' own order (module.toml `order`). An id whose module is
    # gone is simply skipped, so an old list never breaks anything.

    def custom_order(self) -> list[str]:
        order = get_setting(CARD_ORDER_SETTING, [], ROOT)
        return [x for x in order if isinstance(x, str)] if isinstance(order, list) else []

    # ---- hidden modules (Lukas, 2026-11-10) ---------------------------------
    #
    # A module installed but not used on this setup. Hiding changes nothing
    # on disk but suite_local.json settings.hidden_modules: the module stays
    # installed, its service can still run. A hidden card is left out of the
    # list, of Start all, Open all GUIs, "Real hardware: all" and the Full
    # suite chip -- but a hidden module whose service is UP is shown anyway
    # (dimmed): something running must never vanish from the launcher.

    def hidden_ids(self) -> set[str]:
        ids = get_setting(HIDDEN_SETTING, [], ROOT)
        return {x for x in ids if isinstance(x, str)} if isinstance(ids, list) else set()

    def is_hidden(self, mid: str) -> bool:
        return mid in self.hidden_ids()

    def set_hidden(self, mid: str, hidden: bool):
        ids = self.hidden_ids()
        ids = (ids | {mid}) if hidden else (ids - {mid})
        set_setting(HIDDEN_SETTING, sorted(ids) or None, ROOT)
        card = self.cards.get(mid)
        name = card.spec.name if card is not None else mid
        self.log(f"{name}: hidden on this PC (Show hidden to bring it back)" if hidden
                 else f"{name}: shown again")
        self.layout_cards()
        self.build_profile_bar()
        self.sync_all_box()

    def in_use(self, card) -> bool:
        """False for a hidden module that is not running (out of sight)."""
        return not self.is_hidden(card.spec.id) or card.up or card.owns_service

    def _update_found_label(self):
        n_local = sum(not m.remote for m in self.found.modules)
        n_remote = len(self.found.modules) - n_local
        n_hidden = len(self.hidden_ids() & {m.id for m in self.found.modules})
        self.found_lbl.setText(f"   {n_local} local"
                               + (f" · {n_remote} remote" if n_remote else "")
                               + (f" · {n_hidden} hidden" if n_hidden else ""))
        self.show_hidden.setVisible(bool(n_hidden))
        if not n_hidden and self.show_hidden.isChecked():
            self.show_hidden.setChecked(False)

    def displayed_modules(self) -> list:
        """The instrument cards on screen now, in display order."""
        show_all = self.show_hidden.isChecked()
        return [m for m in self.ordered_modules() if m.id in self.cards
                and (show_all or self.in_use(self.cards[m.id]))]

    def has_custom_order(self) -> bool:
        return bool(self.custom_order())

    def ordered_modules(self) -> list:
        """INSTRUMENT modules in this PC's display order. The scan server and
        other coordinators are not in it: they are pinned above
        (pinned_modules) and never move."""
        rank = {mid: i for i, mid in enumerate(self.custom_order())}
        own = {m.id: i for i, m in enumerate(self.found.modules)}

        def place(m):
            if m.id in rank:
                return (0, rank[m.id], 0)
            # an instance never moved by hand follows its module ("scope#dwf"
            # right under "scope"), not the end of the list
            if m.instance and m.key in rank:
                return (0, rank[m.key], 1 + own[m.id])
            return (1, own[m.id], 0)
        return sorted([m for m in self.found.modules if m.is_instrument], key=place)

    def pinned_modules(self) -> list:
        """The coordinators (scan server), local first, in the modules' own order."""
        return [m for m in self.found.modules if not m.is_instrument]

    def layout_cards(self):
        """Pinned cards, the INSTRUMENTS label, then the instrument cards in
        display order; grey out the arrow that would move a card past either end."""
        pinned = [m for m in self.pinned_modules() if m.id in self.cards]
        shown = self.displayed_modules()
        hidden = self.hidden_ids()
        for spec in self.found.modules:
            card = self.cards.get(spec.id)
            if card is not None:
                self.vlist.removeWidget(card)
                card.setVisible(False)
        for spec in pinned + shown:
            card = self.cards[spec.id]
            card.setVisible(True)
            # a hidden module on screen (Show hidden, or running) is dimmed
            dim = spec.id in hidden
            if dim and card.graphicsEffect() is None:
                eff = QtWidgets.QGraphicsOpacityEffect(card); eff.setOpacity(0.55)
                card.setGraphicsEffect(eff)
            elif not dim and card.graphicsEffect() is not None:
                card.setGraphicsEffect(None)
        self.vlist.removeWidget(self.instr_tag)
        i = 0
        for spec in pinned:
            self.vlist.insertWidget(i, self.cards[spec.id]); i += 1
        # right under the scan server, whose web page it is
        self.web_card.setVisible(self.web_card.available)
        self.vlist.removeWidget(self.web_card)
        self.vlist.insertWidget(i, self.web_card); i += 1
        # the label only when there is something above it to be separated from
        self.vlist.insertWidget(i, self.instr_tag); i += 1
        self.instr_tag.setVisible(bool(pinned) or self.web_card.available)
        for k, spec in enumerate(shown):
            card = self.cards[spec.id]
            self.vlist.insertWidget(i + k, card)
            card.set_move_enabled(k > 0, k < len(shown) - 1)
        if hasattr(self, "found_lbl"):
            self._update_found_label()

    def move_card(self, mid: str, where: str):
        """where: 'up', 'down', 'top' or 'bottom'. Saves the whole resulting
        order, so the list means exactly what is on screen."""
        ids = [m.id for m in self.ordered_modules()]
        vis = [m.id for m in self.displayed_modules()]
        if mid not in ids or mid not in vis:
            return
        # past the next card ON SCREEN: a hidden one in between must not
        # swallow the click
        i = vis.index(mid)
        ids.remove(mid)
        if where == "up" and i > 0:
            ids.insert(ids.index(vis[i - 1]), mid)
        elif where == "down" and i < len(vis) - 1:
            ids.insert(ids.index(vis[i + 1]) + 1, mid)
        elif where == "top":
            ids.insert(0, mid)
        elif where == "bottom":
            ids.append(mid)
        else:
            return                   # already first / last on screen: nothing to do
        set_setting(CARD_ORDER_SETTING, ids, ROOT)
        self.layout_cards()

    def reset_card_order(self):
        set_setting(CARD_ORDER_SETTING, None, ROOT)
        self.layout_cards()
        self.log("card order reset to the modules' own order")

    def _on_probed(self, result: dict):
        hidden = self.hidden_ids()
        relayout = False
        for mid, up in result.items():
            card = self.cards.get(mid)
            if card is not None:
                relayout |= mid in hidden and card.up != up
                card.set_up(up)
        if relayout:
            self.layout_cards()      # a hidden module came up (shown) or went down

    def _on_held(self, entries: list):
        for card in self.cards.values():
            card.set_holdings(entries)

    def _on_described(self, mid: str, manifest):
        card = self.cards.get(mid)
        if card is None or not manifest:
            return
        if manifest.get("module") not in (None, card.spec.key):
            self.log(f"[{mid}] the service on {card.spec.host}:{card.spec.cmd} says it is "
                     f"'{manifest.get('module')}', not '{card.spec.key}' -- wrong port?", "warn")
            return
        save_cached_describe(mid, manifest)
        card.set_variables(manifest)

    def add_module(self) -> "AddModuleDialog":
        """Non-modal: an environment build takes minutes, the launcher stays usable."""
        dlg = AddModuleDialog(ROOT, self)
        dlg.installed.connect(lambda: self.rescan(force=True))
        dlg.setAttribute(QtCore.Qt.WA_DeleteOnClose)
        dlg.show()
        return dlg

    def show_instruments(self, scan: bool = True) -> "InstrumentsDialog":
        """Instruments on this PC (non-modal: it stays open next to the cards)."""
        dlg = getattr(self, "_instruments", None)
        if dlg is None:
            dlg = self._instruments = InstrumentsDialog(self.found.modules, self, log=self.log)
        dlg.modules = [m for m in self.found.modules if not m.remote]
        dlg.show(); dlg.raise_()
        if scan:
            dlg.scan()
        return dlg

    def show_security(self) -> SecurityDialog:
        """The Security window (non-modal: it stays open next to the cards)."""
        dlg = getattr(self, "_security", None)
        if dlg is None:
            dlg = self._security = SecurityDialog(
                self, modules=lambda: sorted({m.key for m in self.found.modules}),
                restart=self.restart_services, log=self.log,
                on_change=self.refresh_security_badge)
        else:
            dlg.refresh()
        dlg.show(); dlg.raise_()
        return dlg

    def show_ai_access(self) -> AiAccessDialog:
        """The AI access window (non-modal: it stays open next to the cards)."""
        dlg = getattr(self, "_ai_access", None)
        if dlg is None:
            dlg = self._ai_access = AiAccessDialog(
                self, root=ROOT, log=self.log, on_change=self.refresh_ai_badge)
        else:
            dlg.refresh()
        dlg.show(); dlg.raise_()
        return dlg

    def show_ssh(self) -> SshDialog:
        """The SSH window (non-modal, like Security and AI access)."""
        dlg = getattr(self, "_ssh", None)
        if dlg is None:
            dlg = self._ssh = SshDialog(
                self, tunnels=self.tunnels, log=self.log, on_change=self._ssh_list_changed,
                hosts={m.host for m in self.found.modules if m.remote})
        else:
            dlg.refresh()
        dlg.show(); dlg.raise_()
        return dlg

    def _ssh_list_changed(self):
        self.tunnels.sync()
        self._refresh_remote_cards()

    def _refresh_remote_cards(self):
        for card in self.cards.values():
            if card.spec.remote:
                card.set_spec(card.spec)      # its "through SSH" words
        self.prober.probe_now()

    def _on_ssh_changed(self, tunnel):
        words, color = ssh_state_text(tunnel)
        self.log(f"[ssh] {tunnel.host}: {words}" +
                 (f" -- {tunnel.message}" if tunnel.message else ""),
                 "warn" if color == "danger" else "info")
        self._refresh_remote_cards()
        if getattr(self, "_ssh", None) is not None:
            self._ssh.refresh()

    def refresh_ai_badge(self) -> None:
        try:
            s = ai_access.load(ROOT)
        except Exception:                   # a broken settings file must not break the window
            s = ai_access.AccessSettings()
        style_ai_badge(self.ai_badge, s)

    def refresh_security_badge(self) -> None:
        try:
            pol = secure.policy()
        except Exception:                   # a broken share must not break the window
            pol = {"mode": "off", "modules": []}
        style_badge(self.sec_badge, pol)

    def restart_services(self, keys) -> list[str]:
        """Stop (cleanly, as the Stop button does) and start again the
        services of these module keys that THIS launcher started -- after a
        policy change, so they pick up their new mode. A service started
        elsewhere is only named: close and start it in its own window."""
        wanted = {str(k).lower() for k in keys}
        done = []
        for card in self.local_cards():
            if card.spec.key.lower() not in wanted:
                continue
            if not card.owns_service:
                self.log(f"[{card.spec.id}] was not started by this launcher: restart it in "
                         f"its own window to follow the new policy.", "warn")
                continue
            self.log(f"[{card.spec.id}] restarting for the new security policy")
            card.stop_service()
            QtCore.QTimer.singleShot(800 + 500 * len(done), card.start_service)
            done.append(card.spec.id)
        missing = wanted - {c.spec.key.lower() for c in self.local_cards()}
        for k in sorted(missing):
            self.log(f"[{k}] runs on this PC but has no card here: restart it by hand.", "warn")
        return done

    def add_remote(self):
        dlg = AddRemoteDialog([m for m in self.found.modules
                               if not m.remote and not m.instance], self)
        if dlg.exec() == QtWidgets.QDialog.Accepted and dlg.added_id:
            self.log(f"added remote {dlg.added_id}")
            self.rescan(force=True)

    # ---- settings backup ----------------------------------------------------
    # The logic (what counts as a setting, zip-slip checks, the backup) lives in
    # suite_common.settings_bundle, where it is tested without Qt. Here there are
    # only file dialogs, a confirmation and log lines.

    def edit_setup_name(self, name: str | None = None) -> str | None:
        """Ask for (or set, in tests) this setup's name; '' clears it.

        Why a button (Lukas, 2026-10-05): the Catalogue filters runs by setup,
        and a PC set up from a git checkout never ran the installer that asks
        for it -- its files carried no setup at all. The measurement suite and
        the other windows read the new name when they next start."""
        if name is None:
            text, ok = QtWidgets.QInputDialog.getText(
                self, "Setup name",
                "Name of this setup (e.g. Cryostat 2, Optical bench).\n"
                "Every scan file records it; the Catalogue filters by it.\n"
                "Empty = no setup name.",
                text=setup_name() or "")
            if not ok:
                return None
            name = text
        name = (name or "").strip()
        set_setup_name(name or None, ROOT)
        self.title_lbl.setText(suite_title("Mission Control").upper())
        self.setWindowTitle(suite_title("Mission Control"))
        self.log(f"setup name: {name or '(none)'} -- open windows pick it up when they restart")
        return name

    def export_settings(self, path: str | None = None) -> Path | None:
        """Write this PC's settings into one .zip. `path` skips the file dialog."""
        if path is None:
            start = str(Path.home() / default_bundle_name())
            path, _ = QtWidgets.QFileDialog.getSaveFileName(
                self, "Export settings", start, "Settings bundle (*.zip)")
            if not path:
                return None
        dest = Path(path)
        try:
            saved = export_bundle(dest, ROOT)
        except OSError as e:
            self.log(f"could not export settings: {e}", "error")
            return None
        self.log(f"exported {len(saved)} settings file(s) to {dest}")
        return dest

    def import_settings(self, path: str | None = None, confirm: bool = True) -> ImportPlan | None:
        """Read a settings .zip back: plan, show, confirm, back up, write.
        `path` skips the file dialog; confirm=False skips the question (tests)."""
        if path is None:
            path, _ = QtWidgets.QFileDialog.getOpenFileName(
                self, "Import settings", str(Path.home()), "Settings bundle (*.zip)")
            if not path:
                return None
        try:
            plan = read_bundle(path, ROOT)
        except ValueError as e:
            self.log(str(e), "error")
            QtWidgets.QMessageBox.warning(self, "Import settings", str(e))
            return None
        for e in plan.skipped:
            self.log(f"settings import: skipped {e.path} ({e.reason})", "warn")
        if not plan.to_write:
            self.log(f"settings import: nothing to change ({len(plan.unchanged)} file(s) "
                     f"already identical, {len(plan.skipped)} skipped)")
            if confirm:
                QtWidgets.QMessageBox.information(self, "Import settings",
                                                  settings_summary(plan))
            return plan
        if confirm:
            plan = self._confirm_import(plan)
            if plan is None:
                self.log("settings import cancelled.")
                return None
            if not plan.to_write:
                self.log("settings import: nothing left to change.")
                return plan
        try:
            backup = apply_import(plan, ROOT)
        except OSError as e:
            self.log(f"settings import failed: {e}", "error")
            return None
        self.log(f"imported {len(plan.to_write)} settings file(s) from {Path(path).name}"
                 + (f"; the replaced ones are backed up in {backup}" if backup else ""))
        if any(c.owns_service for c in self.local_cards()):
            # Each service reads its .ini once, at start.
            self.log("services that are running still use their old settings: "
                     "restart them to load the imported ones.", "warn")
        # The imported files may change ports, remotes, real flags (suite_local.json)
        # and the profile chips (profiles.json): re-read both so the cards follow.
        self.profiles = load_profiles()
        self.rescan(force=True)
        return plan

    def _confirm_import(self, plan: ImportPlan) -> ImportPlan | None:
        """Ask before importing. Returns the plan to apply (possibly without
        its Python files), or None when the user cancelled.

        Security review 2026-11-26: what a bundle would switch on (real
        hardware, extra service arguments, remote hosts, another module
        catalog...) and any Python code in it are said in the dialog TEXT --
        they used to be only under "Show details", which nobody opens -- and
        the code is a second, separate question that defaults to No."""
        box = QtWidgets.QMessageBox(self)
        box.setWindowTitle("Import settings")
        box.setIcon(QtWidgets.QMessageBox.Warning if plan.overwrite
                    else QtWidgets.QMessageBox.Question)
        text = (f"Write {len(plan.to_write)} settings file(s)"
                + (f", replacing {len(plan.overwrite)}" if plan.overwrite else "") + "?")
        if plan.overwrite:
            text += ("\n\nThe files being replaced are first saved to a backup .zip in "
                     ".suite_cache -- import that one to undo.")
        if plan.touches_local_settings:
            text += (f"\n\n{LOCAL_FILE} is included: it holds this PC's ports, "
                     "real-hardware flags and remote hosts, and will be replaced by "
                     "those of the PC the bundle came from.")
            warns = plan.local_warnings()
            if warns:
                text += ("\n\nIt would set:\n" + "\n".join("  - " + w for w in warns[:12])
                         + ("\n  - ..." if len(warns) > 12 else ""))
        if plan.code_entries:
            text += (f"\n\nThe bundle also contains {len(plan.code_entries)} Python "
                     "file(s); you will be asked about them separately.")
        box.setText(text)
        box.setDetailedText(settings_summary(plan))
        box.setStandardButtons(QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.Cancel)
        box.setDefaultButton(QtWidgets.QMessageBox.Cancel)
        if box.exec() != QtWidgets.QMessageBox.Yes:
            return None
        if plan.code_entries:
            names = "\n".join("  " + e.path for e in plan.code_entries)
            ans = QtWidgets.QMessageBox.warning(
                self, "Import settings: Python code",
                "These files are PROGRAMS, not settings. The measurement suite runs "
                f"them every time it starts:\n\n{names}\n\nImport them only if you "
                "know who wrote them and trust them. Import the code too?",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
                QtWidgets.QMessageBox.No)
            if ans != QtWidgets.QMessageBox.Yes:
                plan = plan.without_code()
        return plan

    # ---- helpers ----------------------------------------------------------

    def local_cards(self) -> list[ModuleCard]:
        """Local cards in use here (a hidden, stopped module is left out)."""
        return [self.cards[m.id] for m in self.found.modules
                if not m.remote and m.id in self.cards and self.in_use(self.cards[m.id])]

    def _set_all_real(self, on: bool):
        for card in self.local_cards():
            if not card.spec.is_instrument:
                continue                # the scan server has no "real" mode
            set_real(card.spec.id, on, ROOT)
            card.spec.real = on
            card.real_check.setChecked(on)
        self.sync_all_box()

    def sync_all_box(self):
        cards = self.local_cards()
        self.real_check.blockSignals(True)
        cards = [c for c in cards if c.spec.is_instrument]
        self.real_check.setChecked(bool(cards) and all(c.spec.real for c in cards))
        self.real_check.blockSignals(False)

    def log(self, msg: str, level: str = "info"):
        color = {"error": C["danger"], "warn": C["accent_hi"]}.get(level, C["muted"])
        stamp = time.strftime("%H:%M:%S")
        # escaped: a traceback line "in <module>" is text, not an HTML tag (it
        # used to vanish from the pane)
        self.logbox.appendHtml(
            f'<span style="color:{C["accent_dim"]}">{stamp}</span> '
            f'<span style="color:{color}">{html.escape(str(msg))}</span>')
        write_log_line(msg, level)

    # ---- profiles ---------------------------------------------------------

    def build_profile_bar(self):
        while self.profile_bar.count():
            w = self.profile_bar.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        hidden = self.hidden_ids()
        full = dict(name=FULL_SUITE, members=[m.id for m in self.found.modules
                                              if not m.remote and m.id not in hidden])
        for prof in self.profiles + [full]:
            present = [self.cards[k].spec.name for k in prof["members"] if k in self.cards]
            missing = [k for k in prof["members"] if k not in self.cards]
            if not present and prof is not full:
                continue          # nothing of it installed here: no dead button
            btn = QtWidgets.QPushButton(prof["name"])
            btn.setObjectName("profile")
            tip = f"Bring up: {', '.join(present) or '(nothing available)'}"
            if missing:
                tip += f"\nNot found on this PC: {', '.join(missing)}"
            btn.setToolTip(tip)
            btn.clicked.connect(lambda _=False, p=prof: self.activate_profile(p))
            self.profile_bar.addWidget(btn)

    def activate_profile(self, profile: dict, open_guis: bool = True):
        members = [self.cards[k] for k in profile["members"] if k in self.cards]
        if not members:
            self.log(f"profile '{profile['name']}' has no modules available here.", "warn")
            return
        self.log(f"profile '{profile['name']}' → {', '.join(c.spec.name for c in members)}")
        if self.exclusive_check.isChecked():
            ids = {c.spec.id for c in members}
            for c in self.cards.values():
                if c.spec.id not in ids and c.owns_service:
                    self.log(f"exclusive: stopping {c.spec.name}")
                    c.stop_service()
        self._bring_up(members, open_guis)

    def _bring_up(self, members: list[ModuleCard], open_guis: bool):
        """Start these cards' services (dependency order, staggered) and then,
        if asked, open their GUIs once the services had time to bind. The ONE
        path for a profile chip and for "From data file...", so both behave
        the same way."""
        for c in members:
            c.set_active(True)
        QtCore.QTimer.singleShot(1600, lambda cs=list(members): [c.set_active(False) for c in cs])
        self._start_cards([c for c in members if c.spec.can_start])
        if open_guis:
            n_local = sum(c.spec.can_start for c in members)
            base = n_local * 500 + 800           # let services bind before GUIs connect
            for j, c in enumerate([c for c in members if c.spec.has_gui]):
                QtCore.QTimer.singleShot(base + j * 400,
                                         lambda c=c: c.open_gui(if_open="raise"))

    def _start_cards(self, cards: list[ModuleCard]):
        """Start services in dependency order (start_after), staggered."""
        by_id = {c.spec.id: c for c in cards}
        ordered = start_order([c.spec for c in cards])
        for i, spec in enumerate(ordered):
            QtCore.QTimer.singleShot(i * 500, by_id[spec.id].start_service)

    def add_profile(self, name: str, members: list[str]) -> dict:
        """Add a profile (or replace the one with this name) and save it."""
        prof = dict(name=name, members=list(members))
        self.profiles = [p for p in self.profiles if p["name"] != name] + [prof]
        try:
            save_profiles(self.profiles)
            self.log(f"saved profile '{name}' ({len(members)} module(s)) to {PROFILES_FILE.name}.")
        except OSError as e:
            self.log(f"could not save profiles.json: {e}", "error")
        self.build_profile_bar()
        return prof

    # ---- start the modules a data file used ------------------------------
    # The file is read by scan-core (this launcher has no netCDF reader and
    # must not import scan-core): datafile_start.run_helper runs
    # `python -m scan_core.file_modules FILE` in scan-core's environment, in a
    # thread, and the answer comes back through the Bridge (gotcha #21: the
    # window must never wait for another process).

    @staticmethod
    def _dropped_nc(event) -> str | None:
        md = event.mimeData()
        if not md.hasUrls():
            return None
        for url in md.urls():
            path = url.toLocalFile()
            if path and path.lower().endswith(".nc"):
                return path
        return None

    def dragEnterEvent(self, event):                    # noqa: N802 (Qt name)
        if self._dropped_nc(event):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dropEvent(self, event):                         # noqa: N802 (Qt name)
        path = self._dropped_nc(event)
        if path:
            event.acceptProposedAction()
            self.start_for_data_file(path)
        else:
            super().dropEvent(event)

    def start_for_data_file(self, path: str | None = None, runner=None) -> bool:
        """Read which modules `path` (asked for when None) was measured with,
        in the background; the dialog opens when the answer arrives. False if
        nothing was started (cancelled, or a file is still being read).
        `runner` replaces subprocess.run (tests)."""
        if self._file_reading:
            self.log(f"still reading {Path(self._file_reading).name} -- one file at a time.", "warn")
            return False
        if path is None:
            start = get_setting("data_dir", None, ROOT) or str(ROOT)
            path, _ = QtWidgets.QFileDialog.getOpenFileName(
                self, "Start the modules a data file used", str(start),
                "Scan data (*.nc);;All files (*)")
            if not path:
                return False
        self._file_reading = path
        self.file_btn.setEnabled(False)
        self.log(f"reading which modules {Path(path).name} used (scan-core)...")
        kwargs = {"runner": runner} if runner is not None else {}

        def work():
            try:
                result = run_helper(ROOT, path, find_uv, **kwargs)
            except Exception as exc:              # never lose the button to a crash
                result = {"file": path, "modules": [], "error": str(exc)}
            self.bridge.file_modules.emit(path, result)

        threading.Thread(target=work, daemon=True, name="file-modules").start()
        return True

    def _on_file_modules(self, path: str, result):
        self._file_reading = None
        self.file_btn.setEnabled(True)
        self.show_file_modules(path, result)

    def show_file_modules(self, path: str, result: dict, modal: bool = True):
        """The dialog for the helper's answer. modal=False returns it unopened
        (tests); otherwise runs it and acts on the choice."""
        name = Path(path).name
        if result.get("error") and not result.get("modules"):
            self.log(f"{name}: {result['error']}", "error")
            if modal:
                QtWidgets.QMessageBox.warning(
                    self, "Start for a data file",
                    f"Could not tell which modules {name} used:\n\n{result['error']}")
            return None
        up = {mid: c.up for mid, c in self.cards.items()}
        owned = {mid for mid, c in self.cards.items() if c.owns_service}
        rows = plan_rows(result, self.found.modules, up, owned)
        self.log(f"{name} used: " + ", ".join(f"{r.slug} ({r.state})" for r in rows))
        for r in rows:
            if r.warning:
                self.log(f"[{r.card_id}] {r.warning}", "warn")
        dlg = DataFileDialog(path, result, rows, self)
        if not modal:
            return dlg
        if dlg.exec() == QtWidgets.QDialog.Accepted and dlg.action:
            ids = dlg.profile_ids() if dlg.action == "profile" else dlg.ticked_ids()
            self.apply_file_choice(dlg.action, ids, Path(path).stem,
                                   path=path, recall=dlg.recall)
        return dlg

    def apply_file_choice(self, action: str, ids: list[str], stem: str,
                          profile_name: str | None = None, path=None,
                          recall: bool = False):
        """Do what the data-file dialog chose with the ticked card ids:
        "start" (services), "start_guis" (services, then GUIs), "profile", or
        "recall" (only open the suite's recall list). With `recall` (and a
        path) the suite is opened with --recall after a start, once the
        services had time to come up; the suite itself then waits until they
        are connected."""
        if action == "recall":
            if path is not None:
                self.open_suite(recall=path)
            return
        cards = [self.cards[i] for i in ids if i in self.cards]
        if not cards and action in ("start", "start_guis") and recall and path is not None:
            # everything already runs: nothing to start, just the recall
            self.open_suite(recall=path)
            return
        if not cards:
            self.log("nothing ticked.", "warn")
            return
        if action in ("start", "start_guis"):
            self.log(f"data file {stem} -> {', '.join(c.spec.name for c in cards)}")
            self._bring_up(cards, open_guis=action == "start_guis")
            if recall and path is not None:
                n_local = sum(c.spec.can_start for c in cards)
                QtCore.QTimer.singleShot(n_local * 500 + 2000,
                                         lambda p=path: self.open_suite(recall=p))
        elif action == "profile":
            name = profile_name
            if name is None:
                name, ok = QtWidgets.QInputDialog.getText(
                    self, "Save as profile", "Profile name:", text=stem)
                if not ok:
                    return
            name = (name or "").strip()
            if not name or name == FULL_SUITE:
                self.log(f"'{name}' cannot be a profile name.", "warn")
                return
            self.add_profile(name, [c.spec.id for c in cards])

    def edit_profiles(self):
        dlg = ProfileEditor(self.profiles, self.found.modules, self)
        if dlg.exec() == QtWidgets.QDialog.Accepted:
            self.profiles = dlg.result_profiles()
            try:
                save_profiles(self.profiles)
                self.log(f"saved {len(self.profiles)} profile(s) to {PROFILES_FILE.name}.")
            except OSError as e:
                self.log(f"could not save profiles.json: {e}", "error")
            self.build_profile_bar()

    # ---- global actions ---------------------------------------------------

    def start_all(self):
        self.log("starting all local services…")
        self._start_cards([c for c in self.local_cards() if c.spec.can_start])

    def open_all_guis(self):
        self.log("opening all GUIs…")
        for i, card in enumerate([c for c in self.cards.values()
                                  if c.spec.has_gui and self.in_use(c)
                                  and self._gui_worth_opening_alone(c)]):
            # an open GUI is brought to the front, not opened twice
            QtCore.QTimer.singleShot(i * 400, lambda c=card: c.open_gui(if_open="raise"))

    @staticmethod
    def _gui_worth_opening_alone(card) -> bool:
        """Whether "Open all GUIs" should open this card's GUI right now.

        An instrument's GUI is useful even with its service down (it runs its
        own simulator). A coordinator's GUI is not: the Scan server's GUI
        is the measurement suite watching that server, so with the server down
        it is just a second suite window watching nothing (Blue Box,
        2026-11-10: two suite windows after Open all GUIs). Its own GUI button
        still opens it on request."""
        if card.spec.is_instrument:
            return True
        return bool(card.up or card._service_starting())

    def open_suite(self, recall=None):
        """Open scan-core's measurement suite (one instance).

        No ZeroMQ of our own: the suite discovers the same modules we do and
        connects to the ones that are running. `recall` = a measurement whose
        "Recall settings" list the suite opens once its instruments are
        connected (--recall). An already open suite cannot be handed a file,
        so then the log says where to find it there.
        """
        running = self.suite_proc is not None and \
            self.suite_proc.state() != QtCore.QProcess.NotRunning
        if recall is not None and running:
            self.log(f"the measurement suite is already open: recall the settings of "
                     f"{Path(recall).name} there (Data tab > Recall settings...).", "warn")
            return
        # only a real path: a stray bool (a Qt signal's "checked") is not a file
        extra = ["--recall", str(recall)] if isinstance(recall, (str, Path)) and str(recall) else []
        self.suite_proc = self._open_app(SUITE_SCRIPT, "suite", "measurement suite",
                                         self.suite_proc, extra_args=extra)

    def open_viewer(self):
        """Open the data viewer (one instance). It needs no running service."""
        self.viewer_proc = self._open_app(VIEWER_SCRIPT, "viewer", "data viewer",
                                          self.viewer_proc)

    def open_catalogue(self):
        """Open the run catalogue (one instance): search saved runs; a
        double-click opens one in the data viewer. Needs no running service."""
        self.catalogue_proc = self._open_app(CATALOGUE_SCRIPT, "catalogue", "catalogue",
                                             self.catalogue_proc)

    def _open_app(self, script: str, tag: str, what: str,
                  running: QtCore.QProcess | None,
                  extra_args: list | None = None) -> QtCore.QProcess | None:
        """Start one of scan-core's applications, its output piped into the log
        as [tag]. Returns the process to keep (the running one if already open)."""
        project = ROOT / SUITE_DIR
        if not (project / script).is_file():
            self.log(f"no {what} at {project / script}", "error")
            return running
        if running is not None and running.state() != QtCore.QProcess.NotRunning:
            # one instance only: a second click brings the open one to the front
            if window_focus.bring_to_front(int(running.processId() or 0)):
                self.log(f"the {what} is already open: brought to the front.")
            else:
                self.log(f"the {what} is already open.")
            return running
        prog, args = build_command(project, script, list(extra_args or []), gui=True,
                                   prefer_venv=False)
        proc = QtCore.QProcess(self)
        proc.setWorkingDirectory(str(project))
        proc.setProgram(prog)
        proc.setArguments(args)
        env = QtCore.QProcessEnvironment.systemEnvironment()
        env.insert(ENDPOINTS_ENV, endpoints_json(self.found.modules))
        env.insert("PYTHONUNBUFFERED", "1")
        proc.setProcessEnvironment(env)
        proc.setProcessChannelMode(QtCore.QProcess.MergedChannels)
        proc.readyReadStandardOutput.connect(lambda p=proc, t=tag: self._pipe_app(p, t))
        proc.errorOccurred.connect(
            lambda err, pr=prog, t=tag: self.log(f"[{t}] failed to start '{pr}'", "error")
            if err == QtCore.QProcess.ProcessError.FailedToStart else None)
        self.log(f"[{tag}] {prog} {' '.join(args)}  (cwd={project.name})")
        proc.start()
        return proc

    def _pipe_app(self, proc, tag: str):
        text = bytes(proc.readAllStandardOutput()).decode(errors="replace")
        for line in text.splitlines():
            if line.strip():
                self.log(f"[{tag}] {line.rstrip()}", line_level(line))

    def stop_all(self):
        self.log("stopping all launcher-owned services…")
        for card in self.cards.values():
            if card.owns_service:
                card.stop_service()

    def closeEvent(self, ev: QtGui.QCloseEvent):
        self.rescan_timer.stop()
        self.badge_timer.stop()
        self.prober.stop()
        # Stop owned services PROPERLY: closing the window used to call
        # terminate() and move on, and the QProcess objects then died with the
        # window -- a hard kill, which can leave hardware (the PM16) stuck.
        for card in self.cards.values():
            if card.owns_service:
                card.stop_service()
        self.web_card.stop()
        self.tunnels.stop()           # last: a remote GUI may still be saying goodbye
        super().closeEvent(ev)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="AaltoFlow Mission Control")
    ap.add_argument("--theme", choices=["dark", "light"], default=None,
                    help="UI theme for this launch (default: %s)" % DEFAULT_THEME)
    args = ap.parse_args(argv)

    set_theme(args.theme or DEFAULT_THEME)      # BEFORE any widget is built
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    # The module's own icon in the title bar, Alt-Tab and the taskbar.
    from theme import apply_window_icon
    apply_window_icon(app)
    app.setStyle("Fusion")
    apply_palette(app)
    app.setStyleSheet(build_stylesheet())
    win = MainWindow()
    win.show()
    QtCore.QTimer.singleShot(1500, win.web_card.autostart)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
