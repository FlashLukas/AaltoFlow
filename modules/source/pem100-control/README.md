# pem100-control -- Photoelastic modulator (PEM-100)

Created 2026-12-01 by `tools/new_module.py` from the `smb` template. **Until you
replace its insides it is still the smb instrument under a new name.**

Ports 5639 / 5640.

```powershell
cd modules\source\pem100-control
uv sync --extra gui
uv run pytest -q
uv run scripts/run_service.py
uv run scripts/run_gui.py --connect localhost
```
