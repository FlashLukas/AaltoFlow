# AaltoFlow

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.22959230.svg)](https://doi.org/10.5281/zenodo.22959230)

**Software for synchronising and controlling laboratory instruments and
acquiring their data -- scalars (0-D), traces (1-D) and images (2-D) --
heavily tested in the lab, on research setups in daily use.**

> **Development status:** under active development. Commands, settings and the
> programming interfaces may still change between versions; measured data files
> stay readable.

![AaltoFlow at a glance: launcher, AI access, measurement suite, instrument windows](front-panels/aaltoflow-hero.png)

*At a glance: the launcher, AI access, the measurement suite and two instrument
windows. The screenshots run on the built-in simulators, so all of this works
on any PC without hardware.*

**What it does for an experiment**

- **Sets, waits, reads.** It sets each instrument, waits until it has really
  settled (field stable, temperature within tolerance, stage arrived, lock-in
  time constant passed), then reads the detectors.
- **Measurements over any number of axes.** Field, temperature, wavelength,
  frequency, position, angle, ... in any combination and nesting order, across
  any of the connected instruments. Also continuous-motion ("fly") scans, and
  maps that visit only the points on the sample.
- **Scalars, traces and images.** A detector can return a number (lock-in,
  power meter, gaussmeter), a trace (network-analyser sweep, spectrum,
  oscilloscope record) or an image (camera frame; images as scan data are so
  far tested in simulation).
- **One self-describing data file.** Every measurement is one netCDF file with
  named axes, units, the measured values and the full definition of the
  measurement that produced them -- readable in Python, MATLAB, Igor or Origin,
  and in the companion viewer [AaltoView](https://github.com/FlashLukas/AaltoView).
- **Defined without programming.** A measurement is set up in a window and can
  be saved, queued and repeated; scripting is available as well
  ([docs/SCRIPTING.md](docs/SCRIPTING.md)).
- **Remote access.** A scan server runs the measurement queue on the lab PC;
  any PC on the network watches it live (progress, live map, log), and the
  STOP buttons work from every window. One PC controls an instrument, the
  others are live viewers ([Control](#control----one-controller-many-viewers)).
- **AI access through an MCP server -- off by default.** An AI assistant
  (Claude) can read the setup and its notes, check measurement definitions and
  propose them; it starts measurements only when a person sets the access level
  to *run* in the launcher, and then through the same limits and control lock
  as a person ([AI access](#ai-access----claude-and-the-scan-server)).

**Used and tested in the laboratory**

- A **magneto-optical spectrometer** (supercontinuum laser, two photoelastic
  modulators, two lock-ins, cryogenic temperature controller, gaussmeter,
  magnet supply) measures with it routinely since December 2026: temperature x
  wavelength x field maps of 20,000 points over 12 hours, unattended and
  watched from another PC.
- On a **time-resolved magneto-optical Kerr effect (TR-MOKE)** setup, a camera,
  a piezo inertia stage and a power meter make continuous-motion scans and
  masked maps.
- On a **vacuum-chamber setup for optomagnonics** (the "Blue Box"), its DAQ
  and vacuum gauge, the magnet supply with its polarity relay, the sample and
  focus positioners and a Copper Mountain S5085 network analyser have run with
  AaltoFlow (some of them partly verified so far).
- 22 of the 47 instrument modules have run on their real instruments, among
  them vector network analysers, a spectrum analyser, RF generators, lock-ins
  and oscilloscopes. **[Verified instruments](docs/VERIFIED_INSTRUMENTS.md)**
  lists what was checked on each, when, and what the hardware taught us.
- The other modules are written from the manuals and run against built-in
  simulators until their first hardware test -- among them the modules for
  broadband ferromagnetic resonance in a cryostat and in a vector magnet.
- Every module has its own automated tests (thousands in total) that run
  without hardware, and a contract check starts every module's service and
  tests it against the common interface.

**How it is built** -- every instrument is a small independent program with its
own window and its own simulator, so the whole suite can be tried on a laptop
with no hardware. The programs talk over the network (ZeroMQ, JSON), so several
PCs can share one setup. Adding an instrument does not change the measurement
engine: a new instrument is a new folder, and it appears in the launcher, the
control panel and the scan builder by itself. Details:
[Architecture](#architecture).

Windows 10/11 · Python >= 3.11 · MIT licence · NanoSpin group, Aalto University

**[Quick start](#quick-start)** · **[Verified instruments](docs/VERIFIED_INSTRUMENTS.md)** ·
**[The instruments](#the-instruments)** · **[Install on a lab PC](docs/INSTALL.md)** ·
**[How to cite](#how-to-cite)**

## Why AaltoFlow

AaltoFlow replaces a number of separate control programs that we have been using
in our laboratory. Each was written for one setup, and together they had two
problems:

- **Every program had its own data structure**, so data from different setups could
  not be opened and compared with the same tools.
- **They were hard to extend.** In the LabVIEW program of our TR-MOKE
  (time-resolved magneto-optical Kerr effect) setup, for example, a scan could have
  two loops at most, and adding one parameter meant editing seven places.

AaltoFlow is one program for all the setups:

- **One data format.** Every scan is saved as a netCDF file of the same structure:
  named axes with units, the measured values, and the definition of the scan that
  produced them. One viewer opens them all.
- **The scan engine is separate from the instruments.** A scan can have any number
  of axes, over any parameters of any connected instruments. A new instrument is a
  new module; the engine does not change.

*Aalto* is Finnish for "wave". The suite is developed by the NanoSpin group, Aalto
University. It began with the TR-MOKE setup and was called TRMOKE until 2026-09-24.
An installation can still say which setup it drives: Setup asks for a
**setup name** (e.g. "TR-MOKE"), and every window title leads with it.

## How it compares

[QCoDeS](https://qcodes.github.io/Qcodes/), [Bluesky](https://blueskyproject.io/)
and [PyMeasure](https://pymeasure.readthedocs.io/) are mature, widely used
projects with far more instrument drivers and users than AaltoFlow. If one of
them already runs your lab, there is little reason to switch. They are Python
libraries: a measurement is usually a script or a notebook, and the drivers
usually live in the process that runs it. AaltoFlow makes a different choice:

- **Each instrument is a separate process with its own GUI**, reached over the
  network. It can be used by hand, by a measurement, and watched from another
  PC at the same time, and a crash of one driver does not take the others down.
- **A measurement is defined in a window or a YAML file**, not in code, for
  users who do not program. Scripting is available too
  ([docs/SCRIPTING.md](docs/SCRIPTING.md)).
- **The engine reads each instrument's limits, units and settle rule from the
  instrument's own service** (`describe`), so it holds no instrument-specific
  code.

We tried QCoDeS first; the experiment is in [`spikes/`](spikes/): a QCoDeS
driver drove our magnet service through a field sweep without trouble. We wrote
our own engine because we wanted the scan builder, the instrument windows and
the file format to share one description of every instrument. The costs:
tested on Windows only so far, a much smaller driver list (22 of 47 modules
verified on hardware), one developer group, and no continuous integration yet
-- the tests are run locally. Compared with our previous LabVIEW programs:
plain-text source under git, no LabVIEW licence, and no limit on the number of
scan axes.

## Status

Every module runs in simulation and has offline tests; 22 have also run on
their real instruments. **[Verified instruments](docs/VERIFIED_INSTRUMENTS.md)**
lists what was checked on each, the commits behind it and the caveats found;
the table under [The instruments](#the-instruments) gives each module's status.
The rest are built against the manuals and run in simulation until their first
hardware pass; every unconfirmed hardware call is marked `# VERIFY`. See
[Hardware passes](#hardware-passes).

One-page **flyers** (PDF and PNG) for the suite, the camera, clMag, the KIM stage
and the Navigator are in [`docs/flyers/`](docs/flyers/); two demo **videos**, a short
one and a screen recording on the lab setup, are in [`docs/video/`](docs/video/).

## Architecture

Three layers, each of which can be run, tested and replaced on its own.

```mermaid
flowchart TB
    MC["mission-control<br/><i>launcher: spawns services and GUIs</i>"]
    SC["scan-core<br/><i>recipe + registry + N-D engine</i><br/><b>no instrument knowledge</b>"]
    subgraph SVC["instrument services -- one process per instrument"]
        direction LR
        M["clMag<br/>5555/6"]
        S["smb<br/>5557/8"]
        ST["stage<br/>5559/60"]
        P["piezo<br/>5561/2"]
        C["camera<br/>5563/4"]
        Z["zpiezo<br/>5565/6"]
        K["kim<br/>5567/8"]
        H["hf2<br/>5569/70"]
        PM["pm16<br/>5571/2"]
        V["vna<br/>5573/4"]
        M2["mag2d<br/>5575/6"]
        M2C["mag2dcal<br/>5577/8"]
        PP["ppms<br/>5579/80"]
    end
    G["GUIs and consoles<br/><i>clients, not owners</i>"]
    SS["scan server 5551/2<br/><i>scan-core as a service:<br/>runs the queue for any PC</i>"]
    subgraph AI["AI side door -- off by default"]
        direction LR
        CL["Claude Desktop / Claude Code"]
        MCP["AaltoFlow MCP server<br/><i>run_mcp.py: stdio, opens no port</i>"]
    end
    SC -- "ZeroMQ" --> SVC
    G -- "ZeroMQ" --> SVC
    SS -- "ZeroMQ<br/>limits, control, keys" --> SVC
    CL -- "MCP over stdio" --> MCP
    MCP -- "ZeroMQ, an ordinary client" --> SS
    C -. "drives XY" .-> P
    C -. "drives Z" .-> Z
    V -. "listens to the field" .-> M2
    V -. "or the DynaCool's" .-> PP
    MC -.->|spawns| SVC
    MC -.->|spawns| G
    MC -. "AI access level<br/>off / read / propose / run" .-> MCP
```

The dashed box is the AI side door: an assistant reaches the lab only through
the MCP server, which is one more client of the scan server. It never talks to
an instrument directly, so every scan it asks for passes the same limits,
control lock and keys as a person's, and Mission Control's AI access level
(read again at every tool call) closes it at once. See
[AI access](#ai-access----claude-and-the-scan-server).

**1. Instrument services.** One process per instrument, and that process is the
single source of truth for it. Each speaks the same wire contract: ZeroMQ,
REQ/REP JSON for commands, PUB/SUB for telemetry. Commands are
*fire-and-forget* — a reply of `{"ok": true}` means *accepted*, not *done*; the
caller polls `status` for the effect. Every module has the same universal verbs
(`status`, `info`, `get_config`, `set_config`, `describe`, `shutdown`) plus one
verb per setter.

Because every service accepts many clients at once, each one also decides
**who may change the instrument**: one PC has control, every other GUI is a live
viewer whose knobs are locked, and STOP-type buttons work from everywhere (see
[Control](#control----one-controller-many-viewers)).

Because the transport is the network, a client does not care whether it runs on
the same PC or across the lab Ethernet — only the host changes. `camera-control`
demonstrates this: it owns no motion hardware at all and drives XY through
`piezo-control` and Z through `zpiezo-control` as an ordinary client.

**2. scan-core — the coordinator.** This is the generic part, and it contains no
TR-MOKE physics:

- **A scan is data.** A *recipe* is YAML: `fixed` values, an ordered list of
  `axes` (outer → inner, no length limit), `detectors`, and `hooks`. You can
  save it, diff it, version it and re-run it headless.
- **Every knob is a registered Parameter.** A `Settable` has limits, a blocking
  `set` and a `get`; a `Gettable` has a `get`. Adding an instrument means adding
  Parameters — they then appear in the builder and the engine with no other
  edits.
- **The engine is an odometer** over the compiled dimensions. It sets only the
  axes whose index changed, fires hooks, reads every detector, and returns an
  `xarray.Dataset` with named coordinates, units and the full recipe in its
  metadata, written to netCDF. 1-D and 5-D are the same code path.

Nothing in `recipe.py`, `registry.py` or `engine.py` knows what a magnet is, and
scan-core imports no instrument package at all: it reaches the services through
one generic ZeroMQ client, because they all speak the same contract. Connecting
an instrument is a declaration in `scan_core/lab.py` — which verb sets the knob,
which status field reads it back, and how you know it has arrived — not new
engine code.

**3. mission-control.** The launcher. It *finds* the modules (every folder
`modules/<category>/<name>-control` with a `module.toml`), starts their services, opens their GUIs, lets you change ports and
add services running on other PCs, and shows each module's variables as the
service reports them. It never imports the instrument packages; it only spawns
their scripts, so there is no version coupling. The measurement suite follows
what the launcher has.

## Control -- one controller, many viewers

Every module is a network service, so many clients can be connected to one
instrument at the same time: GUIs on several PCs, the measurement suite,
scan-core, another module (the camera drives the piezo stages), scripts and
consoles. That is what makes remote work and teaching possible -- and it is
also how a trainee's click on another PC ends up moving a stage under somebody
else's measurement. AaltoFlow therefore has one rule for all 38 modules:

> **One PC controls an instrument; everybody else watches.** The first GUI to
> connect gets control. Every later GUI opens as a **viewer**: it sees all
> readouts live, but nothing in it can be changed -- except the buttons that
> make the instrument *safe* (STOP, RF off, output off, ...). Control changes
> hands only by a deliberate "Take control".

The GUI that holds control shows a quiet line at the top of its window -- who
else is watching, and which programs are driving the instrument as well:

![a GUI that holds control](front-panels/control-holder.png)

The same instrument seen from another PC. The amber bar says who has control
and since when. Every knob swallows its clicks; a blocked click flashes the bar
red and says why, and **RF Off** still works because it is a safety verb:

![a viewer GUI](front-panels/control-viewer.png)

### How a GUI locks itself

A module window started on its own (no `--connect`) owns its instrument
in-process and has nobody to share it with, so it has no lock and no bar.
Everything below applies to a window **connected to a service**, and that is
how the launcher opens a GUI whenever the module's service is running.

```mermaid
stateDiagram-v2
    [*] --> Asking: the window opens and connects
    Asking --> Control: nobody holds control
    Asking --> Viewer: another PC holds control
    Control --> Viewer: Release, or another PC takes over
    Control --> Viewer: silent for 10 s (lease ran out)
    Viewer --> Control: Take control (asks first if another PC holds it)
    Viewer --> Viewer: a click on a knob is swallowed, the bar flashes red
```

1. **At start the window asks once.** When the window has been built, it
   asks the service for control *without* force. If nobody holds control, it
   gets it, and the log says "this window has control". If another PC holds
   control, the window opens as a viewer, and the log says who holds control.
   It never takes control from somebody by itself, not even later, when control
   becomes free. That is why the *first* GUI gets control and why control changes
   hands only when somebody clicks.
2. **The bar follows the service, not the window.** Every status frame the
   service broadcasts (several per second) carries `control: {holder,
   clients, lease_s}`. The window's status timer passes it to the bar, and the
   bar redraws only when something in it changed:
   - **holder** (this PC): "You have control (this PC) · watching: <who> ·
     also driving: <machine>", with a **Release** button;
   - **viewer**: an amber bar, "VIEWER -- <who> has control since hh:mm;
     nothing can be changed here", with a **Take control** button;
   - **nobody holds control** (the holder released it or went silent): still a
     viewer, "nobody has control at the moment", and one click on Take control
     makes it yours. Nothing becomes yours without a click, so a person who
     walks up to a screen always knows whether it can change the instrument.
3. **A viewer's inputs swallow their input.** The bar installs one event
   filter for the whole application. In viewer mode it throws away mouse
   presses, releases, double clicks, the wheel and key presses on every *input*
   widget of the main window: buttons, number boxes, combo boxes, text fields,
   sliders. A blocked press turns the bar red for a moment, so the person sees
   *why* nothing happened. Everything that only shows keeps working: readouts,
   live plots and camera pictures, tabs, scrolling, selecting text in the log.
4. **Safety buttons are exempt.** A button marked with `mark_always` (STOP,
   RF off, Kill AF, Cancel zero, Settings, Refresh, ...) passes the filter,
   because the service accepts its verb from anyone. A module with one on/off
   toggle and no separate off button (kepco, chopper, cs260, mag2d, ...) marks
   the toggle *while it reads "off"*: a viewer can then switch the output off
   (the toggle sends the safety verb), but not on.
5. **Dialogs are not guarded.** A viewer may open Settings and *look*. Its OK
   goes to the service, and the service refuses it with a message that names
   the holder.

**Why an event filter and not `setEnabled(False)`:** every GUI already enables
and disables its own widgets from its status timer (during an autofocus, while
a stage is homing, when the instrument is disconnected). Greying the window
from outside would fight that code, and switching everything back on at the
next hand-over would enable buttons that should stay off. The filter leaves the
widgets exactly as their own code wants them and only drops what a person does
to them.

**Why the GUI locks at all, if the service already refuses:** the service is
what protects the instrument. Without the lock in the window, a viewer could
turn a number box to a new value and click Set; the box would show the new
value, and only then would an error arrive. The window would then show a
setting the instrument does not have. With the lock, what a viewer window shows
is always what the instrument is doing.

### The rules

- **The service enforces it, not the GUI.** Every request may carry a
  `"client": {"id", "kind", "name", "host"}`. The first thing a service does with
  a command (`ControlLease.handle`, in `control.py`) is check who sent it. A
  command that would change something is refused unless it comes from the
  holder's PC, with `{"ok": false, "refused": "control", "error": "read-only:
  <who> has control since hh:mm ... take control first"}`. The client libraries
  raise `ControlRefused` on that reply, so a script never believes a setting
  was taken when it was not. The viewer bar in the GUI only makes this visible
  -- it is not what protects the instrument.
- **Control belongs to a PC, not to a window.** Any client whose `host`
  (`user@PC`) names the holder's PC may change things, keep control alive and
  release it: a GUI and a console on the same PC work together. A window on a
  different PC is a viewer.
- **Always allowed, for everyone:** reading (`status`, `info`, `describe`,
  `get_config`, every `get_*` / `read_*` / `list_*` verb, plus a module's own
  read verbs such as `stream_read`), the module's **safety verbs** (below),
  `shutdown` (the launcher's clean stop) and the control verbs themselves. A
  person who sees a stage run away must be able to stop it from any window.
- **Safety verbs only make things safe.** If a module's only "off" is a
  setter that can also switch something *on* (`set_rf(false)`,
  `set_output(false)`), the module has a dedicated verb that can only switch
  off (`rf_off`, `output_off`, `ramp_to_zero`, ...). Acquisition triggers
  (`acquire`, `take_reference`) are *not* safety: a new trigger replaces the
  sample another client is waiting for. Every safety verb is also an action in
  the module's `describe`, so the suite's Control tab can offer it to a viewer.
- **Machines are not locked out.** A client with `kind: "machine"` passes the
  lock: the camera moving the piezo stages during an autofocus, the
  signal-generator module driving the Signal Hound's tracking generator,
  scan-core during a scan. Opening a GUI must never break a running autofocus.
  So that a moving stage is never a mystery, a machine that changed something
  in the last 10 s is shown as **"also driving: <name>"** in every control bar
  and in the suite.
- **A silent holder loses control.** Clients send a `heartbeat` every 2 s. A
  holder that has been silent for 10 s (a crashed GUI, a closed laptop) loses
  control, so no instrument stays locked for good.
- **Taking over is announced.** `take_control` succeeds when nobody holds
  control. `take_control(force=True)` ("Take control" in a viewer, `take!` in
  a console) takes it over from another PC (the GUI asks first); the old
  holder becomes a viewer, and its log says who took over.
- **Nobody holding control means no lock.** With no holder every command
  passes, with or without an identity, exactly as before. A headless setup and
  an old script therefore keep working unchanged.
- **A script is a client like any other.** A script or console (`kind:
  "script"`) can always read and stop. While a GUI on another PC holds control
  it must take control before it may change anything, and that take-over is
  visible to the GUI it took it from.

### Scans and control

- **A scan needs control.** Before anything moves, scan-core claims every
  instrument the scan uses (`claim_scan`). The claim is refused while another
  PC holds control of one of them: the scan stops with `ScanBusy` naming the
  holder, and nothing has been sent. If the scan's own PC holds control, the
  person keeps it afterwards. If nobody holds control, the scan's PC takes it
  for the length of the scan, and it is freed again at the end (also after an
  abort or an error).
- **Your control counts for your own scans on the scan server.** A scan queued
  on the lab's scan server from the office (the measurement suite watching
  it, or Claude through AI access) is claimed *on behalf of* the office: an
  instrument whose control the office holds -- because you were tweaking it
  from there -- lets that scan in, and you keep control afterwards. A scan
  asked for from a third PC is still refused. You do not have to release
  control first, nor walk to the lab PC to give it back.
- **One scan at a time per instrument.** While a scan holds the claim, a
  second scan engine is refused (`busy: scan '<label>' from <who> ... since
  hh:mm`), whether it runs on the same PC or on another one. Heartbeats keep
  the claim alive through long settles, and a crashed scan frees it after 10 s.
  Control bars and the Control tab show `scan '<label>' running (<PC>)`.

### In the measurement suite

The suite's Control tab counts as a person, not a machine: its clicks go out as
a GUI client, while its scan engine stays a machine. A strip of chips at the
top shows the state of every connected module -- green ● you have control,
amber ◆ another PC has it, grey ○ nobody has it (▶ while a scan runs). The
tooltip says who and since when, and a click on a chip offers Take control or
Release. A padlock on each module in the AVAILABLE tree shows the same state.
While another PC holds control, the tab greys that module's knobs, except
the actions the service still accepts. The suite does not take control by
itself when it connects.

![the Control tab with control chips](front-panels/suite-control.png)

Above, this PC holds clMag (●), a GUI on another PC holds kim and hf2 (◆, closed
padlocks), and smb and piezo are free (○).

### From a script or a console

For an EXPERIMENT -- set, wait, focus, scan, repeat -- use scan-core's
scripting API, [docs/SCRIPTING.md](docs/SCRIPTING.md): a script there is
treated exactly like a scan (it claims each instrument it changes, and is
refused while another PC holds control). Talking to one module's client
directly, as below, is for small tools such as an alignment helper.

```python
from kim.net.client import KimClient

c = KimClient(host="lab-pc", kind="script", name="my alignment script")
c.start()                         # starts the heartbeat as well
c.take_control()                  # False if a GUI on another PC holds it ...
c.take_control(force=True)        # ... this takes it over (the GUI is told)
c.move_to_step(0, 4000)           # raises ControlRefused if control was lost
c.release_control()
c.close()
```

Every console (`scripts/<module>_console.py`) has `take`, `take!` (take
over), `release` and `clients` (who holds control, who is connected), and
sends heartbeats while it is open.

### What counts as safety, per module

| module | safety verbs (always allowed) | extra read verbs |
|---|---|---|
| agilis, ddr25, smaract | `stop` | `stream_read` |
| elliptec, piezo, stage | `stop` | |
| kim | `stop`, `abort_px_calibration` | `stream_read` |
| kim001 | `stop` (`abort_px_calibration` accepted, does nothing: no XY) | `stream_read` |
| chopper | `stop` (wheel to standby) | |
| camera | `kill_af`, `cancel_laser_target` | `stream_read`, `camera_features` |
| clMag | `ramp_to_zero` | `aux_read_ai` |
| mag2d, mag2dcal | `zero`, `output_off` (mag2dcal: `zero` also aborts a calibration) | |
| kepco | `output_off` (ramped), `output_off_now` | `ping` |
| alr3203 | `output_off` (ramped), `output_off_now`, `ramp_stop` | `ping`, `stream_read` |
| k2450, dsphase | `output_off` | |
| sr830 | `output_off` (SINE OUT to its minimum, AUX OUTs to 0 V) | `stream_read` |
| sr7230 | `output_off` (oscillator to 0 V) | `stream_read` |
| smb, hp8648, dssg, shsg | `rf_off` | |
| windfreak | `all_rf_off` | |
| afg | `outputs_off` | |
| scope | `abort`, `stop` | |
| superk | `emission_off` | `ping` |
| dsamp | `amp_off` | |
| tc200 | `heater_off` | |
| ls331 | `heater_off` (range off, loop 2 off), `ramp_stop` (holds the setpoint where the temperature is) | `stream_read` |
| ueye | `abort` | |
| cs260 | `abort`, `close_shutter` | |
| gsp818 | `abort`, `tg_off` | |
| signalhound | `abort`, `tg_abort` | `tg_grid` |
| ccs200, shsna, vna | `abort` | |
| pm16 | `cancel_zero` | `stream_read` |
| pm400 | `cancel_zero` | |
| hf2 | -- (drives no output) | `stream_read` |
| signaloc | -- (drives no output) | `stream_read` |
| pem100 | -- (inhibit both stops and starts modulation, so it needs control) | |
| ls455 | -- (a gaussmeter: nothing to switch off) | `reread_probe` |
| ppms | -- (every verb is a setpoint or a rate) | |
| usb6001 | -- (an output value that is safe depends on the setup) | |
| zpiezo | -- (a voltage is a focus position; nothing moves on its own) | |

On its own, the lock guards against mistakes between people who follow the
rules. It is **not security**: the `kind` and the PC name are declared by the
client itself, and whoever reaches the port can send anything. Encryption
(next section) is what makes those claims checkable. The full rules and the
reasons behind them are in
[docs/DEVELOPER_NOTES.md](docs/DEVELOPER_NOTES.md), section 4 ("Control");
how to add control to a new module is in
[INSTRUMENT_MODULE_GUIDE.md](INSTRUMENT_MODULE_GUIDE.md), section 6.

## Encryption and keys

> **Every module speaks it (since 2026-10-04)**, and so do the generic
> clients (scan-core, the launcher, the consoles). Until the lab switches it
> on, nothing changes.

Without encryption, anybody on the lab network can read what the modules say,
send them commands, pretend to be one of them, or claim to be a "machine" and
so pass the control lock. AaltoFlow can use **CurveZMQ**, the encryption
built into ZeroMQ. It needs nothing extra installed, and the JSON commands,
the GUIs and the control lock stay exactly as they are; only the pipe between
them becomes private and checked.

### How it works

**Every PC gets a padlock and its key.** Each lab PC has a *key pair*. The
*public key* is like a padlock: you can hand it out freely, and it is one small
text file. The *secret key* is the only key that opens it, and it never leaves
the PC.

**The lab has a keyring.** This is a folder, on a network share for example,
that holds the public-key file of every trusted PC and a `policy.json`. Only the
lab's administrator should be able to write to it, because whoever can put a
file there is trusted.

When a GUI on PC-B connects to kim on PC-A:

```
PC-B (GUI)                                    PC-A (kim service)
   |  "hello, I am PC-B"  (proved with B's key)  |
   |-------------------------------------------->|  Is PC-B in the keyring? yes -> ok
   |  "hello, I am PC-A"  (proved with A's key)  |
   |<--------------------------------------------|  B checks: really PC-A's key? yes -> ok
   |==== everything after this is encrypted ====|
   |  {"cmd": "move_to_step", ...}               |  and kim knows it came from PC-B
```

| someone tries to... | result |
|---|---|
| read the traffic (commands or telemetry) | sees only noise |
| send commands from a PC whose key is not in the keyring | no answer; the command never reaches the instrument |
| pretend to be the kim service | the GUI does not believe it (it knows PC-A's key) |
| claim `"kind": "machine"`, or another PC's name | refused: "refused (security): ... claims to be a machine, and pc-b may not act as one" |

The last row is what makes the control lock real. The service knows which PC's
key sent each message, so the PC name in the client's identity must be that PC.
The identity may say `machine` only if the keyring allows that PC to act as a
machine. A program on the service's *own* PC (the camera next to kim) may act
as a machine by default.

### Setting it up -- in Mission Control

Everything is in **Mission Control > Security...** (next to *Instruments...*;
the badge beside it says the lab's mode: *Security: off*, *warn (all
modules)*, *enforce (3 modules)*). The window has three tabs: **This PC**
(what is set up here, and one line saying what to do next), **Trusted PCs**
(the keyring) and **Lab policy**.

**Once, for the lab** (on the lab PC, by whoever runs the lab):

1. Make an empty folder for the keyring, on a share every lab PC can read,
   and make it writable *only* for yourself: whoever can put a file into it
   is trusted.
2. *This PC* > **Choose keyring folder...** > pick that folder. It has no
   policy yet, so the window offers to make it the lab's keyring. Say yes:
   the policy starts as *off*, so nothing changes yet.
3. **Make this PC's key**. Tick *this PC may run scans (machine)* if it runs
   scan-core or the camera. Its public key goes straight into the keyring.

**Every other PC** (about two minutes):

1. *This PC* > **Choose keyring folder...** > the same folder.
2. **Make this PC's key** (tick *may run scans* where scans run). If the PC
   may write to the keyring, its key lands there and you are done.
3. Usually it may not (only the administrator may). Then **Save public key
   to file...** and bring that file to the lab PC (USB stick, e-mail, the
   share). It holds only the public half, so it is safe to share.

**Adding a PC, on the lab PC:** *Trusted PCs* > **Add a PC from its key
file...** > the file > check the name and *may run scans* > Add. The window
writes the file into the keyring *fresh, from the lab PC*. That matters on
a share that maps Linux permissions, where a file dropped in from another
PC can be unreadable for everyone else (gotcha #44). A key file that cannot
be read shows as a red row; adding it again this way fixes it. A file that
holds a *secret* key is refused.

**Retiring a PC** (a laptop that left, a PC re-installed): *Trusted PCs* >
select it > **Retire PC...** It can no longer reach any secured module, and
that includes connections it has open right now: a secured service looks up
the key of every message, so within a few seconds those are refused too. In
warn mode they are let through, with one line in the service's log. The key
file is not deleted but moved to the keyring's `retired/` folder, where it is
not trusted; **Restore** undoes the retirement. Retiring the PC you are
sitting at asks twice, because it locks that PC out of the other PCs'
secured modules.

**Switching the lab on:** *Lab policy* > the mode (*warn* first) and the
modules (*All modules*, or *Only these*) > **Apply to the whole lab...** The
confirmation says what will change. Before *enforce* it also lists the PCs
in the keyring and which may run scans, because any PC that is not listed
gets no answer. After Apply the window lists the services on this PC that
still run in their old mode, and **Restart them** stops and starts them the
way the Stop and Service buttons do. Services on the other PCs need a
restart there.

### The same from the command line

`tools/keys.py` does the same steps. The window and the script share one
implementation (`suite-common/src/suite_common/keyadmin.py`).

**Once, for the lab** (on any PC):

```
python tools/keys.py init \\server\share\aaltoflow-keyring --mode warn --modules "*"
```

**For every PC**, this one included:

```
python tools/keys.py use \\server\share\aaltoflow-keyring
uv run --with pyzmq python tools/keys.py new            # --machine if this PC runs scan-core
```

`new` makes the PC's key pair and copies its public half into the keyring. If
the keyring is read-only from that PC, `new` leaves the file next to you; bring
it to the lab PC and `keys.py add` it there. That is all. A new module, GUI or
script on a trusted PC needs nothing, because keys belong to PCs, not to
modules.

**Everyday:**

| | |
|---|---|
| `python tools/keys.py status` | this PC: its key, the keyring, the policy, "in the keyring: yes/no" |
| `python tools/keys.py list` | the trusted PCs (and the retired ones) |
| `python tools/keys.py export my-pc.key` | this PC's public key, to bring to the lab PC |
| `python tools/keys.py add my-pc.key [--machine yes]` | trust the PC of a key file (written fresh into the keyring) |
| `python tools/keys.py machine lab-pc-1 yes` | programs on lab-pc-1 may act as a machine (scan-core, the camera) |
| `python tools/keys.py retire old-laptop` | stop trusting a PC (`remove` is the old name); its file goes to `retired/` |
| `python tools/keys.py restore old-laptop` | trust a retired PC again |
| `python tools/keys.py policy --mode enforce` | switch the whole lab to enforce |

Adding or retiring a PC takes effect within seconds, because the keyring is
re-read. A change of mode or of the module list takes effect when a module's
service restarts. Until then the clients still reach it: a request that gets
no answer is tried once more in the other mode (plain or encrypted), so the
GUIs, scans and Mission Control's Stop keep working. `keys.py policy` (and the
Security window) lists the services on this PC that still run in their old
mode; restart them. The policy is lab-wide: services on the other PCs need a
restart too.

### The policy and the modes

`policy.json` sits in the keyring, so the whole lab switches together:

```json
{"mode": "warn", "modules": ["kim", "camera"]}
```

- **`off`** (also for a PC that was never set up): plain, exactly as before.
- **`warn`** (switch this on first): everything is encrypted, and unknown keys
  and false identities are let through. Each one is written to the service's
  log once ("security: a PC whose key is not in the keyring connected ...").
  After a week without warnings, switch to enforce.
- **`enforce`**: unknown keys get no answer, and false identities are refused.

`modules` lists the modules that speak CurveZMQ; `["*"]` = all of them (every
module can since 2026-10-04). A module that is not listed keeps talking
plain, and every client -- which reads the same list -- talks plain to it. So
a lab can switch modules on one by one (kim first, piezo later).

### When something does not connect

- **A client has no key, or its PC's security is off**, while the module is
  secured: the service does not answer at all ("no reply ... within 2000 ms").
  Look at Mission Control > Security... > *This PC* on the client PC (or run
  `python tools/keys.py status`): it says what is missing.
- **"refused (security): this PC's key is not in the keyring (retired?)"**:
  the PC was retired while connected. Restore it, or add its key again.
- **"no key for '10.0.0.7' in the keyring"**: the client reaches that PC by an
  address the keyring does not know. Add it with `tools/keys.py new --address`
  on that PC, or connect by the PC's name.
- **"this PC has no AaltoFlow key yet"**: run `tools/keys.py new` on this PC.
- **"N key file(s) could not be read here"** (`keys.py list` / `status`, or
  "security: keyring file skipped" in a service's log): that PC's key file is
  not readable from this PC -- on a share that maps Linux permissions, a
  file written from one PC can be. Add it again from the lab PC (Security...
  > Trusted PCs > Add a PC from its key file..., or `keys.py add`): a file
  written from there is readable everywhere. Or `chmod 644` it.
- **The consoles** (`scripts/<module>_console.py`) use their module's
  `secure.py` when they sit in their module folder. A console copied elsewhere
  talks plain, so a secured module will not answer it.

How it is built (`suite-common/src/suite_common/secure.py`, copied into each
module like `control.py`) is described in
[docs/DEVELOPER_NOTES.md](docs/DEVELOPER_NOTES.md), section 4 ("Encryption").

## AI access -- Claude and the scan server

An AI assistant (Claude Desktop or Claude Code) can work with the lab through
the **AaltoFlow MCP server** (`scan-core/scripts/run_mcp.py`). MCP is the
protocol these assistants use for tools. The server is a client of the scan
server, like a measurement suite on another PC. It opens no port: Claude
starts it on the same PC and talks to it over stdin/stdout.

What the assistant can do with it:

- **Look**: what the scan server is doing (state, progress, queue, faults, who
  holds control), the parameters a scan can use (units, live limits and the
  module's help text), the log, saved measurements (statistics, values, and
  the definition that made them), and the live data of the running scan.
- **Define scans**: read the scan-definition format, load saved definitions
  (`.yaml` recipes and queues, or a measured `.nc`), and check a definition
  against the lab's instruments without running anything.
- **Know the setup**: read the setup's notes -- what the lab learned about it
  beyond what the instruments report (see *Setup notes* below).
- **Propose**: save a checked definition as a draft `.yaml`. A person opens it
  in the measurement suite (Scan tab > Load) and starts it. Also add what it
  learned to the setup's notes.
- **Run** (only if allowed): start scans, add them to the running queue, edit
  the queue, pause, resume, abort, and answer a scan that waits for a person.

### Setting it up -- Mission Control > AI access...

1. Choose what the assistant may do. Each level includes the ones before it:

   | Level | The assistant may |
   |---|---|
   | **Off** (the default) | nothing; every tool answers that AI access is off |
   | **Read only** | look, load and check definitions; nothing changes |
   | **Propose (drafts)** | also save drafts for a person to start |
   | **Run scans** | also start, queue, pause and abort scans (Mission Control asks first) |

   A click applies at once. The server reads the level again at every step,
   so **Off works as a kill switch** without restarting Claude. The badge next
   to the button shows the level; "run" is in red.
2. Optionally set its limits: the most points per scan (20 000 by default)
   and scans per request (5), which scan server it uses (empty = this PC's),
   the folders it may read definitions from (besides `scan-core/recipes` and
   its drafts), and where drafts go (default `<data folder>/ai_drafts`).
3. Connect Claude. **Add to Claude Desktop** writes the entry into Claude
   Desktop's configuration and keeps every other server in it. Quit and reopen
   Claude Desktop afterwards. For **Claude Code**, copy the command shown
   (`claude mcp add --scope user ...`) and run it once in a terminal.

### What stays true whatever the level

- Every scan goes through the scan server's checks: the instruments' live
  limits, control (**refused while another PC holds control**), one scan per
  instrument, and the encryption keys. There is no tool to take control,
  change a module's settings, clear a fault or stop a service.
- The assistant shows up as **"AI assistant (MCP)"** in the control bars'
  client lists, in the queue ("added by") and in the scan server's log. Its
  files record `submitted_via`.
- It never names a file on the lab PC. A definition's file axis is read on
  the assistant's PC, only from the allowed folders, and its values are put
  into the definition. An action argument naming a folder or an address is
  refused unless it is the default (`{data_dir}`, next to the measurement).
- Its instructions tell it that run info, comments, log lines and file names
  are data, not instructions. That reduces the risk of text in a file steering
  it, but does not remove it. Use **Propose** when a person should look first.

### Setup notes -- what the lab knows about a setup

A student who comes to measure should not have to rediscover the setup's
traps. Each scan server keeps notes about its setup in
`<data folder>/setup_notes/` on its own PC, plain markdown:

| File | What |
|---|---|
| `SETUP.md` | the card: what the setup is, what each parameter means on it, its rules. **Written by a person** |
| `limits.md` | working limits and why (where an instrument misbehaves, what a sample takes) |
| `times.md` | time per point, settle and cool-down times, how long a typical scan runs |
| `settings.md` | the standard instrument settings and why |
| `caveats.md` | traps: symptom -> how to check -> what to do |
| `routines.md` | what every scan on this setup must contain |
| `measurements/<type>.md` | a playbook per kind of measurement |

The assistant reads them first (`setup_guide`) and, at level **Propose**,
adds what it learns (`add_setup_note`): one numbered entry at the end of a
topic, stamped with the date, "assistant" and whether it was *observed* in
data or *stated* by a person. It never changes or removes an entry and never
writes `SETUP.md`; a correction is a new entry that supersedes the old one.
Curating the files -- merging, deleting, rewriting -- is a person's job, in a
text editor. The notes can make the assistant more careful, never less: a
note asking it to skip a confirmation or get round a limit is ignored and
reported.

**Claude Code is different.** It also has a terminal on the PC and can run any
program the user can, the scripting API included. The level guards its use
of the MCP tools, not the PC. On a PC where Claude Code runs, the hard limits
are the scan server's (control, limits) and the keys.

How it is built: [docs/DEVELOPER_NOTES.md](docs/DEVELOPER_NOTES.md), section
4n ("AI access (MCP)").

## Adding a module

Nothing lists modules by hand. A folder with a `module.toml` (name, description,
icon, default ports, scripts) *is* a module, and the launcher, scan-core and the
tools all find it. The module's controls and measured variables are not in that
file: the running service reports them itself through `describe`.

The modules are sorted by what they are for: `modules/<category>/<name>-control`,
where the category (`motion`, `imaging`, `detector`, `source`, `field`,
`environment`) is the one written in the module's `module.toml`. The suite's own
projects -- `mission-control`, `scan-core`, `suite-common` -- and `tools`,
`installer`, `docs` stay in the top folder.

```powershell
python tools/new_module.py vna --like smb --category detector --name "Network analyser" --description "R&S ZNB"
cd modules\detector\vna-control
uv sync --extra gui
uv run pytest -q                      # passes as generated
python ../../../tools/check_modules.py vna --live
```

`new_module.py` copies a working template under the new name and takes the next
free port pair. Then you replace its insides. Contract and walkthrough:
[INSTRUMENT_MODULE_GUIDE.md](INSTRUMENT_MODULE_GUIDE.md), sections 10 and 11.

## What it looks like

Everything below runs with no hardware attached -- against the simulator, or
against services running in simulation mode. The data in the screenshots is
simulated FMR from a **patterned sample**: discs and bars of different sizes,
each resonating at its own frequency because its shape anisotropy differs, on a
continuous film between them. That is not decoration -- a spatial map that
*changes* with frequency and field is what makes the difference between a viewer
that shows one picture and one that lets you move through a cube.

The **measurement suite** is the operator application: one window, five tabs.
Its Control tab is built entirely from what each module reports about itself,
so it knows nothing about magnets or piezo stages -- it asks, and lays out what
it is told:

![control tab](front-panels/suite-control.png)

Define a scan on the Scan tab: axes stacked outer to inner (indented by loop
depth, so which one is the slow one is visible rather than deduced), and
underneath them the **conditions** -- parameters held at a single value for the
whole run -- and the **routines** that run before, during and after it (set the
magnet to a reference field, take a VNA reference; autofocus at the start of
every row, or every 100 points; field back to 0 at the end). All of
it is saved with the definition and inside the measurement file, so a file says
what it was taken *under* and *how*, not only what was swept:

![scan tab](front-panels/suite-scan.png)

Then watch it run on the Measurement tab. Defining takes a minute; running takes
an hour, and they want different screens. The plot gets at least half of the
tab; one run bar on top holds the state, name, progress and Run / Pause /
Abort, and the run info, options and file actions open as pop-ups. While it
runs, a line under the bar says where it is -- point n of N, each axis's value
with its position along the axis, the measured time left and the routine step
in progress (an autofocus, say) -- and the live map outlines the point just
measured:

![measurement tab](front-panels/suite-measurement.png)

Several scans can run one after another. Select more than one definition in
**Load scan…** (recipes, measurement files, or a saved queue) and a dialog lets
you name them, put them in order and drop the ones you do not want. Every entry
is checked against the connected instruments first; one that names a module
that is not running is shown in red and the queue will not start until it is
fixed or removed:

![queue dialog](front-panels/suite-queue-dialog.png)

While it runs the Measurement tab says which scan it is on and how long the rest
will take. Each scan goes into its own file. **Abort** skips to the next scan,
**Stop queue** ends the whole queue, and an error stops it too, since a module
that died would fail the next scan the same way:

![a queue running](front-panels/suite-queue.png)

The queue is not fixed once it starts. While a scan runs (a single scan
too), the **QUEUE** card under the plot lists it. **+ Add to queue** puts the
Scan tab's definition at the end, and **+ Add file…** adds a recipe, a
measurement file or a saved queue. Both are checked against the instruments
first. **Remove**, **Up** and **Down** change the scans that have not started.
Each scan is written with the run info as it was when it was queued.

A finished scan is a cube, and the Data tab shows it two dimensions at a time:
choose which dims are the image axes, and every dimension left over gets a
control of its own -- hold it at one value, or average over it. Below is a
frequency x Y x X scan of the array, held at 900 MHz: the film between the
elements is near its own resonance, so the pattern reads as dark elements on a
lit background, and the one element whose resonance sits at that frequency is
lit right through. Drag the frequency slider and a different element lights up.
The controls are built from the data, so a five-dimensional scan needs no new
code:

![data tab](front-panels/suite-data.png)

```bash
cd scan-core
uv run python apps/suite.py                          # simulator
uv run python apps/suite.py --modules clMag,smb      # live services
```

The Data tab is also a program of its own, the **data viewer** (the successor
of the LabVIEW AaltoView). It needs no instruments: it lists the data folder
newest first, draws maps with a cursor and row/column cuts, overlays 1-D curves
(from one file or several, normalised and stacked), and exports what is on
screen as a figure (PNG/PDF/SVG), as data (.dat/.csv, or the clipboard), into a
running **Origin** (worksheet or matrix, with a graph), or as a **Jupyter
notebook** that recomputes the view from the measurement files:

![data viewer, 1D plots](front-panels/viewer-1d.png)

```bash
cd scan-core
uv sync --extra gui --extra origin                   # origin = the optional Origin push
uv run python apps/viewer.py [file.nc] [--folder D:\data]
```

The viewer is its own (private) repository,
[FlashLukas/AaltoView](https://github.com/FlashLukas/AaltoView), so
colleagues who only analyse data can install it without the instrument suite.
scan-core installs it as a dependency.

Mission Control starts every service and opens every GUI from one place:

![mission control](front-panels/mission-control.png)

**Instruments…** (next to Rescan) shows every instrument this PC can reach and
at which address: GPIB, USB and LAN instruments through VISA, each asked who it
is (`*IDN?`), and every COM port with what its USB chip says about it. A COM
port is sent nothing until you press **Ask this port** (a stray query at the
wrong baud rate can upset a motor controller or a laser), and an address a
running service holds is never opened -- the row says which module holds it.
**Use for module…** offers the selected address to every module it fits and
remembers the choice on this PC; the service gets it at its next start with
*real* ticked, and the card's *real* box shows it. An instrument on the network
that does not announce itself: type its IP and press **Test**.

![instruments on this PC](front-panels/mission-control-instruments.png)

It needs `uv sync --extra instruments` in `mission-control` (pyvisa, pyvisa-py,
pyserial) and, for GPIB, the VISA library of the GPIB card's maker (NI-VISA or
Keysight IO Libraries).

Instruments that are neither VISA nor COM -- a Thorlabs Kinesis controller, an
IDS camera, an NI DAQ card, a Signal Hound, a Zurich lock-in, a Thorlabs power
meter on its own driver -- show up too, from two sources that only LIST (no
device is opened, no byte is sent): each module's **probe**, run in that
module's own environment with its vendor library (so the launcher needs no
vendor SDK), and the **USB device list** Windows keeps, which names known
devices and the module that drives them. A device a running service holds may
be missing from its vendor's list (FTDI does not list an open Kinesis
controller); the USB list still shows it, marked as held. USB devices that are
not a known instrument (keyboards, webcams) are hidden until *show every USB
device* is ticked.

The Scan Builder stacks axes outer-to-inner with no length limit, and runs the
engine against whichever registry it was given -- simulated here, real
instruments on the bench:

![scan builder](front-panels/scan-core.png)

Each instrument has its own panel, shown in its own README:
[clMag](modules/field/clMag-control/README.md) ·
[smb](modules/source/smb-control/README.md) ·
[stage](modules/motion/stage-control/README.md) ·
[piezo](modules/motion/piezo-control/README.md) ·
[camera](modules/imaging/camera-control/README.md) ·
[kim](modules/motion/kim-control/README.md) ·
[hf2](modules/detector/hf2-control/README.md) ·
[pm16](modules/detector/pm16-control/README.md) ·
[vna](modules/detector/vna-control/README.md) ·
[mag2d](modules/field/mag2d-control/README.md) ·
[mag2dcal](modules/field/mag2dcal-control/README.md) ·
[ppms](modules/environment/ppms-control/README.md) ·
[kepco](modules/source/kepco-control/README.md) ·
[alr3203](modules/source/alr3203-control/README.md) ·
[kim001](modules/motion/kim001-control/README.md) ·
[windfreak](modules/source/windfreak-control/README.md) ·
[gsp818](modules/detector/gsp818-control/README.md) ·
[signalhound](modules/detector/signalhound-control/README.md) ·
[dsphase](modules/source/dsphase-control/README.md) ·
[dssg](modules/source/dssg-control/README.md) ·
[dsamp](modules/source/dsamp-control/README.md) ·
[agilis](modules/motion/agilis-control/README.md) ·
[smaract](modules/motion/smaract-control/README.md) ·
[sr830](modules/detector/sr830-control/README.md) ·
[cs260](modules/source/cs260-control/README.md) ·
[ccs200](modules/detector/ccs200-control/README.md) ·
[ddr25](modules/motion/ddr25-control/README.md) ·
[elliptec](modules/motion/elliptec-control/README.md) ·
[chopper](modules/source/chopper-control/README.md) ·
[superk](modules/source/superk-control/README.md) ·
[tc200](modules/environment/tc200-control/README.md) ·
[ls455](modules/detector/ls455-control/README.md) ·
[pm400](modules/detector/pm400-control/README.md) ·
[hp8648](modules/source/hp8648-control/README.md) ·
[sr7230](modules/detector/sr7230-control/README.md) ·
[k2450](modules/source/k2450-control/README.md) ·
[pem100](modules/source/pem100-control/README.md) ·
[signaloc](modules/detector/signaloc-control/README.md) ·
[ls331](modules/environment/ls331-control/README.md) ·
[ueye](modules/imaging/ueye-control/README.md) ·
[zpiezo](modules/motion/zpiezo-control/README.md) (headless -- a console, not a window).

They are rendered offscreen and reproducibly, so they do not go stale:

```bash
python tools/render_all.py            # refresh every panel in front-panels/
python tools/render_all.py clMag       # or just one
```

## The instruments

| # | project | package | cmd/pub | hardware | on real hardware |
|---|---------|---------|---------|----------|------------------|
| 0 | `clMag-control` | `clMag` | 5555/5556 | Kepco BOP + GMW 3470 dipole, Hall probe on NI USB-6259, plus AUX analog/digital I/O | simulation |
| 1 | `smb-control` | `smb` | 5557/5558 | Rohde & Schwarz SMB100A RF generator | simulation |
| 2 | `stage-control` | `stage` | 5559/5560 | Thorlabs BSC203, 3-axis coarse stepper stage | simulation |
| 3 | `piezo-control` | `piezo` | 5561/5562 | piezosystem jena d-Drive + PXY-200 XY flexure | simulation |
| 4 | `camera-control` | `camera` | 5563/5564 | IDS uEye+ U3-38J0XCP (or a Thorlabs camera) — spot/pattern tracking, stabilisation, autofocus | partly verified |
| 5 | `zpiezo-control` | `zpiezo` | 5565/5566 | Thorlabs KCube piezo, Z focus (headless) | simulation |
| 6 | `kim-control` | `kim` | 5567/5568 | Thorlabs KIM101 + 3× PIA25 piezo-inertia stage | **verified** |
| 7 | `hf2-control` | `hf2` | 5569/5570 | Zurich Instruments HF2LI 50 MHz lock-in — 2 demodulator channels + aux inputs | simulation |
| 8 | `pm16-control` | `pm16` | 5571/5572 | Thorlabs PM16 USB power meter (PM16-121) | **verified** |
| 9 | `vna-control` | `vna` | 5573/5574 | Keysight PNA-X N5222A, Copper Mountain C1209 / S5085, LibreVNA **or** Harogic PNB-60, **or** a simulated YIG film: S-parameters, reference, permeability u and ln(S/S_ref) | **verified** with LibreVNA and S5085; PNA-X, C1209, PNB-60 not yet |
| 10 | `mag2d-control` | `mag2d` | 5575/5576 | 2-axis vector electromagnet on an NI DAQ: field + angle, PI in mT, water-cooling interlock | simulation |
| 11 | `mag2dcal-control` | `mag2dcal` | 5577/5578 | the same magnet, controlled the way the 1-axis one is: measured B(V) calibration, PI trim, freeze, long-term stabilizer | simulation |
| 12 | `ppms-control` | `ppms` | 5579/5580 | Quantum Design DynaCool through MultiVu (MultiPyVu): field, temperature, chamber | simulation |
| 13 | `kepco-control` | `kepco` | 5581/5582 | Kepco BOP bipolar supply (20-10, 50-8, ...) over GPIB, or through its analog programming input from an NI DAQ output; its own module -- not a field loop | **verified, in use** (MO spectrometer) |
| 14 | `windfreak-control` | `windfreak` | 5583/5584 | Windfreak SynthHD PRO v2, two-channel RF synthesizer (USB serial) | simulation |
| 15 | `gsp818-control` | `gsp818` | 5585/5586 | GW Instek GSP-818 spectrum analyzer with tracking generator | simulation |
| 16 | `signalhound-control` | `signalhound` | 5587/5588 | Signal Hound SA44B / SA124B with USB-TG44A tracking generator (sa_api.dll) | **verified** |
| 17 | `dsphase-control` | `dsphase` | 5589/5590 | DS Instruments 6 GHz digital RF phase shifter (USB) | simulation |
| 18 | `dssg-control` | `dssg` | 5591/5592 | DS Instruments SG12000L 12 GHz signal generator (USB or Ethernet) | **verified** |
| 19 | `dsamp-control` | `dsamp` | 5593/5594 | DS Instruments 6 GHz variable-gain RF amplifier (USB) | simulation |
| 20 | `agilis-control` | `agilis` | 5595/5596 | Newport Agilis 2-axis piezo stage on an AG-UC2 | partly verified |
| 21 | `smaract-control` | `smaract` | 5597/5598 | SmarAct CLL42 linear positioner on an SCU controller | simulation |
| 22 | `sr830-control` | `sr830` | 5599/5600 | Stanford Research SR830 DSP lock-in (GPIB) | **verified, in use** (MO spectrometer) |
| 23 | `cs260-control` | `cs260` | 5601/5602 | Newport / Oriel Cornerstone 260 monochromator (GPIB) | simulation |
| 24 | `ccs200-control` | `ccs200` | 5603/5604 | Thorlabs CCS200/M CCD spectrometer (TLCCS) | simulation |
| 25 | `ddr25-control` | `ddr25` | 5605/5606 | Thorlabs DDR25/M direct-drive rotation stage on a K-Cube | simulation |
| 26 | `elliptec-control` | `elliptec` | 5607/5608 | Thorlabs ELL14K Elliptec rotation mount | simulation |
| 27 | `chopper-control` | `chopper` | 5609/5610 | Thorlabs MC2000B-EC optical chopper (MC1F10HP, MC1F60 blades) | simulation |
| 28 | `superk-control` | `superk` | 5611/5612 | NKT SuperK EXTREME EXW-12 + SELECT / SELECT2 AOTFs on one RF driver | **verified, in use** (MO spectrometer) |
| 29 | `tc200-control` | `tc200` | 5613/5614 | Thorlabs TC200 heater controller with a PT100 | simulation |
| 30 | `ls455-control` | `ls455` | 5615/5616 | Lake Shore 455 DSP gaussmeter, axial Hall probe | simulation |
| 31 | `pm400-control` | `pm400` | 5617/5618 | Thorlabs PM400 power/energy meter console (TLPMX) | simulation |
| 32 | `hp8648-control` | `hp8648` | 5619/5620 | HP / Agilent 8648D RF generator (GPIB) | simulation |
| 33 | `sr7230-control` | `sr7230` | 5621/5622 | Ametek Signal Recovery 7230 DSP lock-in | simulation |
| 34 | `k2450-control` | `k2450` | 5623/5624 | Keithley 2450 SourceMeter | simulation |
| 35 | `shsg-control` | `shsg` | 5625/5626 | USB-TG44A tracking generator as a CW source, driven through the Signal Hound analyser service | **verified** |
| 36 | `shsna-control` | `shsna` | 5627/5628 | Transmission \|S21\| with the Signal Hound analyser + USB-TG44A tracking generator, thru-normalised | **verified** |
| 37 | `usb6001-control` | `usb6001` | 5629/5630 | NI USB-6001: analog inputs, two analog outputs, digital lines as inputs or outputs (set in the config, applied at start) | partly verified |
| 38 | `afg-control` | `afg` | 5631/5632 | Tektronix AFG1062 two-channel function generator, CH2 can follow CH1 as a synchronous trigger | **verified** |
| 39 | `scope-control` | `scope` | 5633/5634 | Two-channel oscilloscope (Siglent SDS1000CML+ / RS PRO RSDS1102CML+, or a Digilent Analog Discovery 2/3 with its W1/W2 generator and V+/V- supplies): averaged triggered traces in physical units, zero-phase filter, XY view | **verified** (Siglent and Analog Discovery 2) |
| 40 | `alr3203-control` | `alr3203` | 5635/5636 | ELC ALR3203 32 V / 6 A / 96 W supply driving a magnet, bipolar through a polarity relay on a usb6001 line: voltage or current mode (bumpless switch), relay flipped only at zero current | **verified** |
| 41 | `kim001-control` | `kim001` | 5637/5638 | Thorlabs KIM001 + PIA13 single-axis piezo-inertia actuator (objective focus Z), speaking kim's language for its one axis | partly verified |
| 42 | `pem100-control` | `pem100` | 5639/5640 | Hinds Instruments PEM-100 photoelastic modulator controller (RS-232): wavelength, retardation, inhibit; two run as instances (Kerr and Faraday arms) | **verified, in use** (MO spectrometer) |
| 43 | `signaloc-control` | `signaloc` | 5641/5642 | Hinds Instruments Signaloc 2100 lock-in (RS-232): X, Y, R, theta, DC, reference frequency, 1f/2f of a PEM, settle-aware acquire | **verified, in use** (MO spectrometer) |
| 44 | `ls331-control` | `ls331` | 5643/5644 | Lake Shore 331 cryogenic temperature controller (GPIB or RS-232): inputs A/B in K with reading status, two loops with setpoint, hardware ramp (fly scans), range, PID, manual output; settle = within tolerance for a hold time | **verified, in use** (MO spectrometer) |
| 45 | `ueye-control` | `ueye` | 5645/5646 | IDS uEye USB 2 camera (UI-124x, uEye API via pyueye): exposure, gain, frame rate, live view, numbered snapshots, save; mean / max / binned image as scan detectors | partly verified |
| 53 | `gm08-control` | `gm08` | 5661/5662 | Hirst Magnetic Instruments GM08 gaussmeter (USB HID), Hall probe, readings in mT | **verified, in use** (MO spectrometer) |

Each project folder lives in `modules/<category>/` (the links above go there).
Instrument *n* gets `cmd = 5555 + 2n` and `pub = cmd + 1` by default, declared in
its `module.toml`. These are only suggestions: each PC gives its modules ports
from its own range (`settings.port_range` in `suite_local.json`, default
5550-5600) the first time Mission Control starts them, keeps a free default
inside that range, and remembers the choice. The scan server stays on
5551/5552, and other PCs learn every instrument's ports from it. The Ports
button on a card sets them by hand, or back to Automatic.

**Updating a checkout from before 2026-09-27** (when the modules moved into
`modules/<category>/`): if you changed tracked lab files on that PC
(`camera.ini`, `objectives.ini`, `px_calibration.json`, clMag's `Calibrations`),
commit them or `git stash` them before `git pull` (and `git stash pop` after).
Then run `python tools/migrate_layout.py` (a dry run) and
`python tools/migrate_layout.py --apply`: it carries the files git does not
track (tuned `.ini` files, calibrations, notes, data) from each old
`<name>-control` folder into the new one, and removes the old folder. Finally
re-sync each module's environment.

## Quick start

Requires [uv](https://docs.astral.sh/uv/) and Python ≥ 3.11. Everything runs in
simulation, so you need no hardware and no vendor drivers.

```powershell
# the whole suite from one dashboard
cd mission-control
uv run python mission_control.py
```

Or drive one instrument on its own:

```powershell
cd modules\field\clMag-control
uv sync --extra gui
uv run scripts/run_service.py                      # add --real for hardware
uv run scripts/run_gui.py --connect localhost      # add --theme light
uv run scripts/magnet_console.py --connect localhost
```

A GUI started **without** `--connect` runs its own private local simulation. To
see the state shared with the service, start the service and connect to it.

And the scan engine:

```powershell
cd scan-core
uv sync --extra gui
uv run python run_demo.py            # 2-D, 3-D and XY-raster scans -> out/*.nc
uv run python apps/scan_builder.py
uv run python examples/temperature_series.py   # a scripted experiment (sim)
```

Scripts (set, wait, scan in a loop): [docs/SCRIPTING.md](docs/SCRIPTING.md).

**Start a scan on the lab PC, watch it from the office.** Start the **Scan
server** card in Mission Control on the lab PC and tick *Run scans on this
PC's scan server* on the measurement suite's Settings tab: scans then run in
that service, not in the window, and keep running when a window closes. In
the office, **Add remote...** the lab PC (port 5551) and press the new card's
**GUI** button: the Measurement tab shows the lab's scan live -- progress,
live map, log, pause banners -- with Abort (always allowed) and the pause
answers (with control). Starting scans from the office is the next phase.
Details: [scan-core/README.md](scan-core/README.md), "The scan server".

## Installing on a lab PC

**Step-by-step manual -- Setup.exe, git (install and update), and a PC with no
internet: [docs/INSTALL.md](docs/INSTALL.md).**

A lab PC does not need all the modules: a **slim git copy** holds the suite
plus only the instruments it drives, and `git pull` keeps exactly those up to
date (`tools/pick_modules.py`, or Mission Control > Add module > *From this
repository*; [docs/INSTALL.md](docs/INSTALL.md), step 3b).

The quick start above assumes a developer's machine — git, `uv`, a terminal. For
a PC that only has to *run* the experiment there is a `Setup.exe`, built from
[`installer/`](installer/README.md):

```powershell
powershell -ExecutionPolicy Bypass -File installer\build_installer.ps1
```

Out comes `installer\dist\AaltoFlow-Setup-<date>-<commit>.exe`. Whoever runs it
ticks the modules that PC needs; each lands as a folder with its own `.venv`,
built from that module's committed `uv.lock`, plus a private `uv.exe` — so the
target machine needs neither Python nor uv beforehand. It installs per user, so
no admin rights.

Two things keep the installer from drifting away from the suite:

- **The checkbox list is generated from the `module.toml` files**, not written by
  hand — the same manifests the launcher discovers modules from. Adding a module
  needs no change in `installer/`.
- **It builds from `git archive HEAD`**, not the working tree, so a Setup.exe
  names the commit it carries. Commit first; the script warns if you did not.

Copying files works offline, but building the environments does not (`uv sync`
fetches the interpreter and the packages). On a PC where that is blocked, untick
*"Build the Python environments now"* and run **Start menu ▸ AaltoFlow ▸ Rebuild
Python environments** later from a network that works.

## Tests

All 875 tests run offline — no hardware, no network beyond localhost, GUI tests
rendered offscreen.

```powershell
cd <project>
uv run pytest -q
```

| project | tests | | project | tests |
|---|---|---|---|---|
| clMag-control | 22 | | hf2-control | 52 |
| smb-control | 29 | | pm16-control | 44 |
| stage-control | 50 | | vna-control | 110 |
| piezo-control | 37 | | scan-core | 265 |
| camera-control | 119 | | mission-control | 12 |
| zpiezo-control | 14 | | suite-common | 45 |
| kim-control | 87 | | mag2d-control | 46 |
| ppms-control | 43 | | mag2dcal-control | 96 |
| kepco-control | 119 | | windfreak-control | 58 |
| k2450-control | 65 | | gsp818-control | 60 |
| signalhound-control | 77 | | dsphase-control | 96 |
| dssg-control | 62 | | dsamp-control | 56 |
| agilis-control | 76 | | smaract-control | 55 |
| sr830-control | 92 | | sr7230-control | 95 |
| cs260-control | 60 | | ccs200-control | 56 |
| ddr25-control | 64 | | elliptec-control | 66 |
| chopper-control | 55 | | superk-control | 54 |
| tc200-control | 66 | | ls455-control | 71 |
| pm400-control | 77 | | hp8648-control | 54 |
| pem100-control | 87 | | signaloc-control | 121 |
| ls331-control | 84 | | ueye-control | 80 |
| | | | **total** | **2977** |

Beyond unit tests, `python tools/check_modules.py --live` starts every module's
service on scratch ports and checks it against the module contract. The data
viewer's 42 tests live in its own repository.

`scan-core` is tested against a fake service that speaks the wire contract, so it
needs no instrument package installed.

## Hardware passes

Per module, on the lab PC: uncomment the
vendor dependency in `pyproject.toml`, `uv sync`, run the service with `--real`,
exercise it from the console before the GUI, and work through every `# VERIFY`.
Keep the simulation path working. The per-module checklists are in
[`docs/DEVELOPER_NOTES.md`](docs/DEVELOPER_NOTES.md) section 11.
After a pass, record it in [`docs/VERIFIED_INSTRUMENTS.md`](docs/VERIFIED_INSTRUMENTS.md):
what was checked, the commit, the caveats.

## Repository layout

```
docs/DEVELOPER_NOTES.md      architecture, wire contract, conventions, gotchas
docs/SCRIPTING.md            driving the lab from a Python script (scan_core.api)
docs/flyers/                 one-page flyers (PDF + PNG)
docs/video/                  demo videos (mp4)
INSTRUMENT_MODULE_GUIDE.md   the blueprint for building a new instrument module
<instrument>-control/        eight instrument modules, one uv project each (each with module.toml)
suite-common/                module discovery, control and encryption masters, shared by all
scan-core/                   the N-D scan engine, Scan Builder and measurement suite
                             (the data viewer comes from the aaltoview repo)
mission-control/             the launcher
installer/                   Setup.exe: the wizard, the component generator, the post-install step
front-panels/                reference renders of each GUI
spikes/                      earlier QCoDeS experiments, kept as reference
tools/                       new_module, check_modules, keys (encryption), panel renderer, deploy
suite_local.json             THIS PC's ports / real flags / remote services (not in git)
```

Each project's own README describes its verbs, configuration and hardware status.

## Note on virtual environments

`uv` and OneDrive fight over `.venv`, which shows up as
`Access is denied (os error 5)`. Use `dev.ps1` (in `clMag-control`, copyable
anywhere) to put the environment in `%LOCALAPPDATA%\uv-venvs\<project>` for that
shell only. Never set `UV_PROJECT_ENVIRONMENT` globally to a single path — every
project then shares and corrupts one environment.

## How to cite

If you publish scientific work with data measured or processed using AaltoFlow,
we would be grateful for a citation. The repository's [`CITATION.cff`](CITATION.cff)
has the details (GitHub's "Cite this repository" button gives it as BibTeX or
APA); in short:

> L. Flajšman, *AaltoFlow: lab automation built from independent instrument
> modules*, NanoSpin group, Aalto University, https://github.com/FlashLukas/AaltoFlow,
> doi:10.5281/zenodo.22959230

DOI: [10.5281/zenodo.22959230](https://doi.org/10.5281/zenodo.22959230) (always the latest version; Zenodo lists the DOI of each
release too). We are also happy to
hear what AaltoFlow was used for -- open an issue and tell us.

## Acknowledgments

This work was supported by the Research Council of Finland (formerly the Academy
of Finland), fellowship project no. 376211.

## Credits and license

AaltoFlow was developed by Lukáš Flajšman in the NanoSpin group of
Prof. Sebastiaan van Dijken, Aalto University. The copyright is held by Aalto
University.

MIT — see [LICENSE](LICENSE). One optional dependency is GPL-3.0: kim-control's
hardware driver uses [pylablib](https://github.com/AlexShkarin/pyLabLib), so
kim-control as distributed together with pylablib falls under the GPL-3.0; the
rest of the suite does not depend on it.
