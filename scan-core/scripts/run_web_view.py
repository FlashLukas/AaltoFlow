"""Start the WEB VIEW: the scan server of this PC in a browser.

    python scripts/run_web_view.py                 # http://localhost:8650
    python scripts/run_web_view.py --connect lab2  # the scan server of another PC

It listens on this PC only; from a phone or another PC it is reached through
SSH. Mission Control starts it from its "Web view" card. What it shows, what
its buttons may do and why: scan_core/web_view.py.

Exit code 2 = the port is taken (another web view is running).
"""

from __future__ import annotations

import sys
from pathlib import Path

# run straight from a checkout: scan-core's root holds the scan_core package
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scan_core.web_view import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
