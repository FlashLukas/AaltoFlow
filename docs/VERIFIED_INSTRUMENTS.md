# Verified instruments

Which modules have run against the **real instrument**, what was checked, where the
tests are, and what the hardware taught us (the caveats). The modules not listed here run in simulation until their first
hardware pass; their unverified hardware calls are marked `# VERIFY` in the one
backend file that talks to the vendor library.

*In use* means more than a pass: a setup measures with the module every day, in
long unattended scans (see [the MO spectrometer](#mo-spectrometer----in-daily-use-since-2026-12)).

*Verified* here means: the module's own service ran with `--real` on the lab PC,
talked to the device, and the result was checked by a person against the
instrument (a front panel, the vendor's own software, or a physical effect).
Tests in the repository are **offline** -- they replay what was learnt on the
hardware against fakes of the vendor library, so a regression is caught without
the instrument.

Keep this page up to date after every hardware pass: add the date, what was
checked, the commit(s) and the caveats. No serial numbers, PC or user names here
(those go into the private notes).

## Summary

| Module | Instrument | Status | Last hardware pass |
|---|---|---|---|
| [`pm16`](../modules/detector/pm16-control) | Thorlabs PM16-121 USB power meter | **verified**, incl. a scan-core scan | 2026-09-15 |
| [`kim`](../modules/motion/kim-control) | Thorlabs KIM101 + 3x PIA25 inertia stage | **verified** (moves, datum, camera calibration, rasters) | 2026-09-25 |
| [`camera`](../modules/imaging/camera-control) | IDS U3-38xCP (IDS peak) + KIM stage | **partly verified** (camera, features, spot, stabiliser, laser placement, save, spot-size metrics, one-way autofocus with D4sigma / D86 / Gauss, AF exposure, auto exposure, re-drawn template keeps the scan array, pattern autosave + restore) | 2026-10-11 |
| [`signalhound`](../modules/detector/signalhound-control) | Signal Hound SA44B + USB-TG44A | **verified** (spectrum mode, TG CW + TG sweep via shsg / shsna) | 2026-09-28 |
| [`shsg`](../modules/source/shsg-control) | the USB-TG44A as a CW source (client of signalhound) | **verified** (CW level/frequency, RF off = park, restore after a TG sweep) | 2026-09-28 |
| [`shsna`](../modules/detector/shsna-control) | scalar network analyser on the TG sweep (client of signalhound) | **verified** (reference + transmission, grid) | 2026-09-28 |
| [`dssg`](../modules/source/dssg-control) | DS Instruments SG12000L (fw V7.84) | **verified** (vernier measured, fine power, per-unit power calibration) | 2026-10-07 |
| [`afg`](../modules/source/afg-control) | Tektronix AFG1062 | **verified** (levels, phase, follow, clamps, keep-outputs restart, sweeps) | 2026-10-10 |
| [`scope`](../modules/detector/scope-control) | RS PRO RSDS1102CML+ (Siglent SDS1000CML+) | **verified** (records, timebases incl. slow, averaging, XY, units) | 2026-10-07 |
| [`scope`](../modules/detector/scope-control) `--driver dwf` | Digilent Analog Discovery 2 (WaveForms 3.24.4) | **verified** (scope, W1/W2 generator incl. phase, sweeps, V+/V- supplies) | 2026-10-10 |
| [`vna`](../modules/detector/vna-control) `--driver librevna` | LibreVNA (LibreVNA-GUI 1.6.5) | **verified** (SCPI sequence, sweeps, reference + acquire through the service; a calibrated measurement of an attenuation line checked by a person) | 2026-10-26 |
| [`usb6001`](../modules/io/usb6001-control) | NI USB-6001 multifunction DAQ | **partly verified** (AI RSE + DIFF with linear and log10 scales -- the vacuum gauge matches its controller --, DO line + read-back, the ALR3203's polarity relay; AO not yet) | 2026-11-10 |
| [`alr3203`](../modules/source/alr3203-control) | ELC ALR3203 supply + polarity relay (usb6001 p0.0) | **verified** (protocol bytes, voltage and current mode into a coil, relay flips at zero current both ways, field sign follows the setpoint) | 2026-11-10 |
| [`vna`](../modules/detector/vna-control) `--driver s5085` | Copper Mountain S5085 (S2VNA 24.3.4) | **verified** (connect = look, the analyser's limits and state adopted, sweeps read, S11 and the switch to S21 equal point for point to S2VNA's own markers; S11 + S21 from ONE sweep, both equal to S2VNA's Tr1 / Tr2 markers; no transmission path on the rig yet) | 2026-11-10 |
| [`kim001`](../modules/motion/kim001-control) | Thorlabs KIM001 + PIA13 (objective focus) | **partly verified** (opens by serial, adopts without writing, step moves both ways and seen to move; client status fix and the 74 prefix not yet re-run) | 2026-11-10 |
| [`agilis`](../modules/motion/agilis-control) | Newport AG-UC2 + 2 x AG-LS25 | **partly verified** (start / adopt, step moves both axes with status polled during them, stop at rest -- after the rewrite to Newport's one-command-per-write rule; limit switch, step size, jog not yet) | 2026-11-10 |
| [`superk`](../modules/source/superk-control) | NKT SuperK EXTREME + SELECT (VIS/nIR + nIR/IR) | **verified, in use** (MO spectrometer since 2026-12; adopt without writing, emission + RF on/off, line wavelength / amplitude read back, crystal switch explicit and automatic in both directions with the settle, pinned crystal, shutdown and keep-outputs restart, a scan-core scan across the switch; not yet: an optical check of the wavelength) | 2026-12-08 |
| [`ls331`](../modules/environment/ls331-control) | Lake Shore 331S over GPIB | **verified, in use** (MO spectrometer: loop 1 setpoint as a scan axis 300 <-> 5 K with the settle a scan waits on, input A and heater output at every point, the 331's setpoint rounding; the hardware ramp not yet) | 2026-12-08 |
| [`ueye`](../modules/imaging/ueye-control) | IDS uEye UI124xSE-C (colour, USB 2) | **partly verified** (camera list, open + adopt, colour mode, pixel clock set, exposure / gain / frame rate set and read back, live view, numbered snapshots, save picture, no shear, RGB channel order) | 2026-12-02 |
| [`pem100`](../modules/source/pem100-control) | 2 x Hinds PEM-100 (RS-232) | **verified, in use** (MO spectrometer: wavelength and retardation set + read back, following the laser's wavelength, inhibit set as a scan condition -- it cannot be read back) | 2026-12-08 |
| [`sr830`](../modules/detector/sr830-control) | Stanford Research SR830 (GPIB), 2f of the PEM | **verified, in use** (MO spectrometer: X / Y / R / theta / AUX1 / overload at every point, time constant as a condition) | 2026-12-08 |
| [`signaloc`](../modules/detector/signaloc-control) | Hinds Signaloc 2100 (RS-232), 1f of the PEM | **verified, in use** (MO spectrometer: X / Y / R / theta / DC / overload at every point, dark readings, time constant as a condition) | 2026-12-08 |
| [`gm08`](../modules/detector/gm08-control) | Hirst GM08 gaussmeter (USB HID) | **verified, in use** (MO spectrometer: the field at every point, ranges 0..3 switched and read back; still `# VERIFY`: the over-range reading) | 2026-12-08 |
| [`kepco`](../modules/source/kepco-control) `--driver analog` | Kepco BOP 50-8D through its analog programming input (NI DAQ output) | **verified, in use** (MO spectrometer: the magnet's field axis +-50 V -> +-264 mT, ramped setpoints, output on / off; the GPIB path not yet) | 2026-12-08 |
| scan-core | -- | real scans with pm16, kim + pm16 raster, fly scans (kim / camera coordinates), XY mask, Scout pass, grid axis after the de-rig changes; the MO spectrometer's N-D maps (routines, dark records, up-and-down field segments, soaks) run by the scan server and watched from another PC | 2026-12-08 |
| all others | -- | simulation only | -- |

## pm16 -- Thorlabs PM16-121 power meter (first module on real hardware)

**Checked (2026-09-15):** brain start + adopt of the meter's stored settings,
live readings at ~17/s, `acquire` (5 fresh readings in 0.35 s, mean +- sd), the
real service in its own process, a client, a scan-core registry built from
`describe` alone, and a wavelength scan 500 / 520 / 540 / 600 nm with acquired
detectors (the reading follows the responsivity).

**Tests:** [`tests/test_tlpmx.py`](../modules/detector/pm16-control/tests/test_tlpmx.py)
(the ctypes layer against a fake DLL),
[`test_meter.py`](../modules/detector/pm16-control/tests/test_meter.py),
[`test_hwlock.py`](../modules/detector/pm16-control/tests/test_hwlock.py).

**Caveats found on the hardware:**
- Driven through `TLPMX_64.dll` (Thorlabs Optical Power Monitor) with ctypes;
  NI-VISA cannot see the PM16 when Thorlabs' own USB driver is installed.
- Averaging is fixed at 60 ms (set average count/time is refused); one reading is
  ~58 ms and always new. Ranges 0.174 mW / 17.4 mW / 1.74 W; a set snaps UP.
- The vendor's "is it available?" query lies inside a process that has a ZeroMQ
  context -- trying to open is the only honest test (gotcha #23).
- A hard kill during a USB read leaves the meter answering "I/O error" until it is
  unplugged -- always stop services with the `shutdown` verb (gotcha #25).
- The fly-scan stream ran on the meter on 2026-09-28 (every fly scan under
  scan-core below; ~17 readings/s, so 2 -- 8 samples per pixel at 1 -- 2 um/s).
- Not re-checked on the meter since: the hwlock claim (2026-09-27; the service
  on the new code started and read normally, but no second service was tried).

## kim -- Thorlabs KIM101 + 3x PIA25 piezo inertia stage

**Checked (2026-09-13 .. 09-25):** open + adopt (the controller's own voltage /
rate / acceleration are kept), moves on all three channels from the service and
the GUI, Datum, the camera-based step calibration (px/step per voltage and
direction, full procedure on the rig), camera-driven image moves, and long
reflectivity rasters with pm16 (21 x 25 points).

**Tests:** [`tests/test_kinesis_backend.py`](../modules/motion/kim-control/tests/test_kinesis_backend.py)
(the serial-link lock found on the hardware),
[`test_pxcal.py`](../modules/motion/kim-control/tests/test_pxcal.py) (the calibration
against a fake camera with a rotated, asymmetric, voltage-dependent stage),
[`test_adopt_on_start.py`](../modules/motion/kim-control/tests/test_adopt_on_start.py),
[`test_um_calibration.py`](../modules/motion/kim-control/tests/test_um_calibration.py),
[`test_echo_and_hw_error.py`](../modules/motion/kim-control/tests/test_echo_and_hw_error.py).

**Caveats found on the hardware:**
- One USB link, many threads: status polling and commands in parallel
  desynchronised the replies ("unexpected channel in the reply") until every
  device call went through one lock. Close the Kinesis app first -- one program
  per controller.
- The KIM101 drives only enabled channels, in pairs (1,2) / (3,4): a Z move stops
  a running X/Y move and vice versa.
- Step size is far from the datasheet's 20 nm, different per DIRECTION (up to
  37 %), depends on the drive voltage and saturates above ~105 V; 95 V was the
  most symmetric point. Use the camera calibration, and recalibrate after a cable,
  voltage or objective change.
- Open loop: the step COUNTER drifted ~26 um from the true position over a
  525-point raster. Absolute kim coordinates are not reproducible across a long
  scan; approach from one direction, or let the camera close the loop.
- Not yet checked on the rig: the target-echo settle of 2026-09-28 (the KIM101 must
  report "moving" on the first query after a move -- `# VERIFY` in the backend).
- The fly-scan stream (position readback) ran on 2026-09-28: flown rows of
  +-5 um at 2 um/s and 20 um at 1 um/s, speed restored after every row (see
  scan-core below).

## camera -- IDS U3-38xCP camera, vision brain, KIM stage as XY/Z

**Checked (2026-09-13 .. 09-25):** the IDS peak driver (open, 237 camera features
in the live panel, 1936 x 1096 Mono8 at 20 fps), Set Z through kim, the spot
calibration at 63x, template tracking, the "stage not answering" handling with
kim switched off, and `save_picture` / `save_scan_pattern` from a real scan's
before/after routines.

**Checked (2026-10-11, 135ea20): pattern autosave + restore.** A live pattern
(158 x 181 px template, 20 x 20 array) loaded into the real service was written
to `autosave/pattern_live.png` within 4 s. After a clean restart of the service,
the pattern came back loaded, with the same selected point and objective, and
tracking and stabiliser OFF (the user switches them on). The KIM stage did not
move. Why it matters: a restart used to lose a template that had not been saved
by hand.

**Simulation only (2026-10-10): images as a scan detector** (`camera.image`,
recording region / binning, binary reply parts, auto exposure / gain held off
during a scan) -- never run on the IDS camera. To check on the rig: the number
of queued frames after a request (`record_discard_frames`), whether the
camera has ExposureAuto / GainAuto features, the frame rate of a scan with
full frames, and a full-frame map above 1 GB written as it goes.
Tests: [`test_image_recording.py`](../modules/imaging/camera-control/tests/test_image_recording.py),
scan-core `test_image_*.py`.

**Tests:** [`tests/test_gui_smoke.py`](../modules/imaging/camera-control/tests/test_gui_smoke.py)
(replays the real camera's feature list,
[`tests/data/`](../modules/imaging/camera-control/tests/data)),
[`test_spot_detection.py`](../modules/imaging/camera-control/tests/test_spot_detection.py)
(a lab-like frame), [`test_remote_kim.py`](../modules/imaging/camera-control/tests/test_remote_kim.py),
[`test_adopt_on_start.py`](../modules/imaging/camera-control/tests/test_adopt_on_start.py),
[`test_hwlock.py`](../modules/imaging/camera-control/tests/test_hwlock.py).

**Simulation only (not yet on the rig):** autofocus at a fixed AF position,
then back (`autofocus_at_position`, 2026-10-10) -- the round trip, index and um
positions, a failing autofocus that still returns, Kill AF, per-run settings,
backup patterns on the way; tests in
[`test_af_at_position.py`](../modules/imaging/camera-control/tests/test_af_at_position.py).
On the rig it needs what the stabiliser and the laser placement need (kim's
px/step table at the objective in use).

**Caveats found on the hardware:**
- Close IDS peak Cockpit before starting the service (it holds the camera).
- The camera's power-on default (15 ms exposure) saturates every pixel on this
  microscope; ~1 ms is right. The module adopts whatever is set -- store a good
  set as the camera's default in IDS peak Cockpit.
- 45 integer features exceed the 32-bit range -- the GUI once crashed building
  them (fixed; the real list is a test fixture).
- The first spot calibration locked onto a saturated illumination corner (fixed:
  size limits and edge rejection for spot candidates).
- The stage axes are rotated 90 degrees against the image on the rig; the kim
  px/step calibration absorbs it. kim's table must match the objective in use,
  otherwise kim refuses image moves.
- Checked on the rig at 63x (2026-09-25 .. 09-28): the array stabiliser (array
  points brought under the laser from the suite's Control tab, and a 3 x 22 scan
  over the array with pm16), and laser placement (`set_laser_target`: 2 um in
  1.16 s, 0.06 um off; row placement in the camera-coordinate fly scans, 0.01 --
  0.15 um from the target, short on the side it comes from).
- Spot size without a fixed threshold (c6f60be), 2026-09-28 at 63x on plain film,
  exposure lowered to 65 us so the spot does not saturate (peak ~200 of 255;
  at the lab's 1.4 ms, 748 pixels were at 255). Z sweeps through focus, 3 repeats:
  - D4sigma is continuous and monotonic on both sides of focus (29.5 px at
    focus, ~120 px 3 focal depths out), with no step where the dark centre of the
    coherent spot appears (~3 um below and ~3.4 um above focus). The fixed
    threshold (at half the peak) loses the spot 0.4 um above focus.
  - sigma^2 is near a parabola close to focus (R^2 0.98 -- 0.997 up to 3x its
    minimum) but not over the whole range (R^2 0.97 -- 0.99): the far wings read
    up to 50 % LOW -- the 8-bit flattening (far out the peak is 11 -- 16 grey
    levels). The spot is astigmatic: the x and y minima are ~0.7 um apart.
  - On the same recorded frames: detect_px 1/2/3 and smooth_px 0/2 change sigma^2
    by < 2 %; clip_mode pixel reads ~15 % lower with the same fit quality.
    Relative area at 0.135 is monotonic but scatters up to 18 % between repeats;
    at 0.5 it is flat near focus, not monotonic, and its minimum is ~1 um off.
- Autofocus on the real (open-loop, hysteretic) KIM Z, 5 runs per start
  (2 focal depths below / above / far below; focal depth ~1.2 um), judged by
  D4sigma at the park against its minimum (the Z counter is not a ruler here):
  - one_way + spot_d4sigma (park_tolerance 0.04): 14 of 15 parked at 29.7 --
    30.5 px (~0.2 focal depths), parked D4sigma scatter < 1 %.
  - one_way + spot_relative (0.10): 15 of 15 parked, all at 32.6 -- 34.7 px
    (~0.5 focal depths): the tolerance is loose for a metric that is flat near
    focus.
  - one_way + spot_area on an UNSATURATED spot: 0 of 15 -- 14 parked
    consistently at ~46 px (1.2 focal depths). The metric is minimised, which
    assumes a saturated spot; unsaturated, the thresholded area is LARGEST at
    focus, so the routine goes to where the spot fades. Not tested at the lab's
    saturating exposure.
  - sweep routine: parks 0.2 -- 1.0 focal depths off, worse run by run: the
    final down/up approach to the park does not land where the sweep was.
  - A run that never gets back within park_tolerance parks by the step
    counter -- up to 3.7 focal depths off on this Z -- and still reports `OK`
    (the warning goes out as an event only). Seen 5 times in ~90 one_way runs.
  - During the test the Z counter at focus climbed from -1.5 to +344 um: kim's
    Z steps UP are now much smaller than steps DOWN (one step size in the
    config). Only a routine that parks by the image works on this axis.
- 2026-09-29, after 429497c / 6da4e31 (Z kept within +-20 um of a hand-set
  focus by kim's Z leash, 650 steps, re-zeroed at every image-confirmed focus):
  - The "+344 um" Z drift of the day before was COUNTER micrometres (steps x the
    default 20 nm): +17 300 steps net over ~110 runs whose parks were all at the
    same focus by the image -- the up/down step imbalance, not a physical move.
  - 429497c: a park that never gets within tolerance now FAILS ("park failed")
    and returns Z to the start -- seen on the rig. It failed there because the
    target was a single 8-bit noise dip (51.2 against neighbours of ~56 px^2).
  - 6da4e31: one_way + spot_d4sigma parks against the FITTED fine-walk minimum
    with a noise-aware tolerance (2 x the measured 3 -- 10 %/level, capped at
    10 %): 5/5 OK in 14 -- 16 s from 2 focal depths below, D4sigma at park
    29.2 -- 30.2 px (minimum ~29.6); spot_encircled and spot_gauss 1/1 each
    (Gauss parks slightly lower, D4sigma 32.3 px).
  - autofocus.exposure_us: 2480 -> 65 us during the run and restored after it,
    also after a kill. "Auto exposure (once)" = the camera's ExposureAuto=Once
    (2454 -> 2480 us), which returns to Off by itself.
  - Six sizes through Z (65 us, unsaturated, +-5 um): optima within 1 um of
    each other (Gauss sigma^2 and relative area at 0, peak +0.25, D86 +0.5,
    D4sigma +0.75 -- 1.0 with a broad flat minimum). Gauss fit R^2 0.98 -- 0.99
    near focus, 0.63 -- 0.76 at +-5 um, where its sigma^2 blows up.
  - Calibrate spot "unsaturated" (at the AF exposure): 0.12 -- 0.16 px jitter,
    0.7 px from the old calibration. "saturated" at the working exposure
    ACCEPTED a result 92 px off with 277 px jitter: the fixed threshold also
    takes the saturated illuminated block in this field of view.
  - Locating the spot: "peak" is right at 65 us (1.4 px; finds a 50 px-off
    calibration); "blob" finds nothing at 65 us and is 53 px off at the working
    exposure (a false "moved" warning). At the working exposure the "why" text
    pointed at the illuminated block, not at the laser.
  - PixelFormat Mono8: the spot metrics run on 8-bit frames (the info line
    says so); Mono10/12 not yet tried.
  - Re-checked after 9da7a07 (every spot search stays inside the search region
    around the calibrated laser): locate = blob at 65 us finds the spot (0.6 px);
    at the saturated working exposure blob and peak no longer land on the
    illuminated block -- they report nothing ("1 larger than max area,
    1 elongated") instead of a wrong position; the why-text at 65 us names the
    laser 50 px from a hand-shifted calibration. Calibrate as "saturated" at the
    working exposure: (973.39, 464.84) +- 0.94 px, 0.3 px from the unsaturated
    calibration; with the calibration moved far away it refuses. An
    "unsaturated / at the AF exposure" calibration with autofocus.exposure_us = 0
    (not set in camera.ini) refuses correctly ("jumps by 99 px between frames").
    Two one_way + D4sigma runs: OK, 30.3 / 29.7 px; the AF itself no longer
    repeats the SATURATED info line.
  - After 70265b7 (the saturated laser at the working exposure, built on real
    frames saved in the private lab repo; its 21 real-frame tests ran on the lab
    PC): with max_area_px = 0 (automatic, a quarter of the search region) blob
    and peak land on the laser at 2480 us, 0.7 px from the calibration, and the
    live size has a value. camera.ini's max_area_px = 2000 still rejects it (the
    laser + rings is 3.4 -- 7.8 k px^2 at +-2 um), with a message saying so. No
    offset warning over four 65 <-> 2480 us switches; calibrating "at the AF
    exposure" with autofocus.exposure_us = 0 warns and calibrates at the
    working exposure (+- 0.34 px); why-texts appear once.
  - After 54c76de (GUI): with camera.ini's max_area_px 2000 and the spot 2 um
    out of focus, status gives the reason ("the blob at the calibrated position
    is 3047 px, larger than max area 2000 px -- set max area to 0 ..."). One
    one_way + D4sigma run with zoom_on_af: the view zoomed to the spot region
    with its label and a "Whole frame" button during the run, and went back to
    the whole frame after it ("Zoom to spot region" button); parked at D4sigma
    29.3 px. Not checked here (needs the mouse): wheel scrolling of the
    four-column AutoFocus tab, double-click during a run, the zoom button.
  - Z step calibration by the camera (1b4e63b; ratio from the WIDTH of the
    sigma^2 curve at 1.3 / 1.5 / 1.8 / 2 x its minimum, up walk vs down walk),
    twice at 63x with the walk capped at 8 um: up/down step ratio 0.743 +-
    0.003 (levels 0.742 / 0.755 / 0.744 / 0.741) and 0.804 +- 0.002 (0.800 /
    0.805 / 0.803 / 0.810) -- 8 % apart; the parabola-fit ratio repeats
    better (0.784 / 0.787; R^2 0.94 -- 0.96, below the old 0.97 gate). kim then
    moves Z by ~17.9 nm per step up, ~22.3 nm down. After it, the sweep routine
    (D4sigma) parks at focus -- 30.2 px, against 0.2 -- 1 focal depths off the
    day before -- and one_way at 30.1 px. The live spot size keeps updating
    during the walk; the zoomed view shows the spot (stretched display) during
    an autofocus.
  - After d108b96 + b7885c6: a third calibration (ratio 0.691 +- 0.015, level
    spread 8.8 %; the three runs 0.743 / 0.804 / 0.691) ends "saved by kim to
    ...kim.ini" and parks Z in focus by the image (D4sigma 30.2 px). After a kim
    restart the Z step sizes come from kim.ini (up 0.01663, down 0.02405 um/step)
    and the controller's drive settings are untouched (85 V, 1500 steps/s,
    20000 steps/s^2, counter kept). During an autofocus at the AF exposure the
    view label reads "threshold check paused (autofocus exposure)".
  - 2026-10-08, after fd044a0: drawing a SECOND, different template keeps the
    scan array where it was on the image (array centre (1188, 636) px, the new
    template at (1585, 221), the spot at (972, 465); before the fix the array
    jumped onto the spot / the template). Test:
    [`test_redraw_template.py`](../modules/imaging/camera-control/tests/test_redraw_template.py).
    Found on the way: after a camera-service restart the open GUI's "Allow
    tracking" box still showed ticked while the new service had tracking off
    (the box is never read back from the status) -- untick + tick again. Fixed
    in f50172f: with tracking + stabiliser on, the service was restarted under the
    open GUI, and a few seconds after it came back "Allow tracking", "Stabilise"
    and "Continuous focus" were all unticked, matching the new service. Test:
    `test_gui_smoke.py::test_on_off_boxes_follow_the_service`.
- Not yet checked on the rig: the lost-pattern fault of 2026-09-28, 12-bit spot
  frames.

## signalhound -- Signal Hound SA44B + USB-TG44A

**Checked (2026-09-28)**, the TG only through a 20 dB attenuator at -30 / -20 dBm:
- Identification: SA44B, `sa_api` 3.2.4 from Spike.
- Spectrum mode through the backend and the real service: the frequency grid read
  back for RBW 10 Hz .. 250 kHz, fresh sweeps, detector arrays, `acquire` over the
  wire (a 1 GHz tone read at -50.2 dBm).
- Clean `shutdown` and restart, and `check_modules --live`.
- The tracking generator measured through the raw API: CW level and frequency,
  CW during spectrum sweeps, TG sweeps, switching times.

**Commits:** [cfc8d6e](https://github.com/FlashLukas/AaltoFlow/commit/cfc8d6e),
[b8653a2](https://github.com/FlashLukas/AaltoFlow/commit/b8653a2),
[a66c185](https://github.com/FlashLukas/AaltoFlow/commit/a66c185).
**Tests:** [`tests/test_sa_api.py`](../modules/detector/signalhound-control/tests/test_sa_api.py)
(against [`fake_sa_api.py`](../modules/detector/signalhound-control/tests/fake_sa_api.py)).

**Caveats found on the hardware:**
- `sa_api.dll` ships with Spike and is found in Spike's folder; opening takes 3.7 s.
  "Device not found (-8)" usually means another service or Spike holds the
  analyser.
- The API never reports a compression warning on this unit; overload is judged
  from the trace against the reference level.
- A 150 kHz RBW is accepted silently and gives the 100 kHz grid.
- Sweep time is ~0.05 s + span / 135 MHz/s + 10 us per output bin (the bins
  carry the cost of a narrow RBW); within ~2x of every measured sweep, e.g. 50 MHz
  -- 4.35 GHz in 32 s, RBW 10 Hz over 100 kHz in 0.68 s. The first estimate was off
  by up to 1000x.
- (2026-10-06, an SA124B) 0.9 -- 12 GHz at RBW 6 MHz, 11101 points, took 4.65 s
  (~2.4 GHz/s, 18x the SA44B); the estimate, still on SA44B constants, said 82 s.
  Now each model has its own a-priori constants (the SA124B's from this one
  point) and the estimate LEARNS: after one sweep at a setting it reports what that
  sweep took. The data were never affected -- a sweep ends when the API returns it.
- **The TG44A has no "off".** It keeps emitting its last frequency and level after
  an abort, a close and even the program exiting; only a new setting or unplugging
  changes it. The suite's plan is to "switch it off" by PARKING it at 10 kHz,
  -30 dBm -- designed, not yet tried on the hardware.
- Reading back the TG's frequency/level only echoes what the same program set --
  its state at start is unknown.
- A CW from the TG coexists with spectrum sweeps (level honoured: -30 dBm read
  -50.04 dBm after the 20.0 dB pad).
- In a TG sweep the level setting is IGNORED and the trace is transmission in dB
  relative to the TG output, not dBm (-19.4 dB flat, 900 -- 1100 MHz, through the
  20 dB pad); at most 1001 points (more are cut to 1001 silently), ~0.2 s + 1.3 ms
  per point.
- A second service on the same analyser (serial 0 = "first found") cannot even open
  it: it stops with "Device not found (-8)" (now with the hint above) before the
  hardware lock is reached. With a serial configured, the lock answers first.
- **The three-module chain on the hardware (2026-09-28)** -- signalhound `--real`,
  shsg `--real`, shsna `--real`, each its own process, TG -> 20 dB -> SA:
  - shsg CW seen by the SA: 900 MHz at -30 / -20 / -10 dBm read -50.09 / -40.07 /
    -30.15 dBm (the -10 dBm top end works), 2.5 GHz -30 read -51.23; frequency
    within a 1 kHz-RBW bin; each setting ~0.02 s.
  - RF off = park: the 2.5 GHz tone disappears, a -49.5 dBm tone appears at
    10.04 kHz (i.e. -30 dBm), shsg reports `parked`. Harmless on the pad + SA.
  - shsna 800 -- 1200 MHz, 201 points: `tg_grid`'s PREDICTED grid (800 MHz,
    2 MHz bins, 201 points) equals the real TG sweep's grid. Reference 1.43 s,
    measurement 1.22 s; transmission after the thru reference: mean +0.017 dB,
    peak +0.087 dB. The raw TG-sweep trace read ~-22 dB through the pad, the
    same at 1 kHz and 100 kHz RBW; the -19.4 dB of the earlier raw-API test came
    from something else in that configuration, not from the RBW.
  - shsg's CW comes back after the exclusive TG sweep (900 MHz -50.07 dBm).
  - A CW change sent while the SA is inside a long sweep (7.5 s, 1 kHz RBW,
    1 GHz) first failed at the client after 1.5 s although it was applied later;
    fixed in 0bce28a and re-checked the same day: `ok` in 0.21 s, shsg keeps the
    old frequency until the sweep ends, then shows the new one, and the SA sees the
    tone there (950 MHz, -50.17 dBm).
  - shsna windowed acquisition (4faa7b6) over the thru: `window_fallback` stays
    empty and the sub-band's bins land on the full grid (a window of bins 95 --
    105 of 201 measures exactly those 11), transmission ~0 dB inside.
    Time per acquisition, back to back, at the client (owner total in brackets):

    | code | 11 bins (window) | 201 bins (full) |
    |---|---|---|
    | 4faa7b6 | 1.26 -- 1.36 s | 1.77 s |
    | d40ba9d | 1.03 -- 1.14 s (0.85 -- 0.95) | 1.48 -- 1.57 s (1.35 -- 1.38) |
    | eb165ba | **0.61 -- 0.63 s** (0.59 -- 0.60) | **1.08 -- 1.11 s** (1.07) |

    With eb165ba the owner's breakdown is queued 0.00, configure 0.02, sweep
    0.49 -- 0.50 s (11 bins) / 0.98 s (201 bins), restore 0.07 s, and the client adds
    only 0.02 -- 0.04 s: what remains is the SA44B's TG sweep itself (~0.45 s fixed
    + ~2.6 ms per bin). The SG's CW survives every TG sweep and the later spectrum
    reconfigure (-50.06 dBm at 900 MHz before and after).
  - A thru reference taken at another RBW is refused with a clear message
    (7652982, re-checked).
  - Clean `shutdown` of all three.
- Not yet checked: `saStoreTgThru` (VERIFY 6), a real DUT in the SNA path, and
  two SAs on one PC.

## dssg -- DS Instruments SG12000L microwave generator (2026-10-07)

Checked against a Signal Hound SA124B through a 30 dB pad.

- **Vernier** (`VERNIER n`): the unit takes -800..+100 counts and clamps
  outside that SILENTLY (no error); + = more power; `POWER` / `FREQ` changes
  keep it; `POWER?` excludes it. ~0.045 dB/count near 0 at 1-4 GHz, but
  frequency- and power-dependent (a resonance near 6 GHz) and non-linear far
  out. The module's limits are the measured range.
- **The attenuator's 0.5 dB steps are not accurate above ~4 GHz**: up to
  0.8 dB off at 4-7 GHz and 1.2-1.7 dB at 8-12 GHz (relative to the unit's own
  -10 dBm). Fine power (the vernier fills the steps) plus the per-unit power
  calibration (`scripts/calibrate_power.py`, 22 frequencies x every step,
  2 passes, ~30 min) fixes it: verified within +-0.07 dB at 1, 4, 6, 10 GHz and
  2 GHz / -20 dBm. The steps repeat only to ~0.1-0.2 dB between runs, so
  ~0.2-0.3 dB is the honest promise.
- An off-step `POWER` value is ignored by the firmware (fine power never sends one).
- Caveats: the calibration is per unit (a gitignored JSON on the lab PC); at
  12 GHz the low-power rows are near the analyser's noise floor (spread 0.57 dB).

## afg -- Tektronix AFG1062 (2026-10-07)

Checked on the scope (AFG CH1/CH2 -> scope CH1/CH2, high-Z).

- Levels 10 mVpp..20 Vpp within the scope's ~2-3 %; offsets to the 10 V peak
  limit; clamps with clear warnings; amplitude + offset fitted as a pair
  (order-independent).
- **Phase**: the unit keeps WHOLE degrees and truncates; bare numbers are
  radians; negative phases are refused (error -201 "Invalid while in local").
  The module sends `<deg>DEG` normalised to 0..360 and compares modulo 360.
- Frequency / phase follow (CH2 from CH1) including front-panel changes;
  follow settings kept in afg.ini across restarts; ~0.6 s per change.
- Not available remotely on this firmware: ramp symmetry, noise, DC level
  (refused with the reason).
- `shutdown{keep_outputs}` leaves the outputs as they are (restart).

## scope -- RS PRO RSDS1102CML+ / Siglent SDS1000CML+ (2026-10-07)

- Records over USB (binary block, no terminator), trigger delay sign, both
  channels, physical units saved in scope.ini, XY view.
- **Slow timebases**: in NORMAL trigger mode records keep coming (one per
  record length); in AUTO at >= 50 ms/div the scope rolls -> acquire refused
  with the reason. The read timeout follows the record length (a too-short one
  wedged the USB once: power cycle needed).
- `INR?` blocks ~0.5 s while running, so new records are found by comparing
  the data (with one `INR?` as a fallback for identical records): 16 averages
  at 1 ms/div in ~4.5 s.
- Numbers (pk2pk, frequency, phase CH2-CH1) come from the FULL record; the
  stored trace is reduced without inventing a signal (an alias warning when it
  has < 4 points per period).
- Only some time/div values exist on this model (20 ms -> 10 ms); the module
  warns when the scope changed a value.

## scope `--driver dwf` -- Digilent Analog Discovery 2 (2026-10-08 .. 10)

Loopback on the device itself: W1 -> its scope input 1, W2 -> input 2.
Commits 4566d00 .. 27facf8.

- `scripts/ad_selftest.py` passes: W1 0.4995 / 1.0007 / 2.0417 Vpp at
  100 Hz / 1 kHz / 10 kHz; W2 at +90 deg reads +90.003 deg.
- **Generator**: the device's default auto-configure STOPS a running output
  on every parameter change, and Configure(ch, 3) "succeeds" without
  restarting it -- the module opens it in DYNAMIC auto-configure and checks
  the status after each change. Phases between W1 and W2 need a common start
  (W2 slaved to W1): done after a phase set, a frequency set, or an output
  switched on while the other runs; the follow path gives 89.99 deg.
- **Scope**: trigger hysteresis needed (input noise ~5 mV rms fired on the
  wrong edge); the time axis is centred on the trigger, a positive delay
  moves the window later; T1 waits in NORMAL; the W1 trigger source works.
- **Supplies**: the settable range is the node's SET range (V+ 0.5 .. 5 V,
  V- -5 .. -0.5 V; the dead band below 0.5 V is refused); no voltage or
  current readback on the AD2 (status shows the value set). Once ENABLED the
  runtime reports V- about 0.20 V more negative than set (-2 -> -2.2014,
  -1 -> -1.2035, -5 -> -5.1951; V+ reads back exactly) -- whether that is
  what is really driven is still to be measured with a DMM.
- **Sweeps** (fly scans): W1 frequency 1 -> 2 kHz keeps the output on and
  measured follows commanded; a W2 phase sweep moves phase_21 1:1.
- Opening the device resets it: a `keep_outputs` restart cannot keep the
  outputs or supplies (the service warns).
- One settings file per driver: `scope.ini` (Siglent) / `scope-dwf.ini`
  (AD2); the AD2 runs on its own ports (5635/5636) next to the Siglent.

## afg sweeps (2026-10-10)

CH1 frequency 30 -> 40 Hz at 2 Hz/s with CH2 following: equal at every
sample, tracked by the Siglent; amplitude 0.5 -> 2 Vpp ended at 2.027 Vpp on
the scope; ramp_stop mid-sweep leaves both outputs on at the same frequency.

## vna `--driver librevna` -- LibreVNA through LibreVNA-GUI (2026-10-26)

Ran on the development PC with the LibreVNA on USB and LibreVNA-GUI 1.6.5's SCPI
server on port 19542 (`backends/librevna.py`).

**Checked:** connect = look (`*IDN?`, `DEV:CONN?`, the sweep, `DEV:INF:LIM:*`,
`VNA:CAL:ACTIVE?`; nothing written); the first sweep's take-over (`DEV:MODE VNA`,
`VNA:SWEEP FREQUENCY`, `VNA:ACQ:AVG 1`, `VNA:TRAC:NEW AALTOFLOW_S`,
`VNA:TRAC:PARAM AALTOFLOW_S S21`); settings + read-back; `VNA:ACQ:SINGLE TRUE`
starts one sweep and `VNA:ACQ:FIN?` reads FALSE straight after it (no stale
"done"); `VNA:TRAC:DATA?` parsed and every point's frequency matched the grid;
a bogus command sets the command-error bit (32) of `*ESR?`. Through the real
service in its own process: a reference, then an acquisition of 2 averaged
401-point sweeps (1-6 GHz, 10 kHz IFBW, ~1 s each), `u` computed, the active
calibration filed with the sample.

**Learnt from the hardware:**
- The unit reports power -40 .. 0 dBm and IFBW 6 Hz - 50 kHz (the guessed
  envelope was -42 .. -10 dBm); the envelope now uses those numbers.
- LibreVNA-GUI was in **spectrum-analyser mode**; the first sweep switches it to
  VNA, so `close()` now switches it back to the mode it found.
- The rule-of-thumb sweep time is 5-10x short (201 points at 10 kHz: 0.024 s
  predicted, 0.12-0.32 s real), so the backend learns each sweep's length (the
  fly-scan stream stamps its points with it).

**Checked by a person (same day):** after a calibration, an attenuation line
was measured and the result looked right ("all was working well").

**Not yet checked:** a point-by-point comparison with LibreVNA-GUI's marker;
S11 / S12 / S22 on their own; the fly-scan stream's timing.

## usb6001 -- NI USB-6001 multifunction DAQ (2026-11-09)

**Checked** on a vacuum-chamber setup with the layout of
`examples/vacuum_magnet.ini` (service `--real`, nidaqmx 1.6.0, NI-DAQmx 23.0):

- Hall probe on ai2 (linear scale) read 0.49-0.52 mT while the old LabVIEW
  program showed 0.5 mT.
- Two photodiodes, one DIFF (ai1) and one RSE (ai3), read as expected.
- The vacuum gauge on ai0 (log10 scale, `p = 10^(U - 5)` mbar) read 3.282 V ->
  0.0191 mbar. Not yet compared with the gauge controller's own display.
- A DO line (p0.0, a relay) switched both ways (heard), and the status read-back
  followed. The status loop ran at ~137 ms per read with no hardware error, and
  the service shut down cleanly.

**Learnt:** the USB-6001 refuses NRSE ("Possible Values: DAQmx_Val_Diff,
DAQmx_Val_RSE"), so the module no longer offers it. A finite read of several
channels returns one list per channel, re-timing a stopped finite task works,
and reading back a DO line gives the level it drives.

**Not yet checked:** AO, several DO tasks on one port, DI, the power-up state of
the lines, the GUI's "Read inputs now".

**2026-11-10, vacuum gauge against its controller:** the controller's display
read 1.7e-2 mbar; ai0 averaged 3.2280 V over 5 reads, which the log law
p = 10^(U - 5) mbar turns into 0.0169 mbar (the display corresponds to 3.230 V).
The examples/vacuum_magnet.ini scale law is confirmed.

## alr3203 -- ELC ALR3203 supply with a polarity relay (2026-11-10)

On the vacuum-chamber setup: the supply on its USB serial port, the magnet's
polarity relay on the NI USB-6001's line p0.0 through usb6001-control.

**Protocol, byte for byte** (9600 7E1, replies end in CR, 3-20 ms each):
`IDN RD` -> "0 OK ALR3203 VERSION 1.2 " (a blank before the CR); `MODE RD` /
`OUT RD` -> "0 OK 0" with the output off; `VOLT RD` -> "0 OK 10000" (mV);
`OVP RD` 32200, `OCP RD` 6100; `SERIAL RD` -> "0 ERR" on this firmware (the
module now returns an empty serial instead of failing).

**Magnet unplugged, voltage mode:** +1 V read 0.994 V, +3 V 2.992 V; -1 V
flipped the relay at 0.0 mA and read -0.994 V; back to +1 V flipped it again;
output off ramped to zero first. **Magnet connected, current mode (5 V
compliance), Hall probe on the USB-6001:** 0 A +0.50 mT; +0.2 A (0.199 A,
0.37 V, 1.86 ohm) +2.90 mT; -0.2 A (relay inverted at 0.0 mA) -2.39 mT; back to
0 A -0.04 mT. The field follows the setpoint's sign, so `inverted_level = high`
is right; about 13 mT/A.

**A current sweep THROUGH ZERO** (214b63d, same day, magnet connected, current
mode): `ramp_current(+0.2, 0.1)` from -0.2 A walked to zero, waited 0.67 s for
the current to stop, flipped the relay ONCE at 3.0 mA and walked on to +0.2 A
-- one sweep number and "sweeping" all the way, about 4.1 s for 0.4 A at
0.1 A/s. The Hall probe went -2.9 -> +2.3 mT smoothly; the stream recorded the
measured current -0.199 .. +0.199 A. The way back (-0.2 A) was the mirror image
(flip at 3.0 mA). The measured current lags the setpoint by 20-35 mA at
0.1 A/s (the coil's L/R); a fly scan bins by the measured value.

**Learnt:** `[limits] current_max_A` alone caps only the positive side (min and
max are two settings); the service now warns at start when the envelope is not
the same on both signs. A live voltage -> current switch sets the voltage to
the limit the module holds -- set the voltage limit first, then switch.

**377c0e1:** a sweep through zero announced "waiting for the current to stop"
twice for one flip -- the worker cleared the sweep's flip timer. Fixed; on the
rig the next sweep said it once, one click, flip at 3.0 mA.

## vna --driver s5085 -- Copper Mountain S5085 through S2VNA (2026-11-10)

S2VNA 24.3.4 on the Blue Box PC with its socket server on (port 5025); the
analyser on USB with Copper Mountain's WinUSB driver. `run_service.py --real
--driver s5085`: `*IDN?` "CMT, S5085, <serial>, 24.3.4/1" (no model warning);
the module's envelope = the data sheet (9 kHz - 8.5 GHz, 1 Hz - 100 kHz,
-55 .. +5 dBm, up to 200 001 points). Connecting only LOOKED: it adopted
S2VNA's sweep (9 kHz - 3 GHz, 2048 points, 1 kHz, +5 dBm, S11, internal
trigger, averaging and correction on). One `acquire`: 2.6 s (2.53 s measured
sweep), 2048 complex points, no error. **Against S2VNA's own markers** (same
settings, markers on the log-mag trace): 1.000983 GHz -3.4382 dB and
2.000492 GHz -5.1039 dB; the service read -3.438 dB and -5.104 dB at exactly
those points (a marker sits on a sweep point, so this is an identity, not an
interpolation). **S21:** `set_sparam("S21")` redefined S2VNA's trace by
itself; markers -108.95 / -106.10 dB, the service -108.954 / -106.097 dB at
the same points -- the noise floor, as nothing joins port 1 to port 2 on that
rig, so this verifies the switch and the readout, not a transmission
measurement. **Not yet:** a real S21 path, the stream timing. (status `instrument` is
what was found at CONNECT, by design -- the take-over to BUS trigger happens
at the first acquire, which completes only because of it.)

**Two S-parameters from ONE sweep (4064b12, same afternoon).** S11 primary and
S21 ticked in the GUI's checklist (`sweep.extra_sparams = S21`), 9 kHz - 3 GHz,
2048 points, 1 kHz: S2VNA showed two traces, Tr1 "S11 Log Mag" and Tr2 "S21 Log
Mag" -- the module defined them itself (`:CALC1:PAR:COUN 2`, `PAR<i>:DEF`). ONE
sweep per acquisition (acq_id 7 = sweeps 7), sweep time 2.458 s, the same as
one parameter. Markers on both traces against the latched sample of acquisition
7 at the same points: S11 at 1.000983 GHz -3.4335 dB / service -3.4335 dB, at
2.000492 GHz -5.0978 / -5.0978 dB; S21 at 1.000983 GHz -105.59 / -105.587 dB,
at 2.000492 GHz -112.87 / -112.866 dB -- identical to the precision S2VNA
shows. Phases not compared (S2VNA showed log-mag only); S21 is again the noise
floor, so this verifies the trace routing and readout, not a transmission. No
hw_error. Switching between the GUI's S11 / S21 plot tabs: 60-90 ms (was ~2.3 s
with a 1.6 px antialiased pen). **Not yet:** unticking back to one parameter
(S2VNA back to one trace) and S11 + S22 (forward + reverse sweep).

## kim001 -- Thorlabs KIM001 + PIA13 objective focus (2026-11-10)

The KIM001's serial starts with **74** (the module guessed 97, the KIM101's);
Kinesis lists it as "Piezo Motor Controller", the same text as a KIM101. Opened
with `--serial`, it adopted Z 1104 steps, 990 steps/s, 112 V without a write.
Step moves of 50 to 1000 were accepted and reported done in ~0.8 s; from 500
steps the movement is visible. **+Z moves the objective AWAY from the sample**
(the safe direction). Fixed afterwards, not yet re-run: the prefix is 74, and
a client's `status()` asks the service until its first telemetry frame (a
script saw position 0 for 10 s).

## agilis -- Newport AG-UC2 (2026-11-10)

AG-UC2 v2.2.1 on its USB serial port: raw commands move both stages (+X moves
the camera image right, +Y up; X steps more slowly than Y at amplitude 35).
**The module failed:** after a move the controller answered ONE COMMAND LATE
-- every reply line held until the next command arrived, until a power-cycle --
so a move timed out and a stop failed on the previous poll's "PH1". A first
fix (a release query `VE` written right behind every command) made it worse:
the controller lets out one reply line per incoming write, and the USB driver
merged the two lines into one packet, so the backlog grew. The driver now
follows Newport's own library (under the LabVIEW program on that rig): one
command per write, >= 20 ms apart, wait for the answer, accept only the line
that answers the question, a release query only after a silence and in its own
write, DTR/RTS on, polling at 5 Hz (developer notes, gotcha #50).

**Re-run (f5e4f61, after a power-cycle):** start adopted counters [0, 0] with
only MR written; X and Y +100 / -100 steps, status after each and then polled
every 0.2 s DURING the moves (e.g. [61, 0] moving, then [100, 0] done): every
reply in step, no timeout, no "error 1", no out-of-step, counters back to 0; a
stop on an axis at rest answered ok. 100 steps take 0.3-0.4 s at amplitude 35.
Not yet: limit switch (MV / MA / PA), step-size measurement, jog.

## scan-core -- scans with real instruments

- 2026-09-15: wavelength scan with acquired pm16 detectors (see pm16).
- 2026-09-25: a 21 x 25 reflectivity map with kim moving and pm16 measuring; it
  showed the open-loop drift described under kim.
- 2026-09-28: **fly scans on the rig** (kim + pm16, and camera + kim + pm16):
  - in kim coordinates (X flown +-5 um, 2 rows, 2 um/s, zig-zag): found and fixed a
    skipped approach to the first row and a speed round trip between zig-zag rows
    ([fc73ad1](https://github.com/FlashLukas/AaltoFlow/commit/fc73ad1),
    [a5a59a6](https://github.com/FlashLukas/AaltoFlow/commit/a5a59a6),
    [9cdbf79](https://github.com/FlashLukas/AaltoFlow/commit/9cdbf79)); afterwards
    every pixel filled (3 -- 8 samples), row gap 0.48 s;
  - in camera coordinates (laser x flown -10 .. 10 um, 100 px, 1 um/s; 5 rows placed
    by the camera): 5 x 100 px in 140 s, no empty pixel, rows straight to ~0.035 um
    (sd of the measured laser y); zig-zag halves the gap between rows (2.7 -- 3.8 s
    vs 4.8 -- 6.2 s); forward/backward rows agree to 0.085 um at 1 um/s and 0.005 um
    at 0.5 um/s (inside the row-placement scatter: no measurable lag); flying Y
    works, the direction is learned by itself.
  Tests: [`test_flyscan.py`](../scan-core/tests/test_flyscan.py),
  [`test_fly_wire.py`](../scan-core/tests/test_fly_wire.py) (incl. the lagging
  position read found on the rig), [`test_fly_camera.py`](../scan-core/tests/test_fly_camera.py).
  Caveats: rows are placed ~0.04 -- 0.08 um short of the target on the side they
  come from (even with "stable within" 0.05 um); kim's step counter drifts ~2.7 um
  per row against the sample, which flying in camera coordinates absorbs; with
  0.1 um pixels at 1 um/s only 1 -- 3 pm16 samples fall into a pixel.
- 2026-10-08: **XY mask on the rig** (camera + kim + pm16,
  [609619c](https://github.com/FlashLukas/AaltoFlow/commit/609619c)): the camera's
  30 x 28 scan array (camera.scan_ix / scan_iy, placed by the stabiliser) across a
  dark-film / bright edge; pass 1 = pm16 at every 3rd point (10 x 11), automatic
  threshold, keep the bright side, automatic margin (1.5 points). 203 of 840 points
  measured (24 %), every one of them finite, none outside the mask; the pass-1 map
  matches the camera image; of the 39 measured points on the mask's boundary only 1
  is above the threshold, so no bright rim was cut off. 13.2 min in all (pass 1
  5.4 min, pass 2 7.9 min at 2.3 s per point) against ~32 min for the full grid.
  Tests: [`test_mask.py`](../scan-core/tests/test_mask.py),
  [`test_scout_builder.py`](../scan-core/tests/test_scout_builder.py). (Since
  2026-10-08 the XY mask is the 2-D case of the SCOUT PASS,
  `scan_core/scout.py`; an old `mask:` block is translated to `scout:` on load,
  and the file names are unchanged.)
  Caveat: at a row change the outer axis (Y) is set before X, so the camera first
  settles at the corner below the row's last point (not recorded) -- one extra
  settle per row, in pass 1 and in the stepped scan alike. Fixed (opt-in) by
  `diagonal: true`, below.
- 2026-10-08: **diagonal row change on the rig**
  ([01b9b6a](https://github.com/FlashLukas/AaltoFlow/commit/01b9b6a)), the same
  masked camera-array scan with `diagonal: true`: the camera goes from (29, row)
  straight to (0, next row) -- logged from its status, (29, next row) never
  selected, and seen in the GUI. Pass 1 279 s instead of 321 s (~4.8 s per row
  change), pass 2 2.13 s instead of 2.32 s per point; 199 of 840 points, 11.7 min
  in all (full diagonal grid ~30 min). Test:
  [`test_diagonal.py`](../scan-core/tests/test_diagonal.py). Not checked: two KIM
  axes moved at once (kim.position_x/y as the raster axes).
- 2026-10-09: **Scout pass on the rig**
  ([8ac622d](https://github.com/FlashLukas/AaltoFlow/commit/8ac622d)), camera array
  28 x 24 (0.61 x 0.46 um pitch) around the dark spur, pm16, scout every 3rd point
  (9 x 10, last index included), diagonal row change; run in-process, not from the
  suite's GUI:
  - keep above (Otsu): 320 of 672 points, 3 of 41 boundary points above the
    threshold; 10.0 min (scout 168 s, pass 2 1.35 s per point);
  - keep deviates (k 4): median 0.00357 mW, noise 0.00083 mW, 327 points -- every
    point of the Otsu mask plus 7 (the dark side is just over half of the scout;
    with more bright area the median would be the bright level);
  - a scout-only setting (`pm16.acq_readings` 1 instead of 5): on for the scout,
    back to 5 before pass 2 (logged independently); scout 151 s instead of 168 s;
  - `per_outer: each` with pm16.wavelength 610 / 620 nm outside: a fresh scout
    and its own mask per wavelength (304 / 320 points), `scan_mask` and
    `mask_threshold` per wavelength in the file; 19.1 min.
  Caveat: Otsu's threshold took two values on near-identical scout maps (0.0073
  or 0.0080 -- 0.0084 mW, maps 1 % apart): the rim points sit in the gap where its
  score is flat, so the mask moves by ~20 rim points between runs. Fixed in
  [a8f47a6](https://github.com/FlashLukas/AaltoFlow/commit/a8f47a6) (the middle of the
  flat range): after a fresh autofocus two scouts of the same area gave 0.008506 /
  0.008533 mW (0.027 uW apart), 293 / 293 points, masks 6 rim points apart; the new
  attrs `mask_threshold_kind` and `created` are written. (The threshold depends on
  focus: 0.0073 mW at the morning's focus, 0.0085 mW after the refocus.)
  Tests: [`test_scout.py`](../scan-core/tests/test_scout.py),
  [`test_scout_builder.py`](../scan-core/tests/test_scout_builder.py).
- 2026-10-13: **smoke test after the "de-rig" changes**
  ([7e2f273](https://github.com/FlashLukas/AaltoFlow/commit/7e2f273)): a `grid`
  axis (the new name of `raster`) over kim.position_x / position_y, 3 x 3 at 2 um
  pitch around the current position, pm16.power, submitted to the lab's scan
  server (encrypted, enforce): 9 of 9 points in 7.5 s, coordinates exact, the
  file saved; kim set back to the start lands on the same step count. The
  registry gives kim X / Y the roles stage_x / stage_y with their speed_param
  (what the Navigator offers); the Navigator tab itself was not opened.
- Not yet on hardware: fly scans with hf2, the pause-on-fault of 2026-09-28, a mask
  loaded from a file (`from:`); the scout pass on axes other than XY, and its GUI
  (preview, live coarse map, ETA).
- 2026-10-09, SIMULATION ONLY: **fly scans with VNA traces and single frequency
  points, and `repeat: average` over a fly axis.** Verified with the simulator
  in-process (`tests/test_fly_traces.py`, `tests/test_fly_average.py`) and live in
  two processes (clMag sim + vna sim with the field from clMag, encrypted): the
  field flown 20 -- 90 mT at 5 mT/s with `vna.s` (201 points, 25 MHz bins) and two
  point channels -- the Kittel line within one bin at every field, the 3 / 4 GHz
  points dip at 52 / 80 mT (Kittel 51.6 / 79.9 mT), ~29 sweeps per pixel. Not on a
  real VNA: the per-point timing (trigger latency, even spacing, the C1209's sweep
  time) is `# VERIFY` in `pna.py` / `cmt.py`.

## Simulation only (no hardware pass yet)

ccs200, chopper, clMag, cs260, ddr25, dsamp, dsphase, elliptec,
gsp818, hf2, hp8648, k2450, ls455, mag2d, mag2dcal, piezo, pm400, ppms,
smaract, smb, sr7230, stage, tc200,
vna (drivers pna = Keysight PNA-X, cmt = Copper Mountain C1209, harogic =
Harogic PNB-60; librevna and s5085 are verified), kepco over GPIB,
windfreak, zpiezo. The per-module hardware checklists are in
[`DEVELOPER_NOTES.md`](DEVELOPER_NOTES.md) section 11 and each module's README.

## MO spectrometer -- in daily use since 2026-12

The magneto-optical (Faraday) spectrometer is the first setup that measures
ONLY with AaltoFlow: SuperK EXTREME + SELECT -> sample in a cryostat between the
poles of an electromagnet -> PEM-100 -> balanced receiver, with the Signaloc on
the PEM's 1f and the SR830 on its 2f, the Lake Shore 331 on the cryostat, the
GM08 on the field and a Kepco BOP 50-8D (analog programming) driving the magnet.
Seven modules (superk, pem100 x 2 as instances, signaloc, sr830, ls331, gm08,
kepco) and the scan server run on the setup's PC; scans are queued there and
watched from the office through the scan server.

**Evidence (the scan server's data folder, 2026-12-06 .. 08):** many
measurements, for example a temperature x wavelength x field map
(14 x 35 x 41 = 20,090 points, 11.9 h unattended, every point finite on every
detector): ls331 setpoint 5 -> 300 K with a soak before each spectrum, input A
4.8 .. 300.2 K; SuperK line 1 500 .. 800 nm; the magnet
+50 -> -50 -> +50 V as two segments (the GM08 read +-264 mT); dark readings of
both lock-ins recorded at the start with the light off (the `record` step);
magnet to 0 V after every spectrum and output off at the end. Also field loops
of 141 .. 1835 points, power and settle series, and transmission spectra.

**Found on the hardware and fixed (each with a test that fails on the old code):**
- The 331 keeps a setpoint in five digits (104.408 K is stored as 104.40); the
  brain took the rounded read-back for a front-panel change and a night scan
  waited out its settle timeout (1334fd4). The SR830's FREQ has the same
  5-digit trap (92ad679); 14 modules were audited for rounded echoes (ce08d08,
  gotcha #51 in DEVELOPER_NOTES).
- GM08: ranges and auto range as the meter really does them (93c29bc,
  f5296be); its settle (0.5 s) lagged the field by ~12 mT per
  branch at 5 K, so the scans use 1.0 s.
- Kepco BOP 50-8D on the analog input: the programming gain is 5 V/V (read on
  the front display), not the 20-10's 2 V/V -- a wrong gain is a 2.5x wrong
  field (523a031).
- SuperK: a scan pauses when the light goes away by itself (6c0929f).
- scan-core: a service that does not answer pauses the scan instead of ending
  it (875ea4d); a panel's Acquire pressed during a scan's acquisition no longer
  breaks the scan (7cd40ea).

**Not yet:** the 331's hardware ramp in a fly scan; kepco over GPIB; an optical
check of the SuperK wavelength; the GM08's over-range reading.

## superk -- NKT SuperK EXTREME + SELECT (MO setup)

**Checked (2026-12-02, commits 805c7a2 .. 5938ddb, a person at the setup):**
start found the EXTREME (bus address 15), the RF driver (6, internal) and the
SELECT (16) by type and adopted emission, RF, power, crystal and all lines
without writing; emission on/off (0x30 = 0 / 3, read back on status bit 0,
"starting" for ~0.3 s); RF on/off (RF driver 0x30); a line's wavelength /
amplitude read back (not yet checked optically); crystal switch VIS/nIR <->
nIR/IR, explicit (`filter`) and automatic (a wavelength outside the active
crystal), reply in 1.6-1.9 s, then the 10 s settle; the pinned crystal
(`crystal_index`) refusing a wavelength outside it; `shutdown` (emission and RF
off, watchdog 0x36 = 10) and a keep-outputs restart that adopts emission and RF
on. `check_modules --live` 30/0. A scan-core scan of line 1 over 770..870 nm
(6 points, the 811-829 nm gap left out, commit 5938ddb) switched crystal at
830 nm and read that point only after the 10 s settle; `crystal_settled` was
true at every recorded point. The beam was blocked for safety, so the scan
proves the mechanics, not the optics.

A wavelength in the 811-829 nm gap is REFUSED (stops a scan) since the
following commit; before, it was clamped to 810 nm with a warning.

**Tests:** [`tests/test_laser.py`](../modules/source/superk-control/tests/test_laser.py)
(the register layer against a fake Interbus, incl. the NAK, the RF check after
the wait and the lagging range),
[`test_auto_crystal.py`](../modules/source/superk-control/tests/test_auto_crystal.py),
[`test_overlap_rule.py`](../modules/source/superk-control/tests/test_overlap_rule.py).

**Caveats found on the hardware:**
- The SELECT on this setup holds **VIS/nIR (500-810 nm)** and **nIR/IR
  (830-1400 nm)**, as the RF driver reports them (0x34/0x35, pm). They do not
  overlap: 811-829 nm is in neither crystal (the old program's 828 nm
  crossover sits in that gap), so the overlap rule never applies to this pair.
- The crystal switch needs time around RF off: the RF register still reads
  "on" right after the off write, and the SELECT refuses (NAK, result 4) the
  RF-switch write if it comes at once. The module now switches RF off, waits
  1 s, checks RF is off, then writes the switch (as the old MO program did),
  retrying a refusal.
- After a switch the crystal number (0x75) follows before the range registers
  do; the module waits up to 2 s for the range to change, or a wavelength on
  the new crystal would be clamped to the old one's range.

## ls331 -- Lake Shore 331S (MO setup)

**Checked (2026-12-02, commit 3cbf0ee):** the real service on GPIB0::10 answers
with `LSCI,MODEL331S,...` (model check passes) and reads input A. Input B has no
sensor: its status flips between 96 (units zero) and 32 (T over range); since
3cbf0ee that is one warning per bad stretch instead of an error at every flip.
Loops, heater, ramp and the settle a scan waits on are not tried yet.

## ueye -- IDS uEye UI124xSE-C (MO setup)

**Checked (2026-12-02, commit 9eba80f, IDS uEye SDK 4.96.1, pyueye 4.96.952):**
the camera list (serial, model); open by device id with the claim; the sensor
reads as colour (Bayer) and RGB8 is used; the pixel clock set at open and read
back; exposure, gain and frame rate set and read back, the exposure maximum
following the frame rate; live view at the set frame rate (4.39 fps measured
at 4.39 set); numbered snapshots (acq_id 1, 2 with fresh frame ids); save
picture (1280 x 1024 RGB PNG + .json); no shear between rows.

**Caveats found on the hardware:**
- Behind a shared USB hub every grab failed with error 178 (transfer error)
  at the driver's default pixel clock (24 MHz) and at 10-35 MHz. Through that
  hub 7 MHz works 20/20, 8 MHz 20/20, 9 MHz 15/20. On that PC
  `hardware.pixel_clock_MHz = 7`; the default stays 0 (driver default) for a
  camera plugged in directly (not tested).
- pyueye returns `SENSORINFO.nColorMode` as its own c_char object, not bytes.
- RGB channel order checked with a red object (red shows red).

## pem100 -- 2 x Hinds PEM-100 (MO setup)

**Checked (2026-12-02, commit 728558f):** both controllers (PEM R and PEM T,
two instances of the module) open through the module's own backend and read
back their wavelength (`W`, 0.1 nm units: 1400.0 nm and 540.0 nm) and
retardation (`R`, 1/1000 wave: 0.383).

**Caveats found on the hardware:**
- The FIRST command after opening the port is sometimes answered `?`
  (stray characters in the controller's input line), and the service then
  refused to start. The module now sends an empty line at open and retries a
  `?` reply once.
- `I` (inhibit) is not a query on these controllers: the module cannot read
  the inhibit state back.
- An unreachable retardation is silently NOT applied (no `?`): at 1400 nm the
  head took 0.383 wave but kept 0.383 when asked for 0.5 or 1.0; at 800 nm 0.3
  and 0.4 were accepted. The head's maximum retardation falls with wavelength.
  The module reads every set back, so this ends in a fault, not a wrong value.
- Following the laser (commit f4b8aa7): PEM R followed SuperK line 1
  (800 -> 750 -> 800 nm) within 1-1.5 s, the PEM's settle included. A scan does
  NOT wait for following: in a scan put the PEM wavelengths in a zip axis with
  the laser.
- Not yet tried: inhibit, a scan.

