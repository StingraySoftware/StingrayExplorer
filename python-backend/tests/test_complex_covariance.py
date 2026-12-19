"""Covariance quadratures, reference ordering, widths and invalid bins."""

import numpy as np
import pytest

from services.cross_products import CovarianceRequest, CrossProductService
from services.state_manager import StateManager
from tests.test_cross_products import source
from tests.test_curve_pairs import app as app
from tests.test_process_jobs import _client


@pytest.mark.parametrize("averaged", [False, True])
@pytest.mark.parametrize("noise", [None, 0.0])
def test_covariance_direct_fourier(averaged, noise):
    state = StateManager()
    args, powers = source(state, averaged, norm="frac")
    result = CrossProductService(state).complex_covariance(
        CovarianceRequest(**args, reference_noise=noise, output_name="cov")
    )
    assert result["success"], result
    data = result["data"]
    y = state.get_lightcurve_data("hard").counts
    if averaged:
        y = y[np.r_[0:48, 88:152]].reshape(-1, 16)
    else:
        y = y[:120].reshape(1, -1)
    duration = y.shape[1] / 8
    ref = 2 * np.mean(abs(np.fft.rfft(y, axis=1)[:, 1:-1]) ** 2, axis=0) / duration
    level = 2 * y.sum(axis=1).mean() / duration if noise is None else noise
    assert data["reference_noise"] == level
    np.testing.assert_allclose(data["reference_power"], ref)
    keep = ref > level
    np.testing.assert_array_equal(data["defined"], keep)
    scale = 1 / np.sqrt(duration * (ref[keep] - level))
    expected = powers["abs"][keep] * scale
    for part, values in (("real", expected.real), ("imag", expected.imag)):
        actual = np.asarray(data["covariance_" + part], dtype=float)
        np.testing.assert_allclose(actual[keep], values, rtol=1e-11, atol=1e-11)
        assert np.isnan(actual[~keep]).all()
    assert state.get_spectrum_data("pair").norm == "frac"


@pytest.mark.parametrize("log", [False, True])
def test_covariance_rebin(log):
    state = StateManager()
    source(state, False, norm="abs")
    service = CrossProductService(state)
    result = service.rebin_spectrum(
        "pair", 0.2 if log else 2, log=log, output_name="grouped"
    )
    assert result["success"], result
    args = dict(name="grouped", expected_result_id=result["data"]["result_id"])
    cov = service.complex_covariance(CovarianceRequest(**args, reference_noise=0))
    assert cov["success"], cov
    stored = state.get_spectrum_data("grouped")
    df = np.broadcast_to(np.array(stored.m) / 15, stored.freq.shape)
    data = cov["data"]
    np.testing.assert_allclose(data["frequency_width"], df)
    scale = np.sqrt(df / stored.pds2.power)
    np.testing.assert_allclose(data["covariance_imag"], stored.power.imag * scale)
    np.testing.assert_allclose(data["error_real"], stored.power_err.real * scale)
    np.testing.assert_allclose(data["error_imag"], stored.power_err.imag * scale)


@pytest.mark.asyncio
async def test_covariance_route_guards(app):
    state = app.state.state_manager
    args, _ = source(state)
    async with await _client(app) as client:
        for extra in (
            dict(expected_result_id="stale"),
            dict(reference_noise=1e20),
            {},
            {},
        ):
            before = state.get_analysis_result("copy")
            response = (
                await client.post(
                    "/api/spectrum/complex-covariance",
                    json={**args, "output_name": "copy", **extra},
                )
            ).json()
            assert response["success"] == (not extra and before is None), response
            if not response["success"]:
                assert state.get_analysis_result("copy") is before


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["delete", "cancel"])
async def test_covariance_worker_protects_publication(app, action):
    from tests.test_process_jobs import _wait

    state = app.state.state_manager
    args, _ = source(state)
    request = CovarianceRequest(**args, output_name="candidate", background=True)
    async with await _client(app) as client:
        with state._lock:
            submitted = CrossProductService(state).complex_covariance(
                request, app.state.job_manager
            )
            assert submitted["success"], submitted
            job_id = submitted["data"]["job_id"]
            if action == "delete":
                state.remove_spectrum_data("pair")
        if action == "cancel":
            assert (await client.post(f"/api/jobs/{job_id}/cancel")).json()["success"]
        job = await _wait(client, job_id)
        assert job["status"] == ("failed" if action == "delete" else "cancelled")
        assert state.get_analysis_result("candidate") is None
