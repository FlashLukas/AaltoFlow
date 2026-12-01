"""pem100: Hinds Instruments PEM-100 photoelastic modulator controller.

A photoelastic modulator (PEM) is a fused-silica (or similar) bar squeezed at
its acoustic resonance by a piezo transducer: its birefringence, and so the
retardation it gives a passing beam, oscillates at tens of kHz. The PEM-100
controller runs the resonance; over RS-232 we set the three things it lets us
set -- the optical WAVELENGTH the retardation is computed for, the peak
RETARDATION (in waves), and INHIBIT (modulation off).

    config       -- every tunable number as dataclasses, saved to an .ini.
    backends     -- `base` the interface; `sim` a fake controller so
                    everything runs offline; `hinds_serial` the real one
                    (pyserial, imported lazily).
    modulator    -- the brain: validates, queues each set to ONE worker
                    thread that owns the slow serial line, reads back.
    net          -- the ZeroMQ service and a matching client.
    apps         -- the GUI.

Two controllers in one lab (Kerr and Faraday arms) = two instances of this
module, each with its own --config naming its COM port.
"""

__version__ = "0.3.0"
