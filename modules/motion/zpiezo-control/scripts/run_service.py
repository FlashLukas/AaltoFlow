"""Start the Z-piezo service (simulator by default, --real for the KCube).

    python scripts/run_service.py            # simulator
    python scripts/run_service.py --real     # Thorlabs KCube
    python scripts/run_service.py --cmd 5565 --pub 5566
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from zpiezo.config import Config, load_config       # noqa: E402
from zpiezo.hwlock import HardwareBusy              # noqa: E402
from zpiezo.net import protocol as P                # noqa: E402
from zpiezo.net.service import ZPiezoService        # noqa: E402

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
    ap = argparse.ArgumentParser(description="Z-piezo service")
    ap.add_argument("--real", action="store_true")
    ap.add_argument("--config", default="",
                    help="path to a .ini config (relative = this module's folder; "
                         "default: zpiezo.ini there, if it exists)")
    ap.add_argument("--host", default="0.0.0.0")
    # --cmd-port/--pub-port is the suite-wide spelling; --cmd/--pub still work.
    ap.add_argument("--cmd-port", "--cmd", dest="cmd", type=int, default=P.DEFAULT_CMD_PORT)
    ap.add_argument("--pub-port", "--pub", dest="pub", type=int, default=P.DEFAULT_PUB_PORT)
    ap.add_argument("--status-hz", type=float, default=8.0)
    args = ap.parse_args()

    config = startup_config_path(args.config, "zpiezo.ini")
    cfg = load_config(config) if config else Config()
    if config:
        print(f"config: {config}")
    if args.real:
        from zpiezo.sim_system import build_real_system
        brain, _ = build_real_system(cfg)
        print("z-piezo service: REAL KCube")
    else:
        from zpiezo.sim_system import build_sim_system
        brain, _ = build_sim_system(cfg)
        print("z-piezo service: SIMULATOR")

    svc = ZPiezoService(brain, host=args.host, cmd_port=args.cmd,
                        pub_port=args.pub, status_hz=args.status_hz)
    print(f"  commands tcp://{args.host}:{args.cmd}   status tcp://{args.host}:{args.pub}")
    print("  Ctrl-C to stop.")
    try:
        svc.serve_forever()
    except HardwareBusy as exc:
        # Another service (another zpiezo, or any module pointed at this
        # KCube's serial) already drives it.  We never opened the KCube, so
        # there is nothing to park or close: one line naming the holder, exit.
        print(f"zpiezo: cannot start: {exc}", file=sys.stderr)
        return EXIT_HARDWARE_BUSY
    except RuntimeError as exc:
        # pylablib missing, no KCube found, USB open failed: one readable
        # line in the launcher log instead of a traceback wall.
        print(f"zpiezo: cannot start: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
