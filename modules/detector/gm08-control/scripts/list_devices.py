"""List the Hirst GM08 gaussmeters this PC can see.

    uv run scripts/list_devices.py

The first thing to run on a new PC. It needs no service and sends NOTHING to
the meter: it asks Windows for the USB HID devices with the GM08's ids
(04D8:0002) and prints each one's USB product string. The GM08 says
"Pic16C745/765 USB Support Firmware, Ver. 2.00" (its USB chip's firmware).

Output is ASCII (gotcha #14).
"""

from __future__ import annotations

import os
import sys

_SRC = os.path.join(os.path.dirname(__file__), "..", "src")
if os.path.isdir(_SRC):
    sys.path.insert(0, os.path.abspath(_SRC))

from gm08.config import Hardware


def main() -> int:
    from gm08.backends.gm08 import hid_address, list_products
    hw = Hardware()
    try:
        found = list_products(hw.vid, hw.pid)
    except Exception as exc:
        print(f"cannot list HID devices: {type(exc).__name__}: {exc}")
        return 1
    if not found:
        print(f"no USB HID device {hw.vid:04X}:{hw.pid:04X}: is the GM08 plugged in "
              "and switched on?")
        return 1
    for path, product in found:
        tag = ("   <-- GM08" if hw.product_match.lower() in product.lower()
               else "   (same ids, but not the GM08's firmware string)")
        name = product.encode("ascii", "replace").decode("ascii")
        print(f"{hid_address(hw.vid, hw.pid)}  '{name}'{tag}")
        print("    " + path.encode("ascii", "replace").decode("ascii"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
