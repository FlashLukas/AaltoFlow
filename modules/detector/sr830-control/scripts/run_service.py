"""Run the SR830 lock-in control service.

    uv run scripts/run_service.py                                   # simulated SR830
    uv run scripts/run_service.py --real                            # the real one (GPIB0::8)
    uv run scripts/run_service.py --real --resource GPIB0::12::INSTR
    uv run scripts/run_service.py --config sr830.ini

--real needs `uv sync --extra gui --extra real` and a VISA library with a GPIB
driver (NI-VISA + NI-488.2) on this PC.

The service owns the lock-in and exposes it over ZeroMQ:
  * commands on tcp://0.0.0.0:5599   (REP)
  * status   on tcp://0.0.0.0:5600   (PUB, 10 Hz)

Drive it with:
    uv run scripts/sr830_console.py --connect <host>
"""

from __future__ import annotations

import argparse
import os
import sys

_SRC = os.path.join(os.path.dirname(__file__), "..", "src")
if os.path.isdir(_SRC):
    sys.path.insert(0, os.path.abspath(_SRC))

from sr830.config import Config
from sr830.hwlock import HardwareBusy
from sr830.lockin import DspLockIn
from sr830.sim_system import build_sim_system
from sr830.net.service import Sr830Service, PortInUse
from sr830.net.protocol import DEFAULT_CMD_PORT, DEFAULT_PUB_PORT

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
    ap = argparse.ArgumentParser(description="SR830 lock-in control service")
    ap.add_argument("--host", default="0.0.0.0", help="bind address (default: all interfaces)")
    ap.add_argument("--cmd-port", type=int, default=DEFAULT_CMD_PORT)
    ap.add_argument("--pub-port", type=int, default=DEFAULT_PUB_PORT)
    ap.add_argument("--real", action="store_true",
                    help="drive the real SR830 over GPIB (needs pyvisa + a VISA library); "
                         "default is simulated")
    ap.add_argument("--resource", default=None,
                    help="VISA resource of the real SR830, e.g. GPIB0::8::INSTR "
                         "(default: from config)")
    ap.add_argument("--config", default=None, help="path to a .ini config (relative = this module's folder; "
                         "default: sr830.ini there, if it exists)")
    args = ap.parse_args()

    config = startup_config_path(args.config, "sr830.ini")
    cfg = Config.load(config) if config else Config()
    if config:
        print(f"config: {config}")

    if args.real:
        from sr830.backends.visa_sr830 import VisaSR830
        hw = cfg.hardware
        if args.resource:
            hw.resource = args.resource
        backend = VisaSR830(hw.resource, timeout_ms=hw.timeout_ms,
                            front_panel_override=hw.front_panel_override)
        lockin = DspLockIn(backend, cfg)
        print(f"REAL backend -> {hw.resource}")
    else:
        lockin, _ = build_sim_system(cfg)
        print("SIMULATED backend (no hardware needed)")

    try:
        Sr830Service(lockin, host=args.host, cmd_port=args.cmd_port,
                     pub_port=args.pub_port).serve_forever()
    except PortInUse as exc:
        # The command or status port is taken (a second copy, or an orphan --
        # gotcha #7). Nothing was opened: the sockets are bound BEFORE the
        # instrument. One line in the launcher log and a non-zero exit, instead
        # of a deaf service that holds the instrument (gotcha #39).
        print(f"sr830 service: cannot start: {exc}", file=sys.stderr)
        return 2
    except HardwareBusy as exc:
        # Another service already drives this GPIB address (hwlock). Say so in
        # ONE line -- the launcher shows it in its log -- and exit non-zero.
        # No shutdown/"make outputs safe" here on purpose: the claim failed
        # BEFORE open() sent anything, so the SR830 belongs to the other
        # service and we must not touch its SINE OUT or AUX OUTs.
        # (The message is ASCII: gotcha #14.)
        print(f"sr830: cannot start: {exc}", file=sys.stderr)
        return EXIT_HARDWARE_BUSY
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
