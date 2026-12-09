"""Gain, time constant and reference changes are SAVED to the service's .ini
(Lukas, 2026-12-09: "save panel changes to the ini like gm08").

The Signaloc cannot report these three, so the service writes them from its
.ini at every start. Before this change a value set from the panel was lost
at the next start; now the next start brings back the last values used.
"""

from __future__ import annotations

from signaloc import tables
from signaloc.config import Config
from signaloc.sim_system import build_sim_system


def _brain(ini, **demod):
    cfg = Config()
    for k, v in demod.items():
        setattr(cfg.demod, k, v)
    cfg.save(str(ini))
    li, _ = build_sim_system(Config.load(str(ini)))
    li.config_path = str(ini)
    return li


def test_a_change_is_saved_and_the_next_start_writes_it(tmp_path):
    ini = tmp_path / "signaloc.ini"
    li = _brain(ini, gain=tables.GAIN_LABELS[2], time_constant=tables.TC_LABELS[1],
                reference="1f")
    before = ini.read_text(encoding="utf-8")
    li.start(poll=False)
    try:
        # writing the .ini's own values at start saves nothing
        assert ini.read_text(encoding="utf-8") == before
        li.set_time_constant(tables.TC_LABELS[4])
        li.set_reference("2f")
    finally:
        li.shutdown()
    saved = Config.load(str(ini)).demod
    assert saved.time_constant == tables.TC_LABELS[4] and saved.reference == "2f"
    assert saved.gain == tables.GAIN_LABELS[2]             # untouched, still there
    # the next start writes what was saved
    li2, _ = build_sim_system(Config.load(str(ini)))
    li2.start(poll=False)
    try:
        assert li2.status().time_constant == tables.TC_LABELS[4]
        assert li2.status().reference == "2f"
    finally:
        li2.shutdown()


def test_a_value_that_could_not_be_written_at_start_is_kept_in_the_file(tmp_path):
    """A dead port at start leaves gain unknown (cfg ""), but the operator's
    start value must not vanish from the .ini when another change is saved."""
    ini = tmp_path / "signaloc.ini"
    li = _brain(ini, gain=tables.GAIN_LABELS[3], time_constant=tables.TC_LABELS[2])
    real = li.backend.set_gain

    def broken(i):
        raise OSError("port gone")
    li.backend.set_gain = broken
    li.start(poll=False)
    try:
        assert li.cfg.demod.gain == ""                      # unknown now
        li.backend.set_gain = real
        li.set_time_constant(tables.TC_LABELS[5])
    finally:
        li.shutdown()
    saved = Config.load(str(ini)).demod
    assert saved.gain == tables.GAIN_LABELS[3]
    assert saved.time_constant == tables.TC_LABELS[5]


def test_apply_config_saves_and_no_path_saves_nothing(tmp_path):
    ini = tmp_path / "signaloc.ini"
    li = _brain(ini)
    li.start(poll=False)
    try:
        li.cfg.acquisition.settle_percent = 99.9
        li.cfg.demod.reference = "2f"
        li.apply_config()
    finally:
        li.shutdown()
    saved = Config.load(str(ini))
    assert saved.acquisition.settle_percent == 99.9 and saved.demod.reference == "2f"

    other = tmp_path / "untouched.ini"
    li, _ = build_sim_system(Config())                       # config_path None
    li.start(poll=False)
    try:
        li.set_reference("1f")
    finally:
        li.shutdown()
    assert not other.exists() and sorted(p.name for p in tmp_path.iterdir()) == ["signaloc.ini"]
