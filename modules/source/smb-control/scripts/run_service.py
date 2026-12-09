"""Run the SMB100A control service.

    uv run scripts/run_service.py                       # simulated generator
    uv run scripts/run_service.py --real                # real SMB100A over GPIB
    uv run scripts/run_service.py --real --visa GPIB0::28::INSTR
    uv run scripts/run_service.py --cmd-port 5557 --pub-port 5558

The service owns the generator and exposes it over ZeroMQ:
  * commands on tcp://0.0.0.0:<cmd-port>   (REP)
  * status   on tcp://0.0.0.0:<pub-port>   (PUB, 5 Hz)

Default ports are 5557 / 5558 so this runs happily next to the magnet service
(5555 / 5556). Drive it with:
    uv run scripts/rf_console.py --connect <host>
"""

from __future__ import annotations

import argparse
import os
import sys

_SRC = os.path.join(os.path.dirname(__file__), "..", "src")
if os.path.isdir(_SRC):
    sys.path.insert(0, os.path.abspath(_SRC))

from smb.config import Config
from smb.generator import Generator
from smb.sim_system import build_sim_system
from smb.net.service import SmbService, PortInUse
from smb.net.protocol import DEFAULT_CMD_PORT, DEFAULT_PUB_PORT
from smb.hwlock import HardwareBusy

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
    ap = argparse.ArgumentParser(description="SMB100A RF generator control service")
    ap.add_argument("--host", default="0.0.0.0", help="bind address (default: all interfaces)")
    ap.add_argument("--cmd-port", type=int, default=DEFAULT_CMD_PORT)
    ap.add_argument("--pub-port", type=int, default=DEFAULT_PUB_PORT)
    ap.add_argument("--real", action="store_true",
                    help="drive the real SMB100A over GPIB (needs pyvisa); default is simulated")
    ap.add_argument("--visa", default=None,
                    help="VISA resource of the real SMB100A (default: from config, GPIB0::28::INSTR)")
    ap.add_argument("--config", default=None, help="path to a .ini config (relative = this module's folder; "
                         "default: smb.ini there, if it exists)")
    args = ap.parse_args()

    config = startup_config_path(args.config, "smb.ini")
    cfg = Config.load(config) if config else Config()
    if config:
        print(f"config: {config}")

    if args.real:
        from smb.backends.visa_scpi import VisaSMB100A
        resource = args.visa or cfg.hardware.smb_visa
        backend = VisaSMB100A(resource,
                              timeout_ms=cfg.hardware.visa_timeout_ms,
                              settle_s=cfg.hardware.settle_s)
        gen = Generator(backend, cfg)
        print(f"REAL backend -> {resource}")
    else:
        gen, _ = build_sim_system(cfg)
        print("SIMULATED backend (no hardware needed)")

    service = SmbService(gen, host=args.host, cmd_port=args.cmd_port, pub_port=args.pub_port)
    try:
        service.serve_forever()
    except PortInUse as exc:
        # The command or status port is taken (a second copy, or an orphan --
        # gotcha #7). Nothing was opened: the sockets are bound BEFORE the
        # instrument. One line in the launcher log and a non-zero exit, instead
        # of a deaf service that holds the instrument (gotcha #39).
        print(f"smb service: cannot start: {exc}", file=sys.stderr)
        return 2
    except HardwareBusy as exc:
        # Another service already drives this SMB100A (hwlock: one physical
        # instrument, one service). One clear line on stderr, no traceback.
        # Nothing is shut down: open() stopped at the claim, before the first
        # byte, so the "RF off" of a normal stop must NOT go to a generator
        # that somebody else owns (and Generator.shutdown only sends it when
        # the backend really opened).
        print(f"smb service: not started: {exc}", file=sys.stderr)
        return EXIT_HARDWARE_BUSY
    except Exception as exc:
        # Opening the generator happens in serve_forever -> start. Say plainly
        # what went wrong instead of a traceback in the launcher log. The
        # backend already dropped its VISA session and its address claim.
        print(f"smb service: could not start: {type(exc).__name__}: {exc}", file=sys.stderr)
        if args.real:
            print("  check: the SMB100A is on, the GPIB address is right (NI MAX), "
                  "and pyvisa is installed", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
