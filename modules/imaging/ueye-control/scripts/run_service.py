"""Run the camera service -- simulated (default) or the real uEye (--real).

    uv run scripts/run_service.py                          # simulator
    uv run scripts/run_service.py --real                   # the first uEye found
    uv run scripts/run_service.py --real --serial 4002xxxxxx

The service exposes the camera over ZeroMQ:
  * commands on tcp://0.0.0.0:5645   (REP)
  * status   on tcp://0.0.0.0:5646   (PUB, 10 Hz)

The launcher only passes --real, --serial (Instruments...) and ports, so a PC
keeps anything else in ueye.ini next to this folder's pyproject.toml (not in
git), e.g.
    [hardware]
    serial = 4002xxxxxx
    color = mono

Close IDS uEye Cockpit first: while it runs it holds the camera.

Output is ASCII only: the launcher reads it through a pipe (suite gotcha #14).
"""

from __future__ import annotations

import argparse
import os
import sys

_SRC = os.path.join(os.path.dirname(__file__), "..", "src")
if os.path.isdir(_SRC):
    sys.path.insert(0, os.path.abspath(_SRC))

from pathlib import Path

from ueye.config import Config
from ueye.hwlock import HardwareBusy
from ueye.net.service import UeyeService, PortInUse
from ueye.net.protocol import DEFAULT_CMD_PORT, DEFAULT_PUB_PORT

# Exit code 4 = "this instrument is already in use by another service"
# (hwlock.py). The SAME number in every AaltoFlow module, so the launcher or a
# script can tell this case apart from other start failures by the number alone.
EXIT_HARDWARE_BUSY = 4


def build_camera(cfg: Config, real: bool):
    """The brain on the chosen backend. Imports stay inside, so the simulator
    path never touches the real backend's module and vice versa."""
    if real:
        from ueye.camera import Camera
        from ueye.backends import real_backend
        return Camera(real_backend(cfg), cfg)
    from ueye.sim_system import build_sim_system
    return build_sim_system(cfg)[0]


def main() -> int:
    ap = argparse.ArgumentParser(description="uEye camera service: real (--real) or simulator")
    ap.add_argument("--host", default="0.0.0.0", help="bind address (default: all interfaces)")
    ap.add_argument("--cmd-port", type=int, default=DEFAULT_CMD_PORT)
    ap.add_argument("--pub-port", type=int, default=DEFAULT_PUB_PORT)
    ap.add_argument("--real", action="store_true",
                    help="drive the real uEye (pyueye + IDS Software Suite) instead of simulating")
    ap.add_argument("--serial", default=None,
                    help="serial number of the uEye to open (default: hardware.serial / camera_id)")
    ap.add_argument("--config", default=None, help="path to a .ini config to load")
    args = ap.parse_args()

    # No --config: use ueye.ini in the project folder if this PC has saved one.
    config = args.config
    default_ini = Path(__file__).resolve().parents[1] / "ueye.ini"
    if config is None and default_ini.is_file():
        config = str(default_ini)
        print(f"ueye service: settings from {default_ini.name}")
    cfg = Config.load(config) if config else Config()
    if args.serial:
        cfg.hardware.serial = args.serial

    spec = build_camera(cfg, args.real)
    if args.real:
        print(f"REAL camera: IDS uEye, serial "
              f"'{cfg.hardware.serial or 'any'}', camera id {cfg.hardware.camera_id}")
    else:
        print("SIMULATED camera (UI-124x-like, 1280 x 1024 mono)")
    try:
        UeyeService(spec, host=args.host, cmd_port=args.cmd_port,
                      pub_port=args.pub_port).serve_forever()
    except PortInUse as exc:
        # The command or status port is taken (a second copy, or an orphan --
        # gotcha #7). Nothing was opened: the sockets are bound BEFORE the
        # instrument. One line in the launcher log and a non-zero exit, instead
        # of a deaf service that holds the instrument (gotcha #39).
        print(f"ueye service: cannot start: {exc}", file=sys.stderr)
        return 2
    except HardwareBusy as exc:
        # Another service (this module, camera-control, ...) already holds
        # this camera. One plain line, no traceback: the
        # message already names the address and the holder. Nothing to close
        # or make safe -- we never opened the device, and open() released
        # whatever it had claimed.
        print(f"ueye service: could not start: {exc}", file=sys.stderr)
        return EXIT_HARDWARE_BUSY
    except Exception as exc:
        # Opening the instrument happens in serve_forever -> start. Say plainly
        # what went wrong (driver missing, camera busy, unplugged) rather
        # than dying with a traceback in the launcher log.
        print(f"ueye service: could not start: {type(exc).__name__}: {exc}")
        if args.real:
            print("  check: the camera is plugged in, IDS uEye Cockpit is CLOSED, the "
                  "IDS Software Suite (uEye driver) is installed, pyueye is in this "
                  "environment (uv sync --extra gui --extra real), and the serial matches")
        try:
            spec.shutdown()
        except Exception:
            pass
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
