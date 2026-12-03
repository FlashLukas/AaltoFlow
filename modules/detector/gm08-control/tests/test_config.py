"""Config: defaults, .ini round trip, and the bool / hex traps."""

from gm08.config import Config


def test_defaults():
    cfg = Config()
    assert (cfg.hardware.vid, cfg.hardware.pid) == (0x04D8, 0x0002)
    assert cfg.hardware.product_match == "Pic16C745"
    assert cfg.acquisition.readings >= 1 and cfg.acquisition.settle_s >= 0
    assert not hasattr(cfg, "meter")          # read-only: no meter settings to keep


def test_round_trip(tmp_path):
    cfg = Config()
    cfg.acquisition.readings = 7
    cfg.acquisition.settle_s = 1.5
    cfg.hardware.timeout_ms = 500
    cfg.hardware.poll_hz = 1.0
    cfg.ui.theme = "light"
    path = tmp_path / "c.ini"
    cfg.save(str(path))
    back = Config.load(str(path))
    assert back.acquisition.readings == 7
    assert back.acquisition.settle_s == 1.5
    assert back.hardware.timeout_ms == 500
    assert back.hardware.poll_hz == 1.0
    assert back.hardware.vid == 0x04D8
    assert back.ui.theme == "light"


def test_usb_ids_may_be_written_in_hex(tmp_path):
    path = tmp_path / "hex.ini"
    path.write_text("[hardware]\nvid = 0x04d8\npid = 0x0002\n", encoding="utf-8")
    back = Config.load(str(path))
    assert (back.hardware.vid, back.hardware.pid) == (0x04D8, 2)


def test_an_old_or_foreign_key_is_ignored(tmp_path):
    path = tmp_path / "old.ini"
    path.write_text("[hardware]\nresource = GPIB0::12::INSTR\ntimeout_ms = 700\n"
                    "[meter]\nmode = rms\n", encoding="utf-8")
    back = Config.load(str(path))
    assert back.hardware.timeout_ms == 700
    assert not hasattr(back.hardware, "resource")


def test_partial_ini_keeps_defaults(tmp_path):
    path = tmp_path / "partial.ini"
    path.write_text("[acquisition]\nreadings = 9\n", encoding="utf-8")
    back = Config.load(str(path))
    assert back.acquisition.readings == 9
    assert back.limits.readings_max == Config().limits.readings_max
