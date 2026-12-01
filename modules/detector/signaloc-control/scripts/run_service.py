"""Run the SR830 lock-in control service.

    uv run scripts/run_service.py                                   # simulated SR830
    uv run scripts/run_service.py --real                            # the real one (GPIB0::8)
    uv run scripts/run_service.py --real --resource GPIB0::12::INSTR
    uv run scripts/run_service.py --config signaloc.ini

--real needs `uv sync --extra gui --extra real` and a VISA library with a GPIB
driver (NI-VISA + NI-488.2) on this PC.

The service owns the lock-in and exposes it over ZeroMQ:
  * commands on tcp://0.0.0.0:5641   (REP)
  * status   on tcp://0.0.0.0:5642   (PUB, 10 Hz)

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

from signaloc.config import Config
from signaloc.hwlock import HardwareBusy
from signaloc.lockin import DspLockIn
from signaloc.sim_system import build_sim_system
from signaloc.net.service import SignalocService, PortInUse
from signaloc.net.protocol import DEFAULT_CMD_PORT, DEFAULT_PUB_PORT

# Exit code 4 = "this instrument is already in use by another service"
# (hwlock.py). The SAME number in every AaltoFlow module, so the launcher or a
# script can tell this case apart from other start failures by the number alone.
EXIT_HARDWARE_BUSY = 4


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
    ap.add_argument("--config", default=None, help="path to a .ini config to load")
    args = ap.parse_args()

    cfg = Config.load(args.config) if args.config else Config()

    if args.real:
        from signaloc.backends.visa_sr830 import VisaSR830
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
        # Another service already drives this GPIB address (hwlock). Say so in
        # ONE line -- the launcher shows it in its log -- and exit non-zero.
        # No shutdown/"make outputs safe" here on purpose: the claim failed
        # BEFORE open() sent anything, so the SR830 belongs to the other
        # service and we must not touch its SINE OUT or AUX OUTs.
        # (The message is ASCII: gotcha #14.)
        print(f"signaloc: cannot start: {exc}", file=sys.stderr)
        return EXIT_HARDWARE_BUSY
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
