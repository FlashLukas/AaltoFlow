"""The trash cans in the Scan Builder: one per section, each empties it.

From the rig, 2026-12-07: "i want a small trash can next to every field here
so i can empty the recipe". One per section (axis stack, conditions, before /
after scan, throughout), greyed while its section is empty, asking before it
throws anything away (there is no undo).
"""

import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt":
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scan_core import build_sim_registry                               # noqa: E402


@pytest.fixture
def builder():
    pytest.importorskip("PySide6")
    pytest.importorskip("pyqtgraph")
    from PySide6 import QtWidgets
    from apps.scan_builder import ScanBuilder
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    win = ScanBuilder(build_sim_registry())
    yield win
    win.close()


def _fill(b):
    b.add_axis("field")
    b.add_repeat(num=2)
    b.add_fixed("rf_power", 3.0)
    b.routines["before_scan"].add_set(b.registry.get("field"), 10.0)
    b.routines["after_scan"].add_set(b.registry.get("field"), 0.0)
    b.add_throughout()


def test_every_trash_can_is_grey_while_its_section_is_empty(builder):
    assert not builder.axes_trash.isEnabled()
    assert not builder.cond_trash.isEnabled()
    assert not builder.throughout_trash.isEnabled()
    assert not builder.routines["before_scan"].trash_btn.isEnabled()
    _fill(builder)
    assert builder.axes_trash.isEnabled()
    assert builder.cond_trash.isEnabled()
    assert builder.throughout_trash.isEnabled()
    assert builder.routines["before_scan"].trash_btn.isEnabled()


def test_each_trash_can_empties_only_its_own_section(builder, monkeypatch):
    import apps.scan_builder as sb
    monkeypatch.setattr(sb, "ASK_BEFORE_CLEAR", False)
    _fill(builder)

    builder.axes_trash.click()
    assert builder.rows == []
    assert builder.fixed_rows and builder.throughout          # untouched
    assert not builder.axes_trash.isEnabled()

    builder.cond_trash.click()
    assert builder.fixed_rows == []
    assert builder.build_recipe().fixed == {}

    builder.routines["before_scan"].trash_btn.click()
    assert builder.routines["before_scan"].steps == []
    assert builder.routines["after_scan"].steps              # untouched

    builder.throughout_trash.click()
    assert builder.throughout == []

    builder.routines["after_scan"].trash_btn.click()
    assert not builder.has_definition()


def test_cancel_keeps_everything(builder, monkeypatch):
    import apps.scan_builder as sb
    monkeypatch.setattr(sb, "_confirm_clear", lambda parent, q: False)
    _fill(builder)
    builder.axes_trash.click()
    builder.cond_trash.click()
    builder.throughout_trash.click()
    builder.routines["before_scan"].trash_btn.click()
    assert len(builder.rows) == 2
    assert len(builder.fixed_rows) == 1
    assert len(builder.throughout) == 1
    assert len(builder.routines["before_scan"].steps) == 1


def test_a_throughout_routine_has_no_trash_can_of_its_own(builder):
    """Its ✕ removes it; the column's trash can empties them all."""
    section = builder.add_throughout()
    assert section.trash_btn.isHidden()
