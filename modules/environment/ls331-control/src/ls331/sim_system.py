"""Build a fully-simulated Lake Shore 331 in one call.

Wires the simulated cryostat (backends/sim.py) into the brain so the service
(and tests) run with nothing plugged in. Qt-free on purpose.
"""

from __future__ import annotations

from .backends.sim import SimulatedLs331
from .config import Config
from .controller import Ls331Controller


def build_sim_system(cfg: Config | None = None, **sim_kwargs) -> tuple[Ls331Controller, SimulatedLs331]:
    """Return (controller, sim_backend) wired together but NOT yet started.
    The caller (service / test / GUI) calls controller.start(). `sim_kwargs`
    set the simulated box's starting state (setpoint_1_K, heater_range, ...);
    bath, thermal link and start temperature default to cfg.sim. A `clock` is
    shared by the box and the brain, so a test can fast-forward both at once."""
    cfg = cfg or Config()
    sim_kwargs.setdefault("bath_K", cfg.sim.bath_K)
    sim_kwargs.setdefault("link_W_per_K", cfg.sim.link_W_per_K)
    sim_kwargs.setdefault("start_K", cfg.sim.start_K)
    backend = SimulatedLs331(**sim_kwargs)
    if "clock" in sim_kwargs:
        return Ls331Controller(backend, cfg, clock=sim_kwargs["clock"]), backend
    return Ls331Controller(backend, cfg), backend
