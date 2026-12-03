"""Run the gaussmeter control service.

    uv run scripts/run_service.py                 # simulated meter
    uv run scripts/run_service.py --real          # the real GM08 on USB (HID 04D8:0002)
    uv run scripts/run_service.py --real --device HID::04D8:0002
    uv run scripts/run_service.py --config gm08.ini

The service owns the meter and exposes it over ZeroMQ:
  * commands on tcp://0.0.0.0:5661   (REP)
  * status   on tcp://0.0.0.0:5662   (PUB, 10 Hz)

Every field on the wire is in mT. `measured_field_mT` in the status stream is
the live DC field, so another module can subscribe to it as a field source.
The service READS the meter and changes only its range (set_range); units
and mode are set on its keys.
Drive it with:
    uv run scripts/gm08_console.py --connect <host>
"""

from __future__ import annotations

import argparse
import os
import sys

_SRC = os.path.join(os.path.dirname(__file__), "..", "src")
if os.path.isdir(_SRC):
    sys.path.insert(0, os.path.abspath(_SRC))

from gm08.config import Config
from gm08.hwlock import HardwareBusy
from gm08.gaussmeter import Gaussmeter
from gm08.sim_system import build_sim_system
from gm08.net.service import Gm08Service, PortInUse
from gm08.net.protocol import DEFAULT_CMD_PORT, DEFAULT_PUB_PORT

# Exit code 4 = "this instrument is already in use by another service"
# (hwlock.py). The SAME number in every AaltoFlow module, so the launcher or a
# script can tell this case apart from other start failures by the number alone.
EXIT_HARDWARE_BUSY = 4


def main() -> int:
    ap = argparse.ArgumentParser(description="Hirst GM08 gaussmeter service (reads; sets only the range)")
    ap.add_argument("--host", default="0.0.0.0", help="bind address (default: all interfaces)")
    ap.add_argument("--cmd-port", type=int, default=DEFAULT_CMD_PORT)
    ap.add_argument("--pub-port", type=int, default=DEFAULT_PUB_PORT)
    ap.add_argument("--sim-field", type=float, default=1.0,
                    help="simulator only: the field the simulated probe sits in, mT")
    ap.add_argument("--real", action="store_true",
                    help="read the real GM08 over USB; default is simulated")
    ap.add_argument("--device", default=None,
                    help="the meter's USB HID ids, HID::04D8:0002 (default: from config)")
    ap.add_argument("--config", default=None,
                    help="the .ini config to load and save (default: gm08.ini in the "
                         "gm08-control folder; created when Settings are applied)")
    args = ap.parse_args()

    # Load from and save to ONE file, so what Settings saves (the field
    # factor above all) is what the next start loads. A missing file is fine:
    # defaults, and apply_config creates it.
    cfg_path = os.path.abspath(args.config or os.path.join(
        os.path.dirname(__file__), "..", "gm08.ini"))
    loaded = os.path.isfile(cfg_path)
    cfg = Config.load(cfg_path) if loaded else Config()

    if args.real:
        from gm08.backends.gm08 import HirstGM08, hid_address, parse_hid_address
        hw = cfg.hardware
        if args.device:
            hw.vid, hw.pid = parse_hid_address(args.device)
        backend = HirstGM08(hw.vid, hw.pid, timeout_ms=hw.timeout_ms,
                            product_match=hw.product_match)
        meter = Gaussmeter(backend, cfg)
        print(f"REAL backend -> {hid_address(hw.vid, hw.pid)} (sets only the range)")
    else:
        meter, _ = build_sim_system(cfg, field_mT=args.sim_field)
        print("SIMULATED backend (no hardware needed)")
    meter.config_path = cfg_path
    print(f"config: {cfg_path}" + ("" if loaded else " (not there yet: defaults)"))
    if meter.field_factor() != 1.0:
        print(f"field factor {meter.field_factor():g}: fields = meter reading x "
              f"{meter.field_factor():g}")

    svc = Gm08Service(meter, host=args.host, cmd_port=args.cmd_port,
                       pub_port=args.pub_port)
    try:
        svc.serve_forever()
    except PortInUse as exc:
        # The command or status port is taken (a second copy, or an orphan --
        # gotcha #7). Nothing was opened: the sockets are bound BEFORE the
        # instrument. One line in the launcher log and a non-zero exit, instead
        # of a deaf service that holds the instrument (gotcha #39).
        print(f"gm08 service: cannot start: {exc}", file=sys.stderr)
        return 2
    except HardwareBusy as exc:
        # Another service (a second gm08 service) owns the meter. One clear line, no traceback,
        # non-zero exit so the launcher shows the start failed. Nothing is
        # sent to the meter: we never opened it, and the brain's start()
        # failed before the poll thread or the ZeroMQ sockets existed.
        print(f"gm08: cannot start: {exc}", file=sys.stderr)
        return EXIT_HARDWARE_BUSY
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
