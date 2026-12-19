"""Energy-resolved products must use the photons the observer selected."""

import numpy as np
import pytest

from services.job_manager import JobManager
from tests.check_rxte_bands import independent
from tests.mission_rxte import load_observation, observed_window, reference_events
from tests.test_process_jobs import _client, _wait
from tests.test_workspace_workflow import _empty_app


ROUTES = (
    "rms-spectrum", "lag-spectrum", "excess-variance", "variable-energy-spectrum",
    "covariance-spectrum", "avg-covariance-spectrum",
)


def _parameters(route):
    params = dict(event_list_name="obs", bin_time=0.0625, energy_min=0.5, energy_max=10, n_bands=3)
    if route != "excess-variance":
        params.update(freq_min=0.125, freq_max=1)
        if route != "covariance-spectrum":
            params["segment_size"] = 8
    if route == "variable-energy-spectrum":
        params.update(energy_max=80, n_bands=7, log_bands=True, freq_min=0.1)
    return params


def _check_panels(data):
    events = reference_events()
    start, stop = events.gti[0]
    inside = events.apply_mask((events.time >= start) & (events.time < stop))
    inside.gti = events.gti
    assert len(inside.time) == 3415
    edges = np.geomspace(0.5, 80, 8)
    np.testing.assert_allclose(data["energy"], (edges[1:] + edges[:-1]) / 2, rtol=2e-14)
    values = {}
    for panel in ("counts", "rms", "lag"):
        values[panel] = np.asarray(data[panel]["spectrum"], float)
        values[panel + "_error"] = np.asarray(data[panel]["error"], float)
    independent(inside, edges, values)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ROUTES)
async def test_energy_name_reuse(route):
    app = _empty_app()
    state = app.state.state_manager
    jobs = app.state.job_manager = JobManager(state, None, max_workers=1)
    state.add_event_data("obs", observed_window(pi=(0, 64)))
    original = state.get_event_identity("obs")
    state.remove_event_data("obs")
    load_observation(state, "obs")
    current = state.get_event_identity("obs")
    assert current != original
    url = "/api/varenergy/" + route
    try:
        async with await _client(app) as client:
            params = {**_parameters(route), "output_name": "stored"}
            for background in (False, True):
                request = dict(params, expected_dataset_id=original, background=background)
                stale = (await client.post(url, json=request)).json()
                assert not stale["success"], "Reused name accepted a different observation"
                assert "replaced" in stale["message"].lower()
                assert state.get_analysis_result("stored") is None
            legacy = (await client.post(url, json=_parameters(route))).json()
            assert legacy["success"], legacy
            pinned = (await client.post(url, json=dict(params, expected_dataset_id=current))).json()
            assert pinned["success"], pinned
            assert pinned["data"] == legacy["data"]
            if route == "variable-energy-spectrum":
                _check_panels(pinned["data"])
            source = state.get_analysis_result("stored")["provenance"]["input_source"]
            assert source["dataset_id"] == current
            assert source["name"] == "obs"
    finally:
        jobs.shutdown()


@pytest.mark.asyncio
async def test_queued_energy_preserves_source_id():
    app = _empty_app()
    state = app.state.state_manager
    jobs = app.state.job_manager = JobManager(state, None, max_workers=1)
    load_observation(state, "obs")
    current = state.get_event_identity("obs")
    try:
        async with await _client(app) as client:
            endpoint = "/api/varenergy/rms-spectrum"
            direct = (await client.post(endpoint, json=_parameters("rms-spectrum"))).json()
            assert direct["success"] and any(v is not None for v in direct["data"]["spectrum"])
            params = dict(_parameters("rms-spectrum"), expected_dataset_id=current,
                          background=True, output_name="queued")
            response = (await client.post("/api/varenergy/rms-spectrum", json=params)).json()
            assert response["success"], response
            job_id = response["data"]["job_id"]
            job = await _wait(client, job_id)
            assert job["status"] == "completed", job
            delivered = (await client.get(f"/api/jobs/{job_id}/result")).json()
            assert delivered["success"]
            assert delivered["data"] == direct["data"]
            assert state.get_analysis_result("queued")["provenance"]["input_source"]["dataset_id"] == current
    finally:
        jobs.shutdown()


def test_energy_publication_rejects_reuse_after_capture():
    import sys

    from services.state_manager import StateManager
    from services.varenergy_service import VarEnergyService

    state = StateManager()
    load_observation(state, "obs")
    original = state.get_event_identity("obs")

    def reuse_after_capture(frame, event, result):
        if event == "return" and frame.f_code is StateManager.copy_event_data_with_identity.__code__:
            assert result[1] == original
            assert state.remove_event_data("obs")
            state.add_event_data("obs", observed_window(pi=(64, 256)))

    previous = sys.getprofile()
    try:
        sys.setprofile(reuse_after_capture)
        result = VarEnergyService(state).rms_spectrum(
            **_parameters("rms-spectrum"), output_name="late", expected_dataset_id=original
        )
    finally:
        sys.setprofile(previous)
    assert state.get_event_identity("obs") != original
    assert not result["success"]
    assert "replaced" in result["message"].lower()
    assert state.get_analysis_result("late") is None
