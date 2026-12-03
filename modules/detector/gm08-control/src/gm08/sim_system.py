"""Build a fully-simulated gaussmeter in one call. Qt-free on purpose."""

from __future__ import annotations

from .backends.sim import SimulatedGM08
from .config import Config
from .gaussmeter import Gaussmeter


def build_sim_system(cfg: Config | None = None, realtime: bool = True,
                     **sim_kwargs) -> tuple[Gaussmeter, SimulatedGM08]:
    """Return (gaussmeter, sim_backend) wired together but NOT yet started.

    realtime=True makes each simulated reading take as long as on the real
    GM08 (~0.27 s) -- right for the GUI and the service; tests pass False to
    run fast.
    """
    cfg = cfg or Config()
    sim_kwargs.setdefault("realtime", realtime)
    backend = SimulatedGM08(**sim_kwargs)
    return Gaussmeter(backend, cfg), backend
