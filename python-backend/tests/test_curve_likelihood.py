"""Independent dense-Gaussian and Poisson likelihood references."""

import numpy as np
import pytest
from scipy.linalg import solve_triangular
from scipy.stats import multivariate_normal, poisson
from stingray import Lightcurve

from services.curve_likelihood import CurveLikelihood, LikelihoodRequest
from services.state_manager import StateManager
from tests.mission_rxte import reference_events
from tests.mission_session import grant, grant_session as grant_session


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
    events = reference_events()
    origin = events.gti[0, 0]
    dt = 0.125
    edges = origin + (np.arange(33) - 0.5) * dt
    # Half of the first bin lies before the observing interval. Close
    # the extraction a quarter of the way through the last bin.
    live = np.clip(edges, origin, edges[-2] + dt / 4)
    raw = np.diff(np.searchsorted(events.time, live))
    fractions = np.diff(live) / dt
    assert (fractions[0], fractions[-1]) == (0.5, 0.25)
    curve = Lightcurve(
        edges[:-1] + dt / 2,
        raw / fractions if adjusted else raw,
        dt=dt,
        mjdref=events.mjdref,
        gti=[[edges[0], edges[6]], [edges[9], edges[-1]]],
        skip_checks=True,
    )
    if adjusted:
        curve.input_frac_exp = fractions
    else:
        curve.frac_exp = fractions
    curve.exposure_accepted = curve.time < edges[15]
    curve.exposure_accepted |= curve.time >= edges[16]
    state, request = fixture(curve)
    response = CurveLikelihood(state).run(request)
    assert response["success"], response
    data = response["data"]
    idx = np.r_[0:6, 9:15, 16:32]
    exposure = np.diff(live)[idx]
    rate = raw[idx].sum() / exposure.sum()
    assert data["mean_rate"] == pytest.approx(rate)
    assert data["mean_error"] == pytest.approx(np.sqrt(raw[idx].sum()) / exposure.sum())
    np.testing.assert_array_equal(data["bin_index"], idx)
    np.testing.assert_array_equal(data["exposure"], exposure)
    # The observed live-time fractions are exact binary intervals. SciPy's
    # Poisson logpmf has no native binary128 xlogy loop, so evaluate its
    # reference on the same portable model inputs after proving exposure
    # conversion is exact. Independently evaluate the density in native
    # precision from the measured counts and their log-factorials.
    portable_exposure = exposure.astype(np.float64)
    np.testing.assert_array_equal(portable_exposure.astype(exposure.dtype), exposure)
    counts = raw[idx]
    expected = rate * exposure
    log_factorials = np.asarray([
        np.log(np.arange(1, count + 1, dtype=np.longdouble)).sum()
        for count in counts
    ], dtype=np.longdouble)
    independent = counts * np.log(expected) - expected - log_factorials
    scipy_reference = poisson.logpmf(counts, float(rate) * portable_exposure)
    np.testing.assert_allclose(scipy_reference, independent, rtol=2e-13, atol=2e-13)
    np.testing.assert_allclose(data["log_density"], independent, rtol=2e-13, atol=2e-13)
    assert data["log_likelihood"] == pytest.approx(float(independent.sum()), rel=2e-13, abs=2e-13)
    assert data["log_likelihood"] == pytest.approx(sum(data["log_density"]))


def band_contrast(gap):
    """Difference of disjoint measured PI bands in two observing windows."""
    events = reference_events()
    dt = 0.25
    start = events.gti[0, 0] + dt
    edges = [start + dt * np.arange(10) + offset for offset in (0, 9 * dt + gap)]
    assert edges[-1][-1] <= events.gti[0, 1]
    lo, hi = [
        np.concatenate([np.diff(np.searchsorted(events.time[mask], e)) for e in edges])
        for mask in (events.pi < 64, events.pi >= 64)
    ]
    assert np.all(lo + hi > 0) and np.any(lo < hi)
    return Lightcurve(
        np.concatenate([e[:-1] + dt / 2 for e in edges]),
        lo - hi,
        err=np.sqrt(lo + hi),
        err_dist="gauss",
        dt=dt,
        mjdref=events.mjdref,
        gti=[[e[0], e[-1]] for e in edges] if gap else [[edges[0][0], edges[1][-1]]],
        skip_checks=True,
    )


@pytest.mark.parametrize("gap", [0, 0.125, 90])
def test_ou_innovations_match_dense_covariance_at_irregular_centers(gap):
    curve = band_contrast(gap)
    t = np.asarray(curve.time - curve.time[0], float)
    y = curve.counts / curve.dt
    err = curve.counts_err / curve.dt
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
    "case,reason",
    [
        ("gaussian", "nonnegative observed Poisson counts"),
        ("poisson", "requires a Gaussian light curve"),
        ("fractional", "requires integer photon counts"),
        ("negative", "nonnegative observed Poisson counts"),
        ("undefined", "finite real series"),
    ],
)
def test_incompatible_likelihood_refused(case, reason):
    events = reference_events()
    curve = events.to_lc(dt=0.125)
    method = "ou" if case in ("poisson", "undefined") else "poisson"
    if case == "gaussian":
        curve = band_contrast(0)
    elif case == "negative":
        # A signed difference cannot be treated as raw photons.
        curve = band_contrast(0)
        curve.err_dist = "poisson"
    elif case == "fractional":
        rates = events.to_lc(dt=2.0)
        assert np.any(rates.countrate % 1)
        curve = Lightcurve(
            rates.time, rates.countrate, dt=rates.dt, gti=rates.gti, skip_checks=True
        )
    elif case == "undefined":
        # A ratio of empty bands is undefined, including in the first bin.
        soft, hard = [
            events.filter_energy_range(band, use_pi=True).to_lc(dt=0.125)
            for band in ([0, 64], [64, 256])
        ]
        with np.errstate(divide="ignore", invalid="ignore"):
            ratio = soft.counts / hard.counts
        assert np.isnan(ratio[0])
        curve = Lightcurve(
            curve.time,
            ratio,
            err_dist="gauss",
            dt=curve.dt,
            gti=curve.gti,
            skip_checks=True,
        )
    state, request = fixture(curve, method)
    response = CurveLikelihood(state).run(request)
    assert not response["success"]
    assert reason in response["error"]
    assert state.get_analysis_result("fit") is None


def test_boundary_no_photons_has_exact_zero_and_no_symmetric_error():
    curve = reference_events().to_lc(dt=0.125)[:2]
    assert len(curve.time) == 2 and curve.counts.sum() == 0
    state, request = fixture(curve)
    response = CurveLikelihood(state).run(request)
    assert response["success"], response
    data = response["data"]
    assert data["mean_rate"] == data["log_likelihood"] == 0
    assert data["mean_error"] is None
    assert data["residual"] == [0.0, 0.0]


def test_ou_project_reopens_complete_innovations_and_exports_gaussian_terms(
    tmp_path, grant_session
):
    grant_session.submit(_round_trip, tmp_path).result()


def _round_trip(tmp_path):
    from services.io_utility_service import IOUtilityService
    from services.project_service import ProjectService
    from astropy.table import Table

    curve = band_contrast(0.125)
    state, request = fixture(curve, "ou")
    response = CurveLikelihood(state).run(request)
    assert response["success"], response
    project = tmp_path / "ou.srproj"
    saved = ProjectService(state).save(str(project), grant(project, "write"), {})
    assert saved["success"], saved
    reopened = StateManager()
    opened = ProjectService(reopened).reopen(str(project), grant(project, "read"))
    assert opened["success"], opened
    path = tmp_path / "ou.ecsv"
    exported = IOUtilityService(reopened).export_object(
        "analysis_result",
        "fit",
        "ecsv",
        str(path),
        grant(path, "write"),
        expected_result_id=response["stored_result"]["result_id"],
    )
    assert exported["success"], exported
    table = Table.read(path, format="ascii.ecsv")
    for key in ("offset", "rate", "residual", "log_density"):
        np.testing.assert_array_equal(table[key], response["data"][key])
    assert table.meta["provenance"]["parameters"]["stationary_rms"] == 1.3


def test_poisson_deviance_retains_precision_near_a_large_mode():
    from decimal import Decimal as D, localcontext

    from services.curve_likelihood import poisson_fit

    # A numerical-domain control: the likelihood kernel accepts integer
    # counts adjacent to a huge mode. No mission observation is claimed here;
    # the real-observation service and publication paths are exercised above.
    n = 10**12
    result = poisson_fit(
        {
            "counts": np.array([n - 1, n + 1], dtype=np.int64),
            "exposure": np.ones(2),
        }
    )
    with localcontext() as ctx:
        ctx.prec = 60
        expected = []
        for count in (n - 1, n + 1):
            divergence = D(n - count) + D(count) * (D(count) / D(n)).ln()
            expected.append((count - n) * float((2 * divergence).sqrt()))
    np.testing.assert_allclose(result["residual"], expected, rtol=1e-12, atol=0)
