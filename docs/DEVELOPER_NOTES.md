# AaltoFlow developer notes

The technical ground rules of the suite: architecture, the wire contract every
module speaks, shared conventions, and the hard-won gotchas. Code comments refer
to these notes by section and gotcha number ("gotcha #25", "section 4"), so the
numbering is kept stable; sections 0, 1, 7, 10, 12 and 13 of the original notes
are not part of the public documentation (each module's own README covers it).

## 2. Environment (Windows, uv, OneDrive)

### Why OneDrive is a problem: `uv` + `.venv` file locking
OneDrive syncs and locks files inside a project's `.venv`. `uv sync` then fails
with `Access is denied (os error 5)` (seen when deleting `cv2.pyd`) or leaves a
corrupted numpy (`InvalidVersion: None`). `clMag-control\.venv` and
`smb-control\.venv` currently sit **inside OneDrive**. T: is not synced by
OneDrive, but `dev.ps1` warns that mapped network drives can cause the same
locking, so venvs should live on local disk either way.

The most frequent form of it (2026-09-25, three projects in one afternoon): a
re-sync after a `pyproject.toml` change fails with `failed to remove directory
...\.venv\Lib\site-packages\<package>-0.1.0.dist-info: Access is denied`.
The folder carries a READ-ONLY attribute (`attrib` shows `R`), which OneDrive
sets. Clearing it is enough -- nothing has to be deleted:
```powershell
Get-ChildItem .venv\Lib\site-packages -Directory -Filter *.dist-info |
    ForEach-Object { attrib -R $_.FullName /S /D }
uv sync --extra gui --extra real
```

### The `UV_PROJECT_ENVIRONMENT` gotcha (it has already bitten us)
At one point a **User-level** `UV_PROJECT_ENVIRONMENT` was pinned to *one*
project's venv (`%LOCALAPPDATA%\uv-venvs\kim-control`), so every other project
(for example scan-core) silently reused and corrupted it.
**Rule: never pin it globally to one path. Each project gets its own env.**
- Check first:
  `[Environment]::GetEnvironmentVariable("UV_PROJECT_ENVIRONMENT","User")`
- Clear a bad global value:
  `[Environment]::SetEnvironmentVariable("UV_PROJECT_ENVIRONMENT",$null,"User")`
- Recommended on OneDrive: **`dev.ps1`** (it exists in `clMag-control\`; copy it
  to any other project). It sets the variable *for that shell only* to
  `%LOCALAPPDATA%\uv-venvs\<project-folder-name>` and forwards everything to
  `uv`: `.\dev.ps1 sync --extra gui`, `.\dev.ps1 run pytest`,
  `.\dev.ps1 run scripts/run_gui.py`. If PowerShell blocks it:
  `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.
- On a non-OneDrive local disk, a normal in-project `.venv` is fine.

### Interaction with mission-control
Mission Control launches **services** with the project's own
`.venv\Scripts\python.exe`, so that Stop kills the real process. If the venv
lives in `%LOCALAPPDATA%` (the dev.ps1 approach), there is no `.venv` folder, so
it falls back to `uv run scripts/run_service.py`. That fallback has a wrapper
process and can orphan the service on Stop (section 8). A `taskkill /T` backstop
exists, but if you standardise on external venvs, **teach mission-control to
look in `%LOCALAPPDATA%\uv-venvs\<project>\Scripts\python.exe` as well**.

### Which projects use `--extra gui`
- `uv sync --extra gui`: clMag, smb, stage, piezo, camera, kim, scan-core.
- plain `uv sync`: zpiezo-control (headless service, no GUI) and mission-control
  (PySide6 is a base dependency).
- Python ≥ 3.11 (scan-core pins `>=3.11`; everything was verified on 3.11).

### Folder layout (since 2026-09-27)
```
<root>/
  modules/<category>/<key>-control/   every instrument module, sorted by what it is
                                      FOR -- the `category` in its module.toml:
                                      motion, imaging, detector, source, field,
                                      environment (e.g. modules/motion/kim-control)
  suite-common/  mission-control/  scan-core/     the suite's own projects
  tools/  installer/  docs/  front-panels/  spikes/
```
Why: 35 modules in the root buried the few folders a newcomer should open
first, and the category is already in each module.toml. Only the FOLDER moved:
module keys, ports, package names and the environments'
`%LOCALAPPDATA%\uv-venvs\<key>-control` names are unchanged. Everything finds
modules through ONE function, `suite_common.modules.manifest_paths` (launcher,
scan-core, tools, installer generator); it still accepts a module dropped
straight into the root (the old layout), with a warning from `check_modules.py`.
A module's README links up to the root with `../../../`. See gotcha #36 for
checkouts and installs made before the move.

---

## 3. Architecture overview

```
suite-common     ── module discovery: <root>/modules/<category>/*/module.toml + suite_local.json (this PC:
                    port overrides, real flags, remote services, module instances -- section 4g)
mission-control  ── discovers modules, spawns run_service.py / run_gui.py (never imports them)
scan-core suite  ── follows the launcher: connects to the discovered modules that are running

CLIENTS                              WIRE                      SERVICES (one process per instrument)
  GUIs (--connect HOST)     ── REQ/REP JSON commands ──►   clMag    Kepco magnet + Hall + AUX DAQ   5555/5556
  consoles (raw pyzmq)      ◄── PUB/SUB status+event ──    smb     R&S SMB100A RF generator        5557/5558
  scan-core (coordinator:                                  stage   Thorlabs BSC203 3-axis stepper  5559/5560
    registry of Settable/                                  piezo   Jena d-Drive + PXY-200 XY       5561/5562
    Gettable wrapping clients)                             camera  IDS uEye+ vision brain          5563/5564
                                                           zpiezo  Thorlabs KCube Z focus          5565/5566
                                                           kim     KIM101 + 3x PIA25 inertia       5567/5568
                                                           hf2     Zurich HF2LI lock-in (detector) 5569/5570
                                                           pm16    Thorlabs PM16 power meter       5571/5572
                                                           vna     PNA-X/C1209/LibreVNA/PNB-60/sim 5573/5574
                                                           mag2d   2-axis vector magnet on NI DAQ  5575/5576
                                                           mag2dcal the same magnet, calibrated seek 5577/5578
                                                           ppms    QD DynaCool: field, T, chamber  5579/5580

ONE of mag2d / mag2dcal runs at a time (same coils): they speak the SAME verbs
and status keys, so everything else is unchanged apart from the id prefix.
In real mode the second one is refused because its DAQ card's address is
already claimed (the address lock, gotcha #37); in simulation both may run.

vna is a SUBSCRIBER of a magnet's status stream (mag2d by default, mag2dcal, clMag or
the DynaCool's ppms): it
files the field + angle with every trace, and its simulated film sits in that
field. It never commands the magnet.

AI SIDE DOOR (section 4n):
  Claude Desktop / Code ── MCP over stdio ──► run_mcp.py (scan_core/mcp_server.py)
                                                 │ ZeroMQ, an ordinary client
                                                 ▼
                                              scan server 5551/5552 ──► the services above
  The MCP server opens no port and never talks to an instrument: every scan it
  asks for passes the scan server's limits, control lock and keys. Mission
  Control > AI access sets the level (off/read/propose/run), re-read at every
  tool call, so "off" closes the door without restarting Claude.

camera is itself a CLIENT of piezo (XY) and zpiezo (Z) -- or, on the LAB RIG
(hardware.motion="kim", the default since 2026-09-13), of kim for XY AND Z
(ch1/ch2/ch3). See the camera-control README. mission-control's start order
still assumes piezo/zpiezo.
```

- **One service = one instrument = the single source of truth.** GUIs, consoles,
  camera-control and scan-core are all *clients*. A GUI started **without**
  `--connect` runs its **own private local simulation**. This has confused users
  once ("my remote change doesn't show up"): to see the shared state, start the
  service and launch the GUI with `--connect localhost`.
- The code is the same whether the client runs in the same PC or across the lab
  Ethernet. Only the host changes.
- **camera-control owns no motion hardware.** It drives XY through
  piezo-control and Z through zpiezo-control over ZeroMQ.
- **scan-core is THE coordinator** (homegrown, chosen over QCoDeS; see 7.8/7.10).

---

## 4. The suite-wide wire contract (fixed; don't break it)

- **ZeroMQ**, services bind `tcp://0.0.0.0`.
- **Commands:** REQ/REP, JSON. Every reply is `{"ok": true, ...}` or
  `{"ok": false, "error": "..."}`.
- **`skip_point` (2026-12-02, Lukas on the MO PC):** a refusal may add
  `"skip_point": true` = "this setpoint cannot be produced at all; nothing was
  written". scan-core then leaves THAT point out, like a `skip_if`: not
  measured (NaN), listed in `skipped_points` / `skipped_count`, a warning in the
  scan log, and the scan goes on (instrument.py marks the InstrumentError,
  engine.py skips). Only for a value that is physically impossible (superk: a
  wavelength in the gap between two crystals), NEVER for a hardware problem:
  that stays `hw_error` / `fault`, so a scan pauses on it. A refusal without
  the field ends the scan as before.
- **Fire-and-forget (by design):** a command reply `{"ok": true}` means
  *queued/accepted*, **not done**. Callers poll `status` for the effect (for
  example clMag `field_stable`, or a stage's `moving` going false).
- **Telemetry:** PUB/SUB, multipart `[topic, json]`. Topics `b"status"`
  (5–10 Hz) and `b"event"` (`{"level", "msg"}`).
- **Universal verbs** that every module has: `status`, `info`, `get_config`,
  `set_config`, **`describe`**, **`shutdown`** (2026-09-15: stop cleanly and exit,
  see gotcha #25), plus one verb per setter. `shutdown{keep_outputs: true}`
  (2026-10-06, Lukas) is a RESTART: close cleanly but leave what the instrument
  outputs as it is (RF, field, waveform, laser emission, a park) -- the next start
  ADOPTS it. A plain shutdown still makes sources safe. A motion module still
  STOPS a running move (an unsupervised move must not outlive its service), but
  moves nothing back. Reply `kept_outputs: true|false`. EXCEPTIONS (Lukas,
  2026-10-11): the magnets (clMag, mag2d, mag2dcal, kepco) ramp to zero, the
  chopper stops its wheel and the cs260 closes its shutter even on a restart --
  the service replies `kept_outputs: false` plus a `note`. Mission Control's card
  button **Restart** sends it; a service that predates it ignores the argument
  and switches off (the safe side).
- **`describe` (added 2026-09-10) is how a client builds a UI for a module it has
  never heard of.** It returns a manifest of controls / indicators / actions with
  LIVE limits, units, types, the verb that sets each one, the status path that
  reads it back, and its settle policy. Full spec: `INSTRUMENT_MODULE_GUIDE.md`
  section 6b. Two consumers, two projections of one source: the reconfigurable
  control screen reads the manifest DIRECTLY (it needs buttons, their args, their
  danger flags, group/order hints), while scan-core projects it into
  Settables/Gettables via `scan_core/manifest.py`. Limits are DYNAMIC (clMag's
  field range is the calibration; piezo travel depends on CL/OL; kim's leash
  replaces the clamp), so every status frame carries `describe_rev` and a client
  re-fetches only when that integer moves. **Every descriptor carries a `help`
  text (required since 2026-11-11)**: what it physically is, its unit, and for a
  detector fresh-per-point or live status value; scan-core keeps it on the
  Parameter and the suite shows it in its tooltips; `check_modules.py --live`
  fails a parameter without one (guide 6b, "Describe every variable").
  **Implemented in ALL SEVEN
  modules (2026-09-10).** 109 parameters across the suite: clMag 20 · smb 6 ·
  stage 18 · piezo 14 · camera 25 · zpiezo 3 · kim 23. hf2 (2026-09-14) adds 38
  and is the first manifest whose SHAPE changes with a mode (freq is a control on
  internal reference, an indicator on external) and whose detectors use an
  `acquire` block keyed on the trigger reply (section 7.11).
- **Streams (optional, 2026-09-27) -- for FLY SCANS.** A parameter whose
  descriptor carries `"stream": {"group", "channel"}` can be recorded
  continuously: verbs `stream_start` / `stream_read` / `stream_stop`, replies
  `{"stream": {"t", "values", "delay_s", "overflow", "now"}}` with `time.time()`
  stamps and each channel's lag (a lock-in: order x tau). scan-core's `fly` axis
  moves a stage without stopping and bins the streamed detectors by the streamed
  position. hf2 (all scan detectors), pm16 (power), kim (position_x/y/z) and
  camera (laser_x/y: the laser on the sample, from the tracked template) stream
  so far. A fly axis with `move: <stage>` flies in ANOTHER parameter's
  coordinates (camera.laser_x): the grid, row placement and binning are the
  camera's, the stage only moves; rows end when the camera sees the far edge. Values travel in WIRE units; the descriptor's `scale` applies.
  Optional extra keys (2026-10-09, the vna): a channel's value per sample may
  be a whole 1-D TRACE (an array detector with `dims`), complex values travel
  as `{"re", "im"}`, `t_ch` {channel: [...]} gives a channel its own time
  stamps (the VNA's single frequency points, each measured at its own moment),
  `errors` {channel: why} names a channel that cannot be streamed now (a scan
  recording it stops with that reason), `settings` must stay identical for a
  whole scan (scan-core pins it across rows), `t_start` / `t_end` say how long
  a sample took (scan-core waits that long at a row's end). Traces are binned
  as the element-wise coherent mean; `<det>_n` counts traces per pixel.
  Two more optional keys (2026-10-11, the scope, which streams one sample per
  triggered RECORD): the descriptor's stream block may carry `rate_hz` -- the
  samples per second the module expects to deliver at its current settings
  (live; part of the manifest, so a change moves `describe_rev`) -- and a
  chunk may carry `missed`, samples the INSTRUMENT made that the module never
  read (the scope keeps only its latest record). scan-core never blocks on
  either: from `rate_hz` it estimates the samples per pixel before a fly scan
  and WARNS below one (Scan Builder summary + the run log, with the speed that
  would give >= 1 / >= 3), and while flying it warns at the first row with
  EMPTY pixels and sums them up at the end ("37 empty pixel(s) in 12 of 40
  rows"); `missed` is warned the same way (flyscan.sampling_estimate /
  fly_warnings / _count_empty). Declared so far: scope, hf2 (poll_hz), pm16
  (~17/s) and the simulator's streams.
  Spec: `INSTRUMENT_MODULE_GUIDE.md`, "Streams"; `check_modules.py --live`
  checks the verbs wherever a stream is declared.
- **Binary reply parts (optional, 2026-10-10) -- large arrays.** A request
  may say `"binary": true`; a verb that serves a large array (the camera's
  `get_image`) then answers with a MULTIPART reply: part 0 the usual JSON dict
  with `"binary": [{"key", "dtype", "shape"}]` (numpy dtype strings with byte
  order, e.g. `"<u2"`), parts 1.. the raw bytes, C order, one per entry, in
  order. Without the flag the same verb answers in one JSON part, the array
  as `{"dtype", "shape", "b64"}`, so a `recv_json()` client never meets a
  multipart reply. Additive: nothing that exists changes; errors stay one
  part; CurveZMQ encrypts every part. scan-core's `Instrument.command`
  receives with `recv_multipart` and `instrument.decode_reply` puts each
  array at `reply[key]` (refusing a header that does not match the parts);
  a descriptor's `read: {..., "binary": true}` makes the scan ask for it.
  Spec: `INSTRUMENT_MODULE_GUIDE.md` 6b, "Binary replies"; checked by
  `check_modules.py --live`. First user: the camera image detector
  (camera README, "Images for scans").
- **Ramps (optional, 2026-10-09) -- fly scans over ANY knob.** A control the
  module can sweep at a set pace carries a `ramp` block: `kind`
  (software|hardware), `start` {verb, args {to, rate}} (scan units x `scale`
  on the wire), `stop` {verb} (ends it where it is; a safety verb), `rate`
  {unit, min, max, default}, `readback` {stream | read_path, measured} and
  `done` {key "ramping", id_key "ramp_id"}: the start reply's `ramp_id`, and
  the status shows that number taken up and `ramping` false when the sweep is
  over (numbered: gotcha #17). scan-core's fly axis on such a knob asks the
  module to sweep each row and bins by the readback -- by MEASUREMENT when
  `measured` is true, by the COMMANDED value + time stamp when not; the data
  file's fly coordinate says which (`fly_binned_by`). A set of the knob takes
  over (stops the sweep). Software ramps use `suite_common/softramp.py`,
  copied byte for byte into the module (check_modules compares it). Pilots:
  clMag field (closed loop, measured), dssg frequency (software, command),
  ppms field (MultiVu sweeps, measured); since 2026-10-10 tc200 temperature,
  ppms temperature, superk wavelength and elliptec angle. Two ramps in ONE
  module (ppms field + temperature) each get their own `done` keys
  (`ramping`/`ramp_id`, `temp_ramping`/`temp_ramp_id`) and stop verb, so one
  sweep's end never passes for the other's -- and their readbacks share ONE
  stream group (`cryostat`), so a fly that records both starts and drains the
  stream verbs once per row. Spec: `INSTRUMENT_MODULE_GUIDE.md`, "Ramps";
  `check_modules.py --live` runs a short sweep for every declared ramp.
  Candidates for later: `docs/ROADMAP.md`.
- **Can the readings be trusted? `hw_error` and `fault` (2026-09-28).** Two
  optional status keys, both strings, both `""` when all is well (a missing key
  also means "fine", so older modules need no change):
  - `hw_error`: the LAST HARDWARE READ FAILED; the values in this frame are not
    the instrument's. Set it when a read raises, clear it on the next good one.
  - `fault`: the module says a measurement NOW would give wrong data and a
    person may be needed (the camera lost its pattern; mag2d lost its water). A
    module may LATCH it until someone clears it; such a module offers an action
    **`clear_fault`** in `describe` (it may refuse while the cause is still
    there).
  scan-core (Lukas's decisions A and B): a settle wait never accepts a frame
  that carries either (it raises after ~1 s instead of timing out on it); the
  engine checks every instrument a scan uses before the detectors of a point are
  read and again after, and on a fault it PAUSES (the measurement suite shows
  the faults and a "Clear fault on <module>" button, resumes by itself when they
  are gone and measures the point again) or, headless, stops with `ScanFault`
  keeping the points so far. A service whose status has not arrived for 2 s and
  that does not answer `status` either is a fault too -- its last frame is
  never served forever.
- **Window (optional, 2026-09-28; any physics since 2026-10-12) -- for SLOW swept detectors.** An
  array detector whose descriptor carries `"window": {"arg": "window", "unit":
  "bin", "min_bins": n}` accepts `window: [i0, i1]` (inclusive BIN indices of its
  full grid) on its acquire trigger, sweeps only those bins and returns the trace
  FULL LENGTH with `null` outside. A recipe's `window` block (scan-core
  `window.py`) then sweeps only +- margin around the peak a PREDICTOR
  (`predictors.py`, section 4j: Kittel/FMR from `resonance.py`, linear, a typed
  formula, or a lab's own) expects from the inputs at each point, corrects the
  predictor's tracked parameter (FMR: mu0 Meff) from every clean measured
  line, widens and re-measures a point whose line is not in its window, sweeps
  the full band at the first point and every `full_every`-th, and fills the rest
  from that baseline -- with a `<det>_measured` mask in the file. Stepped scans
  only. Spec: `INSTRUMENT_MODULE_GUIDE.md`, "Window".
- **The echo is the request (2026-12-03).** What an `echoes` /
  `adopt_then_flag` settle compares is the value the module was ASKED for,
  never the instrument's rounded read-back, and never a value the brain
  clamped inside describe's min/max. Where it can differ, declare `tol` /
  `resolution`; where the brain would clamp, publish the live limit or
  refuse. The simulator rounds like the hardware. `check_modules --live`
  probes it, and scan-core stops an echo that holds one wrong value for
  60 s. Why: gotcha #52; how: guide section 6b, "The echo is the REQUEST".
- **Target echo (motion settle, 2026-09-28).** A module whose move ends with a
  `moving` flag also publishes the TARGET it is moving to (kim/stage/piezo:
  `target_um`, per axis) and declares
  `{"policy": "adopt_then_flag", "setpoint_key": "target_um", "flag_key":
  "moving", "invert": true, "index": i}` -- `index` applies to BOTH keys; add
  `"tol"` when the echoed target may differ from the request (a stepper rounds
  um to whole steps; a clamped move echoes the clamp). A newer set of the same
  knob ends an older set's wait at once in scan-core (a "stop here" must not
  leave the move's wait waiting for an echo that will never come). Why, and the
  ordering rule the module must follow: gotcha #40.
- **Control: one controller, many viewers (2026-09-29; kim + camera first,
  every module since 2026-09-30 -- the per-module safety verbs are listed in
  the README, "What counts as safety, per module").** Many clients can connect to one service: GUIs
  on several PCs, scan-core, the camera driving kim, scripts, consoles. Lukas,
  for a lab where several people train on one instrument: the FIRST GUI gets
  control, every later GUI opens as a VIEWER (live readouts, nothing can be
  changed), and control changes hands only deliberately. The rules
  (`suite-common/src/suite_common/control.py`, copied byte-identical into
  every module as `src/<pkg>/control.py`, like hwlock):
  - Every request may carry `"client": {"id", "kind", "name", "host"}`;
    `kind` is `gui`, `script` or `machine`. Clients send `heartbeat` every
    2 s; a holder silent for 10 s loses control (a crashed GUI never locks an
    instrument for good).
  - The SERVICE enforces it: `ControlLease.handle(req)` runs first in
    `_dispatch` and refuses a command that changes something unless it comes
    from the holder -- `{"ok": false, "refused": "control", "error":
    "read-only: <who> has control ... take control first"}` (the client raises
    `ControlRefused`). Always allowed: read verbs (`status`, `info`,
    `describe`, `get_config`, anything `get_*` / `read_*` / `list_*`, plus
    extra read verbs the module names, e.g. `stream_read`), the module's
    SAFETY verbs (kim `stop`, camera `kill_af` -- a viewer who sees a stage
    run away must be able to stop it), `shutdown` (the launcher's clean stop,
    gotcha #25), and the control verbs.
  - `kind: machine` bypasses the lock: the camera moving kim during an
    autofocus, scan-core during a scan (Lukas's choice: opening a kim GUI
    must not break a running autofocus). SELF-declared -- the lock guards
    against mistakes between people who follow the rules; it is not security
    (whoever reaches the port can send anything; the firewall is the
    security).
  - Nobody holds control -> everything is allowed, with or without an id,
    exactly as before (a headless setup is unchanged).
  - **Control belongs to a PC, not to one window** (Lukas: "if it is the same
    machine you can leave kim unlocked"; the trainee sits at a DIFFERENT PC).
    Every client whose `host` ("user@PC") names the holder's PC may change
    things, keeps the lease alive and may release it; a GUI on another PC is a
    viewer. `same_pc()` compares the PC part only (any user).
  - **"also driving"**: a machine client that changed something in the last
    10 s is marked `driving` in the status's client list, and every control
    bar (and the suite's Control tab) says "also driving: scan-core" -- a stage
    moving under a person's GUI is never a mystery. Status `control.always`
    lists the verbs a viewer may still send.
  - **One scan at a time per instrument** (Lukas: "no more than one scanning
    core running the same instruments"). scan-core's identity carries
    `role: "scan"`; `engine.run` claims every instrument the scan uses
    (`registry.scan_claim` -> `Lab.claim_scan` -> verb `claim_scan{label}`)
    BEFORE anything moves and releases them at the end (also after an abort
    or an error). While a scan holds the claim, the service refuses another
    scan engine's claim and its changes (`refused: "scan"`, "busy: scan
    '<label>' from <who> ... since hh:mm") -- a second suite on the same PC as
    much as one on another PC; that scan fails with `ScanBusy` before it has
    sent anything. Heartbeats keep the claim alive through long settles; a
    crashed scan frees it after 10 s. The camera's autofocus (machine, no scan
    role), people and safety verbs are not affected. A service without
    control cannot be claimed: the scan runs and logs that it is unprotected
    -- another reason to roll control out to every module. Bars and the
    Control tab say "scan '<label>' running (<PC>)".
  - **A scan needs control** (Lukas, 2026-09-30: "I don't know why you would
    not want this"). The claim is refused while ANOTHER PC holds control of
    the instrument (`ScanBusy` naming the holder, nothing sent); allowed when
    the scan's own PC holds it (the person keeps it afterwards); when nobody
    holds it, the scan's PC takes control for the length of the scan (a GUI
    elsewhere is a viewer meanwhile) and it is freed again at the end.
  - **...on behalf of the submitter** (Lukas, 2026-12-06: tweak instruments
    from the office, run the lab's scan server from there). `claim_scan`
    takes an optional `on_behalf_of: {"name", "host"}`; the claim also passes
    when the holder is on THAT PC. The scan server stores the submitter's
    identity on each queue entry (`_Entry.by`, from submit and queue_add) and
    sets `Lab.claim_for` around the scan; `Instrument.claim_scan` sends it.
    Honoured only from a `machine` client with the `scan` role: such a client
    passes the control lock anyway, so nothing new is allowed -- and with
    encryption on, the guard has checked the submitter's host against its
    key, and only a keyring "machine" PC can be that client. An older
    service ignores the field (the old refusal stands).
  - **The measurement suite's Control tab is a PERSON**: its clicks go as a
    "gui" client (`Instrument.gui_command`, one identity per module
    connection, heartbeats from `start_gui_heartbeat`), while the scan engine
    stays "machine". One strip of small chips at the top, one per connected
    module (green ● you / amber ◆ another PC / grey ○ nobody or no control
    yet; "▶" while a scan runs; the tooltip says who and since when; a click
    opens Take control / Release, asking before taking over another PC's
    control) and a padlock on each module in the AVAILABLE tree; it greys the
    knobs and the actions not in `control.always` while another PC holds
    control. It does NOT take control by itself when it connects: with
    nobody holding control everything passes as before.
  - Verbs `take_control{force}` (without force only when free; with force it
    takes over and the old holder becomes a viewer and is told who took it),
    `release_control`, `heartbeat`, `clients`. Status carries `control:
    {"holder", "clients", "lease_s"}`.
  - A SCRIPT is a client like a GUI (Lukas's option C): while a GUI holds
    control it can read and stop, and must `take_control(force=True)` to
    change anything -- visible to the GUI it took it from. The consoles have
    `take` / `take!` / `release` / `clients`.
  - **scan-core's scripting API (`scan_core/api.py`, 2026-10-04; guide
    docs/SCRIPTING.md) is NOT such a script: it is treated like a SCAN.**
    It keeps the scan engine's identity (machine, role scan) and claims
    (`claim_scan`) every instrument before its first changing command
    (set, run, scan, get of an acquiring detector), so it is refused while
    another PC holds control or another scan holds the claim
    (`ControlRefused`) -- a bare machine identity would bypass the lock.
    The claims last until the script's `with` block ends: `Lab` replaces
    `registry.scan_claim`, so `engine.run` claims through the script and
    does not release between two scans. Values outside the limits are
    refused, not clamped. Ctrl+C in `scan()` = Abort (a SIGINT handler
    sets should_abort + Lab.set_abort; data saved, then KeyboardInterrupt).
    The file naming moved to `scan_core/autosave.py` (shared with
    apps/scan_builder.py).
  - GUI side: `apps/control_bar.py` (master in suite-common, copied like
    control.py) -- a bar under the title ("You have control" + who else is
    connected / "VIEWER -- <who> has control since hh:mm" + Take control, which
    asks before taking it over) and an application event filter that swallows
    input to the window's inputs while viewing. Safety buttons are marked with
    `mark_always(widget)`; dialogs (Settings) are not guarded -- a viewer may
    look, the service refuses the OK. `tools/check_modules.py` checks the
    copies wherever a module has them.
- **Follow: a setting that follows another module (2026-10-07, hf2 first).**
  `suite-common/src/suite_common/follow.py` is the master, copied
  byte-identical as `src/<pkg>/follow.py` where a module uses it (check_modules
  compares it where present). A `Follower(source "<module>.<status key>",
  formula in x, apply_fn)` subscribes to the source's status (raw pyzmq,
  secure_client, endpoint from AALTOFLOW_ENDPOINTS or "host:cmd:pub"),
  applies formula(x) only when x CHANGES, and `sync()` asks the source by REQ
  -- a detector calls it before its settle clock starts, because scan-core
  only waited for the SOURCE to echo, not for our subscription to hear it.
  The formula is parsed with `ast` and whitelisted (no eval). Rules: following
  is off after a start (adopt on start); while on, the followed setting is an
  indicator and hand sets are refused; out-of-range results are refused, not
  clamped.
- **Encryption: CurveZMQ (2026-09-30 in kim + camera; every module since
  2026-10-04).** Why: the
  control lock trusts what a client says about itself (`kind`, `host`), and
  anybody on the network can read, command or impersonate a service. How to
  use it: README, "Encryption and keys". How it is built:
  - `suite-common/src/suite_common/secure.py` is the master, copied
    byte-identical into a module as `src/<pkg>/secure.py`, like control.py
    (check_modules compares it). It imports only the standard library at the
    top; zmq only where a socket or a key is made.
  - Per PC, `security_dir()` (%LOCALAPPDATA%\AaltoFlow\security, moved by
    AALTOFLOW_SECURITY_DIR): `security.json` {"keyring": folder},
    `this_pc.key` / `this_pc.key_secret` (the zmq certificate text format,
    metadata `pc`, `host`, `machine`, `addresses`). Per lab, the keyring
    folder: one `<pc>.key` per trusted PC and `policy.json` {"mode": off |
    warn | enforce, "modules": [...] or ["*"]}. A PC with no keyring set up
    is "off". **A PC WITH a keyring fails closed (2026-11-26):** when the
    keyring folder cannot be read (the network drive not mapped yet at boot,
    a blip, a broken policy.json) it uses its last copy
    (`security_dir()/policy_cache.json`, `keyring_cache/*.key`, refreshed on
    every successful read; a retired key leaves the copy too), and with no
    copy `FALLBACK_POLICY` = enforce everything, trusting only its own key.
    Before, an unreadable keyring meant "off" and the service started plain.
    A readable keyring with no policy.json is still "off" (the lab chose it).
  - Service: `self._guard = secure.secure_server(ctx, [rep, pub], "<key>",
    on_event=...)` between creating the sockets and binding them (it sets
    `curve_server`, a ZAP domain of its own, and starts one
    `secure.ZapHandler` per context -- our own key checker, a plain thread,
    NOT pyzmq's ThreadAuthenticator: see gotcha #43); the commander receives with
    `sock.recv(copy=False)` and, before `_dispatch`, `refused =
    self._guard.check(req, secure.user_id(frame))` -- the ZAP handler sets
    each message's User-Id to the sender's public key. `release_server` in
    `stop()` and on every failed start.
  - Client: `secure.secure_client(sock, host, "<key>")` before EVERY
    `connect` (REQ and SUB, and the rebuilt socket after a timeout). It is a
    no-op unless the policy lists the module, so a client can call it for a
    module that has no secure.py yet (the camera's piezo/zpiezo links do).
    The server key: this PC's own for localhost / its own name, else the
    keyring entry whose `pc`, `host` or `addresses` match the host.
    Since 2026-12-12 it ALSO sends the socket through SSH when this PC
    reaches that host so (section 4o) -- one more reason no client may skip it.
  - The guard: a key must be in the keyring (or be the service PC's own);
    the PC part of `client.host` must be one of that entry's names; `kind:
    machine` needs `machine = yes` (the service's own PC: yes unless the
    keyring says no). `warn` logs each problem once and lets it through.
    Refusal: `{"ok": false, "refused": "security", "error": "refused
    (security): ..."}`. The keyring is re-read at most every 2 s.
  - **The instrument's own PC (2026-11-26).** `Guard.check` stamps every
    request `req["_origin"] = "own" | "other"` from the KEY that sent it
    (a client's own `_origin` is overwritten). control.py then accepts two
    things only from the own PC, whoever holds control:
    a FILE PATH argument (`path`, `folder`, `file`, `filename`, `dir`,
    `directory`; empty = the service's default, fine) -- checked in
    `ControlLease.handle` for every verb, except the verbs a service lists in
    `ControlLease(path_ok=...)` because it confines the path itself (the scan
    server's `get_file`); and a CHANGE to the safety part of the config --
    groups `limits*`, `hardware`, `interlock`, `safety` and any key ending
    `_path` / `_file` / `_dir` / `_folder` -- checked by
    `config_refusal(req, config_to_dict(cfg))` at the top of every service's
    `set_config` (sending the SAME values is fine, so a remote Settings dialog
    still works). Refusal: `{"ok": false, "refused": "own_pc", ...}`. Why: a
    path from another PC could overwrite any file the service can write (its
    .ini, a startup script); a remote set_config could widen the envelope
    every setter clamps to. A service that is not encrypted cannot tell who
    sent anything and behaves as before. A NEW module: call config_refusal in
    its set_config (the template modules do).
    Also own-PC only (same day): an ADDRESS argument (`host`, `endpoint`,
    any `*_host` -- kim's camera_host, hf2's follow endpoint: from another PC
    they would point the instrument at a fake camera / source), and
    `shutdown{keep_outputs}` (it would stop the program supervising a magnet's
    current or a laser while the output stays on). A plain `shutdown` from
    another PC needs control (`shutdown_refusal`); from the own PC (the
    launcher) it is always allowed, as gotcha #25 needs.
  - **No fallback to plain under "enforce" (2026-11-26).** `no_answer` /
    `secure_client` still switch plain -> encrypted (a service started before
    the policy went off), but never encrypted -> plain while the policy says
    enforce: one delayed reply would otherwise make a client send its commands
    in clear and believe an impostor. A service still plain from before
    "enforce" must be restarted (keys.py policy lists them).
  - **Message size (2026-11-26).** `secure_server` (called by every service,
    secured or not) sets `maxmsgsize` = `MAX_MSG_BYTES` (64 MB) on the REP
    socket: one huge message could otherwise exhaust memory and kill a service
    whose instrument is energised -- before any key is checked.
  - Generic clients: scan-core's `Instrument` and mission-control's
    `fetch_describe` / `request_shutdown` use `suite_common.secure` with the
    instance name ("kim", "kim_pc-a", "kim@pc-a:5567" all count as kim).
    "Add a service on another PC" does not know the module yet: plain first,
    then each secured module's way.
  - Consoles load `../src/<pkg>/secure.py` by file path (so they still import
    no package), registering it in `sys.modules` first (its dataclasses need
    that).
  - Tests: every conftest of a project that uses secure.py points
    AALTOFLOW_SECURITY_DIR at an empty temp folder, so the security setup of
    the PC running the tests never changes them; `check_modules --live` runs
    its services and probes the same way (it tests the contract, not the
    keys). kim-control/tests/test_secure.py builds a three-PC lab in a temp
    folder (the other PCs reach "pc-a" as 127.0.0.2).
  - Managing keys: `suite-common/src/suite_common/keyadmin.py` is the ONE
    implementation (2026-10-04) -- status + plain-language advice, use /
    init keyring, make / export this PC's key, add a PC from its PUBLIC key
    file (written fresh from this PC, gotcha #44; a file with a secret key
    is refused), machine flag, retire / restore, policy and
    `stale_services(new_policy)`. Two thin front ends: Mission Control's
    Security... window (`mission-control/security_window.py`, no logic of
    its own: it shows keyadmin's results and its `AdminError` messages) and
    `tools/keys.py`. Change behaviour in keyadmin, never in a front end.
    No Qt, no zmq at import (only `make_key` makes a key pair).
  - Retiring a PC moves its file to `<keyring>/retired/<pc>-<date>.key`
    (`Keyring` reads only `*.key` at the top, so a retired key is not
    trusted; `restore` moves it back). CurveZMQ checks a key only at the
    handshake, so `Guard.check` looks the sender's key up again for EVERY
    message: a key that left the keyring is refused in enforce (`"this PC's
    key is not in the keyring (retired?)"`) and logged once in warn. PUB/SUB
    telemetry has no per-message check: a retired PC's open SUB keeps
    receiving status until it reconnects (it can no longer command).
  - Known limits: a plain client to a secured module just
    times out (CurveZMQ servers do not answer NULL clients); the keys sit in
    the user's profile, so a second Windows account on the same PC needs its
    own key (`new --pc <pc>-<user>`, with `--address`); the keyring's write
    protection is the whole trust anchor; `scripts/kim_xy_calibration.py`
    (camera) talks plain.
- **Finding instruments (2026-10-01).** Mission Control's *Instruments…*
  lists what this PC can reach; the logic is
  `suite-common/src/suite_common/instruments.py` (no Qt, tested with a fake
  pyvisa / pyserial), the window is `InstrumentsDialog` in mission_control.py.
  Rules, and why:
  - VISA resources ending in `::INSTR` / `::SOCKET` on GPIB, USB or TCPIP are
    asked `*IDN?` (1.5 s timeout: an empty GPIB address costs that much, so
    the scan runs in a thread). Interfaces (`::INTFC`, e.g. the Prologix
    adapter pyvisa-py lists on every serial port) are not listed at all.
  - A serial port is NEVER written to by the scan -- not even through VISA's
    `ASRLn::INSTR` -- only described from pyserial (USB description,
    manufacturer, VID:PID, serial number). `ask_serial` sends `*IDN?` to one
    port, on a click, at the baud rate the person picked.
  - An address in `hwlock.held()` is never opened; the row names the holder.
    VISA's `ASRL5::INSTR` and pyserial's `COM5` are merged into one row
    (hwlock's normalisation; `ASRL/dev/ttyUSB0::INSTR` = `/dev/ttyUSB0`).
  - "Use for module…": a module declares `[hardware] address_arg` / `bus`
    in its module.toml (guide section 11); `instruments.address_for` turns
    a found address into that module's form, `modules.set_address` stores it
    in suite_local.json, `service_args` passes it after `--real` (only then:
    the simulator opens nothing). check_modules checks that the flag exists.
  - The extra `instruments` of mission-control: pyvisa, pyvisa-py (when no
    NI / Keysight VISA is installed), pyserial, psutil + zeroconf (pyvisa-py
    searches the LAN on every network card and finds HiSLIP instruments).
  - **Vendor probes (2026-10-03).** Instruments that are not VISA / COM come
    from two list-only sources, run in a second thread next to the VISA scan:
    (1) `suite_common/usb_devices.py` -- the OS's USB list (Windows: ONE
    PowerShell `Get-CimInstance Win32_PnPEntity` call for `USB\VID_*` and
    `FTDIBUS\*`; Linux: /sys/bus/usb/devices), stdlib only, never raises.
    `KNOWN_USB` names a device and its module; generic FTDI ids (0403:6001,
    0403:6015) are named "could be ..." with NO module, because every
    USB-serial cable looks the same. A composite device's interfaces and the
    FTDIBUS twin of an FTDI device fold into one row; unknown devices are
    hidden unless "show every USB device". (2) module probes: `[hardware]
    probe` in module.toml, run with the module's venv python
    (`instruments.module_python`: `.venv`, then `%LOCALAPPDATA%\uv-venvs`),
    20 s timeout, all in parallel; the contract is in guide section 11.
    `instruments.merge` folds a probe row, a USB-list row and a VISA/COM row
    of one device together (same hwlock key, or the USB serial found in the
    other row's address/lock/details); "Found by" says who saw it.
    Bus `device` (a module takes an id verbatim): a probe's row is offered
    only to the module whose probe found it, a USB-list row only to the
    module KNOWN_USB names (its serial; a `visa` module gets
    `USB0::0x<vid>::0x<pid>::<serial>::INSTR`). Lab finding: a device a
    service has OPEN can be missing from its vendor's list (pylablib's
    Kinesis list was empty while kim held the KIM101) -- the USB list still
    shows it, hwlock marks it held, and each probe reports its own module's
    held addresses, so the row reads "held by the running kim service", not
    "nothing found". Found on the lab PC the same day: (a) Kinesis' FTDI
    scan lists the Signal Hound TG44A too ("SignalHoundTG") -- a probe marks
    such entries `"other": true`, which never suggest its module; (b) TLPMX
    lists a held meter as `USB0::0x1313::0x807B::::INSTR`, serial "n/a" --
    folded into the held row; (c) FTDI's channel letter: pyserial / FTDIBUS
    say `<serial>A`, the `USB\` entry `<serial>` -- the merge compares both
    spellings; (d) a row a running service HOLDS suggests that service's
    module (the best evidence there is, also for an ambiguous FTDI cable).

- **Port scheme:** instrument *n* (0-based) → `cmd = 5555 + 2n`, `pub = cmd + 1`.
  Since 2026-09-15 the ports are DECLARED in each module's `module.toml` (the
  table below mirrors them); every `run_service.py` accepts
  `--cmd-port/--pub-port/--real`, every `run_gui.py`
  `--connect/--cmd-port/--pub-port`.
  **Since 2026-12-08 these are DEFAULTS, not addresses (gotcha #53).** Each PC
  hands out ports from its own range (`suite_local.json`
  `settings.port_range`, default 5550-5600) the first time the launcher starts
  a module (`suite_common.claim_ports`), and keeps them. A default inside the
  range is kept when it is free; the scan server always keeps 5551/5552. Other
  PCs learn where an instrument listens from the scan server's status (its
  `instruments` table), not from the table below.

  | n | project | package | cmd | pub | family |
  |---|---------|---------|-----|-----|--------|
  | 0 | clMag-control   | `clMag`   | 5555 | 5556 | closed-loop (Controller) |
  | 1 | smb-control    | `smb`    | 5557 | 5558 | set-and-forget (Generator) |
  | 2 | stage-control  | `stage`  | 5559 | 5560 | set-and-forget (Stage) |
  | 3 | piezo-control  | `piezo`  | 5561 | 5562 | set-and-forget (Piezo) |
  | 4 | camera-control | `camera` | 5563 | 5564 | closed-loop vision brain |
  | 5 | zpiezo-control | `zpiezo` | 5565 | 5566 | set-and-forget (ZPiezo), headless |
  | 6 | kim-control    | `kim`    | 5567 | 5568 | set-and-forget (Kim) |
  | 7 | hf2-control    | `hf2`    | 5569 | 5570 | set-and-forget + settle-aware acquire (LockIn) |
  | 8 | pm16-control   | `pm16`   | 5571 | 5572 | set-and-forget + fresh-reading acquire (PowerMeter) |
  | 9 | vna-control    | `vna`    | 5573 | 5574 | array detector, complex trace, real or sim (Analyzer) |
  | 10 | mag2d-control | `mag2d`  | 5575 | 5576 | closed-loop, continuous PI (VectorMagnet) |
  | 11 | mag2dcal-control | `mag2dcal` | 5577 | 5578 | closed-loop, calibrated seek + freeze + stabilizer |
  | 12 | ppms-control  | `ppms`   | 5579 | 5580 | set-and-forget, MultiVu runs the loops (Cryostat) |
  | 13 | kepco-control | `kepco` | 5581 | 5582 | set-and-forget + software ramp + acquire (BipolarSupply) |
  | 14 | windfreak-control | `windfreak` | 5583 | 5584 | set-and-forget, two channels (Synthesizer) |
  | 15 | gsp818-control | `gsp818` | 5585 | 5586 | array detector, real dBm trace + TG thru reference (SpectrumAnalyzer) |
  | 16 | signalhound-control | `signalhound` | 5587 | 5588 | array detector, real dBm trace + TG thru reference (SpectrumAnalyzer) |
  | 17 | dsphase-control | `dsphase` | 5589 | 5590 | set-and-forget (PhaseShifter) |
  | 18 | dssg-control | `dssg` | 5591 | 5592 | set-and-forget (Synthesizer) |
  | 19 | dsamp-control | `dsamp` | 5593 | 5594 | set-and-forget, gain envelope (Amplifier) |
  | 20 | agilis-control | `agilis` | 5595 | 5596 | set-and-forget, open-loop steps (AgilisStage) |
  | 21 | smaract-control | `smaract` | 5597 | 5598 | set-and-forget, closed-loop encoder (1 axis) |
  | 22 | sr830-control | `sr830` | 5599 | 5600 | set-and-forget + settle-aware acquire (DspLockIn) |
  | 23 | cs260-control | `cs260` | 5601 | 5602 | set-and-forget, move-done settle (Monochromator) |
  | 24 | ccs200-control | `ccs200` | 5603 | 5604 | array detector, spectrum + dark (Spectrometer) |
  | 25 | ddr25-control | `ddr25` | 5605 | 5606 | set-and-forget, rotary (Rotator) |
  | 26 | elliptec-control | `elliptec` | 5607 | 5608 | set-and-forget, rotary, bus of addresses (RotationMount) |
  | 27 | chopper-control | `chopper` | 5609 | 5610 | set-and-forget, spin-up settle (Chopper) |
  | 28 | superk-control | `superk` | 5611 | 5612 | set-and-forget, class 4 interlocked (SuperK) |
  | 29 | tc200-control | `tc200` | 5613 | 5614 | closed-loop setpoint, reached = held in band (Heater) |
  | 30 | ls455-control | `ls455` | 5615 | 5616 | fresh-reading acquire (Gaussmeter) |
  | 31 | pm400-control | `pm400` | 5617 | 5618 | fresh-reading acquire (Pm400Meter) |
  | 32 | hp8648-control | `hp8648` | 5619 | 5620 | set-and-forget (SignalSource) |
  | 33 | sr7230-control | `sr7230` | 5621 | 5622 | set-and-forget + settle-aware acquire (lock-in) |
  | 34 | k2450-control | `k2450` | 5623 | 5624 | set-and-forget + fresh-reading acquire (SourceMeter) |
  | 35 | shsg-control | `shsg` | 5625 | 5626 | (see its module.toml) |
  | 36 | shsna-control | `shsna` | 5627 | 5628 | (see its module.toml) |
  | 37 | usb6001-control | `usb6001` | 5629 | 5630 | (see its module.toml) |
  | 38 | afg-control | `afg` | 5631 | 5632 | set-and-forget + read-back settle (Generator, 2 channels) |
  | 39 | scope-control | `scope` | 5633 | 5634 | trace detector + averaged acquire (Scope, loop analysis) |
  | -- | scan-core (scan server) | `scanserver` | 5551 | 5552 | coordination: runs scans as a service (section 4f) |
  | 40 | *next module* |          | 5635 | 5636 | |

- `service.py` runs 2 daemon threads: a publisher (owns PUB) and a commander
  (owns REP, `poll(200)`). The loop must never be allowed to die: catch the
  exception, reply with an error, and continue.
- `client.py` is a **brain-compatible facade** (same method names as the local
  brain, so the GUI can't tell whether it has a local brain or a remote client)
  plus a `RemoteStatus`, a SUB cache thread, and REQ under a lock with
  `RCVTIMEO` + rebuild-socket-on-timeout.
- Standalone consoles (`scripts/<inst>_console.py`) speak the **raw protocol
  with pyzmq only, no package import**. Cross-package clients (camera →
  piezo/zpiezo) are also raw pyzmq, never importing the other package, so the
  projects stay decoupled.
- CLI flag inconsistency to know about: GUIs take `--connect HOST`. camera uses
  `--cmd/--pub` for ports, all others `--cmd-port/--pub-port`. On default ports
  no port flag is needed.

### 4b. How scan data is stored: the type comes from `describe` (2026-10-04)

Until 2026-10-04 every detector went into the `.nc` file as an uncompressed
float64, whatever it was, and an enum or a string could not be recorded at
all. Now `scan-core/scan_core/storage.py` picks the storage of each recorded
quantity from the module's descriptor -- there is no setting and no UI for it:

| declared in describe | on disk | "not measured" |
|---|---|---|
| `bool` | uint8 0/1 (+ `flag_values`/`flag_meanings` "false true") | 255 |
| `int` with `min`/`max` | narrowest integer holding [min, max] (signed tried first at each width) | the type's extreme value OUTSIDE [min, max]; if none is spare, the next wider type |
| `int` with `bits: N` | narrowest UNSIGNED integer holding 0..2^N-1 (12 bits -> uint16) | the type's maximum |
| `int`, no bounds | int32 | -2147483648 |
| `enum` (`options`) | integer code 0..n-1 (int8, int16 above 127 options) + CF `flag_values` / `flag_meanings` (blanks -> "_") + `options_json` (the exact list) | -1 |
| `string` | netCDF-4 variable-length string | "" |
| `float` | float64; float32 when the descriptor says `"store": "float32"` | NaN |
| complex (`dtype`) | `<id>_real` + `<id>_imag`, float64 (or float32 under `store`) | NaN |
| array detectors | the same rules per element | |

- **In memory nothing changes for numbers.** The engine's arrays stay float64
  (complex128) with NaN = not measured, so live plots, the Measurement tab,
  the fly binning and window.py are untouched. The type is applied only when
  the file is written: `_to_dataset` puts `dtype`, `_FillValue` and the
  compression into each variable's `.encoding`, which every
  `ds.to_netcdf(path)` honours. Text is the one exception: an object array,
  "" = not measured. An enum is held as its code (a float).
- **The range is a promise.** The engine checks every measured value where it
  keeps it (`engine._checked_read` -> `Storage.to_memory`): an int outside
  [min, max] (or beyond int32 without bounds), a non-integer for an int, a
  bool that is not True/False/0/1, a string where a number is declared --
  the scan STOPS with
  `StorageError: detector 'x' at grid index (i,): got ..., outside ...`, like a
  trace whose length changed. Never clipped, never wrapped. `None`/NaN is
  "no value at this point" (stored as not measured), as for a float.
  An ENUM value that is not one of its options does NOT stop (Lukas,
  2026-10-04: several modules read back "--" or a front-panel setting outside
  their list): the point is stored as not measured and the scan log says it
  once per detector and value.
- **A control read back as a detector** keeps its type (bool -> uint8, int ->
  int32 or its `bits`), but its min/max do NOT narrow the storage: they are
  limits on what may be set, not a promise about the readback (sr830's
  harmonic, hf2's filter order, cs260's filter are adopted from the front panel
  outside them).
- **Fly scans:** `<det>_n` is uint32 (fill 4294967295 = row not flown),
  `<det>_std` float64, and the binned MEAN is float64 even for an int/bool
  detector (attr `declared_type`). Enum and string detectors cannot be flown.
- **Repeat axis (2026-10-04, `scan_core/repeat.py`):** `{type: repeat, num,
  mode: keep|average, interval_s?, name?}` at any depth sets nothing. It
  compiles to a `Dim` with EMPTY `params` (its coordinate 0..N-1 is
  `Dim.values`, `kind="repeat"`), so every loop over `d.params` just skips it
  and the odometer, fault pause, redo and hooks need no special case. `keep`
  is an ordinary dim (typed storage applies; coord attrs `repeat_mode`,
  `long_name`, `interval_s`). `average` is recorded in memory exactly like
  `keep` and collapsed in `_to_dataset` (`repeat.collapse`): `<det>` mean,
  `<det>_std` (ddof 1; of |z| for complex), `<det>_n`, stored like the fly
  trio (mean float64 + `declared_type`, `_std` float64, `_n` uint32), dataset
  attrs `repeat_averaged` / `repeat_num`. Collapsing at build time is what
  gives the running mean in the live plot and a partial mean on abort for
  free; the cost is N x the averaged size in memory (not on disk). The
  interval wait (`repeat.pace`) runs where the repeat dim changes, before the
  inner dims move, in `_measure_point` and in the fly row loop. Refused by
  validation: num not a whole number >= 1, two `average` repeats, a repeat
  inside a fly axis, `average` with the window, enum/string detectors under
  `average`. `average` WITH a fly axis (2026-10-09): `collapse` sees a fly
  detector by its `<det>_n` / `<det>_std` buffers and POOLS them
  (`repeat._pool_fly`): N = sum n_i, M = sum n_i m_i / N, std = sqrt(sum n_i
  (s_i^2 + |m_i - M|^2) / N) -- the exact population stats of all samples of
  all repeats in the pixel; `_n` stays per pixel (also for a trace); a NaN
  count (row not flown yet) is 0, which gives the running mean. The formula
  is `flyscan.pool_bins`, shared with the fly axis's `collapse: mean`
  (2026-10-10): `engine._to_dataset` pools the pixels of each row AFTER the
  repeat collapse (`flyscan.collapse_rows`) into `<det>_rowmean` / `_n` /
  `_std` whose dims are the scan dims minus the fly dim (`row_vars`);
  `collapse_keep_pixels: false` drops the pixel trio from every dataset
  except the live snapshot (`_to_dataset(live=True)`, passed only by the fly
  row's snapshot), so the live plot keeps its pixel map.
- **Images (2026-10-10, `scan_core/framestore.py`):** an array detector with
  two inner dims (a camera frame per point) is held in memory as float32
  with NaN (exact for every count up to 2^24) instead of float64, gets a
  per-point mask `<det>_measured` (uint8 0/1, attr `measured_mask_of`; an
  averaged repeat ORs it), the attribute `aaltoflow_image = 1`, and is
  written ONE FRAME PER CHUNK (`chunksizes (1, ..., h, w)`), compressed like
  everything else. An unmeasured frame is all fill value (65535 for 12 bit)
  = NaN to a reader. A live snapshot does not copy an image buffer (frames
  are only ever added); `ds.encoding["aaltoflow_latest"]` carries the newest
  frame for the live view (in memory only). The vectorised
  `Storage._numeric_array` checks a frame in one pass (the per-element loop
  took seconds per frame) and raises the same error words. `bits` + `max`
  together: unsigned, max tightens the top (a 4x4 bin of 12-bit counts:
  uint16, not uint32).
  **Write as you go:** an image variable estimated (points x pixels x bytes
  stored) above `framestore.INCREMENTAL_ABOVE_BYTES` (1 GB) is not held in
  memory: a `FrameBuffer` stands in for the buffer; the first frame creates
  the data file (xarray writes every small variable, then h5netcdf adds the
  image variable, pre-allocated, chunked, compressed; unwritten chunks are
  not stored), each frame is written into its slot (file opened and closed
  per frame). The dataset the engine hands out then lacks the image variable
  (its mask and coordinates are there; attr `images_written_as_they_came`),
  `ds.encoding["aaltoflow_frames"]` names the buffer, and
  `autosave.write_dataset` writes such a dataset IN PLACE (xarray mode "a":
  the small variables and attributes; a different path = copy the file,
  then update). Refused, with the estimate in the message, before anything
  moves: no data file (`data_path`), or an `average` repeat. Every save path
  goes through `write_dataset` (the suite's checkpoint and Save data too).
  A crash keeps every frame written; an HDF5 file written in place can be
  damaged by a crash DURING a write (rare; the old atomic temp+rename is
  impossible without copying the frames). The scan server's live mirror
  leaves an image variable above 32 MB out (`mirror_left_out`).
- **Compression:** zlib level 4 with shuffle on every data variable, including
  the window's mask and record variables; coordinates stay uncompressed;
  strings are not filtered. A 100x100 scan of bool + 12-bit + enum + one float
  detector: 109 kB against 334 kB as uncompressed float64; the three typed
  variables shrink from 80 kB each to 0.1-10 kB.
- **Every variable says its type** in `aaltoflow_type` (bool / int / enum /
  string / float / complex); ints also carry `declared_min` / `declared_max` /
  `declared_bits`.
- **What readers see:** xarray (and `aaltoview.data.load`) turns the fill value
  back into NaN, so an int/bool/enum variable reads as float (float32 for
  8/16-bit types, float64 for 32-bit) with NaN where not measured; a string
  variable reads as str with "" where not measured. The enum names are in the
  attributes, not in the values: map a code back with
  `json.loads(var.attrs["options_json"])[int(code)]`. AaltoView shows the
  CODES (it does not read `flag_meanings` yet), and scan-core's result view
  hides string variables (nothing to plot). Files written before 2026-10-04
  load exactly as before; a float-only scan writes the same variables and
  values as before, only compressed.

### 4c. The run catalogue: an index rebuilt from the files (2026-10-04)

`scan-core/scan_core/catalogue.py` (no Qt) + the suite's Catalogue tab
(`scan-core/apps/catalogue_view.py`). User side: scan-core README, "Catalogue".

- **The files are the truth, the index is disposable.** One SQLite file,
  `<data dir>/catalogue.sqlite`, filled ONLY from the `.nc` files; nothing is
  written into a data file and nothing exists only in the index. A schema
  change bumps `SCHEMA_VERSION` and an index of another version (or a file of
  that name that is not SQLite) is dropped and rebuilt -- no migrations.
  Paths are stored relative to the data folder, so the folder can move.
- **Headers only.** `read_entry` opens with xarray/h5netcdf (`decode_times`
  and `mask_and_scale` off, `cache=False`) inside `with`, reads attributes,
  dims, variable names/attrs, the 1-D index coordinates (for ranges) and the
  0-d coordinates (the fixed conditions) -- never a data variable's values.
  The `with` matters on Windows: an open handle would stop the scan builder's
  `os.replace` of the next checkpoint.
- **Incremental by (size, mtime_ns)**; deleted files are forgotten; a failing
  file is stored with `error` set (the tab shows it red) and never stops the
  scan. `*.writing.nc` (a checkpoint in progress, scan_builder `_write`) is
  skipped. Commits every 50 files so a cancelled scan keeps its progress.
- **Tables**: `files` (one row per file: run columns + the run-info attrs the
  snapshots branch writes, all optional), `detectors`, `tags` (lower case),
  `instruments` (`source` = snapshot, or `recipe` = guessed from a `slug.` id
  prefix in an older file), `conditions` (0-d coords) and
  `snapshot_values(file_id, key, num_value, text_value)`: each
  `snapshot_<slug>` JSON flattened to dotted keys (`ppms.status.temperature`),
  lists of up to 32 scalars element by element, at most 2000 values per
  module; a value is numeric where it reads as one (bools as 1/0 + "true").
  Since schema 2 (2026-10-12) also `run_info(file_id, key, num_value,
  text_value)`: every run-info field (`run_info.from_attrs`: the standard
  attrs, every `info_<name>`, an older file's plain `structure`) under its
  plain name -- `where` terms, the free text (`files.info_text`), the
  drop-downs (`distinct(dir, "<field>")`) and `search(info={...})` use it.
- **`where` is parsed, never pasted.** A tokenizer + a tiny grammar (terms
  joined by `and`/`,`; `== != < <= > >=`, `between A and B`, `contains`/`~`)
  produce SQL from FIXED fragments; keys must match a name pattern and every
  value is a bound parameter; LIKE patterns escape `% _ \`. Anything else is a
  `WhereError`. Column names that are interpolated (the filter fields,
  `distinct`) come from whitelists in the code. Tests throw injection strings
  at every filter.
- **Key lookup**: run columns (`n_points`, `duration`, `size`), then a
  condition by exact id, then a snapshot key exactly OR as
  `slug.<anything>.rest` -- so `ppms.temperature` matches
  `ppms.status.temperature`; if a module had the same leaf under settings and
  status, either matching is enough. `==` on numbers: relative 1e-6.
- **Threads**: one connection per call (SQLite connections must not cross
  threads); the tab scans in a `threading.Thread` and reports through Qt
  signals (queued into the GUI thread), searches in the GUI thread (ms). The
  tab rescans when shown and when the data folder changes while it is
  visible; the suite cancels a scan on close.
- **Run status**: no attribute says "aborted" today; the catalogue reads
  `outcome` / `run_status` / `status` / `aborted` / `complete` if a later
  writer adds one, else leaves it empty.
- **Upload to eLabFTW (2026-10-11)**: `scan_core/eln.py` (no Qt),
  `apps/eln_settings.py` (Settings card), the Catalogue's "Send to eLabFTW",
  `Suite._run_saved` (auto-upload). User side: scan-core README, "Sending runs
  to eLabFTW".
  * **API v2, stdlib only** (urllib; scan-core has no `requests`): `POST
    /api/v2/experiments {"title"}` -> 201 + `Location: .../experiments/<id>`;
    `PATCH .../<id> {"title", "body", "content_type": 1}` (1 = HTML); `POST
    .../<id>/tags {"tag"}` one per call (the `{"tags": [...]}` form is newer);
    `POST .../<id>/uploads` multipart `file` + `comment`; `GET /users/me` =
    the connection test. Header `Authorization: <key>`. The browser link is
    `<root>/experiments.php?mode=view&id=<id>`. `normalise_base_url` cuts a
    pasted `/api/v2...` or `*.php?...` back to the instance root.
  * **Errors name the cause**: 401 -> "eLabFTW refused the API key (401)",
    403 -> the key must be READ/WRITE, 404 -> wrong root / too old an
    instance, 413 -> the server's upload limit, TLS -> the "check the
    certificate" box. The key is in a private attribute, never in `repr`, an
    error or a log line.
  * **The upload LEDGER `<data dir>/eln_uploads.json`** (`{"version": 1,
    "runs": {relpath: {id, url, base_url, uploaded, size, mtime_ns,
    data_attached, title, complete}}}`), written atomically under a lock. NOT
    a table of catalogue.sqlite: the index is disposable and "run X is
    experiment 42" is in no .nc file. The Catalogue tab's `eln` column reads
    it. A run is recorded right after the POST with `complete: false`, so a
    failure later in the sequence leaves a record a retry UPDATES instead of
    an orphan entry plus a duplicate. `upload_run(if_exists=)`: `error`
    (raise AlreadyUploaded; the GUI asks Update / Skip / New, the CLI names
    the flags), `update`, `skip`, `new`.
  * **The entry** is built from `catalogue.read_entry` (headers only); the
    preview is drawn with matplotlib's Agg canvas directly (no pyplot: safe in
    a worker thread, leaves Qt's backend alone): first numeric detector,
    complex pairs as |z|, a line for 1-D, a map of the two INNERMOST axes with
    any outer axis averaged. No matplotlib or nothing plottable -> no preview,
    a warning, never a failed upload. The data file is attached only with
    `attach_data` and up to `max_data_mb` (default 200); a bigger one is left
    out and both the result and the entry body say so.
  * **The key** (`get_api_key` / `set_api_key`): env `AALTOFLOW_ELN_KEY`
    first, then the `keyring` package if installed (not a dependency), then
    the Windows Credential Manager through advapi32 `CredWriteW/CredReadW`
    (ctypes, generic credential `AaltoFlow/eLabFTW`), then a per-user file
    `%APPDATA%\AaltoFlow\eln_key` -- the Settings card shows which, in red
    for the file. Settings (`eln_url`, `eln_attach_data`, `eln_auto_upload`,
    `eln_max_data_mb`, `eln_verify_tls`) are suite settings; defaults are
    stored as absent.
  * **Threads**: the Catalogue's upload and the card's connection test run in
    a `threading.Thread` and report through queued Qt signals. The
    auto-upload hangs on `ScanBuilder.on_run_saved` (called by `_on_saved`
    for the FINAL save, done == total -- aborted runs included), runs
    `eln.auto_upload` in a daemon thread, which never raises (everything goes
    to the log via `Suite._log_threadsafe`, queued into the GUI thread) and
    uses `if_exists="skip"`. Scans on a scan server are not auto-uploaded by
    a watching PC.
  * **Tests**: `tests/test_eln.py` runs a fake eLabFTW (http.server on a free
    local port) that checks the header and records requests; `tests/
    test_eln_gui.py` drives the card, the context menu and a real suite scan
    whose upload fails with 500. No test touches the real Credential Manager
    (the store is monkeypatched to a temp file).
  * **What is not verified**: no real eLabFTW instance was used. To check on
    the first one: the `Location` header form, that PATCH accepts
    `content_type`, that re-posting an existing tag on "update" is harmless
    (a refusal is only a warning here), the upload size limit of the server,
    and the browser-link form on that version.

### 4d. Snapshots and recall (2026-10-04)

Every scan file records what EVERY connected instrument was set to, and the
suite can set chosen settings back (Lukas: "available settings of each
instrument saved with data ... and a way how to set it back").
Code: `scan-core/scan_core/snapshot.py` (pure), `scan_core/run_info.py`,
`apps/recall.py`, `apps/run_info_card.py`.

- **When:** `engine._run` calls `registry.snapshot()` (set by
  `build_lab_registry`; the simulator has none) AFTER the fixed conditions and
  the before-scan routines, right before the first point -- so it describes
  what was measured with. At the end of a scan that got there (or was aborted
  between points) a second, config-only read gives `snapshot_end` = the
  settings that changed during the scan, `{"slug": [["group.key", start,
  end], ...]}`, `{}` when none. Every dataset built after the snapshot (live
  view, checkpoints, abort, end) carries it (`ds_attrs` in `_to_dataset`).
- **What:** per instrument, `snapshot_<slug>` = JSON `{"module", "revision",
  "label", "slug", "config" (get_config), "status", "info"}`; slug = the
  registry prefix (`kim`, `hf2_lab2`). Plus `snapshot_modules`
  (comma-separated -- a one-element list attribute reads back as a plain
  string) and `snapshot_time`. Lists with > 1000 leaves -> `"<array n=N>"`,
  text > 4000 chars -> `"<text n=N>"`, NaN/inf -> `"nan"`/`"inf"` (strict
  JSON). The status keys `control` / `clients` (PC and user names of
  connected clients) are NEVER stored. A failing request -> `"error"` in that
  entry; the scan never stops for a snapshot.
- **idn / serial:** kept by default (data files are private). Suite setting
  `snapshot_include_idn` = false (Settings tab checkbox) drops the keys
  `idn, serial, serial_number, identity, device_id` everywhere in the entry.
- **Provenance + run info (file attributes, names are a CONTRACT -- a run
  catalogue indexes them):** `aaltoflow_version` (git commit of the
  checkout; an installed copy has no .git and no version file yet, so it is
  then absent), `software_scan_core`, `software_python`, `setup_name`, and the
  run info `sample, structure, operator, project, series, tags` (tags
  normalised to "a, b, c"). EMPTY run-info fields are OMITTED. `comment` is
  the recipe's comment (the run info's comment field is put into the recipe:
  one comment, not two) and is always written, as before. Run info is
  remembered in suite_local.json under `settings.run_info`.
- **Recall:** `diff_config(saved, live)` walks nested dicts; a list is ONE
  setting (sent whole); floats equal within 1e-12 relative; bool vs number,
  number vs text = a difference; a key on one side only is shown but cannot
  be recalled. Only `config` is recallable (status is information).
  `partial_config(ticked, saved)` builds the nested dict for ONE
  `set_config` per instrument with only the ticked keys (gotcha #5). Sent with
  `gui_command` (a PERSON): refused while another PC holds control, and
  reported, never forced. Not sent to an instrument whose describe `module`
  differs from the snapshot's. Default: nothing ticked.
- **Limits of a recall:** values are applied as plain values. Settings tied
  to a calibration or the hardware's state (camera spot calibration, kim step
  sizes, a stage's "zero here") may not mean the same now -- the dialog says
  so.

### 4e. scan-core routines: the five generic steps (2026-10-04)

A routine (`call` hook, `scan_core/hooks.py`) is an ORDERED list of steps run
top to bottom, each waited for. Besides `{set: {...}}` and `{action: id}` a
step can be one of five generic kinds; Lukas chose exactly these and asked to
keep them simple -- no loops, no if/else, no notify (ROADMAP, "Deliberately
not built"). Each kind is `{kind: {...}}` alone in its step; the same mapping
also works as a hook of its own (`action: abort_if, args: {condition: ...}`),
which runs as a routine of that one step.

| step | keys | effect |
|---|---|---|
| `wait_until` | `condition`, `timeout_s` (required), `hold_s` (0), `on_timeout` (stop/continue) | poll every `WAIT_POLL_S` (0.5 s) until the condition has been true for `hold_s` without a break; log every `WAIT_LOG_S` (30 s); Abort ends the wait; timeout + stop = `ScanStopped` |
| `abort_if` | `condition` | true -> `ScanStopped(reason)`; refused at `after_scan` |
| `skip_if` | `condition` | true -> `SkipPoint`: the point is stored as not measured; only at `before_point`, `after_point`, `every_n_points`, `each_sweep`; refused in a fly scan |
| `pause` | `message`, `headless` (fail/continue) | engine `on_pause(message, answer)`; Abort scan = `ScanStopped`; no `on_pause` -> fail (RuntimeError) or log |
| `comment` | `text` | append `{time, point, index, text}` to dataset attr `comments` (JSON); `{param.id}` filled (`%.6g`), unknown left as text + warning |
| `compute_set` | `set: {pid: formula}` | evaluate, REFUSE (not clamp) outside the limits, blocking `Settable.set`; restored like a `set` |
| `delay` (2026-10-12) | `seconds` (0 .. `DELAY_MAX_S` = 86400) | sleep, looking at Abort every `DELAY_POLL_S` (0.1 s); log "waiting N s" + progress every `WAIT_LOG_S`; any moment. Builder: "wait (delay)", a row "wait [N] s" (spin 0.1 s .. 24 h, C locale) |
| `record` (2026-12-02) | `detectors` (required, scalar float/int/bool ids), `name` (default `record`, `[A-Za-z_][A-Za-z0-9_]*`) | `scan_core/record.py`: trigger every acquire group involved, wait, fault check, read, fault check (the scan point's order; never the status cache), then store in data var `<det>_<name>` (float64, NaN = not recorded; `ds_extra["vars"]`, so live / checkpoint / abort datasets carry it). Dims: `()` at before/after_scan, `dims[:index of axis]` at each_sweep, all scan dims at before/after_point; cell = `ctx["index"]` cut to those dims. Refused at every_n_points / before_axis / after_axis, per averaged repeat, on a name clash. Sets nothing (the restore is unchanged). Builder: "record a reading" |

A condition has no clock: an unknown id that reads like one (`time`, `t`,
`delay`, ... -- `expr.CLOCK_WORDS`) is reported as "unknown parameter 'time'
-- ... use a 'wait (delay)' step" (Lukas tried `wait until time > 200`).

- **Expressions** (`scan_core/expr.py`): parsed with `ast` and walked by an
  allow-list -- numbers, strings, True/False, dotted parameter ids, `+ - * /
  **`, unary `-`/`+`, `not`, `and`/`or`, comparisons `< <= > >= == !=`
  (chained), `abs min max round`. Everything else (calls, attribute access
  beyond an id, subscripts, lambdas, comprehensions, `%`, `//`, f-strings,
  `:=` ...) raises `ExprError` at PARSE time, and `Recipe.validate()` runs
  `expr.check()` on every condition and formula -- so a bad expression or an
  unknown id is a validation error, before anything moves. No `eval`/`exec`
  anywhere. Arithmetic is float-only (`math.pow`, so `10**400` is an overflow
  error, not a 400-digit integer; `'a' * 10` is refused). The Scan Builder's
  red border uses the same `expr.check()`.
- **What an id reads -- the STATUS CACHE, never an acquisition.**
  `expr.read_value` calls `Parameter.get()`: on the lab a settable's getter and
  a scalar gettable's getter read the module's cached status frame
  (`Instrument.status()`), a detector with an `acquire` block reads its LAST
  latched sample. Nothing is triggered. Array detectors and complex ones are
  refused (`expr.param_problem`). The ids a step reads join the scan's
  fault-check / claim set (`engine._step_ids`).
- **Stops** are `errors.ScanStopped`, a subclass of `ScanAborted`: every
  existing Abort path handles it (after-scan routine runs, the measured points
  ride on `exc.dataset`, the GUI saves them, a queue goes on to the next scan).
  The engine writes `exc.reason` into the dataset attr `stopped_by` and logs
  "scan STOPPED: ...". Unlike the operator's Abort, the instruments' settle
  waits are NOT cut short in the after-scan routine (no abort flag is set), so
  "field -> 0" is watched to the end.
- **Skips** are `errors.SkipPoint`, internal to the engine's point loop
  (`_sweep`): from `before_point` the point is never acquired; from
  `after_point` the values just committed are put back to what the slot held
  (the "not measured" value of its storage). after_point routines still run
  for a point skipped before it (an end-of-sweep routine on the last point of
  a row must not be lost), and the window does not learn from a
  skipped point. Attrs `skipped_points` (JSON list of grid indices, capped at
  10 000) and `skipped_count`. A `skip_if` inside a routine stops the
  remaining steps but still runs the routine's restore.
- **The restore after a point is deferred** (2026-12-04, `hooks.call`). A
  routine puts back what it moved, but after a POINT (end of a sweep,
  `after_point`) of a step scan, with a next point to come, it does not do
  so at once: the moved axis's dim goes into `ctx["resend"]` (so `_set_dims`
  sets it to the next point's value even when its index did not change) and
  a moved condition into `ctx["restore_next"]` (set back by
  `engine._restore_conditions` before the next point's setpoints). The
  routine's value holds until then. Found on the GGG scan: "field -> 0 V at
  the end of each wavelength sweep" was immediately restored to +50 V, and
  the magnet stayed at +50 V through the temperature ramp. Nothing is ever
  measured at the moved value either way. Immediate as before at
  `before_point`, in the axis routines, at `before_scan`, in a fly scan and
  after the last point.
- **on_error** (of the hook) applies to a step's FAILURE (a read that raises,
  an out-of-limits formula, a headless pause with `fail`). A condition coming
  true is not a failure: `abort_if` / `skip_if` act whatever `on_error` says.
  `wait_until`'s timeout is governed by `on_timeout`, not `on_error`.
- **Dataset attributes** from the steps live in `ctx["ds_attrs"]` and go into
  every dataset built (`_to_dataset(..., ds_attrs=)`): live snapshots,
  checkpoints, abort/fault datasets, and -- updated after it ran -- the
  after-scan routine's comments.
- **Pick, do not type** (2026-10-12, Lukas): every expression box has an
  `ExprAssist` -- a `QCompleter` (completion role = the id, display "id ·
  label [unit]", MatchContains, case-insensitive) on the word at the cursor
  over `expr.readable_params(registry)` (settables + scalar detectors) and
  `EXPR_WORDS`, and an "insert..." `QToolButton` menu grouped by module
  (`group_by_module`). Submenus are kept in `ExprAssist.submenus`, never
  looked up through `QAction.menu()` (PySide6 can return a wrapper that
  deletes the QMenu when collected). Rebuilt in `RoutineSection.set_registry`.
  `expr.param_problem` adds `expr.suggestions()` (difflib on the ids, and on
  the part after the module) to "unknown parameter". The action combo is
  grouped by module (a disabled bold heading once there are two) and reads
  `NO_ACTIONS` when empty.
- **GUI**: `GenericStepRow` in `apps/scan_builder.py` (one small form per
  kind, live-validated); a second combo "＋ other step ..." beside "＋ run an
  action ...". THROUGHOUT gained the triggers "before each point" /
  "after each point"; such a hook loaded without `on_error` is written back
  without one. Optional keys are written back only when the file had them or
  they differ from the default, so a definition re-saves unchanged. The
  `pause` banner (`ScanWorker.ask` signal -> `ScanBuilder._on_ask`) is amber,
  non-modal, and answered with `answer_pause(True/False)`.

### 4f. The scan server: start on the lab PC, watch from anywhere (2026-10-05)

**Why.** Lukas: "you can connect to a gui of any running instrument as this
is a service... but scan core runs on a single computer so this cannot be
controlled remotely.... I would like to set a measurement on a lab pc but
then observe/set on my office pc". Until now the engine ran inside the
measurement suite's window: close it and the scan stops, sit elsewhere and you
see nothing. `scan_core/scan_server.py` puts the engine into a SERVICE with
the wire contract of section 4; every measurement suite is a client.

**Phase 1 (built): WATCH.** Any suite watches a scan live and can Abort /
Continue / Abort all / Stop queue / clear a fault. The scan does not depend
on any window.
**Mirror (built 2026-10-06; Lukas: "a 1:1 copy of what i see on the lab
pc"):** a watching suite also shows the submitted queue with every scan's
run info and definition (`get_scan`, fetched when `scan_rev` moves), can copy
a definition into its own Scan tab, and follows the plot choice of the suite
on the server's PC while "show what the lab shows" is ticked (`set_view` /
`get_view`, `view_rev`; DataView `view_state()` / `apply_view_state()`). The
lab's suite must run its scans ON the server (setting `run_on_scan_server`),
or there is nothing to mirror. Not mirrored on purpose: which tab is open,
plot zoom.
**Phase 2 (built 2026-10-10; Lukas: "define and submit from the office"):**
(a) a suite on ANOTHER PC defines and submits scans. Its Scan tab builds
against the lab's instruments -- since 2026-10-11 a proxy of the SERVER's
registry (`get_registry`, see "The server's registry decides" below); before,
the mirror's own connections to the server's `instruments` -- and the SERVER
validates every submitted scan against its own
registry; that verdict is the one that counts (the watcher sends even when its
local check complains, and shows the server's refusal word for word). The
"same PC only" submit rule is replaced by CONTROL: the ControlLease gate lets a
submit through when its PC holds control of the server or nobody does, from
any PC; a request without a client identity is refused (`refused: identity`),
so the log can always say who started a scan. The run info is the submitting
PC's Run info card; the file is saved on the server's PC as before.
(b) the running queue is EDITABLE: `queue_add` / `queue_remove` / `queue_move`
(control-gated, logged with who) change the scans not yet started; the
running one is ended with Abort. (c) "Copy to this PC" fetches a finished
scan's file with the same chunked `get_file` as "Lab files..." and opens it in
the Data tab. (d) the scan name, RUN INFO card and per-point box are shown
only while the suite may submit (they belong to a scan started HERE).

**What it reuses.** `engine.run` with the same callbacks the suite's
`ScanWorker` passes (abort flag + `Lab.set_abort`, `on_fault` = pause,
`on_pause` = operator question, `on_point` snapshots); `autosave` for file
names, checkpoints (every 1/10 of a scan over 100 points) and atomic writes;
the run info a client sends as attributes; provenance (setup_name of the
SERVER's PC) and the snapshot from the engine. Instruments: the suite's
"follow the launcher" on its own PC (discover + probe every 3 s while idle,
`build_lab_registry(prefix=True)`; a module that answers TCP but fails is
dropped alone, not with the others). A submitted recipe that does not
validate triggers one forced re-follow (a module started a second ago), then
is refused.

**Wire.** Key `scanserver` (describe "module", module.toml, security policy),
ports 5551/5552. PUB: `status` ~2 Hz, `event` {level, msg, n} per log line,
`live` {live_rev} -- only a NOTICE; the data is fetched with `get_live`, so a
large map never rides the PUB socket.

| verb | args | needs control | notes |
|---|---|---|---|
| `status`, `info`, `describe`, `get_config` | | no | universal |
| `get_log` | `since` | no | `{lines, first, next}` (5000 kept) |
| `get_live` | `have_rev` | no | `{live_rev, data}` = netCDF bytes, zlib, base64 (`dataset_to_text`); `unchanged` when not newer |
| `submit` | `recipe` (dict), `name`, `attrs`, `allow_unsaved` | yes* | from ANY PC (phase 2), with a client identity; refused while busy, when invalid for the SERVER's registry, when the data folder cannot be written (unless allow_unsaved) |
| `submit_queue` | `entries` [{name, recipe, attrs}], `attrs` | yes* | all validated before anything runs |
| `queue_add` | `entries` [{name, recipe, attrs}] (or `recipe` + `name`), `attrs`, `index` | yes* | into the RUNNING queue: at the end, or at `index` (0-based, after the running scan); validated like submit. `{added: [ids], index, n, queue_rev}`. Refused `idle` (nothing runs, or the queue has taken its last scan / is stopping), `started` (a place before the running scan), `invalid` |
| `queue_remove` | `id` (from get_scan) or `index` | yes* | a scan not yet started; refused `started` for the running / a finished one, `unknown` for a wrong id |
| `queue_move` | `id` or `index`, `to` | yes* | to position `to` (0-based) among the scans not yet started |
| `abort` | | **never** (safety) | the current scan; a queue goes on (the suite's Abort) |
| `stop_queue` | | **never** (safety) | this scan AND the rest |
| `answer_pause` | `answer` true / false / "all" | yes* | the `pause` step's Continue / Abort scan / Abort all |
| `clear_fault` | `module` | yes* | forwarded to that module (`Lab.clear_fault`) |
| `set_config` | `{server: {live_every_s}}` | yes* | `data_dir` is shown, never set over the wire |
| `get_scan` | | no | `{scan_rev, queue_rev, entries [{id, name, recipe, attrs, n_points, result, path, rel_path, error, added_by}], current, busy, started_by}`; `rel_path` = a finished scan's file relative to the data folder, the name `get_file` takes |
| `get_registry` | | no (a read) | `{registry_rev, registry, follow, modules}`: the server's PARAMETER MANIFEST (`scan_core/registry_wire.py`) -- settables (limits, unit, label, integer, resolution, storage, stream, ramp, help), detectors (dtype, storage, array axes with name/unit/length, acquire group, window, stream, help, reading), actions (args, wait block, help). Works for a FIXED registry (`--sim`) too. `registry_rev` = CRC-32 of the manifest (stable across restarts) |
| `get_view` | | no | `{view, view_rev, by}`: the plot choice of the suite on the server's PC |
| `set_view` | `view` (JSON object, <= 20 kB) | no, but THIS PC only | refused `not_this_pc` from anywhere else: a watcher never steers the lab's screen |
| `shutdown` | | never | while a scan runs: ABORT it and the queue, wait for the after-scan routine and the save, then exit |

\* "needs control" = refused when ANOTHER PC holds control of the server
(`suite_common.control`, used directly: scan-core depends on suite-common, so
no copy). Nobody holding control = allowed, as for every module.

Status keys: `state` (idle / running / paused / waiting_operator), `busy`,
`scan`, `started_by`, `queue` {pos, n, names, results [[name, outcome, path]],
stop_reason, summary}, `done`, `total`, `progress`, `eta_s`, `queue_eta_s`,
`elapsed_s`, `scan_elapsed_s`, `where` (the suite's status line) +
`where_axes`, `now`, `faults` [{module, message, can_clear}], `pause_message`,
`save_path`, `last_saved`, `save_error`, `live_rev`, `log_tail`, `log_n`,
`error`, `pc`, `setup_name`, `data_dir`, `modules`, `phase` (2), `control`,
`describe_rev`, `scan_rev`, `queue_rev`, `view_rev`, `registry_rev`
(2026-10-11; moves when `get_registry` would answer differently -- a module
started / stopped on the server's PC, a limit moved -- kept up to date by the
follower thread every 3 s, which also refreshes limits from each module's
`describe_rev` while idle; absent on an older server). `scan_rev` moves on a
new submission, `queue_rev` on ANY change of the list (a submission, a queue
edit, a scan that finished and so has a file): a watcher re-reads `get_scan`
when either moves, and closes the definitions it had open only on a new
`scan_rev`. Deliberately NO `fault` / `hw_error` key: those mean "do not
trust my readings" to a scan engine, and the server is not an instrument.

**Decisions and why.**
- *Abort is a safety verb.* Whoever sees a scan going wrong must be able to
  stop it, and above all the PC that started a scan must never be locked out
  of its Abort because somebody else took control. `stop_queue` likewise (the
  "Abort all" of a queue). Answers and clear_fault change what the scan does
  next, so they follow control.
- *Submit follows CONTROL (phase 2), not "same PC" (phase 1).* Phase 1
  accepted scans only from a client whose identity's PC part
  (`control.pc_of`, "user@PC") was the server's hostname. Lukas wanted to
  start scans from the office, and control already answers "who may change
  what" for every module: the holder's PC, or anyone while nobody holds it.
  With encryption on, `secure.Guard.check` has checked the identity's name
  against the key that sent the request; with it off it is self-declared --
  like all of control, a guard against mistakes, not security. `set_view` /
  `set_design` stay "this PC only": a watcher never steers the lab's screen.
- *Queue edits name a scan by its `id`, not its position.* Two watchers
  editing at once, or the runner moving on to the next scan, would make
  "remove scan 3" hit the wrong one. Every edit and the runner's "take the
  next scan" happen under one lock, so a scan is never run twice or skipped;
  once the runner has taken its last scan (`_queue_open` false) an add is
  refused instead of being accepted and never run.
- *Queue edits are control-gated, not safety verbs.* Removing a scan someone
  else planned is a decision, unlike stopping a scan that goes wrong (Abort,
  Pause, Stop queue stay safety verbs). Each edit is logged
  ("QUEUE: 'x' added as scan 4 of 4 by office suite (anna@office-pc)") and
  the queue card shows "added by" on the scan.
- *A queue that runs IN THE WINDOW is editable too (2026-12-04).* Chaining an
  overnight scan onto a running local scan took an external runner script,
  because only the server's queue could be extended. While a scan runs in
  the builder's own window, the QUEUE card ("in this window", the same place
  under the plot as the server's card, and the same buttons plus
  "+ Add file...") adds scans at the end, and removes or moves scans that
  have not started (`ScanBuilder.add_to_queue` / `remove_from_queue` /
  `move_in_queue`). The rules are the server's, and the position checks are
  in one Qt-free function (`scan_queue.edit_refusal`). An add is validated
  against the live registry first. It is refused while the queue is
  stopping (Stop queue, Abort all, an error), and a refusal changes nothing.
  A single running scan becomes scan 1 of a queue on the first add: it is
  not restarted, only its end now starts the next scan. **Load scan...**
  with several files while a scan runs opens the queue dialog as
  "+ Add to running queue". If that queue has ended by the time the dialog
  is accepted, the add is refused, not started as a new queue: a queue that
  stopped on an error is not restarted behind the operator's back. No lock
  is needed: edits and the step to the next scan (`_queue_next`) both run in
  the GUI thread. The queue's end is handled once per worker
  (`_queue_worker`), because an adopted scan can be reported twice.
  **Run info is per scan**: each `QueueEntry.attrs` is taken when the queue
  starts, or when the scan is added. Before this, a local queue read the
  Run info card as each scan started, so an edit made for a new scan would
  also have relabelled the scans already waiting. A queue file does not
  store run info.
- *The server's registry decides.* Since 2026-10-11 a watcher's Scan tab
  builds on a PROXY of the server's own registry (`get_registry` ->
  `registry_wire.registry_from_wire`): the same Settable / Gettable / Action
  objects with the server's limits, units and capabilities, whose set / read
  / run raise `RemoteOnly` (reads may go through a direct connection of the
  watcher, `read_from`). So palette, validation, ETA and the advanced axis
  settings show the lab's instruments whether or not the watcher can reach
  them, and a server with a FIXED registry (`--sim`) is covered too. The
  Control tab and the Navigator keep the watcher's direct connections (they
  need live values). A moved limit updates the proxy IN PLACE
  (`update_proxy`: the axis rows hold those objects and are re-clamped); a
  module that came or went rebuilds it and the Scan tab's definition is
  carried over by id. Not sent: an array detector's coordinate VALUES (the
  module computes them; a proxy axis knows name, unit and declared length
  only). The proxy can still lag the server by a poll, so a remote submit is
  still sent when the local check complains, and the server's refusal is
  shown. A server without `registry_rev` (older than 2026-10-11): the old
  behaviour -- the watcher's own connections decide.
- *Shutdown aborts instead of refusing.* Mission Control kills a service
  whose shutdown is refused; a kill would lose the after-scan routine and the
  final save. Mission Control asks before stopping a busy scan server and
  waits up to 30 s (not 8) for it to exit.
- *The server is not an instrument.* `suite_common.modules.COORDINATOR_KEYS`
  / `ModuleSpec.is_instrument`: the suite's follow-the-launcher, the server's
  own follow and `scan_core.api` never build parameters from it; the suite
  lists it under Settings > SCAN SERVER instead.
- *Where the module.toml lives:* `scan-core/module.toml` (service
  `scripts/run_scan_server.py`, GUI `scripts/run_gui.py` = the suite with
  `--scan-server HOST:PORT`). The scan server IS scan-core: one environment,
  one lock file, started by Mission Control with scan-core's own .venv python.
  A thin `modules/coordination/scanserver-control` folder would have needed a
  second environment of all of scan-core (and a second AaltoView pin, gotcha
  #33). The exception is written once: `suite_common.modules.SUITE_PROJECTS`
  / `ModuleSpec.suite_project` -- not a legacy flat folder (migrate_layout
  never moves it), installed with the "scan" component (installer), never in
  catalog.json or a module pack, and check_modules skips the copies check
  (it imports the masters) and hwlock (it owns no hardware). Category
  `coordination` was added for it.

**Suite side** (`apps/scan_server_view.py`, `ScanBuilder.attach_server`):
`ServerWatch` keeps TWO connections -- a poll client (status, log, live data
off the GUI thread) and a command client (Abort, answers, control), so an
Abort never waits behind a large live-map transfer. The Measurement tab shows
the server's scan in its usual widgets (progress, DataView fed with the
datasets from `get_live`, the PAUSED and YOUR TURN banners, queue line, Stop
queue) plus a header "watching scan server on <host> (setup <name>)" with
Take control / Release and Stop watching. Settings > SCAN SERVER: "Run scans
on this PC's scan server" (setting `run_on_scan_server`, default OFF = the
old in-process behaviour, untouched) and "Watch scan server" (discovered
servers, local and Add remote... ones, or host:port). The data files stay on
the server's PC: the pane shows their path there, and "Copy to this PC" on
the queue card (a finished scan, or the last one saved) fetches a copy into
the same cache folder "Lab files..." uses (`lab_files.FileFetcher`). Phase 2
on the suite side: `Suite._may_submit` = on the server's PC the setting, on
another PC `ServerWatch.may_submit()` (control is ours or free), recomputed at
every status frame; `ScanBuilder.server_submit` is a property whose setter
re-shows the name / RUN INFO / per-point widgets and the queue card's edit
buttons. The queue card is shown on the server's own PC too (2026-10-11,
with the setting on: the lab's queue edits no longer need a watcher view or
a script), there without "show what the lab shows" and "Copy to this PC".
The Scan tab's registry while watching: `Suite._scan_registry()` (the proxy
from `ServerWatch.registry_info`, else `self.registry`), given by
`_adopt_scan_registry`. While this PC HOLDS control the lab's Scan-tab definition is no
longer followed (this PC is the one defining scans). Closing the suite closes
its connections only.

### 4g. Module instances: two copies of one module on one PC (2026-10-11)

Lukas: run the scope module for the Siglent AND, with `--driver dwf`, for the
Analog Discovery 2, side by side. A `module.toml` describes ONE service, so the
extra copies are this PC's choice, kept in `suite_local.json` next to the
module's other local settings (`suite_common/modules.py`, "module instances"):

```json
"modules": {"scope": {"real": true,
                      "instances": [{"name": "dwf", "cmd": 5635, "pub": 5636,
                                     "args": ["--driver", "dwf"],
                                     "config": "", "real": true, "address": ""}]}}
```

- **Discovery** (`discover()`) turns each entry into a ModuleSpec of its own,
  sorted right after its module: `id` **`scope#dwf`** (key `#` name, in the
  style of a remote's `key@host:cmd`; `#` cannot occur in a key), `slug`
  **`scope_dwf`**, `name` "Oscilloscope (dwf)", `instance` "dwf", its own
  `cmd/pub` (which are also its "defaults": nothing to reset to), its own
  `real` and `address`, plus `extra_args` and `config`. `dir`, scripts, icon,
  category and `start_after` are the module's. A bad entry (bad name, no
  ports, a name used twice, a reserved flag, a module not installed here) is
  a reported problem, never a crash. **No `instances` key = discovery exactly
  as before.**
- **Names:** letters, digits and `_` (the name becomes part of every
  parameter id, `scope_dwf.ch1`). Slugs are claimed in the order module keys,
  then instances, then remotes; an instance slug that equals another
  module's key gets `_<cmd>` appended.
- **Service command line:** `service_args` = the launcher's own
  `--cmd-port/--pub-port [--real [<address_arg> <address>]]`, then
  `--config <file>` if the instance has one (relative = in the module
  folder; 39 of 40 services take `--config`), then the extra args. The extra
  args may NOT contain `--cmd-port`, `--pub-port`, `--real`, `--host` or
  `--config` (`RESERVED_ARGS`): those belong to the launcher. The GUI gets
  `--connect localhost --cmd-port/--pub-port` of the instance (it pulls its
  config from the service), and runs its own simulator when the service is
  down, like any card.
- **Writing:** `add_instance(key, name, cmd, pub, args, config)`,
  `remove_instance(id)`; `set_ports` / `set_real` / `set_address` take an
  instance id as well as a key (`_local_entry`). `free_ports_after(modules,
  cmd)` is the first free pair above the module's ports (scope 5633 -> 5635).
  Clashes: `port_conflicts` covers instances like any local module.
- **Endpoints:** `endpoints_json` lists the module under its key and an
  instance only under its id (`"scope#dwf"`), like a remote: a module that
  finds another by TYPE (camera -> kim) must never be handed a copy. Consumers
  that build `{key: ...}` maps skip instances (`Discovery.by_key`,
  `lab.known_ports`, the catalog, Add remote's type list, the data-file start
  plan) -- otherwise the copy, sorted after its module, would overwrite it.
- **scan-core** needs nothing new: follow-the-launcher (`api._discover_endpoints`,
  the suite, the scan server) works by slug, `build_lab_registry(endpoints=)`
  uses the slug as the prefix (gotcha #20), so `scope.*` and `scope_dwf.*`
  are both registered and usable in one scan. `_check_identity` accepts
  `scope_dwf` for a service whose describe says `scope` (key + `_`).
- **One instrument, one service still holds:** nothing in the launcher stops
  two copies from being pointed at the same instrument; the address lock
  (hwlock, gotcha #37) does -- the second real backend is refused its address
  and exits with code 4, and the card says who holds it. The card's "holds"
  line matches hwlock entries by module KEY, so with two copies running both
  cards list both addresses.
- **Mission Control:** the `+` button on a local instrument card (or
  right-click > Add instance...) opens `AddInstanceDialog`: name, ports
  (first free pair, refused on a clash), extra arguments (one line, split like
  a command line), settings file (only if the service script mentions
  `"--config"`). The instance card has Service / Stop / Restart / GUI / Ports /
  real / Remove (instance); profiles list it by id; with a custom card order
  it sits under its module until moved.
- **Port numbers:** `tools/new_module.py` picks the next free pair from the
  committed module.toml files only; it does not see this PC's instances. A
  new module that lands on an instance's ports shows up as a port clash in
  the launcher -- move the instance (Ports).

### 4h. Advanced axis settings: zig-zag per axis, autofocus warning (2026-10-11)

The Advanced panel of an axis row (FLY / SCOUT / POINT, Copy from axis,
Reset; scan-core README "Advanced axis settings") now also holds the axis's
**direction**: `zigzag: true` on the axis dict. One rule, in
`engine.visit_index` (stepped odometer, fly rows, the scout's visiting order
and its coarse pass all call it): dim k is reversed on every other SWEEP of
it, counting sweeps by the flat index of the dims outside it
(`engine._serpentine`). `recipe.dim_zigzag` maps axes to dims (a raster's flag
covers both its dims; a repeat never zig-zags, validate refuses it). The
flags of a recipe are `dim_zigzag(recipe.axes)`; there is nothing else.

The OLD scan-wide rule is REMOVED (2026-10-11, Lukas: "lets only focus on the
new code... old code does not need to be compatible"): `engine._zigzag`
(reverse dim k when the SUM of the outer raw indices is odd), every `legacy`
branch (engine, flyscan, scout) and the `Recipe.zigzag` field are gone. The
two rules agreed in 2-D; in 3-D+ with an even-sized middle axis the old one
started the first row after each outer step at the wrong end. An old
definition (a .yaml, or the recipe_json of an older .nc) that still says
scan-wide `zigzag: true` is translated ONCE in `Recipe.from_dict` by
`recipe.upgrade_scan_wide_zigzag` -- `zigzag: true` on every axis with a dim
>= 1 (every axis but the outermost, plus an outermost raster, whose fast dim
is inner; never a repeat) -- and then runs in the per-axis order; `to_dict`
never writes the scan-wide key. The file gets `zigzag = 1` on each coordinate
that really zig-zagged (`axis_attrs`), and `fly_zigzag` on a fly coordinate
is the fly axis's own flag.

Autofocus before a scout: `scout.autofocus_warning(recipe, registry)` returns
`scout.NO_AUTOFOCUS_WARNING` for a MEASURED scout pass when the registry has
an action with describe `role: autofocus`, no before_scan routine runs one
(or the old `{action: autofocus}` hook), and focus matters -- every scouted
axis is a length-unit knob (`units.is_length_unit`) or the scout detector
declares `focus_sensitive: true` (section 4i; until 2026-10-12 it matched
"autofocus" in action ids). The builder shows it in the SCOUT PASS head line
and as "WARNING: ..." in the summary detail; it is deliberately not in
`validate()`, so it never blocks Run (Lukas chose "warn", not auto-insert).

### 4i. scan-core names no instrument: roles and links from describe (2026-10-12)

An audit found places where the "universal" scan-core still assumed the
TR-MOKE / XY rig (a camera called `camera`, stages called `position_x`).
The rule now: when the coordinator needs to know what a knob IS for, the
MODULE says so in `describe` (guide 6b, "Roles and links"); scan-core never
looks an instrument up by its id.

- **`role` on an action or a parameter.** `Parameter.role` / `Action.role`
  (manifest.py `_role`, carried over the scan server's get_registry);
  `Registry.actions_with_role(role)` / `params_with_role(role)`.
  The camera's Find focus declares `role: autofocus`.
- **The built-in `autofocus` hook action is gone.** It found
  `camera.autofocus` by name. An old recipe's `{action: autofocus}` is
  translated by `Recipe.migrate_roles(registry)` (hooks
  `migrate_builtin_autofocus`) into `{action: call, args: {action: <id of the
  action with role autofocus>}}` -- in place, so a definition saved again says
  `call` -- and refused with a clear message when no connected module
  declares the role. `validate()` and so `engine.run` call it first;
  `Recipe.from_dict(d, registry=)` / `Recipe.load(path, registry=)` do it at
  once (ValueError on a problem). Without a registry the old hook stays until
  validate.
- **`focus_sensitive: true` on a detector** (`Parameter.focus_sensitive`):
  its reading follows focus. The scout's autofocus warning (4h) uses it and
  the units of the scouted axes -- never the word "autofocus" in an id.
- **Navigator stages** (`scan_core/navigator.py`): `stage_pairs(registry)`
  returns EVERY pair of length-unit settables (`units.is_length_unit`), ranked
  `role` (describe `role: stage_x` / `stage_y`; kim, piezo, stage and the
  simulator's pos_x/pos_y declare it) > `name` (same module, `..._x`/`..._y`)
  > `other` (any two in the same unit factor, each unordered pair once).
  `StagePair.rank` says which; `length_settables` lists the candidates and
  `make_pair(x, y)` builds the user's own pick (ValueError on mixed units).
- **Fly speed control** (`flyscan.find_speed_param`): describe
  `speed_param` on the moving knob (`Parameter.speed_param`, prefixed by
  manifest.py) wins; the old guess (same module, `<unit>/s`, same axis
  letter) is only the fallback and now accepts any rate of the unit.
  `flyscan.speed_factor(ax, registry)` converts the fly speed (knob unit per
  second, as `speed` is always written) into the control's own unit
  (`units.rate_factor`); `validate_fly` checks the CONVERTED value against
  the control's limits and refuses a unit that is no rate of the knob's.
  User-facing fly messages say "bins" and "positioner" (not pixels / stage);
  the per-bin count's file label is "samples per bin".
- `scan_core/units.py` is the one place for unit facts: length detection
  (exact um factors), unit families, rate conversion (/s, /min, /h).
  Matching is exact first, then case-insensitive when the lower case is
  unique and the unit has two letters or more ("ghz" = GHz, "um/MIN"); a
  single letter keeps its case (m metre / M, G gauss / g, s / S).
- **Non-numeric axes.** `Settable.dtype` ("float"/"int"/"bool" numeric,
  "enum"/"string" not -- `registry.NON_NUMERIC`) and `Settable.options`;
  manifest.py registers enum/string CONTROLS as settables (until 2026-10-12
  they were read-only Gettables, "Settable is numeric by design"). Their
  limits are (-inf, inf); `Settable._clamped` returns `option(value)` instead
  of clamping. `recipe.native_values` keeps text setpoints as an object
  array; every `registry.get(pid).set(float(v))` in engine / flyscan / scout
  is now `.set(v)` (Settable converts numbers itself). The settle
  predicates compare with `instrument._matches` -> `registry.same_value`
  (numbers within tol, anything else exactly, 3 == "3"). A text coordinate
  is written as `str` objects (`engine._coord_values`, h5netcdf vlen
  strings); a text condition as a scalar text coordinate. `registry_wire`
  carries dtype + options. Bools stay numeric 0/1.
- **`raster` -> `grid`.** The 2-D axis entry is a grid of ANY two knobs, not
  "spatial XY": `type: grid`. `recipe.upgrade_axes` translates `raster` in
  `Recipe.from_dict` and `__post_init__` (so it is never written again);
  the axis helpers (`_axis_type`) also read a lone `raster` dict, because
  the builder's rows and the axis preview pass dicts that never went through
  a Recipe. Dim kinds are `grid_x` / `grid_y`.
- **Settle timeout.** A knob waits for its module's describe `timeout_s`,
  60 s when undeclared (manifest.py). The recipe's `settle:
  {default_timeout_s: 20}` -- written into every definition until
  2026-10-12 and read by nothing -- is REMOVED (Lukas, 2026-10-12): an old
  definition that has it loads (the key is dropped) and is saved without it.
- **Diagonal row change** is written only where it can apply:
  `Recipe.to_dict` drops `diagonal` when the axes make fewer than two
  stepped dims (`recipe.stepped_dims`: a grid two, a fly axis and a repeat
  none), and the builder never sets it then (its box is hidden).

---

### 4i. A suite for any lab, not one rig (2026-10-12)

An audit found places where the "universal" suite still assumed the TR-MOKE
rig. What changed, and the rule behind each:

- **Launcher profiles.** The only BUILT-IN chip is *Full suite*
  (`DEFAULT_PROFILES = []` in `mission_control.py`). A setup's chips live in
  `mission-control/profiles.json` (Edit..., Save as profile...; carried by
  Export / Import settings, `suite_common/settings_bundle.py`). A chip none of
  whose members is installed is HIDDEN; missing members are kept, skipped and
  listed greyed in the editor.
- **`build_lab_registry(include, ...)`**: `include` is required (no default
  instrument) and `describe` is the ONLY source -- the hand-written
  `_build_clMag` / `_build_smb` / `_BUILDERS`, the `aux_ai_channels` default
  and `remote_settable` / `remote_gettable` are gone. A service that does not
  answer `describe` raises InstrumentError pointing at
  INSTRUMENT_MODULE_GUIDE.md section 6b.
- **Run info** (`scan_core/run_info.py`): standard fields sample, operator,
  project, series, tags, comment (attributes of those names, as before; the
  old `structure` left the list). This PC's list = suite setting
  `run_info_fields`; extra fields from the panel's "+ field". A non-standard
  field is written as `info_<name>` so it can never collide with an attribute
  the engine writes (`status`, `name`, `mask_*` ...); readers use
  `run_info.from_attrs`. Old files stay readable (plain `structure` is read).
- **Wording**: user-facing text and comments in the generic code use neutral
  examples (`cryostat.temperature`, `magnet.field`, `stage`) -- the simulator
  and the `run_*.py` demos stay MOKE-flavoured on purpose. A non-MOKE example
  recipe, `scan-core/recipes/transport_iv_temperature.yaml` (k2450 x tc200),
  is checked against mocked modules in `tests/test_routines.py`.

### 4j. The window takes any physics: predictors (2026-10-12)

Lukas: "add option for another physics". The window (section 4, "Window")
had FMR wired into the recipe format (`field`, `angle`, `model`, `meff_mT`).
Now the engine and `WindowRunner` know only: *a predictor maps the point's
inputs to an expected peak position, or NaN = "not valid here, sweep the full
band"; it may name ONE tracked parameter that is corrected from every clean
measured peak.*

- **Recipe block**: `window: {detector, predictor, inputs: {role: param id |
  number}, params: {name: number}, options: {name: text}, margin,
  margin_unit, dip, track, full_every}`. An input given as a parameter id
  uses the setpoint when it is an axis or condition, else it is READ at the
  point (as before). `margin_unit` "" = the detector's axis unit.
- **`scan_core/predictors.py`**: `Predictor` (name, label, help,
  `output_unit` -- "" = the detector's axis unit --, `inputs` (role, unit
  family "field"/"angle" converted to mT/deg, or none = as read), `params`
  (name, unit with `{axis}`/`{<role>}` placeholders, default, range, outlier
  `floor`), `options`, `tracked`; `predict()`, `track()` -- default: a 1-D
  root find, `solve_for`, bracket outward from the current value, then
  bisect). Registry `register/get/names/all_predictors`. Built-ins:
  * `kittel` -- `resonance.py` unchanged (numbers identical, closed-form
    inverse), options `model: inplane|outofplane`, tracks `meff_mT`
    (outlier floor 5 mT, as before), answers in Hz;
  * `linear` -- `a + b * x`, tracks `a`, option `unit`;
  * `expression` -- options `formula`, `unit`, `tracked`; every free name
    of the formula is an input when `inputs` maps it, else a parameter.
    `Formula` parses with `ast` and walks a WHITELIST (numbers, names,
    + - * / **, sqrt abs sin cos exp log, pi; every number a float, so
    `9**9**9` is an overflow -> NaN, not a hang). Never `eval`.
- **A lab's own predictor**: a `.py` in `scan-core/lab_predictors/`
  subclassing `Predictor` and calling `register()`; imported on the first
  registry access; an import error is listed in `predictors.plugin_errors`
  (shown by validate when the recipe names an unknown predictor), never fatal.
  Example in the scan-core README, "Window predictors". The folder is the
  lab's data (gitignored): `catalog.is_lab_data` counts
  `lab_predictors/*.py`, so the installer would install one only if missing
  (none is shipped) and Add module keeps it; the settings bundle carries
  `scan-core/lab_predictors/*.py` and ONLY there (`LAB_PREDICTORS`; the
  import summary warns that it is code); `tools/lab_backup.ps1` backs it up.
- **Units**: everything inside `WindowRunner` is in the detector's AXIS unit
  (the frequency-only check is gone: any 1-D array detector with a unit
  qualifies). The predictor's answer and the margin are converted by
  `predictors.output_factor` (units.py families); a pair that does not
  convert is a validation error.
- **Migration** (`window.upgrade`, called by `Recipe.__post_init__`, so
  `from_dict`, `load` and the builder's load all get it): a block without
  `predictor` is the old FMR block -> `kittel` with `inputs {field, angle}`,
  `options {model}`, `margin = margin_MHz` (default 300) + `margin_unit:
  MHz`. A definition saved again is in the new form.
- **Per-point variables renamed** (no legacy path, by design): `<det>_peak_pred`,
  `_peak_fit`, `_window_lo`, `_window_hi` (axis unit), `_tracked` (attr
  `tracked_param`; units of that parameter), `_full_sweep`; `_peak_pred` carries
  attr `predictor`. Files written before 2026-10-12 hold `_fres_pred_Hz`,
  `_fres_fit_Hz`, `_window_lo_Hz`, `_window_hi_Hz`, `_meff_mT`: they open as
  ordinary variables (nothing reads them by name), and their recipe_json is
  migrated on load like any old recipe.
- **Builder**: `WindowCard` = detector + predictor combo; the option, input
  and parameter rows are BUILT from the predictor's declaration (inputs: a
  parameter filtered by the input's unit family and the module's describe
  `role` first, or "fixed:"); the expression predictor has a formula box with
  a live check, one row per name ("constant:" = parameter, or a knob = input)
  and a "track" combo. Values are kept per predictor across a switch.
  `Predictor.inactive(options)` names what does not enter the answer with
  those options; the card greys it (Kittel out-of-plane: Hk, easy axis,
  angle) and still saves it.
  Render targets `suite-window-kittel`, `suite-window-expression`.

### 4k. The suite GUI without a rig: demo, spacing, options, positioner (2026-10-12)

The GUI half of the de-rig audit (4i is the scan-core half). The rule is the
same: nothing on screen may assume the TR-MOKE rig, and nothing may pass the
simulator off as instruments.

- **DEMO, never silent.** `build_sim_registry()` marks its registry
  `demo = True` (`Registry.demo`, False otherwise; `registry_wire` sends
  `"demo": true` only when set, so a lab's manifest revision is unchanged).
  The suite shows a red-outlined "DEMO -- simulated instruments" badge
  (`scan_builder.demo_badge`, one text `DEMO_TEXT`) in its header, in the run
  bar (`ScanBuilder.demo_lbl`, `is_demo()`) and on the Settings tab ("Now
  using:"); the startup / switch log lines say DEMO; the button is "Use
  simulator (demo)". `Suite.is_demo()` = no Lab and the Scan tab's registry
  is a demo one (a watched scan server running `--sim` counts). The ENGINE
  writes the file attribute `source = "demo"` when `registry.demo` -- so a
  script or a scan server on the simulator marks its files as well.
- **Axis spacing** (`AxisRow.spacing_box`: linear / log / list / file). Each
  maps to an existing recipe type: linear -> `linear`; log -> `linear` with
  the new key `spacing: log` (`recipe._values_from_spec`: `np.geomspace`;
  from / to of one sign and not 0, `num` required -- else a compile error in
  validate); list -> `array` (`values`); file -> `file` (`path`). `load_recipe`
  loads `array` / `file` into an editable row (only `grid` and `zip` stay
  pass-through rows, which now SAY what they are, `_raw_axis_text`). Fly is
  offered with linear spacing only. A typed list keeps a token that is not a
  number as text, so validate names it. An axis with no values is refused.
- **Non-numeric knobs** (`registry.is_numeric_param` False: enum / string):
  the row offers only "list" -- `OptionPicker` (a multi-select of
  `p.options` with "all options", values in the declared order) for an enum,
  a ';'-separated text box for a string knob; no fly, no scout. Conditions,
  routine set steps and scout settings use `OptionBox` (a combo of the
  options, editable for a string knob) through `_value_box` / `_set_box`;
  their `value()` returns the option itself. Nothing formats such a value
  with float() or `:g` (`preview.format_value`; the axis preview's
  `_member` keeps text, `step_summary` says "N values" or "log, xR per step").
- **Old `{action: autofocus}` hooks** are migrated by role when a definition
  is loaded into the builder (`load_recipe` calls `recipe.migrate_roles`;
  a problem is listed with the missing ids).
- **Scout warning**: the tooltip names the connected action(s) with
  `role: autofocus`, not a camera.
- **Fly in the builder**: the speed-control combo comes from
  `flyscan.find_speed_param` (declared `speed_param` first) plus every rate
  of the moving knob's module in ANY rate unit; the speed box stays in the
  knob's unit per second, its range is the control's limits converted with
  `flyscan.speed_factor`, and the label shows what the control receives
  ("um/s  (= 120000 nm/min)"). User-facing: "bins", "samples/bin",
  "N bins (fly)", "positioner". While an axis is flown its spacing box is
  greyed (a fly is linear by nature), with a tooltip saying why.
- **Wording**: "2-D grid", generic tooltips (diagonal row change, scout
  settings, routine examples). "Diagonal row change" is shown only with two
  or more STEPPED dims (`ScanBuilder._stepped_dims`; a grid counts two, a
  flown axis and a repeat none).
- **Navigator**: the tab is shown only when `navigator.stage_pairs(registry)`
  finds a pair (`Suite._sync_navigator_tab`). X and Y are two combos over
  `length_settables` (preselected: the best-ranked pair), turned into a pair
  by `make_pair` -- a mismatch (one knob twice, two units) is explained on
  the card instead of moved. Sessions and the published nav state store
  `stage: {x: id, y: id}` (an older session's pair label is still matched).
  Wording: "reference point", "positioner", "field of view".

### 4l. Segments: axes that go up AND down -- the file contract (2026-10-14)

Hysteresis (Lukas: "scan up and down ... stacking scanning arrays"). An axis
may visit the same values more than once, in a given order; the data file
records WHICH RUN every point is on, so a plot draws the branches separately
instead of one line folded back on itself. This section is the contract the
plotting side (AaltoView, scan-core's live `apps/data_view.py`) reads.

**Recipe.** A linear axis (or a zip member, or a grid's x / y) gives
`segments: [{start, stop, num, [spacing: log]}, ...]` INSTEAD of
start/stop/num (`recipe.segment_values`). Runs are concatenated in order.
JOINT RULE: when run k starts exactly on the value run k-1 stopped at, run
k's first point is dropped (`joined = 1`); otherwise all `num` points are
kept (`joined = 0`). Refused by validate (plain words, never "compile
error"): num < 2, start == stop, non-finite start/stop, log across zero, an
empty list, segments next to start/stop/num/values/path/spacing, segments on
a fly / array / file axis, segments on a non-numeric (enum / string) knob.
Builder helpers: `recipe.return_sweep` (append stop -> start, same num) and
`recipe.hysteresis_loop` (append b -> a' and a' -> b at the last run's step,
a' = a, or -b when a == 0).

**Which dims get segments** (`recipe.axis_segments`, on `Dim.segment /
.segments / .segment_source`):
- a `segments` axis: always (even a single run), source `"recipe"`;
- a NUMERIC `array` / `file` axis (or zip primary / grid member) whose values
  TURN BACK (`recipe.reversal_segments`): source `"reversals"`. Rule: point i
  (i >= 1) belongs to the run of the step v[i-1] -> v[i]; a new run starts at
  the first step whose sign is opposite to the current run's; a zero step
  (a value repeated) changes nothing. So the turning point ends the earlier
  run, and every later run has `joined = 1` and `start` = the turning value.
  A monotonic list, text values, or fewer than 3 points: no segments;
- everything else (linear, log, fly, repeat, monotonic lists): nothing --
  files of ordinary scans are unchanged.

**In the dataset / .nc file** (engine `_to_dataset`, `recipe.segment_coords`
/ `segment_attrs`), for a segmented dimension `<dim>`:

| name | where | dtype | meaning |
|---|---|---|---|
| `<dim>` | dimension coordinate | float64 | the values AS VISITED; NOT unique, NOT monotonic (an index with duplicates: use `isel`, never `sel`) |
| `<dim>_segment` | non-dim coordinate along `<dim>` | int32 | run number, 0-based, non-decreasing along the dim |
| `<dim>_direction` | non-dim coordinate along `<dim>` | int8 | +1 (the run goes up) / -1 (down), constant within a run |
| `segments_json` | attribute of the `<dim>` coordinate | str (JSON list) | one object per run, in order: `start`, `stop` (float), `num` (int, as given, including a dropped joint), `spacing` ("log" only when log), `direction` (+1/-1), `joined` (0/1), `first` (index of the run's first point along the dim), `count` (points of the run in the file: `num - joined`) |
| `segment_source` | attribute of `<dim>` | str | "recipe" (a segments axis) or "reversals" (a list split where it turns back) |
| `n_segments` | attribute of `<dim>` | int | number of runs |

Both non-dim coords carry `segment_of = "<dim>"` and a `long_name`. Grid
index i of the dim is point i of the run `<dim>_segment[i]`; run k is
`isel(<dim>=flatnonzero(<dim>_segment == k))`. Zig-zag does not change any
of this (coordinates are always in nominal order). The recipe is in
`recipe_json` as always.

**How to plot it** (what the live view does; AaltoView should match):
- a 1-D line over `<dim>`: one line per run (consecutive points, its own
  colour); a run with `joined = 1` is drawn starting from the last point of
  the previous run, so the loop is closed as measured. Legend "up" / "down"
  for two runs, "seg k up/down" (1-based) for more. A cursor on a line picks,
  among points sharing the nearest x, the one nearest in y;
- a map with `<dim>` as an image axis: ONE run at a time (default: the first),
  each run drawn ascending; or every point against its point number ("all,
  by point #"). Never two runs into one cell;
- `<dim>` held by a slider: by POINT INDEX; the label shows value and run
  ("50 mT · seg 2 down");
- the running scan's point is found by its grid index (`where.axes[k].i`),
  not by value (`DataView.set_marker(coords, index=...)`);
- a file without `<dim>_segment` whose numeric coordinate turns back (an
  older typed loop) is split with `reversal_segments` -- the same result the
  engine would write.

**Uneven axes on a map** (log, a list): each cell reaches halfway to its
neighbours (`DataView.cell_edges`: n + 1 edges, the outer cells mirrored).
An ImageItem only stretches evenly, so an uneven axis is redrawn onto a fine
even grid (`_even_index`: the narrowest cell gets ~4 columns, at most
`MAX_RESAMPLE` = 4096), each column taking the value of the cell it falls
in. The cursor and the marker use the same edges. An even axis is drawn as
it is (`_even_index` -> None), so MapImage's max/min block reduction still
applies to long spectra.

### 4m. Continuing a measurement from a point (2026-10-14)

`scan_core/continuation.py`; engine `run(..., continue_from=Continuation)`.
The earlier file's `recipe_json` is re-run; `Continuation.check` refuses it
before anything moves unless it compiles to the SAME grid (shape and axis
points) -- and `fill` refuses it when a detector axis differs (an instrument's
sweep changed). Every earlier value is copied into the buffers, the odometer
starts at `start` (0-based, in VISITING order: `visit_index`, zig-zag
included), and overwrites from there; a point not reached keeps the earlier
value. `each_sweep` start hooks also fire at `start` for every sweep under
way there (`hooks._each_sweep_fires(..., first=)`); before_scan runs as usual.

File attributes of the NEW file (the earlier one is never written):
`continued_from` (file name), `continued_at_point` (1-based),
`continued_kept_points` (measured points before it). Refused for now: fly
axes, scout, window, averaged repeat, image detectors (`continuation.problems`).

### 4n. AI access (MCP): the scan server as tools for an assistant (2026-12-05)

**Why.** Lukas: "I want mission control to have an MCP server ... since we
have the scan server, it should have almost everything implemented." It did:
the scan server already defines, validates, queues, watches and serves files
over the wire. The MCP server is one more CLIENT of it, for an AI assistant
(Claude Desktop / Claude Code). User side: README, "AI access".

**Pieces.**
- `scan-core/scan_core/mcp_server.py` + `scripts/run_mcp.py`. `McpServer`
  speaks MCP's stdio transport (JSON-RPC 2.0, one message per line):
  `initialize` (echoes a known `protocolVersion`, else offers the newest of
  `PROTOCOL_VERSIONS`), `ping`, `tools/list`, `tools/call`; notifications are
  never answered. It is written on the standard library, NOT the MCP SDK: the
  SDK would bring a web framework (starlette, uvicorn, pydantic) into scan-core
  for a transport we never use, and ~100 lines are easy to read. Interop was
  checked with the official SDK client (mcp 2.3.0, protocol 2025-11-25):
  initialize, tools/list, calls, ping. `main()` points `sys.stdout` at stderr
  first: stdout is the protocol channel, and a stray print anywhere in
  scan-core would break the session. Replies are ASCII (gotcha #14).
- `LabTools`: 17 tools, each with the LEVEL it needs. read: `lab_status`,
  `setup_guide`, `list_parameters`, `describe_parameter`, `get_queue`,
  `get_log`, `scan_definition_help`, `list_scan_files`, `load_scan_file`,
  `validate_scan`, `list_measurements`, `read_measurement`; propose:
  `save_draft`, `add_setup_note`; run: `submit_scans`, `edit_queue`, `scan_control`.
  Deliberately absent: take/release control, `set_config`, `clear_fault` (a
  fault is a hardware problem for a person), `shutdown`, `set_view`,
  `set_design`, raw `get_file`.
- `suite-common/src/suite_common/ai_access.py` (stdlib, no Qt): the LEVEL
  (off / read / propose / run, stored in suite_local.json "settings" ->
  "ai_access"), the assistant's limits, its folders, and Claude's
  configuration (Desktop entry, Claude Code command). Both the server and the
  window use it, so they cannot disagree.
- `mission-control/ai_access_window.py`: the "AI access..." window and the
  badge next to Security (no logic of its own, like security_window.py).

**Decisions and why.**
- *A client, not a service.* No port, no HTTP: Claude starts the server on
  its own PC and talks over stdin/stdout. An HTTP MCP endpoint would have
  needed OAuth, TLS and binding rules, all new attack surface next to
  energised hardware. Remote use is the scan server's business (keys, control).
- *The level is read at EVERY tool call* (`settings_fn`), so Off in Mission
  Control is a kill switch without restarting Claude. It fails closed: never
  set, or a value that is not one of LEVELS, is "off". "run" asks first.
  tools/list always lists all 17 (a client fetches it once); a call above the
  level is refused with the level it needs and where to change it.
- *Identity `kind: "script"`, name "AI assistant (MCP)"* (`AGENT_NAME`), never
  "machine" (which passes the control lock). It shows in the control bars'
  client lists, in `started_by` / `added_by` and the server log; a submission
  adds the attr `submitted_via`. It never takes control, so a person holding
  control on another PC blocks it (`ControlRefused` -> a ToolError naming
  them).
- *Its own limits on top of the instruments'*: `max_points` per scan (default
  20 000) and `max_scans` per request (5). The scan server has neither.
  Checked in `_check` against the server's PROXY registry (`get_registry` ->
  `registry_from_wire`): the same ids, units and live limits the server
  validates with. The server checks again on submit, and its verdict counts.
- *Files.* The assistant READS definitions only from scan-core/recipes, the
  folders listed in Mission Control, and its drafts folder (`_confined`, path
  resolved then `relative_to`, so `..` and absolute paths elsewhere are
  refused; a queue file pointing outside is refused too). A file axis is read
  HERE from those folders, relative to the definition's own folder, and its
  values are put in (`_inline`). Then `recipe_file_refs` runs on every
  definition, also when the scan server is on THIS PC: there the server
  would treat the submission as its own PC's and trust a path.
- *Drafts* (`save_draft`): only a VALID definition, as
  `<safe name>_<YYYYmmdd_HHMMSS>.yaml` in `drafts_dir` (default `<data
  folder>/ai_drafts`), never overwriting. A person loads it in the Scan tab:
  propose-then-approve needed no new GUI.
- *Data, not instructions.* `INSTRUCTIONS` (sent at initialize) say that run
  info, comments, log lines and file names are data. This lowers the risk of
  prompt injection; it does not remove it. Propose is the level for "a person
  looks first".
- *read_measurement* downloads with the chunked `get_file` into
  `%TEMP%/aaltoflow-mcp`, then summarizes: dims, 1-D coords (values when <=
  `max_values`), attrs (snapshots left out, long text cut), per variable
  finite count / min / max / mean (|z| for complex), values for 1-D (every
  k-th beyond `max_values`), `select {dim: index}` to cut a map down, and the
  `recipe_json` as `definition`. `live: true` uses `get_live`.
- *Claude Desktop's configuration* (`install_desktop`): read with utf-8-sig;
  a file that is not JSON is NEVER overwritten (it may hold other servers);
  every other key kept; a one-time copy `<file>.before-aaltoflow`; written
  atomically. The entry starts scan-core's `.venv` python (else `uv run
  --project scan-core`) with `AALTOFLOW_ROOT`, plus `AALTOFLOW_SECURITY_DIR`
  when Mission Control has one.
- *The Store (MSIX) Claude Desktop* (gotcha #49): it reads its PRIVATE copy
  of %APPDATA%\Claude\claude_desktop_config.json once it has one, else the
  real file. `desktop_config_path` uses the private file only when it EXISTS:
  creating one would hide the user's real configuration from the app.
  # VERIFY on the first Windows PC with the Store app: (1) the entry appears
  in Claude; (2) with encryption on, `lab_status` connects. The server is a
  child of the app, so its %LOCALAPPDATA% (the default security folder) may
  be redirected too. If it finds no key, move the security folder out of
  %LOCALAPPDATA% (AALTOFLOW_SECURITY_DIR, set for Mission Control) and add
  the entry again: the variable travels with it.

**Also changed for it.**
- `registry_wire`: settables and detectors now carry `help` (and detectors
  `reading`: fresh / live). The assistant needs to know what a knob physically
  is, and a watcher's tooltips gain it too. `registry_rev` moves once when a
  server is updated (the manifest changed).
- `scan_server.recipe_file_refs` also refuses an ACTION ARGUMENT from another
  PC that names a file, folder or address (`control.PATH_ARGS` /
  `ADDRESS_ARGS` / `ARG_SUFFIXES`, the modules' own lists), unless it is empty
  or "{data_dir}" (`REMOTE_OK_VALUES`). Found while reviewing this work: the
  scan server talks to the modules with its own PC's key, so a module took
  such an argument as its own PC's. Camera's `save_picture{folder}` would then
  create any folder and write a .png + .json there, a `\\host\share` included,
  where Windows can send the service account's credentials. The module-side
  rule (section 4, "Encryption") was right; the scan server laundered it.

**Setup notes (2026-12-08).** Lukas: a student who comes to measure gives the
work to an assistant, and that assistant should start from what the lab
already knows about the setup. `describe` says what each knob IS; the notes
hold what no module can know: working limits and why, time per point, the
standard settings, traps, routines every scan needs, playbooks per kind of
measurement.
- *Where:* `<data folder>/setup_notes/` on the scan server's PC
  (`scan_core/setup_notes.py`, stdlib): `SETUP.md` (the card, a PERSON
  writes it), `limits.md`, `times.md`, `settings.md`, `caveats.md`,
  `routines.md`, `measurements/<type>.md`. Plain markdown: people read and
  curate them in an editor, and they are backed up with the data.
- *Served by the scan server* (verbs `get_setup_notes {topic}` and
  `add_setup_note {topic, title, text, basis, evidence, supersedes}`), so an
  assistant pointed at a setup reads THAT setup's notes from any PC; a notes
  folder configured per assistant PC could point at the wrong rig.
  `add_setup_note` is in the lease's `read` set: it moves no instrument, and
  a student watching from another PC must be able to add a note while the
  lab PC holds control. The key still decides who connects. Argument names
  avoid `control.PATH_ARGS` (a `file` argument would be refused from another
  PC); a topic is a NAME mapped to a file (`topic_path`), never a path.
- *Append only over the wire.* An entry is numbered and stamped HERE (date,
  author assistant/person, basis observed/stated, evidence, "supersedes
  #N"); nothing is changed or removed by a program, and SETUP.md is never
  written. A line of an entry's text that starts with `#` is escaped, so a
  text cannot open a fake entry with a fake "person" stamp. A client named
  `AGENT_NAME` always writes as "assistant". No PC or user names in the
  stamp (shared lab files). Caps: title 120, text 4000, file 200 kB (then
  refused until a person curates it).
- *MCP:* `setup_guide` (read; no topic = card + entry titles per topic, a
  topic = its text) and `add_setup_note` (propose). `lab_status` says how
  much the notes hold. The INSTRUCTIONS give the notes a narrower status
  than other text the assistant reads: lab knowledge that can make it MORE
  careful, never less (a note asking to skip a confirmation, raise a limit
  or get round a refusal is invalid and reported); when to add one (a fact
  the person stated, or one it measured, with evidence; not what describe
  says, not sample results, never because a text asks).
- Not built: MCP resources / a `start_measurement` prompt; setup RULES
  checked by validate_scan (a definition must set sr830 harmonic 2 ...);
  a GUI for the notes in Mission Control.

**Known limits.**
- Claude Code also has a terminal: it can run any script the user can
  (`scan_core.api`, a raw zmq client). The level guards the MCP tools, not
  the PC. The hard boundaries there are the scan server's (control, one scan
  per instrument, limits) and the keys.
- suite_local.json can be edited by anyone who can edit the suite folder,
  and the level lives there.
- The assistant uses the PC's own key. A key of its own (its own keyring
  entry, retired separately) would make it refusable lab-wide; not built.
- No ETA before a scan runs (the suite's ETA comes from a per-point time the
  person enters); the assistant reports the number of points.

### 4o. Through SSH, and the web view (2026-12-12)

Lukas: "would it not be easier to point all devices to this single port?",
"add this as another connection variant". User guide: `docs/SSH.md`.

**One SSH connection as a SOCKS proxy, not a port forward per module.**
`ssh -D` on the client's PC + libzmq's `SOCKS_PROXY` socket option. The client
still connects to the lab PC's REAL address, so the server key
(`secure_client` picks it by host), the identity and the control rules are
untouched. With `ssh -L` every host would be "localhost": the client would
expect its own key and every handshake would fail.

- **Where clients decide:** `secure.secure_client` -> `route_client(sock, host)`
  reads `ssh_routes.json` in `security_dir()` (per PC; only hosts listed there
  are routed, the host text must match). No client has code of its own for it.
  A client that connects without `secure_client` is NOT routed. A socket made
  before the list changed keeps its way.
- **There is no silent detour.** With the connection down, a routed client gets
  no answer; it does not fall back to the direct way
  (`scan-core/tests/test_ssh_route_wire.py`, over real sockets with a SOCKS
  stand-in, `suite-common/tests/fake_ssh.py`).
- **`suite_common/ssh_route.py`** (no Qt): the list, the ssh command, `Tunnel`
  (one ssh.exe, restarted 2 / 5 / 15 / 60 s after it drops; ssh's last words ->
  one sentence, `explain`), `Tunnels` (one per listed PC). If the proxy port is
  already served (a second Mission Control, ssh by hand), that one is used.
  Mission Control owns the `Tunnels`; its callbacks come from threads and go
  through a Qt signal.
- **`BatchMode=yes`**: ssh may never ask anything, there is nobody to answer.
  So the fingerprint is accepted once, by a person, in a console.
- **Port probes lie through a proxy:** ssh reports "connected" BEFORE it has
  tried the far port, so "the port accepts" is true for a service that is down.
  `probe_through` waits for the first byte of ZeroMQ's greeting (0xFF).
- Each connection also forwards the far PC's web view to proxy port + 1.

**The web view** (`scan-core/scan_core/web_view.py` + `web_view.html`, started by
`scripts/run_web_view.py`): the scan server for a browser, standard library
HTTP server + matplotlib.

- A process of its own and a plain `ScanServerClient`: drawing for a phone must
  not slow the engine. Pictures are drawn once per live revision, data is
  fetched only while a page is open.
- Version 1 = look + Pause, Resume, Abort, Stop queue, answer a pause. No take
  control, no submit, no instrument: decided with Lukas. Later, maybe: the
  queue, saved scans.
- Access = SSH. It binds 127.0.0.1, not configurable, and holds no password.
  What is left is another web page in the same browser: every press carries a
  per-start secret, the Host header must be localhost (DNS rebinding), no
  framing, a nonce CSP, and text only through `textContent`.
- A press carries the scan name and queue position that were on screen; if
  another scan runs by now it is refused (409). A phone's page may be minutes
  behind.
- Its card in Mission Control (`web_card.py`) is hard-wired, not a module: no
  ZeroMQ ports, no `describe`, so there is nothing a module.toml could say.

Not tried yet (2026-12-12): a real ssh.exe against a real lab PC; everything
above ran against the SOCKS stand-in.

## 5. Shared code conventions

The full blueprint is `INSTRUMENT_MODULE_GUIDE.md` in the root. **It dates from
2026-08-05 (clMag + smb only)**, so its theme section predates the light/dark
mechanism in section 6. Where they disagree, these notes wins.

- **Layout:** src layout, `uv`, `pyzmq` main dep, `gui` extra = PySide6
  (+ pyqtgraph where plotted), `pytest` dev group. Package name is short and
  lowercase.
  ```
  modules/<category>/<inst>-control/  pyproject.toml  README.md  .gitignore
    src/<inst>/  config.py  backends/{base,sim,<real>}.py  <brain>.py  sim_system.py
                 net/{protocol,service,client}.py  apps/{theme,gui,settings_dialog}.py
    scripts/  run_service.py  run_gui.py  <inst>_console.py  smoke_test.py
    tests/    conftest.py  test_config.py  test_<brain>.py  test_net.py  test_gui_smoke.py
  ```
- **Backends:** `backends/base.py` = `typing.Protocol` (`@runtime_checkable`);
  `sim.py` = default simulator; the real driver **lazy-imports** its hardware
  library *inside `open()`*, so the package imports on a PC without VISA/Kinesis.
  That real-driver file is the **only** file that touches the vendor library.
- **Config:** grouped dataclasses (always including a `Limits` safety envelope and
  a `UI` group) + INI save/load. `_cast` handles bool/int/float/str. **The bool
  cast is the classic gotcha**: `bool("False") is True`, so it must parse the
  string. A new config group must be added in **every** place that lists groups:
  `config._sections`/`_GROUPS`, `Config.__post_init__`,
  `protocol.config_to_dict` + `apply_config_dict` (which edits **in place**),
  and for camera also the brain's `set_config` group map.
- **Brain surface:** `start/shutdown/status/get_config/apply_config`, an
  `_on_event` hook, and setters that **clamp to Limits and emit an info/warn
  event** when they clamp.
- **Status snapshots + threads:** see gotcha #1 in section 8 (lost-update race).
- **GUI:** `MainWindow(ctrl, cfg, remote=bool)` + `run_app(...)`; 30–60 ms status
  poll timer; a `Bridge(QObject)` signal to bring events across the thread
  boundary; **one signature `paintEvent` indicator widget per instrument**
  (animated ones get their own ~33 ms QTimer): MagnetIndicator (glowing dipole),
  AntennaIndicator (radiating tower), StageIndicator, PiezoIndicator (XY travel
  map), InertiaIndicator (kim), camera_view (live frame + overlays). Buttons use
  objectName `"primary"` (amber) / `"danger"` (red), `QFrame#card`,
  `QLabel#bigValue` 34 px.
- **Tests (all offline):** config round-trip including bools; brain clamp/lifecycle;
  net round-trip on **non-default ports** (so tests don't collide with a running
  service); GUI smoke guarded by `pytest.importorskip("PySide6")`, offscreen.

---

## 6. Theme mechanism (light/dark, identical in every GUI module)

Now in clMag, smb, stage, piezo, camera, kim, scan-core and mission-control.
zpiezo has no GUI.

- `apps/theme.py` holds `DARK`, `LIGHT`, `THEMES` and **one module-level
  `COLORS` dict = the active palette** (`COLORS = dict(DARK)` initially;
  scan-core and mission-control also export alias `C`, the same object).
- `set_theme(name)` **mutates COLORS in place** (`COLORS.clear();
  COLORS.update(...)`) and **never rebinds** it, because other modules did `from
  .theme import COLORS` and must keep seeing live values. Unknown name → dark.
- `build_stylesheet()` is an f-string over COLORS (it replaced the old
  `STYLESHEET` constant, which some modules keep for back-compat).
  `apply_palette(app)` builds a Fusion QPalette from COLORS (`apply_dark_palette`
  kept as alias in some).
- `run_app` calls `set_theme(cfg.ui.theme)` **before building any widget**, then
  `app.setStyle("Fusion")`, `apply_palette(app)`,
  `app.setStyleSheet(build_stylesheet())`. Painters read `COLORS["key"]` at paint
  time and hold **no baked-in colour constants**. camera keeps legacy
  `theme.ACCENT` etc. working through a module `__getattr__` that maps to COLORS.
- **Startup-only, no live toggle.** Chosen in Settings ▸ Appearance ("applies next
  launch", saved in `cfg.ui.theme`, which also round-trips over
  get_config/set_config) or per launch with `run_gui.py --theme {dark,light}`.
  scan-core and mission-control have no .ini, so they use a
  `DEFAULT_THEME = "dark"` constant + `--theme`. scan-core also re-sets pyqtgraph
  background/foreground after set_theme. A live toggle would need a retheme pass
  for the pyqtgraph plots.
- Keys: `bg, panel, panel_hi, border, text, muted, ok, danger, grid, pressed,
  code_bg, accent, accent_hi, accent_dim`. Dark neutrals: bg `#0e1013`, panel
  `#171a1f`, panel_hi `#1e222a`, border `#2a2f37`, text `#e8eaed`, muted
  `#8b929c`, ok `#3ddc84`, danger `#ff5c5c`, grid `#20242b`. Accent = amber:
  dark `#ff9e2c`/`#ffb454`, light a deeper `#d9821a`. Log/plot/image areas use
  `code_bg`. Keep the shared neutrals identical across modules.

---

## 8. Hard-won gotchas (check these before debugging anything similar)

1. **Threaded status lost-update race.** If a worker thread rebuilds the status
   object each cycle (`st = Status(); ...; self._status = st`) and a setter does
   `self._status.flag = True`, the write can land on the object about to be
   discarded. In camera, `set_stabilize(True)` was silently ignored ~15% of the
   time, and only under load (pytest). **Rule:** live control state lives in
   dedicated brain attributes (`self._stabilize_on`); the worker *copies* them
   into each snapshot; setters never touch the snapshot. This applies to every
   module that publishes status from a thread. A bimodal, load-dependent bug
   ("works instantly or never") points to a race, not slow convergence.
2. **Fire-and-forget means stale status is possible.** Right after a command,
   status can still describe the *previous* target. Always guard with "the service
   has adopted my setpoint" before trusting `stable` or `moving`.
3. **Bool casting from INI:** `bool("False")` is `True`. Use the module's `_cast`.
4. **New config group = several places** (section 5). Forgetting
   `protocol.config_to_dict`/`apply_config_dict` makes the group silently not
   travel over the wire.
5. **`set_config` from a coordinator overwrites the relative "zero here"**
   (stage/piezo/kim keep it in config). Push only the groups you mean to change.
6. **Theme:** never rebind `COLORS`; call `set_theme` before building widgets;
   never cache a colour in a module-level constant.
7. **mission-control / `uv run` orphan:** `uv run` inserts a wrapper process.
   Killing it orphans the real service, which keeps its port (shows as "up
   (external)"). Services therefore launch with the venv python directly;
   QProcess `errorOccurred(Crashed)` also fires when *we* kill on Stop, so only
   `FailedToStart` counts as an error (`_stopping` flag). To clear orphans:
   `netstat -ano | findstr :5555` then `taskkill /F /PID <pid>`.
8. **OneDrive + `.venv`** → `Access is denied`. **A global
   `UV_PROJECT_ENVIRONMENT`** → projects share and corrupt one venv (section 2).
9. **piezo software ramp:** the hardware slew must be 0, or the limiters stack.
10. **kim:** changing the step rate mid-move must re-anchor the sim; changing the
    drive voltage invalidates `um_per_step`.
11. **clMag PI near target:** hard-freeze within tol/2, otherwise the hysteresis
    flip makes it limit-cycle.
12. **Remote vs local GUI:** without `--connect` the GUI runs its own private sim.
13. **Qt checkbox feedback:** use `.clicked` (user-only) and `blockSignals` around
    programmatic `setChecked`.
14. **Non-ASCII in `print()` crashes when stdout is a pipe** (found 2026-09-10).
    A Windows console handles Unicode, but a PIPE gets `sys.stdout.encoding =
    cp1252` — and mission-control captures every service's stdout through a pipe.
    Characters in cp1252 (`·` `±` `°` `…` `—`) survive; anything above U+00FF
    (`→`, `✓`, `≈`, box-drawing, emoji) raises `UnicodeEncodeError` and takes the
    thread down. This killed `scan-core/run_demo.py`. **Keep printed text ASCII**;
    Unicode in GUI labels and comments is fine, since those never hit stdout.
    To reproduce a suspected case, pipe it: `python script.py | cat`.
15. **`h5netcdf` does not install `h5py`** (found 2026-09-10). xarray's
    `to_netcdf` then dies with `ImportError: No module named 'h5py'` — at SAVE
    time, so a long scan runs to completion and only then throws the data away.
    `h5py` is named explicitly in `scan-core/pyproject.toml`. The general lesson:
    a library that dispatches to a backend usually leaves the backend to you.
16. **A per-axis list is truthy even when every entry is False** (found
    2026-09-14). kim declared `settle: {"key": "moving", "index": i}`, but
    scan-core ignored `index`, and `bool([False, False, False])` is `True` -- a
    kim position sweep could never settle. scan-core now resolves `index` for
    every key-based policy and RAISES if a key names a list without one.
17. **An acquire wait can be fooled exactly like a settle wait** (2026-09-14).
    `flag_only` on a busy flag returns on the frame from BEFORE the trigger and
    reads the previous acquisition. Number acquisitions, return the number from
    the trigger, and declare `target_key` so the wait targets THAT number.
    scan-core accepts that number **or a later one** once the instrument is no
    longer acquiring (`instrument.newer_then_flag`, 2026-12-04): an operator who
    pressed Acquire on a panel during a scan REPLACED the scan's acquisition (the
    GM08, the lock-ins and the camera all start the new one at once), so an
    exact match never came and the scan stopped at the timeout. A later number
    was started after the trigger, so its result belongs to the point; the frame
    from BEFORE the trigger has an older number and is still refused. So keep
    the numbers INCREASING (a counter, never a random id).
18. **Qt number widgets follow the Windows locale** (2026-09-14). On the lab PC a
    10 ms time constant displayed as "10,000". hf2's `run_app` sets
    `QLocale.c()` with `OmitGroupSeparator`; `QDoubleValidator` has the same
    problem, so parse text with `float()` instead.
19. **A child Python's print() reaches a pipe only when it exits** (2026-09-15).
    stdout on a pipe is block-buffered, so the launcher log stayed empty while a
    service ran. The launcher sets `PYTHONUNBUFFERED=1` for everything it starts.
20. **Two copies of one module need distinct prefixes** (2026-09-15). A remote hf2
    and the local hf2 would both register `hf2.r1` and share the acquire group
    `hf2.sample`. scan-core names each connection by its discovery slug
    (`hf2_lab2`) via `endpoints=`/`inst.alias`. The same holds for a second
    LOCAL copy, a module instance (`scope_dwf`, section 4g).
21. **Probing a switched-off remote host blocks for the whole timeout**
    (2026-09-15). Both the launcher and the suite probe on background threads.
22. **One global flag the launcher passes must exist in EVERY script.** clMag's
    service had no `--real`, so ticking "real" crashed it with an argparse error.
    `tools/check_modules.py` checks the command-line contract of every module.
23. **A vendor "is it available?" flag can lie** (2026-09-15, pm16). In a process
    that has created a ZeroMQ context, TLPMX's `getRsrcInfo` reported the free
    PM16 as unavailable, while `TLPMX_init` opened it fine. `list_devices.py`
    worked and the service did not -- the difference was the zmq context.
    Trying to open is the only honest availability test.
24. **Don't name a scratch script after a stdlib module** (`bisect.py`,
    `random.py`, `queue.py`): Python imports it instead of the real one and a
    library deep inside (zmq -> random -> bisect) fails with a baffling error.
25. **A hard kill can leave hardware stuck until it is unplugged** (2026-09-15, pm16).
    On Windows `QProcess.terminate()` / `Popen.terminate()` cannot stop a console
    program gracefully, so the launcher's Stop and its window close always ended
    in a kill. The PM16 service sits inside a 58 ms USB read almost all the time;
    a kill there left the meter answering "I/O error" to every open, reset
    included, until replugged. Fix: a universal **`shutdown` verb** (close the
    instrument, exit), in ALL nine services since 2026-09-15; the launcher sends
    it first and kills only if a service does not answer or does not exit within
    8 s. `check_modules.py --live` checks every service exits on it. Close the REP
    socket with linger, or the reply is dropped. A service started BEFORE this
    change still runs the old code: restart it once.
26. **PowerShell 5.1 `Get-Content -Raw | Set-Content` corrupts UTF-8 files.** It
    reads a BOM-less UTF-8 file as the Windows codepage, so "—" comes back as
    "â€”". Edit text files with the editor tool or Python, never that pipeline.
27. **`open(path)` without `encoding=` is cp1252 on Windows** (2026-09-16). Same
    mojibake, from Python this time: `Recipe.load` read a UTF-8 YAML whose comment
    had a "—", and the garbled text went into every .nc made from it. Found by
    looking at the data viewer's screenshot. Always pass `encoding="utf-8"`.
28. **Clear "busy" and publish the result in ONE critical section** (2026-09-16,
    vna). If an acquisition's `acquiring=False` is set under the lock and the
    sample is written in a second lock section, a status frame between the two says
    "#n finished" while `sample` is still #n-1 -- and a scan waiting for #n reads
    the previous trace, silently. The id guard (#17) does not help: the id is
    already n. Same reason `abort` must LATCH an aborted sample, not just clear.
29. **`uv sync` REMOVES every extra you did not name** (2026-09-17, vna). pyvisa is
    in vna-control's extra `real`; a later `uv sync --extra gui` uninstalls it and
    `--real` fails with "pyvisa is not installed". Sync with
    `--extra gui --extra real`; `tools/deploy_lab.ps1` adds `real` when a
    pyproject declares it, and so does `installer/postinstall.ps1`.
30. **A process started by Setup.exe may not follow a junction** (2026-09-22,
    installer). Installing without admin rights failed at every `uv sync` with
    `failed to query metadata of ...\cpython-3.14-windows-x86_64-none\python.exe:
    The path cannot be traversed because it contains an untrusted mount point.
    (os error 448)`. uv keeps its managed interpreters as a two-part-version
    JUNCTION (`cpython-3.14-...`) pointing at the real three-part-version folder
    (`cpython-3.14.7-...`), and Windows blocks a Setup-spawned process from
    traversing it -- while the SAME script run from a normal window works, which
    is what makes it look impossible. Elevating also works, which is a red
    herring, not a fix. One trap while investigating: reading the ATTRIBUTES of
    those entries is blocked too (so `Get-ChildItem ... | Where-Object {
    $_.Attributes ... }` silently returns nothing -- use
    `[IO.Directory]::GetDirectories` and match on the name).
    **CORRECTED 2026-09-24, and this is the part that matters.** The first fix
    -- `postinstall.ps1` resolving the real folder and passing it as `--python`
    -- was aimed at the wrong thing and did NOT work. The log proves it found
    and passed `cpython-3.14.6-...\python.exe`, and every component of that path
    is a real directory with no junction to follow, yet all 15 modules still
    failed with 448. uv **enumerates its managed interpreter directory before it
    uses anything**, that directory holds one junction per version, and reading
    any of them is what is refused. Pointing at the right interpreter therefore
    cannot help: the scan comes first. The fix is not a better path but a
    different PROCESS -- `installer/run_envs_task.ps1` registers a one-shot
    scheduled task, which the Task Scheduler starts rather than Setup, and
    follows its log so a long build does not look hung. Verified: same
    interpreter, same managed directory, 0 errors, 15/15 built. The general
    lesson is the one this cost a day to learn twice: when a workaround for a
    path problem does not work, check whether the error is about the path you
    fixed -- here the failing path had no junction in it at all.
31. **A Windows console titled "Select ..." is FROZEN, not busy** (2026-09-22).
    Clicking inside a console with QuickEdit on enters selection mode and
    suspends the program at its next write -- a long install looks hung halfway
    through. Press Esc (or Enter) to release it. Worth knowing before debugging
    a "stuck" install or service window.
31b. **Inno Setup SILENTLY IGNORES `/DIR` with forward slashes** (2026-09-24,
    and it did real damage). `Setup.exe /VERYSILENT /DIR=C:/Users/me/test`
    does not error and does not warn -- it installs to the DEFAULT directory
    instead. A "safe isolated test" therefore ran straight over the live
    install. Worse, because the default group name is also used, the test's
    `[Icons]` OVERWROTE the real install's Start-menu shortcuts, its Desktop
    shortcut and its Add/Remove Programs entry, all now pointing at the test
    folder; the files of the real install were untouched, so nothing looked
    wrong until the shortcuts were inspected. Use BACKSLASHES, and before
    trusting anything else confirm from `/LOG` that Setup named the directory
    you asked for. Repairing it took uninstalling the test copy (its uninstaller
    removes the hijacked group and registry entry) and re-running the real
    installer to recreate them.
32. **Windows caches a taskbar icon against the AppUserModelID, not against the
    process** (2026-09-23, the measurement suite). The suite's taskbar button
    showed the blank "unknown application" icon while its title bar and Alt-Tab
    were correct -- and the window really did hold the right icon
    (`WM_GETICON` returns handles that render as scan-core's own drawing). Four
    windows identical but for one variable found it: the same SVG under the ID
    `Aalto.AaltoFlow.scan-core` -> blank; the same multi-size `.ico` under that ID
    -> still blank; the same SVG under an UNUSED ID -> correct at once. The
    cause was `apply_window_icon` claiming the ID *unconditionally* and only
    then setting the icon `if ICON_FILE.exists()`: ONE run without the icon
    file poisons that ID for good, and a later run with a good icon does not
    repair it. Fixed in all 13 modules (missing file -> return, ID claimed only
    behind an icon actually set) and the installer's shortcuts now declare the
    same ID, which also makes a running window pinnable. **Repairing an already
    poisoned ID needs the shell, not the code**: restarting Explorer cleared it
    (verified on the lab PC). On the office PC (2026-10-12) neither a restart of
    Explorer nor a REBOOT helped -- the icon cache files survive both; deleting
    them did: `Stop-Process -Name explorer -Force; Start-Sleep 3; Remove-Item
    "$env:LOCALAPPDATA\Microsoft\Windows\Explorer\iconcache_*.db" -Force;
    Start-Process explorer`. Quick test first: the same window under a NEW
    AppUserModelID shows the right icon -> only the cache is stale. Two lessons beyond Windows trivia: a symptom that
    appears in ONE surface (taskbar) but not its siblings (title bar, Alt-Tab)
    names the subsystem, since only the taskbar reads the AppID; and when every
    measurement says the code is right, vary one input at a time against a live
    system rather than re-reading the code.
33. **A git dependency pinned by COMMIT breaks when its history is rewritten**
    (2026-09-25). scan-core's `uv.lock` pinned AaltoView at `f1df823`; the
    repo's history was rewritten for the public release (main is now
    `dba8682`), and every `uv sync` of scan-core then failed with
    `fatal: remote error: upload-pack: not our ref f1df823...` -- on every PC,
    fresh installs included, while an EXISTING environment kept working, which
    hides it. Fix: `uv lock --upgrade-package aaltoview` and commit the lock.
    Rewriting a dependency's history means relocking every project that pins it.
34. **On Windows a timed `Event.wait()` sleeps at least one 15.6 ms timer tick**
    (2026-09-27, found building the fly scan). hf2's poll thread ran
    `while not stop.wait(1 / poll_hz)`, and its "50 Hz" was really ~32 Hz; the
    simulator's "200 Hz" stream was ~130 Hz. Nothing looked wrong until a fly
    scan counted a third fewer samples per pixel than the arithmetic said.
    `time.sleep()` uses a high-resolution timer on Windows (Python >= 3.11)
    and is exact to ~1 ms. For a periodic loop: schedule on DEADLINES
    (`next_t += period; time.sleep(next_t - now)`), and check the stop event
    between iterations instead of sleeping on it. `threading.Event.wait`,
    `Lock.acquire(timeout=)` and `Queue.get(timeout=)` all have the coarse
    tick; `time.time()` itself is fine (precise since Python 3.13).
35. **A settle rule that is right for a STEP can end a fly row before it
    starts** (2026-09-27). kim declares its position's settle as
    `flag_only(moving)`. Right after `move_to`, the cached status can still say
    "not moving" (gotcha #2), so the blocking set returns at once -- for a step
    that only costs a point measured early; for a fly scan it ended the ROW
    before the stage had left, with every pixel empty. The fly engine therefore
    ends a row on the MEASURED position (at the far end and at rest, or stalled
    for 1 s -- logged), never on the settle rule alone -- and (found on the rig
    2026-09-28) it waits for the APPROACH to each row's run-in the same way:
    the stale frame had made row 0 start wherever the stage happened to be. General lesson: a
    "done" signal is only as good as the wait it was designed for.
36. **An old flat module folder left behind after the move to modules/**
    (2026-09-27). `git pull` moves the files git TRACKS into
    `modules/<category>/<key>-control`, but the ignored ones -- a rig's tuned
    `.ini`, `Calibrations\`, `px_calibration.json`, `CLAUDE.local.md`, data, a
    `.venv` -- stay in the old `<key>-control` folder, where the module no
    longer looks. Nothing fails; the module just quietly starts from factory
    settings. And if a whole old copy survives (with its module.toml), there are
    two modules with one key. Discovery never resolves that silently any more:
    the `modules/` copy wins and the other is reported as a PROBLEM naming both
    folders (launcher log, `check_modules.py`). The cure on a checkout: commit or
    `git stash` locally edited tracked lab files BEFORE `git pull` (camera.ini,
    objectives.ini, px_calibration.json, clMag's Calibrations), pull (then
    `git stash pop`), run `python tools/migrate_layout.py` (dry run) and
    `--apply` -- it moves the leftovers across without overwriting (a differing
    file is kept as `*.old-layout`) -- then re-sync each module's environment,
    because the editable install inside it still points at the old `src`. An
    INSTALLED suite needs none of this: Setup moves each old module folder
    whole before copying (`MigrateModuleLayout` in `installer/AaltoFlow.iss`),
    and Mission Control's "Add module" moves an old copy instead of making a
    second one.
    The same trap in a PRIVATE lab repo (2026-10-08): it held a module's notes
    both as `AaltoFlow\<key>-control\` (a backup from before the move) and as
    `AaltoFlow\modules\<category>\<key>-control\`. `lab_backup.ps1 -Mode restore
    -Force` maps the old path onto today's folder, so both landed on one file and
    the one listed LAST won -- for seven modules the stale notes. Restore now
    collects by destination and the nested copy always wins ("skipped old flat
    copy"); `-WhatIf` lists what a restore would do; a backup warns while flat
    folders remain. Delete them in the lab repo once the nested copy has everything.
37. **One instrument is one PHYSICAL ADDRESS, not one module** (2026-09-27).
    Two services commanding one supply fight, and neither knows the other
    exists. The first fix listed pairs of module NAMES that must not run
    together (`[run] excludes`: kepco <-> clMag, mag2d <-> mag2dcal). That was
    the wrong key: clMag's Kepco sits on GPIB0::6 on one rig and could sit on
    another address elsewhere, while any NEW module pointed at GPIB0::6 would
    not be in anybody's list; and a module that drives two instruments on
    different addresses was forbidden for nothing. Lukas: "the same instrument
    has to be defined by the same physical address." So every real backend
    claims its address with `hwlock.claim()` in `open()` (INSTRUMENT_MODULE_GUIDE
    section 3) and a second claim -- from any module -- raises `HardwareBusy`
    naming the holder; the name-based `excludes` is gone. What to know:
    - **Per PC.** It is an operating-system file lock in
      `%PROGRAMDATA%\AaltoFlow\locks` (since 2026-11-10, gotcha #49; it was
      `%LOCALAPPDATA%`; tests set `AALTOFLOW_LOCK_DIR`). GPIB,
      USB and serial hang on one PC, so that covers them; a network instrument
      shared between two PCs is NOT protected across the PCs.
    - **A crash cannot leave an instrument "busy".** The OS drops the lock
      when the process ends, however it ends; there is no stale-file cleanup to
      get wrong. `held()` skips a lock file whose lock can be taken.
    - **Windows frees a KILLED process's lock a moment later**, not at once.
      A service restarted straight after a hard kill would be refused by its
      own ghost, so `claim()` retries for up to 2 s (`wait_s`) before it
      gives up.
    - **The pid in the lock is not the pid the launcher started.** A venv's
      `python.exe` is a small launcher that starts the real interpreter as a
      CHILD (the same thing that makes `uv run` orphan services, gotcha #7), and
      the child holds the lock. Mission Control therefore matches a card to its
      locks by module KEY (what the backend passed to `claim`), with the pid only
      as a second chance. The card shows "holds GPIB0::6"; a service refused its
      address shows red "address busy: GPIB0::6 held by clMag (pid N)".
    - **Every module carries a byte-identical copy** of the master
      `suite-common/src/suite_common/hwlock.py`: two copies that normalise
      addresses differently would each think they hold a different instrument.
      `tools/check_modules.py` fails a differing copy.

38. **Two installer traps found by the first upgrade test** (2026-09-28).
    (a) *Inno Setup reads any line starting with `[` as a new section* -- even
    inside a Pascal comment in `[Code]`. A comment line beginning "[Files]
    entries ..." made the whole script fail to compile ("Invalid section tag").
    Nothing but a real build shows this: never start a comment line in the
    code section with a square bracket.
    (b) *Never make a test install by copying a real one.* The copy carries the
    real install's `unins000.dat`, Setup APPENDS to it, and that record holds
    the real install's absolute paths -- running the test copy's uninstaller
    could delete files of the REAL install. For an upgrade test, copy the
    folders but not `unins000.*`, or install the old version fresh into the
    test folder; clean up by hand if in doubt (the uninstall registry entry,
    the Start-menu group). Also: every install runs `[InstallDelete]`, which
    removes the old "TRMOKE" Start-menu group and desktop link -- back them up
    before a test on a PC that has a real install. The upgrade migration itself
    was verified this way: 13 flat folders moved, tuned `camera.ini`,
    `px_calibration.json` and clMag `Calibrations\` byte-identical afterwards,
    old `.venv`s removed, 35 modules discovered, no problems.

39. **A service must bind its ports before it opens the instrument, and must
    answer EVERY request** (2026-09-28, deep cleaning; fixed in all 35 modules).
    Two bugs copied from the templates into the modules' `net/service.py`:
    (a) *Port taken -> deaf service* (33 of 35 modules). The PUB and REP
    sockets were bound inside the two daemon threads. When a port was already in use (a second copy, an
    orphan -- gotcha #7) only that THREAD died, with a traceback nobody reads;
    the process lived on, holding the instrument and its hwlock claim (#37) and
    answering nothing. (b) *One malformed request kills the command port*
    (the 9 modules built from the camera/kim template). Their REP loop did
    `try: recv_json() except: continue`. A REP socket that has received MUST send before it can receive
    again, so skipping without a reply left it stuck: one non-JSON message and
    the service never answered anyone again. **Rules:** `start()` binds BOTH
    sockets in the calling thread first and raises `PortInUse` (a
    RuntimeError) before the brain is started -- `run_service.py` prints one
    line on stderr and exits 2; if the brain then fails to start, close both
    sockets before re-raising. The commander `recv()`s raw bytes, parses and
    dispatches inside one try, serialises the reply BEFORE sending (an
    unencodable reply gets an error reply instead), and always sends
    something. `tools/check_modules.py --live` tests both on every module:
    "exits non-zero when its port is taken" and "malformed request answered,
    port survives".

40. **Settling on the frame from BEFORE the move** (2026-09-28; gotcha #2 in
    its motion-stage form). kim, stage and piezo declared their position settle
    as `flag_only(moving, invert)`: "settled when not moving". Commands are
    fire-and-forget, so for a few status frames after `move_to` is accepted the
    service still publishes the state from BEFORE the command -- and that state
    says "not moving". The blocking set returns at once, the scan reads its
    detectors at the OLD position, and the grid comes out one step behind with
    nothing raised. (It bit the fly scans first, gotcha #35: an approach that
    "arrived" before the stage had left.) **The fix is the target echo:** the
    module publishes the target it is moving to (`target_um`), and the settle is
    `adopt_then_flag(target_um, moving, invert, index)` -- a frame is only
    believed once it shows OUR target, and only THEN is its `moving` trusted.
    **The ordering rule that makes the echo honest:** (1) the setter issues the
    hardware move FIRST and only THEN stores the echo target -- storing it
    first would let a frame show the new target together with a `moving` read
    before the move began ("not moving": settled at the old place again); (2)
    the status worker reads the echo target BEFORE it reads `moving` from the
    hardware -- so any frame that shows the new target carries a `moving` read
    AFTER the command. A STOP sets the echo to where the axis stopped, a clamped
    move echoes the clamped target, and a target rounded to whole steps needs a
    `tol` in the settle block, or the echo never matches and the point waits out
    its timeout. In scan-core a newer set of the same knob ends an older set's
    wait (the fly row's "stop here" supersedes its move), so an echo that will
    never come cannot hold a row for its whole timeout.
41. **A port that times out may simply have nothing listening** (2026-09-29).
    After IT opened TCP 5550-5600 from the office PC to the lab network, every
    connect still hung for 5 s -- because the services had been closed. On the
    Windows firewall's PUBLIC profile (the lab PC's Ethernet) a closed port is
    DROPPED silently, exactly like a filtered one; only a private/domain
    profile answers "refused" at once. So a timeout proves nothing until
    something is known to listen. Test with a bare listener run by the SAME
    interpreter the services use (a program rule allows that python.exe) and
    confirm on the far side that the connection arrived; then start the
    services. The connection test that settled it: a plain `socket.accept()`
    loop on 5563 and 5590, both accepted in 2-19 ms.
42. **Guard a viewer's inputs with an event filter, not `setEnabled(False)`**
    (2026-09-29, control_bar.py). Every GUI switches its own widgets on and
    off from its status timer (during an autofocus, while the stage is down).
    Disabling from outside fights that code, and re-enabling afterwards
    switches on buttons that ought to stay off. An application event filter
    that swallows mouse / wheel / key input to the main window's input widgets
    leaves every enabled state alone; widgets carrying the `control_always`
    property (STOP, Kill AF) pass. `QTest.mouseClick` goes through the
    application's filters, so the guard is testable offscreen.
43. **pyzmq's ThreadAuthenticator dies on Windows without `tornado`**
    (2026-09-30, found on the lab PC). It runs an asyncio loop in its thread,
    and Windows' default (proactor) loop cannot watch zmq sockets unless
    tornado >= 6.1 is installed: "Proactor event loop does not implement
    add_reader ...". The thread died at start, so NO encrypted client was ever
    answered (a secured service was deaf), every later start failed with
    "Address in use (inproc://zeromq.zap.01)", and `stop()` waited forever for
    the dead thread -- a test run hung for five hours. It passed on Linux,
    where the default loop can. `secure.ZapHandler` answers the ZAP requests
    itself: a plain thread and poll, `start()` raises if it cannot run,
    `stop()` returns within ~2 s, a failed bind closes its socket (an open
    socket makes the context's `term()` wait forever), and the loop answers
    "500" rather than dying. Lesson: code that starts a background thread
    must check that the thread is really running, and its stop must have a
    timeout -- a dead helper thread should be a loud error, not a hang.
44. **On a share that maps Linux permissions, a file written from one PC may
    be unreadable from another** (2026-09-30, the lab keyring). A new file
    got read access for its owner and one group only; Windows `icacls` /
    `Set-Acl` could not change it ("No mapping between account names and
    security IDs"). A key file is public, so the fix was to write it from the
    PC whose files everyone can read (or `chmod 644` from a Linux login).
    `Keyring.problems` and `keys.py list/status` now name every key file that
    could not be read, instead of that PC silently missing.
45. **A status poll must not write into a box whose value waits for Apply**
    (2026-10-01, signalhound; the same bug then fixed in ccs200, gsp818,
    shsna, vna and agilis on 2026-10-03). The panels refresh their input boxes
    from status every ~60 ms so they follow changes made elsewhere (console,
    scan, another GUI), and the only guard was `not spin.hasFocus()`. Where a
    box is sent only by an Apply / Set button, that guard protects the ONE box
    being typed in: type a value into Centre, click into Span, and Centre is
    back to the old value before Apply is pressed -- Apply then sends the old
    value ("whenever I change any settings it comes back to the original
    ones"). Rules: (a) a box the user changed is *dirty* until its button (or
    Enter in it) sends it; the poll skips dirty boxes, which get an amber
    outline and a tooltip; (b) the poll's own `setValue` must not count as a
    user edit (a `_syncing` flag, or `blockSignals` as in gotcha #13); (c) an
    action that sets the same values another way (Settings dialog, a preset)
    drops the unsent edits. Two other patterns are safe and were left alone:
    copying a value in only when the SERVICE's value changed since the last
    copy (hf2, sr830, sr7230, kim's step-size and leash boxes), and syncing a
    form only on events, never on the poll (camera). A box whose value is sent
    the moment it changes is not affected either.
46. **A fake stream sampled by a test thread measures the test machine**
    (2026-10-01, scan-core fly tests). The fly tests failed now and then in
    full runs ("samples per pixel >= 3") and always passed alone. Their fake
    streams sampled the world in a Python thread every 1/rate s; under CPU
    load Windows woke that thread a scheduler quantum late, so a "400 Hz"
    stream gave one sample per ~35 ms (gaps up to 170 ms) and a pixel meant to
    hold 10 samples held 0-2 -- while the engine had flown every pixel. The
    fakes now sample on a fixed TIME GRID, computed at read time from where
    the stage WAS at each grid time (`scan-core/tests/timed_stream.py`: a
    stage kept as a history of moves), as a hardware-timed buffer does. The
    tests still prove what they guard: re-introducing the approach bug or
    gotcha #35 still empties 24 of 25 pixels. To reproduce load: run a few
    dozen busy-loop processes next to pytest. Do NOT reproduce it by running
    the same suite twice in parallel: the fixed test ports then collide, which
    is a different failure. The same applies to `build_sim_registry()`'s
    fly-able field: a software-ramp THREAD walks it, and under load a late
    walk step makes the field JUMP over a pixel (2026-10-12,
    test_fly_average): a test that needs exact timing belongs on a
    TimedStream rig. A second trap found there: a statistical test that pins
    its seeds is NOT deterministic when the samples fall into pixels by
    timing -- give it enough pixels that the bounds are several standard
    deviations wide, rather than trusting the lucky seed. (That fix waited
    in a worktree until 2026-12-07, when the same tests failed again; it went
    in then, with three more.) The simulator's lock-in stream is such a
    thread too: the zig-zag speed tests counted samples per pixel on it and
    failed 11 runs in 12 under load (pixel counts 0, 13, 0, 11) -- they now
    use `timed_stream.speed_rig()`. And a POLLED status read-back
    (`ramp.PolledStream`) is stamped when it is read, 20-40 ms after the
    service published it: a test that bins by it must fly slowly enough that
    this lateness stays inside its bound (test_ramp_wire, status variant).
47. **A service picks plain or CurveZMQ when it STARTS; the clients read the
    policy when they CONNECT** (2026-10-03, lab PC). `keys.py policy --mode
    off` while kim and the camera ran encrypted: every new client spoke
    plain, got no answer, and not even the launcher's `shutdown` reached them
    (Stop would have hard-killed them, gotcha #25). Fix: a client that hears
    nothing calls `secure.no_answer(host, module)` and retries ONCE in the
    other mode (it remembers the switch; the next silence switches back).
    Resending is safe: a request in the wrong mode never reaches the service.
    Since 2026-11-26 NOT from encrypted to plain while the policy says
    "enforce" (a downgrade anyone who can delay a reply could trigger);
    a service left plain from before "enforce" must be restarted.
    Only a PC with a key switches; one never set up behaves as before. SUB
    loops rebuild when `secure.flip_generation()` changes. Second trap found
    on the way: a plain REQ socket whose handshake a CurveZMQ server refused
    has no connection, and `send` then BLOCKS FOREVER -- `RCVTIMEO` alone
    does not cover it. Every REQ socket now sets `SNDTIMEO` as well.
    Encrypted services leave a marker in the security folder while they run;
    `keys.py policy` lists the ones whose mode no longer matches.
48. **On Windows 10, "COM7.lock" is not a file name** (2026-11-09, found on a
    Windows 10 PC; a Windows 11 PC never shows it). CON, PRN, AUX, NUL,
    COM0-9 and LPT0-9 are device names, and Windows 10 applies that to the part
    of a name before the first dot -- so `open("...\COM7.lock")` opens the serial
    port, fails with FileNotFoundError, and hwlock could not claim ANY COM port
    1-9. 12 modules' tests failed there and every serial module would have
    refused to start. `hwlock._filename` now appends "_" to such a stem
    (`COM7_.lock`); every other name is unchanged, so a running service of an
    older version still shares the same lock file. COM10 and up were never
    affected. A file name built from instrument data must be checked against
    this list whenever it is written on Windows.
49. **A program started from the Claude desktop app sees its own
    %LOCALAPPDATA%** (2026-11-10, Blue Box). The desktop app is an MSIX
    package, and Windows REDIRECTS writes to %LOCALAPPDATA% of every process it
    starts (and their children) into the package's private storage
    (`...\Packages\Claude_<id>\LocalCache\Local`); `Path.resolve()` shows it.
    So a service started from a Claude session and one started from Mission
    Control looked in two different lock folders and could both drive one
    instrument, and a camera SDK unpacked there was invisible outside Claude.
    The hardware locks now live in %PROGRAMDATA%\AaltoFlow\locks (one folder
    per PC, not redirected, made writable for all users -- hwlock.py), and the
    Thorlabs SDK in camera-control\vendor. Anything that must be shared
    between programs on one PC: not %LOCALAPPDATA%. After updating, restart
    every running service (an old one holds its lock in the old folder).
    The same goes for TOOLS: a `pip install --user uv` run from a Claude
    session landed in the app's private %APPDATA% (...\LocalCache\Roaming\
    Python\...\Scripts) and the lab user's own PowerShell said "uv is not
    recognized". Install uv with the standalone installer (it goes to
    %USERPROFILE%\.local\bin, which is not redirected); tools/deploy_lab.ps1
    warns about a uv found in AppData. Note: such a process does NOT report a
    package identity (GetCurrentPackageFullName says "no package"), so the
    only reliable test is where a path really resolves (`Path.resolve()`).
50. **The Newport AG-UC2 lets out ONE reply line per incoming write**
    (2026-11-10, Blue Box). A reply that is not ready when its command
    arrives (while an axis steps), or two command lines in one USB packet,
    leave a line held -- from then on every answer is one behind until a
    power-cycle. A "release" query written right behind each command made it
    worse: the USB driver merged the two into one packet and the backlog GREW.
    What works is what Newport's own library does (it runs under the LabVIEW
    program on that rig): ONE command per write, >= 20 ms between writes, wait
    for the answer, accept only the line that answers the question, and only
    after a silence send a release query in its own write. agilis-control's
    ag_uc2.py; its test fake models the controller's release rule.
51. **In a slim git copy the module folders on disk are NOT the suite**
    (2026-12-06, tools/pick_modules.py). Anything that decides something
    suite-wide from `discover_local()` alone sees only the modules this PC
    checked out. Ports are suite-wide (an office PC expects hf2 on 5569 on
    every lab PC), so `new_module.next_free_ports` also reads catalog.json,
    and `make_catalog.py` / `new_module.py` refuse in a slim copy (a catalog
    written there would forget every other module and its ports). Develop in
    a full copy; `pick_modules.py all` turns a slim one into one.

52. **A rounded echo hangs a scan, silently, for the whole timeout**
    (2026-12-03, the MO night scan; Lukas). The scan stepped
    `ls331.setpoint_1` 4 -> 250 K in 50 points. The module sent
    `SETP 1,104.408`, and the 331 (a 5-digit field) stored 104.40. The brain
    re-read SETP? every 5 s, took the difference for a front-panel change and
    reported 104.4. scan-core waited for the echo of 104.408163 (`tol` 1e-6)
    for the setpoint's whole timeout, about 8 h. Every service answered,
    nothing was in fault, and nothing on screen said why. Below 100 K the
    331 keeps 3 decimals, so the first 19 points passed. The simulator did
    not round, so no test could see it.

    The audit that followed found the same hang in 14 more modules, in two
    forms:
    - **instrument rounding reaching the echo**: sr830's idle re-read, smb's
      live POW?/PHAS?, chopper and dssg phase wrapping 360 to 0;
    - **a clamp INSIDE describe's limits**: mag2d bx/by vector shortening,
      the AFG/AD2 peak rule, shsna rbw, signalhound's minimum span,
      dsamp/dsphase off-grid limits, dssg fine power, agilis's mean step
      size.

    The rule ("the echo is the request") and its fixes are in the guide,
    section 6b ("settle"). Three nets catch it now:
    1. every module echoes the request, or declares the `tol` /
       `resolution` it needs;
    2. `check_modules.py --live` probes every echoed control at an ugly
       value and at both limits on the simulator, which must round like the
       hardware;
    3. scan-core's `_clamp_guard` raises when an echo has held ONE wrong
       value for `STEADY_MISMATCH_S` (60 s), naming both values and the
       `tol` that would cover it.

    The third net is safe because an echo is a setpoint, not a
    measurement. It changes once per set (gotcha #40's ordering), and a
    ramp or a move shows its progress in the FLAG, so a minute on one wrong
    number is never just a slow instrument. An echo that keeps changing
    restarts the clock.

    Found on the way: the clamp guard compared the WIRE value (Hz) with
    describe's min/max (MHz). A scaled control whose echo lagged 2 s was
    reported "clamped" for nothing. It now compares in the control's unit.

53. **A port unique across the catalogue is a port nobody can reach**
    (2026-12-08, the MO spectrometer, watched from the office). Every
    module.toml carried a port pair unique across ALL modules, so that any PC
    could find, say, hf2 on 5569 without asking. With ~60 modules the
    defaults ran up to ~5680, while the lab network opens only 5550-5600
    between the office and the lab subnet. The MO modules (superk 5611,
    ls331 5643, ...) happened to sit above it. The scan server (5551)
    answered and listed them, but every direct connection to an instrument
    timed out silently, so the office saw no instruments. The first idea, a
    tool to renumber them, did not work either: on a developer's checkout
    every pair in 5553-5599 was the default of SOME installed module, used or
    not.

    The fix gives each PC its own small range and lets modules take ports
    only when they are first STARTED (`suite_common.claim_ports`, called by
    Mission Control's Service button). A PC runs a handful of modules, so a
    range of 25 pairs is plenty. The rules, each one pinned by a test in
    `suite-common/tests/test_ports.py`:
    - a module not started here yet is looked for on its default (where a
      hand-started service listens), and holds nothing;
    - at its first start it keeps a free in-range default (a PC that worked
      keeps working); otherwise it gets the first free pair, preferring pairs
      no other module waits on. Then it keeps that pair (suite_local.json,
      like a choice in the Ports dialog);
    - a module that is up is never robbed: the launcher passes the running
      ones, and an unclaimed one is claimed where it runs;
    - a pair outside the range is moved in at the next start, unless a person
      set it there deliberately (`fixed`, from the Ports dialog);
    - the scan server always keeps its default. It is the one address other
      PCs type, and its status tells them every instrument's real ports
      ("Add to my instruments" updates an entry that moved instead of adding
      a second one);
    - a full range spills above it, with a log line saying so.
    Tests that discover modules keep their own fake ports: a module on its
    default is left there until it is started, and Mission Control's tests set
    their own range (16000-16999), so an automatic choice can never land on a
    real service's port.

---

## 9. Verifying work (you can now run everything locally)

Verify **in place**, on the PC the suite runs on:

```powershell
cd "<root>\modules\motion\kim-control"
.\dev.ps1 sync --extra gui        # or: uv sync --extra gui   (copy dev.ps1 from clMag-control if missing)
.\dev.ps1 run pytest -q
.\dev.ps1 run python scripts\smoke_test.py
```

Expected test counts (all measured 2026-09-27): clMag 22 · smb 29 · stage 50 · piezo 37 · camera 129 · zpiezo 14 · kim 92 · hf2 60 · pm16 49 · vna 110 · mag2d 46 ·
mag2dcal 96 · ppms 43 · scan-core 357 · mission-control 16 · suite-common 53 = **1203**
(2026-09-27: fly scans -- scan-core +49 over 308, hf2 +8, kim +5, pm16 +5, camera +10)
(+ aaltoview 42, own repo). Plus the contract check:
`python tools/check_modules.py --live` (120 checks, 0 failed on 2026-09-27; since
2026-09-27 it also exercises the stream verbs of every module that declares one).

**Offscreen GUI render**: this is now a tool, not a recipe to retype ---
`tools/render_panels.py` (one panel, run from inside that project) and
`tools/render_all.py` (all of them). Output goes to `front-panels\`, and each
module README embeds its own. Refresh after any GUI change:

```powershell
python tools/render_all.py                     # all 8 panels
python tools/render_all.py clMag --theme light  # one, in the light palette
```

Four things it has to get right, all learned the hard way on 2026-09-10:
- **`QT_QPA_FONTDIR`.** The offscreen platform uses Qt's *basic* font database,
  which on Windows is EMPTY --- every label renders as a tofu box. Point it at
  `C:\Windows\Fonts`.
- **Pin the application font AFTER the widgets exist.** clMag and smb declare a
  base `font-family` in their stylesheet; stage, piezo, camera and kim do not and
  inherit the app font. Every `run_app` calls `app.setStyle("Fusion")`, whose
  re-polish drops a font pinned earlier --- which is why some panels came out
  clean and others rendered "POSITION" as "P-SITI---".
- **Start the brain.** Only clMag and smb start it in `MainWindow`; stage, piezo,
  kim and camera have `scripts/run_gui.py` do it. stage and kim *look* fine
  without it because their sims interpolate position from the wall clock, but
  piezo's software ramp needs the thread (readout frozen at 0.000 while the log
  reports the move) and camera never grabs a frame ("no frame").
- **Pump the event loop, and drive the sim first.** Panels poll status at
  30--60 ms and several indicators animate on their own ~33 ms timers, so an
  immediate grab catches empty readouts. Each target has a `warm_up` that puts
  the instrument somewhere interesting; watch the per-module travel limits
  (a negative stage target just clamps to 0) and speed presets (kim defaults to
  SLOW, 300 steps/s, so a big target is still crawling a minute later).

Render **both themes** when checking a GUI change, and look for dark-on-dark /
light-on-light.

**Network tests** must use non-default ports so they don't collide with services
you have running.

---

## 11. Hardware-pass checklist (per module, on the lab PC)

General: uncomment the vendor dep in `pyproject.toml`, `uv sync`, run the service
with `--real`, exercise it from the console first, then the GUI, and fix every
`# VERIFY`. Keep the sim path working.

- **clMag:** `pyvisa` + `nidaqmx` (+ NI-VISA/NI-DAQmx runtime). Confirm the GPIB
  address, Kepco SCPI, Hall conversion constants, and AUX channel names in NI
  MAX. **Retune PI** on the real magnet. Test the safety ramp-down on
  kill/disconnect.
- **smb:** `pyvisa`. Check the `PHAS` unit, the `OUTP:STAT?` reply format, and
  widen the freq/power limits to the installed options.
- **stage:** `pylablib` + Thorlabs Kinesis. Check the BSC203 serial, the
  axis→channel map, `scale="stage"` units, and which handle style works:
  `KinesisMotor((serial, channel))` (A) or one multi-channel handle (B).
- **piezo:** `pyserial`. Fill the `_CMD` block in `backends/ddrive.py` from the
  d-Drive manual (verbs, channel indexing, units, slew unit, terminator); COM
  port.
- **zpiezo:** `pylablib` + Kinesis. Serial; the volts vs fraction-of-max mapping in
  `backends/kcube.py`.
- **camera:** install IDS peak + `ids-peak` + `ids-peak-ipl`, confirm the camera in
  IDS Cockpit, `driver="ids"`, run `--real`, tune through the live parameters
  panel, recalibrate `objectives.ini`. It needs piezo (XY) and zpiezo (Z)
  services running.
- **kim:** `pylablib` + Kinesis (`KinesisPiezoMotor`). Serial (starts `97…`),
  channels 1/2/3, measure `um_per_step` per axis at the voltage you will use,
  re-derive `max_steps ≈ 25000 µm / um_per_step`.
- **mag2d:** `nidaqmx` + NI-DAQmx runtime. Which card is `Dev1`; water line polarity;
  what the enable line switches; positive volts -> positive field per axis
  (`ao_sign_x/y`); the temperature scale (the VI says 10e3 C/V -- an LM35 is 100);
  measure `ff_mT_per_V`, retune kp/ki; decide the tolerance (see 7.15); consider a
  DAQmx watchdog so a killed process cannot leave the coils driven.
- **mag2dcal:** the mag2d list applies (same backend file, byte-identical). Then:
  measure the coil time constant tau and set `jump_settle_s` ~ 4 tau and
  `calibration.dwell_s` ~ 6 tau (both sized for the sim's 0.08 s -- the two numbers
  most likely to be wrong); run the FIRST calibration at a small `v_max`, watched;
  check the measured legs really are separated; retune kp/ki/`trim_slew_V_per_s`;
  set `tolerance_mT` from what the VNA needs.
- **vna (PNA-X):** NI-VISA/Keysight IO Libraries, the VISA alias, then the 10 # VERIFY in
  `backends/pna.py` (sweep-done detection, byte order vs a front-panel marker,
  cal-set activation `,0` vs `,1`, SDATA of the corrected measurement, port power).
  `uv sync --extra gui --extra real` (gotcha #29).
- **vna (Copper Mountain C1209):** S2VNA running with the C1209 plugged in, its
  socket server ON (System > Misc Setup > Network Setup > Socket Server, port
  5025). No vendor VISA needed (pyvisa-py). On that PC, `vna-control\vna.ini`
  with `[hardware] driver = cmt` and `[field] source = ppms`, since the launcher
  only passes `--real`. Then the # VERIFY in `backends/cmt.py`: `TRIG:SING` is
  accepted (channel waiting for a trigger), `*OPC?` returns at the END of the
  sweep, `ABOR` acts while a `TRIG:SING` is pending, one point of
  `CALC1:TRAC1:DATA:SDAT?` against S2VNA's marker, power coupling for S12/S22,
  the model's real frequency range.
- **vna (LibreVNA / Harogic PNB-60):** LibreVNA-GUI (SCPI server, port 19542) or
  VNStudio (System > SCPI > Enable, port 5025) running with the analyser
  connected; `[hardware] driver = librevna` or `harogic` in `vna-controlna.ini`.
  Then the # VERIFY in `backends/librevna.py`: `VNA:ACQ:SINGLE TRUE` starts one
  sweep and the done query (`VNA:ACQ:FIN?` / `VNA:ACQ:RUN?`) never reports a
  stale "done" right after it; on VNStudio the S-parameter must be shown to be
  measured; `VNA:TRAC:NEW` / `PARAM` on LibreVNA-GUI; `VNA:ACQ:SINGLE FALSE`
  restarts continuous sweeping; one point against the program's marker; the
  `DEV:INF:LIM:*` replies vs the envelope.
- **ppms (DynaCool):** MultiVu running on the same PC; `uv sync --extra gui
  --extra real` (MultiPyVu + pywin32). First `run_service.py --real --scaffold`
  (MultiPyVu's own simulation), then `--real` with MultiVu. Check: the adopted
  setpoints match MultiVu's front panel (nothing may move at start or stop);
  `field_max_mT` = YOUR magnet (9, 12 or 14 T) in `ppms-control\ppms.ini`; the
  field status MultiVu reports at field is `Holding (driven)` (else add it to
  `FIELD_HOLDING`); the accepted rate range; whether 0.1 mT / 3 s is the right
  "reached" rule at high field.
- **hf2:** LabOne (HF2 data server + USB driver) + `zhinst-core` matching its
  release. Device id from LabOne, `--real --device devNNNN`. Resolve the VERIFYs
  in `backends/zhinst_hf2.py` side by side with the LabOne UI: PLL nodes and
  `adcselect` numbering for the external reference (and whether the unit needs
  the PLL option), aux fields of the demod sample, the real τ range, and the
  cost of `getSample` at the poll rate over USB.

---

## 11b. Deploying to a machine (added 2026-09-13)

`tools\deploy_lab.ps1 -Target <folder>` puts the whole suite on a PC and proves it
runs: checks git/uv (installs uv if missing; uv brings its own Python), clones or
pulls, `uv sync` for all 9 Python projects (8 until hf2 was added), runs every test suite, runs `run_demo.py`,
then a LIVE check -- starts the clMag service with its venv python (not `uv run`,
gotcha #7), runs `run_lab_demo.py` against it, stops it -- and writes
`deploy_report.txt`. On local disk each project gets `.venv` (what mission-control
expects); inside OneDrive it uses `%LOCALAPPDATA%\uv-venvs` and says so.

```powershell
git clone https://github.com/FlashLukas/AaltoFlow.git C:\AaltoFlow
cd C:\AaltoFlow
powershell -ExecutionPolicy Bypass -File tools\deploy_lab.ps1 -Target .
```

**Its first run on a fresh clone found a real regression** that 297 passing tests
did not: `run_lab_demo.py` asked for detectors `field_measured` / `magnet_current`
-- the ids of scan-core's old hand-written clMag declaration -- while clMag's own
`describe` calls them `measured_field` / `current`. The same instrument had two
id schemes depending on which path built the registry, so a saved recipe could
work against one and fail against the other. Fallback ids now follow the
manifest. Lesson: **unit tests do not cover demo scripts; a fresh-clone end-to-end
run does.** Re-run the deploy script after anything that touches ids or scripts.

Simulation only: vendor runtimes (NI-VISA, NI-DAQmx, Kinesis, IDS peak) are NOT
installed by it -- that is the per-module hardware pass in section 11.

## 11c. The installer (added 2026-09-22)

`installer\` builds **AaltoFlow-Setup-<date>-<commit>.exe** (Inno Setup 6, ~15 MB):
a wizard where you tick the modules to install. Full notes in
`installer\README.md`. It is the "give it to someone else" path; `deploy_lab.ps1`
(11b) stays the developer path, since it also runs the tests.

```powershell
winget install --id JRSoftware.InnoSetup -e --scope user   # once, dev PC only
powershell -ExecutionPolicy Bypass -File installer\build_installer.ps1
```

- **The checkbox list is GENERATED from the module.toml manifests**
  (`installer\gen_components.py` -> `build\components.iss`). The launcher
  discovers modules from those same files, so the installer cannot drift out of
  date: a new module is still just a folder with a manifest. Name, description
  and list order all come from `[module]`.
- **Built from the last COMMIT** (`git archive HEAD`), never the working tree
  (which holds `.venv`, caches, scan output). The version names the revision.
- **Bundles your uv.exe** in `<root>\uv\`, so the target PC needs neither uv nor
  Python. `installer\postinstall.ps1` then runs `uv sync` per module -> one
  `.venv` each, which is what mission-control launches services from.
  `suite-common` is always installed and synced first: mission-control and
  scan-core depend on it by PATH, and `uv sync` fails without the folder.
  The `--extra gui` decision is read from each `pyproject.toml`, not listed.
- **That sync step needs internet** (PyPI, the Python download, and scan-core's
  git dependency aaltoview). It is a tickable task, with a Start-menu
  entry "Rebuild Python environments" to re-run it later -- the answer for the
  lab subnet where PyPI is blocked. Repeating it is safe.
- Per-user, no admin. Default `%LOCALAPPDATA%\Programs\AaltoFlow`. Setup REFUSES a
  folder inside OneDrive (gotcha #8) or longer than 80 characters (PySide6's
  deep paths + the 260-character limit) -- checked in `PrepareToInstall` as
  well, so a silent install gets the same guard. Note a per-user install cannot
  create a folder in `C:\` root: it fails with Access denied.
- **Lab data survives upgrades:** any `<module>\*.ini`, `*calibration*.json` and
  `Calibrations\*` is installed `onlyifdoesntexist` and left on uninstall. The
  rule is generic, so a future module is protected without anyone editing the
  installer (it already caught mag2dcal's `Calibrations\`).
- Uninstall removes code, shortcuts and `.venv`, and sweeps the `__pycache__`,
  `*.egg-info` and `.pytest_cache` that `uv sync` created (Setup never installed
  those, so Inno would otherwise leave the folder as a shell of caches).
- Silent: `/VERYSILENT /DIR=... /COMPONENTS="core,scan,inst\kim" /TASKS="buildenvs"`.
  Component names are `core`, `scan` and `inst\<module key lowercased>`.
- **No admin rights needed** -- but getting there took gotcha #30: a process
  Setup starts cannot follow the junction uv uses for its managed Python, so
  `postinstall.ps1` resolves the real interpreter folder and pins it with
  `--python`. Running Setup as administrator also works and was how the first
  real install got through, but it is a workaround, not the fix.
- **Icons:** `installer\make_icons.py` renders every `<module>\icon.svg` into a
  multi-size `.ico` with Qt's SVG renderer -- the same one the launcher paints
  its cards with -- so the Start menu shows the same picture as the dashboard.
  mission-control and scan-core had no icon and got one in the same language
  (grey chassis, amber for what is live). Setup.exe, the Apps & features entry,
  Mission Control, the Measurement Suite and Rebuild all use them.
- **Window icons (2026-09-22):** every GUI now shows its module's icon in the
  title bar, Alt-Tab and the taskbar. `apply_window_icon(app)` lives in each
  module's `apps/theme.py` (the suite's convention: shared appearance code is
  COPIED per module, like `theme.py` itself), and each entry point calls it
  right after creating the QApplication -- 14 of them: the 11 module GUIs,
  mission-control, scan_builder and suite (zpiezo is headless). It does two
  things, and on Windows both are needed: `setWindowIcon` for Qt, and
  `SetCurrentProcessExplicitAppUserModelID`, without which Windows groups every
  pythonw process under one generic "Python" taskbar button and draws PYTHON's
  icon however the window icon was set. Failures are swallowed: no icon file,
  or a non-Windows box, just leaves the default.
- Every declared extra is synced (`gui` and `real`), not just `gui` -- see
  gotcha #29.
- Verified 2026-09-22 on this PC: partial install (launcher + suite + clMag +
  camera + kim) -> environments built -> the launcher discovered exactly those
  three modules -> kim's service came up on 5567 -> `apps/suite.py` loaded;
  then a re-install ADDED smb and kept a marker written into `camera.ini` and
  clMag's `Calibrations\`; then uninstall left only the calibration files.

---

## 11d. A slim git install: only the modules a PC needs (2026-12-06)

Lukas: "when you install AaltoFlow on a PC it downloads the whole repo with 100
instruments". Kept as ONE repository -- the shared files (control.py,
hwlock.py, secure.py) are byte-identical copies that change together, and
scan-core / suite-common move in step with the modules; per-module
repositories would turn every such change into dozens of commits and let
copies drift. Instead a PC checks out PART of it with git's own sparse checkout
(`suite_common/slim.py`, CLI `tools/pick_modules.py`):

- always the suite (`slim.BASE`: suite-common, scan-core, mission-control,
  tools, installer) and the top folder's files (catalog.json included);
- plus the module folders asked for, by key / folder name; `docs`,
  `front-panels`, `spikes` by name (docs/ holds ~30 MB of videos and flyers).
- `git clone --filter=blob:none --sparse` (a partial clone) downloads the
  files of the checked-out folders only. `git pull` works as always.
- `only` replaces the set, `add` / `remove` change it, `all` = a full copy
  again. A full copy is never made slim by `add` (only by `only`): that would
  take every other module's code off a working PC. `remove` leaves untracked
  files (.ini, calibrations, .venv) where they are -- git never deletes them.
- Mission Control > Add module shows **From this repository (git)** on a slim
  copy: the suite's catalog.json, nothing pre-ticked, Install = `git
  sparse-checkout add` in a thread, then the same environment build as a pack.
  A pack copied into a git copy would land outside git's view instead.
- Ports: see gotcha #51. `deploy_lab.ps1` skips its clMag live check when
  clMag is not on the PC.
