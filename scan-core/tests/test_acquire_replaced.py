"""An acquisition REPLACED by someone else's must not hang the scan.

Found on the rig 2026-12-04: during a field loop the operator pressed Acquire
on the gaussmeter's panel. The GM08 (like the lock-ins and the camera) replaces
a running acquisition with the new one, so the scan's acquisition number never
came up as finished and the scan stopped after the timeout ("waited 32 s for
acquisition 'gm08.sample' to finish").

The rule now (instrument.newer_then_flag, used by manifest._acquire_from for
an acquire block whose trigger returns its number): OUR number or a LATER one,
once the instrument is no longer acquiring. A later one was started after our
trigger, so after this point's setpoints -- its result belongs to the point.
The stale frame from BEFORE the trigger carries an OLDER number and is still
refused: that is the trap the number exists for (gotcha #17).
"""

from __future__ import annotations

import pytest

from scan_core.instrument import adopt_then_flag, newer_then_flag
from scan_core.manifest import _acquire_from


def test_newer_then_flag_accepts_ours_or_a_later_finished_one():
    settled = newer_then_flag("acq_id", "acquiring", invert=True)(7)
    assert not settled({"acq_id": 6, "acquiring": False})   # the stale frame
    assert not settled({"acq_id": 7, "acquiring": True})    # ours, running
    assert settled({"acq_id": 7, "acquiring": False})       # ours, done
    assert not settled({"acq_id": 8, "acquiring": True})    # replaced, running
    assert settled({"acq_id": 8, "acquiring": False})       # replaced, done
    assert not settled({"acquiring": False})                 # no number yet


def test_exact_match_still_hangs_on_a_replaced_acquisition():
    # what the scan did before: ours (7) was replaced by 8 and never finishes
    settled = adopt_then_flag("acq_id", "acquiring", invert=True)(7)
    assert not settled({"acq_id": 8, "acquiring": False})


def test_a_non_numeric_id_falls_back_to_the_exact_match():
    settled = newer_then_flag("run", "busy", invert=True)("b")
    assert settled({"run": "b", "busy": False})
    assert not settled({"run": "c", "busy": False})


class _ScriptedInstrument:
    """Answers the trigger with acquisition 7, then plays `frames` as the
    status the wait sees: what a gaussmeter shows when the operator presses
    Acquire on its panel in the middle of the scan's acquisition."""

    def __init__(self, frames):
        self.frames = list(frames)

    def command(self, verb, **_):
        assert verb == "acquire"
        return {"ok": True, "acq_id": 7}

    def wait_until(self, predicate, timeout_s=30.0, what=""):
        for st in self.frames:
            if predicate(st):
                return st
        raise TimeoutError(f"waited {timeout_s:g} s for {what}")


DESC = {"id": "field", "acquire": {
    "group": "sample", "trigger_verb": "acquire", "target_key": "acq_id",
    "ready": {"policy": "adopt_then_flag", "setpoint_key": "acq_id",
              "flag_key": "acquiring", "invert": True},
    "timeout_s": 5}}


def test_scan_wait_survives_a_panel_acquire():
    frames = [{"acq_id": 6, "acquiring": False},   # before the trigger landed
              {"acq_id": 7, "acquiring": True},    # ours runs
              {"acq_id": 8, "acquiring": True},    # the panel's Acquire replaced it
              {"acq_id": 8, "acquiring": False}]   # ...and finished
    spec = _acquire_from(DESC, _ScriptedInstrument(frames), "gm08", None)
    spec.trigger()
    spec.wait()                                    # used to raise TimeoutError


def test_scan_wait_still_refuses_the_stale_frame():
    spec = _acquire_from(DESC, _ScriptedInstrument([{"acq_id": 6, "acquiring": False}]),
                         "gm08", None)
    spec.trigger()
    with pytest.raises(TimeoutError):
        spec.wait()
