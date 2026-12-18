"""Independent dense-Gaussian and Poisson likelihood references."""

import numpy as np
import pytest
from scipy.linalg import solve_triangular
from scipy.stats import multivariate_normal, poisson
from stingray import Lightcurve

from services.curve_likelihood import CurveLikelihood, LikelihoodRequest
from services.state_manager import StateManager
from tests.test_stored_analysis_results import file_grant_secret as file_grant_secret


def fixture(curve, method="poisson"):
    state = StateManager()
    state.add_lightcurve_data("input", curve)
    args = {} if method == "poisson" else dict(stationary_rms=1.3, correlation_time=2.1)
    request = LikelihoodRequest(
        name="input",
        expected_result_id=state.get_lightcurve_identity("input"),
        method=method,
        output_name="fit",
        **args,
    )
    return state, request


@pytest.mark.parametrize("adjusted", [True, False])
def test_rate_and_density_use_actual_live_time_once(adjusted):
    raw = np.array([0, 5, 50, 12, 4, 0, 8])
    fractions = np.array([1.0, 0.5, 1.0, 1.0, 0.25, 1.0, 1.0])
    curve = Lightcurve(
        np.arange(7) + 0.5,
        raw / fractions if adjusted else raw,
        dt=1.0,
        gti=[[0.0, 2.0], [3.0, 7.0]],
        skip_checks=True,
    )
    if adjusted:
        curve.input_frac_exp = fractions
    else:
        curve.frac_exp = fractions
    curve.exposure_accepted = np.array([True, True, True, False, True, True, True])
    state, request = fixture(curve)
    response = CurveLikelihood(state).run(request)
    assert response["success"], response
    data = response["data"]
    idx = [0, 1, 4, 5, 6]
    rate = raw[idx].sum() / fractions[idx].sum()
    assert data["mean_rate"] == pytest.approx(rate)
    assert data["mean_error"] == pytest.approx(
        np.sqrt(raw[idx].sum()) / fractions[idx].sum()
    )
    np.testing.assert_array_equal(data["bin_index"], idx)
    np.testing.assert_array_equal(data["exposure"], fractions[idx])
    np.testing.assert_allclose(
        data["log_density"], poisson.logpmf(raw[idx], rate * fractions[idx])
    )
    assert data["log_likelihood"] == pytest.approx(sum(data["log_density"]))


@pytest.mark.parametrize("gap", [0, 0.125, 1200])
def test_ou_innovations_match_dense_covariance_at_irregular_centers(gap):
    dt = 0.25
    t = 3.0e8 + dt * np.arange(18)
    t[9:] += gap
    y = np.random.default_rng(59).normal(2.5, 1.3, len(t))
    err = np.linspace(0.1, 0.9, len(t))
    curve = Lightcurve(
        t, y * dt, err=err * dt, dt=dt, err_dist="gauss", skip_checks=True
    )
    state, request = fixture(curve, "ou")
    result = CurveLikelihood(state).run(request)
    assert result["success"], result
    data = result["data"]
    covariance = np.diag(err**2) + 1.3**2 * np.exp(
        -np.abs(t[:, None] - t[None, :]) / 2.1
    )
    weights = np.linalg.solve(covariance, np.ones(len(y)))
    mean = weights @ y / weights.sum()
    assert data["mean_rate"] == pytest.approx(mean, rel=1e-13)
    assert data["mean_error"] == pytest.approx(weights.sum() ** -0.5, rel=1e-13)
    np.testing.assert_allclose(
        data["residual"],
        solve_triangular(np.linalg.cholesky(covariance), y - mean, lower=True),
        atol=2e-13,
    )
    assert data["log_likelihood"] == pytest.approx(
        multivariate_normal.logpdf(y, np.full(len(t), mean), covariance), rel=1e-13
    )


@pytest.mark.parametrize(
    "method,kind,values",
    [
        ("poisson", "gauss", [1, 2]),
        ("ou", "poisson", [2, 3]),
        ("poisson", "poisson", [0.01, 1]),
        ("poisson", "poisson", [-1, 2]),
        ("ou", "gauss", [1.0, np.nan]),
    ],
)
def test_incompatible_likelihood_refused(method, kind, values):
    state, request = fixture(
        Lightcurve([0.5, 1.5], values, err_dist=kind, dt=1.0, skip_checks=True), method
    )
    assert not CurveLikelihood(state).run(request)["success"]
    assert state.get_analysis_result("fit") is None


def test_boundary_no_photons_has_exact_zero_and_no_symmetric_error():
    state, request = fixture(
        Lightcurve([0.5, 1.5], [0.0, 0.0], dt=1.0, skip_checks=True)
    )
    response = CurveLikelihood(state).run(request)
    assert response["success"], response
    data = response["data"]
    assert data["mean_rate"] == data["log_likelihood"] == 0
    assert data["mean_error"] is None
    assert data["residual"] == [0.0, 0.0]


def test_ou_project_reopens_complete_innovations_and_exports_gaussian_terms(tmp_path):
    from services.io_utility_service import IOUtilityService
    from services.project_service import ProjectService
    from tests.test_io_utility_service import make_grant
    from astropy.table import Table

    curve = Lightcurve(
        [1.0, 2.0, 4.0, 5.0],
        [2.0, 3.0, 1.0, -3.0],
        err=[0.5, 0.4, 0.6, 0.35],
        err_dist="gauss",
        dt=1.0,
        skip_checks=True,
    )
    state, request = fixture(curve, "ou")
    response = CurveLikelihood(state).run(request)
    assert response["success"], response
    project = tmp_path / "ou.srproj"
    saved = ProjectService(state).save(str(project), make_grant(project, "write"), {})
    assert saved["success"], saved
    reopened = StateManager()
    opened = ProjectService(reopened).reopen(str(project), make_grant(project, "read"))
    assert opened["success"], opened
    path = tmp_path / "ou.ecsv"
    exported = IOUtilityService(reopened).export_object(
        "analysis_result",
        "fit",
        "ecsv",
        str(path),
        make_grant(path, "write"),
        expected_result_id=response["stored_result"]["result_id"],
    )
    assert exported["success"], exported
    table = Table.read(path, format="ascii.ecsv")
    for key in ("offset", "rate", "residual", "log_density"):
        np.testing.assert_array_equal(table[key], response["data"][key])
    assert table.meta["provenance"]["parameters"]["stationary_rms"] == 1.3


def test_poisson_deviance_retains_precision_near_a_large_mode():
    from decimal import Decimal as D, localcontext

    n = 10**12
    state, request = fixture(
        Lightcurve([0.5, 1.5], [n - 1, n + 1], dt=1.0, skip_checks=True)
    )
    response = CurveLikelihood(state).run(request)
    assert response["success"], response
    with localcontext() as ctx:
        ctx.prec = 60
        expected = []
        for count in (n - 1, n + 1):
            divergence = D(n - count) + D(count) * (D(count) / D(n)).ln()
            expected.append((count - n) * float((2 * divergence).sqrt()))
    np.testing.assert_allclose(
        response["data"]["residual"], expected, rtol=1e-12, atol=0
    )
