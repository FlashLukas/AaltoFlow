"""Config defaults and INI save/load round-trip (including the bool field)."""

from pem100.config import Config, Sim, Limits, Hardware


def test_defaults():
    cfg = Config()
    assert isinstance(cfg.sim, Sim)
    assert isinstance(cfg.limits, Limits)
    assert isinstance(cfg.hardware, Hardware)
    assert cfg.sim.inhibited is False
    assert cfg.sim.retardation_waves == 0.383        # J0 zero, the MOKE setting
    assert (cfg.limits.retardation_min_waves, cfg.limits.retardation_max_waves) == (0.0, 1.0)


def test_save_load_roundtrip(tmp_path):
    cfg = Config()
    cfg.sim.wavelength_nm = 800.0
    cfg.sim.inhibited = True
    cfg.limits.wavelength_max_nm = 1100.0
    cfg.hardware.port = "COM7"
    cfg.hardware.set_attempts = 5
    path = tmp_path / "pem100.ini"
    cfg.save(str(path))
    back = Config.load(str(path))
    assert back.sim.wavelength_nm == 800.0
    assert back.sim.inhibited is True            # a bool survives the string round-trip
    assert back.limits.wavelength_max_nm == 1100.0
    assert back.hardware.port == "COM7"
    assert back.hardware.set_attempts == 5 and isinstance(back.hardware.set_attempts, int)


def test_bool_false_roundtrip(tmp_path):
    cfg = Config()
    cfg.sim.inhibited = False
    path = tmp_path / "pem100.ini"
    cfg.save(str(path))
    assert Config.load(str(path)).sim.inhibited is False


def test_ui_theme_default_and_roundtrip(tmp_path):
    cfg = Config()
    assert cfg.ui.theme == "dark"
    cfg.ui.theme = "light"
    path = tmp_path / "pem100.ini"
    cfg.save(str(path))
    assert Config.load(str(path)).ui.theme == "light"
