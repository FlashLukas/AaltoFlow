"""gm08: Hirst Magnetic Instruments GM08 gaussmeter (Hall probe, USB HID); reads, and sets only the range.

    config    -- every tunable number as dataclasses, with .ini save/load.
    backends  -- `base` (the interface and the reply -> mT arithmetic, from the
                 GPL Hirst driver), `sim` (a simulated GM08 answering the same
                 raw bytes), `gm08` (the real meter through Windows' own HID
                 driver, ctypes only).
    gaussmeter -- the brain: owns the polling thread, follows whatever range,
                 units and mode are set on the meter's keys, sets the range
                 when asked (the one setting it changes), and the scan-safe
                 `acquire` (mean +- sd of readings that all started after the
                 trigger and the settling wait).
    probe     -- lists the GM08s this PC can see (Mission Control).
    net       -- the ZeroMQ service, client and `describe` manifest.

Every field value on the wire is in millitesla (mT). Nothing in this package
changes a setting of the meter.
"""

__version__ = "0.1.0"
