"""Hardware backends: the interface (base), the simulator (sim) and the real
IDS uEye (ueye). Only `ueye` touches the vendor library (pyueye /
ueye_api_64.dll), and only inside `open()`, so the package imports on a PC
without it."""


def real_backend(cfg):
    """The real backend -- ONE place, so the service and the GUI's --real can
    never disagree about it. The import stays inside."""
    from .ueye import UeyeCamera
    h = cfg.hardware
    return UeyeCamera(camera_id=h.camera_id, serial=h.serial, color=h.color,
                      pixel_clock_mhz=h.pixel_clock_MHz)
