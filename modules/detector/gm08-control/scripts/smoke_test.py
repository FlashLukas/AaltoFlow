"""A quick offline sanity check -- no hardware, no network.

    uv run scripts/smoke_test.py

Output is ASCII only: mission-control captures stdout through a pipe, where
anything outside cp1252 raises (suite gotcha #14).
"""

from __future__ import annotations

import os
import sys

_SRC = os.path.join(os.path.dirname(__file__), "..", "src")
if os.path.isdir(_SRC):
    sys.path.insert(0, os.path.abspath(_SRC))

from gm08.config import Config
from gm08.sim_system import build_sim_system


def main() -> int:
    cfg = Config()
    cfg.acquisition.settle_s = 0.0                # no waiting in a smoke test
    meter, sim = build_sim_system(cfg, realtime=False, seed=1, noise_mT=0.0)
    meter.start(poll=False)
    s = meter.status()
    print("IDN:", s.idn, "| probe", s.probe, s.probe_desc, "| mode", s.mode)

    for _ in range(3):
        meter.poll_once()
    s = meter.status()
    print(f"live: {s.field_mT:.4f} mT (sim field {sim.field_mT:g} mT), raw {s.raw}, "
          f"range {s.range}, one count {s.resolution_mT:g} mT")
    assert abs(s.field_mT - sim.field_mT) < 0.2

    n = meter.acquire()
    for _ in range(cfg.acquisition.readings + 1):
        meter.poll_once()
    s = meter.status()
    assert s.acq_id == n and not s.acquiring and s.sample["n"] == cfg.acquisition.readings
    print(f"acquire #{n}: {s.sample['field_mT']:.4f} mT, sd {s.sample['std_mT'] * 1e3:.3f} uT")

    sim.units = 1                                  # someone switches the meter to gauss
    meter.poll_once()
    s = meter.status()
    assert s.unit == "G" and abs(s.field_mT - sim.field_mT) < 0.2
    print(f"meter in gauss: shows {s.value:g} G, still {s.field_mT:.4f} mT on the wire")

    meter.shutdown()
    assert meter.status().connected is False
    print("SMOKE TEST PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
