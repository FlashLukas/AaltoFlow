"""The .ini reader."""

from clMag.config import Config


def test_ini_saved_with_a_bom_loads(tmp_path):
    # Windows PowerShell's `Set-Content -Encoding utf8` and Notepad's "UTF-8
    # with BOM" start the file with EF BB BF; read as plain utf-8 that is text
    # before the first [section] and configparser refused the whole file. The
    # reader uses utf-8-sig, which skips a BOM if there is one.
    path = tmp_path / "clMag.ini"
    path.write_bytes(b"\xef\xbb\xbf[hardware]\r\nkepco_visa = GPIB0::7::INSTR\r\n")
    assert Config.load(str(path)).hardware.kepco_visa == "GPIB0::7::INSTR"
