# signaloc-control -- Lock-in (Hinds Instruments Signaloc 2100)

The lock-in that sits behind a **photoelastic modulator (PEM)**: its reference
input carries the PEM frequency (~50 kHz) and it detects the **1f** or the
**2f** component of the detector signal, plus the DC level the modulation
rides on. It talks single ASCII characters over a serial port (115200 baud).

Ports 5641 / 5642. Simulation by default; `--real --port COMn` for the
instrument.

![front panel](../../../front-panels/signaloc.png)

```powershell
cd modules\detector\signaloc-control
uv sync --extra gui                    # add --extra real on the lab PC (pyserial)
uv run pytest -q
uv run scripts/smoke_test.py           # offline sanity check, prints what it does
uv run scripts/run_service.py          # simulated; --real --port COM8 for the instrument
uv run scripts/run_gui.py --connect localhost
uv run scripts/signaloc_console.py     # raw-protocol console (pyzmq only)
```

## What it offers

| | |
|---|---|
| controls | AC gain (0 .. 15 dB), time constant (2 .. 516 ms), reference 1f / 2f, reference phase (deg) |
| actions | **acquire** (settle, average, latch), **autophase**, **calibrate** |
| scan detectors | x, y, r, theta, dc (V / deg), frequency (Hz), overload -- all from one acquisition |
| live indicators | the same, unsettled, for panels |
| stream | x, y, r, theta, dc for fly scans |

## Things to know

- **The Signaloc cannot report its gain, time constant or reference.** No
  command we know reads them back (we have no manual; everything comes from
  the lab's old Python driver). So the service **writes** the `[demod]` values
  of its .ini (gain, time_constant, reference) at every start, and the
  instrument never runs on settings nobody knows. A value left empty in the
  .ini is not written and stays **unknown** -- empty in the GUI, `null` in
  status -- until it is set. The phase is read, not written. A value set
  later -- from the panel, the Settings dialog, a script or a scan -- is
  written to the lock-in AND saved to that same .ini (as gm08 saves its field
  factor), so the next start brings back the last values used. The service
  prints the file it saves to; with no .ini yet, the first change creates
  `signaloc.ini` in the module folder.
- **acquire waits for the filter.** The settle time is computed from the time
  constant and the filter order (99 % of a step: 6.6 tau for the assumed
  order 2). While the time constant is unknown it assumes the longest one,
  516 ms (3.4 s per point): slow but never wrong. The old program read
  whatever came 0.2 s after a change.
- **No reference = NaN**, not 0 Hz; `ref_ok` false and the GUI's NO REF lamp.
- **Calibrate is never sent at start** (the old program did, on every connect).
- **Autophase** measures theta, shifts the phase so the signal lies on +X
  (Y -> 0, X > 0), waits for the filter and checks the result. If the
  instrument turns out to rotate the other way round, it tries the opposite
  convention once and remembers it.
- **set_phase** sends the shift from the CURRENT phase (read first), wrapped
  into one turn of 4096 steps, then reads the phase back and refuses loudly
  if it did not land.
- **Two Signalocs** in the lab: add a module instance in Mission Control
  (own ports, own `--port`). The COM port is claimed (hwlock), so two services
  can never drive one instrument.

## Fixed bugs of the old driver (each pinned by a test)

1. theta = arctan(Y/X) * 360/pi: doubled, and blind to the quadrant -> atan2,
   in degrees (`tests/test_tables.py`).
2. setPhase took abs() of the difference, so a move to a larger angle went
   the wrong way; the step count did not wrap -> signed shift modulo 4096,
   read back and checked.
3. A fixed 0.2 s delay instead of waiting for the filter -> acquire computes
   the settle time (`tests/test_lockin.py`).
4. Frequency 0 Hz without a reference -> NaN.
5. A malformed reply stopped the readings -> the poll thread reports
   `hw_error`, drains the line and goes on.

Hardware facts still to confirm on the instrument are marked `# VERIFY` in
`src/signaloc/backends/serial_signaloc.py` and `src/signaloc/tables.py`.
