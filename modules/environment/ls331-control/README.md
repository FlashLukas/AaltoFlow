# ls331-control -- Lake Shore 331 cryogenic temperature controller

The Lake Shore **Model 331**: two sensor inputs (**A**, **B**) and two control
loops -- **loop 1** drives the main heater (up to 50 W into 25 / 50 ohm, ranges
off / low / medium / high), **loop 2** drives the 0-10 V analog output as a
second, small heater -- as an AaltoFlow module, or fully simulated (a cryostat
stage on a cold bath, with the 331's loops) with no controller attached. Each
loop's setpoint in **kelvin** is a scan axis; the module says honestly when it
has been **reached**, and never pretends to regulate when it cannot.

![front panel](../../../front-panels/ls331.png)

*(simulator: the 331 was left regulating the stage at 10 K on the medium
range; input A on the stage, input B a little further down the cold finger.
The thermometer beside the cryostat is logarithmic, 1 K .. the upper limit.)*

Ports **5643 / 5644**.

> **Not yet run on the instrument.** The real backend is tested against a fake
> pyvisa instrument that answers in the reply formats of the manual; every
> exchange that needs a look on the real unit is marked `# VERIFY` in
> `src/ls331/backends/lakeshore331.py`.

## Run

```powershell
cd modules\environment\ls331-control
uv sync --extra gui                                  # simulator only
uv sync --extra gui --extra real                     # + pyvisa, for the real 331
uv run scripts/run_service.py                        # simulated cryostat
uv run scripts/run_service.py --real --resource GPIB0::12::INSTR   # over GPIB
uv run scripts/run_service.py --real --port COM5     # over RS-232 (= ASRL5::INSTR)
uv run scripts/run_gui.py --connect localhost
uv run scripts/ls331_console.py range medium
uv run scripts/ls331_console.py setp 1 20
uv run scripts/smoke_test.py                         # offline sanity check, seconds
```

**`uv sync` removes extras you do not name** -- on the lab PC always sync with
`--extra gui --extra real`. GPIB needs NI-VISA (or Keysight IO Libraries)
installed; RS-232 also works with the pure-Python pyvisa-py. A `ls331.ini`
next to this README (not in git) is loaded by the service when present: put
the address there (`[hardware] resource = GPIB0::12::INSTR`) and, if the
sample cannot take room temperature, a lower ceiling
(`[limits] setpoint_max_K = 200`).

## How it works, and why

- **The 331 runs the loops.** You give a loop a setpoint and switch its output
  on (loop 1: a heater range other than off; loop 2: the analog output on the
  loop); the 331 regulates. The module's subtle job is saying when a setpoint
  is **reached** (`stable_1` / `stable_2`): the loop's output on, its control
  input reading a valid temperature, no ramp running, not in open-loop mode,
  and |T - setpoint| <= `tolerance_K` (0.1 K) continuously for
  `stable_time_s` (30 s). A new setpoint clears the flag in the same locked
  step that stores it, and a poll that started before a command never counts
  towards it -- so scan-core's `adopt_then_flag` can never accept a stale
  "reached" from the previous point. The settle timeout a scan gets is
  derived (the whole range at `slowest_rate_K_per_min`), because cooling
  towards the bath is slow.
- **Kelvin throughout.** Setpoints are only sent to a loop whose setpoint
  units (CSET) are kelvin; a loop left in Celsius or sensor units on the front
  panel is reported, and its setpoints are refused until you choose its
  control input here (which also sets kelvin).
- **Start changes nothing.** The service ADOPTS both setpoints, the control
  inputs, modes, PID gains, ramps, manual outputs and the heater range, and
  sends queries only (*IDN?, then readings). A setpoint outside our limits is
  a warning, never a write. Settings changed on the front panel later are
  noticed (every `settings_poll_s`) and adopted.
- **Stop leaves the 331 regulating** (`hardware.heater_off_on_shutdown`,
  default **False**). A cryostat at temperature should stay there when the
  software stops: the 331 runs its loops by itself, and switching the heater
  off would send the sample towards the bath, unattended. Set it True to have
  a clean stop switch the heater range off and loop 2 off. A restart for a
  code update (`shutdown {keep_outputs: true}`) never switches anything.
  *(This is the opposite default to tc200-control, whose heater is a hot plate
  in a room: there "off" is the safe state, here "keep regulating" is.)*
- **An invalid reading is NaN, never a stale number.** RDGST? is read with
  every reading: invalid, temperature under/over range, units zero/over range
  all make the temperature NaN (the reason is shown as `reading_a/b`), and a
  KRDG? of exactly 0 K is never taken as real.
- **A heater fault is loud.** HTRST? (open load / short) becomes an error
  event, `heater_fault` in every status frame, a red banner in the GUI;
  loop 1 is then never "reached", and switching the heater range on is
  refused while the fault lasts.
- **Clamped, and said so.** Setpoints (both loops, also a sweep's target) to
  `limits.setpoint_min_K .. setpoint_max_K` (0..325 K), the heater range to
  `limits.max_heater_range`, ramp rates to 0.1..100 K/min, PID to the 331's
  ranges, the manual output to `limits.manual_output_max_pct` -- each clamp is
  a warn event. The limits can only be changed from the instrument's own PC.
- **Fly scans** use the 331's OWN ramp: `ramp_setpoint {loop, setpoint_K,
  rate_K_per_s}` sends `RAMP <loop>,1,<rate>` and `SETP`, returns a numbered
  `ramp_id`, and status `ramping_<loop>` (RAMPST?) says when it is over.
  While it runs, the poll thread reads both temperatures every `ramp_poll_s`
  and streams them (`stream_start/_read/_stop`, group `temperature`); a fly
  row is binned by the MEASURED temperature of the loop's control input.
  `ramp_stop` (a safety verb) ends a ramp where the temperature is. The ramp
  stays on at the sweep's rate afterwards (shown in the loop's ramp setting).
- **One instrument, one service.** The real backend claims its VISA address
  with hwlock before the first byte (`GPIB0::12::INSTR` = `GPIB::12`,
  `COM5` = `ASRL5::INSTR`); a second service on the same 331 exits with code 4.
- **Serial is slow**: every command waits `command_gap_s` (50 ms) after the
  previous one; a full poll is ~13 queries, so `poll_s` 0.5 s is about the
  fastest that makes sense on RS-232.

## Zones: automatic heater range and PID by temperature

The 331 has its own **zone table**, up to 10 zones per loop. Each zone has an
upper temperature (**top**, K), **P, I, D**, a **manual output** (%) and --
loop 1 only -- a **heater range**. Zone 1 runs from 0 K to its top, zone 2
from there to its own top, and so on; the tops must rise, and a top of **0**
marks an unused zone (the 331 stops reading the table there). When a loop's
control **mode is `zone`**, the 331 picks the gains, manual output and heater
range from the zone the **setpoint** falls in, every time the setpoint
changes. That is how the heater range switches by itself on a He-flow
cryostat, e.g. with the 50 ohm heater:

| zone | top (K) | range | (P, I, D as tuned for that span) |
|---|---|---|---|
| 1 | 20 | low (0.5 W) | |
| 2 | 80 | medium (5 W) | |
| 3 | 325 | high (50 W) | |
| 4..10 | 0 | (unused) | |

The table lives **in the 331** and keeps working with this software stopped.
The GUI edits the 331's own table: **Zones...** (on each loop tab, under the
loop settings) shows both tables as the 331 holds them, the row of the zone the
setpoint is in highlighted; **Read from 331** asks the box again, **Write to
331** sends the edited table. Then switch the loop's mode to **Zone** (the
dialog has a button; the loop tab's Mode box switches back). The console does
the same: `zones 1` prints loop 1's table, `zone 1 2 80 50 20 0 0 medium`
writes zone 2.

- **Read at connect and on demand, not in the poll** (10 queries per loop):
  at start (queries only, like everything else at start), on *Read from 331*
  / `read_zones`, when a loop is switched to zone mode, and after every
  write. A table edited on the front panel is seen at the next of these.
  Status carries `zone_1` / `zone_2` (the zone the setpoint is in, 0 = none)
  and `zones_rev` (changes whenever a table does).
- **Refused, not clamped.** Every row is checked before any is written: zone
  1..10, top 0..`setpoint_max_K`, P / I / D in the 331's ranges, manual
  output up to `manual_output_max_pct`, heater range up to
  `max_heater_range`, rising tops. A table acts later and unattended, so
  writing something other than what was asked would be a nasty surprise.
  Only zones that differ are sent; then the table is read back, and a zone the
  331 did not keep is a warning.
- **The heater limit holds in zone mode too.** A setpoint, a sweep, or
  switching to zone mode is refused if it would land loop 1 in a zone whose
  range is above `max_heater_range` (a table set on the front panel can hold
  one; reading such a table warns). While the 331 reports a heater fault, a
  zone with the heater on cannot be written to a loop in zone mode.
- Loop 2 (the analog output) has no heater ranges; its range field is left as
  the 331 holds it.

## Verbs (besides the universal ones)

`set_setpoint {loop, setpoint_K}`, `ramp_setpoint {loop, setpoint_K,
rate_K_per_s}` -> `ramp_id`, `ramp_stop {loop?}` (safety), `set_ramp {loop, on,
rate_K_per_min?}`, `set_ramp_rate {loop, rate_K_per_min}`, `set_heater_range
{range}` (off/low/medium/high or 0..3), `set_loop2_output {on}`, `heater_off`
(safety: both outputs off), `set_mode {loop, mode}` (manual_pid, zone,
open_loop, autotune_pid, autotune_pi, autotune_p), `set_pid {loop, p, i, d}`,
`set_p` / `set_i` / `set_d {loop, value}`, `set_manual_output {loop, percent}`,
`set_control_input {loop, input}`, `stream_start` / `stream_read` /
`stream_stop`; the zone table: `get_zones {loop}` (the copy last read),
`read_zones {loop}` (ask the 331 again), `set_zone {loop, zone, top_K, p, i,
d, mout_pct, range}`, `set_zones {loop, zones: [{zone?, top_K, p, i, d,
mout_pct, range}, ...]}` -- each replies with the table `{loop, mode,
setpoint_K, zones: [...], used, active_zone, read_at, zones_rev}` (the writes
also `written`, `mismatch`). `loop` defaults to 1.

## Files

```
src/ls331/config.py              tunables of this software (temperature, limits, hardware, sim, ui)
src/ls331/backends/base.py       the interface + RDGST / HTRST decoding
src/ls331/backends/sim.py        simulated cryostat + the 331's loops (offline)
src/ls331/backends/lakeshore331.py  the real 331 through pyvisa (the only vendor-touching file)
src/ls331/controller.py          the brain: adopt, clamp, poll, "reached", faults, sweeps
src/ls331/net/                   service, client, describe, protocol
src/ls331/apps/                  GUI (one tab per loop), settings and zones dialogs, theme
scripts/                         run_service, run_gui, ls331_console, smoke_test
```
