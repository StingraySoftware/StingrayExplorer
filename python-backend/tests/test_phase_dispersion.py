"""Phase dispersion search compared with independent rational phase groups."""

from fractions import Fraction

import numpy as np
import pytest
from stingray import Lightcurve

from services.state_manager import StateManager
from tests.mission_rxte import partial_first_bin, reference_events
from tests.test_process_jobs import _client, _wait, worker_application


@pytest.fixture
def app():
    yield from worker_application(StateManager())


def install(state):
    events = reference_events()
    start = events.gti[0, 0]
    curve = events.to_lc(dt=0.125)[:256]
    curve.gti = start + np.array([[0, 10], [13, 32]])
    # Exclude an extra one-bin time selection via the exposure mask.
    t = curve.time - start
    curve.exposure_accepted = (t < 9 / 8) | (t >= 10 / 8)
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
    reference = []
    for i, freq in enumerate(np.linspace(0.91, 1.09, 19)):
        grouped = {}
        for j, value in zip(np.flatnonzero(good), samples, strict=True):
            group = int((Fraction(int(j), 8) * Fraction(freq) % 1) * 8)
            grouped.setdefault(group, []).append(value)
        sse = sum(sum((v - np.mean(row)) ** 2 for v in row) for row in grouped.values())
        expected = sse / (len(samples) - len(grouped)) / samples.var(ddof=1)
        reference.append(expected)
        assert record["occupied_bins"][i] == len(grouped)
        assert record["theta"][i] == pytest.approx(expected, abs=1e-13)
    assert record["best_index"] == np.argmin(reference) == 11
    assert record["best_frequency"] == 1.02
    assert not DispersionService(state).run(DispersionRequest(**args))["success"]
    assert state.get_analysis_result("period") == record


@pytest.mark.parametrize(
    "case", ["constant", "nyquist", "stale", "exposure", "over_budget"]
)
def test_invalid_pdm_does_not_publish(case):
    from services.phase_dispersion import DispersionRequest, DispersionService

    state = StateManager()
    args = install(state)
    if case == "constant":
        curve = reference_events().to_lc(dt=1 / 256)[70:91]
        assert not curve.counts.any()
        state.add_lightcurve_data("signal", curve)
    elif case == "nyquist":
        args["frequency_max"] = 4.001
    elif case == "stale":
        install(state)
    elif case == "exposure":
        state.add_lightcurve_data("signal", partial_first_bin(dt=0.125))
    else:
        state.add_lightcurve_data("signal", reference_events().to_lc(dt=1 / 32))
        args["frequency_count"] = 8192
    if case != "stale":
        args["expected_result_id"] = state.get_lightcurve_identity("signal")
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
    full = reference_events().to_lc(dt=0.125)
    curve = Lightcurve(
        full.time[:256:16],
        full.counts[:256:16],
        dt=full.dt,
        mjdref=full.mjdref,
        gti=full.gti,
        skip_checks=True,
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
    y = curve.counts
    theta = (y[::2].var(ddof=1) + y[1::2].var(ddof=1)) / (2 * y.var(ddof=1))
    # Here the unusable trial actually has a lower statistic.
    assert theta > 1
    assert result["data"]["theta"] == pytest.approx([theta, 1.0])
    assert result["data"]["best_index"] == 0
