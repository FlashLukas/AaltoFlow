"""Which .ini the service starts from (INSTRUMENT_MODULE_GUIDE.md section 4,
"The settings file"), 2026-12-09.

On the lab PC the Signaloc service never read signaloc.ini: Mission Control
starts a plain module without --config, and the script then used the
built-in defaults -- so the gain / time constant / reference written in the
.ini were never applied at start. Now: --config wins (relative = the module
folder), else signaloc.ini in the module folder if it exists, else defaults.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]


def _script():
    spec = importlib.util.spec_from_file_location("signaloc_run_service",
                                                  HERE / "scripts" / "run_service.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_without_config_the_module_folders_ini_is_used_if_there_is_one(tmp_path):
    rs = _script()
    name = "test-startup-default.ini"          # never the real signaloc.ini
    path = HERE / name
    assert not path.exists()
    assert rs.startup_config_path(None, name) is None          # nothing there: defaults
    try:
        path.write_text("[demod]" + chr(10), encoding="utf-8")
        assert Path(rs.startup_config_path(None, name)) == path
    finally:
        path.unlink()


def test_config_absolute_and_relative(tmp_path, monkeypatch):
    rs = _script()
    absolute = tmp_path / "x.ini"
    assert Path(rs.startup_config_path(str(absolute), "signaloc.ini")) == absolute
    # a relative name that is not a file from the current folder means the
    # module folder (Mission Control passes an instance's file that way)
    monkeypatch.chdir(tmp_path)
    assert Path(rs.startup_config_path("signaloc-T.ini", "signaloc.ini")) == HERE / "signaloc-T.ini"
    (tmp_path / "here.ini").write_text("", encoding="utf-8")
    assert Path(rs.startup_config_path("here.ini", "signaloc.ini")) == Path("here.ini")


def test_the_service_script_starts_from_the_ini_it_is_given(tmp_path):
    """The script itself, as Mission Control starts an instance: --config with
    a file whose [demod] time constant the simulated lock-in must then hold."""
    import os
    import subprocess
    import sys
    import time

    from signaloc import tables
    from signaloc.config import Config
    from signaloc.net.client import SignalocClient

    tc = tables.TC_LABELS[3]
    cfg = Config()
    cfg.demod.time_constant = tc
    ini = tmp_path / "start.ini"
    cfg.save(str(ini))
    cmd, pub = 17971, 17972                      # scratch ports, not the service's own
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    proc = subprocess.Popen([sys.executable, str(HERE / "scripts" / "run_service.py"),
                             "--config", str(ini), "--cmd-port", str(cmd), "--pub-port", str(pub)],
                            cwd=str(HERE), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, env=env)
    try:
        first = proc.stdout.readline().strip()
        assert first == f"config: {ini}"
        cli = SignalocClient(host="127.0.0.1", cmd_port=cmd, pub_port=pub, timeout_ms=3000)
        try:
            deadline = time.time() + 20
            got = None
            while time.time() < deadline:
                try:
                    got = cli.status().time_constant      # WRITTEN to the lock-in at start
                    if got:
                        break
                except Exception:
                    time.sleep(0.2)
            assert got == tc
            # a change over the wire is saved back to the same file
            cli.set_time_constant(tables.TC_LABELS[5])
            deadline = time.time() + 10
            while time.time() < deadline and                     Config.load(str(ini)).demod.time_constant != tables.TC_LABELS[5]:
                time.sleep(0.1)
            assert Config.load(str(ini)).demod.time_constant == tables.TC_LABELS[5]
        finally:
            cli.shutdown()
    finally:
        proc.kill()
        proc.wait(10)
