# kepco-control

Control for a **Kepco BOP** bipolar operational power supply (four quadrants;
written for the BOP 20-10, +-20 V / +-10 A, and used with a BOP 50-8D, +-50 V /
+-8 A) with the BIT 4886 GPIB card: choose **current
or voltage mode**, set the **setpoint** and the complementary **limit**, switch
the **output** on and off, and read back the **measured voltage and current** --
over GPIB (SCPI), or fully simulated with a coil on the output.

A second real interface, the **analog programming input** driven by one NI
DAQ analog output (`hardware.driver = "analog"`), serves setups without GPIB
-- see [Analog programming](#analog-programming-ni-daq-ao).

![kepco front panel](../../../front-panels/kepco.png)

*Current mode, 2.5 A into the simulated coil (2 ohm, 0.1 H) with an 8 V
compliance -- a BOP FOUND live at start and adopted without a single write
(the log line says so). The V-I plane shows the four quadrants of a bipolar
supply; the dot is the measured operating point (after a ramp, its trail runs
up the coil's load line V = I R). Dashed: the voltage limit. Dotted: the
target.*

This is the supply **on its own**: a safe, scannable source of amps or volts.
`clMag-control` drives a Kepco too, as the actuator inside a magnetic-field
loop; nothing here knows about fields or calibrations.

> **Same unit as clMag-control.** On the rig this BOP is the SAME physical
> supply clMag-control drives (GPIB0::6::INSTR, the default here too).
> **Never run kepco-control and clMag-control at the same time**: two services
> would program one output against each other. Stop one before starting the
> other; kepco adopts whatever clMag left on the output (and vice versa, clMag
> has its own start-up rules).

## What it does for you

- **Ramps every change.** A setpoint is never applied as a step: the brain
  walks the output at `ramp.rate_A_per_s` (or `rate_V_per_s`), 20 times a
  second. With a coil on the output V = L dI/dt, so a step would slam the
  supply into its limit.
- **Ramps to zero before the output goes off.** The BOP's own `OUTP OFF`
  drops the output to 0 in one step, so "Output off" here means: ramp to 0,
  wait `ramp.off_hold_s` for the load current to follow, then `OUTP OFF`.
  The same happens when the service stops (Ctrl-C, the launcher's Stop, the
  `shutdown` verb) -- sped up to finish within `safety.shutdown_ramp_s` --
  and, if you enable it, when no client has spoken for `safety.watchdog_s`.
  Exception: `shutdown{keep_outputs: true}` (a restart for a code update) does
  not ramp and sends no `OUTP OFF` -- the output stays as it is (a ramp in
  progress stops where it is) and the next start adopts it.
- **Changes nothing at start.** The service READS the BOP -- mode, setpoint,
  limit, output on/off (`FUNC:MODE?`, `VOLT?`, `CURR?`, `OUTP?`) -- and adopts
  it; the only write is `*CLS` (clears the error queue). A live output stays
  live at the value it has, and the ramp continues from there when you set a
  new value. The `[output]` values of a loaded .ini are NOT pushed at start;
  they reach the supply only when you set them.
- **Clamps** every setpoint to the envelope in `[limits]` and says so.
- **Honest scan values.** `measured_voltage` / `measured_current` come from
  `acquire`: wait for the readback to settle (the BIT 4886 averages its last
  16 conversions, ~320 ms), then average fresh readings.

## The two modes (how the BOP thinks)

The BOP has a **main** channel (what the mode regulates) and a **limit**
channel (the other quantity, as an absolute value in both polarities):

| mode    | you set (ramped)  | limit (applied at once)       |
|---------|-------------------|-------------------------------|
| current | `set_current` A   | `set_voltage_limit` V (compliance) |
| voltage | `set_voltage` V   | `set_current_limit` A         |

The mode can only be changed with the output off. `describe` offers only the
knobs of the active mode, so its revision changes with the mode.

## Layout

```
src/kepco/
  config.py              Output / Ramp / Limits / Safety / Acquisition / Hardware / Sim / UI + .ini
  backends/
    base.py              BipolarSupplyBackend Protocol -- the interface everything depends on
    sim.py               SimulatedBOP -- a BOP driving an R-L coil, runs offline
    bop_gpib.py          VisaBOP -- the real unit over GPIB (SCPI, lazy pyvisa import)
    bop_analog.py        AnalogBOP -- the programming input from an NI AO (lazy nidaqmx import)
  analog_chain.py        the analog chain's arithmetic (gain, clamp, envelope) -- no hardware
  supply.py              BipolarSupply -- clamps, ramps, safety, measures, acquires (one worker thread), sweeps
  softramp.py            the current sweep's walk (a byte-identical copy of suite-common's)
  stream.py              the record of every measurement, for fly scans
  sim_system.py          build_sim_system(cfg) -- wire the simulator into a BipolarSupply
  net/
    protocol.py          wire shapes + default ports (5581/5582)
    describe.py          the self-description (mode-dependent)
    service.py           KepcoService -- owns the supply, serves it over ZeroMQ
    client.py            KepcoClient -- BipolarSupply-compatible facade over the socket
  apps/                  gui.py (QuadrantIndicator), settings_dialog.py, theme.py
scripts/
  run_service.py         start the service (simulated by default, --real for GPIB)
  run_gui.py             the GUI (local simulator, or --connect HOST)
  kepco_console.py       standalone raw-protocol console (only needs pyzmq)
  smoke_test.py          quick offline check
tests/                   pytest: config, brain (ramp/safety/clamps/threads), describe, net, GUI
```

## SCPI used (real backend, BIT 4886 manual)

| function                     | command                        | manual |
|------------------------------|--------------------------------|--------|
| mode                         | `FUNC:MODE VOLT` / `CURR`      | B.22   |
| voltage (or voltage limit)   | `VOLT <v>`                     | B.57   |
| current (or current limit)   | `CURR <a>`                     | B.48   |
| full-scale range (no 1/4-scale transient) | `CURR:RANG 1` / `VOLT:RANG 1` (per mode) | B.52 / B.61 |
| output                       | `OUTP ON` / `OFF`              | B.20   |
| measure                      | `MEAS:VOLT?` / `MEAS:CURR?`    | B.18/19 |
| identity / errors            | `*IDN?` / `SYST:ERR?`          | A.6 / B.80 |

There is **no** separate limit or protection command on GPIB (manual
4.1.1.1): the limit is programmed with the other quantity's own command. The
front-panel screwdriver limits still apply on top. Nothing has been run on the
instrument yet: every call is marked `# VERIFY` in `bop_gpib.py`. Default
address `GPIB0::6::INSTR` (the BIT 4886 factory setting) -- change it in the
`.ini` or with `--visa`.

## Analog programming (NI DAQ AO)

The magneto-optical spectrometer drives its Kepco bipolar supply (feeding an
electromagnet) through the supply's **analog programming input**, from one NI
DAQ analog output. No GPIB, no Hall probe:

```
NI AO (Dev1/ao0), clamped to +-4.9 V  ->  BOP programming input (x gain)  ->  coil
```

Select it with `hardware.driver = analog` in the `.ini` (or `--driver
analog`); GPIB stays the default. Everything above the backend -- ramps,
clamps, ramp-to-zero before "off", acquire, sweeps, describe, the GUI -- is the
same brain. What the analog path cannot do, it refuses or reports as unknown
instead of pretending:

| | GPIB (BIT 4886) | analog programming |
|---|---|---|
| mode | software (`FUNC:MODE`) | the supply's own switch: only `hardware.analog_mode` is accepted, the other mode is **refused** |
| limit (compliance) | programmed | the front-panel limit control: limit setters are **refused**, the limit shows as null |
| output on/off | `OUTP ON/OFF` | no switch: **off = ramp to 0, then 0 V** on the input; on = drive the input |
| envelope | `limits` | `limits` narrowed to `+-analog_ao_limit_V x gain` (default 4.9 A) |
| state at start | read and adopted | **cannot be read back** (an NI AO): nothing is written, 0 is *assumed* and `output_unknown` is true until the first write |
| measured V / I | `MEAS:VOLT?` / `MEAS:CURR?` | only from wired monitor inputs (`analog_ai_current` / `analog_ai_voltage`); otherwise **null**, never the commanded value (that is `programmed`) |
| address claim (hwlock) | the GPIB address | the NI **card** (device name + serial), the same strings usb6001-control and mag2d claim -- so they can never drive it at the same time |

Settings (all in `[hardware]`, which only this PC may change remotely):
`driver`, `analog_mode` (current/voltage), `analog_ao_channel` (Dev1/ao0),
`analog_ao_limit_V` (4.9), `analog_amps_per_volt` (1.0) /
`analog_volts_per_volt` (2.0) -- output per programming volt -- and the optional
monitor inputs `analog_ai_current` / `analog_ai_voltage` with
`analog_monitor_*_per_volt`.

**The gain depends on the model.** A BOP takes +-10 V on its programming input
for full scale, so the gain is the rating divided by 10:

| model | voltage mode | current mode |
|---|---|---|
| BOP 20-10 (the defaults) | 2 V/V | 1 A/V (VERIFY) |
| BOP 50-8D | **5 V/V** (seen on the front display, 2026-12-04) | 0.8 A/V (VERIFY) |

A wrong gain is not a small error: with 2 V/V configured on a 50-8D, "20 V" in
the software asked the supply for 50 V, so both front-panel limits were hit
long before the software's own limit -- and on the positive side the supply,
crossing into its voltage limit with a coil on the output, gave an erratic
field. Check the gain once: program a small value and read the BOP's display.

**The gain may be negative** (the chain checks only that it is finite and not
zero). Use that when the programming leads are swapped on purpose -- e.g. to
clear a ground-loop or limit problem -- so that a positive value in the software
is still a positive output: swapped leads on a 50-8D = `analog_volts_per_volt =
-5.0`. Set `limits` to the model's ratings too (`voltage_min/max_V = -+50`,
`current_min/max_A = -+8` for a 50-8D): the envelope is the narrower of the
limits and `analog_ao_limit_V x |gain|`.

**The compliance limits are the front panel's** on the analog path: the
VOLTAGE LIMITS and CURRENT LIMITS boxes each hold two screwdriver controls
(the negative and the positive limit) and a lamp that lights while the supply
is limiting. Set them with the output at the largest value you will use: turn
the control until the lamp goes out, then add a margin. A supply whose limit
lamp lights on one side only has its two controls set differently.

Shutdown, and a restart: ramp to zero, then 0 V is left on the AO (also when
the service never drove it -- the old program zeroed on close too). Nothing in
`bop_analog.py` has run on the card yet: every hardware call is `# VERIFY`.

```powershell
.\dev.ps1 sync --extra gui --extra analog            # nidaqmx; + the NI-DAQmx runtime
.\dev.ps1 run python scripts\run_service.py --driver analog                       # simulated chain
.\dev.ps1 run python scripts\run_service.py --real --driver analog --ao Dev1/ao0  # the card
```

## Setup and run

The tree lives in OneDrive, so keep the environment outside it with `dev.ps1`
(it points uv at `%LOCALAPPDATA%\uv-venvs\kepco-control`):

```powershell
cd modules\source\kepco-control
.\dev.ps1 sync --extra gui                  # add --extra real on the lab PC (pyvisa)
.\dev.ps1 run pytest -q
.\dev.ps1 run python scripts\smoke_test.py
.\dev.ps1 run python scripts
un_service.py              # simulated
.\dev.ps1 run python scripts
un_service.py --real       # the BOP over GPIB
.\dev.ps1 run python scripts\run_gui.py --connect localhost
.\dev.ps1 run python scripts\run_gui.py --demo           # local sim, output on at 2.5 A
```

Console (raw protocol, only pyzmq):

```
.\dev.ps1 run python scripts\kepco_console.py
    bop> vlim 5
    bop> i 1.5
    bop> out on
    bop> acquire
    bop> out off
```

## In a scan

`kepco.current` (current mode) or `kepco.voltage` (voltage mode) is the axis;
it settles when the service has adopted the new target AND the ramp is over.
`kepco.measured_current` / `kepco.measured_voltage` are the detectors (one
acquisition serves both). A setpoint changed while the output is OFF settles
at once -- nothing moves -- so switch the output on in a routine before the scan.

## Sweep (fly scans)

The current can be swept continuously at a set pace (current mode), so a
scan-core fly axis can fly it: the supply sweeps over each row, the detectors
stream, and every sample is binned by the **measured** current -- with a coil
on the output it lags the programmed value by L/R, and the measurement says
where it really was.

| verb | args | |
|---|---|---|
| `ramp_current` | `current_A`, `rate_A_per_s` | sweep to the target at this pace; reply `{"ramp_id": n}` |
| `ramp_stop` | | end it where it is (safety verb: a viewer may send it) |
| `stream_start` / `stream_read` / `stream_stop` | | every V/I measurement with its time: `current`, `voltage`, `programmed` |

* The service walks the setpoint (`softramp.py`, a copy of
  `suite-common/src/suite_common/softramp.py`) at `ramp.step_hz` and programs
  every step; each value comes from the elapsed time, so a slow bus write does
  not slow the sweep. The ordinary ramp rate (`ramp.rate_A_per_s`) is not
  touched: the sweep has its own pace, clamped (with a warning) to
  `limits.sweep_rate_min_A_per_s .. rate_max_A_per_s`, the target to the
  current envelope.
* While it runs (or a stream records) V and I are measured at
  `hardware.stream_poll_hz` (10 Hz; VERIFY the GPIB budget on the BIT 4886).
* Status: `sweeping`, `ramp_id` (the newest sweep), `sweep_target_A`,
  `sweep_rate_A_per_s`; `ramping` stays True while a sweep runs, so a sweep
  is over when `ramp_id` is yours and `ramping` is false.
* **It never switches the output on.** With the output off only the stored
  setpoint walks; switching on later ramps to it as usual.
* A current set, output off (also NOW), a mode change, the lost-client
  watchdog and the **voltage limit** (the supply at its compliance: the current
  no longer follows) stop a sweep. A new sweep replaces a running one from where
  it got to. If the worker has moved the output meanwhile, the sweep stops
  programming and only moves the setpoint, so a coil never sees a step.

The GUI's setpoint card has the rate, **Sweep to** (the value above) and **Stop**.

## Demagnetise

Takes the remanent field of an electromagnet's core away: the output walks
through setpoints of alternating sign and linearly decaying size,
+A, -A(1-1/N), +A(1-2/N), ... down to 0, each reached with the ordinary ramp
(`ramp.rate_*`) and held `dwell_s`. Every reversal drives the core round a
smaller hysteresis loop, so it ends near zero remanence. Works in either mode
and on both interfaces (GPIB and analog); the amplitude is in the mode's unit.

| verb | args | |
|---|---|---|
| `demag` | `amplitude`, `steps` (20), `dwell_s` (0.5) | start; reply `{"demag_id": n}` |
| `demag_abort` | | end it and ramp to 0 (safety verb: a viewer may send it) |

* Status: `demagnetising`, `demag_id`, `demag_step` / `demag_steps`,
  `demag_result` (`OK` or `cancelled: <why>`). describe declares `demag` as a
  waitable action, so a scan can run it in a routine (e.g. before_scan).
* It switches the output ON if it is off, and OFF again at the end; an output
  that was on stays on, at 0.
* The amplitude is clamped (with a warning) to the smaller side of the envelope.
* Any other setpoint, output off (also NOW), a sweep, a mode change, the
  lost-client watchdog and shutdown cancel it.

The GUI's **Demagnetise** card has the amplitude, the number of steps,
**Demagnetise** and **Stop**; the console `demag <amp> [steps]` / `demag stop`.

## Using it from Python

```python
from kepco.net.client import KepcoClient

bop = KepcoClient(host="localhost")
bop.start()
bop.set_voltage_limit(5.0)
bop.set_current(1.5)
bop.set_output(True)                 # ramps from 0 to 1.5 A
print(bop.status().ramping)
bop.set_output(False)                # ramps to 0, then OUTP OFF
bop.shutdown()                       # closes the client, not the service
```
