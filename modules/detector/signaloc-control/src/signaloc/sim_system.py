"""Build a fully-simulated Signaloc 2100 in one call. Qt-free on purpose."""

from __future__ import annotations

import time

from . import tables
from .backends.sim import SimulatedSignaloc
from .config import Config
from .lockin import SignalocLockIn


def build_sim_system(cfg: Config | None = None, clock=time.monotonic,
                     seed: int | None = None) -> tuple[SignalocLockIn, SimulatedSignaloc]:
    """Return (lockin, sim_backend) wired together but NOT yet started.

    The service ADOPTS at start and writes nothing; a simulator has no front
    panel that remembers anything, so its POWER-ON state is taken from cfg
    where cfg names one (gain / time constant / reference). That is the sim's
    own state, not a push: the brain still reports those three as UNKNOWN,
    exactly as it would with the real instrument, until they are set.
    """
    cfg = cfg or Config()
    backend = SimulatedSignaloc(clock=clock, seed=seed, order=cfg.demod.filter_order,
                                calibrate_s=cfg.hardware.calibrate_s)
    d = cfg.demod
    for attr, index_of, value in (("gain", tables.gain_index, d.gain),
                                  ("tc", tables.tc_index, d.time_constant),
                                  ("ref", tables.ref_index, d.reference)):
        if value:
            try:
                setattr(backend, attr, index_of(value))
            except ValueError:
                pass
    return SignalocLockIn(backend, cfg, clock=clock), backend
