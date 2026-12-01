"""Build a fully-simulated supply in one call.

Wires the simulated BOP (with its coil load) into a BipolarSupply so the
service, the GUI and the tests run with nothing plugged in. Qt-free on purpose.
"""

from __future__ import annotations

from .config import Config
from .backends.sim import SimulatedBOP, SimulatedAnalogBOP
from .supply import BipolarSupply


def build_sim_system(cfg: Config | None = None, seed=None) -> tuple[BipolarSupply, SimulatedBOP]:
    """Return (supply, sim_backend) wired together but NOT yet started.
    The caller (service / test / GUI) calls supply.start()."""
    cfg = cfg or Config()
    # hardware.driver = "analog": simulate the analog programming chain (fixed
    # mode, no limit control, no output switch, no AO read-back, readings only
    # from configured monitor inputs) instead of the GPIB card.
    if str(cfg.hardware.driver).strip().lower() == "analog":
        backend = SimulatedAnalogBOP(load=cfg.sim, hw=cfg.hardware, seed=seed)
    else:
        backend = SimulatedBOP(load=cfg.sim, seed=seed)
    supply = BipolarSupply(backend, cfg)
    return supply, backend
