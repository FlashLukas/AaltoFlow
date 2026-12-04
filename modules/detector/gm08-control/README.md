# gm08-control -- Hirst GM08 gaussmeter (reads; sets only the range)

The Hirst Magnetic Instruments GM08 hand-held gaussmeter with a Hall probe,
on USB. Every field on the wire is in **mT**, whatever unit the meter's own
display is set to.

**Reads the meter; the one thing it changes is the range.** The module
reads the meter's range, units, mode and probe and shows them. Units and mode
are set on the GM08's keys -- the panel and the data follow within a few
seconds (and immediately before every acquisition). The range can also be set
from here (front panel "Set range", `set_range`, the `range_set` control in
`describe`): auto, or 0 (coarsest) .. 3 (finest). Every other setter of the
meter is refused in the driver before it reaches USB. The other settings are
this module's own: how many readings an acquisition averages, how long it
waits first, the zero offsets and the field factor.

Ports 5661 / 5662.

```powershell
cd modules\detector\gm08-control
uv sync --extra gui --extra real
uv run pytest -q
uv run scripts/list_devices.py                # is the meter there? (sends nothing)
uv run scripts/run_service.py --real          # the real meter
uv run scripts/run_gui.py --connect localhost
uv run scripts/run_gui.py                     # simulator, no hardware
uv run scripts/gm08_console.py field          # one reading from a running service
```

## How it talks to the meter

The GM08's USB port is a Microchip PIC16C745 with Microchip's HID firmware:
Windows sees a **HID device 04D8:0002**, product
"Pic16C745/765 USB Support Firmware, Ver. 2.00" -- no COM port, no VISA, no
driver to install. `backends/gm08.py` talks to it through Windows' own
`hid.dll` with ctypes (no extra package). The protocol and the conversion
tables come from the GPL Hirst driver (sourceforge.net/projects/gm05).

04D8:0002 is Microchip's *generic* id: the backend and the probe also check
the USB product string (`hardware.product_match`).

The bytes the module sends are queries (attention, reading, range, units,
mode, probe, firmware) -- `_SENDABLE` in `backends/gm08.py` -- and one setter:
set range, as the driver's gm0_setrange sends it (attention, a report with
command 12, then a report with the range + 128; auto = 4). `_SETTERS` allows
exactly those five (command, data) pairs. Anything else is refused before it
reaches USB -- above all EEPROM write (7) and the simulated "off" key (14).

## What a reading is

| key | meaning |
| --- | --- |
| `field_mT` | the latest reading in mT, whatever the mode: (meter - zero offset) x the field factor |
| `measured_field_mT` | the same, but only in DC mode and when valid (NaN otherwise) -- the field-source key |
| `meter_field_mT` | what the meter itself reads, in mT, WITHOUT offset and factor |
| `field_factor` | the field factor in use (below) |
| `field_offset_mT`, `offsets_mT` | the zero offset subtracted from this reading; all four (ranges 0..3) |
| `value`, `unit` | the number as the meter's display shows it |
| `raw`, `range`, `resolution_mT` | the count, the range 0..3, what one count is worth |
| `quantity` | "DC field", "AC field", "DC peak field", "held reading", ... |
| `flag` | "overload" when the count is pinned at +-32767 |

One reading is 8 USB round trips, ~0.27 s, so the meter is polled at
2.5 Hz (`hardware.poll_hz`).

## Field factor (probe off the magnet's centre)

When the probe cannot sit where the sample is, set **Settings > Calibration >
field_factor**. Every field the module reports (live value, scan samples, the
plot, `measured_field_mT` for a field source) is then the meter's reading x
the factor. To find it: same magnet current, read the field at the sample
position and at the probe's working position; factor = sample / probe. 1 =
report what the meter reads. The meter's own display is not changed (the
factor is applied in this module only), and the panel says in orange when a factor
is active, with the meter's own reading next to it. A positive factor from
0.01 to 100 (`limits.field_factor_*`); anything else is refused and the old
factor kept. A factor changed during an acquisition flags that sample
"settings changed".

## Zero offset (one per range)

    field = (meter reading - offset of the reading's range) x field_factor

The meter's zero can differ per range (readings near zero field on
2026-12-03: -1, 0.2, 0.06, 0.34 mT on ranges 0..3), and in auto the meter
changes range by itself, so there are four offsets,
`calibration.offset_range0_mT` .. `offset_range3_mT`, and each reading gets
the one of the range it was taken on. To take one: put the probe in the
zero-field chamber, set the range on the front panel, then **Settings >
Calibration > Acquire offset now** (or `offset` in the console,
`acquire_offset` on the wire). It averages `offset_readings` readings (10,
~3 s) and stores the mean for that range at once -- no Apply needed. If the
range changes meanwhile (auto stepping), the count starts again on the new
range; an overload or a mean beyond `limits.offset_max_mT` (50 mT: the
probe is not in zero field) leaves the offsets unchanged. Repeat for every
range you use. Only DC and DC-peak readings are corrected (an AC reading has
no DC zero). This is the module's own correction: the meter's null and
auto-zero keys are never pressed from here, and its display is not changed.

The service loads `gm08.ini` from this folder (or `--config <file>`) and
saves it when Settings are applied or an offset is taken, so factor and
offsets survive a restart. The
file is this PC's lab setting and is not tracked by git.

## Range setting, as verified on the meter (2026-12-03)

Ranges 0..3 switch and read back. With the transverse probe they measure up
to 3 T, 300 mT, 30 mT and 3 mT (1 count = 1 mT, 0.1 mT, 0.01 mT, 1 uT): 3000
counts each, so the module shows a range's span as 3000 x one count
(`full_scale_mT`, the "Measuring range" indicator, the panel's Range row). Auto sets bit 2 of the range byte; the meter then
starts on range 0 and steps to the finest range that fits within ~3 s --
readings in between are correct but coarser, so after switching to auto
give a scan's `acquisition.settle_s` 3 s or more. Leaving auto shows in the
read-back after up to ~0.5 s (a scan waits for that echo by itself).

## Still to verify on the meter (# VERIFY in the code)

- the displayed value matches `value` / `unit` (raw 10, range 1, T -> 1.0 mT
  was read on 2026-12-03);
- how an over-range reading looks (assumed: the count pinned at +-32767);
- `acquisition.settle_s` (0.5 s) against a field step.
