"""A quick offline sanity check -- no hardware, no network.

Builds the simulated PEM-100, sets the three settings, waits for the worker to
confirm them, and shows that an out-of-range value is refused. Run it any time
to confirm the package imports and behaves:

    uv run scripts/smoke_test.py
"""

from __future__ import annotations

import os
import sys
import time

_SRC = os.path.join(os.path.dirname(__file__), "..", "src")
if os.path.isdir(_SRC):
    sys.path.insert(0, os.path.abspath(_SRC))

from pem100.config import Config
from pem100.sim_system import build_sim_system


def wait_idle(mod, timeout=5.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if not mod.status().busy:
            return
        time.sleep(0.02)
    raise SystemExit("the worker never finished the set")


def main() -> int:
    cfg = Config()
    cfg.hardware.settle_s = 0.1
    mod, backend = build_sim_system(cfg)
    events = []
    mod._on_event = lambda lvl, msg: events.append((lvl, msg))

    mod.start()
    s = mod.status()
    print(f"adopted: {s.wavelength_nm} nm, {s.retardation_waves} waves, inhibited={s.inhibited}")

    t0 = time.monotonic()
    mod.set_wavelength(800.0)
    mod.set_retardation(0.25)
    mod.set_inhibit(True)
    wait_idle(mod)
    s = mod.status()
    print(f"after set ({time.monotonic() - t0:.2f} s): {s.wavelength_nm} nm, "
          f"{s.retardation_waves} waves, inhibited={s.inhibited}")
    assert (s.wavelength_nm, s.retardation_waves, s.inhibited) == (800.0, 0.25, True)

    try:
        mod.set_wavelength(25000.0)
        raise SystemExit("an out-of-range wavelength was accepted")
    except ValueError as exc:
        print(f"refused as it should be: {exc}")

    mod.shutdown()
    assert mod.status().connected is False
    print(f"{len(events)} events; serial exchanges: {len(backend.log)}")
    print("SMOKE TEST PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
