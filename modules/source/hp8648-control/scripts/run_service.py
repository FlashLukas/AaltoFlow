"""Run the HP 8648D control service.

    uv run scripts/run_service.py                       # simulated generator
    uv run scripts/run_service.py --real                # real 8648D over GPIB
    uv run scripts/run_service.py --real --visa GPIB0::19::INSTR
    uv run scripts/run_service.py --cmd-port 5619 --pub-port 5620

The service owns the generator and exposes it over ZeroMQ:
  * commands on tcp://0.0.0.0:<cmd-port>   (REP)
  * status   on tcp://0.0.0.0:<pub-port>   (PUB, 5 Hz)

At start the service READS the generator and adopts its state (RF, frequency,
level, modulation) without changing anything. The RF output is switched OFF
when the service stops (Ctrl-C, the `shutdown` verb, or the launcher's Stop). Drive it with:
    uv run scripts/hp8648_console.py --connect <host>
"""

from __future__ import annotations

import argparse
import os
import sys

_SRC = os.path.join(os.path.dirname(__file__), "..", "src")
if os.path.isdir(_SRC):
    sys.path.insert(0, os.path.abspath(_SRC))

from hp8648.config import Config
from hp8648.hwlock import HardwareBusy
from hp8648.source import SignalSource
from hp8648.sim_system import build_sim_system
from hp8648.net.service import Hp8648Service, PortInUse
from hp8648.net.protocol import DEFAULT_CMD_PORT, DEFAULT_PUB_PORT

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
    ap = argparse.ArgumentParser(description="HP 8648D RF generator control service")
    ap.add_argument("--host", default="0.0.0.0", help="bind address (default: all interfaces)")
    ap.add_argument("--cmd-port", type=int, default=DEFAULT_CMD_PORT)
    ap.add_argument("--pub-port", type=int, default=DEFAULT_PUB_PORT)
    ap.add_argument("--real", action="store_true",
                    help="drive the real 8648D over GPIB (needs the `real` extra); default is simulated")
    ap.add_argument("--visa", default=None,
                    help="VISA resource of the real 8648D (default: from config, GPIB0::19::INSTR)")
    ap.add_argument("--config", default=None, help="path to a .ini config (relative = this module's folder; "
                         "default: hp8648.ini there, if it exists)")
    args = ap.parse_args()

    config = startup_config_path(args.config, "hp8648.ini")
    cfg = Config.load(config) if config else Config()
    if config:
        print(f"config: {config}")

    if args.real:
        from hp8648.backends.visa_8648 import Visa8648
        resource = args.visa or cfg.hardware.visa_resource
        backend = Visa8648(resource, timeout_ms=cfg.hardware.visa_timeout_ms)
        src = SignalSource(backend, cfg)
        print(f"REAL backend -> {resource}")
    else:
        src, _ = build_sim_system(cfg)
        print("SIMULATED backend (no hardware needed)")

    service = Hp8648Service(src, host=args.host, cmd_port=args.cmd_port, pub_port=args.pub_port)
    try:
        service.serve_forever()
    except PortInUse as exc:
        # The command or status port is taken (a second copy, or an orphan --
        # gotcha #7). Nothing was opened: the sockets are bound BEFORE the
        # instrument. One line in the launcher log and a non-zero exit, instead
        # of a deaf service that holds the instrument (gotcha #39).
        print(f"hp8648 service: cannot start: {exc}", file=sys.stderr)
        return 2
    except HardwareBusy as exc:
        # Another service (a second hp8648, or any module pointed at this GPIB
        # address) already drives the generator. We never opened it, so there
        # is nothing to switch off: say who holds it, in one line, and exit.
        print(f"hp8648: cannot start: {exc}", file=sys.stderr)
        return EXIT_HARDWARE_BUSY
    except Exception as exc:
        # A failed open (no VISA, nothing at the address, timeout) has already
        # released the address and closed the session inside the backend. One
        # readable line in the launcher log instead of a traceback.
        print(f"hp8648: cannot start: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
