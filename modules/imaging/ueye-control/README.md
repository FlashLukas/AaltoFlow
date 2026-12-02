# ueye-control -- IDS uEye USB camera

The simplest camera module of the suite: **image acquisition only**. An IDS uEye
USB camera (written for the **UI-124x** series, USB 2, 1280 x 1024 CMOS, mono or
colour; Device Manager shows "IDS Imaging camera", USB `1409:1240`) through IDS's
uEye API, or a simulator of one. No tracking, no stage, no autofocus -- for that
see `camera-control`.

![front panel](../../../front-panels/ueye.png)

Ports **5645** (commands) / **5646** (status).

## What it does

| | |
|---|---|
| settings | exposure (ms), master gain (0..100), frame rate (fps) -- with the camera's LIVE limits (the longest exposure follows the frame rate) |
| live view | frames back to back, for the GUI and any viewer |
| snapshot | ONE new frame, exposed after the request (and after any setting change), numbered -- the scan-safe read |
| save | a lossless PNG (8-bit grey or RGB) + a `.json` record of exposure, gain and time |
| scan detectors | `image` (2-D, b x b binned, default b = 4 -> 320 x 256), `mean`, `max`, `saturated` -- all from one snapshot |

At start it **adopts** what the camera is set to and changes nothing (exposure,
gain and frame rate are read, not written). Opening a uEye does need two
writes: the colour mode and the image memory -- plus the pixel clock, but only
when `hardware.pixel_clock_MHz` is set (see below and the backend docstring).

## Run

```powershell
cd modules\imaging\ueye-control
uv sync --extra gui                   # simulator + GUI
uv run pytest -q
uv run scripts/run_service.py         # the service (simulated)
uv run scripts/run_gui.py --connect localhost
uv run scripts/ueye_console.py snap   # one snapshot from the console
```

### The real camera

1. Install the **IDS Software Suite** (uEye driver; it brings `ueye_api_64.dll`).
   Check the camera in IDS Camera Manager / uEye Cockpit, then **close Cockpit**
   (a uEye can be open in one program at a time).
2. `uv sync --extra gui --extra real` (adds `pyueye`; name every extra, uv removes
   the others).
3. `uv run scripts/run_service.py --real` (first camera) or `--serial <S/N>`.
   Mission Control's *Instruments...* lists the cameras (`scripts/probe.py`) and
   passes the serial for you.

Per-PC settings go in `ueye.ini` next to `pyproject.toml` (not in git), e.g.

```ini
[hardware]
serial = 4002xxxxxx
color = mono
```

### If every grab fails (transfer error 178)

The pixel clock sets how fast a frame's bytes must cross the USB link. Behind a
USB hub the driver's default (24 MHz on a UI-124xSE) can be too fast: every grab
then fails with `IS_TRANSFER_ERROR` (178) and the status shows it in `hw_error`.
Lower the clock in `ueye.ini` (or Settings > Hardware) and restart the service:

```ini
[hardware]
pixel_clock_MHz = 7      ; 0 = keep the driver default
```

A value the camera does not offer is snapped to the nearest one it does (warn
event). A lower clock also lowers the fastest frame rate (~4 fps at 7 MHz on a
UI-124xSE-C). Plugging the camera straight into the PC is the other fix.

While grabs fail the log shows ONE error, then "grabbing again" when a frame
arrives. A snapshot that fails `acquisition.snapshot_retries` (default 3) times
in a row ends as **failed** (no picture, NaN detectors, an error event), so a
scan pauses on the error instead of waiting for ever.

## Wire (beyond the universal verbs)

| verb | args | reply |
|---|---|---|
| `set_exposure` | `exposure_ms` | ok (applied between two frames; status `settings_pending`) |
| `set_gain` | `gain` 0..100 | ok |
| `set_frame_rate` | `fps` | ok |
| `set_live` | `on` | ok |
| `set_image_binning` | `binning` | ok |
| `snapshot` | | `acq_id` (wait for status `acq_id` == it and `acquiring` false) |
| `abort` | | ok (safety verb: a viewer may send it) |
| `get_frame` | `which` latest/sample, `format` raw/png, `scale` | 8-bit frame: `image` {dtype, shape, b64} or `png_b64` |
| `get_image` | `which`, `binning?`, `binary?` | the scan image, uint16, as {dtype, shape, b64} or a binary part |
| `image_coords` | | `x`, `y` (sensor pixel centres) |
| `save_frame` | `folder`, `name`, `which` | `path` |

A scan routine can call **Save picture** with `{data_dir}` / `{data_stem}_{moment}_ueye`,
so the picture lands next to the measurement.
