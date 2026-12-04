"""'Save data (.nc)...' writes a COPY whose run name is its file name.

Found on the rig 2026-12-04: a copy saved as scan.nc kept the scan's run name, so the
Data tab (which lists a file by the run name stored in it) showed it as one
more run of the same scan and "scan.nc" was nowhere to be found. Now the copy
is named after its file; the live scan's dataset is never renamed.
"""

from __future__ import annotations

import numpy as np
import xarray as xr

from scan_core.autosave import write_copy


def _scan(name="MO_loop"):
    ds = xr.Dataset({"r": ("field", np.arange(5.0))},
                    coords={"field": np.linspace(-1, 1, 5)})
    ds.attrs["name"] = name
    return ds


def test_the_copy_takes_its_file_name_and_the_scan_keeps_its_own(tmp_path):
    ds = _scan()
    out = write_copy(ds, tmp_path / "scan.nc")
    with xr.open_dataset(out) as back:
        assert back.attrs["name"] == "scan"
        np.testing.assert_array_equal(back["r"].values, ds["r"].values)
    assert ds.attrs["name"] == "MO_loop"          # the live dataset untouched


def test_saving_onto_the_scans_own_file_renames_nothing(tmp_path):
    own = tmp_path / "095635_MO_loop.nc"
    ds = _scan()
    ds.to_netcdf(own)
    write_copy(ds, own, own_path=own)
    with xr.open_dataset(own) as back:
        assert back.attrs["name"] == "MO_loop"


def test_the_copy_keeps_the_encoding_frames_are_found_through(tmp_path):
    # a camera map's frames are found through ds.encoding (framestore.frames_of)
    ds = _scan()
    ds.encoding["marker"] = {"kept": True}
    seen = {}
    import scan_core.autosave as A
    real = A.write_dataset
    try:
        A.write_dataset = lambda d, p: seen.setdefault("enc", dict(d.encoding)) or p
        write_copy(ds, tmp_path / "copy.nc")
    finally:
        A.write_dataset = real
    assert seen["enc"].get("marker") == {"kept": True}
