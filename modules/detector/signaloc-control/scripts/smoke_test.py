"""A quick offline sanity check -- no hardware, no network.

Builds the simulated Signaloc behind a PEM, sets gain and time constant,
steps the input signal and shows the difference between the LIVE reading
(still settling) and an ACQUIRED sample (waited out); then runs autophase and
provokes an overload. Run it any time to confirm the package works:

    uv run scripts/smoke_test.py
"""

from __future__ import annotations

import os
import sys
import time

_SRC = os.path.join(os.path.dirname(__file__), "..", "src")
if os.path.isdir(_SRC):
    sys.path.insert(0, os.path.abspath(_SRC))

from signaloc.config import Config
from signaloc.sim_system import build_sim_system


def _wait(pred, timeout=10.0):
    end = time.monotonic() + timeout
    while not pred() and time.monotonic() < end:
        time.sleep(0.01)


def main() -> int:
    cfg = Config()
    li, sim = build_sim_system(cfg, seed=0)
    events = []
    li._on_event = lambda lvl, msg: events.append((lvl, msg))
    li.start()
    s = li.status()
    print(f"IDN: {s.idn}")
    print(f"at start: gain={s.gain}, tc={s.time_constant}, ref={s.reference} (unknown), "
          f"phase {s.phase_deg:+.2f} deg, acquire would wait {s.settle_s:.2f} s")

    li.set_gain("0 dB")
    li.set_time_constant("32 ms")
    li.set_reference("1f")
    s = li.status()
    print(f"set: gain {s.gain}, tc {s.time_constant}, ref {s.reference}; "
          f"settles 99 % in {s.settle_s * 1e3:.0f} ms")
    time.sleep(0.5)
    print(f"live R before the step: {li.status().live['r'] * 1e3:.3f} mV")

    sim.set_signal(0.050)                        # step the 1f signal 20 -> 50 mV
    n = li.acquire()
    time.sleep(0.03)
    lag = li.status().live["r"]
    print(f"30 ms after the step, live R: {lag * 1e3:.3f} mV   <- still settling")
    _wait(lambda: not li.status().acquiring)
    smp = li.get_sample()
    print(f"acquired sample #{smp['acq_id']} after {smp['settle_s'] * 1e3:.0f} ms: "
          f"R = {smp['r'] * 1e3:.3f} mV, overload = {smp['overload']}")
    assert smp["acq_id"] == n
    assert abs(smp["r"] - 0.050) < 0.002, "acquired sample should be settled"
    assert lag < 0.045, "live value should still have been lagging"

    k = li.autophase()
    _wait(lambda: not li.status().auto_busy)
    s = li.status()
    print(f"autophase #{k}: {s.auto_note}")
    assert abs(s.live["theta_deg"]) < 2.0 and s.live["x"] > 0

    sim.set_signal(0.5)                          # 0.5 V at 15 dB: far over the converter
    li.set_gain("15 dB")
    time.sleep(0.3)
    print(f"0.5 V at 15 dB: overload = {li.status().overload}")
    assert li.status().overload

    li.shutdown()
    assert li.status().connected is False
    print(f"\n{len(events)} events; warnings: {sum(lvl == 'warn' for lvl, _ in events)}")
    print("SMOKE TEST PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
