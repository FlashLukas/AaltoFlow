# gm08-control -- Hirst GM08 gaussmeter (read-only)

The Hirst Magnetic Instruments GM08 hand-held gaussmeter with a Hall probe,
on USB. Every field on the wire is in **mT**, whatever unit the meter's own
display is set to.

**Read-only by design.** The module reads the meter's range, units, mode and
probe and shows them; it never changes them. Set those on the GM08's keys --
the panel and the data follow within a few seconds (and immediately before
every acquisition). The only settings here are this module's own: how many
readings an acquisition averages and how long it waits first.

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

The only bytes the module sends are queries (attention, reading, range,
units, mode, probe, firmware); `_SENDABLE` in `backends/gm08.py` is the
whole list and anything else is refused before it reaches USB.

## What a reading is

| key | meaning |
| --- | --- |
| `field_mT` | the latest reading in mT, whatever the mode |
| `measured_field_mT` | the same, but only in DC mode and when valid (NaN otherwise) -- the field-source key |
| `value`, `unit` | the number as the meter's display shows it |
| `raw`, `range`, `resolution_mT` | the count, the range 0..3, what one count is worth |
| `quantity` | "DC field", "AC field", "DC peak field", "held reading", ... |
| `flag` | "overload" when the count is pinned at +-32767 |

One reading is 8 USB round trips, ~0.27 s, so the meter is polled at
2.5 Hz (`hardware.poll_hz`).

## Still to verify on the meter (# VERIFY in the code)

- the displayed value matches `value` / `unit` (raw 10, range 1, T -> 1.0 mT
  was read on 2026-12-03);
- the auto-range bit (bit 2 of the range byte);
- how an over-range reading looks (assumed: the count pinned at +-32767);
- `acquisition.settle_s` (0.5 s) against a field step.
