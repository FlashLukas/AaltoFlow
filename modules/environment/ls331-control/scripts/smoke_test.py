"""A quick offline sanity check -- no hardware, no network.

Builds the simulated Lake Shore 331 on a simulated cryostat (4.2 K bath),
switches the loop 1 heater on, drives the stage to 20 K, waits until it is
REACHED (the flag a scan waits on), and shows the safety rules work: the
clamp, a heater fault made loud, an invalid reading turned into NaN, and the
331 left regulating at shutdown. The sim's clock is fast-forwarded, so it
takes seconds. Run it any time:

    uv run scripts/smoke_test.py
"""

from __future__ import annotations

import math
import os
import sys

_SRC = os.path.join(os.path.dirname(__file__), "..", "src")
if os.path.isdir(_SRC):
    sys.path.insert(0, os.path.abspath(_SRC))

from ls331.config import Config
from ls331.sim_system import build_sim_system


class FakeClock:
    """Time that moves only when told to, so a cool-down takes 0 s."""

    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def main() -> int:
    clock = FakeClock()
    cfg = Config()
    ctrl, sim = build_sim_system(cfg, clock=clock, seed=1)
    events = []
    ctrl._on_event = lambda lvl, msg: events.append((lvl, msg))
    ctrl.start(poll=False)
    try:
        s = ctrl.status()
        print("IDN:", s.idn)
        print(f"adopted: loop 1 {s.setpoint_1_K:g} K on {s.input_1}, heater "
              f"{s.heater_range} (nothing commanded)")

        ctrl.set_heater_range("medium")
        ctrl.set_setpoint(1, 20.0)
        waited = 0.0
        while not ctrl.status().stable_1:
            clock.t += 1.0
            waited += 1.0
            ctrl.poll_once()
            if waited > 3600:
                raise SystemExit("FAIL: 20 K not reached within an hour of sim time")
        s = ctrl.status()
        print(f"20 K reached after {waited:.0f} s of sim time: A = {s.temperature_a_K:.3f} K, "
              f"heater {s.heater_1_pct:.1f} %")

        ctrl.set_setpoint(1, 1e4)
        s = ctrl.status()
        assert s.setpoint_1_K == cfg.limits.setpoint_max_K, s.setpoint_1_K
        print(f"clamp OK: 10000 K -> {s.setpoint_1_K:g} K")
        assert any(lvl == "warn" and "clamped" in m for lvl, m in events)
        ctrl.set_setpoint(1, 20.0)

        sim.input_bits["A"] = 1                  # an open sensor
        ctrl.poll_once()
        assert math.isnan(ctrl.status().temperature_a_K)
        print("invalid reading OK: input A ->", ctrl.status().reading_a, "-> NaN")
        sim.input_bits["A"] = 0

        sim.load_fault = 1                       # the heater wire breaks
        clock.t += 1.0
        ctrl.poll_once()
        s = ctrl.status()
        assert s.heater_fault == "open load" and not s.stable_1
        assert any(lvl == "error" and "HEATER FAULT" in m for lvl, m in events)
        try:
            ctrl.set_heater_range("medium")
            raise SystemExit("FAIL: heater switched on into a fault")
        except RuntimeError as exc:
            print("heater fault loud + refused OK:", str(exc)[:60], "...")
        sim.load_fault = 0
        ctrl.set_heater_range("medium")
    finally:
        ctrl.shutdown()
    assert sim.range == 2, "the 331 should keep regulating after shutdown"
    print("shutdown left the 331 regulating (heater range medium)")
    print("smoke test passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
