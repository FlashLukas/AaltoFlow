"""Each PC chooses its modules' ports (Lukas, 2026-12-08).

The default ports in module.toml are unique across the whole catalogue, so
with ~60 modules they run far past 5600 -- and the lab network opens only
5550-5600 between the office and the lab. A PC runs a handful of modules, so
it hands out ports from ITS range when a module is first started
(claim_ports) and keeps them. These tests pin the rules that make that safe:
a default inside the range is kept (nothing moves on a PC that worked), a
running service is never robbed of its ports, the scan server keeps its
well-known address, and ports a person chose deliberately are left alone.
"""

import pytest

from suite_common import modules as M
from test_modules import make_module


def ports(root, id):
    m = M.discover(root).get(id)
    return (m.cmd, m.pub)


@pytest.fixture
def slim(tmp_path):
    """A slim install: three modules, one with a default far above 5600."""
    make_module(tmp_path, "kim-control", "kim", 5567, order=60)
    make_module(tmp_path, "superk-control", "superk", 5611, order=40)
    make_module(tmp_path, "scan-core", "scanserver", 5551, order=1)
    return tmp_path


def test_a_default_inside_the_range_is_kept_one_outside_is_moved_in(slim):
    found = M.discover(slim)
    assert found.problems == []
    assert ports(slim, "kim") == (5567, 5568)              # nothing moves that worked
    assert ports(slim, "scanserver") == (5551, 5552)       # the well-known address
    # not started yet: looked for where a hand-started service would listen
    assert ports(slim, "superk") == (5611, 5612)
    assert not found.get("superk").ports_claimed
    notes = M.claim_ports(["superk"], root=slim)            # its first start
    assert notes == ["superk: ports 5611/5612 -> 5553/5554 (this PC's range is 5550-5600)"]
    assert ports(slim, "superk") == (5553, 5554)


def test_claiming_saves_the_ports_and_they_stay(slim):
    assert M.claim_ports(["kim"], root=slim) == []             # its default: no move
    M.claim_ports(["superk"], root=slim)
    data = M.load_local(slim)["modules"]
    assert (data["superk"]["cmd"], data["kim"]["cmd"]) == (5553, 5567)
    # a module installed later never shifts a claimed one
    make_module(slim, "aaa-control", "aaa", 5640, order=0)
    assert ports(slim, "superk") == (5553, 5554)
    assert ports(slim, "aaa") == (5640, 5641)                 # waits on its default
    assert M.discover(slim).get("superk").ports_claimed


def test_claim_reports_only_real_moves(slim):
    assert M.claim_ports(["kim"], root=slim) == []             # forecast = result
    M.set_ports("kim", 5700, 5701, slim)                       # someone moved it out
    notes = M.claim_ports(["kim"], root=slim)
    assert notes == ["kim: ports 5700/5701 -> 5553/5554 (this PC's range is 5550-5600)"]


@pytest.fixture
def dev(tmp_path):
    """A developer's checkout: every pair 5553..5599 is SOME module's default,
    but only the MO modules (defaults above 5600) are used here."""
    for i, cmd in enumerate(range(5553, 5600, 2)):
        make_module(tmp_path, f"m{i:02d}-control", f"m{i:02d}", cmd, order=10)
    make_module(tmp_path, "superk-control", "superk", 5611, order=50)
    make_module(tmp_path, "ls331-control", "ls331", 5643, order=50)
    make_module(tmp_path, "scan-core", "scanserver", 5551, order=1)
    return tmp_path


def test_unused_modules_do_not_use_up_the_range(dev):
    # nothing free inside the range is nobody's default, so the first claim
    # takes the default of a module that has never been started here
    assert ports(dev, "superk") == (5611, 5612)               # not started yet
    M.claim_ports(["superk"], root=dev)
    M.claim_ports(["ls331"], root=dev)
    assert ports(dev, "superk") == (5553, 5554)
    assert ports(dev, "ls331") == (5555, 5556)
    # the module whose default was taken now waits elsewhere, without a clash
    found = M.discover(dev)
    assert found.problems == []
    assert ports(dev, "m00") not in ((5553, 5554), (5555, 5556))


def test_a_running_service_keeps_its_ports(dev):
    # m00 (default 5553) runs and was never claimed: claimed where it runs,
    # and nobody else is given those ports
    notes = M.claim_ports(["superk"], running=["m00"], root=dev)
    assert ports(dev, "m00") == (5553, 5554)
    assert M.discover(dev).get("m00").ports_claimed
    assert ports(dev, "superk") == (5555, 5556)
    assert notes and "superk" in notes[0]


def test_an_instance_outside_the_range_moves_in_unless_fixed(slim):
    M.add_instance("kim", "T", 5647, root=slim)
    M.add_instance("kim", "keep", 5660, root=slim)
    M.set_ports("kim#keep", 5660, 5661, slim, fixed=True)
    M.claim_ports(["kim#T", "kim#keep"], root=slim)
    assert ports(slim, "kim#T") == (5553, 5554)
    assert ports(slim, "kim#keep") == (5660, 5661)


def test_a_coordinator_is_never_moved(slim):
    M.claim_ports(["scanserver", "superk", "kim"], root=slim)
    assert "scanserver" not in M.load_local(slim)["modules"]
    assert ports(slim, "scanserver") == (5551, 5552)
    assert 5551 not in ports(slim, "superk") and 5552 not in ports(slim, "superk")


def test_a_full_range_spills_above_and_says_so(slim):
    M.set_port_range(5553, 5554, slim)                         # room for one pair
    M.claim_ports(["kim"], root=slim)                          # 5567: outside, moves in
    assert ports(slim, "kim") == (5553, 5554)
    notes = M.claim_ports(["superk"], root=slim)
    assert ports(slim, "superk") == (5611, 5612)               # its own default, kept
    assert any("range 5553-5554 is full" in n for n in notes)


def test_the_range_setting(tmp_path):
    assert M.port_range(tmp_path) == M.DEFAULT_PORT_RANGE == (5550, 5600)
    M.set_port_range(6000, 6100, tmp_path)
    assert M.port_range(tmp_path) == (6000, 6100)
    assert M.get_setting("port_range", root=tmp_path) == "6000-6100"
    with pytest.raises(ValueError):
        M.set_port_range(6100, 6000, tmp_path)
    M.set_setting("port_range", "nonsense", tmp_path)
    assert M.port_range(tmp_path) == (5550, 5600)              # a bad value: default
    M.set_port_range(None, root=tmp_path)
    assert M.get_setting("port_range", root=tmp_path) is None


def test_automatic_again_forgets_the_choice(slim):
    M.set_ports("kim", 5580, 5581, slim)
    assert ports(slim, "kim") == (5580, 5581)
    M.set_ports("kim", None, None, slim)
    m = M.discover(slim).get("kim")
    assert (m.cmd, m.pub) == (5567, 5568) and not m.ports_claimed


def test_a_moved_instrument_on_a_watched_server_is_updated_not_duplicated(tmp_path):
    inst = {"signaloc_T": {"host": "", "cmd": 5647, "pub": 5648, "name": "Signaloc (T)",
                           "key": "signaloc"}}
    added, _ = M.add_remotes_from_server(inst, "10.0.0.5", root=tmp_path)
    assert added == ["signaloc@10.0.0.5:5647"]
    inst["signaloc_T"].update(cmd=5553, pub=5554)              # the lab PC moved it
    added, skipped = M.add_remotes_from_server(inst, "10.0.0.5", root=tmp_path)
    assert added == ["signaloc@10.0.0.5:5553"] and skipped == []
    remote = M.load_local(tmp_path)["remote"]
    assert [(r["cmd"], r["pub"]) for r in remote] == [(5553, 5554)]
