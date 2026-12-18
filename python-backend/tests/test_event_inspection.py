"""Event summary and preview must measure the exact selected observation."""

import numpy as np
import pytest
from stingray import EventList
from services.data_service import DataService
from services.scientific_compatibility import stored_gti
from services.state_manager import StateManager
from tests.test_process_jobs import _client, app as app


@pytest.mark.parametrize("view", ["get_event_list_info", "get_event_list_full_preview"])
def test_inspection_counts_half_open_gtis_once(view):
    state = StateManager()
    times = np.array([3, 0.1, 1, 1, 1.25, 1.75, 4, 4.25, 6])
    observations = EventList(time=np.sort(times), gti=[[0, 1], [1, 2], [4, 6]])
    observations.time = times.copy()
    state.add_event_data("example", observations)
    response = getattr(DataService(state), view)("example")
    assert response["success"], response
    data = response["data"]
    rows = data["per_gti_rates"]
    assert [row["events"] for row in rows] == [1, 4, 2]
    assert [row["rate"] for row in rows] == [1, 4, 1]
    assert data["total_gti_time"] == 4
    assert data["mean_count_rate"] == pytest.approx(len(times) / (6 - 0.1))
    assert data["good_time_count_rate"] == 7 / 4
    np.testing.assert_array_equal(observations.time, times)


def test_inspection_does_not_invent_gti_or_modify_stored_events():
    state = StateManager()
    observation = EventList(time=[1, 2, 3])
    state.add_event_data("example", observation)
    service = DataService(state)
    assert stored_gti(observation) is None
    for view in (service.get_event_list_info, service.get_event_list_full_preview):
        data = view("example")["data"]
        assert data["gti_count"] == 0
        assert data.get("good_time_count_rate") is None
        assert stored_gti(observation) is None
    assert service.list_event_lists()["data"][0]["gti_count"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", ["", "/full-preview"])
async def test_inspection_requires_selected_id(app, suffix):
    state = app.state.state_manager
    original = state.get_event_identity("ev")
    state.add_event_data("ev", EventList(time=[1, 2, 3], gti=[[0, 4]]))
    replacement = state.get_event_identity("ev")
    async with await _client(app) as client:
        endpoint = "/api/data/ev" + suffix
        old = (
            await client.get(endpoint, params={"expected_dataset_id": original})
        ).json()
        assert not old["success"] and old["data"] is None
        current = (
            await client.get(endpoint, params={"expected_dataset_id": replacement})
        ).json()
        assert current["success"] and current["data"]["dataset_id"] == replacement


@pytest.mark.parametrize("view", ["list_event_lists", "get_event_list_info", "get_event_list_full_preview"])
def test_empty_mask_does_not_hide_observations(view):
    from services.gti_service import GTIService

    state = StateManager()
    state.add_event_data("input", EventList(
        time=[1.0, 2.0], energy=[3.0, 3.5], pi=[300, 350], gti=[[0, 10]],
    ))
    saved = GTIService(state).save_masked("input", [[4, 8]], "quiet")
    assert saved["success"], saved
    service = DataService(state)
    listing = view == "list_event_lists"
    result = service.list_event_lists() if listing else getattr(service, view)("quiet")
    assert result["success"], result
    data = result["data"]
    if listing:
        assert {item["name"] for item in data} == {"quiet", "input"}
        data = next(item for item in data if item["name"] == "quiet")
    else:
        assert data["duration"] is None
        assert data.get("mean_count_rate") is None
        assert data.get("energy_range") is None
        assert data.get("pi_range") is None
        assert data["good_time_count_rate"] == 0
        assert data["total_gti_time"] == 4
    assert data["n_events"] == 0
    assert data["time_range"] == [None, None]
    assert data["dataset_id"] == saved["data"]["destination_dataset_id"]
