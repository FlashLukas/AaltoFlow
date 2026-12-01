# pem100-control -- Photoelastic modulator (PEM-100)

Control service + GUI for the **Hinds Instruments PEM-100** photoelastic
modulator controller, over RS-232. Part of the AaltoFlow suite; ports
**5639 / 5640**.

![PEM-100 front panel](../../../front-panels/pem100.png)

## What it controls

| knob | unit | wire verb | notes |
|---|---|---|---|
| wavelength | nm (0.1 nm steps) | `set_wavelength{wavelength_nm}` | the wavelength the controller computes the retardation for; scannable (zip it with the laser) |
| retardation | waves (0.001 steps) | `set_retardation{retardation_waves}` | 0.25 = quarter wave; **0.383 waves (2.405 rad, J0 = 0)** is the usual MOKE setting |
| inhibit | bool | `set_inhibit{inhibited}` | true = modulation stopped |

Status: `wavelength_nm`, `retardation_waves`, `retardation_rad`, `inhibited`
(read back from the controller), the targets `wavelength_target_nm` /
`retardation_target_waves` / `inhibit_target`, `busy`, `connected`,
`inhibit_readable`, `hw_error`, `fault`.

**A set is confirmed, not assumed.** The reply means "accepted"; one worker
thread owns the slow 2400-baud line, writes the value, reads it back, waits
`hardware.settle_s` for the PEM's amplitude servo, and only then clears
`busy`. A scan waits for "target == mine and not busy" (describe:
`adopt_then_flag`). A value outside `[limits]` is **refused** with an error,
not clamped. A failed read keeps the last good values and sets `hw_error`; a
set that could not be confirmed sets `fault`.

**Adopt on start:** the service reads the controller and changes nothing. A
stop changes nothing either (a modulating PEM is harmless).

## Run

```powershell
cd modules\source\pem100-control
uv sync --extra gui --extra real          # `real` = pyserial, for --real
uv run pytest -q
uv run scripts/run_service.py                          # simulated controller
uv run scripts/run_service.py --real --port COM4       # the real PEM-100
uv run scripts/run_gui.py --connect localhost
uv run scripts/pem100_console.py wl 632.8
```

## Two PEMs (Kerr and Faraday arms)

One module, two **instances** (Mission Control: the `+` on the card, docs
section 4g). Give each its own ports and its own settings file, e.g.
`kerr.ini` / `faraday.ini` in this folder with `[hardware] port = COM3` and
`COM4`; the service takes `--config`. The COM port is the controller's
physical address: two services pointed at the same port are refused (hwlock,
exit code 4).

## Hardware notes

RS-232, 2400 baud, 8N1, no handshake, straight cable (not null-modem).
Commands end in CR, replies in LF CR `*`. `W:nnnnnn` (0.1 nm, six digits),
`R:nnnn` (thousandths of a wave), `I:0` / `I:1`; `W` / `R` read back. Taken
from the lab's old Python driver; **not yet run on the instrument** -- every
unverified exchange in `src/pem100/backends/hinds_serial.py` is marked
`# VERIFY`.
