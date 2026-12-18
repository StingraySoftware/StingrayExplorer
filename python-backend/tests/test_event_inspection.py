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
