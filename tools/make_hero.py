r"""make_hero.py -- the README's top image (and GitHub social preview), 1600 x 800.

It is COMPOSED from the panel screenshots in front-panels/ (launcher, measurement
suite, two instrument windows) plus a drawn AI-access panel and a line of text,
so after `tools/render_all.py` refreshes the screenshots, re-run this to refresh
the image. The 2:1 size is what GitHub's social preview wants (it scales to
1280 x 640). The numbers in it (47 modules, 22 tested) are typed below: update
them with docs/VERIFIED_INSTRUMENTS.md.

    mission-control\.venv\Scripts\python.exe tools\make_hero.py
"""
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

from PySide6.QtCore import QRectF, Qt, QPointF
from PySide6.QtGui import (QColor, QFont, QGuiApplication, QImage, QPainter,
                           QPainterPath, QPen)

app = QGuiApplication(sys.argv)
ROOT = Path(__file__).resolve().parent.parent
src = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "front-panels"
out = sys.argv[2] if len(sys.argv) > 2 else str(ROOT / "front-panels" / "aaltoflow-hero.png")
W, H = 1600, 800

BG = QColor("#0e1013")
PANEL = QColor("#171a1f")
BORDER = QColor("#2a2f37")
TEXT = QColor("#e8eaed")
MUTED = QColor("#8b929c")
AMBER = QColor("#ff9e2c")
OK = QColor("#3ddc84")

img = QImage(W, H, QImage.Format_ARGB32)
img.fill(BG)
p = QPainter(img)
p.setRenderHint(QPainter.Antialiasing)
p.setRenderHint(QPainter.SmoothPixmapTransform)


def font(px, bold=False, spacing=0.0):
    f = QFont("Segoe UI")
    f.setPixelSize(px)
    f.setBold(bold)
    if spacing:
        f.setLetterSpacing(QFont.AbsoluteSpacing, spacing)
    return f


def text(x, y, s, px, colour=TEXT, bold=False, spacing=0.0):
    p.setFont(font(px, bold, spacing))
    p.setPen(colour)
    p.drawText(QPointF(x, y), s)


def shot(name, rect, crop=None):
    """Draw a screenshot scaled to fit rect's width, clipped to rect, framed."""
    im = QImage(str(src / name))
    if crop:
        im = im.copy(*crop)
    r = QRectF(*rect)
    scaled = im.scaledToWidth(int(r.width()), Qt.SmoothTransformation)
    path = QPainterPath()
    path.addRoundedRect(r, 8, 8)
    p.save()
    p.setClipPath(path)
    p.drawImage(QPointF(r.x(), r.y()), scaled)
    p.restore()
    p.setPen(QPen(BORDER, 2))
    p.setBrush(Qt.NoBrush)
    p.drawRoundedRect(r, 8, 8)


def label(x, y, s):
    text(x, y, s, 15, AMBER, True, 1.5)


# ---- header
text(40, 62, "AALTOFLOW", 44, AMBER, True, 4)
from PySide6.QtGui import QFontMetrics
sx = 40 + QFontMetrics(font(44, True, 4)).horizontalAdvance("AALTOFLOW") + 36
text(sx, 50, "Synchronise and control lab instruments, acquire 0-D / 1-D / 2-D data", 22, TEXT)
text(sx, 78, "N-dimensional measurements  -  one self-describing netCDF file  -  heavily tested in the lab",
     16, MUTED)

top = 120
# ---- left column: launcher + AI box
label(40, top, "LAUNCHER  -  47 INSTRUMENT MODULES")
shot("mission-control.png", (40, top + 12, 360, 330), crop=(0, 0, 1180, 1082))

ay = top + 362
label(40, ay, "AI ACCESS  -  MCP SERVER")
box = QRectF(40, ay + 12, 360, 168)
p.setPen(QPen(BORDER, 2))
p.setBrush(PANEL)
p.drawRoundedRect(box, 8, 8)
text(58, ay + 46, "An AI assistant (Claude) works through", 15, TEXT)
text(58, ay + 68, "the scan server: same limits, same lock", 15, TEXT)
text(58, ay + 90, "as a person. Set in the launcher:", 15, TEXT)
x = 58
for i, lvl in enumerate(["off", "read", "propose", "run"]):
    w = 62 if lvl != "propose" else 86
    r = QRectF(x, ay + 108, w, 30)
    p.setPen(QPen(AMBER if i == 0 else BORDER, 2))
    p.setBrush(QColor("#2a1d0c") if i == 0 else BG)
    p.drawRoundedRect(r, 15, 15)
    p.setFont(font(14, i == 0))
    p.setPen(AMBER if i == 0 else MUTED)
    p.drawText(r, Qt.AlignCenter, lvl)
    x += w + 10
text(58, ay + 166, "off by default", 13, MUTED)

# ---- centre: measurement suite
cx = 430
label(cx, top, "MEASUREMENT SUITE  -  SCANS OVER ANY NUMBER OF AXES")
shot("suite-measurement.png", (cx, top + 12, 740, 469), crop=(0, 0, 1500, 950))
text(cx, top + 528, "Remote access: the scan server runs the queue on the lab PC;", 15, TEXT)
text(cx, top + 550, "any PC watches it live, and STOP works from every window.", 15, TEXT)

# ---- right column: instrument windows
rx = 1200
label(rx, top, "INSTRUMENT WINDOWS")
shot("sr830.png", (rx, top + 12, 360, 242))
shot("superk.png", (rx, top + 266, 360, 232))
text(rx, top + 528, "each instrument: its own program, GUI", 15, TEXT)
text(rx, top + 550, "and simulator", 15, TEXT)

# ---- bottom band
by = 700
band = QRectF(40, by - 12, W - 80, 92)
p.setPen(QPen(BORDER, 2))
p.setBrush(PANEL)
p.drawRoundedRect(band, 10, 10)
text(64, by + 46, "22", 56, OK, True)
text(150, by + 26, "instruments tested on real hardware", 22, TEXT, True)
text(150, by + 54, "MO spectrometer  -  TR-MOKE  -  Blue Box vacuum chamber  -  RF and VNA bench",
     16, MUTED)
text(1080, by + 26, "Remote viewers  -  AI access (MCP)", 17, TEXT)
text(1080, by + 54, "screenshots: built-in simulators", 14, MUTED)

p.end()
img.save(out)
print("saved", out, img.width(), img.height())
