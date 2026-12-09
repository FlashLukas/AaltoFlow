"""Run the optical-chopper control service.

    uv run scripts/run_service.py                       # simulated MC2000B
    uv run scripts/run_service.py --real                # real MC2000B (needs --extra real)
    uv run scripts/run_service.py --real --port COM7
    uv run scripts/run_service.py --cmd-port 5609 --pub-port 5610

The service owns the controller and exposes it over ZeroMQ:
  * commands on tcp://0.0.0.0:<cmd-port>   (REP)
  * status   on tcp://0.0.0.0:<pub-port>   (PUB, 5 Hz)

It ADOPTS the chopper's state (a running wheel keeps running) and leaves it as
it is on exit, unless hardware.stop_on_exit is set. Drive it with:
    uv run scripts/chopper_console.py --connect <host>
"""

from __future__ import annotations

import argparse
import os
import sys

_SRC = os.path.join(os.path.dirname(__file__), "..", "src")
if os.path.isdir(_SRC):
    sys.path.insert(0, os.path.abspath(_SRC))

from chopper.config import Config
from chopper.hwlock import HardwareBusy
from chopper.chopper import Chopper
from chopper.sim_system import build_sim_system
from chopper.net.service import ChopperService, PortInUse
from chopper.net.protocol import DEFAULT_CMD_PORT, DEFAULT_PUB_PORT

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
    ap = argparse.ArgumentParser(description="Thorlabs MC2000B optical chopper service")
    ap.add_argument("--host", default="0.0.0.0", help="bind address (default: all interfaces)")
    ap.add_argument("--cmd-port", type=int, default=DEFAULT_CMD_PORT)
    ap.add_argument("--pub-port", type=int, default=DEFAULT_PUB_PORT)
    ap.add_argument("--real", action="store_true",
                    help="drive the real MC2000B over USB serial (needs pyserial: "
                         "uv sync --extra gui --extra real); default is simulated")
    ap.add_argument("--port", default=None,
                    help="COM port of the real MC2000B (default: from config)")
    ap.add_argument("--config", default=None, help="path to a .ini config (relative = this module's folder; "
                         "default: chopper.ini there, if it exists)")
    args = ap.parse_args()

    config = startup_config_path(args.config, "chopper.ini")
    cfg = Config.load(config) if config else Config()
    if config:
        print(f"config: {config}")

    if args.real:
        from chopper.backends.mc2000b import SerialMC2000B
        port = args.port or cfg.hardware.port
        backend = SerialMC2000B(port, baud=cfg.hardware.baud,
                                timeout_s=cfg.hardware.timeout_s,
                                quiet_on_open=cfg.hardware.quiet_on_open)
        ch = Chopper(backend, cfg, simulated=False)
        print(f"REAL backend -> {port}")
    else:
        ch, _ = build_sim_system(cfg)
        print("SIMULATED backend (no hardware needed)")

    service = ChopperService(ch, host=args.host, cmd_port=args.cmd_port, pub_port=args.pub_port)
    try:
        service.serve_forever()
    except PortInUse as exc:
        # The command or status port is taken (a second copy, or an orphan --
        # gotcha #7). Nothing was opened: the sockets are bound BEFORE the
        # instrument. One line in the launcher log and a non-zero exit, instead
        # of a deaf service that holds the instrument (gotcha #39).
        print(f"chopper service: cannot start: {exc}", file=sys.stderr)
        return 2
    except HardwareBusy as exc:
        # Another service already drives this chopper (same COM port). One
        # clear line, no traceback, non-zero exit. We never opened the port,
        # so there is nothing to put in standby or close here -- the brain's
        # shutdown() is not called and no command reaches the other's unit.
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_HARDWARE_BUSY
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
