"""Launch the gaussmeter GUI.

Local simulator (default):
    uv sync --extra gui
    uv run scripts/run_gui.py

The real meter, in-process (no service):
    uv run scripts/run_gui.py --real

Connect to a running service (same PC or across the lab network):
    uv run scripts/run_gui.py --connect localhost
"""

from __future__ import annotations

import argparse
import os
import sys

_SRC = os.path.join(os.path.dirname(__file__), "..", "src")
if os.path.isdir(_SRC):
    sys.path.insert(0, os.path.abspath(_SRC))

from gm08.config import Config
from gm08.apps.gui import run_app
from gm08.net.protocol import DEFAULT_CMD_PORT, DEFAULT_PUB_PORT


def main() -> int:
    ap = argparse.ArgumentParser(description="Hirst GM08 gaussmeter GUI (reads; sets only the range)")
    ap.add_argument("--connect", metavar="HOST", default=None,
                    help="connect to a service at HOST instead of running the meter here")
    ap.add_argument("--cmd-port", type=int, default=DEFAULT_CMD_PORT)
    ap.add_argument("--pub-port", type=int, default=DEFAULT_PUB_PORT)
    ap.add_argument("--sim-field", type=float, default=1.0,
                    help="simulator only: the field the simulated probe sits in, mT")
    ap.add_argument("--real", action="store_true",
                    help="without --connect: open the real meter in this process")
    ap.add_argument("--theme", choices=["dark", "light"], default=None,
                    help="override the start-up theme for this launch")
    args = ap.parse_args()

    if args.connect:
        from gm08.net.client import Gm08Client
        # kind "gui": the service counts this window as a viewer, and the first
        # GUI to connect gets control (control.py / apps/control_bar.py)
        client = Gm08Client(host=args.connect, cmd_port=args.cmd_port, pub_port=args.pub_port,
                             kind="gui", name="gm08 GUI")
        info = client.start()      # also pulls the service's config into client.cfg
        if args.theme:
            client.cfg.ui.theme = args.theme
        print(f"connected to {args.connect}: {info.get('idn', 'gaussmeter')}")
        return run_app(client, client.cfg, remote=True)

    # the same gm08.ini the service uses (run_service.py), saved on Apply
    cfg_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "gm08.ini"))
    cfg = Config.load(cfg_path) if os.path.isfile(cfg_path) else Config()
    if args.theme:
        cfg.ui.theme = args.theme
    if args.real:
        from gm08.backends.gm08 import HirstGM08
        from gm08.gaussmeter import Gaussmeter
        hw = cfg.hardware
        meter = Gaussmeter(HirstGM08(hw.vid, hw.pid, timeout_ms=hw.timeout_ms,
                                     product_match=hw.product_match), cfg)
    else:
        from gm08.sim_system import build_sim_system
        meter, _ = build_sim_system(cfg, field_mT=args.sim_field)
    meter.config_path = cfg_path
    return run_app(meter, cfg)


if __name__ == "__main__":
    raise SystemExit(main())
