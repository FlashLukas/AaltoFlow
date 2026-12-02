"""signaloc: Hinds Instruments Signaloc 2100 lock-in amplifier control.

The Signaloc is the lock-in used behind a photoelastic modulator (PEM): its
reference input carries the PEM frequency (~50 kHz) and it detects the 1f or
the 2f component of the detector signal, plus the DC level. It talks single
ASCII characters over a serial port (115200 baud).

What you control: AC gain (0..15 dB), time constant (2..516 ms), reference
1f / 2f, reference phase; actions autophase and calibrate.
What you read: X, Y, R, theta, DC, the reference frequency, the overload flag.

Layers, same as every module in the suite:

    tables       -- the discrete settings, command letters and number formats
    config       -- every tunable number as dataclasses, INI save/load
    backends     -- `base` = the interface, `sim` = a simulated Signaloc behind a
                    PEM (filter dynamics, overload, noise), `serial_signaloc` =
                    the real instrument (pyserial)
    lockin       -- the brain (SignalocLockIn): ONE polling thread owns every
                    reading; settle-aware acquisitions; autophase / calibrate
    net          -- ZeroMQ service + client on ports 5641/5642
"""

__version__ = "0.3.0"
