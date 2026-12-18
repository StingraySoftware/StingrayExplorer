"""Independent distribution, guard and cancellation checks."""

import numpy as np
import pytest
from pydantic import ValidationError
from scipy.integrate import quad
from scipy.stats import gamma, laplace

from services.cospectral_significance import (
    CospectralRequest,
    CospectralService,
    log_survival,
)
from services.cross_products import check_channels
from services.state_manager import StateManager
from tests.test_cross_products import source
from tests.test_process_jobs import _client, _wait, app as app


def numeric_tail(value, m):
    distribution = gamma(m)
    return quad(
        lambda y: distribution.pdf(y) * distribution.sf(y + m * value),
        0,
        m + 20 * np.sqrt(m) + 32,
        points=[m],
        epsabs=1e-16,
        epsrel=1e-11,
    )[0]


@pytest.mark.parametrize("m", [1, 2, 7, 51, 128])
def test_probability_matches_gamma_integral(m):
    values = np.array([-3, -0.5, 0, 0.1, 0.5, 3]) / np.sqrt(m)
    np.testing.assert_allclose(
        np.exp(log_survival(values, m)),
        [numeric_tail(x, m) for x in values],
        rtol=2e-12,
    )
    if m == 1:
        np.testing.assert_allclose(log_survival(values, m), laplace.logsf(values))


def test_survival_extremes_and_limits():
    np.testing.assert_allclose(log_survival([1000], 1), [-1000 - np.log(2)])
    assert log_survival([1000], 128)[0] < -100_000
    with pytest.raises(ValueError, match="20 million"):
        log_survival(np.ones(4000), 8192)
    with pytest.raises(ValidationError):
        CospectralRequest(
            name="source", expected_result_id="id", independent_noise=False
        )


@pytest.mark.parametrize("averaged", [True, False])
def test_uses_real_leahy_cospectrum_on_all_bins(averaged):
    state = StateManager()
    args, powers = source(state, averaged, norm="frac")
    service = CospectralService(state)
    request = CospectralRequest(
        **args, alpha=0.05, independent_noise=True, output_name="significance"
    )
    result = service.run(request)
    assert result["success"], result
    data = result["data"]
    expected = powers["leahy"].real
    np.testing.assert_allclose(data["cospectrum"], expected)
    p = (
        np.array([numeric_tail(x, 7) for x in expected])
        if averaged
        else laplace.sf(expected)
    )
    np.testing.assert_allclose(data["log10_p_local"], np.log10(p), atol=1e-12)
    np.testing.assert_allclose(
        data["log10_p_bonferroni"], np.log10(np.minimum(1, len(p) * p)), atol=1e-12
    )
    np.testing.assert_array_equal(data["significant"], len(p) * p <= 0.05)
    assert data["n_trials"] == len(expected)
    assert not service.run(request)["success"]


def test_disjoint_input_guard():
    a, b = [
        dict(dataset_id="shared", selection=dict(pi_range=[lo, lo + 10]))
        for lo in (10, 20)
    ]
    check_channels(dict(inputs=[a, b]))
    b["selection"]["pi_range"][0] -= 1
    with pytest.raises(ValueError, match="shared photons"):
        check_channels(dict(inputs=[a, b]))
    with pytest.raises(ValueError, match="shared photons"):
        check_channels(dict(inputs=[dict(lineage=dict(inputs=[i])) for i in (a, b)]))


def test_rebinned_and_stale_refused():
    from services.spectrum_service import SpectrumService

    state = StateManager()
    args, _ = source(state)
    grouped = SpectrumService(state).rebin_spectrum("pair", 2, output_name="grouped")
    assert grouped["success"]
    for name in ("pair", "grouped"):
        result = CospectralService(state).run(
            CospectralRequest(
                name=name,
                expected_result_id=grouped["data"]["result_id"],
                independent_noise=True,
            )
        )
        assert not result["success"]


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["complete", "cancel", "delete"])
async def test_cospectral_job(app, action):
    state = app.state.state_manager
    args, expected = source(state)
    request = CospectralRequest(
        **args, independent_noise=True, output_name="peaks", background=True
    )
    async with await _client(app) as client:
        if action == "delete":
            with state._lock:
                response = CospectralService(state).run(request, app.state.job_manager)
                state.remove_spectrum_data("pair")
        else:
            response = (
                await client.post(
                    "/api/spectrum/cospectral-significance", json=request.model_dump()
                )
            ).json()
        assert response["success"], response
        job_id = response["data"]["job_id"]
        if action == "cancel":
            assert (await client.post(f"/api/jobs/{job_id}/cancel")).json()["success"]
        job = await _wait(client, job_id)
        if action == "complete":
            assert job["status"] == "completed", job
            data = (await client.get(f"/api/jobs/{job_id}/result")).json()["data"]
            np.testing.assert_allclose(data["cospectrum"], expected["leahy"].real)
        else:
            assert job["status"] == ("failed" if action == "delete" else "cancelled")
            assert state.get_analysis_result("peaks") is None
