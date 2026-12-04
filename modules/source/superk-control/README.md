# superk-control

Control for an **NKT Photonics SuperK EXTREME** supercontinuum (white-light)
laser with **SuperK SELECT** acousto-optic tunable filters (AOTF): switch the
emission, set the power level, choose the AOTF crystal, and tune up to **8
lines** (wavelength + RF amplitude each) -- through NKT's SDK (`NKTPDLL.dll`),
or fully simulated with no hardware.

![superk front panel](../../../front-panels/superk.png)

*The simulated laser as it is left: emission off, RF off. The spectrum indicator shows the
white-light envelope (dashed = not emitting), the tuning windows of the three
crystals (the active one lit) and each line at its wavelength, in its own
colour, as tall as the model says it is bright.*

> **CLASS 4 LASER.** Starting the service or a GUI never switches emission on.
> Starting it changes nothing at all: the service READS the laser (emission,
> interlock, RF, power level, crystal, all 8 lines) and adopts that state --
> a laser left emitting is shown as emitting, not switched off. The one
> possible start-up write is arming the laser's watchdog, and only if its
> value differs from `hardware.watchdog_s`.
> **Lost client:** a remote GUI that switches emission on owns it and pings
> every second; if it falls silent for `hardware.client_timeout_s` (5 s), the
> service switches emission off. A scan routine (no owner) is never cut.
> `Emission ON` asks for confirmation (GUI, console) or is flagged `danger`
> (describe), and is **refused while the interlock is not OK**. Stopping the
> service switches RF and emission off; the laser's own watchdog switches
> emission off if the service is killed. `shutdown{keep_outputs: true}` (a
> restart for a code update) leaves emission and RF as they are for the next
> start to adopt -- the laser's watchdog still cuts emission if that start
> takes longer than `hardware.watchdog_s` (10 s).

## The lab system

| part | what it does |
|---|---|
| SuperK EXTREME EXW-12 | the white-light source, ~400-2400 nm |
| SuperK SELECT (VIS-nIR / nIR2) | two AOTF crystals, 500-900 nm and 800-1400 nm |
| SuperK SELECT2 (- / IR) | one AOTF crystal, 1100-2000 nm |
| one SELECT RF driver | drives ONE crystal at a time, 8 RF channels = 8 lines |

Because there is one RF driver, the crystal is a **selection**: the lines
come out of the active crystal only, and its range changes when you switch (the
`describe` manifest's revision moves with it, so a control panel or scan-core
re-reads the limits).

### Auto crystal (`filters.auto_switch`, default on)

A wavelength outside the active crystal but inside another crystal of the
table **selects that crystal** first, then is set -- the same safe sequence as
the Crystal control (RF off, select, every line re-sent, RF back on). So a
spectrum scan 500 -> 1000 nm really gets 1000 nm instead of being clamped at
the VIS-nIR edge (900 nm) with a warning nobody sees during a scan.

- Where two crystals overlap (800-900 nm) the **overlap rule** decides (next
  section); by default the **active one is kept**: no needless switch.
- A wavelength **no crystal covers** is still clamped to the active crystal and
  announced, as before -- unless it lies in a **gap between two crystals**
  (e.g. 811-829 nm on the MO laser: VIS/nIR ends at 810, nIR/IR starts at 830).
  That one is refused and nothing is written. In a **scan** the refusal carries
  `"skip_point": true`, so that point is **skipped with a warning** (not
  measured, listed in the file's `skipped_points`) and the scan goes on.
- The other lines are re-clamped into the new crystal (a lit one that moves is
  announced as a warning).
- The wavelength controls in `describe` span the **whole table** (500-2000 nm)
  in auto mode, so scan-core's validation lets such a scan through; with
  `auto_switch = false` they are the active crystal's range, as before.
- **Settle after a switch:** the light is not usable for
  `filters.switch_settle_s` (default 10 s, `# VERIFY` on the instrument; the
  old MO program waited 10 s). Status `crystal_settled` is False for that long
  (`switch_remaining_s` counts down, `wavelength_settled[i]` is the same flag
  per line). A scan waits for it: the wavelength (and the crystal) settle with
  `adopt_then_flag` -- the read-back register must echo the request AND the
  switch's settle must be over. Without a switch the flag is already True, so a
  set inside one crystal is as fast as before. The settle timeout is
  `switch_settle_s + 30 s` (at least 60 s).
- A **sweep** (fly scan) cannot cross a crystal edge: in auto mode a sweep
  target that only another crystal covers is refused with an error naming the
  crystal (set the start inside it first, then sweep).
- A switch to a crystal in the other SELECT housing needs the RF cable moved
  by hand; without it the set is refused (the crystal and the line stay as
  they were, RF off), loudly rather than clamped.

### Overlap rule (`filters.overlap`, `filters.switch_nm`)

Which crystal auto crystal uses where two crystals overlap. Selectable LIVE:
the filter card (Overlap: *keep active* / *switch at* + the switch
wavelength), Settings > Filters, the describe controls `crystal_overlap` and
`switch_wavelength`, or the verb `set_overlap`. It changes nothing on the
laser by itself; it decides the crystal of the NEXT wavelength set.

| rule | a wavelength two crystals cover goes to |
|---|---|
| `keep` (default) | the **active** crystal, as long as it covers it (fewest switches) |
| `switch_at` | a fixed crossover: below `switch_nm` the lower crystal, **at or above** it the upper one, whichever is active |

`switch_nm` defaults to **828 nm** (the old MO program's crossover between
VIS-nIR and nIR2). With more than two crystals: the crystals covering a
wavelength are ordered by range and the upper one of each overlapping pair
takes over at that pair's crossover -- `switch_nm` if it lies inside their
overlap, otherwise the **middle of the overlap** (nIR2 / IR: 1100-1400 nm ->
1250 nm). A sweep never switches, so it may run past the crossover while the
active crystal covers its target.

### Pinned crystal (`crystal_index`) -- both full ranges

To measure the whole range of **each** crystal, overlap included (e.g. signal
alignment: 500-900 nm on VIS-nIR, then 800-1300 nm on nIR2), choose the crystal
with the int control **`crystal_index`** (0 = VIS-nIR, 1 = nIR2, 2 = IR, in the
order of `filters.names`). Setting it selects that crystal and **pins** it:

- auto crystal is suspended; a wavelength the pinned crystal covers is set on
  it (the overlap included, whatever the overlap rule);
- a wavelength it does **not** cover is **refused** (an error; nothing is
  written). Auto-switching would put the point on another crystal than the one
  the scan filed it under; clamping would record a wrong wavelength. A refusal
  stops the scan instead -- no point can be recorded wrong;
- the wavelength controls in `describe` shrink to the pinned crystal's range
  (`crystal_pinned` is True, the filter card shows PINNED and a *Release* button);
- **release** with the action `release_crystal` (put it in the after_scan
  routine) or by picking a crystal in the Crystal box / the `filter` control,
  which is a plain choice that does not pin. A restart pins nothing.

Its settle is the crystal's: the index echoed by the poll AND the switch's
settle over (`switch_settle_s`). Setting the crystal that is already active
only pins it (no RF blip). In scan-core:

- two scans (or a queue): condition `superk.crystal_index = 0` with
  `wavelength_1` 500..900, then `= 1` with 800..1300;
- ONE file: a **zip** axis `crystal_index` 0,0,...,1,1 with `wavelength_1`
  500..900, 800..1300 (list `crystal_index` FIRST in the zip, so the crystal
  is in place before the wavelength is set);
- an outer `crystal_index` axis x inner wavelength works when the inner range
  lies inside every crystal (e.g. the 800-900 nm overlap on both); a
  rectangular 500-1300 grid would hit a refused point.

## Ports

| service | commands (REP) | status (PUB) |
|---|---|---|
| **superk** | **5611** | **5612** |

## Run it

```powershell
cd modules\source\superk-control
.\dev.ps1 sync --extra gui
.\dev.ps1 run pytest -q
.\dev.ps1 run scripts/run_service.py                 # simulated
.\dev.ps1 run scripts/run_service.py --real --port COM5
.\dev.ps1 run scripts/run_gui.py --connect localhost
.\dev.ps1 run scripts/superk_console.py status
.\dev.ps1 run scripts/smoke_test.py
```

The real backend needs **no pip package**: install the NKT SDK (it sets
`NKTP_SDK_PATH`) or point `hardware.dll_path` at `NKTPDLL.dll`. A
`superk.ini` next to this README is loaded by the service automatically (it is
gitignored: it holds this PC's COM port).

## Verbs

Universal: `status`, `info`, `get_config`, `set_config`, `describe`,
`shutdown{keep_outputs?}`.

| verb | arguments | notes |
|---|---|---|
| `set_emission` | `on`, `owner` (optional) | on is refused unless the interlock reads OK; `owner` = a client id arms the lost-client guard |
| `emission_on` / `emission_off` | -- | the describe actions (on = danger); no owner = no guard |
| `ping` | -- | heartbeat; every message may carry `client` (id) |
| `reset_interlock` | -- | acknowledge a closed interlock; never switches emission on |
| `set_power` | `power_pct` | clamped to `limits.power_max_pct` (default 50 %) |
| `set_rf` | `on` | AOTF RF drive |
| `set_filter` | `filter` | crystal name; RF paused while switching, lines re-clamped; ends a pin |
| `set_crystal_index` | `index` (0..n-1) | select AND pin a crystal (see *Pinned crystal*) |
| `release_crystal` | -- | end the pin; reply `released` |
| `set_overlap` | `overlap` (`keep` / `switch_at`) and/or `switch_nm` | the overlap rule, live |
| `set_wavelength` | `line` (1..8), `wavelength_nm` | auto crystal: may select another crystal (overlap rule); pinned: refused outside the crystal; else clamped |
| `set_amplitude` | `line`, `amplitude_pct` | 0 % = line off |
| `set_line` | `line`, `wavelength_nm`, `amplitude_pct` | both at once |
| `ramp_wavelength` | `line`, `wavelength_nm`, `rate_nm_per_s` | sweep one line (see Sweep); reply `ramp_id` |
| `ramp_stop` | -- | end a sweep where it is (a safety verb: a viewer may send it) |
| `stream_start` / `stream_read` / `stream_stop` | -- | the sweep's record (group `ramp`) |

A reply means **accepted**; the status stream shows the hardware's readback
(`wavelength_nm[i]`, `power_pct`, `emission_on`, ...), which is what a scan waits
for (settle policy `echoes`, with an `index` for the per-line lists; the
wavelengths and the crystal use `adopt_then_flag` with `wavelength_settled` /
`crystal_settled`, see *Auto crystal*).

## In a scan

`superk.wavelength_1` is the natural scan axis (a wavelength sweep; with auto
crystal across crystals, waiting `filters.switch_settle_s` at each switch); `amplitude_n`, `power` and the other lines are controls too.
`crystal_index` chooses (and pins) the crystal as a number -- a condition, a
routine `set`, or an axis; `crystal_overlap` / `switch_wavelength` set the
overlap rule (see *Overlap rule* and *Pinned crystal*).
`emission_on` / `emission_off` can run in a scan routine: their `wait` block
waits until the laser *reports* emission (or its absence).

**Light fault (status `fault`).** When the light was there and goes away
WITHOUT a command -- the laser stopped by itself, e.g. to recalibrate, or the
RF driver dropped out -- `fault` says so, and scan-core PAUSES and measures
the point again once it clears. It stays set for `hardware.light_holdoff_s`
(5 s) after the light returns, so the power has settled. It is not latched: a
laser that comes back by itself resumes the scan by itself; one that switched
itself off for good keeps the scan waiting until someone switches emission on
again. Every drop and return is logged with the status bits. Switching
emission or RF off on purpose (a dark point) is not a fault.

**Switching on is settling, not a fault (status `light_settled`).** After a
switch-on we commanded (emission on, RF off->on, a crystal switch under RF)
the light is not there *yet*: `light_settled` is False until it is there plus
`hardware.light_holdoff_s`, and the `rf` control's settle waits for it, so a
scan routine's "RF on" step simply waits. Only if no light comes within
`hardware.light_start_timeout_s` (60 s) does it become a fault. (The first
version reported the switch-on as a fault, and scan-core, which gives up on a
fault after 1 s, stopped the scan at its "RF on" routine step.)

## Sweep (fly scans over a wavelength)

A fly axis in scan-core can fly any line's wavelength (`superk.wavelength_n`):
the service sweeps it over each row at a set pace, the detectors stream, and
every sample is binned by the wavelength the service **commanded** at that
moment (`describe`: a `ramp` block per line, `kind: software`, readback
`measured: false`).

- **Why a software ramp, binned by command.** The SELECT has no sweep a fly
  scan could follow, so the service walks the line's wavelength register
  (`softramp.py`, the suite's shared copy): one write every
  `hardware.ramp_dt_s` (50 ms), each value computed from the elapsed time so
  a late write does not slow the pace. The AOTF follows its RF frequency
  within microseconds, so the commanded wavelength IS the wavelength, far
  better than a pixel.
- **One sweep at a time, one `ramp_id` counter.** A new sweep (of any line)
  replaces a running one from wherever it got to. Status: `ramping`,
  `ramp_id`, `ramp_line` (1-based), `ramp_target_nm`, `ramp_rate_nm_per_s`.
- **The record** is one stream group `ramp` with all 8 lines per row
  (`wavelength_1` .. `wavelength_8`; the lines not being swept are
  forward-filled), so a fly over any line finds its channel in the same group.
- **Emission is never switched by a sweep** -- nor RF, power or amplitude.
  Switch the light in a scan routine.
- **A set takes over:** `set_wavelength` of the SWEPT line stops the sweep
  first (a set of another line leaves it running); a crystal change, a
  settings change and the shutdown stop it too.
- **Limits:** target clamped to the active crystal (in auto mode a target
  another crystal covers is refused instead, see *Auto crystal*), rate to
  `limits.ramp_rate_min_nm_per_s` .. `ramp_rate_max_nm_per_s` (0.01 .. 100
  nm/s), both warned. `# VERIFY` on the rig how fast a wavelength register can
  be written next to the poll's reads (it bounds `ramp_dt_s` and the top rate).

## Layout

```
src/superk/
  config.py          Startup / Limits / Filters / Hardware / UI + .ini save/load
  model.py           supercontinuum envelope + AOTF passband/efficiency (sim, GUI)
  backends/
    base.py          SupercontinuumBackend Protocol
    sim.py           SimulatedSuperK -- registers, interlock, warm-up, quantisation
    nktp.py          NktpSuperK -- NKTPDLL.dll via ctypes (the ONLY vendor file)
  laser.py           SuperK brain: safety, clamps, crystal selection, poll thread, sweep
  softramp.py        the wavelength sweep (byte-identical copy of suite-common's)
  stream.py          StreamRecorder -- the sweep's record for a fly scan
  net/               protocol, service, client, describe
  apps/              gui (SpectrumIndicator), settings_dialog, theme
scripts/             run_service, run_gui, superk_console (raw pyzmq), smoke_test
tests/               config, brain, describe, network, GUI smoke (offline)
```

## Registers used (real backend, all `# VERIFY`)

Checked against NKT's *SDK Instruction manual* (sections 6.8-6.10) and the
SDK's register files 60/66/67; still unconfirmed on OUR laser, hence `# VERIFY`.

| module | register | meaning |
|---|---|---|
| EXTREME | 0x30 | emission, U8: 0 off / 3 on |
| EXTREME | 0x32 | interlock, U16: write 1 = reset, read LSB = state |
| EXTREME | 0x36 | watchdog, U8 seconds |
| EXTREME | 0x37 | power level, U16 in 0.1 % |
| EXTREME | 0x66 / 0x11 | status bits / inlet temperature (0.1 C) |
| RF driver | 0x30 | RF power on/off |
| RF driver | 0x75 | connected crystal, READ-ONLY (1, 2 = first SELECT; 3, 4 = second) |
| SELECT housing | 0x34 | RF switch: which of its two crystals the RF reaches (RF must be off) |
| RF driver | 0x34 / 0x35 | min / max wavelength of the crystal (pm) |
| RF driver | 0x90-0x97 | wavelength of line 1-8 (pm) |
| RF driver | 0xB0-0xB7 | amplitude of line 1-8 (0.1 %) |

**Choosing a crystal.** The one RF driver cannot be told "drive crystal N":
inside a SELECT housing the crystal is chosen with that housing's RF switch,
and a crystal in the OTHER housing is reached only by moving the RF cable by
hand. `set_filter` switches RF off, uses the RF switch, and checks the
driver's "connected crystal" readback; if the wanted crystal is still not
connected it refuses with "move the RF cable to SuperK SELECT #n" and leaves
the RF off. The crystal table (`filters.crystal`, default `1,2,4`) uses NKT's
numbering: VIS-nIR = 1, nIR2 = 2 (SELECT), IR = 4 (slot 2 of SELECT2).
