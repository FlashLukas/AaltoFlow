"""Editing the queue that runs IN THE BUILDER'S WINDOW (2026-12-04).

The operator's case: a long MO scan runs in the suite, and the night's
follow-up scan should start when it ends. Only a scan SERVER's queue could be
extended, so it took a runner script. Now, while a scan or queue runs here,
scans can be added at the end -- a single running scan becomes a queue of one
-- and scans that have not started can be removed or moved. The rules are the
scan server's (queue_add / queue_remove / queue_move):

  * an added scan runs exactly like one queued at the start: own file, Abort
    skips it, an error / Abort all / Stop queue ends the queue before it;
  * it is validated against the live registry BEFORE it is accepted;
  * it carries the run info of the moment it was added;
  * nothing can be added once the queue is stopping, and only scans that have
    not started can be removed or moved.

Offline: an in-process registry, no services, no ports.
"""

import os
import sys
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt":
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scan_core import Recipe                                          # noqa: E402
from scan_core import scan_queue                                      # noqa: E402
from scan_core.registry import Gettable, Registry, Settable           # noqa: E402


def _recipe(name, values, param="a"):
    return Recipe(name=name, axes=[{"type": "array", "param": param, "values": values}],
                  detectors=["d"])


def _entry(name, values, param="a"):
    return scan_queue.QueueEntry(name, _recipe(name, values, param))


# ─────────────────────── the position rules (no Qt) ───────────────────────────

def test_edit_refusal_only_scans_not_started():
    q = [_entry(n, [1]) for n in ("done", "running", "next", "last")]
    # scan 0 ended, scan 1 runs
    assert "already run" in scan_queue.edit_refusal(q, 1, 1, 0)
    assert "is running" in scan_queue.edit_refusal(q, 1, 1, 1)
    assert scan_queue.edit_refusal(q, 1, 1, 2) == ""
    assert scan_queue.edit_refusal(q, 1, 1, 3, to=2) == ""
    # a waiting scan may not jump before the running one
    assert "not started yet" in scan_queue.edit_refusal(q, 1, 1, 2, to=1)
    assert "not started yet" in scan_queue.edit_refusal(q, 1, 1, 3, to=4)
    assert "no scan 9" in scan_queue.edit_refusal(q, 1, 1, 8)
    # BETWEEN two scans: scan 1 has ended, scan 2 has not started yet
    assert "already run" in scan_queue.edit_refusal(q, 1, 2, 1)
    assert scan_queue.edit_refusal(q, 1, 2, 2) == ""


# ─────────────────────────────── the builder ──────────────────────────────────

def _registry():
    """Settable a (each set takes a few ms, so a scan lasts long enough to be
    edited while it runs). 666 raises. Detector d reads a."""
    state, seen = {"a": 0.0}, []

    def set_a(v):
        if v == 666:
            raise RuntimeError("magnet quenched")
        time.sleep(0.01)
        state["a"] = v
        seen.append(v)

    reg = Registry()
    reg.add(Settable("a", "A", "", (-1000, 1000), set_a, lambda: state["a"]))
    reg.add(Gettable("d", "D", "", lambda: state["a"]))
    return reg, seen


@pytest.fixture
def qb(tmp_path):
    pytest.importorskip("PySide6")
    pytest.importorskip("pyqtgraph")
    from PySide6 import QtWidgets
    from apps.scan_builder import ScanBuilder
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    reg, seen = _registry()
    win = ScanBuilder(reg)
    win.autosave_dir = str(tmp_path)
    win.ask_before_unsaved = False
    win.seen = seen
    # the run info card is this PC's: give the tests their own, settable
    win.test_info = {"sample": "film A"}
    win.run_info.attrs = lambda: dict(win.test_info)
    yield win
    win.stop_for_close()
    win.close()


def _pump(cond, timeout=20.0):
    from PySide6 import QtWidgets
    t0 = time.monotonic()
    while not cond() and time.monotonic() - t0 < timeout:
        QtWidgets.QApplication.processEvents()
        time.sleep(0.003)
    assert cond(), "timed out"


def _wait_idle(b):
    _pump(lambda: not b._running_here() and b.worker is None)
    from PySide6 import QtWidgets
    for _ in range(20):
        QtWidgets.QApplication.processEvents()


LONG = list(range(100, 160))      # ~0.6 s at 10 ms a point


def test_add_to_a_running_queue(qb, tmp_path):
    assert qb.run_queue([_entry("first", LONG), _entry("second", [1])])
    _pump(lambda: len(qb.seen) >= 2)                  # the first scan is running
    ok, why = qb.add_to_queue([_entry("follow-up", [7, 8])])
    assert ok, why
    assert any("'follow-up' added as scan 3 of 3" in m for m in qb.run_log)
    _wait_idle(qb)
    assert qb.queue_results == [("first", "done"), ("second", "done"),
                                ("follow-up", "done")]
    assert qb.seen[-2:] == [7, 8]
    assert qb.queue_lbl.text() == "Queue finished: 3 done"
    assert len(list(tmp_path.rglob("*_follow-up.nc"))) == 1


def test_a_single_running_scan_becomes_a_queue(qb, tmp_path):
    qb._start_worker(_recipe("long", LONG))
    _pump(lambda: len(qb.seen) >= 2)
    assert not qb.queue_running()
    # the card lists the single scan, and offers to add to it
    assert qb.local_queue_box.isVisibleTo(qb.right_pane)
    assert qb.local_add_btn.isEnabled() and qb.local_add_file_btn.isEnabled()
    assert "1. long  ·  running" in qb.local_tree.topLevelItem(0).text(0)
    assert qb.add_to_queue([_entry("night", [5])])[0]
    assert qb.queue_running() and not qb.stop_queue_btn.isHidden()
    assert any("'long' is now scan 1 of a queue" in m for m in qb.run_log)
    assert qb.run_status_text().startswith("scan 1 of 2")
    _wait_idle(qb)
    assert qb.queue_results == [("long", "done"), ("night", "done")]
    assert qb.seen[-1] == 5
    assert len(list(tmp_path.rglob("*_night.nc"))) == 1
    assert qb.local_queue_box.isHidden()              # nothing runs: the card goes
    assert qb.run_btn.isEnabled()


def test_each_scan_keeps_the_run_info_it_was_queued_with(qb, tmp_path):
    import xarray as xr
    qb.run_queue([_entry("one", LONG), _entry("two", [1])])
    _pump(lambda: len(qb.seen) >= 2)
    qb.test_info = {"sample": "film B"}               # the card changed for the add
    assert qb.add_to_queue([_entry("three", [2])])[0]
    _wait_idle(qb)
    samples = {}
    for name in ("one", "two", "three"):
        with xr.open_dataset(next(tmp_path.rglob(f"*_{name}.nc"))) as ds:
            samples[name] = ds.attrs.get("sample")
    # the scans already waiting are NOT relabelled by the edit for the new one
    assert samples == {"one": "film A", "two": "film A", "three": "film B"}


def test_an_invalid_scan_is_refused_and_nothing_changes(qb):
    qb.run_queue([_entry("first", LONG)])
    _pump(lambda: len(qb.seen) >= 2)
    ok, why = qb.add_to_queue([_entry("fine", [1]), _entry("bad", [1], param="gone")])
    assert not ok and "not added" in why and "gone" in why
    assert [e.name for e in qb._queue] == ["first"]
    assert "queue NOT changed" in qb.detail.text()
    _wait_idle(qb)
    assert qb.queue_results == [("first", "done")]


def test_nothing_running_nothing_to_add(qb):
    ok, why = qb.add_to_queue([_entry("x", [1])])
    assert not ok and "nothing is running" in why
    assert qb.local_queue_box.isHidden() and not qb.queue_running()


def test_remove_and_move_only_scans_not_started(qb):
    qb.run_queue([_entry("run", LONG), _entry("b", [1]), _entry("c", [2]),
                  _entry("d", [3])])
    _pump(lambda: len(qb.seen) >= 2)
    assert not qb.remove_from_queue(0)[0]             # the running one: Abort ends it
    assert "is running" in qb.detail.text()
    assert not qb.move_in_queue(2, 0)[0]              # not before the running one
    assert qb.move_in_queue(3, 1)[0]                  # d first
    assert qb.remove_from_queue(3)[0]                 # c goes
    assert [e.name for e in qb._queue] == ["run", "d", "b"]
    _wait_idle(qb)
    assert qb.queue_results == [("run", "done"), ("d", "done"), ("b", "done")]
    assert 2 not in qb.seen and qb.seen[-2:] == [3, 1]


def test_the_card_buttons_follow_the_selection(qb):
    qb.run_queue([_entry("run", LONG), _entry("b", [1]), _entry("c", [2])])
    _pump(lambda: len(qb.seen) >= 2)
    tree = qb.local_tree
    assert tree.topLevelItemCount() == 3
    tree.setCurrentItem(tree.topLevelItem(0))         # the running scan
    assert not qb.local_remove_btn.isEnabled()
    tree.setCurrentItem(tree.topLevelItem(1))         # first waiting: no Up
    assert qb.local_remove_btn.isEnabled() and qb.local_down_btn.isEnabled()
    assert not qb.local_up_btn.isEnabled()
    qb._local_move_clicked(+1)                        # b after c ...
    assert [e.name for e in qb._queue] == ["run", "c", "b"]
    sel = qb._selected_local_entry()
    assert sel == 2                                   # ... and b stays selected
    assert "b  ·  waiting" in tree.topLevelItem(2).text(0)
    qb._local_remove_clicked()
    assert [e.name for e in qb._queue] == ["run", "c"]
    assert "2 scans  ·  1 waiting" == qb.local_queue_note.text()
    _wait_idle(qb)


def test_the_scan_tab_definition_is_added_as_a_copy(qb):
    qb.run_queue([_entry("run", LONG)])
    _pump(lambda: len(qb.seen) >= 2)
    assert not qb._local_add_clicked()                # an empty axis stack
    assert "axis stack" in qb.detail.text()
    qb.add_axis("a")
    qb.name_edit.setText("from the tab")
    assert qb._local_add_clicked()
    added = qb._queue[-1]
    assert added.name == "from the tab" and added.source == "the Scan tab"
    before = added.recipe.to_dict()
    qb.name_edit.setText("edited afterwards")         # the queued copy stays
    assert qb._queue[-1].recipe.to_dict() == before
    _wait_idle(qb)
    assert [n for n, _ in qb.queue_results] == ["run", "from the tab"]


def test_an_error_stops_the_queue_with_the_added_scans(qb):
    qb.run_queue([_entry("broken", LONG[:20] + [666])])
    _pump(lambda: len(qb.seen) >= 2)
    assert qb.add_to_queue([_entry("never", [7])])[0]
    _wait_idle(qb)
    assert qb.queue_results == [("broken", "error")]
    assert 7 not in qb.seen
    assert "1 not run" in qb.queue_lbl.text()


def test_stop_queue_closes_it_for_additions(qb):
    qb.run_queue([_entry("long", LONG * 3), _entry("next", [7])])
    _pump(lambda: len(qb.seen) >= 2)
    qb.stop_queue()
    ok, why = qb.add_to_queue([_entry("late", [8])])
    assert not ok and "stopping" in why
    assert not qb.local_add_btn.isEnabled()
    _wait_idle(qb)
    assert qb.queue_results == [("long", "aborted")]
    assert 7 not in qb.seen and 8 not in qb.seen


def test_loading_several_files_while_running_offers_to_add(qb):
    from apps.scan_builder import QueueDialog
    dlg = QueueDialog([_entry("x", [1])], qb.registry, 1.0, adding=True)
    assert "Add to running queue" in dlg.run_btn.text()
    assert dlg.windowTitle() == "Add to the running queue"
    plain = QueueDialog([_entry("x", [1])], qb.registry, 1.0)
    assert "Run queue" in plain.run_btn.text()


def test_run_queue_while_running_appends(qb):
    """A queue loaded (Load scan... with several files) while a scan runs
    here goes to the end of it, as with a busy scan server."""
    qb.run_queue([_entry("first", LONG)])
    _pump(lambda: len(qb.seen) >= 2)
    assert qb.run_queue([_entry("more", [3]), _entry("most", [4])])
    assert [e.name for e in qb._queue] == ["first", "more", "most"]
    _wait_idle(qb)
    assert [n for n, _ in qb.queue_results] == ["first", "more", "most"]
