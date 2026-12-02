"""The REAL camera: an IDS uEye (UI-124x and other USB 2 / USB 3 uEye models)
through IDS's uEye API, via the `pyueye` package.

What a PC needs for --real:
  * the IDS Software Suite (uEye driver) -- it installs ueye_api_64.dll and the
    USB driver. With it, Device Manager shows "IDS Imaging camera"; the
    UI-124x reports USB 1409:1240.
  * `pyueye` (pip; extra `real`: uv sync --extra gui --extra real). It is a
    thin ctypes wrapper around ueye_api_64.dll: every `ueye.is_X` below is the
    C function `is_X` of the uEye API manual.
  * IDS uEye Cockpit CLOSED: a uEye can be opened by one program at a time.

This is the ONLY file that touches the vendor library, and it imports it
inside `open()`, so the package imports on any PC.

Every call into the library is marked # VERIFY: none has run on a camera yet
(written 2026-12-02 from the uEye API manual and pyueye's examples).

What open() WRITES (unavoidable, all # VERIFY):
  * is_InitCamera -- opening a uEye starts a driver session; the API manual
    says the camera's parameters are set to the DRIVER DEFAULTS at init (a
    uEye keeps no settings of its own unless a parameter set is loaded from
    its EEPROM). So "adopt" means adopting the defaults of that session.
  * is_SetColorMode -- the pixel format the driver delivers (MONO8 / RGB8).
  * is_AllocImageMem + is_SetImageMem -- the PC-side buffer a frame lands in.
  * is_PixelClock(SET) -- ONLY when hardware.pixel_clock_MHz > 0 (default 0 =
    keep the driver default). Found on the MO PC (2026-12-02, UI124xSE-C behind
    a USB hub): at the default 24 MHz EVERY is_FreezeVideo failed with 178
    (IS_TRANSFER_ERROR, missed images) -- the link could not carry the frame
    that fast; at 7 MHz grabs worked. It is set FIRST, right after init,
    because the pixel clock sets the frame-rate range and with it the exposure
    range; the brain reads (adopts) those only after open().
No exposure, gain or frame rate is written at open.
"""

from __future__ import annotations

import ctypes

import numpy as np

from .. import hwlock

MODULE = "ueye"                   # the name other services see while we hold the camera

IS_SUCCESS = 0
IS_TRANSFER_ERROR = 178
# a few return codes worth a word (uEye API manual, "Return values"). The
# numbers were checked against pyueye 4.96.952's constants on 2026-12-02 (the
# first table had 125 / 159 wrong: those are INVALID_PARAMETER and
# INVALID_BUFFER_SIZE); 178 seen on the MO PC.
_ERRORS = {
    -1: "IS_NO_SUCCESS (general error)",
    1: "IS_INVALID_CAMERA_HANDLE",
    3: "IS_CANT_OPEN_DEVICE (in use by another program, e.g. uEye Cockpit?)",
    122: "IS_TIMED_OUT (no frame in time)",
    125: "IS_INVALID_PARAMETER",
    159: "IS_INVALID_BUFFER_SIZE",
    IS_TRANSFER_ERROR: ("IS_TRANSFER_ERROR (transfer error: the USB link cannot carry this "
                        "pixel clock -- lower hardware.pixel_clock_MHz (e.g. 7) or plug "
                        "the camera directly into the PC)"),
}

# IS_COLORMODE_* in SENSORINFO.nColorMode (VERIFY)
COLORMODE_MONOCHROME = 1


def camera_address(serial) -> str:
    """Lock address of one camera, from its serial number -- the SAME spelling
    as camera-control's (`CAMERA::<serial>`), so this module and the big
    camera module cannot both open one camera."""
    s = str(serial).strip()
    if not s:
        raise RuntimeError("the camera reported no serial number; cannot claim it")
    return f"CAMERA::{s}"


def import_pyueye():
    """`from pyueye import ueye`, without its import noise.

    Found on the MO PC (2026-12-02, Python 3.14, pyueye 4.96.952): importing
    pyueye prints dozens of SyntaxWarnings (invalid escape sequences in its
    docstrings). They are harmless but land in the launcher log, so they are
    silenced here -- for this import only."""
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        warnings.simplefilter("ignore", DeprecationWarning)
        from pyueye import ueye
    return ueye


def list_cameras(ue=None) -> list[dict]:
    """Every uEye camera the driver sees, WITHOUT opening any (is_GetCameraList
    only reads the driver's list): [{"camera_id", "device_id", "serial",
    "model", "in_use"}]. `ue` = the pyueye.ueye module (imported here if None).
    Used by open() and by scripts/probe.py."""
    if ue is None:
        ue = import_pyueye()                            # lazy, like open()
    n = ue.INT()
    _check(ue.is_GetNumberOfCameras(n), "is_GetNumberOfCameras")               # VERIFY
    count = int(n.value)
    if count < 1:
        return []

    # The C struct holds `count` entries; pyueye builds one that size with
    # its UEYE_CAMERA_LIST(uci=...) factory (checked in pyueye 4.96.952's
    # source; VERIFY on a camera).
    lst = ue.UEYE_CAMERA_LIST(uci=(ue.UEYE_CAMERA_INFO * count))
    lst.dwCount = count
    _check(ue.is_GetCameraList(lst), "is_GetCameraList")                       # VERIFY
    # pyueye's factory class deletes itself from ctypes' pointer-type cache in
    # __del__, which Python 3.14 no longer allows ("Exception ignored ...
    # AttributeError: __delitem__" at exit, seen on the MO PC). The class is
    # made fresh for this call, so switching its __del__ off touches nothing else.
    try:
        type(lst).__del__ = lambda self: None
    except Exception:
        pass
    return [{"camera_id": int(c.dwCameraID), "device_id": int(c.dwDeviceID),
             "serial": _text(c.SerNo), "model": _text(c.Model),
             "in_use": bool(c.dwInUse)} for c in lst.uci[:min(int(lst.dwCount), count)]]


def _check(ret, what: str) -> None:
    r = int(ret)
    if r != IS_SUCCESS:
        raise UeyeError(f"{what} failed: {_ERRORS.get(r, f'error code {r}')}")


class UeyeError(RuntimeError):
    """A uEye API call returned something other than IS_SUCCESS."""


def _text(v) -> str:
    """A char[] field from a uEye struct -> str (pyueye hands back bytes)."""
    if isinstance(v, (bytes, bytearray)):
        return v.split(b"\0", 1)[0].decode("ascii", "replace").strip()
    return str(getattr(v, "value", v)).strip()


def _byte(v) -> int:
    """A single `char` field (SENSORINFO.nColorMode) -> int.

    pyueye hands such a field back as its own c_char OBJECT whose .value is
    bytes (b'\\x02' for a Bayer colour sensor). Seen on the MO PC's UI124xSE-C
    (2026-12-02): int(b'\\x02') raised and the service could not start, so
    unwrap .value FIRST, then take the byte."""
    v = getattr(v, "value", v)
    if isinstance(v, (bytes, bytearray)):
        return v[0] if v else 0
    return int(v)


class UeyeCamera:
    simulated = False

    def __init__(self, camera_id: int = 0, serial: str = "", color: str = "auto",
                 pixel_clock_mhz: float = 0.0):
        self.camera_id = int(camera_id)
        self.serial = str(serial or "").strip()
        self.color = str(color or "auto").lower()
        self.pixel_clock_request = float(pixel_clock_mhz or 0.0)   # 0 = leave it
        # messages for the brain to pass on as warn events after open()
        # (a backend has no event channel of its own)
        self.open_warnings: list[str] = []
        self._ue = None                 # the pyueye.ueye module, once opened
        self._h = None                  # the camera handle (HIDS)
        self._mem = None                # (pointer, id) of the image memory
        self._lock: hwlock.HardwareLock | None = None
        self._info: dict = {}
        self._bpp = 8
        self._pitch = 0

    # ---- lifecycle ---------------------------------------------------------
    def open(self) -> None:
        ueye = import_pyueye()                     # lazy: only here, only for --real
        self._ue = ueye
        found = self._find()                       # reads the camera list: no session yet
        # 1. claim FIRST: a refused claim leaves the camera untouched (gotcha #37)
        self._lock = hwlock.claim(camera_address(found["serial"]), MODULE)
        try:
            # 2. open the session on the device we found (device id, not the
            #    user-settable camera id, so serial selection is exact)
            h = ueye.HIDS(found["device_id"] | ueye.IS_USE_DEVICE_ID)   # VERIFY
            self._check(ueye.is_InitCamera(h, None), "is_InitCamera")    # VERIFY
            self._h = h
            self.open_warnings = []
            # 3. pixel clock FIRST (only if asked): it sets the frame-rate and
            #    exposure ranges, which the brain reads after open()
            if self.pixel_clock_request > 0:
                self._set_pixel_clock(self.pixel_clock_request)
            sinfo = ueye.SENSORINFO()
            self._check(ueye.is_GetSensorInfo(h, sinfo), "is_GetSensorInfo")   # VERIFY
            width, height = int(sinfo.nMaxWidth), int(sinfo.nMaxHeight)
            is_color = _byte(sinfo.nColorMode) != COLORMODE_MONOCHROME
            rgb = (self.color == "rgb") or (self.color == "auto" and is_color)
            # 4. the two writes a uEye needs before it can deliver a frame
            mode = ueye.IS_CM_RGB8_PACKED if rgb else ueye.IS_CM_MONO8          # VERIFY
            self._check(ueye.is_SetColorMode(h, mode), "is_SetColorMode")       # VERIFY
            self._bpp = 24 if rgb else 8
            mem, mem_id = ueye.c_mem_p(), ueye.INT()
            self._check(ueye.is_AllocImageMem(h, width, height, self._bpp, mem, mem_id),
                        "is_AllocImageMem")                                     # VERIFY
            self._mem = (mem, mem_id)
            self._check(ueye.is_SetImageMem(h, mem, mem_id), "is_SetImageMem")  # VERIFY
            pitch = ueye.INT()
            self._check(ueye.is_InquireImageMem(h, mem, mem_id, ueye.INT(), ueye.INT(),
                                                ueye.INT(), pitch),
                        "is_InquireImageMem")                                   # VERIFY
            self._pitch = int(pitch.value)
            self._info = {"model": found["model"], "serial": found["serial"],
                          "width": width, "height": height, "color": bool(rgb),
                          "sensor": _text(sinfo.strSensorName)}
        except BaseException:
            # never opened it properly: close what we did open, release the claim
            self._teardown()
            raise

    def _find(self) -> dict:
        """The camera to open, from is_GetCameraList: by serial if one is
        configured, else by camera id (0 = the first one)."""
        cams = list_cameras(self._ue)
        if not cams:
            raise UeyeError("no uEye camera found: is it plugged in and the IDS "
                            "Software Suite (uEye driver) installed?")
        if self.serial:
            pick = [c for c in cams if c["serial"] == self.serial]
            what = f"serial {self.serial}"
        elif self.camera_id:
            pick = [c for c in cams if c["camera_id"] == self.camera_id]
            what = f"camera id {self.camera_id}"
        else:
            pick, what = cams[:1], "any"
        if not pick:
            seen = ", ".join(f"{c['model']} S/N {c['serial']} (id {c['camera_id']})" for c in cams)
            raise UeyeError(f"no uEye camera with {what}; found: {seen or 'none'}")
        return pick[0]

    def close(self) -> None:
        self._teardown()

    def _teardown(self) -> None:
        ue, h = self._ue, self._h
        try:
            if h is not None and ue is not None:
                if self._mem is not None:
                    try:
                        ue.is_FreeImageMem(h, *self._mem)                       # VERIFY
                    except Exception:
                        pass
                ue.is_ExitCamera(h)                                             # VERIFY
        finally:
            self._h, self._mem = None, None
            if self._lock is not None:
                # release even if closing failed: a stuck claim would block a restart
                self._lock.release()
                self._lock = None

    def info(self) -> dict:
        return dict(self._info)

    # ---- settings ----------------------------------------------------------
    def exposure_ms(self) -> float:
        ue = self._ue
        v = ue.DOUBLE()
        self._check(ue.is_Exposure(self._h, ue.IS_EXPOSURE_CMD_GET_EXPOSURE, v,
                                   ctypes.sizeof(v)), "is_Exposure(GET)")           # VERIFY
        return float(v.value)

    def exposure_range_ms(self):
        ue = self._ue
        rng = (ue.DOUBLE * 3)()                    # min, max, increment (ms)
        self._check(ue.is_Exposure(self._h, ue.IS_EXPOSURE_CMD_GET_EXPOSURE_RANGE, rng,
                                   ctypes.sizeof(rng)), "is_Exposure(GET_RANGE)")   # VERIFY
        return float(rng[0]), float(rng[1]), float(rng[2])

    def set_exposure_ms(self, ms: float) -> float:
        ue = self._ue
        v = ue.DOUBLE(float(ms))
        self._check(ue.is_Exposure(self._h, ue.IS_EXPOSURE_CMD_SET_EXPOSURE, v,
                                   ctypes.sizeof(v)), "is_Exposure(SET)")           # VERIFY
        return self.exposure_ms()                  # what the camera really took

    def gain(self) -> int:
        ue = self._ue
        # with IS_GET_MASTER_GAIN the RETURN value is the gain, not a status
        return int(ue.is_SetHardwareGain(self._h, ue.IS_GET_MASTER_GAIN,
                                         ue.IS_IGNORE_PARAMETER, ue.IS_IGNORE_PARAMETER,
                                         ue.IS_IGNORE_PARAMETER))               # VERIFY

    def set_gain(self, gain: int) -> int:
        ue = self._ue
        self._check(ue.is_SetHardwareGain(self._h, int(gain), ue.IS_IGNORE_PARAMETER,
                                          ue.IS_IGNORE_PARAMETER, ue.IS_IGNORE_PARAMETER),
                    "is_SetHardwareGain")                                       # VERIFY
        return self.gain()

    def frame_rate(self) -> float:
        ue = self._ue
        new = ue.DOUBLE()
        self._check(ue.is_SetFrameRate(self._h, ue.IS_GET_FRAMERATE, new),
                    "is_SetFrameRate(GET)")                                     # VERIFY
        return float(new.value)

    def frame_rate_range(self):
        ue = self._ue
        tmin, tmax, tinc = ue.DOUBLE(), ue.DOUBLE(), ue.DOUBLE()
        # frame TIMES in s: the fastest rate is 1 / the shortest time
        self._check(ue.is_GetFrameTimeRange(self._h, tmin, tmax, tinc),
                    "is_GetFrameTimeRange")                                     # VERIFY
        return 1.0 / float(tmax.value), 1.0 / float(tmin.value)

    def set_frame_rate(self, fps: float) -> float:
        ue = self._ue
        new = ue.DOUBLE()
        self._check(ue.is_SetFrameRate(self._h, ue.DOUBLE(float(fps)), new),
                    "is_SetFrameRate")                                          # VERIFY
        return float(new.value)

    def pixel_clock_mhz(self) -> float:
        ue = self._ue
        v = ue.UINT()
        self._check(ue.is_PixelClock(self._h, ue.IS_PIXELCLOCK_CMD_GET, v, ctypes.sizeof(v)),
                    "is_PixelClock(GET)")                                       # VERIFY
        return float(v.value)

    def pixel_clocks_mhz(self) -> list[int]:
        """The pixel clocks (MHz) this camera offers: its discrete LIST, or,
        when it reports none (number 0), every step of its RANGE. [] if the
        camera answers neither -- then a SET is tried as asked."""
        ue = self._ue
        try:
            n = ue.UINT()
            self._check(ue.is_PixelClock(self._h, ue.IS_PIXELCLOCK_CMD_GET_NUMBER, n,
                                         ctypes.sizeof(n)), "is_PixelClock(GET_NUMBER)")  # VERIFY
            count = int(n.value)
            if count > 0:
                lst = (ue.UINT * count)()
                self._check(ue.is_PixelClock(self._h, ue.IS_PIXELCLOCK_CMD_GET_LIST, lst,
                                             ctypes.sizeof(lst)),
                            "is_PixelClock(GET_LIST)")                          # VERIFY
                return sorted(int(v) for v in lst)
            rng = (ue.UINT * 3)()                  # min, max, increment (MHz)
            self._check(ue.is_PixelClock(self._h, ue.IS_PIXELCLOCK_CMD_GET_RANGE, rng,
                                         ctypes.sizeof(rng)), "is_PixelClock(GET_RANGE)")  # VERIFY
            lo, hi, inc = int(rng[0]), int(rng[1]), max(1, int(rng[2]))
            return list(range(lo, hi + 1, inc))
        except UeyeError:
            return []

    def _set_pixel_clock(self, want: float) -> None:
        """Set the pixel clock to the allowed value nearest `want` (the API
        takes whole MHz). A snap is reported through open_warnings."""
        ue = self._ue
        allowed = self.pixel_clocks_mhz()
        pick = min(allowed, key=lambda v: (abs(v - want), v)) if allowed else int(round(want))
        if abs(pick - want) > 1e-9:
            offered = (f"; the camera offers {allowed[0]}..{allowed[-1]} MHz"
                       if allowed else "")
            self.open_warnings.append(f"pixel clock {want:g} MHz is not available: "
                                      f"set {pick} MHz instead{offered}")
        v = ue.UINT(int(pick))
        self._check(ue.is_PixelClock(self._h, ue.IS_PIXELCLOCK_CMD_SET, v, ctypes.sizeof(v)),
                    "is_PixelClock(SET)")                                       # VERIFY

    # ---- the picture -------------------------------------------------------
    def grab(self, timeout_s: float) -> np.ndarray:
        """is_FreezeVideo with a wait: start ONE exposure, wait for its frame,
        copy it out of the image memory. The wait argument is a timeout in
        units of 10 ms (2 .. 32768) -- VERIFY against the manual."""
        ue = self._ue
        wait = int(max(2, min(32768, round(float(timeout_s) * 100))))
        self._check(ue.is_FreezeVideo(self._h, wait), "is_FreezeVideo")         # VERIFY
        w, h = self._info["width"], self._info["height"]
        ch = self._bpp // 8
        flat = ue.get_data(self._mem[0], w, h, self._bpp, self._pitch, copy=True)  # VERIFY
        rows = np.asarray(flat, dtype=np.uint8).reshape(h, self._pitch)[:, :w * ch]
        return rows.reshape(h, w, 3) if ch == 3 else rows.reshape(h, w).copy()

    # ---- internals ---------------------------------------------------------
    def _check(self, ret, what: str) -> None:
        _check(ret, what)
