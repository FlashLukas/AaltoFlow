# ueye-control -- uEye camera

Created 2026-12-02 by `tools/new_module.py` from the `ccs200` template. **Until you
replace its insides it is still the ccs200 instrument under a new name.**

Ports 5645 / 5646.

```powershell
cd modules\imaging\ueye-control
uv sync --extra gui
uv run pytest -q
uv run scripts/run_service.py
uv run scripts/run_gui.py --connect localhost
```
