"""Small image helpers, numpy + zlib only (no Qt, no Pillow), so the headless
service can encode a frame and a test can decode it.

    to_mono      -- an RGB frame -> one intensity per pixel (what the detectors use)
    bin_sum      -- sum b x b pixels into one (the scan's `image` detector)
    preview      -- shrink a frame for a viewer (mean of b x b, still 8 bit)
    encode_png   -- grey 8/16 bit or RGB 8 bit -> PNG bytes (lossless)
    decode_png   -- the inverse, for what encode_png writes (tests, scripts)
    array_to_wire / array_from_wire -- {"dtype", "shape", "b64"}: the JSON
                    form of an array that scan-core's decode_wire_value reads

PNG is written by hand because it is short: a signature, an IHDR chunk with the
size and pixel format, the rows (each prefixed by a 0 = "no filter" byte)
deflated into IDAT, and IEND. Every chunk carries a CRC32.
"""

from __future__ import annotations

import base64
import struct
import zlib

import numpy as np

_SIG = b"\x89PNG\r\n\x1a\n"


def to_mono(frame: np.ndarray) -> np.ndarray:
    """HxW stays as it is; HxWx3 -> the mean of R, G and B, rounded, uint8.
    A plain mean, not a luminance weighting: the detectors measure LIGHT on
    the sensor, not how bright it looks to an eye."""
    f = np.asarray(frame)
    if f.ndim == 2:
        return f
    return np.rint(f.astype(np.float32).mean(axis=2)).astype(np.uint8)


def bin_sum(img: np.ndarray, b: int) -> np.ndarray:
    """Sum b x b blocks (edges that do not fill a block are dropped). uint16:
    255 x 16^2 = 65280 still fits."""
    b = max(1, int(b))
    a = np.asarray(img)
    if b == 1:
        return a.astype(np.uint16)
    h, w = (a.shape[0] // b) * b, (a.shape[1] // b) * b
    a = a[:h, :w].astype(np.uint32)
    return a.reshape(h // b, b, w // b, b).sum(axis=(1, 3)).astype(np.uint16)


def preview(frame: np.ndarray, scale: float) -> np.ndarray:
    """A smaller copy for a viewer: the mean of b x b blocks with b =
    round(1/scale), so the result is still 8 bit (grey or RGB)."""
    a = np.asarray(frame)
    b = max(1, int(round(1.0 / max(float(scale), 1e-3))))
    if b == 1:
        return a
    h, w = (a.shape[0] // b) * b, (a.shape[1] // b) * b
    a = a[:h, :w].astype(np.float32)
    shape = (h // b, b, w // b, b) + a.shape[2:]
    return np.rint(a.reshape(shape).mean(axis=(1, 3))).astype(np.uint8)


def _chunk(kind: bytes, data: bytes) -> bytes:
    return (struct.pack(">I", len(data)) + kind + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))


def encode_png(img: np.ndarray, level: int = 6) -> bytes:
    """uint8 HxW (grey), uint16 HxW (16-bit grey) or uint8 HxWx3 (RGB) -> PNG."""
    a = np.asarray(img)
    if a.ndim == 2 and a.dtype == np.uint8:
        depth, ctype, rows = 8, 0, a
    elif a.ndim == 2 and a.dtype == np.uint16:
        depth, ctype, rows = 16, 0, a.astype(">u2")          # PNG is big-endian
    elif a.ndim == 3 and a.shape[2] == 3 and a.dtype == np.uint8:
        depth, ctype, rows = 8, 2, a
    else:
        raise ValueError(f"cannot write a {a.dtype} image of shape {a.shape} as PNG")
    h, w = a.shape[:2]
    raw = np.ascontiguousarray(rows).reshape(h, -1).view(np.uint8)
    lines = np.hstack([np.zeros((h, 1), np.uint8), raw])       # filter byte 0 per row
    ihdr = struct.pack(">IIBBBBB", w, h, depth, ctype, 0, 0, 0)
    return (_SIG + _chunk(b"IHDR", ihdr)
            + _chunk(b"IDAT", zlib.compress(lines.tobytes(), level))
            + _chunk(b"IEND", b""))


def decode_png(data: bytes) -> np.ndarray:
    """Read back a PNG written by encode_png (no interlace, filter 0 only)."""
    if not data.startswith(_SIG):
        raise ValueError("not a PNG")
    pos, idat, hdr = len(_SIG), b"", None
    while pos < len(data):
        n, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + n]
        if kind == b"IHDR":
            hdr = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat += body
        pos += 12 + n
    w, h, depth, ctype = hdr[:4]
    ch = 3 if ctype == 2 else 1
    bpp = ch * depth // 8
    lines = np.frombuffer(zlib.decompress(idat), np.uint8).reshape(h, 1 + w * bpp)
    if np.any(lines[:, 0]):
        raise ValueError("only unfiltered PNG rows are supported here")
    px = lines[:, 1:].copy()
    if depth == 16:
        return px.view(">u2").reshape(h, w).astype(np.uint16)
    return px.reshape(h, w, 3) if ch == 3 else px.reshape(h, w)


def array_to_wire(a: np.ndarray) -> dict:
    """{"dtype": "|u1", "shape": [h, w], "b64": ...}: the raw bytes in base64.
    scan-core's manifest.decode_wire_value turns this back into the array."""
    a = np.ascontiguousarray(a)
    return {"dtype": a.dtype.str, "shape": list(a.shape),
            "b64": base64.b64encode(a.tobytes()).decode("ascii")}


def array_from_wire(d: dict) -> np.ndarray:
    raw = base64.b64decode(d["b64"])
    return np.frombuffer(raw, dtype=np.dtype(str(d["dtype"]))).reshape(
        tuple(int(n) for n in d["shape"])).copy()
