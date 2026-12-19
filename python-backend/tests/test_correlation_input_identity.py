"""Preserve both selected correlation inputs, even for one list in two bands."""

import numpy as np
import pytest

from services.job_manager import JobManager
from tests.mission_rxte import reference_events
from tests.test_process_jobs import _client, _wait
from tests.test_workspace_workflow import _empty_app


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["auto", "pair", "bands"])
async def test_correlation_input_identity(kind):
    app = _empty_app()
    state = app.state.state_manager
    jobs = app.state.job_manager = JobManager(state, None, max_workers=1)
    events = reference_events()
    edges = events.gti[0, 0] + np.arange(1025) / 16
    keep = (events.time >= edges[0]) & (events.time < edges[-1])

    def selected(mask):
        result = events.apply_mask(mask, inplace=False)
        result.gti = edges[[[0, -1]]]
        return result

    first, second = selected(keep & (events.pi < 64)), selected(keep & (events.pi >= 64))
    state.add_event_data("first", first)
    state.add_event_data("other", second)
    target = "other" if kind == "pair" else "first"
    old = state.get_event_identity(target)
    state.remove_event_data(target)
    replacement = selected(keep)
    state.add_event_data(target, replacement)
    one, two = state.get_event_identity("first"), state.get_event_identity(target)
    assert old != two
    params = {"dt": 0.0625}
    if kind == "auto":
        params["event_list_name"] = "first"
        stale = {"expected_dataset_id": old}
        current = {"expected_dataset_id": one}
        a = b = replacement.time
    else:
        params.update(event_list_1_name="first", event_list_2_name=target)
        stale = {"expected_dataset_ids": [one, old]}
        current = {"expected_dataset_ids": [one, two]}
        a, b = first.time, replacement.time
        if kind == "bands":
            params.update(selection_1={"energy_range": [1, 3]}, selection_2={"energy_range": [4, 8]})
            a = replacement.time[(replacement.energy >= 1) & (replacement.energy < 3)]
            b = replacement.time[(replacement.energy >= 4) & (replacement.energy < 8)]
    url = "/api/correlation/" + ("auto" if kind == "auto" else "cross") + "-correlation"
    try:
        async with await _client(app) as client:
            for background in (False, True):
                body = dict(params, **stale, output_name="wrong", background=background)
                refused = (await client.post(url, json=body)).json()
                assert not refused["success"], "Accepted a replacement observation"
                assert "replaced" in refused["message"].lower()
                assert state.get_analysis_result("wrong") is None
            legacy = (await client.post(url, json=params)).json()
            assert legacy["success"], legacy
            for background in (False, True):
                name = "queued" if background else "direct"
                body = dict(params, **current, output_name=name, background=background)
                response = (await client.post(url, json=body)).json()
                assert response["success"], response
                if background:
                    job_id = response["data"]["job_id"]
                    job = await _wait(client, job_id)
                    assert job["status"] == "completed", job
                    response = (await client.get(f"/api/jobs/{job_id}/result")).json()
                assert response["data"] == legacy["data"]
                source = state.get_analysis_result(name)["provenance"]["input_source"]
                if kind == "auto":
                    assert source["dataset_id"] == one
                else:
                    assert source["dataset_ids"] == [one, two]
            x, y = [np.diff(np.searchsorted(t, edges)) for t in (a, b)]
            expected = np.correlate(x - x.mean(), y - y.mean(), mode="same")
            np.testing.assert_allclose(legacy["data"]["corr"], expected, rtol=1e-12, atol=1e-10)
    finally:
        jobs.shutdown()
