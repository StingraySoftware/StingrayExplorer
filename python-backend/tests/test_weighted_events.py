"""Weighted event sums checked by direct scalar enumeration."""

import hashlib

import numpy as np
import pytest
from stingray import EventList

from services.state_manager import StateManager
from services.weighted_events import WeightedRequest, WeightedService
from tests.test_event_splits import install as install_events
from tests.mission_rxte import observed_window
from tests.test_process_jobs import _client, _wait, worker_application


@pytest.fixture
def app():
    yield from worker_application(StateManager())


@pytest.mark.asyncio
@pytest.mark.parametrize("background", [False, True])
async def test_selected_masked_weights_cannot_be_published(app, background):
    state = app.state.state_manager
    events = observed_window()
    events.weight = np.ma.masked_where(events.pi >= 64, events.energy / events.energy.max())
    state.add_event_data("input", events)
    original = events.weight.copy()
    assert original.count() == 1084 and original.size == 2198
    async with await _client(app) as client:
        for name, cut in (("all", None), ("masked", [64, 256]), ("valid", [0, 64])):
            response = await client.post("/api/lightcurve/weighted", json={
                "event_list_name": "input",
                "expected_dataset_id": state.get_event_identity("input"),
                "selection": {"pi_range": cut} if cut else None,
                "weight_column": "weight", "dt": 1.0,
                "output_name": name, "background": background,
            })
            assert response.status_code == 200
            body = response.json()
            if background:
                assert body["success"], body["message"]
                job = await _wait(client, body["data"]["job_id"])
                assert job["status"] == ("completed" if name == "valid" else "failed")
                message = job.get("error")
            else:
                assert body["success"] == (name == "valid")
                message = body["message"]
            if name != "valid":
                assert "masked" in message and not state.get_lightcurve_identity(name)
    curve = state.get_lightcurve_data("valid")
    assert curve.counts.sum() == pytest.approx(original.sum(), rel=2e-14)
    assert np.sum(curve.counts_err**2) == pytest.approx(np.sum(original**2), rel=2e-14)
    np.testing.assert_array_equal(events.weight.data, original.data)
    np.testing.assert_array_equal(events.weight.mask, original.mask)


def install(state):
    args = install_events(state)
    del args["prefix"]
    events = state.get_event_data("source")
    events.weight = np.array([1.0, -2, 0.5, 0.25, 0, 100, -1.5, 3, 5, 500, 300])
    return dict(**args, dt=1, output_name="weighted", weight_column="WEIGHT")


def test_weighted_half_open_bins_and_selection():
    state = StateManager()
    args = install(state)
    events = state.get_event_data("source")
    raw = events.weight.copy()
    result = WeightedService(state).run(
        WeightedRequest(**args, selection={"pi_range": [11, 19]})
    )
    assert result["success"], result
    lc = state.get_lightcurve_data("weighted")
    np.testing.assert_array_equal(lc.time, [0.5, 1.5, 3.5, 4.5, 7.5])
    np.testing.assert_array_equal(lc.gti, [[0, 2], [3, 5], [7, 8]])
    assert lc.err_dist == "gauss" and lc.timesys == "TT"
    for t, count, err in zip(lc.time, lc.counts, lc.counts_err, strict=True):
        weights = [
            w
            for time, pi, w in zip(events.time, events.pi, raw, strict=True)
            if t - 0.5 <= time < t + 0.5 and 11 <= pi < 19
        ]
        assert count == pytest.approx(sum(weights))
        assert err**2 == pytest.approx(sum(w * w for w in weights))
    np.testing.assert_array_equal(events.weight, raw)
    params = result["data"]["parameters"]
    assert (
        params["weight_sha256_float64_le"]
        == hashlib.sha256(raw[1:9].astype("<f8").tobytes()).hexdigest()
    )
    assert params["contributing_events"] == 7
    assert result["data"]["inputs"][0]["selection"]["pi_range"] == [11, 19]
    assert not WeightedService(state).run(WeightedRequest(**args))["success"]
    assert state.get_lightcurve_identity("weighted") == result["data"]["result_id"]


@pytest.mark.parametrize(
    "bad", [None, "vector", "infinite", "zero", "reserved", "replaced", "oversize"]
)
def test_invalid_weights_no_publication(bad):
    state = StateManager()
    args = install(state)
    events = state.get_event_data("source")
    if bad is None:
        del events.weight
    elif bad == "vector":
        events.weight = np.ones((11, 2))
    elif bad == "infinite":
        events.weight[0] = np.inf
    elif bad == "zero":
        events.weight[:] = 0
    elif bad == "reserved":
        args["weight_column"] = "pi"
    elif bad == "replaced":
        install(state)
    elif bad == "oversize":
        args["dt"] = 1e-8
    response = WeightedService(state).run(WeightedRequest(**args))
    assert not response["success"]
    assert not state.list_lightcurve_names()


def test_sparse_clock_adjustment_and_partial_bins():
    state = StateManager()
    args = install(state)
    events = EventList(
        time=[0.0, 0.5, 1.0, 1.1, 1e8, 1e8 + 0.5],
        gti=[[0, 1.1], [1e8, 1e8 + 1]],
        dt=0.25,
    )
    events.weight = np.arange(6) + 1
    state.add_event_data("source", events)
    args.update(dt=0.47, expected_dataset_id=state.get_event_identity("source"))
    res = WeightedService(state).run(WeightedRequest(**args))
    assert res["success"], res
    assert res["data"]["dt"] == 0.5
    assert res["data"]["counts"] == [1, 2, 5, 6]
    assert any("resolution" in w for w in res["warnings"])


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["complete", "replace", "cancel"])
async def test_weighted_job(app, action):
    state = app.state.state_manager
    args = dict(**install(state), background=True)
    async with await _client(app) as client:
        if action == "replace":
            with state._lock:
                response = WeightedService(state).run(
                    WeightedRequest(**args), app.state.job_manager
                )
                install(state)
        else:
            response = (await client.post("/api/lightcurve/weighted", json=args)).json()
        assert response["success"], response
        job_id = response["data"]["job_id"]
        if action == "cancel":
            assert (await client.post(f"/api/jobs/{job_id}/cancel")).json()["success"]
        job = await _wait(client, job_id)
        if action == "complete":
            assert job["status"] == "completed", job
            data = (await client.get(f"/api/jobs/{job_id}/result")).json()["data"]
            assert data["counts"] == [-1.0, 0.75, -1.5, 8, 0]
            assert state.get_lightcurve_identity("weighted") == data["result_id"]
        else:
            assert job["status"] == ("failed" if action == "replace" else "cancelled")
            assert not state.get_lightcurve_identity("weighted")
