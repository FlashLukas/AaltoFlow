"""ai_access.py -- what an AI assistant (Claude, over MCP) may do with this lab.

The AaltoFlow MCP server (scan-core/scripts/run_mcp.py, scan_core/mcp_server.py)
lets an assistant such as Claude Desktop or Claude Code look at the scan
server, read measurements and -- only if the lab allows it -- define and run
scans. It is a CLIENT of the scan server like any measurement suite: it opens
no port of its own and every scan still goes through the scan server's checks
(limits from `describe`, control, encryption keys).

This file is the ONE place that decides what the assistant may do, so the
Mission Control window ("AI access...") and the MCP server cannot disagree:

  * the LEVEL, stored in this PC's suite_local.json ("settings" ->
    "ai_access"), read by the MCP server at EVERY tool call -- so switching it
    to "off" in Mission Control stops the assistant at once, without
    restarting it (a kill switch);
  * the assistant's own limits on a scan (points, scans per request) -- tighter
    than the instruments' limits, which the scan server enforces anyway;
  * which folders it may read scan definitions from, and where it may write
    the drafts a person then loads and submits;
  * the entry in Claude Desktop's configuration that starts the server, and
    the command that adds it to Claude Code.

Levels (each includes the ones before it):

  off      every tool refuses (the default: nothing is allowed until a person
           chose a level in Mission Control)
  read     status, parameters, queue, log, measurements, loading and
           VALIDATING scan definitions -- nothing changes anywhere
  propose  + save a scan definition as a DRAFT file; a person opens it in the
           measurement suite's Scan tab and starts it (propose, then approve)
  run      + submit scans, add them to the running queue, edit the queue,
           pause / resume / abort, answer a pause

Honest limits (README, "AI access"):
  * the level is a guard for an assistant that uses the MCP tools. An
    assistant that ALSO has a shell on this PC (Claude Code) can run any
    script the user could; there the hard boundaries are the scan server's
    (control, one scan per instrument, the instruments' limits) and the
    encryption keys, not this file;
  * suite_local.json can be edited by anyone who can edit the suite folder.

Standard library only (like all of suite-common); no Qt, no zmq.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .fileio import replace_retry
from .modules import default_root, get_setting, set_setting

#: the key under "settings" in suite_local.json
SETTING = "ai_access"
#: the levels, from nothing to most; each includes the ones before it
LEVELS = ("off", "read", "propose", "run")
#: one plain sentence per level (Mission Control shows these)
LEVEL_TEXT = {
    "off": "The assistant can do nothing. Every tool answers that AI access is off.",
    "read": "The assistant can look: status, parameters, the queue, the log, saved "
            "measurements, the setup's notes, and it can check a scan definition. "
            "Nothing changes.",
    "propose": "As 'read', and it can save a scan definition as a draft file (a "
               "person opens the draft in the Scan tab and starts it) and add what it "
               "learned to the setup's notes (added at the end, never changed).",
    "run": "As 'propose', and it can start scans, add them to the queue, edit the "
           "queue, pause, resume and abort. Control and the instruments' limits "
           "still apply.",
}
#: the name of the server in Claude's configuration
SERVER_NAME = "aaltoflow"

#: defaults: a scan of more points than this is refused by the MCP server
#: (the scan server has no limit of its own); a person can raise it
DEFAULT_MAX_POINTS = 20000
#: scans in one request (a queue of more is refused)
DEFAULT_MAX_SCANS = 5


@dataclass
class AccessSettings:
    level: str = "off"
    #: "host:port" of the scan server; "" = this PC's own (as discovered)
    server: str = ""
    max_points: int = DEFAULT_MAX_POINTS
    max_scans: int = DEFAULT_MAX_SCANS
    #: folders the assistant may READ scan definitions (.yaml, .nc) from,
    #: besides scan-core/recipes and the drafts folder
    recipe_dirs: list[str] = field(default_factory=list)
    #: where "propose" writes drafts; "" = <data folder>/ai_drafts
    drafts_dir: str = ""

    def allows(self, needed: str) -> bool:
        """True when this level includes `needed` ("read", "propose", "run")."""
        return level_rank(self.level) >= level_rank(needed) > 0


def level_rank(level: str) -> int:
    """0 for off (and anything unknown: fail closed), 1..3 for the others."""
    try:
        return LEVELS.index(level)
    except ValueError:
        return 0


def _int(v, default: int, lo: int, hi: int) -> int:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return default
    return min(max(n, lo), hi)


def from_dict(d) -> AccessSettings:
    """Settings from what suite_local.json holds; anything odd -> its default,
    and an unknown level -> "off" (a typo must never grant more)."""
    d = d if isinstance(d, dict) else {}
    level = d.get("level") if d.get("level") in LEVELS else "off"
    dirs = d.get("recipe_dirs")
    dirs = [str(x) for x in dirs if isinstance(x, str) and x.strip()] \
        if isinstance(dirs, list) else []
    return AccessSettings(
        level=level,
        server=str(d.get("server") or "").strip(),
        max_points=_int(d.get("max_points"), DEFAULT_MAX_POINTS, 1, 10**9),
        max_scans=_int(d.get("max_scans"), DEFAULT_MAX_SCANS, 1, 1000),
        recipe_dirs=dirs,
        drafts_dir=str(d.get("drafts_dir") or "").strip(),
    )


def load(root: Path | None = None) -> AccessSettings:
    """This PC's AI-access settings (off when never set)."""
    return from_dict(get_setting(SETTING, None, root))


def save(settings: AccessSettings, root: Path | None = None) -> None:
    """Remember them in suite_local.json (atomically, like every setting)."""
    set_setting(SETTING, asdict(from_dict(asdict(settings))), root)


# ───────────────────────────── starting the server ─────────────────────────────

def scan_core_dir(root: Path | None = None) -> Path:
    return Path(root or default_root()) / "scan-core"


def mcp_script(root: Path | None = None) -> Path:
    return scan_core_dir(root) / "scripts" / "run_mcp.py"


def _venv_python(project: Path) -> Path | None:
    # the same two places as Mission Control's venv_python (Windows, then POSIX)
    for cand in (project / ".venv" / "Scripts" / "python.exe",
                 project / ".venv" / "bin" / "python"):
        if cand.exists():
            return cand
    return None


def server_entry(root: Path | None = None) -> dict:
    """The {"command", "args", "env"} that starts the MCP server -- what goes
    into Claude Desktop's configuration under mcpServers.aaltoflow.

    scan-core's own interpreter when its .venv exists (fast, and it never
    re-syncs the environment behind the user's back); otherwise `uv run` in
    scan-core. AALTOFLOW_ROOT pins the suite folder, so the server reads THIS
    suite's settings whatever folder Claude starts it in."""
    root = Path(root or default_root()).resolve()
    project, script = scan_core_dir(root), mcp_script(root)
    py = _venv_python(project)
    if py is not None:
        command, args = str(py), [str(script)]
    else:
        command = shutil.which("uv") or "uv"
        args = ["run", "--project", str(project), "python", str(script)]
    env = {"AALTOFLOW_ROOT": str(root)}
    # A security folder moved on purpose (AALTOFLOW_SECURITY_DIR, e.g. out of
    # %LOCALAPPDATA%, which the Claude desktop app redirects -- gotcha #49)
    # travels along, so the server uses the same key as Mission Control.
    sec = os.environ.get("AALTOFLOW_SECURITY_DIR")
    if sec:
        env["AALTOFLOW_SECURITY_DIR"] = sec
    return {"command": command, "args": args, "env": env}


def claude_code_command(root: Path | None = None) -> str:
    """The command that adds the server to Claude Code (for every project of
    this user: --scope user). Typed once in a terminal.

    The server NAME comes before the -e options: -e takes any number of
    values, so a name after it is read as one more KEY=value and the command
    fails ("Invalid environment variable format: aaltoflow")."""
    e = server_entry(root)
    env = " ".join(f"-e {k}={_quote(v)}" for k, v in e["env"].items())
    parts = " ".join(_quote(x) for x in [e["command"], *e["args"]])
    return f"claude mcp add --scope user {SERVER_NAME} {env} -- {parts}"


def _quote(s: str) -> str:
    s = str(s)
    return f'"{s}"' if (" " in s or not s) else s


def desktop_config_path() -> Path:
    """Claude Desktop's configuration file on this PC (it may not exist yet).

    Windows: %APPDATA%\\Claude\\claude_desktop_config.json. The desktop app is
    an MSIX package (gotcha #49): what IT writes into %APPDATA% lands in the
    package's private copy (...\\Packages\\Claude_<id>\\LocalCache\\Roaming),
    and from then on it reads THAT file. So: the private file when it exists
    (the app has written its configuration), else the real one -- which the
    app reads as long as it has no private copy. Never a NEW file in the
    private folder: it would hide the user's real configuration (and every
    other server in it) from the app.  # VERIFY on a Store install
    macOS: ~/Library/Application Support/Claude/...; Linux: ~/.config/Claude/..."""
    name = "claude_desktop_config.json"
    if sys.platform.startswith("win"):
        local = os.environ.get("LOCALAPPDATA")
        if local:
            for pkg in sorted(Path(local, "Packages").glob("Claude_*")):
                cand = pkg / "LocalCache" / "Roaming" / "Claude" / name
                if cand.is_file():
                    return cand
        appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(appdata) / "Claude" / name
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Claude" / name
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "Claude" / name


class ConfigError(RuntimeError):
    """Claude Desktop's configuration could not be read or written (the
    message says what to do; Mission Control shows it as a line, never a
    traceback)."""


def _read_config(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text("utf-8-sig"))
    except ValueError as exc:
        # never overwrite a file we cannot read: it may hold other servers
        raise ConfigError(f"{path} is not valid JSON ({exc}); fix or remove it, "
                          f"then try again") from exc
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path} does not hold a JSON object; fix or remove it")
    return data


def _write_config(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        # one copy of the file as it was before AaltoFlow first touched it
        backup = path.with_name(path.name + ".before-aaltoflow")
        if not backup.exists():
            shutil.copy2(path, backup)
    fd, tmp = tempfile.mkstemp(prefix=".claude_config.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
            fh.write("\n")
        replace_retry(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def desktop_status(root: Path | None = None, path: Path | None = None) -> str:
    """"absent" (no entry), "current" (the entry starts THIS suite's server)
    or "different" (an entry named aaltoflow that starts something else --
    another checkout, a moved folder). "unreadable" for a broken file."""
    path = Path(path or desktop_config_path())
    try:
        data = _read_config(path)
    except ConfigError:
        return "unreadable"
    entry = (data.get("mcpServers") or {}).get(SERVER_NAME)
    if not entry:
        return "absent"
    return "current" if entry == server_entry(root) else "different"


def install_desktop(root: Path | None = None, path: Path | None = None) -> Path:
    """Add (or update) the aaltoflow entry in Claude Desktop's configuration,
    keeping every other server and setting. Claude Desktop reads it when it
    starts: quit and reopen it afterwards."""
    path = Path(path or desktop_config_path())
    data = _read_config(path)
    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        servers = data["mcpServers"] = {}
    servers[SERVER_NAME] = server_entry(root)
    _write_config(path, data)
    return path


def remove_desktop(path: Path | None = None) -> bool:
    """Take the aaltoflow entry out again; False when there was none."""
    path = Path(path or desktop_config_path())
    data = _read_config(path)
    servers = data.get("mcpServers")
    if not isinstance(servers, dict) or SERVER_NAME not in servers:
        return False
    del servers[SERVER_NAME]
    _write_config(path, data)
    return True


__all__ = ["AccessSettings", "ConfigError", "DEFAULT_MAX_POINTS", "DEFAULT_MAX_SCANS",
           "LEVELS", "LEVEL_TEXT", "SERVER_NAME", "SETTING", "claude_code_command",
           "desktop_config_path", "desktop_status", "from_dict", "install_desktop",
           "level_rank", "load", "mcp_script", "remove_desktop", "save",
           "scan_core_dir", "server_entry"]
