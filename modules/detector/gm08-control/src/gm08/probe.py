"""Which Hirst GM08 gaussmeters can this PC see? -- for Mission Control's
"Instruments on this PC" (module.toml [hardware] probe = "scripts/probe.py").

THE RULE: a probe only LISTS. It asks Windows for the HID devices with the
GM08's USB ids and reads each one's USB product string with a "query only"
handle (backends/gm08.py list_products): no report is sent, so the meter's
firmware never sees anything.

The address of a row is what run_service.py --device takes and what the
backend claims in hwlock: "HID::04D8:0002". The GM08 has no serial number, so
the ids ARE the address (one GM08 per PC).

04D8:0002 is Microchip's generic HID id: another gadget built on the same
chip can carry it. A device whose product string does not look like the
GM08's firmware is listed with "other": true (never offered to gm08).
"""

from __future__ import annotations

from . import hwlock
from .config import Hardware

MODULE = "gm08"
HELD = "held by the running gm08 service"


def probe() -> dict:
    """{"devices": [...], "note": "..."} -- never raises."""
    hw = Hardware()
    devices, notes = [], []
    try:
        from .backends.gm08 import hid_address, list_products
        address = hid_address(hw.vid, hw.pid)
        for _path, product in list_products(hw.vid, hw.pid):
            looks_right = hw.product_match.lower() in product.lower()
            row = {"address": address,
                   "identity": "Hirst GM08 gaussmeter" if looks_right
                               else f"HID device {hw.vid:04X}:{hw.pid:04X}",
                   "detail": f"USB HID, product '{product or 'unknown'}'"}
            if not looks_right:
                row["other"] = True
                row["detail"] += " (not the GM08's firmware string)"
            devices.append(row)
    except Exception as exc:                   # not Windows, no hid.dll, ...
        notes.append(f"HID listing failed: {type(exc).__name__}: {exc}")
    try:
        for info in hwlock.held():
            a = str(info.get("address", ""))
            if info.get("module") != MODULE or not a:
                continue
            mine = [d for d in devices if d["address"].upper() == a.upper()]
            for d in mine:
                d["detail"] += "; " + HELD
            if not mine:
                devices.append({"address": a, "identity": "Hirst GM08 gaussmeter",
                                "detail": HELD})
    except Exception:
        pass
    if not devices and not notes:
        notes.append(f"no USB HID device {hw.vid:04X}:{hw.pid:04X}: is the GM08 "
                     "plugged in and switched on?")
    # ASCII only (gotcha #14): a product string could carry anything
    for d in devices:
        d["detail"] = d["detail"].encode("ascii", "replace").decode("ascii")
    return {"devices": devices, "note": "; ".join(notes)}
