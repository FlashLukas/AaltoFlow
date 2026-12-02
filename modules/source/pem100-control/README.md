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

## Follow laser

A PEM's retardation is right only at the wavelength it is set to. With
**Follow** on (Settings > Follow laser, the `follow` control, or
`[follow] enabled = true` in `pem100.ini`), the PEM sets its own wavelength to
the laser's whenever the laser changes: it listens to the source module's
status with the suite's generic follower (`follow.py`, the same one hf2 uses).
The default source is `superk.wavelength_nm.0` = the SuperK's line 1, formula
`x`; the source's address comes from Mission Control (start the PEM from
there), or give `endpoint = host:cmd_port:pub_port`. A wavelength set by hand
stays until the laser changes again; a laser wavelength outside this PEM's
limits is not followed (one warning). Status: `follow_laser_nm`, `follow_ok`
(the PEM is there, confirmed and settled), `follow_error`.

**Following is for the panel and manual work. A scan does NOT wait for it.**
On the MO PC the PEM is there and settled about 1-1.5 s after the laser
(measured: 1.0 / 1.5 s, incl. the 0.5 s settle), while a scan that steps only
the laser waits only for the laser -- so it could measure with the PEM still
at the old wavelength. **In a scan, put the laser and the PEM wavelengths on
one zip axis** (`superk.wavelength_1`, `pem100.wavelength`,
`pem100_T.wavelength`): then the scan waits for each PEM's own settle at every
point. Leaving Follow on during such a scan is harmless: the follower skips a
wavelength the PEM is already set to.

## Hardware notes

RS-232, 2400 baud, 8N1, no handshake, straight cable (not null-modem).
Commands end in CR, replies in LF CR `*`. `W:nnnnnn` (0.1 nm, six digits),
`R:nnnn` (thousandths of a wave), `I:0` / `I:1`; `W` / `R` read back. Taken
from the lab's old Python driver. On the MO PC's two controllers
(2026-12-02): `W`, `R` and `W:` / `R:` work as described; `I` is not a query
(the inhibit state cannot be read back); the FIRST command after the port
opens can be answered `?` (stray characters in the controller's line -- the
driver sends an empty line first and retries a `?` once).

**Retardation the head cannot reach.** The maximum retardation falls with
the wavelength. Measured on PEM R: at 1400 nm, 0.383 waves is held but 0.5 and
1.0 waves are silently NOT applied (no `?`; the controller keeps its old
value); at 800 nm, 0.3 and 0.4 waves work. The service reads every set back,
so an unreachable value ends as a **fault** after `set_attempts` tries ("not
confirmed: the controller reads back 0.383") -- a scan pauses on it instead of
measuring at the wrong retardation. Everything not checked yet is marked
`# VERIFY` in `src/pem100/backends/hinds_serial.py`.
