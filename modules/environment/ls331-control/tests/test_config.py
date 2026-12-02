"""Config defaults and INI save/load round-trip (including the bool fields)."""

from ls331.config import Config, Hardware, Limits, Sim, Temperature, _cast
from ls331.net.protocol import apply_config_dict, config_to_dict


def test_defaults_are_the_agreed_ones():
    cfg = Config()
    assert isinstance(cfg.temperature, Temperature) and isinstance(cfg.limits, Limits)
    assert isinstance(cfg.hardware, Hardware) and isinstance(cfg.sim, Sim)
    # reached = within 0.1 K for 30 s
    assert cfg.temperature.tolerance_K == 0.1 and cfg.temperature.stable_time_s == 30.0
    # the envelope: 0..325 K, every heater range allowed
    assert cfg.limits.setpoint_min_K == 0.0 and cfg.limits.setpoint_max_K == 325.0
    assert cfg.limits.max_heater_range == "high"
    # stopping the service leaves the 331 regulating (see the README)
    assert cfg.hardware.heater_off_on_shutdown is False
    # the 331 asks for >= 50 ms between commands; RS-232 at 9600
    assert cfg.hardware.command_gap_s >= 0.05 and cfg.hardware.baud == 9600
    assert cfg.sim.bath_K == 4.2


def test_save_load_roundtrip(tmp_path):
    cfg = Config()
    cfg.temperature.tolerance_K = 0.05
    cfg.limits.setpoint_max_K = 300.0
    cfg.limits.max_heater_range = "medium"
    cfg.hardware.resource = "ASRL7::INSTR"
    cfg.hardware.timeout_ms = 4000
    cfg.hardware.heater_off_on_shutdown = True
    cfg.sim.bath_K = 77.0
    cfg.ui.theme = "light"

    path = tmp_path / "ls331.ini"
    cfg.save(str(path))
    back = Config.load(str(path))

    assert back.temperature.tolerance_K == 0.05
    assert back.limits.setpoint_max_K == 300.0
    assert back.limits.max_heater_range == "medium"
    assert back.hardware.resource == "ASRL7::INSTR"
    assert back.hardware.timeout_ms == 4000 and isinstance(back.hardware.timeout_ms, int)
    # the important edge case: bools survive the string round-trip, BOTH ways
    assert back.hardware.heater_off_on_shutdown is True
    cfg2 = Config()
    cfg2.save(str(tmp_path / "f.ini"))
    assert Config.load(str(tmp_path / "f.ini")).hardware.heater_off_on_shutdown is False
    assert back.sim.bath_K == 77.0
    assert back.ui.theme == "light"


def test_bool_cast_parses_the_text():
    assert _cast("False", "bool") is False
    assert _cast("false", "bool") is False
    assert _cast("0", "bool") is False
    assert _cast("True", "bool") is True
    assert _cast("on", "bool") is True


def test_missing_file_gives_defaults(tmp_path):
    back = Config.load(str(tmp_path / "nope.ini"))
    assert back.hardware.resource == Hardware().resource


def test_every_group_travels_over_the_wire():
    """gotcha #4: a group missing from config_to_dict silently does not travel."""
    d = config_to_dict(Config())
    assert set(d) == set(Config._GROUPS)
    cfg = Config()
    d["hardware"]["timeout_ms"] = 2500.0             # JSON has one number type
    d["hardware"]["heater_off_on_shutdown"] = "true"
    d["sim"]["bath_K"] = 77
    apply_config_dict(cfg, d)
    assert cfg.hardware.timeout_ms == 2500 and isinstance(cfg.hardware.timeout_ms, int)
    assert cfg.hardware.heater_off_on_shutdown is True
    assert cfg.sim.bath_K == 77.0 and isinstance(cfg.sim.bath_K, float)
