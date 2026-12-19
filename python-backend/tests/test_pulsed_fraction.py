"""Independent band assignment, window exposure and binomial limits."""

import math

import numpy as np
import pytest
from scipy.optimize import brentq

from services.pulsed_fraction import _limit
from services.state_manager import StateManager
from tests.mission_rxte import reference_events
from tests.test_process_jobs import _client, _wait, worker_application


@pytest.fixture
def app():
    yield from worker_application(StateManager())


def install(state):
    raw = reference_events()
    # Reverse all aligned columns. Keep real photons outside both intervals
    # to check stable selection in the presence of a quarter-cycle gap.
    events = raw.apply_mask(np.arange(len(raw.time))[::-1])
    start = raw.gti[0, 0]
    assert start + 9 < raw.gti[0, 1]
    events.gti = start + np.array([[0, 4.25], [4.5, 9]])
    assert np.all(np.diff(events.time) <= 0) and events.dt == 2**-20
    state.add_event_data("input", events)
    return dict(
        event_list_name="input",
        expected_event_list_id=state.get_event_identity("input"),
        frequency=1.0,
        nbin=4,
        edges=[3.24, 10.16, 116.33, 118.65],
        axis="energy",
        confidence=0.95,
        fixed_model=True,
        output_name="profile",
    )


def run(state, params):
    from services.pulsed_fraction import BandRequest, BandService

    return BandService(state).run(BandRequest(**params))


def test_half_open_unsorted_event_bands_and_exact_binomial_tails():
    state = StateManager()
    params = install(state)
    result = run(state, params)
    assert result["success"], result
    data = result["data"]
    # Independent masks on the original FITS ordering, including measured
    # energies exactly on the first two lower edges.
    raw = reference_events()
    t = raw.time - raw.gti[0, 0]
    good = ((t >= 0) & (t < 4.25)) | ((t >= 4.5) & (t < 9))
    edges = params["edges"]
    assert all(np.any(good & (raw.energy == edge)) for edge in edges[:2])
    expected = []
    for lo, hi in zip(edges[:-1], edges[1:], strict=True):
        selected = good & (raw.energy >= lo) & (raw.energy < hi)
        expected.append(np.histogram(t[selected] % 1, bins=4, range=(0, 1))[0].tolist())
    assert expected == [[20, 26, 18, 18], [42, 42, 44, 48], [0] * 4]
    assert data["profiles"] == expected
    assert data["exposure"] == [2.25, 2.0, 2.25, 2.25]
    assert data["pulsed_fraction"][2] is data["upper_bound"][2] is None
    # RXTE has a declared time resolution. Check the conditional kernel
    # separately without claiming these bounds apply to the observation.
    assert data["upper_bound"] == [None] * 3
    tail = 0.05 / (2 * 4 * 3)
    for i, counts in enumerate(expected[:2]):
        n = sum(counts)
        lower, upper = [], []
        for k, exposure in zip(counts, data["exposure"], strict=True):

            def prob(p, start, stop):
                return sum(
                    math.comb(n, x) * p**x * (1 - p) ** (n - x)
                    for x in range(start, stop)
                )

            lower.append(brentq(lambda p: prob(p, k, n + 1) - tail, 0, 1) / exposure)
            upper.append(brentq(lambda p: prob(p, 0, k + 1) - tail, 0, 1) / exposure)
        rate = np.array(counts) / data["exposure"]
        fraction = (max(rate) - min(rate)) / (max(rate) + min(rate))
        bound = (max(upper) - min(lower)) / (max(upper) + min(lower))
        assert data["pulsed_fraction"][i] == pytest.approx(fraction)
        measured = _limit(np.asarray(counts), np.asarray(data["exposure"]), tail)
        assert measured == pytest.approx(bound, abs=1e-10)
    stored = state.get_analysis_result("profile")
    assert (
        stored["provenance"]["input_source"]["dataset_id"]
        == params["expected_event_list_id"]
    )


@pytest.mark.parametrize(
    "reason", ["quantized", "unconfirmed", "incomplete", "empty_bin"]
)
def test_limit_conditions_and_missing_exposure(reason):
    state = StateManager()
    args = install(state)
    events = state.get_event_data("input")
    if reason == "quantized":
        assert events.dt == 2**-20
    if reason == "unconfirmed":
        args["fixed_model"] = False
    if reason == "incomplete":
        events.gti = events.gti[0, 0] + np.array([[0.0, 0.5]])
    if reason == "empty_bin":
        args['edges'] = [126.87, 130.0]
    response = run(
        state,
        dict(args, axis="pi", edges=[5.0, 21.0, 256.0])
        if reason != "empty_bin"
        else args,
    )
    assert response["success"], response
    data = response["data"]
    if reason == "empty_bin":
        assert data["profiles"] == [[0, 1, 0, 0]]
        assert data["pulsed_fraction"] == [1] and data["upper_bound"] == [None]
        assert _limit(np.array(data["profiles"][0]), np.array(data["exposure"]), 0.05 / 8) == 1
        return
    warnings = " ".join(data["warnings"])
    assert "Clock quantization" in warnings
    assert ("prespecified" in warnings) == (reason == "unconfirmed")
    assert ("Missing phase exposure" in warnings) == (reason == "incomplete")
    assert data["upper_bound"] == [None] * 2
    assert (data["pulsed_fraction"][0] is None) == (reason == "incomplete")


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["cancel", "replace", "mutate"])
async def test_worker_guards(app, action):
    from services.pulsed_fraction import BandRequest, BandService

    state = app.state.state_manager
    request = BandRequest(**install(state), background=True)
    async with await _client(app) as client:
        with state._lock:
            response = BandService(state).run(request, app.state.job_manager)
            if action == "mutate":
                energy = state.get_event_data("input").energy
                # Deliberately break alignment using only measured values.
                energy[:] = np.roll(energy, 1)
            if action == "replace":
                install(state)
        assert response["success"], response
        job_id = response["data"]["job_id"]
        if action == "cancel":
            assert (await client.post(f"/api/jobs/{job_id}/cancel")).json()["success"]
        job = await _wait(client, job_id)
        assert job["status"] == ("cancelled" if action == "cancel" else "failed")
        assert state.get_analysis_result("profile") is None
