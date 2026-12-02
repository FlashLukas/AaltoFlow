"""ls331: a Lake Shore Model 331 cryogenic temperature controller (two sensor
inputs, two control loops) as an AaltoFlow module.

The 331 runs its own control loops: you give a loop a setpoint in kelvin and
switch its output on, and it regulates. So this is a set-and-forget module
whose subtle job is saying honestly when a setpoint has been REACHED (inside a
tolerance, continuously for a hold time, not ramping), which is what a scan
waits on:

    config      -- every tunable number of this software, with save/load.
    backends    -- `base` defines the interface; `sim` is a cryostat stage on a
                   cold bath with the 331's loops, so everything runs offline;
                   `lakeshore331` drives the real controller through pyvisa
                   (GPIB or RS-232; the only file that imports pyvisa).
    controller  -- the brain: clamps, polls, decides `stable_<loop>`, makes a
                   heater fault or an invalid reading loud.
    net         -- the ZeroMQ service + a matching client + `describe`.

Units are kelvin throughout (the module drives the 331 with CSET units = K).
"""

__version__ = "0.1.0"
