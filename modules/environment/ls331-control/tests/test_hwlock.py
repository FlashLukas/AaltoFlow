"""One physical 331 (= one VISA address) may be driven by one service at a time.

The real backend claims its address through hwlock before it sends a byte;
these tests run it on the FAKE pyvisa instrument from test_lakeshore331
(offline), with the lock folder pointed at a temp dir by conftest. The claim
itself is tested there; here: the failure paths and the simulator."""

from pathlib import Path

import pytest

from ls331 import hwlock
from ls331.backends.lakeshore331 import LakeShore331
from ls331.config import Config
from ls331.controller import Ls331Controller
from ls331.sim_system import build_sim_system

from test_lakeshore331 import FakeLs331, FakeRM


def test_address_that_cannot_open_releases_the_claim():
    class Broken(FakeRM):
        def open_resource(self, name):
            raise OSError("VI_ERROR_RSRC_NFOUND")
    a = LakeShore331("GPIB0::12::INSTR", command_gap_s=0.0, resource_manager=Broken(None))
    with pytest.raises(OSError):
        a.open()
    assert hwlock.held() == []


def test_failed_start_sends_nothing_and_releases():
    """A start that dies after open() (a reply it cannot parse) closes the
    session without any command and gives the address back."""
    inst = FakeLs331()
    inst.s["CSET? 1"] = "garbage"
    b = LakeShore331("GPIB0::12::INSTR", command_gap_s=0.0, resource_manager=FakeRM(inst))
    ctrl = Ls331Controller(b, Config())
    with pytest.raises(Exception):
        ctrl.start(poll=False)
    assert hwlock.held() == [] and inst.closed and inst.writes == []
    ctrl.shutdown()                               # not connected -> nothing sent
    assert inst.writes == []


def test_busy_start_sends_nothing():
    """The second service's brain never reaches the 331, and its shutdown does
    not try to switch off a heater it does not own."""
    holder = hwlock.claim("GPIB0::12::INSTR", "ls455")
    inst = FakeLs331()
    cfg = Config()
    cfg.hardware.heater_off_on_shutdown = True
    b = LakeShore331("GPIB::12", command_gap_s=0.0, resource_manager=FakeRM(inst))
    ctrl = Ls331Controller(b, cfg)
    with pytest.raises(hwlock.HardwareBusy, match="ls455"):
        ctrl.start(poll=False)
    ctrl.shutdown()
    assert inst.queries == [] and inst.writes == []
    holder.release()


def test_sim_backend_claims_nothing():
    ctrl, _ = build_sim_system(Config())
    ctrl.start(poll=False)
    try:
        assert hwlock.held() == []
    finally:
        ctrl.shutdown()
    assert hwlock.held() == []


def test_hwlock_is_the_suite_copy():
    """gotcha #37: src/ls331/hwlock.py is a byte-identical copy of suite-common's."""
    here = Path(hwlock.__file__).read_bytes()
    master = Path(__file__).resolve().parents[4] / "suite-common" / "src" / \
        "suite_common" / "hwlock.py"
    if not master.is_file():
        pytest.skip("suite-common not next to this module")
    assert here == master.read_bytes()
