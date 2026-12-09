"""Run the PM400 power / energy meter control service.

    uv run scripts/run_service.py                 # simulated console (head from config [sim])
    uv run scripts/run_service.py --real          # the real PM400 (first one found)
    uv run scripts/run_service.py --real --resource USB0::0x1313::0x807D::000000000::INSTR
    uv run scripts/run_service.py --config pm400.ini

The service owns the console and exposes it over ZeroMQ:
  * commands on tcp://0.0.0.0:5617   (REP)
  * status   on tcp://0.0.0.0:5618   (PUB, 10 Hz)

Close Thorlabs OPM first: while it runs it holds the console.
Drive it with:
    uv run scripts/pm400_console.py --connect <host>
"""

from __future__ import annotations

import argparse
import os
import sys

_SRC = os.path.join(os.path.dirname(__file__), "..", "src")
if os.path.isdir(_SRC):
    sys.path.insert(0, os.path.abspath(_SRC))

from pm400.config import Config
from pm400.meter import Pm400Meter
from pm400.sim_system import build_sim_system
from pm400.net.service import Pm400Service, PortInUse
from pm400.net.protocol import DEFAULT_CMD_PORT, DEFAULT_PUB_PORT
from pm400.hwlock import HardwareBusy

# Exit code 4 = "this instrument is already in use by another service"
# (hwlock.py). The SAME number in every AaltoFlow module, so the launcher or a
# script can tell this case apart from other start failures by the number alone.
EXIT_HARDWARE_BUSY = 4


def startup_config_path(arg, default_name):
    """The .ini this service starts from -- the SAME rule in every module
    (INSTRUMENT_MODULE_GUIDE.md, "The settings file"):

      --config FILE   that file; a relative name means this module's folder
                      (Mission Control passes an instance's own settings file)
      no --config     <key>.ini in this module's folder, if there is one
      otherwise       None: the built-in defaults

    Before 2026-12-09 this service ignored the .ini next to it unless --config
    was given, and Mission Control gives --config only to an instance -- so on
    the lab PC the Signaloc never read the start values written in its .ini.
    """
    from pathlib import Path
    here = Path(__file__).resolve().parents[1]
    if arg:
        path = Path(arg)
        if not path.is_absolute() and not path.is_file():
            path = here / path
        return str(path)
    default = here / default_name
    return str(default) if default.is_file() else None


def main() -> int:
    ap = argparse.ArgumentParser(description="Thorlabs PM400 power/energy meter control service")
    ap.add_argument("--host", default="0.0.0.0", help="bind address (default: all interfaces)")
    ap.add_argument("--cmd-port", type=int, default=DEFAULT_CMD_PORT)
    ap.add_argument("--pub-port", type=int, default=DEFAULT_PUB_PORT)
    ap.add_argument("--real", action="store_true",
                    help="drive the real PM400 through Thorlabs TLPMX; default is simulated")
    ap.add_argument("--resource", default=None,
                    help="TLPMX resource name (default: from config, else the first meter found)")
    ap.add_argument("--config", default=None, help="path to a .ini config (relative = this module's folder; "
                         "default: pm400.ini there, if it exists)")
    args = ap.parse_args()

    config = startup_config_path(args.config, "pm400.ini")
    cfg = Config.load(config) if config else Config()
    if config:
        print(f"config: {config}")

    if args.real:
        from pm400.backends.tlpmx import TLPMXConsole
        hw = cfg.hardware
        if args.resource:
            hw.resource = args.resource
        backend = TLPMXConsole(hw.resource, dll_path=hw.dll_path,
                               timeout_ms=hw.timeout_ms, channel=hw.channel)
        meter = Pm400Meter(backend, cfg)
        print(f"REAL backend -> {hw.resource or 'first Thorlabs power meter found'}")
    else:
        meter, _ = build_sim_system(cfg)
        print(f"SIMULATED backend (no hardware needed), head: {cfg.sim.head}")

    try:
        Pm400Service(meter, host=args.host, cmd_port=args.cmd_port,
                    pub_port=args.pub_port).serve_forever()
    except PortInUse as exc:
        # The command or status port is taken (a second copy, or an orphan --
        # gotcha #7). Nothing was opened: the sockets are bound BEFORE the
        # instrument. One line in the launcher log and a non-zero exit, instead
        # of a deaf service that holds the instrument (gotcha #39).
        print(f"pm400 service: cannot start: {exc}", file=sys.stderr)
        return 2
    except HardwareBusy as exc:
        # Another AaltoFlow service already drives this console (suite rule:
        # one physical instrument, one service). This is an expected situation,
        # not a bug, so ONE readable line instead of a traceback. The meter was
        # never opened (the claim comes before TLPMX_init), so there is nothing
        # to close and nothing is sent to a console that is not ours.
        print(f"pm400: cannot start: {exc}", file=sys.stderr)
        return EXIT_HARDWARE_BUSY
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
