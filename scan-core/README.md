# scan-core

Data-first, **N-dimensional** scan engine + a **Scan Builder** GUI for the AaltoFlow
suite. A scan is a serializable *recipe*; every knob is a registered *Parameter*.
That's what removes the old system's 2-loop ceiling and hardcoding. See
`DESIGN.md` for the full data model.

![scan builder](../front-panels/scan-core.png)

*A 2-D scan of the simulated system: field (outer) x RF frequency (inner), 41 x 81 = 3,321 points, with the field-dependent resonance line curving across the live heatmap. The axis stack is ordered outer to inner and has no length limit.*

## Run it

```bash
cd scan-core
uv sync --extra gui

# headless proof: 2-D, 3-D and XY-raster scans on the sim -> netCDF + a figure
uv run python run_demo.py            # writes out/*.nc and out/scan_demo.png

# the Scan Builder GUI
uv run python apps/scan_builder.py
```

`run_demo.py` writes this, headless, in well under a second:

![scan demo](scan_demo.png)

Three scans through one engine and one code path: a 2-D field x frequency map,
a slice of a 3-D cube (device voltage x field x frequency), and an XY raster
image at one field. The odometer does not care how many dimensions it is
driving.

In the builder: double-click a parameter (left) to add it as an axis, reorder the
stack outer→inner (↑/↓), tick detectors, watch the dimensions/points/ETA update,
then **Run**. Load/Save recipe is YAML; Save data is netCDF.

The ETA before a run counts the per-point dwell only (it says so): settling and
routines such as an autofocus cannot be known in advance. While the scan runs it
is replaced by the MEASURED remaining time, and the suite's Measurement tab says
where the scan is: point n / N, each axis's value with (i/len), the routine step
in progress ("now: ...") and, in a queue, "scan x of y". The engine hands the
grid index and the axis values to `on_progress` as a `where=` keyword
(`engine.where_of`; zig-zag already applied, once per row for a fly scan); a
callback with the old `(done, total, eta)` signature is still called that way.
The live map outlines the point just measured (a vertical line on a 1-D plot).

**The Measurement tab** (rebuilt 2026-10-12 around the plot) is one run bar
-- state (idle / RUNNING / PAUSED / YOUR TURN), the scan name, a thin progress
bar, elapsed and the measured time left, **Run** / **Pause** / **Abort** (and
**Stop queue** in a queue) -- then one line with the scan summary (dims, N,
ETA; a WARNING in amber, an invalid definition in red; the whole text is the
tooltip, a click shows it). The plot gets at least half the tab; under it, in
a splitter, the ON THE SCAN SERVER queue card (only while a server is
watched) and the log. Drag the handles: the shares are remembered on this PC
(`suite_local.json`, setting `measurement_splits`). Three buttons open
pop-up panels (Esc closes them; they reopen where they were left):

- **Run info** -- sample, operator, project, tags, comment ... The button says
  how many fields are filled in, and *Run info (empty)* in amber when none is.
- **Options** -- the per-point time the pre-run ETA assumes, and *diagonal row
  change*.
- **Files** -- Load scan..., Save scan..., Recall settings..., Continue..., Save data
  (.nc)..., where the data goes, and (watching a server) Copy to this PC. When
  the data folder cannot be written the button turns red, *Files (!)*, so it
  is seen without opening it.

![the Measurement tab](../front-panels/suite-measurement.png)

![the Run info pop-up](../front-panels/suite-run-info.png)

The live map is AaltoView's `MapImage`: with more points than pixels, each pixel
shows a block of points by their average, max (keeps peaks -- a one-point tone
in a 21 000-point spectrum) or min (keeps dips), picked with **drawing** next to
the colour controls. A detector in dBm starts on max. Only the drawing changes;
the data never does.

## Data viewer (the AaltoView successor)

Its own private repository since 2026-09-16:
[FlashLukas/AaltoView](https://github.com/FlashLukas/AaltoView).
scan-core installs it as a dependency (pinned in `uv.lock`) and uses it for the
suite's Data tab, the live result pane's reduction, and reading `.nc` files back.
After a change there: `uv lock --upgrade-package aaltoview; uv sync --extra gui`.

```bash
uv sync --extra gui --extra origin      # "origin" only for the live push into Origin
uv run python apps/viewer.py [file.nc] [--folder DIR] [--theme light]
```

![data viewer, map](../front-panels/viewer-map.png)

*A 3-D cube (field x Y x X): an FMR image of a patterned sample -- discs and bars,
each resonating at its own frequency -- held at 45 mT, where one bar is on
resonance and the rest are dark. The cursor sits on it and the row through it has
been sent to 1D plots. Move the field slider and a different element lights up.*

- **Files**: the data folder (the suite's data directory by default, day
  sub-folders included), newest first, with each file's axes, shape and
  detectors; the selected file's header underneath. Double-click to open.
- **Map**: any two dims as X/Y; every other dim is held at a value or averaged
  (all or a range). Colour map, inverse, symmetric limits, auto (percentile) or
  typed limits (or drag the colour bar), log, normalise each row/column. Click
  to place a cursor; **Row -> 1D** / **Column -> 1D** send the line through it.
- **1D plots**: a dashed preview of the current selection; **Add current**, or
  pick a dim and select several values -> **Add selected** (one curve per value).
  Curves are frozen copies with their file attached, so curves from different
  measurements overlay. Normalise (peak, 0...1, first point, zero mean), stack
  (waterfall), log Y, rename, hide, remove.
- **Export** (both tabs): Save image (publication-style PNG/PDF/SVG), Copy image,
  Copy data (tab-separated), Save data (.dat/.csv; a map as matrix or XYZ),
  **Send to Origin** (worksheet + graph, or matrix + colour map; attaches to a
  running Origin), **Notebook** (a .ipynb that recomputes the view from the .nc
  files with plain numpy/xarray/matplotlib).

![data viewer, 1D plots](../front-panels/viewer-1d.png)

The arithmetic is in the package's `view.py` (reduction), `export.py` (curves,
maps, files, figures, notebooks) and `origin.py` (Origin), all tested there
without a screen; `scan_core.view` / `scan_core.data` re-export it. Not yet: AaltoView's TR-MOKE corrections (laser
repetition rate, harmonic, demodulation-frequency folding, correction file,
phase autocorrect).

## Catalogue: find a run

The suite's **Catalogue** tab searches every run in the data folder -- "the
scans on sample B7 at 5 K last week" -- and opens the one you double-click in
the Data tab.

![catalogue tab](../front-panels/suite-catalogue.png)

- **Search bar**: free text over name, sample, comment, tags and every
  run-info field. Every word must match, case does not matter.
- **Filters**: sample, operator, project, series ("contains"), instrument (a
  module key such as `cryostat`), tags (`fmr, cryo`: the run must carry all of
  them), a date range (`YYYY-MM-DD`; the "to" day is included). A run-info
  field of this PC's own list (`run_info_fields`, see *Run info* below) gets a
  column and a filter of its own, after *sample*.
- **where**: conditions of the scan, run-info fields and instrument values
  from the snapshot the suite stores in every file, joined by `and` or `,`:

  ```
  cryostat.temperature between 4 and 6
  magnet.field == 50 and rf_power > 0
  cryostat.mode == persistent
  substrate == GGG
  n_points >= 100
  ```

  Operators: `== != < <= > >=`, `between A and B` (inclusive), `contains`.
  A key is a fixed condition (`rf_power`), `n_points` / `duration` / `size`,
  a run-info field (`substrate`, `thickness_nm`), or `<module>.<value>`:
  `cryostat.temperature` finds `cryostat.status.temperature`
  too, so you do not need to know how the module nests its snapshot. `==`
  on numbers allows a relative 1e-6, so `field == 50` finds 49.9999999.
- **Results**: newest first, sortable by any column; a file that could not be
  read is red, with the reason as its tooltip. Selecting a run shows its
  comment, duration, instruments, axis ranges and full path underneath.
- **Rescan folder** brings the index up to date (it also does that by itself
  whenever the tab is opened). It runs in the background with a progress bar,
  so the suite stays usable.

**What is indexed**: only the HEADER of each `.nc` file -- its attributes, axis
names, lengths, ranges and units, detector names, units and stored type, the
fixed conditions, the run info (sample, operator, comment, project, tags,
series, setup name, AaltoFlow version, and every field of the lab's own --
including the `structure` of older files) and the instrument snapshots,
flattened into searchable values. The measured arrays are never loaded, so a
large folder indexes quickly. Files from before the run info existed are
indexed too (they just have no sample or operator); their instruments are
guessed from the parameter ids (`magnet.field` -> `magnet`).

**The index is disposable.** It is one file, `catalogue.sqlite`, in the data
folder. Everything in it comes from the data files; nothing is written into
them. Delete it any time -- the next rescan rebuilds it. A rescan only re-reads
files whose size or date changed, and forgets files that were deleted.

From a script or a terminal:

```bash
uv run python -m scan_core.catalogue scan  [DATA_DIR]          # default: the suite's data folder
uv run python -m scan_core.catalogue search [DATA_DIR] --sample B7 \
    --where "ppms.temperature between 4 and 6" [--paths | --json]
```

or in Python: `from scan_core import catalogue; catalogue.scan(d);
rows = catalogue.search(d, sample="B7", tags="fmr")` (each row has `path`).

### Sending runs to eLabFTW (2026-10-11)

A run can go into an [eLabFTW](https://www.elabftw.net) electronic lab notebook
as one **experiment**: title = scan name + date; body = setup, start / end /
duration, the axes with their ranges and points, the detectors, the fixed
conditions, the run info (sample, operator, ...) and the file's path on the
measurement PC; tags = `AaltoFlow`, the setup, the run's tags and every axis
and detector id; plus a **preview figure** (the first detector, as a line or a
map). The `.nc` file itself is attached only if you tick it (off by default,
and never above a size limit, 200 MB by default -- the notebook is not the data
archive).

**Set it up once per PC** (suite, Settings tab, card *ELN (eLabFTW)*):

1. In eLabFTW: click your name (top right) > **Settings** (the user panel) >
   **API keys**, give the key a name, pick **Read/Write** (a read-only key
   cannot create experiments) and create it. Copy it: eLabFTW shows it once.
2. In the suite: type the address of your eLabFTW (the start page, e.g.
   `https://eln.example.org` -- not `/api/v2`), paste the key and press **Save
   key**, then **Test connection** (it says who the key belongs to).

The address and the options are kept in this PC's `suite_local.json`. The key
is **not**: it goes into the Windows Credential Manager (or the system keyring
if the `keyring` package is installed); only on a PC with neither does it go
into a per-user file (`%APPDATA%\AaltoFlow\eln_key`), and the card then warns
in red. The key is never shown again or written to a log.

**Sending:** on the Catalogue tab, select one or more runs (Ctrl / Shift),
right-click > **Send to eLabFTW**. It runs in the background; the line under
the table then links to each new experiment, and the **eln** column shows the
experiment number. A run that was sent before is not duplicated silently: the
suite asks whether to **update** that entry, **skip** it, or make a **new**
one. Which run went where is kept in `eln_uploads.json` in the data folder
(not in `catalogue.sqlite`, which is rebuilt from the files at any time).

**After every scan:** tick *Upload automatically after each scan is saved*
(off by default). It runs in the background after the final save; a failed
upload (server down, wrong key) is a line in the log and never stops or fails
the scan. (Scans run on a SCAN SERVER are not uploaded by the watching PC: the
file is on the server's PC.)

From a terminal (the key from the store, or the environment variable
`AALTOFLOW_ELN_KEY`):

```bash
uv run python -m scan_core.eln set-key                 # asks for the key, not echoed
uv run python -m scan_core.eln test                    # who am I on the server?
uv run python -m scan_core.eln upload out/2026-10-11/101500_map.nc [--attach-data] [--update|--skip|--new]
```

## Layout

```
scan_core/
  recipe.py     # the recipe schema: load/save/validate/compile  (the data model)
  registry.py   # Parameter/Settable/Gettable + build_sim_registry (toy physics)
  engine.py     # N-D odometer -> xarray.Dataset
  hooks.py      # named per-level actions (autofocus, wait, call = routines, …)
                # + the generic steps wait_until/abort_if/skip_if/pause/comment/compute_set/delay/record
  record.py     # the `record` step: a fresh reading kept in the file
  expr.py       # the restricted (no-eval) language of their conditions and formulas
  flyscan.py    # the fly axis: continuous rows binned by the measured position
  repeat.py     # the repeat axis: N times, keep every repeat or store the average
  sim_stream.py # the simulator's streams (a lagging lock-in, a moving stage)
  errors.py     # ScanAborted, ScanStopped (a step stopped it), RoutineError
  api.py        # the scripting API: connect / set / get / run / wait_until / scan
  autosave.py   # where a scan's file goes (<dir>/<date>/<time>_<name>.nc), atomic write
  expr.py       # the restricted evaluator for routine conditions / formulas
  snapshot.py   # instrument snapshots in every file + diff / recall helpers
  run_info.py   # sample, operator, project ... remembered and written to files
  view.py       # re-exports aaltoview.view (N-D cube -> map / line)
  data.py       # re-exports aaltoview.data (read measurements back)
  catalogue.py  # the run catalogue: SQLite index of the data folder + search + CLI
  eln.py        # send a run to eLabFTW (API v2): entry, preview, upload ledger, key store, CLI
  web_view.py   # the scan server in a browser: live map, pause / abort (+ web_view.html; scripts/run_web_view.py)
  mcp_server.py # the scan server as tools for an AI assistant (MCP over stdio; scripts/run_mcp.py)
apps/
  scan_builder.py  # PySide6 cockpit
  suite.py         # the measurement suite (Control / Navigator / Scan / Measurement / Data / Catalogue / Settings)
  catalogue_view.py # the suite's Catalogue tab (+ "Send to eLabFTW")
  eln_settings.py  # the Settings tab's ELN (eLabFTW) card

  suite.py         # the measurement suite (Control / Scan / Measurement / Data / Settings)
  recall.py        # "Recall settings...": file snapshot vs instruments now
  run_info_card.py # the RUN INFO card (the run pane's Run info pop-up)
  run_bar.py       # the run pane's pieces: elided line, wrapping bar, pop-up panel
  viewer.py        # starts the data viewer (aaltoview)
  theme.py
recipes/        # example YAML recipes (2-D, 3-D, XY-raster, repeat; transport_iv_temperature
                #   = a lab-ids example: k2450 current sweep x tc200 temperature)
examples/       # scripts using scan_core.api (run on the simulator as delivered)
schema/scan.schema.json
run_demo.py
run_fly_demo.py # fly scan: sim (lag corrected vs not) or --lab (kim + pm16 or hf2)
```

## The `grid` axis: two knobs in one entry (2026-10-12)

`{type: grid, x: {param, start, stop, num}, y: {...}, fast: x}` is ONE axis
entry that makes TWO dimensions: a 2-D grid of any two knobs -- an XY map,
but just as well field x frequency. `x` / `y` only name its two members;
`fast` is the inner one. It was called `raster` until 2026-10-12; a
definition (or the recipe_json of an older .nc) that says `raster` is read as
`grid` and saved as `grid`.

## Axes that are not numbers: enum and string knobs (2026-10-12)

A knob whose module declares it as an `enum` (with `options`) or a `string`
control is a settable too -- a filter wheel, a grating, a lock-in's input:

```yaml
axes:
  - {type: array, param: hf2.input1, values: [A, A-B]}        # its options, as text
  - {type: linear, param: field, start: -50, stop: 50, num: 51}
fixed: {cs260.grating: "G2"}                                 # a text condition
```

The values are kept as they are (`recipe.native_values`: an object array when
not all are numbers; a `file` axis may list one option per line), the engine
passes them to `Settable.set` unchanged (no `float()`; `Settable.option`
checks an enum's options), the settle compares exactly, `validate()` refuses
a value that is not an option (in an axis, a condition or a routine step),
and the data file gets a TEXT coordinate (netCDF-4 variable-length string)
that `scan_core.data.load` reads back. Linear / log spacing is for numbers
only. Bool knobs stay numeric (0/1; `true`/`false` are accepted in a list).

In the Scan Builder such a knob's row offers only the spacing **list**: a
drop-down with a tick per option and "all options" (all of them by default);
a string knob gets a text box (values separated by ';'). As a condition or a
routine's "set" step it is a combo of its options.

## Axis spacing in the Scan Builder: linear / log / list / file (2026-10-12)

Every axis row has a **spacing** box next to its unit; each choice is one of
the recipe's own axis types:

| spacing | recipe | points |
|---|---|---|
| linear | `{type: linear, start, stop, num}` | equal steps |
| log | `{type: linear, start, stop, num, spacing: log}` | equal RATIOS (`np.geomspace`): 1, 10, 100 ... -- from and to of one sign, neither 0 |
| list | `{type: array, values: [...]}` | as typed (numbers by commas or spaces) |
| file | `{type: file, path: ...}` | one value per line of a text file |

Fly is offered with linear spacing only (a flown row is binned in equal
steps). A definition with an `array` or `file` axis loads into an editable
row; only a 2-D `grid` and a `zip` stay rows that are shown, not edited. An
axis with no values (nothing picked, an empty file) is refused before the run.

## Up and down: `segments` axes for hysteresis (2026-10-14)

A hysteresis loop sweeps the field up AND back down, visiting every value
twice. The spacing **segments** stacks several from / to / pts runs, visited
top to bottom:

```yaml
axes:
  - type: linear
    param: field
    segments:                      # instead of start / stop / num
      - {start: 0,    stop: 100,  num: 11}     # virgin curve
      - {start: 100,  stop: -100, num: 21}     # down
      - {start: -100, stop: 100,  num: 21}     # back up
detectors: [kerr]
```

- Where a run **starts on the value the previous run ended on**, that joint
  is measured once (the run starts one step after it): the loop above has
  11 + 20 + 20 = 51 points, not 53. A run that starts elsewhere keeps its
  first point.
- Each run is linear (or `spacing: log` per run). A run needs at least 2
  points and from != to; non-finite values, segments beside start/stop/num,
  segments on a fly axis and on a knob that is not a number (an enum) are
  refused before anything moves.
- In the Scan Builder the row's button shows the path ("0 -> 100 -> -100 ->
  100 (51 pts)"); a click opens the table (from / to / pts, add / remove /
  up / down), **+ return sweep** (adds to -> from) and **+ loop** (adds the
  down and back-up legs over the last run's range at its step; a run from 0
  is mirrored through zero). Double-click the row for the preview: value
  against point number, the run boundaries dashed, a "segment" column.
- A loop typed by hand as a **list** (`0, 50, 100, 50, 0, -50, -100, -50, 0`)
  works too: it is split where it turns back and recorded the same way.
- The **file** says, per point, which run it is on: `<dim>_segment` (0, 1,
  2 ...), `<dim>_direction` (+1 / -1) and the runs as JSON on the dim
  (`segments_json`) -- see docs/DEVELOPER_NOTES.md 4l for the exact contract.
- The **live plot** draws one line per run (legend up / down, or seg n); a
  map shows one run at a time ("field runs" chooser) or every point against
  its point number, never two runs folded into one cell; a held slider on
  such an axis works by point and says its run ("50 mT · seg 2 down").
- Uneven axes (log, a list) are drawn on the live map with each cell reaching
  halfway to its neighbours, not as if the steps were equal.
- The simulator has a hysteretic detector for trying it: `kerr` (a square-ish
  loop, coercive field 25 mT).

![segments axis with its run editor](../front-panels/suite-segments-scan.png)
![a hysteresis loop, one line per run](../front-panels/suite-segments.png)
![one run of a field loop x log-spaced frequency map](../front-panels/suite-segments-map.png)

## The DEMO: the suite with nothing connected (2026-10-12)

With no module connected the suite and the Scan Builder run on the toy
MOKE / FMR simulator (`build_sim_registry`) -- kept on purpose, to try the
software out -- and SAY so: a red "DEMO -- simulated instruments" badge in the
header, the run bar and the Settings tab ("Use simulator (demo)" there), and
the log. Every file measured on it carries the attribute `source = "demo"`
(written by the engine, so scripts and a scan server running `--sim` do it
too); a watched scan server on the simulator shows the badge as well.

**Settle timeout.** How long a knob may take to settle is its module's
`timeout_s` in `describe`; a module that declares none gets **60 s**
(`scan_core/manifest.py`). A scan definition has no timeout of its own: the
`settle: {default_timeout_s: ...}` block older definitions carry was never
read, and is dropped when such a definition is loaded.

## Running against real instruments

`build_lab_registry()` is the real counterpart of `build_sim_registry()`. Start
the services you need, then:

```bash
uv run python run_lab_demo.py            # 1-D field sweep on the live magnet
```

```python
from scan_core.lab import build_lab_registry
reg, lab = build_lab_registry(include=("lockin", "stage"), prefix=True)   # module keys
try:
    ds = run(recipe, reg)          # identical engine, identical recipe
finally:
    lab.close()
```

**scan-core knows the protocol, not the instruments.** Every service in the
suite speaks one wire contract, so there is a single generic `Instrument` client
(`scan_core/instrument.py`) and no instrument package is ever imported. Every
knob comes from the module's own `describe` manifest
(`INSTRUMENT_MODULE_GUIDE.md` section 6b): its verb, the status key that reads
it back, its live limits and its settle policy. scan-core holds no copy of any
module, so a new module needs no edit here; a service that does not answer
`describe` is refused with an error pointing at that section. `include` is
required -- there is no default instrument. A control in a manifest looks like:

```python
{"id": "field", "label": "Magnetic field", "kind": "control", "unit": "mT",
 "min": -95.0, "max": 95.0,                 # the module's own envelope
 "set": {"verb": "set_field", "arg": "field_mT"},
 "read_path": ["measured_field_mT"],
 "settle": {"policy": "adopt_then_flag",
            "setpoint_key": "setpoint_field_mT", "flag_key": "field_stable"}}
```

The `settle` policy is the part worth understanding. Commands are
fire-and-forget, so `{"ok": true}` means *accepted*, not *arrived* — and for a
moment afterwards the service is still reporting the **previous** point,
including its `field_stable=True`. Watching that flag alone returns instantly at
the old value and silently measures the whole grid one step behind.
`adopt_then_flag` waits for the service to adopt the new setpoint before it
believes the flag. For set-and-forget instruments with nothing to converge,
`echoes("power_dBm")` waits for the value to be reported back.

## Detectors that return arrays (a VNA)

Not every detector gives you a number. A VNA gives you a whole trace per scan
point, because **the frequency sweep happens in hardware**, on the instrument —
far faster than the engine could ever step it. That frequency axis is a real
dimension of the measurement; it is simply *hardware-swept* rather than
*software-swept*, and it lands in the dataset after the scan's own axes:

```python
reg.add(Gettable("s21", "S21", "", vna.read_trace,
                 axes=[AxisSpec("vna_freq", "Frequency", "Hz",
                                values_fn=vna.frequencies)],
                 dtype="complex"))
```

A 31-point field sweep then produces a `(31, 401)` cube, and **the recipe format
does not change** — `detectors: [s21]` is still just an id:

```python
ds.sizes                      # {'field': 31, 'vna_freq': 401}
s21 = as_complex(ds, "s21")   # complex DataArray
abs(s21).plot()               # the FMR map
abs(s21).sel(field=40, method="nearest").plot()   # one trace
```

Detectors sharing an axis *name* share one coordinate, which is what you want
for `s11`/`s21`/`s12`/`s22` off a single sweep.

**Complex is stored as `<id>_real` and `<id>_imag`.** h5netcdf will write a
complex array and it round-trips through Python perfectly — but it then warns
the file is not conforming netCDF-4 and "might not be readable by other netcdf
tools". Lab data gets opened in MATLAB and Igor too, so the pair is the default
and `scan_core.data.as_complex` puts it back together.

**A sweep that changes mid-scan stops the run.** The array would stop being
rectangular, and padding it with NaN would hand you a file that looks fine and
is wrong.

### Images: a camera frame per point (2026-10-10)

A detector with TWO inner axes is an image -- the camera's `camera.image`
(camera README, "Images for scans"): one frame per scan point, dims
`(scan dims..., camera.image_y, camera.image_x)`, the pixel axes in px with
`um_per_px` on them and `camera.image_x_um` / `_y_um` coordinates beside.

```python
ds["camera.image"].isel(pos_x=3, pos_y=5).plot()          # the frame at one point
ds["camera.image"].sel(**{"camera.image_x": 820}, method="nearest")   # one pixel vs the scan
ds["camera.image_measured"]                                  # 1 = a frame was taken here
```

- **Stored** as the narrowest unsigned integer the camera declares (uint16
  for 12 bit), zlib-compressed, ONE FRAME PER CHUNK (reading one point's
  frame does not decompress the map). A point never measured is all fill
  value -- NaN when read -- and `<det>_measured` says it per point without
  reading a single frame. A pixel above the declared range stops the scan.
- **How big**: the Scan tab's summary shows it before the run
  ("images ~2.1 GB", uncompressed; camera noise usually compresses to 30-70 %).
  `scan_core.framestore.estimate(recipe, registry)` gives the same number.
- **Live**: the Measurement tab shows the newest frame next to the map.
- **Above 1 GB** (`framestore.INCREMENTAL_ABOVE_BYTES`) the frames are not
  held in memory: each is written into the data file as it arrives, and the
  checkpoints and the end update the rest of that file in place. Such a scan
  NEEDS a data file and cannot `average` repeats -- both are refused before
  anything moves, with the size in the message. The dataset `run()` returns
  then has no image variable (only its mask and axes); open the file to get
  the frames. Below 1 GB everything is as for any other detector.
- Cheaper than a full frame: the camera's `spot` region (a crop around the
  laser) and binning. The scan server's live view leaves image variables
  above 32 MB out (they stay in the file on its PC).
- AaltoView opens the file unchanged: the two pixel axes are just two more
  rows of the cube (pick image_x / image_y as the picture to see one frame,
  or a pixel against the scan axes).

## Routines: before, during and after a scan

Hooks fire at a moment of the scan: `before_scan`, `after_scan`, `before_point`,
`after_point`, `every_n_points`, `each_sweep`, `before_axis`, `after_axis`. The `call` action
makes a hook a **routine** -- set some parameters (each set waits until
settled), then run one instrument action (waits until finished):

```yaml
hooks:
  - {when: before_scan, action: call,
     args: {set: {mag2d.field: 150, mag2d.angle: 45}, action: vna.take_reference}}
  - {when: after_scan, action: call, args: {set: {mag2d.field: 0}}}
```

- `before_scan` runs after the conditions (`fixed`) are applied, before the
  first point. `after_scan` runs after the last point, **also after Abort**
  (commands are still sent, but not waited for), and **also after an error**
  (every step is tried, a failing one is logged, and the original error is
  still reported) -- it is what switches the RF off. An error also keeps the
  points measured before it: they are saved like an aborted scan's.
- A routine puts back every parameter it moved that the scan already holds (a
  condition, an axis at its value), so a reference at 150 mT cannot leave the
  scan at 150 mT. Not at `after_scan` -- field -> 0 at the end stays at 0.
- Actions come from `registry.actions()`. A module offers one to scans by giving
  it a `wait` block in `describe`; the simulator offers `vna_reference` and a
  `u = (S21 - ref)/ref` detector (`recipes/fmr_reference_field_scan.yaml`).
- In the Scan Builder: select a parameter, **+ Before** / **+ After**,
  and pick the action in the ROUTINES card. Other hooks in a loaded file are
  kept when it is saved again.
- scan-core names no instrument. An action that plays a known part declares a
  **`role`** in `describe` (the camera's Find focus says `role: autofocus`),
  and `registry.actions_with_role("autofocus")` finds it. The OLD built-in
  hook `{action: autofocus}` (until 2026-10-12) is no longer an action: a
  recipe that still has it is translated into `{action: call, args: {action:
  <the action with role autofocus>}}` when it is validated (or loaded with
  `Recipe.load(path, registry=...)`), and refused with a clear message when no
  connected module declares that role.

**During the scan** (the THROUGHOUT column, **+ New**): autofocus at the start of
every row, a reference every 100 points.

```yaml
  - {when: each_sweep, axis: pos_x, edge: start, every: 1, on_error: continue,
     action: call, args: {action: camera.autofocus}}
  - {when: every_n_points, n: 100, action: call, args: {action: vna.take_reference}}
```

- A **sweep** of an axis is one pass of it from first to last value while the
  axes outside it stand still. "Start of each sweep of x" is therefore "before
  every row", at any depth and with zig-zag too; it fires after the row's new
  values are set. `edge: end` fires after each sweep except the scan's last;
  `every: 3` only on every third sweep.
- The card shows how often each routine will fire ("fires 732×").
- `on_error: continue` ("carry on if it fails", ticked by default for these):
  a failure is logged and the scan goes on. A failed camera autofocus puts Z back
  where it started.
- THROUGHOUT also offers **before each point** / **after each point**
  (`before_point` / `after_point`), which is where `abort_if` and `skip_if`
  usually sit.

### Action arguments: a step's Advanced options

An action that declares arguments in its `describe` (`args`: name, label,
type float / int / bool / enum / string, unit, min / max, options, default,
help) gets a **gear button** on its routine step. It opens the step's
**Advanced** options in place, built from that list alone -- so any module's
action with arguments gets them, not only the camera's. Each line has a tick
box: **ticked = sent** with the action, unticked = not sent, and the module
uses its own setting. The values set are shown as small tags on the step, so
a closed step still says what it does differently. In the recipe they are the
step's `args`:

![a routine step's Advanced options](../front-panels/suite-routine-args.png)


```yaml
  - {when: each_sweep, axis: pos_x, edge: start, every: 1, on_error: continue,
     action: call, args: {action: camera.autofocus_at_position,
                          args: {ix: 0, iy: 0, routine: one_way}}}
  - {when: before_scan, action: call, args: {steps: [
       {action: camera.autofocus_at_position, args: {x_um: -12.5, exposure_us: 65}},
       {action: camera.save_picture}]}}
```

They travel with the definition (.yaml, and every .nc), are checked by
`validate()` against what the module declares (an unknown name, a value
outside min / max or not one of the options is refused before anything
moves), and are passed to the verb -- plus the declared default of anything
left out, as before. The simulator offers `sim_focus_at` to try it without a
rig.

### Generic steps: wait, check, pause, comment, compute, delay

Besides "set" and "run an action", a routine's steps can be one of seven
generic steps (the **＋ other step ...** list under every routine). They are
deliberately simple -- no loops, no if/else; several dies are a queue of scans.
Each sits in a routine's `steps` list, in order with the sets and actions (or,
on its own, as a hook: `{when: before_point, action: abort_if, args: {condition: ...}}`).

**`wait_until`** -- wait until a condition has been TRUE without a break for
`hold_s` seconds (0 = true once). `timeout_s` is required; then
`on_timeout: stop` (default) ends the scan cleanly, `continue` logs and goes on.
Abort works during the wait; the log shows progress every 30 s
("waiting: ppms.temperature = 10.03 (want ...), held 120/600 s").

```yaml
  - {when: before_scan, action: call, args: {steps: [
      {set: {ppms.temperature: 10}},
      {wait_until: {condition: "abs(ppms.temperature - 10) < 0.05",
                    hold_s: 600, timeout_s: 7200, on_timeout: stop}}]}}
```

**`abort_if`** -- stop the scan if the condition is true: like Abort (the
after-scan routine runs, the points so far are saved), and the file's
`stopped_by` attribute says why. Anywhere except `after_scan`.
`scope: scan` (default, "abort scan") ends only this scan -- a queue goes on
with the next one; `scope: all` ("abort all") ends this scan AND the rest of
the queue, the choice for a safety condition. The file's `stopped_scope`
says which. The same two choices exist for a `wait_until` that times out
(`on_timeout: stop` / `stop_all`) and on the pause banner (Abort scan / Abort
all); the queue's own buttons are Abort and Stop queue.

```yaml
  - {when: before_point, action: call, args: {steps: [
      {abort_if: {condition: "ppms.temperature > 15", scope: all}}]}}
```

**`skip_if`** -- leave the CURRENT point out: it is stored as not measured
(NaN) and the scan goes on with the next one. At `before_point` (and
`every_n_points`, `each_sweep` start) the point is not measured at all; at
`after_point` (`each_sweep` end) its values are thrown away. Refused before /
after the scan and in a fly scan. The file lists the skipped grid indices in
`skipped_points` (and `skipped_count`), so a skipped NaN is not mistaken for an
unfinished scan.

**A point an instrument cannot produce is skipped too** (2026-12-02): when a
setter is refused with `"skip_point": true` (developer notes section 4; e.g.
superk, a wavelength between two crystals), that point is left out the same
way -- not measured, in `skipped_points`, with a warning in the scan log -- and
the scan goes on. Any other refusal still ends the scan, keeping the points
measured so far.

```yaml
  - {when: after_point, action: call, args: {steps: [
      {skip_if: {condition: "hf2.r1 < 1e-6"}}]}}
```

**`pause`** -- wait for you: the Scan tab shows an amber banner with the
message and **Continue** / **Abort scan** (Abort scan stops like `abort_if`).
A run without the GUI (a script) fails at the step with a clear message, or
with `headless: continue` only logs it.

```yaml
  - {when: before_scan, action: call, args: {steps: [
      {pause: {message: "Insert the polariser, then Continue"}}]}}
```

**`comment`** -- add a timestamped line to the file's comment log (attribute
`comments`, a JSON list of `{time, point, index, text}`; point is null before /
after the scan). `{parameter.id}` is filled with the current value (`%.6g`);
an unknown one is left as written, with a warning in the log.

```yaml
  - {when: before_scan, action: call, args: {steps: [
      {comment: {text: "sample rotated 90 deg; T = {ppms.temperature} K"}}]}}
```

**`compute_set`** -- set a parameter to the value of a formula, with the same
blocking set (and the same restore) as a plain set. A value outside the
parameter's limits makes the step FAIL (it is never clamped), and `on_error`
decides.

```yaml
  - {when: before_point, action: call, args: {steps: [
      {compute_set: {set: {smb.frequency: "2800 + 28 * clMag.field"}}}]}}
```

**`delay`** ("wait (delay)" in the builder: a row "wait [N] s") -- wait a
fixed time, from 0.1 s to 24 h, at any moment (before, after or throughout
the scan). Abort ends it within 0.1 s; the log says "waiting N s" (and the
progress every 30 s). A condition has no clock: "wait until time > 200" is
refused with a pointer to this step.

```yaml
  - {when: before_scan, action: call, args: {steps: [
      {set: {magnet.field: 0}},
      {delay: {seconds: 120}}]}}
```

**`record`** ("record a reading" in the builder: tick the detectors, type a
name) -- take a FRESH reading of scalar detectors (triggered and waited for,
exactly like a scan point; never a cached status) and keep it in the data
file as `<detector>_<name>` (name default `record`). Its dimensions follow
the moment: one value before / after the scan; one per sweep at `each_sweep`
(the scan dims OUTSIDE the axis -- a dark current per wavelength when the
field is the inner axis; `every: m` leaves the other sweeps NaN); one per
point at `before_point` / `after_point`. Numbers only (float, int, bool), not
at `every_n_points` / `before_axis` / `after_axis`, and not per averaged
repeat. A point measured again after a fault pause overwrites its cell.
Example: `recipes/mo_dark_current.yaml` (simulator). The MO spectrometer's
real measurements -- `recipes/mo_faraday_spectrum.yaml` and
`mo_faraday_loop.yaml` (Faraday rotation + ellipticity in transmission) --
are explained step by step in
`docs/MO_SPECTROMETER_PROCEDURE.md`; `run_mo_check.py` validates them against
the modules' own describe (started in simulation on scratch ports).

```yaml
  - {when: each_sweep, axis: field, edge: start, action: call, args: {steps: [
      {set: {superk.rf: 0}}, {delay: {seconds: 1}},
      {record: {detectors: [signaloc_kerr.dc, signaloc_far.dc], name: dark}},
      {set: {superk.rf: 1}}, {delay: {seconds: 1}}]}}
```

**Conditions and formulas** use a small restricted language
(`scan_core/expr.py`, parsed, never `eval`): numbers, `'text'`, `True`/`False`,
parameter ids as in the palette (`ppms.temperature`), `+ - * / **`, unary `-`,
`< <= > >= == !=` (chained: `9.95 < ppms.temperature < 10.05`), `and or not`,
parentheses, `abs min max round`. Anything else (other calls, indexing,
attributes, lambdas, ...) and unknown ids are refused when the definition is
VALIDATED -- the builder shows a red border and the reason as you type,
with the closest ids of the connected instruments ("unknown parameter
'ppms.temprature' -- did you mean ppms.temperature?"). You need not type ids
from memory: the box completes the word at the cursor from every parameter
the connected modules offer (label and unit shown; "temp" finds
`ppms.temperature`), and its **insert...** button lists them by module, plus
the functions, and inserts the choice at the cursor. The **＋ run an action
...** list likewise shows only the actions the connected modules offer,
grouped by module, and says "(no actions offered by the connected
instruments)" when there are none.
**A parameter id reads the status cache**: a settable's readback, a detector's
current value (a lock-in's last acquired sample) -- never a new acquisition.
Array detectors (a VNA trace) cannot be used. `==` on measured numbers is
exact: write `abs(a - b) < 0.01`.

## Navigator: find your way on a large sample

The **Navigator** tab of the measurement suite puts the sample's design file
under the stage. Open a **GDS/OASIS** layout (drawn as vectors, exact
micrometres; read with `gdstk`, no KLayout needed) or an **image** whose real
width you type in. Then register it:

1. Put a feature at the setup's reference point (a probe beam's spot, a
   cross-hair), click it on the design, **I am here**. With
   one point the rotation is the one you set by eye (+/-1, +/-90 buttons).
2. A second point far from the first **fits** the rotation and the stage's
   scale (the design's scale is exact, so a fitted scale that is not 1.000 is
   the stage's error). From three points the residuals say how good it is and a
   mirrored sample is detected; from four, X and Y may scale differently.
3. Click anywhere: the stage coordinates are shown, **Go there** moves.
4. An open-loop stage drifts: click the feature you actually see and
   **correct offset only** -- rotation and scale are kept.

It moves whichever stage is connected through the same parameters a scan uses.
Any two settables in a LENGTH unit (m, mm, um, nm ...) can be its X and Y
(`navigator.stage_pairs(registry)`, best first): a pair whose module declares
describe `role: stage_x` / `stage_y`, then the same module's `..._x` / `..._y`
(position_x / position_y), then any other two in the same unit;
`make_pair(x, y)` takes the user's own pick. **Final approach** makes every move end in +X/+Y over
that distance, so an inertia stage arrives from the same side every time. A
session (design path + reference points) saves next to the design as
`.nav.json`.

![navigator](../front-panels/suite-navigator.png)

*A made-up 4.6 mm test chip registered with two reference points (diamonds),
the stage position with the camera's field of view (green) and the selected
target (amber). Simulated stage.*

## Fly scans: move without stopping, bin by the measured position

A stepped scan visits every point: set, wait until settled, measure. For an
image that is mostly waiting. A **fly scan** moves the stage slowly and
continuously across each row while the detectors AND the stage position are
recorded all the way (a *stream*: every reading with its time stamp). Each
detector sample is then given the position the stage had at that moment, and
the samples are averaged per pixel. The result is the same regular grid a
stepped scan gives -- same coordinates, same file -- built from where the stage
really was.

In the Scan Builder, open **Advanced** on the innermost axis row and tick
**fly this axis** in its FLY group; give a speed, and `pts` become bins. The
same group holds the speed knob, the row timeout, the lag correction and the
readback; the direction (one-way or zig-zag) is in the POINT group of the same
panel. In a recipe:

```yaml
axes:
  - {type: linear, param: kim.position_y, start: 0, stop: 20, num: 21}   # stepped
  - {type: fly, param: kim.position_x, start: 0, stop: 50, num: 101,     # flown
     speed: 5, speed_param: kim.velocity_x,
     zigzag: true}      # every other row flown backwards
detectors: [hf2.x1, hf2.y1]
```

![a fly scan](../front-panels/suite-fly.png)

*A zig-zag fly scan over the simulated islands: Y stepped, X flown at 60 um/s,
31 x 91 pixels in under a minute.*

**The speed knob.** `speed` is always in the flown knob's unit per SECOND.
The control it is set on (`speed_param`) is the one the module declares in
`describe` (`speed_param: velocity_x` on its position knob -- kim, piezo,
stage, smaract and ddr25 do); only for a module that does not say, the
builder guesses a control of the same module whose unit is a rate of the
position's (`flyscan.find_speed_param`). A control in another rate unit is
converted (`flyscan.speed_factor`, `units.rate_factor`: 2 um/s is set as
120000 on a `nm/min` control; /s, /min and /h, within one unit family). The
builder's FLY group lists the declared control first, then every other rate
of that module; the speed box stays in um/s (the knob's unit per second),
its range is the control's limits converted, and the label says what the
control will receive ("um/s  (= 120000 nm/min)").
User-facing messages call the samples' cells "bins" and the moving
instrument "the positioner".

What it takes care of:

* **The lock-in lag.** A lock-in's output describes where the stage was a few
  time constants ago, so a flown image is shifted by speed x delay -- in
  opposite directions on forward and backward rows. Each module states the lag
  of every channel it streams (a lock-in: order x tau, the filter's group
  delay), and every sample is moved back by it before its position is looked
  up. `run_fly_demo.py` shows the difference:

  ![lag correction](fly_demo.png)

  The correction removes the SHIFT; features finer than speed x delay are still
  smeared, and the run log says so after the first row.
* **Enough samples per pixel? -- a warning, never a refusal** (2026-10-11).
  A stream delivers what it delivers: a lock-in 50 samples a second, an
  oscilloscope one per RECORD (a few a second, fewer at a slow time base). A
  module may say how many in its `stream` block (`rate_hz`); from it the
  Scan Builder's summary shows the expected samples per bin of the thinnest
  stream ("~0.25 samples/bin (scope.ch1_pk2pk)") and a WARNING below one,
  naming the detector and the speed that gives >= 1 and >= 3 per pixel. Run
  stays enabled: the user decides. The run log repeats the estimate at the
  start, says the first row with EMPTY pixels (no sample fell in them: NaN in
  the data), and ends with a count -- "scope.ch1_pk2pk: 37 empty pixel(s) in
  12 of 40 rows -- slow down the fly speed". Samples a module says went by
  unread (`missed`: a scope that was still reading the previous record) are
  warned the same way. `flyscan.sampling_estimate` / `fly_warnings`.
* **Only streamable parameters.** Every detector, and the position, must be one
  its module can record continuously (a `stream` block in `describe`; hf2's scan
  detectors, the PM16's power, kim's positions, the camera's laser position and
  the VNA's traces and points so far). Anything else is refused before the
  stage moves -- including a trace whose module cannot stream it, and anything
  with more than one dimension of its own.
* **Samples per pixel** (`<det>_n`) and their spread (`<det>_std`) are stored
  next to every detector; a pixel no sample fell into is NaN, never 0. A
  complex detector is averaged COHERENTLY (the mean of the complex values,
  never of |z|) and its `_std` is the RMS distance of the samples from that
  mean, `sqrt(mean |z - mean|^2)`.
* **Rows end on the measured position**, not on the settle rule: a stage that
  reports "not moving" from a stale status frame cannot cut a row short.
* **The speed is put back** for the approach to each row and at the end; an
  Abort mid-row stops the stage where it is and keeps what was measured.
* Routines: `start/end of each sweep` works (a sweep of the fly axis is one
  row); per-point routines are refused -- the stage never stops at a point.

```bash
uv run python run_fly_demo.py                          # the simulator, the figure above
uv run python run_fly_demo.py --lab --from 0 --to 20   # the running kim + pm16 (or --det hf2)
```

On the kim stage "measured position" means the step counter; it drifts from
the true position over long scans just as a stepped scan's does. To get rid of
that, fly in the **camera's** coordinates:

```yaml
axes:
  - {type: linear, param: camera.laser_y, start: -10, stop: 10, num: 21}
  - {type: fly, param: camera.laser_x, start: -15, stop: 15, num: 61,
     move: kim.position_y, speed: 2, speed_param: kim.velocity_y}
```

`camera.laser_x/y` is where the laser is on the sample, measured from the
tracked template. The grid, the placement of every row (the camera puts the
laser there, closed loop) and the binning are all in those coordinates; `move`
names the stage that flies the row (in the builder: "move with"). How stage and
camera relate is not assumed: the stage is sent well past the end, the row ends
when the camera sees the far edge, and the direction is learned on the first
row (logged). A stage axis that does not move the camera coordinate stops the
scan with "does not move ... the other axis?" -- on the KIM rig the camera is
mounted 90 deg to the stage, so camera x is kim Y.

### Flying any knob: field, frequency, ... (2026-10-09)

A fly axis is not only for stages. A module that can SWEEP a knob at a set
pace declares a `ramp` block on it in `describe` (INSTRUMENT_MODULE_GUIDE.md
6b, "Ramps"), and the fly axis then flies that knob: the module sweeps it from
one end of each row to the other, the detectors stream, and every sample is
binned by the ramp's readback.

```yaml
axes:
  - {type: linear, param: dssg.frequency, start: 2000, stop: 6000, num: 41}   # stepped
  - {type: fly, param: clMag.field, start: -50, stop: 50, num: 201,          # flown
     speed: 2,                       # mT/s -- or row_time_s: 60, or nothing: the module's default
     zigzag: true}
detectors: [hf2.r1]
```

**Binned by measurement, or by command.** Each ramp says what its readback is:

| knob (pilot) | who sweeps | readback | `fly_binned_by` |
|---|---|---|---|
| clMag field | the service's control loop (setpoint moves, PI follows) | the Hall probe, every reading | `measurement` |
| ppms field | MultiVu itself (linear approach at the rate) | the measured field, read fast during the sweep | `measurement` |
| dssg frequency | the service, in steps (`suite_common/softramp.py`) | every frequency it SENT, with its time | `command` |

The fly coordinate in the data file carries `fly_binned_by`, so anyone can
tell later whether an axis is what the instrument reported or only what it was
told. A knob that can do neither (no stream of its value, no ramp block) is
refused before anything moves: "cannot be flown -- step it with a linear
axis". The row ends when the module says its numbered sweep is over (never on
a settle rule); Abort stops the sweep where it is; `zigzag: true` on the fly
axis sweeps every other row backwards; the lag correction works as for a stage.

```bash
uv run python run_fly_any_demo.py      # a field x frequency map: stepped, field flown, frequency flown
```

![any-knob fly](fly_any_demo.png)

*The same simulated FMR map stepped (one reading per point), with the FIELD
flown (binned by the measured field) and with the FREQUENCY flown (binned by
the commanded frequency). The flown maps average ~15 samples per pixel.*

Which other modules could get a ramp: `docs/ROADMAP.md`, "Fly scans over any
knob".

### Flying with a VNA: whole traces or single frequency points (2026-10-09)

A VNA sweeps its frequencies itself, so in a fly scan it streams every
completed sweep as ONE sample. Two ways to record it:

| detector | what one sample is | time stamp | in the file |
|----------|--------------------|------------|-------------|
| `vna.s_s21` (also `u_s21`, `ln_ratio_s21`; the primary S-parameter) | the whole complex trace | the MIDDLE of its sweep | `(..., pixel, freq)`; `_n` per pixel |
| `vna.point_1`, `point_2`, ... | S at ONE frequency of the sweep | the moment THAT point was measured | `(..., pixel)`, a scalar |

    axes:
      - {type: fly, param: clMag.field, start: 20, stop: 90, num: 36, speed: 5}
    detectors: [vna.s_s21, vna.point_1, vna.point_2]

* **Traces** are binned pixel by pixel as the element-wise COHERENT mean of the
  traces whose time stamp fell into the pixel; `<det>_n` counts traces (one
  number per pixel, not per frequency), `<det>_std` is the element-wise spread.
  The trace's frequency coordinate is read once at the start, exactly as for a
  stepped scan, and must not change: a different S-parameter, band or point
  count during the scan stops it (the VNA refuses mid-stream, scan-core
  between rows).
* **Why the middle, and why points.** A sweep takes time (points x ~1.2/IFBW),
  and while the field moves every point sees a different field. Filed at the
  sweep's middle, a trace is right ON AVERAGE (lag 0: the mean moment of the
  sweep is its middle), but point 0 belongs half a sweep earlier and the last
  point half a sweep later -- the run log warns when one sweep spans more than
  a pixel. A **point channel** is stamped at `t_start + (i + 0.5) T / n`, the
  centre of its own dwell, so it has neither lag nor smear: fly fast and
  record the few frequencies you need. Choose them in the VNA's GUI ("Fly
  points", in GHz), in its Settings > Stream (`points_Hz`), or with
  `set_stream_points`; the nearest grid point is used and the label says
  which (`S21 at 3.01 GHz`).
* **u and ln_ratio** need the VNA's reference exactly as in a stepped scan:
  with none, one that does not match the sweep, or one replaced mid-scan, the
  scan stops with the VNA's reason rather than filing NaN.
* The data viewer opens the file as any other (a trace map per pixel; `_n`
  and the point channels as lines).

### Averaging a flown axis: repeat + fly

A `repeat` axis in mode **average** above a fly axis flies every row again N
times and stores, per pixel, the combination of the repeats WEIGHTED BY THE
SAMPLES each put into the pixel:

    N   = sum_i n_i                                   <det>_n
    M   = sum_i n_i m_i / N                           <det>   (coherent for complex)
    std = sqrt( sum_i n_i (s_i^2 + |m_i - M|^2) / N ) <det>_std

-- exactly the mean and the spread of all those samples together, the spread
BETWEEN repeats (drift) included. A pixel empty in one repeat uses the
repeats that have it. Works for single values and VNA traces, with zig-zag
and the lag correction (both act on each row before anything is pooled); the
live plot and an aborted scan show the running mean. Use `keep` instead to see
the repeats one by one.

Not the same thing: one mean per ROW (below), which collapses the flown axis
itself.

### One mean per row: `collapse: mean` (2026-10-10)

Sometimes the row is only a way of collecting samples: fly the field across
a window and keep one number per frequency, or average a signal over a strip
of the sample. Tick **collapse to one mean per row** in the axis's FLY group
(Advanced), or write

    - {type: fly, param: kim.position_x, start: 0, stop: 50, num: 101,
       speed: 5, speed_param: kim.velocity_x,
       collapse: mean,                  # default: none
       collapse_keep_pixels: true}      # default: true

and the file ALSO holds, for every row, `<det>_rowmean`, `<det>_rowmean_n`
and `<det>_rowmean_std`, without the fly dimension (a VNA trace keeps its
frequency axis: one mean trace per row). The pixels are pooled with the
formula above, now over the pixels of the row: weighted by their samples, so
the row mean is the mean of EVERY SAMPLE the row recorded -- not the mean of
the pixel means, which would give a pixel with 2 samples the same weight as
one with 20. The `_rowmean_std` is the spread of all those samples around the
row mean, so it includes the variation ALONG the row (an edge, a resonance
the field crossed): it is the spread of the row, not the noise of one pixel.
With a repeat in mode average above the fly axis, the repeats are pooled
first, pixel by pixel, then the row. Zig-zag and the lag correction act on
each row before that, as always.

By default the pixel variables stay in the file next to the row means.
Untick **keep pixel data** (`collapse_keep_pixels: false`) for a long scan
where only the mean matters: the file then keeps only the row means (the fly
coordinate stays, with its settings). The live plot shows the pixel map while
the scan runs either way. The fly coordinate says `fly_collapse = mean` and
`fly_collapse_keep_pixels` (1/0); the file header `fly_row_mean` (the fly
dimension) and `fly_pixels_kept`. The row's tag reads "row mean" (or "row
mean only"); the time estimate does not change -- the rows are flown exactly
as before.

## Scripts: set, wait, scan in a loop

For what a fixed recipe cannot say -- "at each temperature, wait until it has
been stable for ten minutes, focus, then map" -- there is a Python API,
`scan_core.api`. Full guide: [docs/SCRIPTING.md](../docs/SCRIPTING.md).

```python
from scan_core import api

with api.connect() as lab:                  # the services Mission Control runs
    for t in [5, 10, 20, 50]:
        lab.set("ppms.temperature", t)      # blocks until settled
        lab.wait_until("ppms.temperature_stable", hold_s=600, timeout_s=7200)
        lab.run("camera.autofocus")         # raises if the focus failed
        lab.scan("recipes/field_map.yaml", name=f"map_{t}K", temperature_K=t)
```

```bash
uv run python examples/temperature_series.py   # runs on the simulator as delivered
uv run python examples/wait_then_scan.py
uv run python examples/sample_positions.py     # one scan per die
```

A script is treated like a scan: it claims every instrument it changes (refused
while another PC holds control, or another scan uses it), its scans are saved
with the suite's names in the suite's data folder, and Ctrl+C aborts a scan
cleanly with the measured points saved.

## Smart sampling: measure only where something happens

Two features skip the parts of a scan where nothing happens and still hand
back the full grid, with NaN (or a baseline) where nothing was measured and a
mask in the file that says which is which:

- the **scout pass** (below): take a quick look along any axes first, then
  measure in detail only where the scout saw something. This covers the
  patterned sample (elements on a substrate) and the FMR line in field x
  frequency.
- the **window** (`window:`, `scan_core/window.py`): a slow array detector
  (a spectrum analyser trace, a spectrometer) sweeps only a band around the
  peak a **predictor** expects at each point -- FMR by Kittel's formula, a
  straight line in any knob, a formula you type, or your lab's own (below).
  Spec: `docs/DEVELOPER_NOTES.md` (4, 4j) and `INSTRUMENT_MODULE_GUIDE.md`,
  "Window".

### Window predictors

The window needs to know where the peak should be at each point. That is a
**predictor** (`scan_core/predictors.py`); pick one in the Scan tab's WINDOW
card (its rows are built from what the predictor declares) or in the recipe:

```yaml
window:
  detector: fmr
  predictor: kittel            # kittel | linear | expression | your own
  inputs: {field: magnet.field, angle: 30.0}   # a parameter id or a number
  params: {g: 2.0, meff_mT: 1750, hk_mT: 5}
  options: {model: inplane}
  margin: 300                  # half width ...
  margin_unit: MHz             # ... ("" = the detector's axis unit)
  track: true                  # correct meff_mT from every clean line
  full_every: 20
```

| predictor | peak | inputs | tracks |
|---|---|---|---|
| `kittel` | FMR, in-plane (uniaxial Hk) or out-of-plane | `field`, `angle` | `meff_mT` |
| `linear` | `a + b * x` | `x` (any knob) | `a` |
| `expression` | your formula, e.g. `0.028*sqrt((B+hk)*(B+hk+meff))` | any name you map to a knob | the parameter named in `options.tracked` |

![The WINDOW card with the expression predictor](../front-panels/suite-window-expression.png)

The expression is parsed by a whitelist, never `eval`'d: numbers, names,
`+ - * / **`, `sqrt abs sin cos exp log` (radians) and `pi`. A math error
(a square root of a negative number) means "not valid here" and the point
sweeps the full band. `options.unit` says what unit the formula's result is
in (`GHz`); empty = the detector's axis unit.

**Adding your own.** Put a Python file in `scan-core/lab_predictors/` (one
file per predictor; the folder is yours: it is not in git, updates and
the installer never touch it, and Mission Control's *Export settings...*
and `tools/lab_backup.ps1` back it up). It is imported the first time a scan
or the builder asks for predictors:

```python
# scan-core/lab_predictors/cavity.py -- a cavity mode tuned by temperature
import math
from scan_core import predictors as P

class Cavity(P.Predictor):
    name = "cavity"                       # what a recipe writes as `predictor:`
    label = "Cavity (thermal tuning)"     # what the builder's combo shows
    help = "f = f0 * (1 - alpha * (T - T0))"
    output_unit = "GHz"                   # converted to the detector's axis unit
    inputs = (P.Input("T", "temperature"),)            # read in its own unit (K)
    params = (P.Param("f0", "f0", "GHz", 9.5, 0, 100),
              P.Param("alpha", "alpha", "1/K", 1e-5, -1, 1, decimals=8),
              P.Param("T0", "T0", "K", 300.0, 0, 1000))
    tracked = "f0"                        # corrected from every clean peak

    def predict(self, x, p, options):     # NaN = "not valid here"
        return p["f0"] * (1 - p["alpha"] * (x["T"] - p["T0"]))

    # track() is optional: without it the tracked parameter is found by a
    # 1-D root find; write the closed form when there is one
    def track(self, peak, x, p, options):
        return peak / (1 - p["alpha"] * (x["T"] - p["T0"]))

P.register(Cavity())
```

A file that fails to import does not stop anything: the recipe that names
it is refused with the import error in the message.

### The scout pass

*Take a quick look first, then measure in detail only where something is
happening.* It works for any scan with something to measure:

1. **The scout** reads ONE quick, scalar detector (a reflectivity, a power
   meter, a lock-in R) at every k-th point of the axes ticked **scout** (k per
   axis, default 3; the last point of each axis is always included, so 30
   points give 0, 3, ..., 27, 29). Scouting two axes at every 3rd point costs
   1/9 of the points.
2. **The mask:** the scout's readings are interpolated onto the full grid and
   a point is kept where the reading is
   - `above` / `below` a threshold (`auto` = Otsu's method, which finds the
     level between two groups such as substrate and elements; a number; or
     `{fraction: f}` of the range), or
   - `deviates` from the background: |value - median| > k x noise, with
     noise = 1.4826 x the median absolute deviation (a robust estimate) and
     k = 4 by default. This finds peaks AND dips without being told the sign,
     and works on a sample with several levels or a gradient. It assumes the
     background is most of what the scout sees.

   The kept area is grown by a `margin` in **grid points** (default `auto` =
   half the coarse step rounded up: 2 points for every 3rd), so edges are measured too.
3. **The scan** then visits only the kept points. The others are never moved to
   (no travel, no settle) and stay NaN, so the result is still the full matrix.

```yaml
axes:
  - {type: grid, x: {param: pos_x, start: -45, stop: 45, num: 61},
                   y: {param: pos_y, start: -45, stop: 45, num: 61}}
detectors: [lockin_r]
scout: {axes: {pos_x: 3, pos_y: 3}, detector: reflectivity, keep: above}
```

```yaml
# not XY: an FMR map measured only around the line (recipes/scout_field_freq.yaml)
axes:
  - {type: linear, param: field,   start: 0,   stop: 120,  num: 41}
  - {type: linear, param: rf_freq, start: 600, stop: 2000, num: 81}
detectors: [lockin_r, lockin_phi]
scout: {axes: {field: 2, rf_freq: 3}, detector: lockin_r, keep: deviates, k: 4,
        settings: {rf_power: 10}}
```

**The other axes.** Unscouted axes OUTSIDE the scouted ones follow
`per_outer`: `once` (default) scouts once at their first values and uses the
same mask for all of them, because a patterned sample does not move with the
field. `each` scouts again at every step of them, right before that step is
measured, for a feature that moves with them (an FMR line drifting with the
angle). Unscouted axes INSIDE a scouted one are held at their **first value**
during the scout, and the mask then holds for all their values. For example,
an XY scout on reflectivity with a field sweep at every point measures the
whole field sweep on the elements and none of it on the substrate. If the
feature depends on such an axis, scout that axis too.

**Scout-only settings.** `settings: {hf2.tc1: 0.001}` holds those values only
during the scout and puts the old ones back for the real scan, also after an
Abort or an error. A short lock-in time constant or one scope average makes the
scout fast even on the same instrument.

**Your own mask.** `from:` takes a file instead of the scout:
- an **image** (.png .tif .bmp .jpg; a colour image is read as its
  brightness) or a number **matrix** (.csv, .txt/.dat, .npy). This needs
  exactly two scouted axes: columns run along the FIRST axis in `axes` (X),
  rows along the second (Y). With `keep: above`, bright pixels or large
  numbers mean *measure*. Without `extent` the picture covers exactly the
  scan's area, with its first row at the start of Y.
  `extent: {x: [x0, x1], y: [y0, y1]}` places it elsewhere (give y as
  [y1, y0] to flip it).
- an **earlier scan**: `from: {file: run1.nc, detector: lockin_r}`. Its
  detector is interpolated onto the new grid of the scouted axes. Each axis
  is matched by coordinate NAME (or by the parameter it swept), and a missing
  one is an error.

Points outside the file's range are measured. Matching is by coordinate value,
never by index, so a mask works in camera coordinates (`camera.laser_x/y`,
which follow the sample) as well as in absolute stage µm. A stage-µm scan used
on a camera-coordinate scan is refused, because the two differ by the stage's
drift.

**In the file:** `scan_mask` (int8, 1 = measured) on the scouted axes, plus
the outer ones with `per_outer: each`; the scout's own readings `mask_<detector>`
on coarse axes `mask_<axis>`; and the attributes `mask_json` (the block, also as
`scout_json`), `mask_threshold`, `mask_points`, `mask_source`,
`mask_margin_points` and `mask_margin` (in the axes' unit, when that is one
length). These are the names the XY mask of 2026-10-07 used, so old and new files
read the same way. An old recipe's `mask:` block still loads: it is translated
to `scout:` (its margin in the axes' unit becomes grid points), and only
`scout:` is written.

**In the Scan Builder:** open **Advanced** on each axis row to scout and tick
**scout this axis** in its SCOUT group, with its coarse step and its own
margin (auto = half that step). The **SCOUT PASS** line at the bottom of the axis stack is
always there. Click it to open the options and a preview of the points the
scout will visit (or, for a file, **Preview mask**). The summary shows the
scout's points and its time. How many points follow is "decided by the
scout", and the estimate becomes the measured remaining time once it has run.
During the run the scout's map fills in the live plot, the progress bar counts
its points, and afterwards the threshold used and the number of points kept
stay in the status line.

![the scout pass on the Scan tab](../front-panels/suite-scout-scan.png)

### Advanced axis settings

Each axis row shows only what you edit all the time: the parameter, from, to
and pts. Everything else about the axis sits behind its **Advanced** button,
which opens a panel under the row (one row at a time):

- **FLY**: fly this axis, its speed and speed knob, the stage that moves it
  (for a measured coordinate), the row timeout, the lag correction, the
  readback, and one mean per row (with or without the pixel data);
- **SCOUT**: scout this axis, its coarse step and its margin in grid points;
- **POINT**: the axis's name in the data file, its **direction** (one-way or
  zig-zag, below), and the routines bound to it (edited under ROUTINES >
  THROUGHOUT).

**Zig-zag, per axis** (since 2026-10-11; before, one "zig-zag" box next to Run
applied to the whole scan). `zigzag: true` on an axis sweeps that axis
BACKWARDS on every other sweep of it -- every other time the axes outside it
advance -- so it does not go back to its start each time. On a fly axis every
other row is flown back. It works on any axis but the outermost one, where
nothing outside it advances (the box is greyed there; a grid row is the
exception, its fast dim zig-zags inside the row); a repeat axis cannot zig-zag.
The data are the same either way, only the path between points changes. Tick
it on several axes and the path is one continuous line: every step moves one
axis by one point. The old scan-wide switch and its rule are GONE (removed
2026-10-11): an old recipe that still says `zigzag: true` at the top is read
as `zigzag: true` on every axis inside the outermost one (never on a repeat)
and runs in the per-axis order -- the same order for a 2-D scan; in 3-D and up
without the extra fly-back per outer step the old rule made when a middle axis
had an even number of points. Saved again, it says so per axis; the scan-wide
key is never written.

**Copy from axis...** takes the fly, zig-zag and scout settings of another
row, except what does not fit (a speed in um/s onto an axis in deg, fly onto
an axis that is not streamed); the skipped parts are named in the panel and in
the log. **Reset** goes back to plain stepping. Anything that is not the
default shows as an amber tag on the row ("fly 60 um/s", "zig-zag", "scout
x3"), so a closed panel hides nothing; the summary names the axes that
zig-zag.

The data file carries these settings on each axis's coordinate as well as in
`recipe_json`: `fly`, `fly_speed`, `fly_speed_units`, `fly_speed_param`,
`fly_move`, `fly_readback`, `fly_lag_correction`, `fly_timeout_s`,
`fly_zigzag`, `fly_collapse`, `fly_collapse_keep_pixels`, `zigzag` (1 on every
coordinate that really zig-zagged), `scout_every`, `scout_margin` (`auto`) and
`scout_margin_points`. Only what is set is written.

**No autofocus before the scout pass** (a warning, 2026-10-11; by role since
2026-10-12): a measured scout thresholds its reading with Otsu, and that
threshold follows focus. The SCOUT PASS line and the summary say "No autofocus
before the scout pass: the threshold follows focus -- add an autofocus step to
BEFORE SCAN" when ALL of these hold: a module offers an autofocus (an action
whose describe declares `role: autofocus`), no BEFORE SCAN routine runs it,
and focus matters for this scout -- every scouted axis is a position (a knob
in a length unit: m, mm, um, nm ...) or the scout detector declares
`focus_sensitive: true`. It never stops the run. A scout read from a file is
not warned about; a scout over field x frequency with an ordinary detector
is not either. `scout.autofocus_warning(recipe, registry)`.

![an axis row's Advanced panel](../front-panels/suite-axis-advanced.png)

**Limits:** something narrower than about one coarse step can fall between the
scout's points, so use a smaller step for it. A fly axis cannot be combined
with a scout, because a row is one continuous move. A repeat axis cannot be
scouted, and `per_outer: each` cannot sit inside an averaging repeat.
Routines "at the start of each row" run at the first *measured* point of the
row, and "every n points" counts measured points. Examples:
`recipes/scout_xy.yaml`, `recipes/scout_field_freq.yaml`.

**Diagonal row change** (`diagonal: true`, the "diagonal" box next to Run): at a point where several axes change at once (a new row), every new
setpoint is sent first and only then are they all waited for. Without it the
outer axis moves first, so a camera scan settles at (last column, next row)
before going to the first column. The first rig test of the mask measured that
as one wasted ~3 s settle per row. It is off by default because two moves at
once must be allowed by the hardware: this is fine for the camera's array
point, but a KIM101 moving two channels together is not verified yet. It
applies to the scout too. A knob that cannot be sent without waiting is set
the old way.

## Repeating and averaging: the `repeat` axis

A `repeat` axis sets nothing: everything INSIDE it is done N times. Where it
sits in the axis stack decides what is repeated (in the Scan Builder:
**＋ Repeat** in the axis-stack header, then move the row up or down -- its
caption says what it repeats):

| stack (outer -> inner) | repeats |
|---|---|
| `repeat`, field, freq | the whole scan N times ("runs") |
| field, `repeat`, freq | every frequency sweep N times |
| field, freq, `repeat` | every point N times in a row (the stage does not move) |

![repeat rows in the axis stack](../front-panels/suite-repeat-scan.png)

```yaml
- {type: repeat, num: 5}                       # keep (default)
- {type: repeat, num: 10, mode: average}       # only mean, _std, _n stored
- {type: repeat, num: 30, interval_s: 60}      # a run at most once a minute
- {type: repeat, num: 3, name: run}            # own dimension name
```

**keep** (the default) makes the repeat a real dimension `repeat` (or
`repeat_1`, `repeat_2`, ... with several), coordinate 0..N-1. Every run is in
the file; the viewer shows one run (hold the repeat slider) or their average
(average over it). **Use it whenever in doubt**: drift between runs, one run
spoiled by a bump in the lab, a sample that changes -- all still visible.

**average** collapses the dimension while measuring and stores, per
detector, `<det>` = the mean (float64, NaN ignored), `<det>_std` = the sample
standard deviation over the repeats (NaN with fewer than 2) and `<det>_n` =
how many repeats gave a value (uint32) -- the same trio as a fly pixel. Use it
for long averaging runs where the individual repeats are of no interest and
would make the file N times bigger. The live plot shows the running mean; an
aborted scan keeps the mean of the repeats done so far (`_n` says how many).
Details: the mean of a bool is the fraction of True and of an int a float
(attr `declared_type` keeps the declared type); a complex detector (a VNA
trace) is averaged coherently and its `_std` is the spread of |z|; traces
average element-wise. Not allowed with `average`: enum/string detectors
(there is no mean of two states) and the resonance window -- use `keep`
there. With a FLY axis the pixels are pooled over the repeats instead (see
"Averaging a flown axis" above: `_n` counts samples, `_std` is their spread).
Only one `average` repeat per scan.

**interval_s** (optional) paces the repeats: repeat k of a pass starts no
earlier than k x interval after repeat 0 began -- a time series ("a sweep
every 10 minutes"). A pass that takes longer starts the next one at once; the
wait can be aborted. The builder's ETA counts the repeats and the interval.

A repeat may sit OUTSIDE a fly axis (N fly images), never inside it. Routines
see it like any axis: "start of each sweep of field" with the repeat outermost
runs once per run. Examples: `recipes/repeat_runs_keep.yaml`,
`recipes/repeat_point_average.yaml`, `recipes/repeat_time_series.yaml`.

## A queue of scans

**Load scan…** with several files selected (recipes, `.nc` files, or a saved
queue) opens the queue dialog: rename, reorder, remove. Every entry is validated
against the current instruments before anything runs; **Save queue…** writes
one `.yaml` with the definitions inside it.

![queue dialog](../front-panels/suite-queue-dialog.png)

Each scan gets its own file. **Abort** ends the current scan and the next one
starts; **Stop queue** ends all of it; an error stops the queue.

![a queue running](../front-panels/suite-queue.png)

While a scan runs in the window (a single scan too), the **QUEUE** card under
the plot edits what comes next, with the same buttons as a scan server's
card. **+ Add to queue** adds the Scan tab's definition at the end, and
**+ Add file…** adds a recipe, `.nc` or saved queue. Both are validated
against the live instruments before they are accepted. **Remove**, **Up** and
**Down** change only scans that have not started. Loading several files while
a scan runs adds them in the same way. Each scan keeps the run info it was
queued with. Nothing can be added once the queue is stopping.

## Continue a measurement from a point (2026-10-14)

After a crash, a lost camera pattern or a drift: **Files > Continue…** opens an
earlier `.nc`, says how far it got (and the first point it is missing), and
asks where to continue -- a point number, counted in the order the scan
measures (zig-zag included), with the axis values there (and the run, on an
up-and-down axis). The default is the first missing point; pick an earlier one
to measure the last points again.

The scan is the file's own definition (it is also put in the Scan tab). It must
land on the same grid with the instruments as they are now -- the same axis
points, the same detector axes (e.g. the VNA frequencies) -- or it is refused
before anything moves. A **new** file is written; the earlier one is not
touched. It holds the earlier values, and everything from the chosen point on
is measured again (a point the new run has not reached keeps the earlier value,
so stopping it early loses nothing). Its header says `continued_from`,
`continued_at_point` (1 = first) and `continued_kept_points`.

The before-scan routines run as usual; a routine at the start of a sweep (an
autofocus per row) also runs at the chosen point. Not yet offered: fly axes, a
scout pass, a resonance window, an averaged repeat, camera frames (the dialog
says why). From a script: `lab.continue_scan(path, at_point=37)`.

## The scan server: start on the lab PC, watch -- and run -- from the office

Normally a scan runs inside the measurement suite's window: close the window
and it stops, sit at another PC and you see nothing. The **scan server** runs
scans in a service of their own (`scan_core/scan_server.py`), with the same
wire contract as an instrument module, and every suite -- on the lab PC or in
the office -- becomes a client of it. Closing a suite never stops its scan.

**On the lab PC**

1. Mission Control: start the **Scan server** card (ports 5551/5552). It
   connects to the instrument modules running on that PC by itself (as the
   suite's "Follow the launcher" does) and reconnects when that changes and
   no scan runs.
2. Measurement suite, Settings tab, **SCAN SERVER**: tick *Run scans on this
   PC's scan server*. From now on **Run** (and a loaded queue) go to the
   server; the Measurement tab shows the server's scan. Files go to the data
   folder of that PC, named and checkpointed exactly as before, with the run
   info you typed.

**In the office**

1. Mission Control, **Add remote...**: the lab PC's name, port 5551 (pub
   5552). A "Scan server" card for the lab PC appears; its **GUI** button
   opens the measurement suite watching it. (Or: Settings tab > *Watch scan
   server* > pick it, or type `lab-pc:5551`.) The instruments start at port 5555;
   if your network opens only the instruments' range, either have 5551-5552
   opened too or give the server a free pair inside it (its card's **Ports**).
2. The Measurement tab then says, in one line under the run bar, *watching
   scan server on lab-pc (setup ...)*
   and shows the scan live: progress, ETA, where it is, the live map, the
   server's log (lines marked `[server ...]`), the PAUSED fault banner with
   *Clear fault on ...*, the operator banner (*Continue / Abort scan / Abort
   all*), **Abort** and **Stop queue**. The data stays on the lab PC: the pane
   shows the file's path there.
3. The card **ON THE SCAN SERVER** lists the queue (running / waiting / done
   / aborted); open a scan to read its run info (sample, operator, ...) and
   its definition (axes, conditions, routines, detectors). **Copy to Scan
   tab** loads it here to reuse. With **show what the lab shows** ticked the
   plot follows the lab's choice of detector, X / Y, held slices and colour
   range; untick it to look at something else -- the lab's screen never
   changes either way.
4. **Start scans from the office**: while your suite holds control of the
   server (**Take control** on the server line) -- or nobody holds it -- **Run**
   on the Scan tab starts the scan ON THE LAB PC: the Scan tab shows the
   lab's instruments, their units and live limits -- the server sends its
   own parameter list (`get_registry`), so this works even when the office
   cannot reach the lab's modules, and for a server started with the
   simulator (`--sim`); the server checks the
   scan against its own instruments before it starts (a refusal is shown in
   full); the file gets the run info typed HERE (the **Run info** button
   shows up exactly when you may start scans) and is saved on the lab PC.
5. **Edit the running queue** on the ON THE SCAN SERVER card: **+ Add to
   queue** puts this Scan tab's definition at the end, **Remove** / **Up** /
   **Down** change the scans that have not started (the running one is
   ended with Abort). Every watcher sees the change at once; the server's
   log says who made it. A queue loaded with Load scan... while the server
   is busy goes to the end of the running queue too. The suite on the lab
   PC itself shows the same card and buttons (with *Run scans on this PC's
   scan server* ticked).
6. **Copy to this PC** on a finished scan (or, with none selected, the last
   one saved) brings a copy of its file here and opens it in the Data tab.
7. **Add to my instruments** (on the server line, watching another PC):
   puts every instrument the lab's server uses into THIS PC's list of remote
   services, as Mission Control's *Add remote...* would one by one -- under
   the lab's names, on the lab PC's address. Mission Control shows them as
   remote cards a few seconds later, and this suite can use them after *Stop
   watching*. Ones already in the list are skipped, so a second click adds
   nothing. (An instance such as `sr830_T` is added as an `sr830`; a server
   started before 2026-12-08 does not say which module an instance is, and
   the suite then guesses it from the modules installed here.)

![the Measurement tab watching a scan server](../front-panels/suite-watch.png)

![watching from another PC with control: queue editing, run info](../front-panels/suite-watch-remote.png)

**Who may do what.** Watching is free for everyone. **Abort** and **Stop
queue** are always allowed, from every PC (safety -- like a stage's STOP).
Starting scans, editing the queue, Resume, answering a pause and clearing a
fault follow control -- from any PC: when another PC holds control of the
server they are refused; the header's **Take control** takes it (asking first
if someone else has it). On the lab PC itself, Run goes to the server only
with *Run scans on this PC's scan server* ticked. Stopping the Scan server card
while it runs a scan asks first, then aborts the scan (the points so far are
saved, the after-scan routine runs) and exits.

From a script or a console the same works with
`scan_core.scan_server_client.ScanServerClient` (`submit`, `status`,
`get_live`, `abort`, `queue_add`, `queue_remove`, `queue_move`, `download`,
`get_registry` -> `scan_core.registry_wire.registry_from_wire` to validate a
recipe against the server's instruments, ...). Details: docs/DEVELOPER_NOTES.md, section 4f.

An AI assistant (Claude) reaches the scan server the same way, through the
MCP server `scripts/run_mcp.py` (`scan_core/mcp_server.py`): look, check scan
definitions, save drafts and, if Mission Control > *AI access...* allows it,
run scans. The main README, "AI access", says how to set it up; the
developer notes, section 4n, how it is built.

## Run info, instrument snapshots, and recalling settings

**Run info.** The **Run info** pop-up (its button is in the Measurement
tab's run bar) holds sample, operator, project, series, tags
(comma-separated keywords) and comment -- the standard fields. They are
remembered on this PC between scans and launches, and written into every data
file as attributes with exactly those names (empty ones are left out; the
comment is the scan definition's comment, one field).

A lab records more than that, and different things: **Fields...** sets the
list this PC always shows (suite setting `run_info_fields` in
`suite_local.json`, e.g. `sample, operator, substrate, thickness_nm, tags`),
and **+ field** adds a field of one's own for the runs at hand (the `x`
removes it again). A field that is not standard is written as the attribute
`info_<name>` (`info_substrate = "GGG"`), so it can never overwrite an
attribute the engine writes; the Catalogue indexes it under its plain name
(`where substrate == GGG`). Names are lower case: letters, digits, `_`.
Older files carry `structure` as a plain attribute (a standard field until
2026-10-12); it is read and indexed like any other field. `setup_name`, `aaltoflow_version` (the git
commit), `software_scan_core`, `software_python` and `created` are added by
themselves.

**Snapshots.** Right before the first point, every instrument the suite is
connected to -- not only the ones the scan uses -- is asked for its settings
(`get_config`), its state (`status`) and its `info`. Each lands in the file as
one JSON attribute, `snapshot_<prefix>` (`snapshot_kim`, `snapshot_hf2_lab2`),
with `snapshot_modules` and `snapshot_time`. Big arrays in a status (a trace,
a frame) are stored as `"<array n=...>"`. At the end, `snapshot_end` lists
the settings that changed during the scan (`{}` = none). An instrument that
does not answer gets an `"error"` entry; the scan never stops for it.
Reading it back in Python:

```python
from scan_core.snapshot import read_snapshot
snap = read_snapshot("101205_fmr map.nc")     # {prefix: {...}}
snap["kim"]["config"]["motion"]               # what kim was set to
```

The instrument's idn may contain its serial number. Data files are the lab's
own, so it is kept; untick *Store each instrument's identity* on the Settings
tab (suite setting `snapshot_include_idn`) to leave idn / serial out, e.g.
before sharing files.

**Recall settings...** (Measurement tab, **Files** pop-up, and on the Data
tab for the file shown there): pick a measured `.nc`; the dialog lists, per
instrument in the file, every setting whose value NOW differs from the file
(*Show all settings* for the rest). Nothing is ticked by default: tick what
you want back, or *Select all differences of this instrument*. *Apply
selected* lists the changes, asks, then sends each instrument ONE
`set_config` with only the ticked keys. Instruments that are not connected,
or are a different module under the same name, are greyed out; the state at
scan time is shown for information and cannot be ticked. If another PC holds
control of an instrument the change is refused and reported -- take control
on the Control tab first; the dialog never forces. Settings that depend on a
calibration or on the hardware's state (camera spot calibration, kim step
sizes, a stage's zero) are sent as plain values: check the instrument after
recalling.

## Tests

```bash
uv run pytest -q        # 1174 pass + 6 skipped (2026-10-11), all offline
```

`tests/conftest.py` holds a small fake service that speaks the wire contract, so
the whole engine and client layer is testable with no hardware and no instrument
package installed.

## Status

Built: schema, registry + sim, N-D engine, headless demo, Scan Builder, the
generic instrument client, and a real registry for clMag and smb.
Next: the remaining five instruments, an auto-generated Raw control panel,
adaptive sampling, live fitting, and a Coordinator card in Mission Control.
