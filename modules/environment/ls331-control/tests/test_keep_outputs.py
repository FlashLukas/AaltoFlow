"""shutdown and shutdown{keep_outputs} (Lukas, 2026-10-06).

For the 331 a plain `shutdown` ALSO leaves the outputs alone by default
(hardware.heater_off_on_shutdown = False: a cryostat at temperature keeps
regulating). With heater_off_on_shutdown = True a plain shutdown switches the
heater range off and loop 2 off, while `keep_outputs: true` (a restart for a
code update) still leaves everything as it is.
"""

import time

import pytest

pytest.importorskip("zmq")

from ls331.config import Config
from ls331.net.service import Ls331Service
from ls331.sim_system import build_sim_system

CMD, PUB = 19166, 19167          # this module's test block 19160..19169
WRITES = ("set_",)               # every backend call that changes the box


def _service(off_on_shutdown: bool):
    cfg = Config()
    cfg.hardware.poll_s = 0.05
    cfg.hardware.heater_off_on_shutdown = off_on_shutdown
    ctrl, sim = build_sim_system(cfg, start_K=20.0, setpoint_1_K=20.0, heater_range=2,
                                 loop2_enabled=True, seed=2)
    svc = Ls331Service(ctrl, host="127.0.0.1", cmd_port=CMD, pub_port=PUB)
    svc.start()
    time.sleep(0.2)
    # log every state-changing call the backend receives from here on
    sim.writes = []
    for name in dir(type(sim)):
        if name.startswith(WRITES):
            real = getattr(sim, name)

            def spy(*a, _real=real, _name=name, **kw):
                sim.writes.append(_name)
                return _real(*a, **kw)
            setattr(sim, name, spy)
    return svc, sim


def _stop(svc):
    svc.stop()
    time.sleep(0.1)                  # the next test binds the same ports


def test_default_shutdown_leaves_the_331_regulating():
    svc, sim = _service(off_on_shutdown=False)
    r = svc._dispatch({"cmd": "shutdown"})
    assert r["ok"] and r["kept_outputs"] is False
    _stop(svc)
    assert sim.writes == []                      # no command to the box
    assert sim.range == 2 and sim.loop2_on is True
    assert sim._open is False                    # but closed all the same


def test_heater_off_on_shutdown_switches_both_off():
    svc, sim = _service(off_on_shutdown=True)
    svc._dispatch({"cmd": "shutdown"})
    _stop(svc)
    assert "set_heater_range" in sim.writes and "set_loop2_enabled" in sim.writes
    assert sim.range == 0 and sim.loop2_on is False


def test_keep_outputs_wins_over_heater_off_on_shutdown():
    svc, sim = _service(off_on_shutdown=True)
    r = svc._dispatch({"cmd": "shutdown", "keep_outputs": True})
    assert r["kept_outputs"] is True
    _stop(svc)
    assert sim.writes == []
    assert sim.range == 2 and sim._open is False


def test_keep_outputs_text_false_is_false():
    # gotcha #3: the string "false" from a hand-typed console must not keep
    svc, sim = _service(off_on_shutdown=True)
    r = svc._dispatch({"cmd": "shutdown", "keep_outputs": "false"})
    assert r["kept_outputs"] is False
    _stop(svc)
    assert sim.range == 0
