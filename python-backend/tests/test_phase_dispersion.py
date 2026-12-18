"""Phase dispersion search compared with independent rational phase groups."""

from fractions import Fraction

import numpy as np
import pytest
from stingray import Lightcurve

from services.state_manager import StateManager
from tests.test_process_jobs import _client, _wait, app as app


def install(state):
    times = (np.arange(256) + 0.5) / 8
    counts = np.rint(20 + 12 * np.cos(2 * np.pi * times))
    times += 3e8
    curve = Lightcurve(
        times,
        counts,
        dt=0.125,
        gti=[[3e8, 3e8 + 10], [3e8 + 13, 3e8 + 32]],
        skip_checks=True,
    )
    curve.exposure_accepted = np.arange(256) != 9
    state.add_lightcurve_data("signal", curve)
    return dict(
        name="signal",
        expected_result_id=state.get_lightcurve_identity("signal"),
        frequency_min=0.91,
        frequency_max=1.09,
        frequency_count=19,
        nbin=8,
        output_name="period",
    )


def test_pdm_handles_gaps_and_empty_phase_bins():
    from services.phase_dispersion import DispersionRequest, DispersionService

    state = StateManager()
    args = install(state)
    result = DispersionService(state).run(DispersionRequest(**args))
    assert result["success"], result
    record = state.get_analysis_result("period")
    curve = state.get_lightcurve_data("signal")
    good = ((np.arange(256) < 80) | (np.arange(256) >= 104)) & (np.arange(256) != 9)
    samples = curve.counts[good]
    assert record["n_observed"] == 231
    for i, freq in enumerate(np.linspace(0.91, 1.09, 19)):
        grouped = {}
        for j, value in zip(np.flatnonzero(good), samples, strict=True):
            group = int((Fraction(int(j), 8) * Fraction(freq) % 1) * 8)
            grouped.setdefault(group, []).append(value)
        sse = sum(sum((v - np.mean(row)) ** 2 for v in row) for row in grouped.values())
        expected = sse / (len(samples) - len(grouped)) / samples.var(ddof=1)
        assert record["occupied_bins"][i] == len(grouped)
        assert record["theta"][i] == pytest.approx(expected, abs=1e-13)
    assert record["best_frequency"] == 1.0
    assert not DispersionService(state).run(DispersionRequest(**args))["success"]
    assert state.get_analysis_result("period") == record


@pytest.mark.parametrize(
    "case", ["constant", "nyquist", "stale", "exposure", "over_budget"]
)
def test_invalid_pdm_does_not_publish(case):
    from services.phase_dispersion import DispersionRequest, DispersionService

    state = StateManager()
    args = install(state)
    curve = state.get_lightcurve_data("signal")
    if case == "constant":
        curve.counts[:] = 1
    elif case == "nyquist":
        args["frequency_max"] = 4.001
    elif case == "stale":
        install(state)
    elif case == "exposure":
        curve.frac_exp = np.full(len(curve.time), 0.75)
    else:
        curve = Lightcurve(
            np.arange(10000) / 16, np.arange(10000), dt=1 / 16, skip_checks=True
        )
        state.add_lightcurve_data("signal", curve)
        args.update(
            frequency_count=8192,
            expected_result_id=state.get_lightcurve_identity("signal"),
        )
    assert not DispersionService(state).run(DispersionRequest(**args))["success"]
    assert state.get_analysis_result("period") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["cancel", "replace"])
async def test_worker_guards(app, action):
    from services.phase_dispersion import DispersionRequest, DispersionService

    state = app.state.state_manager
    request = DispersionRequest(**install(state), background=True)
    async with await _client(app) as client:
        with state._lock:
            response = DispersionService(state).run(request, app.state.job_manager)
            if action == "replace":
                install(state)
        assert response["success"], response
        job_id = response["data"]["job_id"]
        if action == "cancel":
            assert (await client.post(f"/api/jobs/{job_id}/cancel")).json()["success"]
        job = await _wait(client, job_id)
        assert job["status"] == ("cancelled" if action == "cancel" else "failed")
        assert state.get_analysis_result("period") is None


def test_degenerate_trial_cannot_rank_first_or_drop_other_frequencies():
    from services.phase_dispersion import DispersionRequest, DispersionService

    state = StateManager()
    curve = Lightcurve(
        np.arange(16) * 2.0, np.arange(16) % 2, dt=0.25, skip_checks=True
    )
    state.add_lightcurve_data("signal", curve)
    result = DispersionService(state).run(
        DispersionRequest(
            name="signal",
            expected_result_id=state.get_lightcurve_identity("signal"),
            frequency_min=0.25,
            frequency_max=0.5,
            frequency_count=2,
            nbin=8,
        )
    )
    assert result["success"], result
    assert result["data"]["occupied_bins"] == [2, 1]
    assert result["data"]["theta"] == pytest.approx([0.0, 1.0])
    assert result["data"]["best_index"] == 0
