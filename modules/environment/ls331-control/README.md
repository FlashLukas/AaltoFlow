# ls331-control -- Temperature controller

Created 2026-12-02 by `tools/new_module.py` from the `tc200` template. **Until you
replace its insides it is still the tc200 instrument under a new name.**

Ports 5643 / 5644.

```powershell
cd modules\environment\ls331-control
uv sync --extra gui
uv run pytest -q
uv run scripts/run_service.py
uv run scripts/run_gui.py --connect localhost
```
