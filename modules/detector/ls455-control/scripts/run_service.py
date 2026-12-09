"""Run the gaussmeter control service.

    uv run scripts/run_service.py                 # simulated meter
    uv run scripts/run_service.py --real          # the real 455 at the configured VISA resource
    uv run scripts/run_service.py --real --resource ASRL3::INSTR
    uv run scripts/run_service.py --config ls455.ini

The service owns the meter and exposes it over ZeroMQ:
  * commands on tcp://0.0.0.0:5615   (REP)
  * status   on tcp://0.0.0.0:5616   (PUB, 10 Hz)

Every field on the wire is in mT. `measured_field_mT` in the status stream is
the live DC field, so another module can subscribe to it as a field source.
Drive it with:
    uv run scripts/ls455_console.py --connect <host>
"""

from __future__ import annotations

import argparse
import os
import sys

_SRC = os.path.join(os.path.dirname(__file__), "..", "src")
if os.path.isdir(_SRC):
    sys.path.insert(0, os.path.abspath(_SRC))

from ls455.config import Config
from ls455.hwlock import HardwareBusy
from ls455.gaussmeter import Gaussmeter
from ls455.sim_system import build_sim_system
from ls455.net.service import Ls455Service, PortInUse
from ls455.net.protocol import DEFAULT_CMD_PORT, DEFAULT_PUB_PORT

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
    ap = argparse.ArgumentParser(description="Lake Shore 455 gaussmeter control service")
    ap.add_argument("--host", default="0.0.0.0", help="bind address (default: all interfaces)")
    ap.add_argument("--cmd-port", type=int, default=DEFAULT_CMD_PORT)
    ap.add_argument("--pub-port", type=int, default=DEFAULT_PUB_PORT)
    ap.add_argument("--sim-probe", choices=["HSE", "HST", "UHS"], default="HSE",
                    help="simulator only: which probe family the simulated meter has "
                         "(the geometry is hardware.probe_geometry, axial by default)")
    ap.add_argument("--real", action="store_true",
                    help="drive the real meter through pyvisa; default is simulated")
    ap.add_argument("--resource", default=None,
                    help="VISA resource, e.g. GPIB0::12::INSTR or ASRL3::INSTR (default: from config)")
    ap.add_argument("--config", default=None, help="path to a .ini config (relative = this module's folder; "
                         "default: ls455.ini there, if it exists)")
    args = ap.parse_args()

    config = startup_config_path(args.config, "ls455.ini")
    cfg = Config.load(config) if config else Config()
    if config:
        print(f"config: {config}")

    if args.real:
        from ls455.backends.ls455 import LakeShore455
        hw = cfg.hardware
        if args.resource:
            hw.resource = args.resource
        backend = LakeShore455(hw.resource, baud_rate=hw.baud_rate, timeout_ms=hw.timeout_ms,
                               command_gap_s=hw.command_gap_s, zero_time_s=hw.zero_time_s)
        meter = Gaussmeter(backend, cfg)
        print(f"REAL backend -> {hw.resource}")
    else:
        meter, _ = build_sim_system(cfg, probe=args.sim_probe)
        print("SIMULATED backend (no hardware needed)")

    svc = Ls455Service(meter, host=args.host, cmd_port=args.cmd_port,
                       pub_port=args.pub_port)
    try:
        svc.serve_forever()
    except PortInUse as exc:
        # The command or status port is taken (a second copy, or an orphan --
        # gotcha #7). Nothing was opened: the sockets are bound BEFORE the
        # instrument. One line in the launcher log and a non-zero exit, instead
        # of a deaf service that holds the instrument (gotcha #39).
        print(f"ls455 service: cannot start: {exc}", file=sys.stderr)
        return 2
    except HardwareBusy as exc:
        # Another service (this module or another pointed at the same GPIB
        # address / COM port) owns the meter. One clear line, no traceback,
        # non-zero exit so the launcher shows the start failed. Nothing is
        # sent to the meter: we never opened it, and the brain's start()
        # failed before the poll thread or the ZeroMQ sockets existed.
        print(f"ls455: cannot start: {exc}", file=sys.stderr)
        return EXIT_HARDWARE_BUSY
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
