"""Run the Signaloc 2100 lock-in control service.

    uv run scripts/run_service.py                          # simulated Signaloc + PEM
    uv run scripts/run_service.py --real --port COM8       # the real one
    uv run scripts/run_service.py --config signaloc.ini

--real needs `uv sync --extra gui --extra real` (pyserial).

Two Signalocs in the lab = two services: add an instance in Mission Control
(docs/DEVELOPER_NOTES.md 4g) with its own ports and its own --port. The COM
port is claimed (hwlock), so two services can never drive one instrument.

The service owns the lock-in and exposes it over ZeroMQ:
  * commands on tcp://0.0.0.0:5641   (REP)
  * status   on tcp://0.0.0.0:5642   (PUB, 10 Hz)

Drive it with:
    uv run scripts/signaloc_console.py --connect <host>
"""

from __future__ import annotations

import argparse
import os
import sys

_SRC = os.path.join(os.path.dirname(__file__), "..", "src")
if os.path.isdir(_SRC):
    sys.path.insert(0, os.path.abspath(_SRC))

from signaloc.config import Config
from signaloc.hwlock import HardwareBusy
from signaloc.lockin import SignalocLockIn
from signaloc.sim_system import build_sim_system
from signaloc.net.service import SignalocService, PortInUse
from signaloc.net.protocol import DEFAULT_CMD_PORT, DEFAULT_PUB_PORT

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
    ap = argparse.ArgumentParser(description="Signaloc 2100 lock-in control service")
    ap.add_argument("--host", default="0.0.0.0", help="bind address (default: all interfaces)")
    ap.add_argument("--cmd-port", type=int, default=DEFAULT_CMD_PORT)
    ap.add_argument("--pub-port", type=int, default=DEFAULT_PUB_PORT)
    ap.add_argument("--real", action="store_true",
                    help="drive the real Signaloc over its serial port (needs pyserial); "
                         "default is simulated")
    ap.add_argument("--port", default=None,
                    help="serial port of the real Signaloc, e.g. COM8 (default: from config)")
    ap.add_argument("--config", default=None, help="the .ini to start from AND save gain / time constant / "
                         "reference changes to (relative = this module's folder; "
                         "default: signaloc.ini there)")
    args = ap.parse_args()

    config = startup_config_path(args.config, "signaloc.ini")
    cfg = Config.load(config) if config else Config()
    if config:
        print(f"config: {config}")

    if args.real:
        from signaloc.backends.serial_signaloc import SerialSignaloc
        hw = cfg.hardware
        if args.port:
            hw.port = args.port
        backend = SerialSignaloc(hw.port, baud=hw.baud, timeout_s=hw.timeout_s,
                                 command_delay_s=hw.command_delay_s)
        lockin = SignalocLockIn(backend, cfg)
        print(f"REAL backend -> {hw.port}")
    else:
        lockin, _ = build_sim_system(cfg)
        print("SIMULATED backend (no hardware needed)")
    # Changes of gain, time constant and reference are saved back to the SAME
    # file, so the next start writes what was used last (like gm08). With no
    # .ini yet, the first change creates signaloc.ini in the module folder.
    lockin.config_path = config or startup_config_path("signaloc.ini", "signaloc.ini")
    print(f"settings saved to: {lockin.config_path}")

    try:
        SignalocService(lockin, host=args.host, cmd_port=args.cmd_port,
                     pub_port=args.pub_port).serve_forever()
    except PortInUse as exc:
        # The command or status port is taken (a second copy, or an orphan --
        # gotcha #7). Nothing was opened: the sockets are bound BEFORE the
        # instrument. One line in the launcher log and a non-zero exit, instead
        # of a deaf service that holds the instrument (gotcha #39).
        print(f"signaloc service: cannot start: {exc}", file=sys.stderr)
        return 2
    except HardwareBusy as exc:
        # Another service already drives this COM port (hwlock). Say so in
        # ONE line -- the launcher shows it in its log -- and exit non-zero.
        # The claim failed BEFORE open() sent anything, so the instrument
        # belongs to the other service and we have touched nothing.
        # (The message is ASCII: gotcha #14.)
        print(f"signaloc: cannot start: {exc}", file=sys.stderr)
        return EXIT_HARDWARE_BUSY
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
