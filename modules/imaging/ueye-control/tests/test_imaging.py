"""The numpy-only image helpers: PNG round trips, binning, the wire form."""

import numpy as np
import pytest

from ueye import imaging


@pytest.mark.parametrize("img", [
    np.arange(12 * 7, dtype=np.uint8).reshape(7, 12),
    (np.arange(5 * 9, dtype=np.uint16) * 1400).reshape(5, 9),
    np.random.default_rng(1).integers(0, 256, (6, 4, 3), dtype=np.uint8),
])
def test_png_round_trip(img):
    data = imaging.encode_png(img)
    assert data.startswith(b"\x89PNG")
    back = imaging.decode_png(data)
    assert back.dtype == img.dtype and np.array_equal(back, img)


def test_png_refuses_what_it_cannot_write():
    with pytest.raises(ValueError):
        imaging.encode_png(np.zeros((3, 3), np.float32))


def test_png_opens_in_qt_too():
    QtGui = pytest.importorskip("PySide6.QtGui")
    img = np.arange(64, dtype=np.uint8).reshape(8, 8)
    q = QtGui.QImage.fromData(imaging.encode_png(img))
    assert (q.width(), q.height()) == (8, 8) and q.pixelColor(7, 7).red() == 63


def test_bin_sum_and_preview():
    a = np.full((10, 9), 255, np.uint8)
    b = imaging.bin_sum(a, 4)
    assert b.shape == (2, 2) and b.dtype == np.uint16 and b.max() == 255 * 16
    assert imaging.bin_sum(a, 1).shape == (10, 9)
    p = imaging.preview(np.arange(16, dtype=np.uint8).reshape(4, 4), 0.5)
    assert p.dtype == np.uint8 and p.tolist() == [[2, 4], [10, 12]]   # means, rounded
    rgb = np.zeros((4, 4, 3), np.uint8)
    assert imaging.preview(rgb, 0.5).shape == (2, 2, 3)


def test_to_mono_averages_colours():
    rgb = np.zeros((2, 2, 3), np.uint8)
    rgb[..., 0] = 30
    rgb[..., 2] = 60
    assert imaging.to_mono(rgb).tolist() == [[30, 30], [30, 30]]


def test_wire_form_round_trip_matches_scan_core_format():
    a = (np.arange(6, dtype=np.uint16) * 1000).reshape(2, 3)
    d = imaging.array_to_wire(a)
    assert set(d) == {"dtype", "shape", "b64"} and d["shape"] == [2, 3]
    assert np.array_equal(imaging.array_from_wire(d), a)
