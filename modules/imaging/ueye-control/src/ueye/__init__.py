"""ueye: an IDS uEye USB camera (UI-124x and similar, uEye API), or a simulator
of one. Image acquisition only: exposure, gain, frame rate, live view,
snapshots, saving.

    config      -- every tunable number as dataclasses, with .ini save/load.
    imaging     -- PNG encode/decode, binning, the array wire format (numpy only).
    backends    -- `base` (the interface), `sim` (the simulator), `ueye` (the
                   real camera through pyueye, loaded only when opened);
                   `real_backend(cfg)` builds it.
    camera      -- the brain: clamps settings, owns the grab thread, the
                   scan-safe `snapshot`, frames out, saving.
    net         -- the ZeroMQ service, client and `describe` manifest.
"""

__version__ = "0.1.0"
