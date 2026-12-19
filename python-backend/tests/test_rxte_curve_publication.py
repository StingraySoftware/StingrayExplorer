"""Publish real M82 products only for the scientific inputs submitted."""

import numpy as np
import pytest

from services.curve_pairs import CurvePairRequest, CurvePairService
from services.curve_segments import SegmentRequest, SegmentService
from services.observation_average import (
    ObservationAverageRequest,
    ObservationAverageService,
)
from services.phase_dispersion import DispersionRequest, DispersionService
from services.state_manager import StateManager
from tests.mission_rxte import reference_events
from tests.test_process_jobs import _client, _wait, worker_application


@pytest.fixture
def app():
    yield from worker_application(StateManager())


def analysis(state, operation, background):
    events = reference_events()
    full = events.to_lc(dt=0.125)
    if operation in ("segments", "dispersion"):
        curves = [full]
    elif operation == "average":
        # Disjoint observing windows. Exclude the incomplete tails independently.
        curves = [full[:353], full[391:]]
    else:
        curves = [
            events.filter_energy_range(band, use_pi=True).to_lc(dt=0.125)
            for band in ([0, 64], [64, 256])
        ]
    names = ["first", "second"][: len(curves)]
    for name, curve in zip(names, curves, strict=True):
        state.add_lightcurve_data(name, curve)
    ids = [state.get_lightcurve_identity(name) for name in names]
    options = dict(background=background, output_name="product")
    if len(curves) == 1:
        options.update(name=names[0], expected_result_id=ids[0])
        if operation == "segments":
            return SegmentService(state), SegmentRequest(**options, segment_size=8.0)
        return DispersionService(state), DispersionRequest(
            **options,
            frequency_min=0.91,
            frequency_max=1.09,
            frequency_count=19,
            nbin=8,
        )
    options.update(
        lightcurve_names=names, expected_lightcurve_ids=ids, segment_size=8.0
    )
    if operation == "average":
        return ObservationAverageService(state), ObservationAverageRequest(**options)
    return CurvePairService(state), CurvePairRequest(**options, operation=operation)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation",
    ["segments", "dispersion", "average", "averaged_cross_spectrum", "time_lags"],
)
async def test_worker_rejects_changed_interval_without_id_change(app, operation):
    state = app.state.state_manager
    service, request = analysis(state, operation, background=True)
    name = "second" if state.has_lightcurve_data("second") else "first"
    identity = state.get_lightcurve_identity(name)
    async with await _client(app) as client:
        with state._lock:
            submitted = service.run(request, app.state.job_manager)
            state.get_lightcurve_data(name).gti[0, 1] -= 1
            assert state.get_lightcurve_identity(name) == identity
        assert submitted["success"], submitted
        job = await _wait(client, submitted["data"]["job_id"])
    assert job["status"] == "failed", job
    assert "changed" in job["error"]
    assert not state.list_analysis_result_names()
    assert not state.list_spectrum_names()


@pytest.mark.parametrize(
    "operation", ["average", "averaged_cross_spectrum", "time_lags"]
)
def test_unchanged_spectra_match_independent_transforms(operation):
    state = StateManager()
    service, request = analysis(state, operation, background=False)
    response = service.run(request)
    assert response["success"], response
    blocks = []
    for name in request.lightcurve_names:
        c = state.get_lightcurve_data(name).counts
        blocks.append(c[: len(c) // 64 * 64].reshape(-1, 64))
    if operation == "average":
        both = np.vstack(blocks)
        assert len(both) == 11
        x, y = both, both
    else:
        x, y = blocks
        assert len(x) == len(y) == 12
    a, b = [np.fft.rfft(c, axis=1)[:, 1:-1] for c in (x, y)]
    freq = np.fft.rfftfreq(64, 0.125)[1:-1]
    expected = (
        2
        * np.mean(a.conj() * b, axis=0)
        / np.sqrt(x.sum(axis=1).mean() * y.sum(axis=1).mean())
    )
    data = response["data"]
    np.testing.assert_array_equal(data["freq"], freq)
    if operation == "time_lags":
        np.testing.assert_allclose(
            data["time_lags"],
            np.angle(expected) / (2 * np.pi * freq),
            rtol=1e-12,
            atol=1e-12,
        )
    else:
        stored = state.get_spectrum_data("product")
        np.testing.assert_allclose(stored.power, expected, rtol=1e-12, atol=1e-12)
