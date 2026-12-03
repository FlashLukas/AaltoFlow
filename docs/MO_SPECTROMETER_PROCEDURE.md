# The MO spectrometer measurement in AaltoFlow

How the magneto-optical spectrometer measures the **Faraday rotation and
ellipticity of thin films in transmission**, what the old PyQt5/pymeasure
program did, and how the scan definitions in `scan-core/recipes/` reproduce
it:

| file | what it is | old program |
|---|---|---|
| [`mo_faraday_spectrum.yaml`](../scan-core/recipes/mo_faraday_spectrum.yaml) | wavelength (outer) x field loop (inner) | "MO4" (`MOWindow4.py`), Faraday arm |
| [`mo_faraday_loop.yaml`](../scan-core/recipes/mo_faraday_loop.yaml) | N field loops at one wavelength | MO4 with start = end |

Each file starts with a comment block that explains its steps. This page adds
the reasons, the timing and the open questions. Status: **simulation only** --
both validate against the modules' real `describe` and ran end to end on the
simulators; neither has run on the MO rig yet.

## 0. The setup (Lukas, 2026-12-02)

SuperK (Fianium) -> SELECT -> mirrors -> lens focusing into the gap of the
small GMW magnet, where the sample sits -> lens -> PEM -> Wollaston ->
large-area balanced photoreceiver -> two lock-ins on the PEM's reference:

| lock-in | module id | harmonic | measures |
|---|---|---|---|
| Hinds Signaloc | `signaloc_T` | 1f (~50 kHz) | ellipticity, ~ 2 J1(A) eta |
| Stanford SR830 (GPIB 8) | `sr830_T` | 2f (~100 kHz) | rotation, ~ 2 J2(A) theta |

A = 2 pi x 0.383 waves (the PEM's retardation amplitude), chosen so that
J0(A) = 0: the DC then carries no PEM term and normalises the signal. This is
the assignment the old program used too (Lock-In 1/2 = Hinds on 50 kHz,
Lock-In 3/4 = SR830 on 100 kHz). Only transmission: the reflection (Kerr) arm,
its PEM R and its second Signaloc are not used, and the old MCD measurement is
not a separate recipe any more (in transmission the MCD *is* the ellipticity
the Signaloc measures; for the old MCD's larger field range change Bmax /
Bsat, section 7).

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
   Kerr 50k, Kerr 100k, Faraday 50k, Faraday 100k. Stored per point: B, DC +
   X, Y, R, theta of all four, the two dark values.
5. After the loop: field to 0 V.
6. Post-processing per wavelength: remove the linear slope fitted to the two
   saturation branches, then
   `MO = sqrt2 / (4 J_n(2 pi 0.383)) * 1000 * (mean(sat+) - mean(sat-)) / 2 / (mean(DC) - dark)`
   with n = 1 for 50 kHz and n = 2 for 100 kHz. Appended to `MO.txt`.
   **The dark level is used only here: subtracted from the DC that normalises
   the MO signal.** It is never subtracted from the raw data.

Other windows: `MOWindow4_slow` = MO4 with the delay as an input. `MCDWindow` =
MO4 with Bmax 4.9 V, Bsat 3.9 V, mid_NP 21 (121 points), 10 nm steps, only
PEM R set. `RTWindow` = a wavelength sweep at the sample and at a reference
position on the Standa stage -- **not ported**: the Standa module is not built
yet ("not now", 2026-12-01).

**Old bugs and habits NOT copied** (from the code study, 2026-12-01/02):
- Readings were "the next poll after a fixed 0.2 s": not tied to the lock-in's
  time constant, so a long time constant gave unsettled data. AaltoFlow: every
  point is a FRESH acquisition of both lock-ins (concurrently) that waits
  several time constants (computed by each module from its time constant and
  filter slope).
- Hinds theta = arctan(Y/X)*360/pi (doubled) and the negative-phase bug: fixed
  in signaloc-control (and in the old program's newer version).
- The Bessel order by arm instead of by harmonic: analysis only, not in the
  suite (raw data only, Lukas 2026-12-01).
- Field to 0 V after every wavelength, then a 0 -> +Bmax jump: see 3.6.

## 2. Step by step in AaltoFlow (mo_faraday_spectrum.yaml)

| # | step | how | parameter / action ids |
|---|---|---|---|
| 1 | conditions, once | `fixed` | `superk.rf` 1, `superk.amplitude_1` 10 %, `pem100_T.retardation` 0.383, `signaloc_T.reference` "1f", `signaloc_T.time_constant` "64 ms", `signaloc_T.gain` "0 dB", `sr830_T.ref_source` "external", `sr830_T.harmonic` 2, `sr830_T.time_constant` "100 ms", `sr830_T.slope` "12 dB/oct", `kepco_analog.ramp_rate_current` 2 A/s, `kepco_analog.output` 1 |
| 2 | laser on, crystal free | `before_scan` call | `superk.emission_on`, `superk.release_crystal` |
| 3 | wavelength | outer axis, **zip** ("step together") named `wavelength` | `superk.wavelength_1`, `pem100_T.wavelength` |
| 4 | dark readings | `each_sweep` of `field`, edge start, every 1 | set `superk.rf` 0, delay 1 s, `record` `signaloc_T.dc`, `signaloc_T.x`, `signaloc_T.y`, `sr830_T.x`, `sr830_T.y`, `sr830_T.aux1` as `dark`, set `superk.rf` 1, delay 1 s |
| 5 | field loop | inner axis `field`, 8 `segments` | `kepco_analog.current` (A) |
| 6 | read | detectors, fresh acquire of both lock-ins per point | `signaloc_T.{x,y,r,theta,dc,overload}`, `sr830_T.{x,y,r,theta,aux1,overload}` |
| 7 | safe end | `after_scan` call (also after an Abort or an error) | set `kepco_analog.current` 0, then `kepco_analog.output` 0 |

What lands in the `.nc` file: every detector over `(wavelength, field)`; the
dark values (`signaloc_T.dc_dark`, `signaloc_T.x_dark`, ..., `sr830_T.aux1_dark`)
over `(wavelength)`; the coordinates `field_segment` and `field_direction`
(+1 / -1: which branch of the loop a point is on); the PEM wavelength as a
coordinate of the zip; the conditions as scalar coordinates; and the snapshot
of every connected instrument (laser power, PEM settings, SR830 sensitivity
and phase ...).

`mo_faraday_loop.yaml` is the same with the wavelength as a condition and a
`repeat` axis `loop` (3) outside the field loop; the dark readings are taken
before every loop.

## 3. Choices, and why

1. **Zip, not "follow the laser"**. The PEM can follow the laser by itself
   (`pem100.follow`), but a scan does not wait for following: the PEM settles
   1-1.5 s after the laser, while the scan waits only for the laser. In the
   zip the scan waits for the PEM's own read-back + 0.5 s settle. Leaving
   Follow on during the scan is harmless (the follower skips a wavelength the
   PEM already has). The zip also puts the PEM wavelength in the data file.
2. **Lock-in settings in the conditions.** The Signaloc cannot report its gain,
   time constant or reference. Until they are set from the suite they are
   "unknown", the module then assumes the longest time constant (516 ms ->
   3.4 s per point) and the file cannot say what was measured. So the recipe
   sets reference, time constant AND gain: X, Y and R are reported as the
   instrument outputs them, i.e. they scale with the gain, and the substrate
   and film runs (section 4) must be on the same scale. The SR830 reports
   everything, but its reference source, harmonic, time constant and slope are
   still set, so a run cannot silently inherit someone's front-panel change.
   Its SENSITIVITY is not set (it changes overload, not the reported volts);
   it is in the snapshot -- see questions.
3. **The SR830 on the PEM's 1f reference, harmonic 2.** The PEM-100's
   reference output (1f) goes to the SR830's REF IN and the SR830 detects at
   2f. Its upper limit is 102 kHz, so 2f of a ~50 kHz PEM fits, barely
   (measured on the rig 2026-12-03: REF IN 50065.8 Hz, 2f ~ 100.13 kHz).
4. **Retardation 0.383 waves in the conditions.** The MO formula assumes
   J0(2 pi 0.383) = 0. The old program never set it (the PEM panel did); a
   PEM that cannot reach it at a wavelength faults and the scan pauses instead
   of measuring at a wrong retardation.
5. **The intensity for the normalisation.** The old analysis divides by the DC
   (minus dark). A balanced receiver's difference output has (almost) no DC --
   that is the point of balancing -- so `signaloc_T.dc` on it is not the
   intensity. The receiver's monitor (or one photodiode's DC) output is. The
   recipes record `sr830_T.aux1` (SR830 AUX IN 1) for it, at every point and in
   the dark. CONFIRMED on the rig 2026-12-03 (SuperK 550 nm, line 1 at 30 %):
   AUX IN 1 reads -0.228 V with the RF on and -0.0085 V with it off, so it IS
   the monitor -- and it is NEGATIVE. Divide by |aux1 - aux1_dark| (or keep
   the sign consistently), or the rotation and ellipticity flip sign.
   `signaloc_T.dc` stayed at +0.76 mV light or dark: the difference output
   has no DC, as expected. It stays recorded (it shows how well the bridge is
   balanced).
6. **Settling instead of fixed delays.** Field: `kepco_analog.current` is settled when
   the ramp has finished. Lock-ins: both are triggered together and the point
   waits for the slower one -- the Signaloc ~6.6 tau (99 %, order 2 assumed)
   = 0.42 s at 64 ms, the SR830 7 tau at 12 dB/oct = 0.7 s at 100 ms. No extra
   0.2 s is added; if the coil (eddy currents, the supply's voltage
   compliance) lags the programmed current, add a `before_point` delay or a
   slower ramp -- see questions.
7. **Segments for the loop.** The 8 runs give exactly the old point list (the
   test `tests/test_mo_recipes.py` compares it with the old
   `B_array_generator`), and every point is labelled with its run and
   direction, so the up and down branches stay apart.
8. **No return to 0 between wavelengths.** The loop ends at +Bmax, where the
   next one starts: the sample stays saturated (same magnetic history for
   every wavelength) and the supply never jumps 0 -> +Bmax. The old program
   went to 0 V after each wavelength. If that was for the coil's heating, add
   an `each_sweep` edge-end step `set kepco_analog.current 0` -- see questions.
9. **Dark readings are recorded, not subtracted.** Raw data only (Lukas,
   2026-12-01): the analysis does `(DC - dark)`. Recording them per
   wavelength with the `record` step keeps them next to the data they belong
   to. The X/Y darks show what reaches each lock-in without light (PEM
   pickup); the analysis can subtract them or ignore them.
10. **Laser emission**: switched ON in `before_scan` (a scan that relies on a
    GUI-switched emission is cut when that GUI closes; `emission_on` makes the
    scan the owner) and LEFT ON at the end (the old program never touched
    emission; a queued next scan needs it; the laser's own watchdog covers a
    crash of its service). RF ends ON. `release_crystal` in `before_scan` so
    auto crystal can cross 810/830 nm even if a pin was left from manual work
    (it writes nothing to the laser).
11. **The crystal gap.** 811-829 nm is in neither crystal of the MO SELECT. The
    laser refuses such a wavelength, and the scan leaves it NOT MEASURED
    (`skipped_points`) and goes on -- but its whole field loop is then skipped
    point by point, with a warning each. The default list stops at 800 nm; for
    a range above the gap, start at 830 nm.
12. **Magnet units.** The magnet supply is the instance `kepco#analog` (parameter
    prefix `kepco_analog`; the MO PC's plain `kepco` card uses GPIB). Its analog driver is in CURRENT mode at
    1 A/V, so `kepco_analog.current` in A equals the old "B in volts" numerically
    (old 2 V = 2 A here). There is no Hall probe: the data's field axis is the
    programmed current; the mT come from the GMW's calibration in the
    analysis. If the supply is really in VOLTAGE mode the parameter is
    `kepco_analog.voltage` instead -- see questions.

## 4. Reference substrate, then the film (GGG, then GGG/LuBiIG)

The plan (Lukas, 2026-12-02): measure the same thing once on a bare GGG
substrate as the reference, then on the GGG/LuBiIG films. The suite needs
nothing new for it; what matters is that the two data sets subtract point by
point:

1. **One file for both runs.** Run the SAME recipe for the substrate and for
   each film. Then the wavelengths, the field points, the branch labels
   (`field_segment`, `field_direction`) and the lock-in settings are identical
   by construction. Change an ADJUST value only before the substrate run; if
   one changes later, measure the substrate again.
2. **Say which sample it is.** Before each run set the run info: `sample`
   ("GGG substrate" / "GGG/LuBiIG #1" ...) and the same `series` for the set
   that belongs together (e.g. "LuBiIG 2026-12"), so the catalogue finds the
   reference and its films together. The file name can carry it too
   (Save as).
3. **Keep the lock-in phases.** X depends on the reference phase. Do not
   autophase between the substrate and the film runs (an autophase on the
   substrate's paramagnetic Faraday signal would set a different phase than
   on the film). The phase of every run is in its file's snapshot
   (`signaloc_T.phase`, `sr830_T.phase`), so a difference is visible afterwards.
4. **Realignment** after the sample change moves the intensity; that is what
   the normalisation by the monitor (section 3.5) is for, and the dark
   readings are taken again in every run.
5. **GGG is paramagnetic**: its Faraday rotation is linear in the field and
   large (Verdet constant), not small. Bsat must be above the film's
   saturation field so the "sat" branches really are saturated on the film;
   the GGG reference then supplies the substrate's field-linear part at the
   same points. Watch `overload` on the substrate at Bmax.

The reference is a manual repeat, not automated (Lukas, 2026-12-02): change
the sample, set the run info, start the same file again. No queue, no pause
step.

## 5. Timing

Measured on the simulators (2026-12-02, `run_mo_check.py --run`, real-time
sims: superk, PEM T, Signaloc, SR830, kepco analog), plus the estimate for the
rig:

| recipe | per wavelength / loop | of which | default scan |
|---|---|---|---|
| mo_faraday_spectrum | ~50 s (sim: 2 wavelengths in 100 s) | 49 points x ~0.8 s (0.7 s SR830 settle at 100 ms + overhead), 4 s of ramping (8 A at 2 A/s), ~2.7 s dark, ~1 s laser + PEM | 16 wavelengths: ~14 min |
| mo_faraday_loop | ~50 s per loop (sim: 2 loops in 103 s) | as above | 3 loops: ~2.5 min |

Add once per crossing of the crystal gap: the switch (~2 s) plus the 10 s
settle. The slower lock-in sets the pace: a longer SR830 time constant scales
the per-point settle (300 ms -> 2.1 s). The old program took 0.2 s + four
sequential lock-in polls per point, i.e. a similar order of magnitude, with
unsettled readings.

The simulators do not couple the laser to the lock-ins: the sim's dark
readings are the same as with light. The mechanics (RF off, wait, fresh
reading, RF on) are what the sim run proves.

## 6. Not covered yet

- **Reflection (Kerr)**: not used now (Lukas, 2026-12-02: "only transmission").
  The earlier Kerr + Faraday recipes are in this branch's history (0dd9ffc) if
  it comes back.
- **RT** (reflection/transmission spectra on the Standa stage): waits for a
  Standa module.
- **Temperature**: `ls331` is not in the recipes (the old MO4 did not record
  it). Its live temperature can be added as a detector, or the snapshot at
  the start is enough.

## 7. Open questions for Lukas

1. **Intensity monitor** -- ANSWERED on the rig 2026-12-03: SR830 AUX IN 1
   (`sr830_T.aux1`) is the monitor, -0.228 V with light, -0.0085 V dark
   (negative -- see choice 5).
2. **SR830 reference** -- ANSWERED on the rig 2026-12-03: `sr830_T`'s REF IN
   measures 50065.8 Hz, so it gets PEM T's 1f output; harmonic 2 is right and
   2f ~ 100.13 kHz is below the SR830's 102 kHz. PEM T runs at ~50.07 kHz
   (PEM R at ~50.05 kHz, for the record).
3. **SR830 sensitivity / Signaloc gain**: one setting that does not overload
   on GGG at Bmax and on the film, and still resolves both? (Signaloc gain
   0 dB set now; SR830 sensitivity left as found and recorded in the snapshot
   -- should the recipe set it?) FOUND on the rig 2026-12-03:
   - `sr830_T`'s input cable was off at first (hence readings of exactly 0).
     Connected, it sees the 2f signal: R ~ 6.5 mV at 550 nm, line 1 at 30 %;
     0.79 mV at 10 % (AUX1 -34 mV); 61 uV at 3 % (AUX1 -10 mV); 0 with RF off.
   - At 30 % the SR830 goes into INPUT overload (status bit 0), already at
     1 V full scale, so no SR830 setting fixes it: the input level itself is
     too high (the receiver output at full light, possibly the SuperK pulse
     train). Fine at 10 %; the limit lies between 10 and 30 %. `signaloc_T`
     does not overload at 30 % (X ~ 4.6 mV).
   - DECIDED (Lukas, 2026-12-03): the recipes fix `superk.amplitude_1` at
     10 %, no receiver change. At 10 % (550 nm): `sr830_T` R ~ 0.79 mV, no
     overload; AUX IN 1 ~ -34 mV; `signaloc_T` X ~ 0.58 mV.
   - DECIDED (Lukas, 2026-12-03): the recipes do NOT set the SR830
     sensitivity (nor run auto gain) -- "the signals will change with actual
     samples", so he sets the lock-ins by hand for each sample. The snapshot
     in the data file records what was used; X/Y are in volts at any range.
     Since 25205c3 the sr830 module re-reads the front panel (every 5 s when
     idle, and before every get_config), so a hand change is in the file's
     `snapshot_sr830_*` too. Note: the recipes still SET the SR830's time
     constant (100 ms) and slope, and the Signaloc's gain / time constant /
     reference (it cannot report them) -- a hand change of those is
     overwritten when the scan starts. That is intended (Lukas, 2026-12-03:
     "the scan always wins"): what a scan sets stays in the scan; change it
     in the recipe, not on the front panel.
4. **Time constants**: Signaloc 64 ms, SR830 100 ms / 12 dB/oct set now.
5. **Wavelengths**: range and step (default 500-800 nm in 20 nm). Above the gap
   too (830-1400 nm)?
6. **Field**: Bmax, Bsat and the point counts (defaults = the old MO4's:
   2 / 1 A, 11 + 3). Enough to saturate LuBiIG out of plane in the small GMW?
   (The old MCD went to 4.9 / 3.9 A, 121 points.) Is +-4.9 a real limit?
7. **Kepco mode**: CURRENT mode (then `kepco_analog.current`, 1 A/V) or VOLTAGE mode
   (then `kepco_analog.voltage`)? And the GMW's mT per A for the analysis.
8. **Ramp rate** (2 A/s set; module default 0.5 A/s) and whether the coil needs
   an extra wait after each step.
9. **Back to 0 between wavelengths** (the old program did): needed for coil
   heating, or is staying at +Bmax better?
10. **Loops**: one per wavelength in the spectrum (like the old program), 3 in
    the loop file -- kept separately in the file (now) or averaged?
11. **Dark**: 1 s off / 1 s on right? Once per wavelength (now)?
12. **Laser emission at the end** of a scan: leave on (now) or switch off?
    And is switching it ON from the before_scan routine wanted?
13. **Instance names on the MO PC** -- CONFIRMED on the rig 2026-12-03. The
    transmission set is `pem100_T` (PEM T) + `signaloc_T` + `sr830_T` (GPIB 8,
    the old "Lock-In 4" = MO4's "Faraday 100k"); `superk` and `kepco_analog`
    match too. How it was checked, with the services stopped:
    - a queries-only probe through the modules' own drivers (PEM read-back,
      one Signaloc reading, SR830 `*IDN?` / `OUTP? 3` / `FREQ?`);
    - the reference frequencies pair the lock-ins with the PEMs: `signaloc_R`
      50052.95 Hz + `sr830_R` 50054.3 Hz (PEM R), `signaloc_T` 50069.95 Hz +
      `sr830_T` 50065.8 Hz (PEM T);
    - Lukas then disconnected the transmission devices, and exactly
      `pem100_T`, `signaloc_T` and `sr830_T` stopped answering.
    (The old program's COM numbers could not decide the Signaloc: every COM
    number has changed on the MO PC.) In the dark, `signaloc_T.dc` read
    -9.5 mV -- the offset the dark record is there for.
    Lukas then named the instances by arm (2026-12-03): `pem100_R` / `_T`,
    `signaloc_R` / `_T`, `sr830_R` / `_T` (the `_T` lock-ins were `signaloc_2`
    and `sr830_2` before); the recipes use the `_T` names.

## 8. Checking the recipes

- Offline (no services): `uv run pytest -q tests/test_mo_recipes.py` in
  scan-core. It validates every rig recipe against a snapshot of the modules'
  describe in `scan-core/tests/data/mo_describe.json`, and pins the field
  points, the zip, the lock-in settings, the dark routine and the safe end.
- Against the modules themselves: `uv run python run_mo_check.py` in
  scan-core starts superk, PEM T, the Signaloc, the SR830 and kepco (analog)
  in simulation on scratch ports 27000-27013 and validates; `--run` also runs
  a short copy of each (2 wavelengths / 2 loops); `--save-describe` refreshes
  the test's snapshot after a module's describe changes. Set
  `AALTOFLOW_ROOT` to start the modules from another checkout.
- On the MO PC: load the file in the Scan tab with the modules running; the
  builder validates against the live services (instance names included).
