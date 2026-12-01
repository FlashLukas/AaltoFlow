# signaloc-control -- Lock-in (Signaloc 2100)

Created 2026-12-01 by `tools/new_module.py` from the `sr830` template. **Until you
replace its insides it is still the sr830 instrument under a new name.**

Ports 5641 / 5642.

```powershell
cd modules\detector\signaloc-control
uv sync --extra gui
uv run pytest -q
uv run scripts/run_service.py
uv run scripts/run_gui.py --connect localhost
```
