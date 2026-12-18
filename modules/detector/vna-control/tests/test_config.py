"""Config round-trips through .ini, including the bool and str fields."""

from vna.config import Config


def test_round_trip(tmp_path):
    cfg = Config()
    cfg.sweep.points = 401
    cfg.sweep.ifbw_Hz = 1234.5
    cfg.acquisition.continuous = False          # bool("False") is True -- must survive
    cfg.field.source = "manual"
    cfg.sample.alpha = 2.5e-4
    cfg.sample.geometry = "out_of_plane"
    cfg.line.delay_ns = 0.0
    cfg.sweep.sparam = "S12"
    cfg.field.mag2d_pub_port = 15999
    cfg.field.manual_angle_deg = -45.0
    cfg.sample.hk_mT, cfg.sample.easy_axis_deg = 5.0, 30.0
    cfg.hardware.cal_set = "{A1B2C3}"
    cfg.hardware.data_format = "ASCII"
    path = tmp_path / "vna.ini"
    cfg.save(str(path))

    back = Config.load(str(path))
    assert back.sweep.sparam == "S12" and back.field.mag2d_pub_port == 15999
    assert back.field.manual_angle_deg == -45.0
    assert (back.sample.hk_mT, back.sample.easy_axis_deg) == (5.0, 30.0)
    assert back.hardware.cal_set == "{A1B2C3}" and back.hardware.data_format == "ASCII"
    assert back.hardware.visa_resource == "N5222A"
    assert back.sweep.points == 401 and isinstance(back.sweep.points, int)
    assert back.sweep.ifbw_Hz == 1234.5
    assert back.acquisition.continuous is False
    assert back.field.source == "manual"
    assert back.sample.alpha == 2.5e-4
    assert back.sample.geometry == "out_of_plane"
    assert back.line.delay_ns == 0.0


def test_missing_sections_keep_defaults(tmp_path):
    path = tmp_path / "partial.ini"
    path.write_text("[sweep]\npoints = 201\n", encoding="utf-8")
    cfg = Config.load(str(path))
    assert cfg.sweep.points == 201
    assert cfg.sample.ms_mT == Config().sample.ms_mT


# Windows PowerShell's `Set-Content -Encoding utf8` and Notepad's "UTF-8 with
# BOM" start a file with the bytes EF BB BF (a byte-order mark). Read as plain
# utf-8 they became text BEFORE the first [section], and configparser refused
# the whole file: the service did not start (found writing the install guide,
# 2026-12-19). The readers now use utf-8-sig, which skips a BOM if there is one.
BOM = b"\xef\xbb\xbf"


def test_ini_saved_with_a_bom_loads(tmp_path):
    path = tmp_path / "vna.ini"
    path.write_bytes(BOM + b"[hardware]\r\ndriver = s5085\r\n\r\n[field]\r\nsource = manual\r\n")
    cfg = Config.load(str(path))
    assert (cfg.hardware.driver, cfg.field.source) == ("s5085", "manual")


def test_choices_saved_into_an_ini_with_a_bom(tmp_path):
    # save_choices edits the file line by line; with the BOM glued to the
    # first line it did not see "[sweep]" there and appended a SECOND [sweep],
    # which configparser then refuses as a duplicate section.
    from vna.config import save_choices, saved_choices
    path = tmp_path / "vna.ini"
    path.write_bytes(BOM + b"[sweep]\r\nsparam = S11\r\n")
    sweep = Config().sweep
    sweep.sparam = "S21"
    save_choices(str(path), sweep)
    text = path.read_bytes()
    assert not text.startswith(BOM)               # saved back as plain utf-8
    assert text.count(b"[sweep]") == 1
    assert Config.load(str(path)).sweep.sparam == "S21"
    assert "sparam" in saved_choices(str(path))
