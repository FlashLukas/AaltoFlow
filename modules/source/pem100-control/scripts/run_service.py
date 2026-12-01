"""Run the PEM-100 photoelastic-modulator control service.

    uv run scripts/run_service.py                       # simulated controller
    uv run --extra real scripts/run_service.py --real   # the real PEM-100 (RS-232)
    uv run --extra real scripts/run_service.py --real --port COM4
    uv run scripts/run_service.py --config kerr.ini --cmd-port 5641 --pub-port 5642

The service owns the controller and exposes it over ZeroMQ:
  * commands on tcp://0.0.0.0:<cmd-port>   (REP)
  * status   on tcp://0.0.0.0:<pub-port>   (PUB, 5 Hz)

Two PEMs on one PC (Kerr and Faraday arms): add a second INSTANCE in Mission
Control (the + on the card) with its own ports and its own --config file
naming its COM port (docs/DEVELOPER_NOTES.md section 4g). Without --config the
service uses pem100.ini in this folder if this PC saved one.

--real needs the `real` extra (pyserial):  uv sync --extra gui --extra real
Drive it with:  uv run scripts/pem100_console.py --connect <host>
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

_SRC = os.path.join(os.path.dirname(__file__), "..", "src")
if os.path.isdir(_SRC):
    sys.path.insert(0, os.path.abspath(_SRC))

from pem100.config import Config
from pem100.modulator import Modulator
from pem100.sim_system import build_sim_system
from pem100.net.service import Pem100Service, PortInUse
from pem100.net.protocol import DEFAULT_CMD_PORT, DEFAULT_PUB_PORT
from pem100.hwlock import HardwareBusy

# Exit code 4 = "this instrument is already in use by another service"
# (hwlock.py). The SAME number in every AaltoFlow module.
EXIT_HARDWARE_BUSY = 4


def main() -> int:
    ap = argparse.ArgumentParser(description="Hinds PEM-100 photoelastic modulator service")
    ap.add_argument("--host", default="0.0.0.0", help="bind address (default: all interfaces)")
    ap.add_argument("--cmd-port", type=int, default=DEFAULT_CMD_PORT)
    ap.add_argument("--pub-port", type=int, default=DEFAULT_PUB_PORT)
    ap.add_argument("--real", action="store_true",
                    help="drive the real PEM-100 over RS-232 (needs the `real` extra); "
                         "default is simulated")
    ap.add_argument("--port", default=None,
                    help="serial port of the controller, e.g. COM4 (default: from config)")
    ap.add_argument("--config", default=None,
                    help="path to a .ini config (relative = this module's folder)")
    args = ap.parse_args()

    here = Path(__file__).resolve().parents[1]
    config = args.config
    if config is None and (here / "pem100.ini").is_file():
        config = str(here / "pem100.ini")
    if config is not None and not Path(config).is_absolute() and not Path(config).is_file():
        config = str(here / config)          # an instance's config, named relative
    cfg = Config.load(config) if config else Config()
    if config:
        print(f"config: {config}")
    if args.port is not None:
        cfg.hardware.port = args.port

    if args.real:
        from pem100.backends.hinds_serial import HindsPEM100
        backend = HindsPEM100(cfg.hardware.port, timeout_s=cfg.hardware.timeout_s)
        mod = Modulator(backend, cfg)
        print(f"REAL backend -> PEM-100 on {cfg.hardware.port}")
    else:
        mod, _ = build_sim_system(cfg)
        print("SIMULATED backend (no hardware needed)")

    service = Pem100Service(mod, host=args.host, cmd_port=args.cmd_port, pub_port=args.pub_port)
    try:
        service.serve_forever()
    except PortInUse as exc:
        # The command or status port is taken (a second copy, or an orphan --
        # gotcha #7). Nothing was opened: the sockets are bound BEFORE the
        # controller (gotcha #39).
        print(f"pem100 service: cannot start: {exc}", file=sys.stderr)
        return 2
    except HardwareBusy as exc:
        # Another service already holds this COM port (hwlock: one physical
        # instrument, one service). open() stopped at the claim, before the
        # first byte.
        print(f"pem100 service: not started: {exc}", file=sys.stderr)
        return EXIT_HARDWARE_BUSY
    except Exception as exc:
        print(f"pem100 service: could not start: {type(exc).__name__}: {exc}", file=sys.stderr)
        if args.real:
            print("  check: the controller is on, the RS-232 cable is in (straight, not "
                  "null-modem), the COM port is right, and pyserial is installed "
                  "(uv sync --extra gui --extra real)", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
