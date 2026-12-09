"""Run the Keithley 2450 SourceMeter control service.

    uv run scripts/run_service.py                       # simulated 2450 + pretend sample
    uv run scripts/run_service.py --real                # real 2450 over VISA (SCPI)
    uv run scripts/run_service.py --real --visa "USB0::0x05E6::0x2450::<serial>::INSTR"
    uv run scripts/run_service.py --cmd-port 5623 --pub-port 5624

The service owns the instrument and exposes it over ZeroMQ:
  * commands on tcp://0.0.0.0:<cmd-port>   (REP)
  * status   on tcp://0.0.0.0:<pub-port>   (PUB, 10 Hz)
Start-up only READS the 2450 and adopts its state (the output is left as it
was found); the output is switched off on shutdown.
Drive it with:
    uv run scripts/k2450_console.py --connect <host>
"""

from __future__ import annotations

import argparse
import os
import sys

_SRC = os.path.join(os.path.dirname(__file__), "..", "src")
if os.path.isdir(_SRC):
    sys.path.insert(0, os.path.abspath(_SRC))

from k2450.config import Config
from k2450.smu import SourceMeter
from k2450.sim_system import build_sim_system
from k2450.net.service import K2450Service, PortInUse
from k2450.net.protocol import DEFAULT_CMD_PORT, DEFAULT_PUB_PORT
from k2450.hwlock import HardwareBusy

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
    ap = argparse.ArgumentParser(description="Keithley 2450 SourceMeter control service")
    ap.add_argument("--host", default="0.0.0.0", help="bind address (default: all interfaces)")
    ap.add_argument("--cmd-port", type=int, default=DEFAULT_CMD_PORT)
    ap.add_argument("--pub-port", type=int, default=DEFAULT_PUB_PORT)
    ap.add_argument("--real", action="store_true",
                    help="drive the real 2450 over VISA (needs the 'real' extra); default is simulated")
    ap.add_argument("--visa", default=None,
                    help="VISA resource of the 2450 (default: hardware.visa_resource in the config)")
    ap.add_argument("--config", default=None, help="path to a .ini config (relative = this module's folder; "
                         "default: k2450.ini there, if it exists)")
    args = ap.parse_args()

    config = startup_config_path(args.config, "k2450.ini")
    cfg = Config.load(config) if config else Config()
    if config:
        print(f"config: {config}")

    if args.real:
        from k2450.backends.scpi_2450 import VisaK2450
        hw = cfg.hardware
        resource = args.visa or hw.visa_resource
        backend = VisaK2450(resource, visa_library=hw.visa_library,
                            timeout_ms=hw.visa_timeout_ms, terminals=hw.terminals)
        smu = SourceMeter(backend, cfg)
        print(f"REAL backend -> {resource}")
    else:
        smu, _ = build_sim_system(cfg)
        print(f"SIMULATED backend (no hardware needed), pretend sample: {cfg.sim.load}")

    service = K2450Service(smu, host=args.host, cmd_port=args.cmd_port, pub_port=args.pub_port)
    try:
        service.serve_forever()
    except PortInUse as exc:
        # The command or status port is taken (a second copy, or an orphan --
        # gotcha #7). Nothing was opened: the sockets are bound BEFORE the
        # instrument. One line in the launcher log and a non-zero exit, instead
        # of a deaf service that holds the instrument (gotcha #39).
        print(f"k2450 service: cannot start: {exc}", file=sys.stderr)
        return 2
    except HardwareBusy as exc:
        # Another service (another k2450, or any module pointed at this VISA
        # address) already drives this 2450. We never opened it, so there is
        # nothing to switch off or close: serve_forever only reaches its
        # shutdown (output OFF) AFTER a successful start. One line, and exit.
        print(f"k2450: cannot start: {exc}", file=sys.stderr)
        return EXIT_HARDWARE_BUSY
    except RuntimeError as exc:
        # pyvisa missing, wrong command set (*LANG), resource not found ...:
        # one readable line in the launcher log instead of a traceback.
        print(f"k2450: cannot start: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
