"""Config round-trips through .ini, including the bool and str fields."""

from ueye.config import Config, _cast


def test_ini_round_trip(tmp_path):
    cfg = Config()
    cfg.view.live_at_start = False
    cfg.scan.image_binning = 8
    cfg.analysis.roi_w = 100
    cfg.acquisition.timeout_s = 12.5
    cfg.saving.folder = r"C:\data\pics"
    cfg.sim.spot_sigma_px = 22.0
    cfg.hardware.serial = "4002000001"
    cfg.hardware.color = "mono"
    cfg.limits.gain_max = 80
    cfg.ui.theme = "light"
    path = tmp_path / "ueye.ini"
    cfg.save(str(path))
    back = Config.load(str(path))
    # the bool: bool("False") is True, so this would be True if cast naively
    assert back.view.live_at_start is False
    assert back.scan.image_binning == 8 and isinstance(back.scan.image_binning, int)
    assert back.analysis.roi_w == 100 and back.acquisition.timeout_s == 12.5
    assert back.saving.folder == r"C:\data\pics" and back.sim.spot_sigma_px == 22.0
    assert back.hardware.serial == "4002000001" and back.hardware.color == "mono"
    assert back.limits.gain_max == 80 and back.ui.theme == "light"


def test_missing_groups_and_keys_keep_defaults(tmp_path):
    path = tmp_path / "partial.ini"
    path.write_text("[scan]\nimage_binning = 2\n", encoding="utf-8")
    cfg = Config.load(str(path))
    assert cfg.scan.image_binning == 2
    assert cfg.view.live_at_start is True and cfg.hardware.camera_id == 0


def test_cast_bools():
    for text in ("False", "false", "0", "no", "off", ""):
        assert _cast(text, "bool") is False
    for text in ("True", "yes", "1", "on"):
        assert _cast(text, "bool") is True
    assert _cast("5e-3", "float") == 0.005 and _cast("7.0", "int") == 7
