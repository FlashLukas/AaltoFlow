"""Build a fully-simulated PEM-100 system in one call.

Wires the simulated controller into a Modulator so the service, the GUI and
the tests run with nothing plugged in. Qt-free on purpose.
"""

from __future__ import annotations

from .config import Config
from .backends.sim import SimulatedPEM100
from .modulator import Modulator


def build_sim_system(cfg: Config | None = None) -> tuple[Modulator, SimulatedPEM100]:
    """Return (modulator, sim_backend) wired together but NOT yet started.
    The caller (service / GUI / test) calls modulator.start()."""
    cfg = cfg or Config()
    backend = SimulatedPEM100(startup=cfg.sim)
    return Modulator(backend, cfg), backend
