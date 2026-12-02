# The MO spectrometer measurement in AaltoFlow

How the magneto-optical (Kerr + Faraday) spectrometer measures, what the old
PyQt5/pymeasure program did, and how the scan definitions in
`scan-core/recipes/` reproduce it:

| file | what it is | old program |
|---|---|---|
| [`mo_spectrum.yaml`](../scan-core/recipes/mo_spectrum.yaml) | wavelength (outer) x field loop (inner), Kerr + Faraday | "MO4" (`MOWindow4.py`) |
| [`mo_loop.yaml`](../scan-core/recipes/mo_loop.yaml) | N field loops at one wavelength | MO4 with start = end |
| [`mo_mcd_spectrum.yaml`](../scan-core/recipes/mo_mcd_spectrum.yaml) | MCD: wavelength x a +-4.9 loop, PEM R only | "MCD" (`MCDWindow.py`) |

Each file starts with a comment block that explains its steps. This page adds
the reasons, the timing and the open questions. Status: **simulation only** --
all three validate against the modules' real `describe` and ran end to end on
the simulators; none has run on the MO rig yet.

## 1. What the old program does

Per wavelength (one pymeasure procedure per wavelength, one `.txt` file each):

1. Set the laser (SuperK SELECT line) to the wavelength, then PEM T and PEM R
   (each call waits until the GUI reports the value), then sleep 1 s.
2. **Dark current**: AOTF RF off, sleep 1 s, read the DC of the two 1f
   (50 kHz) Hinds lock-ins (Kerr and Faraday), RF on, sleep 1 s.
3. **Field loop**: the "field" is a voltage on NI `Dev1/ao0` into the Kepco's
   analog programming input (open loop, clamped to +-4.9 V, no Hall probe).
   Points from `B_array_generator(Bmax, Bsat, sat_NP, mid_NP)`:
   Bmax -> Bsat in sat_NP points, Bsat -> 0 in mid_NP, mirrored to -Bmax, and
   all the way back to +Bmax. MO4 defaults 2 V / 1 V / 11 / 3 = 49 points.
4. At every field point: write the voltage, sleep 1 s (first point) or 0.2 s
   (`delay`), then take the NEXT poll of each of the four lock-ins in turn:
   Kerr 50k, Kerr 100k, Faraday 50k, Faraday 100k (Lock-In 1/2 = the two Hinds
   on the 1f channels, Lock-In 3/4 = two SR830 on the 2f channels). Stored per
   point: B, DC + X, Y, R, theta of all four, the two dark values.
5. After the loop: field to 0 V.
6. Post-processing per wavelength: remove the linear slope fitted to the two
   saturation branches, then
   `MO = sqrt2 / (4 J_n(2 pi 0.383)) * 1000 * (mean(sat+) - mean(sat-)) / 2 / (mean(DC) - dark)`
   with n = 1 for 50 kHz and n = 2 for 100 kHz. Appended to `MO.txt`.
   **The dark level is used only here: subtracted from the DC that normalises
   the MO signal.** It is never subtracted from the raw data.

Other windows: `MOWindow4_slow` = MO4 with the delay as an input. `MCDWindow` =
MO4 with Bmax 4.9 V, Bsat 3.9 V, mid_NP 21 (121 points), 10 nm steps, only
PEM R set, 0.2 s delay also at the first point (and the post-processing with
dark = 0). `RTWindow` = a wavelength sweep at the sample and at a reference
position on the Standa stage (dark read with RF off, 10 s wait at the 828 nm
crystal switch) -- **not ported**: the Standa module is not built yet ("not
now", 2026-12-01).

**Old bugs and habits NOT copied** (from the code study, 2026-12-01/02):
- Readings were "the next poll after a fixed 0.2 s": not tied to the lock-in's
  time constant, so a long time constant gave unsettled data. AaltoFlow: every
  point is a FRESH acquisition that waits several time constants (computed by
  the Signaloc module from tau and filter order).
- Hinds theta = arctan(Y/X)*360/pi (doubled) and the negative-phase bug: fixed
  in signaloc-control (and in the old program's newer version).
- The Bessel order by arm instead of by harmonic: analysis only, not in the
  suite (raw data only, Lukas 2026-12-01).
- Field to 0 V after every wavelength, then a 0 -> +Bmax jump: see 3.6.

## 2. Step by step in AaltoFlow (mo_spectrum.yaml)

| # | step | how | parameter / action ids |
|---|---|---|---|
| 1 | conditions, once | `fixed` | `superk.rf` 1, `pem100.retardation` / `pem100_T.retardation` 0.383, `signaloc_kerr.reference` / `signaloc_far.reference` "1f", `*.time_constant` "64 ms", `*.gain` "0 dB", `kepco.ramp_rate_current` 2 A/s, `kepco.output` 1 |
| 2 | laser on, crystal free | `before_scan` call | `superk.emission_on`, `superk.release_crystal` |
| 3 | wavelength | outer axis, **zip** ("step together") named `wavelength` | `superk.wavelength_1`, `pem100.wavelength`, `pem100_T.wavelength` |
| 4 | dark current | `each_sweep` of `field`, edge start, every 1 | set `superk.rf` 0, delay 1 s, `record` `signaloc_kerr.dc` + `signaloc_far.dc` as `dark`, set `superk.rf` 1, delay 1 s |
| 5 | field loop | inner axis `field`, 8 `segments` | `kepco.current` (A) |
| 6 | read | detectors, fresh acquire per point | `signaloc_kerr.{x,y,r,theta,dc,overload}`, `signaloc_far.{...}` |
| 7 | safe end | `after_scan` call (also after an Abort or an error) | set `kepco.current` 0, then `kepco.output` 0 |

What lands in the `.nc` file: every detector over `(wavelength, field)`; the
dark values `signaloc_kerr.dc_dark`, `signaloc_far.dc_dark` over
`(wavelength)`; the coordinates `field_segment` and `field_direction` (+1 / -1:
which branch of the loop a point is on); the PEM wavelengths as coordinates of
the zip; the conditions as scalar coordinates; and the snapshot of every
connected instrument (laser power, PEM settings, gains ...).

## 3. Choices, and why

1. **Zip, not "follow the laser"**. The PEMs can follow the laser by
   themselves (`pem100.follow`), but a scan does not wait for following: the
   PEM settles 1-1.5 s after the laser, while the scan waits only for the
   laser. In the zip the scan waits for each PEM's own read-back + 0.5 s
   settle. Leaving Follow on during the scan is harmless (the follower skips a
   wavelength the PEM already has). The zip also puts the PEM wavelengths in
   the data file.
2. **Lock-in settings in the conditions.** The Signaloc cannot report its gain,
   time constant or reference. Until they are set from the suite they are
   "unknown", the module then assumes the longest time constant (516 ms ->
   3.4 s per point) and the file cannot say what was measured. So the recipe
   sets reference, time constant AND gain: X, Y and R are reported as the
   instrument outputs them, i.e. they scale with the gain, and the substrate
   and film runs (section 4) must be on the same scale. 0 dB is the setting
   least likely to overload on the film; `overload` is recorded at every
   point -- see questions.
3. **Retardation 0.383 waves in the conditions.** The MO formula assumes
   J0(2 pi 0.383) = 0. The old program never set it (the PEM panels did); a
   PEM that cannot reach it at a wavelength faults and the scan pauses instead
   of measuring at a wrong retardation.
4. **Settling instead of fixed delays.** Field: `kepco.current` is settled when
   the ramp has finished. Lock-ins: a fresh acquisition waits ~6.6 tau (99 %,
   filter order 2 assumed) after the trigger, i.e. 0.42 s at 64 ms. No extra
   0.2 s is added; if the coil (eddy currents, the supply's voltage
   compliance) lags the programmed current, add a `before_point` delay or a
   slower ramp -- see questions.
5. **Segments for the loop.** The 8 runs give exactly the old point list (the
   test `tests/test_mo_recipes.py` compares it with the old
   `B_array_generator`), and every point is labelled with its run and
   direction, so the up and down branches stay apart.
6. **No return to 0 between wavelengths.** The loop ends at +Bmax, where the
   next one starts: the sample stays saturated (same magnetic history for
   every wavelength) and the supply never jumps 0 -> +Bmax. The old program
   went to 0 V after each wavelength. If that was for the coil's heating, add
   an `each_sweep` edge-end step `set kepco.current 0` -- see questions.
7. **Dark current is recorded, not subtracted.** Raw data only (Lukas,
   2026-12-01): the analysis does `(DC - dark)`. Recording it per wavelength
   with the `record` step keeps it next to the data it belongs to.
8. **Laser emission**: switched ON in `before_scan` (the superk notes: a scan
   that relies on a GUI-switched emission is cut when that GUI closes;
   `emission_on` makes the scan the owner) and LEFT ON at the end (the old
   program never touched emission; a queued next scan needs it; the laser's
   own watchdog covers a crash of its service). RF ends ON.
   `release_crystal` in `before_scan` so auto crystal can cross 810/830 nm
   even if a pin was left from manual work (it writes nothing to the laser).
9. **The crystal gap.** 811-829 nm is in neither crystal of the MO SELECT. The
   laser refuses such a wavelength, and the scan leaves it NOT MEASURED
   (`skipped_points`) and goes on -- but its whole field loop is then skipped
   point by point, with a warning each. The default lists stop at 800 nm;
   for a range above the gap, start at 830 nm.
10. **Magnet units.** The kepco module's analog driver is in CURRENT mode at
    1 A/V, so `kepco.current` in A equals the old "B in volts" numerically
    (old 2 V = 2 A here). If the supply is really switched to VOLTAGE mode the
    parameter is `kepco.voltage` instead and the recipes must change -- see
    questions.

## 4. Reference substrate, then the film (GGG, then GGG/LuBiIG)

The plan (Lukas, 2026-12-02): measure the same thing once on a bare GGG
substrate as the reference, then on the GGG/LuBiIG films. The suite needs
nothing new for it; what matters is that the two data sets subtract point by
point:

1. **One file for both runs.** Run the SAME recipe (`mo_spectrum.yaml`, or
   `mo_loop.yaml` / `mo_mcd_spectrum.yaml`) for the substrate and for each
   film. Then the wavelengths, the field points, the branch labels
   (`field_segment`, `field_direction`) and the lock-in reference, time
   constant and gain are identical by construction. Change an ADJUST value
   only before the substrate run; if one changes later, measure the
   substrate again.
2. **Say which sample it is.** Before each run set the run info: `sample`
   ("GGG substrate" / "GGG/LuBiIG #1" ...) and the same `series` for the set
   that belongs together (e.g. "LuBiIG 2026-12"), so the catalogue finds the
   reference and its films together (`where series = ...`). The file name can
   carry it too (Save as).
3. **Keep the lock-in phase.** X depends on the reference phase, and the old
   analysis uses X. Do not autophase between the substrate and the film runs
   (an autophase on the nearly field-independent substrate signal would set a
   different phase than on the film). The phase of every run is in its file's
   snapshot (`signaloc_*.phase`), so a difference is visible afterwards.
4. **Realignment** after the sample change moves the DC level; that is what
   the DC normalisation in the analysis is for, and the dark current is
   recorded again in every run.
5. **Field range for the film**: Bsat must be above the film's saturation
   field in this geometry, so the "sat" branches really are saturated on the
   film; the GGG reference then supplies the substrate's own field-linear
   part at the same points.

The reference is a manual repeat, not automated (Lukas, 2026-12-02): change
the sample, set the run info, start the same file again. No queue, no pause
step.

## 5. Timing

Measured on the simulators (2026-12-02, `run_mo_check.py --run`, real-time
sims: superk, both PEMs, both Signalocs, kepco analog), plus the estimate for
the rig:

| recipe | per wavelength / loop | of which | default scan |
|---|---|---|---|
| mo_spectrum | ~40 s (sim: 2 wavelengths in 81 s) | 49 points x ~0.6 s (0.42 s lock-in settle + overhead), 4 s of ramping (8 A at 2 A/s), ~2.7 s dark, ~1 s laser + PEMs | 16 wavelengths: ~11 min |
| mo_loop | ~40 s per loop (sim: 2 loops in 81 s) | as above | 3 loops: ~2 min |
| mo_mcd_spectrum | ~90 s (sim: 2 wavelengths in 181 s) | 121 points x ~0.6 s, 10 s of ramping (19.6 A) | 31 wavelengths: ~47 min |

Add once per crossing of the crystal gap: the switch (~2 s) plus the 10 s
settle. A longer time constant scales the per-point settle (132 ms -> 0.88 s,
260 ms -> 1.7 s). The old program took 0.2 s + four sequential lock-in polls
per point, i.e. a similar order of magnitude, with unsettled readings.

The simulators do not couple the laser to the lock-ins: the sim's dark DC is
the same as with light. The mechanics (RF off, wait, fresh reading, RF on)
are what the sim run proves.

## 6. Not covered yet

- **The 2f (100 kHz) channels.** The old MO4 reads four lock-ins; the 2f pair
  (Kerr rotation / Faraday rotation channels) were two SR830 on GPIB. The MO
  PC's module list has the two Signalocs only. When two `sr830` instances run
  there, add `<instance>.x / .y / .r / .theta` to the detectors and set their
  harmonic / time constant in the conditions (sr830-control describe).
- **RT** (reflection/transmission spectra on the Standa stage): waits for a
  Standa module.
- **Temperature**: `ls331` is not in the recipes (the old MO4 did not record
  it). Its live temperature can be added as a detector, or the snapshot at
  the start is enough.

## 7. Open questions for Lukas

1. **Wavelengths**: range and step for MO and MCD (defaults 500-800 nm in
   20 nm / 10 nm). Above the gap too (830-1400 nm)?
2. **Field**: Bmax, Bsat and the point counts (defaults = the old ones: MO
   2 / 1 A, 11 + 3; MCD 4.9 / 3.9 A, 11 + 21). Is +-4.9 a real limit of the
   magnet or the old program's habit (also asked in kepco-control)?
3. **Kepco mode**: is the supply in CURRENT mode (then `kepco.current`, 1 A/V)
   or VOLTAGE mode (then `kepco.voltage`)? Gain?
4. **Ramp rate** (2 A/s set in the recipes; the module default is 0.5 A/s) and
   whether the coil needs an extra wait after each step.
5. **Back to 0 between wavelengths** (the old program did): needed for coil
   heating, or is staying at +Bmax better?
6. **Number of loops** per wavelength (one in mo_spectrum, like the old
   program) and in mo_loop (3)? Averaged in the file or kept separately
   (kept now)?
7. **Dark current**: are 1 s off / 1 s on right? Once per wavelength (now), or
   also at the end of each loop? Only stored (now), never subtracted live --
   OK?
8. **Lock-in time constant and gain**: which time constant (64 ms set now) and
   which gain (0 dB set now) -- one gain that does not overload on the
   LuBiIG film and still resolves the GGG substrate?
9. **Laser emission at the end** of a scan: leave on (now) or switch off?
   And is switching it ON from the before_scan routine wanted, or should the
   person switch it on and the scan only refuse to start without it?
10. **MCD**: which arm carries the MCD signal -- Kerr (PEM R) only, or is the
    Faraday detector also behind PEM R? (The old MCD read all four lock-ins
    but set only PEM R.)
11. **Instance names on the MO PC**: the recipes use `pem100` (PEM R),
    `pem100_T` (PEM T), `signaloc_kerr`, `signaloc_far`, `kepco`, `superk`.
    If the Signaloc instances are named differently there, rename the ids in
    the three files (or the instances).
12. **The 2f channels**: will the two SR830 get instances on the MO PC (then
    the recipes get their detectors), or is the 2f signal no longer measured?

## 8. Checking the recipes

- Offline (no services): `uv run pytest -q tests/test_mo_recipes.py` in
  scan-core. It validates every rig recipe against a snapshot of the modules'
  describe in `scan-core/tests/data/mo_describe.json`, and pins the field
  points, the zip, the dark routine and the safe end.
- Against the modules themselves: `uv run python run_mo_check.py` in
  scan-core starts superk, both PEMs, both Signalocs and kepco (analog) in
  simulation on scratch ports 27000-27011 and validates; `--run` also runs a
  short copy of each (2 wavelengths / 2 loops); `--save-describe` refreshes the
  test's snapshot after a module's describe changes.
- On the MO PC: load the file in the Scan tab with the modules running; the
  builder validates against the live services (instance names included).
