"""Numerical and publication checks for periodograms with internal gaps."""

import math

import numpy as np
import pytest
from stingray import Lightcurve, powerspectrum

from services.gti_periodogram import GtiPeriodogramRequest, GtiPeriodogramService
from services.state_manager import StateManager
from tests.test_process_jobs import _client, _wait, app as app


def install(state, n=128, compact=False):
    t = (np.arange(n) + 0.5) / 8
    observed = (t < 4) | (t >= 6)
    counts = np.random.default_rng(42).poisson(25, len(t))
    sl = observed if compact else slice(None)
    lc = Lightcurve(
        t[sl], counts[sl], dt=0.125, gti=[[0, 4], [6, n / 8]], skip_checks=True
    )
    state.add_lightcurve_data("sample", lc)
    return (
        dict(name="sample", expected_result_id=state.get_lightcurve_identity("sample")),
        counts,
        observed,
    )


@pytest.mark.parametrize("norm", ["leahy", "frac", "abs", "none"])
@pytest.mark.parametrize("n,compact", [(128, False), (127, True)])
def test_against_independent_transform(norm, n, compact):
    state = StateManager()
    args, counts, valid = install(state, n, compact)
    result = GtiPeriodogramService(state).run(GtiPeriodogramRequest(**args, norm=norm))
    assert result["success"], result
    data = result["data"]
    mean = counts[valid].mean()
    f = valid.mean()
    assert data["n_observed"] == valid.sum() and data["n_grid"] == n
    assert data["exposure_fraction"] == f
    assert float(data["origin"]) == 0.0625
    k = np.arange(1, (n + 1) // 2)
    transform = np.exp(-2j * np.pi * np.outer(k, np.arange(n)) / n)
    expected = abs(transform @ np.where(valid, counts, mean)) ** 2 / f
    expected *= {
        "leahy": 2 / (mean * n),
        "abs": 16 / n,
        "frac": 0.25 / (mean**2 * n),
        "none": 1,
    }[norm]
    window = 2 * abs(transform @ (valid * mean / f)) ** 2 / (n * mean)
    threshold = -2 * math.log(math.erfc(3 / math.sqrt(2)) / 2)
    assert data["threshold"] == pytest.approx(threshold)
    np.testing.assert_allclose(data["freq"], k * 8 / n)
    for column in ("power", "power_err"):
        np.testing.assert_allclose(data[column], expected, rtol=1e-10, atol=1e-9)
    np.testing.assert_allclose(data["window_leahy"], window, atol=1e-10)
    np.testing.assert_array_equal(data["retained"], window <= threshold)
    assert data["n_flagged"] == (window > threshold).sum() > 0
    original = state.get_lightcurve_data("sample")
    np.testing.assert_array_equal(original.counts, counts[valid] if compact else counts)
    assert not state.get_analysis_result()
    if not compact and hasattr(powerspectrum, "GtiCorrPowerspectrum"):
        reference = powerspectrum.GtiCorrPowerspectrum(original, norm=norm)
        reference.clean_gti_features()
        np.testing.assert_allclose(data["power"], reference.power)
        np.testing.assert_array_equal(data["retained"], reference.mask)


@pytest.mark.parametrize("case", ["empty", "large", "irregular", "stale", "partial"])
def test_invalid_input_never_publishes(case):
    state = StateManager()
    args, _, _ = install(state)
    curve = state.get_lightcurve_data("sample")
    if case == "empty":
        curve.counts[:] = 0
    if case == "large":
        curve.time[-1] += 1e8
        curve.gti = [[0, 1e8 + 16]]
    if case == "irregular":
        curve.time[2] += 0.01
    if case == "stale":
        install(state)
    if case == "partial":
        curve.frac_exp = np.full(128, 0.75)
    result = GtiPeriodogramService(state).run(
        GtiPeriodogramRequest(**args, output_name="new")
    )
    assert not result["success"], result
    assert not state.get_analysis_result()


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["cancel", "replace", "change_counts", "change_gti"])
async def test_worker_guards(app, action):
    state = app.state.state_manager
    args, _, _ = install(state)
    request = GtiPeriodogramRequest(**args, output_name="new", background=True)
    async with await _client(app) as client:
        with state._lock:
            response = GtiPeriodogramService(state).run(request, app.state.job_manager)
            if action == "replace":
                install(state)
            elif action == "change_counts":
                state.get_lightcurve_data("sample").counts[0] += 1
            elif action == "change_gti":
                state.get_lightcurve_data("sample").gti[0, 1] -= 0.125
        assert response["success"], response
        job_id = response["data"]["job_id"]
        if action == "cancel":
            assert (await client.post(f"/api/jobs/{job_id}/cancel")).json()["success"]
        job = await _wait(client, job_id)
        assert job["status"] == ("cancelled" if action == "cancel" else "failed")
        assert state.get_analysis_result("new") is None
