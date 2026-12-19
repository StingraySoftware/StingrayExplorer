"""Actual power-spectrum workers on a light curve binned from RXTE PCA."""

import numpy as np
import pytest
from stingray import AveragedPowerspectrum, Powerspectrum

from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import reference_events
from tests.test_process_jobs import _client, _wait, worker_application


@pytest.fixture
def app():
    yield from worker_application(StateManager())


@pytest.mark.asyncio
@pytest.mark.parametrize("averaged", [False, True])
@pytest.mark.parametrize("change", [True, False])
async def test_power_worker_preserves_submitted_curve(app, averaged, change):
    state = app.state.state_manager
    curve = reference_events().to_lc(dt=0.125)
    state.add_lightcurve_data("m82", curve)
    identity = state.get_lightcurve_identity("m82")
    params = dict(
        lightcurve_name="m82",
        expected_lightcurve_id=identity,
        norm="leahy",
        output_name="ps",
    )
    operation = "power_spectrum"
    if averaged:
        params["segment_size"] = 8.0
        operation = "averaged_power_spectrum"
    async with await _client(app) as client:
        with state._lock:
            submitted = SpectrumService(state).submit_spectrum_job(
                app.state.job_manager, operation, params
            )
            if change:
                curve.gti[0, 1] -= 8.0
        assert submitted["success"], submitted
        job = await _wait(client, submitted["data"]["job_id"])
    spectrum = state.get_spectrum_data("ps")
    if change:
        assert job["status"] == "failed", job
        assert "changed" in job["error"]
        assert spectrum is None
        return
    assert job["status"] == "completed", job
    direct = (
        AveragedPowerspectrum.from_lightcurve(curve, 8.0, norm="leahy")
        if averaged
        else Powerspectrum(curve, norm="leahy")
    )
    for key in ("freq", "power", "power_err"):
        np.testing.assert_array_equal(getattr(spectrum, key), getattr(direct, key))
    samples = curve.counts[:768].reshape(12, 64) if averaged else curve.counts[None, :]
    estimate = (
        2
        * np.mean(abs(np.fft.rfft(samples, axis=1)[:, 1:-1]) ** 2, axis=0)
        / samples.sum(axis=1).mean()
    )
    np.testing.assert_allclose(spectrum.power, estimate, rtol=1e-12, atol=1e-12)
    np.testing.assert_allclose(
        spectrum.power_err, estimate / np.sqrt(len(samples)), rtol=1e-12, atol=1e-12
    )
