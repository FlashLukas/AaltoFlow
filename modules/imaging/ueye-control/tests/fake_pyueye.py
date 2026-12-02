"""A stand-in for `pyueye.ueye`, so the real backend's logic (selection, the
open sequence, adopt-on-start, exposure range, image memory with a padded
pitch, hwlock) is tested without the IDS driver.

It mirrors pyueye 4.96.952 where the backend depends on it: the ctypes types
(INT, UINT, ULONG, DOUBLE, HIDS, c_mem_p), the struct fields it reads, the
UEYE_CAMERA_LIST(uci=...) factory, and wrappers that take ctypes OBJECTS and
write into them (pyueye does the byref inside). Constants have pyueye's values.

`install(monkeypatch, fake)` puts it in sys.modules as `pyueye` / `pyueye.ueye`.
"""

from __future__ import annotations

import ctypes
import sys
import types

import numpy as np

INT, UINT, ULONG, DOUBLE, HIDS = (ctypes.c_int, ctypes.c_uint, ctypes.c_uint,
                                  ctypes.c_double, ctypes.c_uint)
c_mem_p = ctypes.POINTER(ctypes.c_char)

IS_SUCCESS = 0
IS_USE_DEVICE_ID = 0x8000
IS_CM_MONO8 = 6
IS_CM_RGB8_PACKED = 1 | 0x80
IS_GET_MASTER_GAIN = 0x8000
IS_IGNORE_PARAMETER = -1
IS_GET_FRAMERATE = 0x8000
IS_EXPOSURE_CMD_GET_EXPOSURE = 7
IS_EXPOSURE_CMD_GET_EXPOSURE_RANGE = 8
IS_EXPOSURE_CMD_SET_EXPOSURE = 12
# pyueye 4.96.952's PIXELCLOCK_CMD values
IS_PIXELCLOCK_CMD_GET_NUMBER = 1
IS_PIXELCLOCK_CMD_GET_LIST = 2
IS_PIXELCLOCK_CMD_GET_RANGE = 3
IS_PIXELCLOCK_CMD_GET = 5
IS_PIXELCLOCK_CMD_SET = 6
IS_TRANSFER_ERROR = 178


class SENSORINFO(ctypes.Structure):
    _fields_ = [("SensorID", ctypes.c_ushort), ("strSensorName", ctypes.c_char * 32),
                ("nColorMode", ctypes.c_char), ("nMaxWidth", ctypes.c_uint),
                ("nMaxHeight", ctypes.c_uint)]


class UEYE_CAMERA_INFO(ctypes.Structure):
    _fields_ = [("dwCameraID", ctypes.c_uint), ("dwDeviceID", ctypes.c_uint),
                ("dwSensorID", ctypes.c_uint), ("dwInUse", ctypes.c_uint),
                ("SerNo", ctypes.c_char * 16), ("Model", ctypes.c_char * 16),
                ("dwStatus", ctypes.c_uint)]


def UEYE_CAMERA_LIST(uci=(UEYE_CAMERA_INFO * 1)):
    class _L(ctypes.Structure):
        _fields_ = [("dwCount", ctypes.c_uint), ("uci", uci)]
    return _L()


class FakeUeye:
    """One fake driver with `cameras` = [(camera_id, serial, model)]."""

    WRITES = ("is_Exposure(SET)", "is_SetHardwareGain(SET)", "is_SetFrameRate(SET)",
              "is_PixelClock(SET)")

    def __init__(self, cameras=((1, "4002000001", "UI124xLE-M"),), width=64, height=48,
                 color=False, fail_init=False, exposure=7.5, gain=12, fps=15.0,
                 pixel_clock=24, pixel_clocks=(7, 10, 14, 18, 24, 30, 35)):
        self.cameras = list(cameras)
        self.width, self.height, self.color = width, height, color
        self.fail_init = fail_init
        self.calls: list[str] = []
        self.exposure, self.gain, self.fps = exposure, gain, fps
        self.opened_device = None
        self.mode = None
        self.pitch_pad = 8                       # a padded pitch, like a real driver
        self.frame_no = 0
        self.pixel_clock = pixel_clock
        self.pixel_clocks = list(pixel_clocks)   # [] -> the camera reports a RANGE
        self.freeze_ret = 0                      # e.g. 178 = every grab fails

    # -- the module object the backend imports -------------------------------------
    def module(self) -> types.ModuleType:
        m = types.ModuleType("pyueye.ueye")
        for name in ("INT", "UINT", "ULONG", "DOUBLE", "HIDS", "c_mem_p", "IS_SUCCESS",
                     "IS_USE_DEVICE_ID", "IS_CM_MONO8", "IS_CM_RGB8_PACKED",
                     "IS_GET_MASTER_GAIN", "IS_IGNORE_PARAMETER", "IS_GET_FRAMERATE",
                     "IS_EXPOSURE_CMD_GET_EXPOSURE", "IS_EXPOSURE_CMD_GET_EXPOSURE_RANGE",
                     "IS_EXPOSURE_CMD_SET_EXPOSURE", "IS_PIXELCLOCK_CMD_GET",
                     "IS_PIXELCLOCK_CMD_GET_NUMBER", "IS_PIXELCLOCK_CMD_GET_LIST",
                     "IS_PIXELCLOCK_CMD_GET_RANGE", "IS_PIXELCLOCK_CMD_SET",
                     "SENSORINFO", "UEYE_CAMERA_INFO", "UEYE_CAMERA_LIST"):
            setattr(m, name, globals()[name])
        for name in dir(self):
            if name.startswith("is_") or name == "get_data":
                setattr(m, name, getattr(self, name))
        return m

    def range(self):
        return 0.05, round(1000.0 / self.fps - 0.1, 3), 0.01

    # -- the driver functions ---------------------------------------------------------
    def is_GetNumberOfCameras(self, n):
        self.calls.append("is_GetNumberOfCameras")
        n.value = len(self.cameras)
        return 0

    def is_GetCameraList(self, lst):
        self.calls.append("is_GetCameraList")
        for i, (cid, serial, model) in enumerate(self.cameras[:lst.dwCount]):
            e = lst.uci[i]
            e.dwCameraID, e.dwDeviceID = cid, 100 + i
            e.SerNo, e.Model = serial.encode(), model.encode()
        return 0

    def is_InitCamera(self, h, hwnd):
        self.calls.append("is_InitCamera")
        if self.fail_init:
            return 3                              # IS_CANT_OPEN_DEVICE
        self.opened_device = h.value & ~IS_USE_DEVICE_ID
        h.value = 1
        return 0

    def is_GetSensorInfo(self, h, s):
        self.calls.append("is_GetSensorInfo")
        s.nMaxWidth, s.nMaxHeight = self.width, self.height
        s.nColorMode = b"\x02" if self.color else b"\x01"
        s.strSensorName = b"UI124xLE"
        return 0

    def is_SetColorMode(self, h, mode):
        self.calls.append("is_SetColorMode")
        self.mode = mode
        return 0

    def is_AllocImageMem(self, h, w, hh, bpp, mem, mem_id):
        self.calls.append("is_AllocImageMem")
        self.bpp = bpp
        mem_id.value = 1
        return 0

    def is_SetImageMem(self, h, mem, mem_id):
        self.calls.append("is_SetImageMem")
        return 0

    def is_InquireImageMem(self, h, mem, mem_id, x, y, bits, pitch):
        pitch.value = self.width * (self.bpp // 8) + self.pitch_pad
        return 0

    def is_FreeImageMem(self, h, mem, mem_id):
        self.calls.append("is_FreeImageMem")
        return 0

    def is_ExitCamera(self, h):
        self.calls.append("is_ExitCamera")
        return 0

    def is_Exposure(self, h, cmd, param, size):
        if cmd == IS_EXPOSURE_CMD_GET_EXPOSURE:
            param.value = self.exposure
        elif cmd == IS_EXPOSURE_CMD_GET_EXPOSURE_RANGE:
            self.calls.append("is_Exposure(GET_RANGE)")
            param[0], param[1], param[2] = self.range()
        elif cmd == IS_EXPOSURE_CMD_SET_EXPOSURE:
            self.calls.append("is_Exposure(SET)")
            lo, hi, inc = self.range()
            self.exposure = round(min(max(param.value, lo), hi) / inc) * inc
        return 0

    def is_SetHardwareGain(self, h, master, r, g, b):
        if master == IS_GET_MASTER_GAIN:
            return self.gain
        self.calls.append("is_SetHardwareGain(SET)")
        self.gain = int(master)
        return 0

    def is_SetFrameRate(self, h, fps, new):
        if isinstance(fps, int) and fps == IS_GET_FRAMERATE:
            new.value = self.fps
            return 0
        self.calls.append("is_SetFrameRate(SET)")
        self.fps = float(fps.value)
        new.value = self.fps
        return 0

    def is_GetFrameTimeRange(self, h, tmin, tmax, tinc):
        tmin.value, tmax.value, tinc.value = 1 / 25.0, 1 / 0.5, 1e-4
        return 0

    def is_PixelClock(self, h, cmd, v, size):
        if cmd == IS_PIXELCLOCK_CMD_GET:
            v.value = self.pixel_clock
        elif cmd == IS_PIXELCLOCK_CMD_GET_NUMBER:
            v.value = len(self.pixel_clocks)
        elif cmd == IS_PIXELCLOCK_CMD_GET_LIST:
            assert size == ctypes.sizeof(ctypes.c_uint) * len(self.pixel_clocks)
            for i, c in enumerate(self.pixel_clocks):
                v[i] = c
        elif cmd == IS_PIXELCLOCK_CMD_GET_RANGE:
            v[0], v[1], v[2] = 5, 35, 1
        elif cmd == IS_PIXELCLOCK_CMD_SET:
            self.calls.append("is_PixelClock(SET)")
            self.pixel_clock = int(v.value)
        else:
            return 125                                     # IS_INVALID_PARAMETER
        return 0

    def is_FreezeVideo(self, h, wait):
        self.calls.append("is_FreezeVideo")
        if self.freeze_ret:
            return self.freeze_ret
        self.frame_no += 1
        return 0

    def get_data(self, mem, w, h, bpp, pitch, copy):
        """The frame as the driver would leave it: rows of `pitch` bytes, the
        pixels first, padding after. Pixel value = (x + y + frame) % 256."""
        ch = bpp // 8
        y, x = np.mgrid[0:h, 0:w]
        img = ((x + y + self.frame_no) % 256).astype(np.uint8)
        rows = np.full((h, pitch), 0xEE, np.uint8)         # padding is NOT pixels
        rows[:, :w * ch] = np.repeat(img[:, :, None], ch, axis=2).reshape(h, w * ch)
        return rows.reshape(-1)

    def expected(self):
        h, w = self.height, self.width
        y, x = np.mgrid[0:h, 0:w]
        return ((x + y + self.frame_no) % 256).astype(np.uint8)


def install(monkeypatch, fake: FakeUeye) -> None:
    mod = fake.module()
    pkg = types.ModuleType("pyueye")
    pkg.ueye = mod
    monkeypatch.setitem(sys.modules, "pyueye", pkg)
    monkeypatch.setitem(sys.modules, "pyueye.ueye", mod)
