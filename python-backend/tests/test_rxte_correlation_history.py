"""Retrieve earlier stored correlations by identity through the desktop API."""

from copy import deepcopy

import pytest

from services.state_manager import StateManager
from tests.mission_rxte import load_observation
from tests.test_process_jobs import _client, worker_application


@pytest.fixture
def app():
    state = StateManager()
    load_observation(state)
    yield from worker_application(state)


@pytest.mark.asyncio
async def test_correlation_history_is_read_only_and_requires_the_selected_id(app):
    state = app.state.state_manager
    path = "/api/correlation/stored"
    async with await _client(app) as client:
        cross = (await client.post("/api/correlation/cross-correlation", json={
            "event_list_1_name": "m82", "event_list_2_name": "m82", "dt": 24,
            "mode": "full", "selection_1": {"pi_range": [25, 26]},
            "selection_2": {"pi_range": [26, 27]}, "output_name": "tied",
        })).json()
        auto = (await client.post("/api/correlation/auto-correlation", json={
            "event_list_name": "m82", "dt": 0.125, "output_name": "auto",
        })).json()
        assert cross["success"] and auto["success"]
        before = deepcopy(state.get_analysis_result())
        ids = [r["stored_result"]["result_id"] for r in (cross, auto)]
        assert ids[0] != ids[1]
        for result, other in [(cross, ids[1]), (auto, ids[0])]:
            identity = result["stored_result"]
            name = identity["name"]
            response = await client.post(path, json={
                "name": name, "expected_result_id": identity["result_id"],
            })
            assert response.status_code == 200
            assert response.json()["success"]
            view = response.json()["data"]
            for key in ("name", "result_id", "backend_session_id", "kind"):
                assert view[key] == identity[key]
            for key in ("time_lags", "corr", "mode", "dt", "n", "time_shift", "norm", "warnings"):
                assert view[key] == result["data"][key]
            assert view["source_names"] == (["m82", "m82"] if name == "tied" else ["m82"])
            assert view["source_ids"] == [state.get_event_identity("m82")] * len(view["source_names"])
            if name == "tied":
                assert view["source_bands"] == [
                    {"unit": "PI", "bounds": [25, 26]},
                    {"unit": "PI", "bounds": [26, 27]},
                ]
            else:
                assert view["source_bands"] == [None]
            wrong = await client.post(path, json={"name": name, "expected_result_id": other})
            assert not wrong.json()["success"] and wrong.json()["data"] is None
            missing = await client.post(path, json={"name": name})
            assert missing.status_code == 422
        assert state.get_analysis_result() == before


@pytest.mark.asyncio
async def test_history_retains_detector_time_and_gti_selections(app):
    start, stop = 503797855.03125, 503797855.0625
    inputs = [
        {"detector_ids": [2], "time_intervals": [[start, stop]], "pi_range": [0, 64]},
        {"gti": [[start, stop]], "pi_range": [64, 256]},
    ]
    async with await _client(app) as client:
        result = (await client.post("/api/correlation/cross-correlation", json={
            "event_list_1_name": "m82", "event_list_2_name": "m82", "dt": 2**-15,
            "selection_1": inputs[0], "selection_2": inputs[1], "output_name": "fine",
        })).json()
        assert result["success"] and result["data"]["time_shift"] == -(2**-15)
        store = app.state.state_manager
        before = deepcopy(store.get_analysis_result("fine"))
        view = (await client.post("/api/correlation/stored", json={
            "name": "fine", "expected_result_id": result["stored_result"]["result_id"],
        })).json()
        assert view["success"], view.get("message")
        data = view["data"]
        assert data["interval"] == [start, stop]
        assert data["source_filters"] == [
            {"detector_ids": [2], "time_intervals": [[start, stop]]},
            {"gti": [[start, stop]]},
        ]
        assert [band["bounds"] for band in data["source_bands"]] == [[0, 64], [64, 256]]
        assert data["corr"] == before["corr"]
        assert data["time_lags"] == before["time_lags"]
        assert store.get_analysis_result("fine") == before
