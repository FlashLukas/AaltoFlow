"""Build a fully-simulated camera in one call. Qt-free on purpose."""

from __future__ import annotations

from .backends.sim import SimulatedCamera
from .camera import Camera
from .config import Config


def build_sim_system(cfg: Config | None = None, realtime: bool = True,
                     seed: int | None = None) -> tuple[Camera, SimulatedCamera]:
    """Return (camera, sim_backend) wired together but NOT yet started.

    realtime=True makes a grab take as long as the exposure (the GUI, the
    service); tests pass False to run instantly.
    """
    cfg = cfg or Config()
    backend = SimulatedCamera(cfg, seed=seed, time_scale=1.0 if realtime else 0.0)
    return Camera(backend, cfg), backend
