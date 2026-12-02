"""A quick offline sanity check -- no hardware, no network.

    uv run scripts/smoke_test.py

Takes snapshots at three exposures and checks the picture gets brighter with
the exposure, each snapshot gets its own number, and the scan image has the
binned shape.

Output is ASCII only: mission-control captures stdout through a pipe, where
anything outside cp1252 raises (suite gotcha #14).
"""

from __future__ import annotations

import os
import sys

_SRC = os.path.join(os.path.dirname(__file__), "..", "src")
if os.path.isdir(_SRC):
    sys.path.insert(0, os.path.abspath(_SRC))

from ueye.config import Config
from ueye.sim_system import build_sim_system


def main() -> int:
    cfg = Config()
    cfg.view.live_at_start = False
    cam, _ = build_sim_system(cfg, realtime=False, seed=1)
    cam.start(run=False)
    ok, last = True, -1.0
    for ms in (1.0, 2.0, 4.0):
        cam.set_exposure(ms)
        n = cam.snapshot()
        while cam.status().acquiring:
            cam.step()
        st = cam.status()
        img = cam.image_array("sample")
        good = (st.sample["acq_id"] == n and st.sample["mean"] > last
                and img.shape == (256, 320) and abs(st.exposure_ms - ms) < 0.01)
        last = st.sample["mean"]
        ok &= good
        print(f"  {ms:4.1f} ms: snapshot #{n}, mean {st.sample['mean']:.2f}, "
              f"max {st.sample['max']}  {'ok' if good else 'FAIL'}")
    cam.shutdown()
    print("smoke test", "passed" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
