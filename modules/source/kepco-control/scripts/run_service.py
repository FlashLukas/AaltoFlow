"""Run the Kepco BOP control service.

    uv run scripts/run_service.py                       # simulated BOP + coil
    uv run scripts/run_service.py --real                # the real BOP over GPIB
    uv run scripts/run_service.py --real --visa GPIB0::6::INSTR
    uv run scripts/run_service.py --driver analog          # simulated analog chain
    uv run scripts/run_service.py --real --driver analog --ao Dev1/ao0
    uv run scripts/run_service.py --cmd-port 5581 --pub-port 5582

The service owns the supply and exposes it over ZeroMQ:
  * commands on tcp://0.0.0.0:<cmd-port>   (REP)
  * status   on tcp://0.0.0.0:<pub-port>   (PUB, 10 Hz)

At start the service READS the BOP (mode, setpoint, limit, output on/off) and
adopts it -- nothing is written, so a live output stays live. Every way the
service stops (Ctrl-C, the `shutdown` command, the launcher's Stop) ramps the
output to zero and switches it off first.

This is the SAME physical BOP that clMag-control drives (GPIB0::6::INSTR):
never run the two services at the same time.

ANALOG PROGRAMMING (hardware.driver = "analog", or --driver analog): a second
setup drives a BOP through its analog programming input from one NI DAQ
analog output (backends/bop_analog.py; needs `uv sync --extra gui --extra
analog` + NI-DAQmx). The mode is the supply's own switch, the limit its front
panel, there is no output switch and no read-back of the AO: see the README.
The card is claimed (hwlock), so usb6001-control / mag2d cannot drive it at
the same time. Drive it with:
    uv run scripts/kepco_console.py --connect <host>
"""

from __future__ import annotations

import argparse
import os
import sys

_SRC = os.path.join(os.path.dirname(__file__), "..", "src")
if os.path.isdir(_SRC):
    sys.path.insert(0, os.path.abspath(_SRC))

from kepco.config import Config, DRIVERS
from kepco.supply import BipolarSupply
from kepco.sim_system import build_sim_system
from kepco.net.service import KepcoService, PortInUse
from kepco.net.protocol import DEFAULT_CMD_PORT, DEFAULT_PUB_PORT
from kepco.hwlock import HardwareBusy

# Exit code when the BOP is already driven by another service (clMag, or a
# second kepco). Distinct from 2 (bad arguments) so a launcher can tell them
# apart -- the same code clMag uses.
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
    ap = argparse.ArgumentParser(description="Kepco BOP bipolar supply control service")
    ap.add_argument("--host", default="0.0.0.0", help="bind address (default: all interfaces)")
    ap.add_argument("--cmd-port", type=int, default=DEFAULT_CMD_PORT)
    ap.add_argument("--pub-port", type=int, default=DEFAULT_PUB_PORT)
    ap.add_argument("--real", action="store_true",
                    help="drive the real BOP over GPIB (needs the `real` extra); "
                         "default is simulated")
    ap.add_argument("--visa", default=None,
                    help="VISA resource of the BOP (default: from config, GPIB0::6::INSTR)")
    ap.add_argument("--driver", choices=DRIVERS, default=None,
                    help="real interface: gpib (BIT 4886 card) or analog (NI AO on "
                         "the programming input). Default: hardware.driver in the "
                         "config (gpib). Also selects what the simulator simulates.")
    ap.add_argument("--ao", default=None,
                    help="analog driver: the NI AO channel wired to the programming "
                         "input (default: hardware.analog_ao_channel, Dev1/ao0)")
    ap.add_argument("--config", default=None, help="path to a .ini config (relative = this module's folder; "
                         "default: kepco.ini there, if it exists)")
    args = ap.parse_args()

    config = startup_config_path(args.config, "kepco.ini")
    cfg = Config.load(config) if config else Config()
    if config:
        print(f"config: {config}")
    if args.driver:
        cfg.hardware.driver = args.driver
    if args.ao:
        cfg.hardware.analog_ao_channel = args.ao
    analog = str(cfg.hardware.driver).strip().lower() == "analog"

    if args.real and analog:
        from kepco.backends.bop_analog import AnalogBOP
        try:
            backend = AnalogBOP(cfg.hardware)
        except ValueError as exc:            # a bad mode / gain in the config
            print(f"kepco: cannot start: {exc}", file=sys.stderr)
            return 2
        supply = BipolarSupply(backend, cfg)
        if args.visa:
            print(f"note: --visa {args.visa} ignored (analog driver)")
        print(f"REAL backend -> analog programming via {cfg.hardware.analog_ao_channel} "
              f"({backend.fixed_mode} mode)")
    elif args.real:
        from kepco.backends.bop_gpib import VisaBOP
        resource = args.visa or cfg.hardware.visa
        backend = VisaBOP(resource, timeout_ms=cfg.hardware.visa_timeout_ms,
                          full_range=cfg.hardware.full_range)
        supply = BipolarSupply(backend, cfg)
        print(f"REAL backend -> {resource}")
    else:
        supply, _ = build_sim_system(cfg)
        print("SIMULATED backend (a BOP driving a coil; no hardware needed)"
              + (" -- analog programming chain" if analog else ""))

    service = KepcoService(supply, host=args.host, cmd_port=args.cmd_port,
                           pub_port=args.pub_port)
    # The real backend claims GPIB0::6 before it sends anything (hwlock). If
    # clMag -- which drives the SAME physical BOP -- or another kepco holds it,
    # open() raises HardwareBusy. We end with ONE plain line on stderr (it
    # names the address and the holder) and no traceback: the launcher log
    # needs the reason, not a stack.
    #
    # Safety: HardwareBusy comes out of service.start() -> supply.start(),
    # which serve_forever calls BEFORE its try/finally, so stop() ->
    # supply.shutdown() -> "ramp to zero + OUTP OFF" is NOT run. Deliberate:
    # we never opened the instrument, it belongs to the other service, and
    # switching its output off would wreck that service's run.
    try:
        service.serve_forever()
    except PortInUse as exc:
        # The command or status port is taken (a second copy, or an orphan --
        # gotcha #7). Nothing was opened: the sockets are bound BEFORE the
        # instrument. One line in the launcher log and a non-zero exit, instead
        # of a deaf service that holds the instrument (gotcha #39).
        print(f"kepco service: cannot start: {exc}", file=sys.stderr)
        return 2
    except HardwareBusy as e:
        print(f"kepco: cannot start: {e}", file=sys.stderr)
        return EXIT_HARDWARE_BUSY
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
