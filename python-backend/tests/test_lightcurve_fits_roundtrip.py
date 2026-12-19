"""Round-trip measured RXTE light curves through the desktop FITS services."""

from hashlib import sha256

from astropy.io import fits
import numpy as np
import pytest
from stingray.io import lcurve_from_fits

from services.curve_exposure import measurement_variance
from services.curve_transforms import CurveTransformRequest, CurveTransformService, observed_runs
from services.io_utility_service import IOUtilityService
from services.lightcurve_files import describe_lightcurve_hdus, read_lightcurve_fits
from services.lightcurve_service import LightcurveService
from services.state_manager import StateManager
from tests.mission_rxte import reference_events
from tests.mission_session import grant, grant_session as grant_session
from tests.test_curve_corrections import baseline_source, dense_baseline, measured_fits
from tests.test_curve_transforms import apply, install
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


@pytest.mark.parametrize(
    "field,infer,explicit",
    [("RATE", False, False), ("FRACEXP", False, False),
     ("RATE", True, False), ("FRACEXP", True, True)],
)
def test_integer_missing_bins_keep_the_measured_grid(tmp_path, field, infer, explicit):
    source = tmp_path / "m82.lc"
    reference, counts, _ = measured_fits(source)
    target = tmp_path / "missing.lc"
    with fits.open(source) as hdus:
        rate = hdus["RATE"]
        columns = list(rate.columns)
        index = rate.columns.names.index(field)
        scale = 2 if field == "RATE" else 1 / 16
        codes = (rate.data[field] / scale).astype(np.int32)
        np.testing.assert_array_equal(codes * scale, rate.data[field])
        columns[index] = fits.Column(
            name=field, format="J", unit=columns[index].unit, array=codes
        )
        hdus["RATE"] = fits.BinTableHDU.from_columns(columns, header=rate.header)
        hdus["RATE"].header[f"TSCAL{index + 1}"] = scale
        hdus["RATE"].header[f"TNULL{index + 1}"] = int(codes[0])
        if infer:
            del hdus["GTI"]
        hdus.writeto(target, checksum=True)
    missing = codes == codes[0]
    accepted = reference.exposure_accepted & ~missing
    assert 0 < accepted.sum() < reference.exposure_accepted.sum()
    with target.open("rb") as stream:
        actual, record, _ = read_lightcurve_fits(
            stream, mjdref=float(reference.mjdref) if explicit else None
        )
    np.testing.assert_array_equal(actual.time, reference.time)
    if infer:
        boundaries = np.flatnonzero(np.diff(np.r_[False, accepted, False]))
        start = reference.time[0] - reference.dt / 2
        expected = start + boundaries.reshape(-1, 2) * reference.dt
        np.testing.assert_array_equal(actual.gti, expected)
    else:
        np.testing.assert_array_equal(actual.gti, reference.gti)
    np.testing.assert_array_equal(actual.exposure_accepted, accepted)
    assert record["excluded_bins"] == int((~accepted).sum())
    np.testing.assert_array_equal(actual.counts[~accepted], 0)
    np.testing.assert_array_equal(actual.counts_err[~accepted], 0)
    np.testing.assert_array_equal(actual.counts[accepted], counts[accepted])
    np.testing.assert_array_equal(actual.counts_err[accepted], np.sqrt(counts[accepted]))
    if field == "FRACEXP":
        assert np.isnan(actual.input_frac_exp[missing]).all()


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


def test_generic_fits_retains_exposure_state(grant_session, tmp_path):
    grant_session.submit(_exposure, tmp_path).result(timeout=60)


def _export_import(state, name, directory):
    dest = directory / f"{name}.fits"
    response = IOUtilityService(state).export_object(
        "lightcurve", name, "fits", str(dest), grant(dest, "write"),
        expected_result_id=state.get_lightcurve_identity(name),
    )
    assert response["success"], response
    copy = name + "_copy"
    loaded = LightcurveService(state).load_lightcurve_file(str(dest), grant(dest, "read"), copy)
    assert loaded["success"], loaded
    return state.get_lightcurve_data(copy)


def _exposure(directory):
    source = directory / "m82.lc"
    expected, counts, _ = measured_fits(source)
    state = StateManager()
    loaded = LightcurveService(state).load_lightcurve_file(str(source), grant(source, "read"), "live")
    assert loaded["success"], loaded
    assert loaded["data"]["n_accepted"] == 99
    accepted = expected.exposure_accepted
    assert loaded["data"]["count_rate_mean"] == float(np.mean(expected.counts[accepted] / expected.dt))
    copy = _export_import(state, "live", directory)
    indices, breaks = observed_runs(copy)
    np.testing.assert_array_equal(indices, np.delete(np.arange(100), 10))
    np.testing.assert_array_equal(breaks, [0, 10, 99])
    for key in ("counts", "counts_err", "input_frac_exp", "exposure_accepted", "time", "gti"):
        np.testing.assert_array_equal(getattr(copy, key), getattr(expected, key))
    assert copy.frac_exp is None
    record = copy.result_identity["inputs"][0]
    assert record["excluded_bins"] == 1 and record["exposure_scaled"]
    args = dict(name="live_copy", expected_result_id=state.get_lightcurve_identity("live_copy"))
    apply(state, args, "exposure", "clean", min_exposure=0.9)
    clean = state.get_lightcurve_data("clean")
    np.testing.assert_array_equal(clean.counts, (counts / expected.input_frac_exp)[indices])
    np.testing.assert_array_equal(clean.counts_err, expected.counts_err[indices])


def test_raw_exposure_scales_once_after_import(grant_session, tmp_path):
    grant_session.submit(_raw, tmp_path).result(timeout=60)


def _raw(directory):
    state = StateManager()
    install(state, "raw")
    original = state.get_lightcurve_data("raw")
    copy = _export_import(state, "raw", directory)
    np.testing.assert_array_equal(copy.frac_exp, original.frac_exp)
    assert getattr(copy, "input_frac_exp", None) is None
    np.testing.assert_array_equal(copy.counts, original.counts)
    args = dict(name="raw_copy", expected_result_id=state.get_lightcurve_identity("raw_copy"))
    apply(state, args, "exposure", "scaled", min_exposure=0.75)
    result = state.get_lightcurve_data("scaled")
    pick = [2, 3, 4, 8, 9, 10, 11]
    expected = original.counts[pick] / original.frac_exp[pick]
    np.testing.assert_allclose(result.counts, expected, rtol=2e-16, atol=0)


def test_imported_baseline_cannot_be_subtracted_twice(grant_session, tmp_path):
    grant_session.submit(_baseline, tmp_path).result(timeout=60)


def _refuse_repeat(state, name, method, **options):
    response = CurveTransformService(state).run(
        CurveTransformRequest(
            name=name, expected_result_id=state.get_lightcurve_identity(name),
            method=method, output_name="again", **options,
        )
    )
    assert not response["success"] and "already subtracted" in str(response)
    assert not state.get_lightcurve_identity("again")


def _baseline(directory):
    state = StateManager()
    args = baseline_source(state)
    apply(state, args, "baseline", "residual")
    copy = _export_import(state, "residual", directory)
    _refuse_repeat(
        state, "residual_copy", "baseline", smoothing=250.0, asymmetry=0.04, iterations=6
    )
    raw = state.get_lightcurve_data("signal").counts
    expected = np.r_[dense_baseline(raw[:7]), dense_baseline(raw[9:])]
    np.testing.assert_allclose(copy.baseline_counts, expected, rtol=1e-10)
    np.testing.assert_array_equal(copy.baseline_counts, state.get_lightcurve_data("residual").baseline_counts)
    np.testing.assert_array_equal(copy.counts_err, np.sqrt(np.r_[raw[:7], raw[9:]]))


def test_background_controls_and_correction_survive_import(grant_session, tmp_path):
    grant_session.submit(_background, tmp_path).result(timeout=60)


def _background(directory):
    state = StateManager()
    install(state, "bands")
    original = state.get_lightcurve_data("bands")
    copy = _export_import(state, "bands", directory)
    for key in ("bg_counts", "bg_ratio"):
        np.testing.assert_array_equal(getattr(copy, key), getattr(original, key))
    args = dict(name="bands_copy", expected_result_id=state.get_lightcurve_identity("bands_copy"))
    (product,) = apply(state, args, "exposure", "scaled", min_exposure=0.75)
    apply(state, dict(name="scaled", expected_result_id=product["result_id"]), "subtract_background", "net")
    net = _export_import(state, "net", directory)
    _refuse_repeat(state, "net_copy", "subtract_background")
    pick = [2, 3, 4, 8, 9, 10, 11]
    raw, control, live = (v[pick] for v in (original.counts, original.bg_counts, original.frac_exp))
    for key, values in (
        ("counts", (raw - control) / live),
        ("counts_err", np.sqrt(raw + control) / live),
        ("background_estimate", control / live),
        ("background_error", np.sqrt(control) / live),
    ):
        np.testing.assert_allclose(getattr(net, key), values, rtol=1e-14, atol=1e-14)
        np.testing.assert_array_equal(getattr(net, key), getattr(state.get_lightcurve_data("net"), key))


def test_inspecting_errors_keeps_poisson_model(grant_session, tmp_path):
    grant_session.submit(_poisson, tmp_path).result(timeout=60)


def _poisson(directory):
    events = reference_events()
    curve = events.to_lc(dt=0.125)
    for attr in ("mission", "instr", "timesys", "timeref", "ephem"):
        setattr(curve, attr, getattr(events, attr))
    state = StateManager()
    state.add_lightcurve_data("viewed", curve)
    displayed = curve.counts_err.copy()
    copy = _export_import(state, "viewed", directory)
    assert copy.err_dist == curve.err_dist == "poisson"
    np.testing.assert_array_equal(copy.counts_err, displayed)
    np.testing.assert_array_equal(measurement_variance(copy, slice(None)), curve.counts)
    with fits.open(directory / "viewed.fits") as saved:
        header = saved["DATA"].header
        assert header["TELESCOP"] == events.mission and header["INSTRUME"] == events.instr
        assert header["ERR_DIST"] == "poisson"
        # Earlier v1 exports carry the model and labels only in METADATA.
        for key in ("TELESCOP", "INSTRUME", "ERR_DIST"):
            del header[key]
        saved.writeto(directory / "v1.fits", checksum=True)
    with (directory / "v1.fits").open("rb") as stream:
        old, _, _ = read_lightcurve_fits(stream)
    for restored in (copy, old):
        for attr in ("mission", "instr", "timesys", "timeref", "ephem", "err_dist"):
            assert getattr(restored, attr) == getattr(curve, attr)
        np.testing.assert_array_equal(restored.counts_err, displayed)
        np.testing.assert_array_equal(measurement_variance(restored, slice(None)), curve.counts)


def test_quiet_rxte_bins_distinguish_zero_errors_from_missing(tmp_path):
    events = reference_events()
    curve = events.to_lc(dt=1 / 32)[:7]
    left = curve.time[0] - curve.dt / 2
    right = curve.time[-1] + curve.dt / 2
    assert np.searchsorted(events.time, left) == np.searchsorted(events.time, right)
    np.testing.assert_array_equal(curve.counts, 0)
    for supplied in (True, False):
        columns = [
            fits.Column(name="TIME", format="D", unit="s", array=curve.time),
            fits.Column(name="RATE", format="D", unit="ct/s", array=curve.counts / curve.dt),
        ]
        if supplied:
            columns.append(fits.Column(name="ERROR", format="D", unit="ct/s",
                                       array=np.sqrt(curve.counts) / curve.dt))
        rate = fits.BinTableHDU.from_columns(columns, name="RATE")
        rate.header.update(
            TIMEUNIT="s", TIMEDEL=curve.dt, TSTART=left, TSTOP=right,
            TIMESYS=events.timesys, TIMEREF=events.timeref, MJDREF=float(events.mjdref),
            TELESCOP=events.mission, INSTRUME=events.instr,
        )
        dest = tmp_path / f"quiet-{supplied}.lc"
        fits.HDUList([fits.PrimaryHDU(), rate]).writeto(dest, checksum=True)
        direct = lcurve_from_fits(str(dest), ratecolumn="RATE")
        with dest.open("rb") as stream:
            actual, record, _ = read_lightcurve_fits(stream)
        np.testing.assert_array_equal(actual.time, direct["time"])
        np.testing.assert_array_equal(actual.counts, direct["counts"])
        np.testing.assert_array_equal(actual.gti, direct["gti"])
        if supplied:
            assert record["error_column"] == "ERROR"
            np.testing.assert_array_equal(actual.counts_err, direct["err"])
            assert actual.err_dist == "gauss"
        else:
            assert record["error_column"] is None
            assert actual.err_dist == "poisson"
            np.testing.assert_array_equal(actual.counts_err, curve.counts_err)
