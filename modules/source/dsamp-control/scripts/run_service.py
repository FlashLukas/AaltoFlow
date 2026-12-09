"""Run the RF-amplifier control service.

    uv run scripts/run_service.py                       # simulated amplifier
    uv run scripts/run_service.py --real                # real amplifier, port from config
    uv run scripts/run_service.py --real --port COM7
    uv run scripts/run_service.py --cmd-port 5593 --pub-port 5594

The service owns the amplifier and exposes it over ZeroMQ:
  * commands on tcp://0.0.0.0:<cmd-port>   (REP)
  * status   on tcp://0.0.0.0:<pub-port>   (PUB, 5 Hz)

At start the service only READS the amplifier (stage on/off, gain) and adopts
it; it switches the stage OFF when it stops (Ctrl-C, the launcher's Stop, the
`shutdown` verb). If another service already holds the COM port (hwlock), it
exits at once with one line on stderr and exit code 3. Drive it with:
    uv run scripts/dsamp_console.py --connect <host>

--real needs pyserial:  uv sync --extra gui --extra real
"""

from __future__ import annotations

import argparse
import os
import sys

_SRC = os.path.join(os.path.dirname(__file__), "..", "src")
if os.path.isdir(_SRC):
    sys.path.insert(0, os.path.abspath(_SRC))

from dsamp.amplifier import Amplifier
from dsamp.config import Config
from dsamp.hwlock import HardwareBusy
from dsamp.net.protocol import DEFAULT_CMD_PORT, DEFAULT_PUB_PORT
from dsamp.net.service import DsampService, PortInUse
from dsamp.sim_system import build_sim_system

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
    ap = argparse.ArgumentParser(description="DS Instruments RF amplifier control service")
    ap.add_argument("--host", default="0.0.0.0", help="bind address (default: all interfaces)")
    ap.add_argument("--cmd-port", type=int, default=DEFAULT_CMD_PORT)
    ap.add_argument("--pub-port", type=int, default=DEFAULT_PUB_PORT)
    ap.add_argument("--real", action="store_true",
                    help="drive the real amplifier over its USB COM port (needs pyserial); "
                         "default is simulated")
    ap.add_argument("--port", default=None,
                    help="COM port of the real amplifier (default: from config, hardware.port)")
    ap.add_argument("--config", default=None, help="path to a .ini config (relative = this module's folder; "
                         "default: dsamp.ini there, if it exists)")
    args = ap.parse_args()

    config = startup_config_path(args.config, "dsamp.ini")
    cfg = Config.load(config) if config else Config()
    if config:
        print(f"config: {config}")

    if args.real:
        from dsamp.backends.dsi_serial import DsiSerialAmp
        port = args.port or cfg.hardware.port
        backend = DsiSerialAmp(port, baud=cfg.hardware.baud,
                               timeout_s=cfg.hardware.timeout_s,
                               buttons_on_exit=cfg.hardware.buttons_on_exit)
        amp = Amplifier(backend, cfg)
        print(f"REAL backend -> {port}")
    else:
        amp, _ = build_sim_system(cfg)
        print("SIMULATED backend (no hardware needed)")

    service = DsampService(amp, host=args.host, cmd_port=args.cmd_port, pub_port=args.pub_port)
    try:
        service.serve_forever()
    except PortInUse as exc:
        # The command or status port is taken (a second copy, or an orphan --
        # gotcha #7). Nothing was opened: the sockets are bound BEFORE the
        # instrument. One line in the launcher log and a non-zero exit, instead
        # of a deaf service that holds the instrument (gotcha #39).
        print(f"dsamp service: cannot start: {exc}", file=sys.stderr)
        return 2
    except HardwareBusy as exc:
        # Another service (another dsamp, or any module pointed at this COM
        # port) already holds the amplifier. We never opened it, so there is
        # nothing to switch off: say who holds it, in one line, and exit.
        print(f"dsamp: cannot start: {exc}", file=sys.stderr)
        return EXIT_HARDWARE_BUSY
    except OSError as exc:
        # pyserial's SerialException is an OSError: wrong COM port, cable out,
        # port held by a non-AaltoFlow program. One readable line, no traceback.
        print(f"dsamp: cannot open the amplifier: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
