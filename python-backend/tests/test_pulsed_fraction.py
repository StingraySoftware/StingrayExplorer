"""Independent band assignment, window exposure and binomial limits."""

import math

import numpy as np
import pytest
from scipy.optimize import brentq
from stingray import EventList

from services.state_manager import StateManager
from tests.test_process_jobs import _client, _wait, app as app


def install(state):
    time, energy = [], []
    for channel, histogram in [(1, [80, 20, 13, 30]), (2, [15, 17, 18, 19])]:
        for phase, count in enumerate(histogram):
            time.extend([phase / 4] * count)
            energy.extend([channel] * count)
    time.extend([1, 1.5, 2, 0, 0.6])
    energy.extend([1, 2, 2, 4, 0])
    order = np.random.default_rng(42).permutation(len(time))
    events = EventList(
        time=np.array(time)[order],
        energy=np.array(energy)[order],
        pi=np.array(energy)[order] * 100,
        gti=[[0.0, 1.25], [1.5, 2.0]],
        dt=0,
        skip_checks=True,
    )
    state.add_event_data("input", events)
    return dict(
        event_list_name="input",
        expected_event_list_id=state.get_event_identity("input"),
        frequency=1.0,
        nbin=4,
        edges=[1.0, 2.0, 3.0, 4.0],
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
    expected = [[81, 20, 13, 30], [15, 17, 19, 19], [0] * 4]
    assert data["profiles"] == expected
    assert data["exposure"] == [0.5, 0.25, 0.5, 0.5]
    assert data["pulsed_fraction"][2] is data["upper_bound"][2] is None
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
        assert data["upper_bound"][i] == pytest.approx(bound, abs=1e-10)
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
        events.dt = 0.001
    if reason == "unconfirmed":
        args["fixed_model"] = False
    if reason == "incomplete":
        events.gti = np.array([[0.0, 0.5]])
    if reason == "empty_bin":
        events.energy[events.time == 0.25] = 4
    response = run(
        state,
        dict(args, axis="pi", edges=[100.0, 200.0, 300.0])
        if reason != "empty_bin"
        else args,
    )
    assert response["success"], response
    data = response["data"]
    if reason == "empty_bin":
        assert data["pulsed_fraction"][0] == data["upper_bound"][0] == 1
        return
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
                state.get_event_data("input").energy[0] = 3.5
            if action == "replace":
                install(state)
        assert response["success"], response
        job_id = response["data"]["job_id"]
        if action == "cancel":
            assert (await client.post(f"/api/jobs/{job_id}/cancel")).json()["success"]
        job = await _wait(client, job_id)
        assert job["status"] == ("cancelled" if action == "cancel" else "failed")
        assert state.get_analysis_result("profile") is None
