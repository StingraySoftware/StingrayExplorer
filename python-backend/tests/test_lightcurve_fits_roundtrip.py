"""Round-trip measured RXTE light curves through the desktop FITS services."""

from hashlib import sha256

from astropy.io import fits
import numpy as np

from services.io_utility_service import IOUtilityService
from services.lightcurve_files import describe_lightcurve_hdus, read_lightcurve_fits
from services.lightcurve_service import LightcurveService
from services.state_manager import StateManager
from tests.mission_session import grant, grant_session as grant_session
from tests.test_curve_corrections import measured_fits
from tests.test_lightcurve_gti_reference import selection


def test_exported_counts_uncertainties_survive_import(grant_session, tmp_path):
    grant_session.submit(_round_trip, tmp_path).result(timeout=60)


def _round_trip(directory):
    source = directory / "m82.lc"
    events, curve, windows = selection(source)
    state = StateManager()
    service = LightcurveService(state)
    loaded = service.load_lightcurve_file(str(source), grant(source, "read"), "m82")
    assert loaded["success"], loaded
    dest = directory / "m82.fits"
    original = state.get_lightcurve_identity("m82")
    exported = IOUtilityService(state).export_object(
        "lightcurve", "m82", "fits", str(dest), grant(dest, "write"),
        expected_result_id=original,
    )
    assert exported["success"], exported
    expected_err = np.sqrt(curve.counts)
    with fits.open(dest) as hdus:
        for hdu in hdus:
            assert hdu.verify_checksum() == hdu.verify_datasum() == 1
        np.testing.assert_array_equal(hdus["DATA"].data["counts_err"], expected_err)
    reread = service.load_lightcurve_file(str(dest), grant(dest, "read"), "reloaded")
    assert reread["success"], reread
    result = state.get_lightcurve_data("reloaded")
    assert state.get_lightcurve_identity("reloaded") != original
    record = result.result_identity["inputs"][0]
    assert record["sha256"] == sha256(dest.read_bytes()).hexdigest()
    assert record["error_column"] == "COUNTS_ERR"
    assert result.dt == curve.dt and result.mjdref == float(events.mjdref)
    np.testing.assert_array_equal(result.time, curve.time)
    np.testing.assert_array_equal(result.gti, windows)
    np.testing.assert_array_equal(result.counts, curve.counts)
    np.testing.assert_array_equal(result.counts_err, expected_err)
    assert result.err_dist == "gauss"


def test_mixed_case_exposure_matches_stingray(tmp_path):
    source = tmp_path / "rxte.lc"
    expected, counts, _ = measured_fits(source)
    target = tmp_path / "mixed.lc"
    with fits.open(source) as hdus:
        for name in ("FRACEXP", "ERROR", "RATE", "TIME"):
            hdus["RATE"].columns.change_name(name, name.title())
        hdus.writeto(target, checksum=True)
    with fits.open(target) as hdus:
        assert describe_lightcurve_hdus(hdus)[0]["has_fracexp"]
    with target.open("rb") as stream:
        actual, record, _ = read_lightcurve_fits(stream, mjdref=float(expected.mjdref))
    assert record["reader"] == "application_ogip"
    assert record["error_column"] == "ERROR" and record["excluded_bins"] == 1
    assert actual.counts[0] == counts[0] / (15 / 16)
    for attr in ("time", "counts", "counts_err", "input_frac_exp", "exposure_accepted", "gti"):
        np.testing.assert_array_equal(getattr(actual, attr), getattr(expected, attr))
