"""Independent references for corrections of stored light curves."""

import numpy as np
import pytest
from stingray import Lightcurve

from services.curve_transforms import CurveTransformRequest, CurveTransformService
from services.state_manager import StateManager
from tests.mission_rxte import reference_events
from tests.test_curve_transforms import apply, install, sampled_bands


def test_raw_gaussian_exposure_and_idempotent_selection():
    state = StateManager()
    args = install(state)
    initial = state.get_lightcurve_data("base")
    original = initial.counts.copy()
    (product,) = apply(state, args, "exposure", "scaled", min_exposure=0.75)
    curve = state.get_lightcurve_data("scaled")
    pick = [2, 3, 4, 8, 9, 10, 11]
    fractions = initial.frac_exp[pick]
    np.testing.assert_array_equal(curve.gti, initial.gti[0, 0] + np.array([[1, 2.5], [4, 6]]))
    np.testing.assert_allclose(curve.counts, original[pick] / fractions)
    np.testing.assert_allclose(curve.counts_err, np.sqrt(original[pick]) / fractions)
    np.testing.assert_array_equal(curve.input_frac_exp, fractions)
    np.testing.assert_array_equal(initial.counts, original)
    assert curve.frac_exp is None
    assert curve.err_dist == "gauss"
    apply(
        state,
        dict(name="scaled", expected_result_id=product["result_id"]),
        "exposure",
        "next",
        min_exposure=0.75,
    )
    second = state.get_lightcurve_data("next")
    np.testing.assert_array_equal(second.counts, curve.counts)
    np.testing.assert_allclose(second.counts_err, curve.counts_err)


def test_zero_exposure_gap_and_poisson_errors():
    state = StateManager()
    events, edges, live, source, control = sampled_bands([0.5, 0, 0.25, 1], dt=1)
    raw = source + control
    curve = Lightcurve(
        edges[:-1] + 0.5, raw, dt=1, frac_exp=live, mjdref=events.mjdref,
        gti=edges[[[0, 4]]],
    )
    state.add_lightcurve_data("raw", curve)
    args = dict(name="raw", expected_result_id=state.get_lightcurve_identity("raw"))
    apply(state, args, "exposure", "scaled", min_exposure=0)
    output = state.get_lightcurve_data("scaled")
    pick = [0, 2, 3]
    np.testing.assert_array_equal(output.gti, edges[[[0, 1], [2, 4]]])
    np.testing.assert_array_equal(output.counts, raw[pick] / live[pick])
    np.testing.assert_allclose(output.counts_err, np.sqrt(raw[pick]) / live[pick])
    assert output.err_dist == "gauss"


def measured_fits(path, *, fractions=None):
    """Export a binned RXTE time selection as OGIP with explicit exposure."""
    from astropy.io import fits

    from services.lightcurve_files import read_lightcurve_fits

    if fractions is None:
        fractions = np.ones(100)
        fractions[[0, 10]] = [15 / 16, 0.5]
    events, edges, live, source, control = sampled_bands(fractions)
    counts = source + control
    dt = edges[1] - edges[0]
    hdu = fits.BinTableHDU.from_columns([
        fits.Column(name="TIME", format="D", unit="s", array=edges[:-1] + dt / 2),
        fits.Column(name="RATE", format="D", unit="ct/s", array=counts / dt),
        fits.Column(name="ERROR", format="D", unit="ct/s", array=np.sqrt(counts) / dt),
        fits.Column(name="FRACEXP", format="D", array=live),
    ], name="RATE")
    hdu.header.update(
        TIMEUNIT="s", TIMEDEL=float(dt), TSTART=float(edges[0]), TSTOP=float(edges[-1]),
        TIMEPIXR=0.5, MJDREF=float(events.mjdref), TIMESYS=events.timesys,
        TIMEREF=events.timeref, TELESCOP=events.mission, INSTRUME=events.instr,
    )
    gti = fits.BinTableHDU.from_columns([
        fits.Column(name="START", format="D", array=edges[:1]),
        fits.Column(name="STOP", format="D", array=edges[-1:]),
    ], name="GTI")
    fits.HDUList([fits.PrimaryHDU(), hdu, gti]).writeto(path, checksum=True)
    with path.open("rb") as stream:
        curve, provenance, _ = read_lightcurve_fits(stream)
    assert provenance["reader"] == "stingray.io.lcurve_from_fits"
    return curve, counts, edges


def test_retain_fits_scaling_and_exclude_failed_bins(tmp_path):
    curve, counts, edges = measured_fits(tmp_path / "m82.lc")
    state = StateManager()
    state.add_lightcurve_data("fits", curve)
    args = dict(name="fits", expected_result_id=state.get_lightcurve_identity("fits"))
    apply(state, args, "exposure", "good", min_exposure=0.9)
    result = state.get_lightcurve_data("good")
    assert len(result.time) == 99
    assert "Excluded 1 bin outside good times or failing exposure checks." in result.result_identity["warnings"]
    assert result.counts[0] == pytest.approx(counts[0] / 0.9375)
    assert result.counts_err[0] == pytest.approx(np.sqrt(counts[0]) / 0.9375)
    np.testing.assert_array_equal(
        result.gti, edges[[[0, 10], [11, 100]]]
    )
    assert np.all(result.exposure_accepted)


@pytest.mark.parametrize("bad", [None, np.nan, -1, 1.01, 0])
def test_bad_exposure_no_publication(bad):
    state = StateManager()
    args = install(state)
    curve = state.get_lightcurve_data("base")
    curve.frac_exp = None if bad is None else np.full(len(curve.time), bad)
    result = CurveTransformService(state).run(
        CurveTransformRequest(
            **args,
            method="exposure",
            output_name="out",
            min_exposure=0.5,
        )
    )
    assert not result["success"]
    assert state.list_lightcurve_names() == ["base"]


def background_pair(state):
    # Matched RXTE time bins with a negative net measurement in bin 83.
    # These are disjoint control bands, not an astrophysical sky estimate.
    events = reference_events()
    for name, band in (("source", [0, 64]), ("sky", [64, 256])):
        curve = events.filter_energy_range(band, use_pi=True).to_lc(dt=0.5)
        state.add_lightcurve_data(name, curve[82:86])
    return dict(
        name="source",
        expected_result_id=state.get_lightcurve_identity("source"),
        second_name="sky",
        second_result_id=state.get_lightcurve_identity("sky"),
        background_scale=0.25,
    )


def test_independent_curve_background_and_negative_net_counts():
    state = StateManager()
    args = background_pair(state)
    (product,) = apply(state, args, "subtract_background", "net")
    curve = state.get_lightcurve_data("net")
    np.testing.assert_array_equal(curve.counts, [6.5, -0.25, 2.25, 6.75])
    np.testing.assert_allclose(curve.counts_err, np.sqrt([9.625, 2.5625, 6.9375, 9.5625]))
    np.testing.assert_allclose(curve.background_estimate, [2.5, 2.25, 3.75, 2.25])
    assert curve.err_dist == "gauss"
    assert curve.result_identity["inputs"][1]["result_id"] == args["second_result_id"]
    result = CurveTransformService(state).run(
        CurveTransformRequest(
            **{**args, "name": "net", "expected_result_id": product["result_id"]},
            method="subtract_background",
            output_name="again",
        )
    )
    assert not result["success"] and not state.get_lightcurve_identity("again")


def test_stored_background_on_exposure_corrected_source():
    state = StateManager()
    args = install(state)
    (product,) = apply(state, args, "exposure", "full", min_exposure=0.75)
    apply(
        state,
        dict(name="full", expected_result_id=product["result_id"]),
        "subtract_background",
        "net",
    )
    result = state.get_lightcurve_data("net")
    curve = state.get_lightcurve_data("base")
    keep = [2, 3, 4, 8, 9, 10, 11]
    source, control = curve.counts[keep], curve.bg_counts[keep]
    fractions = curve.frac_exp[keep]
    np.testing.assert_allclose(result.counts, (source - control) / fractions)
    np.testing.assert_allclose(
        result.counts_err, np.sqrt(source + control) / fractions
    )
    assert np.all(curve.counts >= 0)


@pytest.mark.parametrize(
    "issue", ["clock", "width", "gap", "identity", "same", "scale", "exposure"]
)
def test_background_preflight(issue):
    state = StateManager()
    args = background_pair(state)
    sky = state.get_lightcurve_data("sky")
    if issue == "clock":
        sky.mjdref += 1
    if issue == "width":
        sky.dt = 0.25
    if issue == "gap":
        sky.gti = sky.gti[0, 0] + np.array([[0, 1], [1.5, 2]])
    if issue == "identity":
        args["second_result_id"] = "old"
    if issue == "same":
        args["second_name"] = "source"
    if issue == "scale":
        args["background_scale"] = 0
    if issue == "exposure":
        sky.frac_exp = np.array([1.0, 0.5, 1.0, 1.0])
    if issue in ("same", "scale"):
        with pytest.raises(ValueError):
            CurveTransformRequest(
                **args, method="subtract_background", output_name="net"
            )
    else:
        result = CurveTransformService(state).run(
            CurveTransformRequest(
                **args,
                method="subtract_background",
                output_name="net",
            )
        )
        assert not result["success"], result
    assert not state.get_lightcurve_identity("net")


def baseline_source(state):
    curve = reference_events().to_lc(dt=1)[:16]
    curve.gti = np.array([curve[:7].gti[0], curve[9:].gti[0]])
    state.add_lightcurve_data("signal", curve)
    return dict(
        name="signal",
        expected_result_id=state.get_lightcurve_identity("signal"),
        smoothing=250.0,
        asymmetry=0.04,
        iterations=6,
    )


def dense_baseline(values):
    second = np.diff(np.eye(len(values)), n=2, axis=0)
    weights = np.ones(len(values))
    for _ in range(6):
        system = np.diag(weights) + 250 * (second.T @ second)
        result = np.linalg.solve(system, weights * values)
        weights = np.where(values > result, 0.04, np.where(values < result, 0.96, 0))
    return result


def test_baseline_against_independent_dense_normal_equations():
    state = StateManager()
    args = baseline_source(state)
    apply(state, args, "baseline", "residual")
    curve = state.get_lightcurve_data("residual")
    original = state.get_lightcurve_data("signal").counts.copy()
    observed = np.r_[original[:7], original[9:]]
    expected = np.r_[dense_baseline(observed[:7]), dense_baseline(observed[7:])]
    np.testing.assert_array_equal(curve.gti, state.get_lightcurve_data("signal").gti)
    np.testing.assert_allclose(curve.baseline_counts, expected, rtol=1e-10)
    np.testing.assert_allclose(curve.counts, observed - expected, atol=1e-9)
    np.testing.assert_allclose(curve.counts_err, np.sqrt(observed))
    assert any("correlations" in w for w in curve.result_identity["warnings"])


def test_affine_baselines_and_short_run_refusal():
    state = StateManager()
    args = baseline_source(state)
    measured = reference_events().to_lc(dt=1 / 32)
    # A measured flat run and a three-bin nonzero slope.
    source = measured[:58]
    source.gti = np.array([measured[:7].gti[0], measured[55:58].gti[0]])
    assert np.all(source.counts[:7] == 0)
    slope = np.diff(source.counts[55:58])
    assert slope[0] == slope[1] != 0
    state.add_lightcurve_data("signal", source)
    args["expected_result_id"] = state.get_lightcurve_identity("signal")
    apply(state, args, "baseline", "flat")
    np.testing.assert_array_equal(state.get_lightcurve_data("flat").counts, 0)
    source.gti[0, 1] = measured[:2].gti[0, 1]
    response = CurveTransformService(state).run(
        CurveTransformRequest(**args, method="baseline", output_name="blocked")
    )
    assert not response["success"]
    assert not state.get_lightcurve_identity("blocked")


@pytest.mark.parametrize(
    "invalid",
    [{"smoothing": 0}, {"asymmetry": 1}, {"iterations": 1.5}, {"iterations": 101}],
)
def test_baseline_parameter_limits(invalid):
    with pytest.raises(ValueError):
        CurveTransformRequest(
            **{**baseline_source(StateManager()), **invalid},
            method="baseline",
            output_name="bad",
        )


def test_rebin_preserves_subtracted_background_and_standard_error():
    from services.lightcurve_service import LightcurveService

    state = StateManager()
    args = background_pair(state)
    apply(state, args, "subtract_background", "net")
    response = LightcurveService(state).rebin_lightcurve("net", 2, "coarse")
    assert response["success"], response
    curve = state.get_lightcurve_data("coarse")
    np.testing.assert_allclose(curve.counts, [6.25, 9])
    np.testing.assert_allclose(curve.background_estimate, [4.75, 6])
    np.testing.assert_allclose(curve.background_error, np.sqrt([19, 24]) / 4)
    np.testing.assert_allclose(curve.counts_err, np.sqrt([12.1875, 16.5]))


def test_rebin_cannot_erase_baseline_or_enable_second_fit():
    from services.lightcurve_service import LightcurveService

    state = StateManager()
    args = baseline_source(state)
    apply(state, args, "baseline", "residual")
    response = LightcurveService(state).rebin_lightcurve("residual", 2, "coarse")
    assert response["success"], response
    request = CurveTransformRequest(
        **{**args, "name": "coarse", "expected_result_id": response["data"]["result_id"]},
        method="baseline", output_name="again",
    )
    retried = CurveTransformService(state).run(request)
    assert not retried["success"]
    assert not state.get_lightcurve_identity("again")
    curve = state.get_lightcurve_data("coarse")
    counts = state.get_lightcurve_data("signal").counts
    summed = np.r_[counts[:6], counts[9:15]].reshape(-1, 2).sum(axis=1)
    np.testing.assert_allclose(curve.counts + curve.baseline_counts, summed)


def test_preview_preserves_grid_without_counting_failed_exposures(tmp_path):
    from services.lightcurve_service import LightcurveService

    curve, counts, _ = measured_fits(tmp_path / "m82.lc")
    state = StateManager()
    state.add_lightcurve_data("input", curve)
    service = LightcurveService(state)
    accepted = curve.input_frac_exp >= 0.9
    expected = (counts / curve.input_frac_exp)[accepted]
    for cap, step in ((0, 1), (50, 2), (34, 3)):
        result = service.get_lightcurve_data("input", max_points=cap)
        assert result["success"], result
        data = result["data"]
        assert data["count_rate_mean"] == pytest.approx((expected / curve.dt).mean())
        assert data["count_stats"] == pytest.approx({
            "min": expected.min(), "max": expected.max(),
            "mean": expected.mean(), "std": expected.std(),
        })
        assert data["n_accepted"] == 99 and data["n_bins"] == 100
        np.testing.assert_array_equal(data["time"], curve.time[::step])
        np.testing.assert_array_equal(data["counts"], curve.counts[::step])
        np.testing.assert_array_equal(data["plot_exposure_accepted"], accepted[::step])
        if step == 3:
            np.testing.assert_array_equal(np.flatnonzero(data["plot_gap_before"]), [4])


def test_fully_excluded_preview_has_no_mean(tmp_path):
    from services.lightcurve_service import LightcurveService

    curve, counts, _ = measured_fits(tmp_path / "m82.lc", fractions=[0.5, 0.75, 0.5])
    assert counts.sum() > 0
    state = StateManager()
    state.add_lightcurve_data("cut", curve)
    response = LightcurveService(state).get_lightcurve_data("cut")
    assert response["success"], response
    data = response["data"]
    assert "count_rate_mean" not in data and "count_stats" not in data
    assert data["n_accepted"] == 0 and not any(data["plot_exposure_accepted"])
    assert data["n_bins"] == 3


def test_rebin_keeps_invalid_exposure_flag_and_mean_fraction(tmp_path):
    from services.lightcurve_service import LightcurveService

    curve, _, _ = measured_fits(tmp_path / "m82.lc")
    state = StateManager()
    state.add_lightcurve_data("input", curve)
    result = LightcurveService(state).rebin_lightcurve("input", 2, "coarse")
    assert result["success"], result
    stored = state.get_lightcurve_data("coarse")
    np.testing.assert_array_equal(np.flatnonzero(~stored.exposure_accepted), [5])
    assert result["data"]["count_rate_mean"] == pytest.approx(
        np.mean(stored.counts[stored.exposure_accepted] / stored.dt)
    )
    assert result["data"]["n_accepted"] == 49
    np.testing.assert_allclose(stored.input_frac_exp, curve.input_frac_exp.reshape(-1, 2).mean(axis=1))
    args = dict(name="coarse", expected_result_id=result["data"]["result_id"])
    apply(state, args, "exposure", "clean", min_exposure=0.1)
    assert len(state.get_lightcurve_data("clean").time) == 49


def test_rebin_propagates_individual_scaled_poisson_errors():
    from services.lightcurve_service import LightcurveService

    events, edges, live, source, control = sampled_bands([0.5, 1, 0.25, 1], dt=1)
    raw = source + control
    curve = Lightcurve(
        edges[:-1] + 0.5, raw / live, dt=1, gti=edges[[[0, 4]]], mjdref=events.mjdref
    )
    curve.input_frac_exp = live
    curve.exposure_accepted = np.ones(4, dtype=bool)
    state = StateManager()
    state.add_lightcurve_data("input", curve)
    result = LightcurveService(state).rebin_lightcurve("input", 2, "coarse")
    assert result["success"], result
    stored = state.get_lightcurve_data("coarse")
    assert stored.err_dist == "gauss"
    np.testing.assert_allclose(stored.counts_err, np.sqrt((raw / live**2).reshape(-1, 2).sum(axis=1)))
    np.testing.assert_allclose(stored.input_frac_exp, [0.75, 0.625])
    np.testing.assert_allclose(curve.counts, raw / live)


def test_fractional_rebin_preserves_background_contributions():
    from services.lightcurve_service import LightcurveService

    state = StateManager()
    args = background_pair(state)
    apply(state, args, "subtract_background", "net")
    result = LightcurveService(state).rebin_lightcurve("net", 1.5, "coarse")
    assert result["success"], result
    stored = state.get_lightcurve_data("coarse")
    np.testing.assert_allclose(stored.background_estimate, [2.5 + 2.25 / 2, 2.25 / 2 + 3.75])
    np.testing.assert_allclose(stored.counts + stored.background_estimate, [10, 7])


@pytest.mark.parametrize("factor", [2, 1.5])
def test_rebin_raw_live_intervals(factor):
    from services.lightcurve_service import LightcurveService
    from services.project_service import decode, encode

    state = StateManager()
    args = install(state)
    source = state.get_lightcurve_data("base")
    direct = source.rebin(f=factor)
    response = LightcurveService(state).rebin_lightcurve(
        "base", factor, "coarse", expected_result_id=args["expected_result_id"]
    )
    assert response["success"], response["message"]
    output = state.get_lightcurve_data("coarse")
    np.testing.assert_array_equal(output.time, direct.time)
    np.testing.assert_array_equal(output.counts, direct.counts)
    # Independent rectangular overlap integral, including the partially
    # shared input bins and the unobserved gap between the two runs.
    left = np.maximum(
        (output.time - output.dt / 2)[:, None], source.time - source.dt / 2
    )
    right = np.minimum(
        (output.time + output.dt / 2)[:, None], source.time + source.dt / 2
    )
    weights = np.maximum(right - left, 0) / source.dt
    np.testing.assert_array_equal(weights.sum(axis=1), factor)
    expected = weights @ source.frac_exp / factor
    for curve in (output, decode(encode(output))):
        assert curve.frac_exp is not None
        np.testing.assert_allclose(curve.frac_exp, expected, rtol=1e-14)
        assert getattr(curve, "input_frac_exp", None) is None
    apply(
        state, dict(name="coarse", expected_result_id=response["data"]["result_id"]),
        "exposure", "scaled", min_exposure=0.0,
    )
    scaled = state.get_lightcurve_data("scaled")
    np.testing.assert_allclose(scaled.counts, weights @ source.counts / expected)
    error = np.sqrt(weights**2 @ source.counts_err**2)
    np.testing.assert_allclose(scaled.counts_err, error / expected)


@pytest.mark.parametrize("issue", ["conflicting", "above_one", "negative"])
def test_rebin_refuses_ambiguous_live_intervals(issue):
    from services.lightcurve_service import LightcurveService

    state = StateManager()
    install(state)
    source = state.get_lightcurve_data("base")
    if issue == "conflicting":
        source.input_frac_exp = source.frac_exp.copy()
    else:
        source.frac_exp[0] = 1 + source.frac_exp[0] if issue == "above_one" else -source.frac_exp[0]
    response = LightcurveService(state).rebin_lightcurve("base", 2, "coarse")
    assert not response["success"]
    assert "exposure" in response["message"].lower()
    assert state.list_lightcurve_names() == ["base"]


def test_fractional_rebin_integral_pca_counts():
    from services.lightcurve_service import LightcurveService
    from services.project_service import decode, encode

    state = StateManager()
    background_pair(state)
    source = state.get_lightcurve_data("sky")
    np.testing.assert_array_equal(source.counts, [10, 9, 15, 9])
    # This recorded odd count contributes equally to two output bins.
    reference = source[:]
    reference.counts = source.counts.astype(float)
    expected = reference.rebin(f=1.5)
    response = LightcurveService(state).rebin_lightcurve("sky", 1.5, "coarse")
    assert response["success"], response["message"]
    output = state.get_lightcurve_data("coarse")
    for record in (output, decode(encode(output))):
        np.testing.assert_array_equal(record.counts, [14.5, 19.5])
        np.testing.assert_array_equal(record.counts, expected.counts)
        np.testing.assert_array_equal(record.time, expected.time)
        np.testing.assert_allclose(
            record.counts_err, np.hypot(source.counts_err[[0, 2]], source.counts_err[1] / 2)
        )
        assert record.err_dist == "gauss"
        assert any("correlat" in note for note in record.result_identity["warnings"])
    np.testing.assert_array_equal(source.counts, [10, 9, 15, 9])
