"""Independent references for corrections of stored light curves."""

import numpy as np
import pytest
from stingray import Lightcurve

from services.curve_transforms import CurveTransformRequest, CurveTransformService
from services.state_manager import StateManager
from tests.test_curve_transforms import apply, install
from tests.test_lightcurve_files import _read, nicer_like


def test_raw_gaussian_exposure_and_idempotent_selection():
    state = StateManager()
    args = install(state)
    initial = state.get_lightcurve_data("base")
    original = initial.counts.copy()
    (product,) = apply(state, args, "exposure", "scaled", min_exposure=0.75)
    curve = state.get_lightcurve_data("scaled")
    pick = [2, 3, 4, 8, 9, 10, 11]
    fractions = initial.frac_exp[pick]
    np.testing.assert_array_equal(curve.gti, [[1, 2.5], [4, 6]])
    np.testing.assert_allclose(curve.counts, original[pick] / fractions)
    np.testing.assert_allclose(curve.counts_err, (np.array(pick) + 0.25) / fractions)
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
    curve = Lightcurve(
        [0.5, 1.5, 2.5, 3.5],
        [16, 7, 9, 25],
        dt=1,
        frac_exp=[0.5, 0, 0.25, 1],
        gti=[[0, 4]],
    )
    state.add_lightcurve_data("raw", curve)
    args = dict(name="raw", expected_result_id=state.get_lightcurve_identity("raw"))
    apply(state, args, "exposure", "scaled", min_exposure=0)
    output = state.get_lightcurve_data("scaled")
    np.testing.assert_array_equal(output.gti, [[0, 1], [2, 4]])
    np.testing.assert_array_equal(output.counts, [32, 36, 25])
    np.testing.assert_array_equal(output.counts_err, [8, 12, 5])
    assert output.err_dist == "gauss"


def test_retain_fits_scaling_and_exclude_failed_bins(tmp_path):
    from astropy.io import fits

    path = nicer_like(tmp_path / "input.lc")
    with fits.open(path, mode="update") as tables:
        tables["RATE"].data["FRACEXP"][0] = 0.9375
    curve, _, _ = _read(path)
    state = StateManager()
    state.add_lightcurve_data("fits", curve)
    args = dict(name="fits", expected_result_id=state.get_lightcurve_identity("fits"))
    apply(state, args, "exposure", "good", min_exposure=0.9)
    result = state.get_lightcurve_data("good")
    assert len(result.time) == 99
    assert result.counts[0] == pytest.approx(20 / 0.9375)
    assert result.counts_err[0] == pytest.approx(4 / 0.9375)
    np.testing.assert_array_equal(
        result.gti, [[299999999, 300000009], [300000010, 300000099]]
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
    for name, counts in [("source", [10, 4, 3, 5]), ("sky", [8, 24, 4, 2])]:
        state.add_lightcurve_data(
            name,
            Lightcurve(
                [0.25, 0.75, 1.25, 1.75], counts, dt=0.5, mjdref=59000.0, gti=[[0, 2]]
            ),
        )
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
    np.testing.assert_array_equal(curve.counts, [8, -2, 2, 4.5])
    np.testing.assert_allclose(curve.counts_err, np.sqrt([10.5, 5.5, 3.25, 5.125]))
    np.testing.assert_allclose(curve.background_estimate, [2, 6, 1, 0.5])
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
    for j, i in enumerate([2, 3, 4, 8, 9, 10, 11]):
        fraction = 0.7 + 0.3 * i / 11
        assert result.counts[j] == pytest.approx(
            (10 + i - (i + 3) * (i + 1)) / fraction
        )
        assert result.counts_err[j] == pytest.approx(
            np.sqrt((i + 0.25) ** 2 + (i + 3) * (i + 1) ** 2) / fraction
        )
    assert np.all(state.get_lightcurve_data("base").counts >= 10)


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
        sky.gti = [[0, 1], [1.5, 2]]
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
    curve = Lightcurve(
        np.arange(16) + 0.5,
        [4, 5, 4, 50, 5, 4, 6, 999, 999, 24, 25, 26, 40, 25, 26, 30],
        dt=1,
        gti=[[0, 7], [9, 16]],
        mjdref=59000.0,
        skip_checks=True,
    )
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
    np.testing.assert_array_equal(curve.gti, [[0, 7], [9, 16]])
    np.testing.assert_allclose(curve.baseline_counts, expected, rtol=1e-10)
    np.testing.assert_allclose(curve.counts, observed - expected, atol=1e-9)
    np.testing.assert_allclose(curve.counts_err, np.sqrt(observed))
    assert any("correlations" in w for w in curve.result_identity["warnings"])


def test_affine_baselines_and_short_run_refusal():
    state = StateManager()
    args = baseline_source(state)
    source = state.get_lightcurve_data("signal")
    source.counts = np.r_[np.zeros(9), np.arange(7)]
    apply(state, args, "baseline", "flat")
    np.testing.assert_array_equal(state.get_lightcurve_data("flat").counts, 0)
    source.gti = [[0, 2], [9, 16]]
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
    np.testing.assert_allclose(curve.counts, [6, 6.5])
    np.testing.assert_allclose(curve.background_estimate, [8, 1.5])
    np.testing.assert_allclose(curve.background_error, np.sqrt([32, 6]) / 4)
    np.testing.assert_allclose(curve.counts_err, np.sqrt([16, 8.375]))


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
    summed = np.array([9, 54, 9, 49, 66, 51])
    np.testing.assert_allclose(curve.counts + curve.baseline_counts, summed)


def test_rebin_keeps_invalid_exposure_flag_and_mean_fraction(tmp_path):
    from services.lightcurve_service import LightcurveService

    curve, _, _ = _read(nicer_like(tmp_path / "input.lc"))
    state = StateManager()
    state.add_lightcurve_data("input", curve)
    result = LightcurveService(state).rebin_lightcurve("input", 2, "coarse")
    assert result["success"], result
    stored = state.get_lightcurve_data("coarse")
    np.testing.assert_array_equal(np.flatnonzero(~stored.exposure_accepted), [5])
    np.testing.assert_allclose(stored.input_frac_exp, curve.input_frac_exp.reshape(-1, 2).mean(axis=1))
    args = dict(name="coarse", expected_result_id=result["data"]["result_id"])
    apply(state, args, "exposure", "clean", min_exposure=0.1)
    assert len(state.get_lightcurve_data("clean").time) == 49


def test_rebin_propagates_individual_scaled_poisson_errors():
    from services.lightcurve_service import LightcurveService

    curve = Lightcurve([0.5, 1.5, 2.5, 3.5], [12, 16, 20, 15], dt=1, gti=[[0, 4]])
    curve.input_frac_exp = np.array([0.5, 1, 0.25, 1])
    curve.exposure_accepted = np.ones(4, dtype=bool)
    state = StateManager()
    state.add_lightcurve_data("input", curve)
    result = LightcurveService(state).rebin_lightcurve("input", 2, "coarse")
    assert result["success"], result
    stored = state.get_lightcurve_data("coarse")
    assert stored.err_dist == "gauss"
    np.testing.assert_allclose(stored.counts_err, np.sqrt([40, 95]))
    np.testing.assert_allclose(stored.input_frac_exp, [0.75, 0.625])
    np.testing.assert_allclose(curve.counts, [12, 16, 20, 15])


def test_fractional_rebin_preserves_background_contributions():
    from services.lightcurve_service import LightcurveService

    state = StateManager()
    args = background_pair(state)
    apply(state, args, "subtract_background", "net")
    result = LightcurveService(state).rebin_lightcurve("net", 1.5, "coarse")
    assert result["success"], result
    stored = state.get_lightcurve_data("coarse")
    np.testing.assert_allclose(stored.background_estimate, [2 + 6 / 2, 6 / 2 + 1])
    np.testing.assert_allclose(stored.counts + stored.background_estimate, [12, 5])
