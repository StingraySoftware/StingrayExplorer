"""Check the GX 349+2 EPN light curve, two native saves and the FITS receipt."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZipFile

from astropy.io import fits
import numpy as np
import stingray
from stingray.io import lcurve_from_fits

from services.curve_transforms import observed_runs
from services.lightcurve_files import read_lightcurve_fits
from services.project_archive import ArrayReader, verify
from services.project_service import decode


DIGEST = "e7bc86afc3621ba9dc26c3e5e8820fffd7475c2f4910f426c21aa0018ec1baa7"


def check(directory, *, readback=False):
    source = directory / "PN_source_lightcurve_raw.lc"
    assert sha256(source.read_bytes()).hexdigest() == DIGEST
    with fits.open(source) as hdus:
        hdus.verify("exception")
        assert hdus[0].header["OBS_ID"] == "0506110101"
        assert hdus[0].header["OBJECT"] == "GX 349+2"
        rate = hdus["RATE"]
        assert rate.header["DSTYP2"] == "TIME" and rate.header["DSREF2"] == ":STDGTI04"
        assert rate.header["DSVAL2"] == "TABLE" and rate.header["TIMEDEL"] == 100
        assert rate.columns["TIME"].unit == "s"
        for key in ("RATE", "ERROR"):
            assert rate.columns[key].unit == "count/s"
        expected = {
            "time": rate.data["TIME"].copy(),
            "counts": rate.data["RATE"].astype(float) * 100,
            "counts_err": rate.data["ERROR"].astype(float) * 100,
        }
        windows = hdus["STDGTI04"].data
        intervals = np.column_stack([windows[key] for key in ("START", "STOP")])
        assert len(windows) == 9731 and len(rate.data) == 226
        assert np.all(intervals[1:, 0] > intervals[:-1, 1])
        lengths = np.diff(intervals, axis=1)
        assert np.all((lengths > 0) & (lengths < 100))
    direct = lcurve_from_fits(
        str(source),
        ratehdu=1,
        ratecolumn="RATE",
        gtistring="STDGTI04",
        fracexp_limit=0.9,
    )
    for key, values in expected.items():
        np.testing.assert_array_equal(
            direct["err" if key == "counts_err" else key], values
        )
    np.testing.assert_array_equal(direct["gti"], intervals)
    assert direct["dt"] == 100 and direct["mjdref"] == 50814

    with fits.open(directory / "gx349_epn.fits") as saved:
        for hdu in saved:
            assert hdu.verify_checksum() == hdu.verify_datasum() == 1
        data = saved["DATA"]
        gti = saved["GTI"]
        for hdu in (data, gti):
            hdr = hdu.header
            assert hdr["TIMESYS"] == "TT" and hdr["TIMEREF"] == "LOCAL"
            assert hdr["MJDREF"] == 50814 and hdr["TIMEUNIT"] == "s"
        assert data.header["TIMEDEL"] == 100
        for key, values in expected.items():
            assert data.columns[key].unit == ("s" if key == "time" else "count")
            np.testing.assert_array_equal(data.data[key], values)
        for i, key in enumerate(("START", "STOP")):
            assert gti.columns[key].unit == "s"
            np.testing.assert_array_equal(gti.data[key], intervals[:, i])
        meta = json.loads(saved["METADATA"].data["JSON"][0])
        assert meta["gti_status"] == "present" and meta["gti_time_unit"] == "s"
        np.testing.assert_array_equal(meta["gti"], intervals)
        identity = meta["result_identity"]
        assert identity["inputs"][0]["sha256"] == DIGEST
        assert identity["inputs"][0]["gti_extension"] == "STDGTI04"
        assert any("No single GTI" in item for item in identity["warnings"])

    with (directory / "gx349_epn.fits").open("rb") as stream:
        imported, record, _ = read_lightcurve_fits(stream)
    assert record["error_column"] == "COUNTS_ERR" and imported.err_dist == "gauss"
    assert imported.dt == 100 and imported.mjdref == 50814
    assert (imported.timesys, imported.timeref) == ("TT", "LOCAL")
    assert (imported.mission, imported.instr) == ("XMM", "EPN")
    for key, values in expected.items():
        np.testing.assert_array_equal(getattr(imported, key), values)
    np.testing.assert_array_equal(imported.gti, intervals)

    projects = [
        (name, "gx349_epn", identity)
        for name in ("gx349.srproj", "gx349-reopened.srproj")
    ]
    if readback:
        with fits.open(directory / "gx349_check.fits") as saved:
            for hdu in saved:
                assert hdu.verify_checksum() == hdu.verify_datasum() == 1
            header = saved["DATA"].header
            assert header["TELESCOP"] == "XMM" and header["INSTRUME"] == "EPN"
            assert header["ERR_DIST"] == "gauss" and header["TIMEDEL"] == 100
            for table in (saved["DATA"], saved["GTI"]):
                assert table.header["TIMESYS"] == "TT" and table.header["TIMEREF"] == "LOCAL"
                assert table.header["MJDREF"] == 50814 and table.header["TIMEUNIT"] == "s"
            for key, values in expected.items():
                assert saved["DATA"].columns[key].unit == ("s" if key == "time" else "count")
                np.testing.assert_array_equal(saved["DATA"].data[key], values)
            for i, key in enumerate(("START", "STOP")):
                assert saved["GTI"].columns[key].unit == "s"
                np.testing.assert_array_equal(saved["GTI"].data[key], intervals[:, i])
            meta = json.loads(saved["METADATA"].data["JSON"][0])
            np.testing.assert_array_equal(meta["gti"], intervals)
            fresh = meta["result_identity"]
            assert fresh["result_id"] != identity["result_id"]
            record = fresh["inputs"][0]
            assert record["sha256"] == sha256((directory / "gx349_epn.fits").read_bytes()).hexdigest()
            assert record["error_column"] == "COUNTS_ERR" and record["err_dist"] == "gauss"
            assert record["gti_extension"] == "GTI"
            assert any("No single GTI" in item for item in fresh["warnings"])
        projects.extend(
            (name, "gx349_check", fresh)
            for name in ("gx349-check.srproj", "gx349-verified.srproj")
        )
        print("Readback", fresh["result_id"], record["sha256"])

    for name, key_name, expected_identity in projects:
        with ZipFile(directory / name) as archive:
            manifest = verify(archive, allocating=True)
            state = decode(manifest["state"], arrays=ArrayReader(archive, manifest))
        curve = state["lightcurve_data"][key_name]
        assert curve.result_identity == expected_identity
        assert (curve.mission, curve.instr, curve.timesys, curve.timeref) == (
            "XMM",
            "EPN",
            "TT",
            "LOCAL",
        )
        assert curve.dt == 100 and curve.mjdref == 50814 and curve.err_dist == "gauss"
        for key, values in expected.items():
            np.testing.assert_array_equal(getattr(curve, key), values)
        np.testing.assert_array_equal(curve.gti, intervals)
        try:
            observed_runs(curve)
        except ValueError as exc:
            assert "no complete bins" in str(exc)
        else:
            raise AssertionError("A 100 s bin cannot fit inside these GTIs")
    print(
        stingray.__version__,
        identity["result_id"],
        len(intervals),
        lengths.sum(),
        "GTI seconds",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--readback", action="store_true")
    args = parser.parse_args()
    check(args.directory, readback=args.readback)
