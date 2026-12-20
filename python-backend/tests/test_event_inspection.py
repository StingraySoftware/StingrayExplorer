"""Event summary and preview must measure the exact selected observation."""

import numpy as np
import pytest

from services.data_service import DataService
from services.scientific_compatibility import stored_gti
from services.state_manager import StateManager
from services.utility_helpers import GrantedReadFile
from tests.mission_astrosat import crab_events
from tests.mission_rxte import OBSERVATION, reference_events
from tests.test_process_jobs import _client, worker_application


@pytest.fixture
def app():
    state = StateManager()
    state.add_event_data("ev", reference_events())
    yield from worker_application(state)


@pytest.mark.parametrize("view", ["get_event_list_info", "get_event_list_full_preview"])
def test_inspection_counts_half_open_gtis_once(view):
    state = StateManager()
    observations = crab_events()
    # User-selected windows for testing boundary arithmetic only. The
    # published excerpt has no verified exposure. Preserve both tied photons.
    raw = observations.time.copy()
    assert raw[987] == raw[988]
    bounds = raw[[[986, 987], [987, 991], [994, 996]]]
    observations.gti = bounds
    times = raw[::-1].copy()
    for key in ("time", "energy", "detector_id"):
        setattr(observations, key, getattr(observations, key)[::-1].copy())
    state.add_event_data("example", observations)
    response = getattr(DataService(state), view)("example")
    assert response["success"], response
    data = response["data"]
    rows = data["per_gti_rates"]
    counts = [np.count_nonzero((times >= a) & (times < b)) for a, b in bounds]
    widths = bounds[:, 1] - bounds[:, 0]
    assert [row["events"] for row in rows] == counts == [1, 4, 2]
    # Counts and interval arithmetic stay native; public rates are binary64.
    np.testing.assert_array_equal(
        [row["rate"] for row in rows], np.asarray(np.asarray(counts) / widths, dtype=float)
    )
    assert data["total_gti_time"] == float(widths.sum())
    assert data["mean_count_rate"] == float(len(times) / np.ptp(times))
    assert data["good_time_count_rate"] == float(7 / widths.sum())
    np.testing.assert_array_equal(observations.time, times)


@pytest.mark.parametrize("view", ["get_event_list_info", "get_event_list_full_preview"])
def test_tied_arrivals_have_no_elapsed_time_rate(view):
    observed = crab_events()
    tied = observed.apply_mask(observed.time == observed.time[987])
    assert len(tied.time) == 2 and np.ptp(tied.time) == 0
    state = StateManager()
    state.add_event_data("tie", tied)
    result = getattr(DataService(state), view)("tie")
    assert result["success"], result["message"]
    assert result["data"]["duration"] == 0
    assert result["data"].get("mean_count_rate") is None


@pytest.mark.parametrize("view", ["get_event_list_info", "get_event_list_full_preview"])
def test_zero_width_selection_cannot_measure_a_rate(view):
    # A legacy selection between the two recorded LAXPC rows at the same
    # timestamp has zero exposure. Retain the endpoints for inspection.
    observed = crab_events()
    observed.gti = observed.time[[[987, 988]]]
    state = StateManager()
    state.add_event_data("tie", observed)
    result = getattr(DataService(state), view)("tie")
    assert result["success"], result["message"]
    row, = result["data"]["per_gti_rates"]
    assert row["duration"] == row["events"] == 0
    assert row["rate"] is None
    assert result["data"].get("good_time_count_rate") is None


@pytest.mark.parametrize("view", ["get_event_list_info", "get_event_list_full_preview"])
def test_overlapping_windows_allow_inspection_without_double_counting(view):
    # Measured boundaries from two overlapping selections on the Crab excerpt.
    observed = crab_events()
    bounds = observed.time[[[0, 500], [490, 999]]]
    observed.gti = bounds.copy()
    state = StateManager()
    state.add_event_data("crab", observed)
    result = getattr(DataService(state), view)("crab")
    assert result["success"], result["message"]
    data = result["data"]
    np.testing.assert_array_equal(data["gti_list"], bounds)
    assert [row["events"] for row in data["per_gti_rates"]] == [500, 509]
    assert data.get("total_gti_time") is None
    assert data.get("good_time_count_rate") is None
    assert any("overlap" in message for message in data["gti_warnings"])
    if view == "get_event_list_full_preview":
        assert data["additional_columns"] == []
        validity, = (item for item in data["validation_issues"] if item["type"] == "gti_validity")
        assert validity["status"] == "fail" and validity["count"] == 1
    np.testing.assert_array_equal(stored_gti(observed), bounds)


@pytest.mark.parametrize("view", ["get_event_list_info", "get_event_list_full_preview"])
@pytest.mark.parametrize("reverse", [False, True])
def test_arrival_statistics_preserve_measured_order_and_precision(view, reverse):
    state = StateManager()
    observed = reference_events()
    times = observed.time.copy()
    gaps = np.diff(times)
    if reverse:
        observed = observed.apply_mask(np.arange(len(times) - 1, -1, -1))
    original = observed.time.copy()
    np.testing.assert_array_equal(original, times[::-1] if reverse else times)
    state.add_event_data("input", observed)
    response = getattr(DataService(state), view)("input")
    assert response["success"], response["message"]
    data = response["data"]
    for key in ("min", "max", "mean", "median", "std"):
        assert data[f"{key}_time_diff"] == float(getattr(np, key)(gaps))
    np.testing.assert_array_equal(data["time_range"], times[[0, -1]])
    assert data["per_gti_rates"][0]["events"] == 3415
    if view == "get_event_list_full_preview":
        np.testing.assert_array_equal(data["times_preview"], original[:10])
    np.testing.assert_array_equal(observed.time, original)


def test_ordered_arrivals_reuse_measured_storage_even_with_ties():
    from services.data_service import _ordered_arrivals

    arrivals = crab_events().time
    assert arrivals[987] == arrivals[988]
    assert _ordered_arrivals(arrivals) is arrivals
    reverse = _ordered_arrivals(arrivals[::-1])
    assert not np.shares_memory(reverse, arrivals)
    np.testing.assert_array_equal(reverse, arrivals)


def test_inspection_does_not_invent_gti_or_modify_stored_events():
    state = StateManager()
    observation = crab_events()
    state.add_event_data("example", observation)
    service = DataService(state)
    assert stored_gti(observation) is None
    for view in (service.get_event_list_info, service.get_event_list_full_preview):
        data = view("example")["data"]
        assert data["gti_count"] == 0
        if "additional_columns" in data:
            assert data["additional_columns"] == []
        assert data.get("good_time_count_rate") is None
        assert stored_gti(observation) is None
    assert service.list_event_lists()["data"][0]["gti_count"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", ["", "/full-preview"])
async def test_inspection_requires_selected_id(app, suffix):
    state = app.state.state_manager
    original = state.get_event_identity("ev")
    state.add_event_data("ev", crab_events())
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
    raw = reference_events()
    state.add_event_data("input", raw)
    # Interior of a measured interarrival gap, inside the native GTI.
    times = raw.time[(raw.time >= raw.gti[0, 0]) & (raw.time < raw.gti[0, 1])]
    i = np.argmax(np.diff(times))
    low, high = times[i] + 0.01, times[i + 1] - 0.01
    assert high > low
    # Manual GTI inputs are binary64 wire endpoints, including on wider hosts.
    requested = np.asarray([[low, high]], dtype=float)
    assert times[i] < requested[0, 0] < requested[0, 1] < times[i + 1]
    saved = GTIService(state).save_masked("input", [[low, high]], "quiet")
    assert saved["success"], saved
    np.testing.assert_array_equal(stored_gti(state.get_event_data("quiet")), requested)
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
        assert data["total_gti_time"] == float(requested[0, 1] - requested[0, 0])
    assert data["n_events"] == 0
    assert data["time_range"] == [None, None]
    assert data["dataset_id"] == saved["data"]["destination_dataset_id"]


@pytest.mark.parametrize("start,count", [(37, 91), (0, 3518)])
def test_row_selection_exposure_is_identified_after_reopen(start, count):
    from services.project_service import decode, encode

    raw = reference_events()
    state = StateManager()
    with OBSERVATION.open("rb") as stream:
        result = DataService(state).load_event_list_by_event_count(
            str(OBSERVATION), "selected", start_index=start, count=count,
            _file_source=GrantedReadFile(OBSERVATION, stream, OBSERVATION.stat().st_size),
        )
    assert result["success"], result
    warnings = result["data"]["gti_warnings"] or []
    assert any("row selection" in message.lower() for message in warnings) == (count < len(raw.time))
    events = state.get_event_data("selected")
    identity = state.get_event_identity("selected")
    restored = StateManager()
    restored.add_event_data_with_identity("selected", decode(encode(events)), identity)
    selected = raw.time[start:start + count]
    low, high = raw.gti[0]
    inside = np.count_nonzero((selected >= low) & (selected < high))
    for workspace in (state, restored):
        service = DataService(workspace)
        np.testing.assert_array_equal(workspace.get_event_data("selected").time, selected)
        item, = service.list_event_lists()["data"]
        assert item["gti_warnings"] == warnings and item["dataset_id"] == identity
        for read in (service.get_event_list_info, service.get_event_list_full_preview):
            response = read("selected", expected_dataset_id=identity)
            assert response["success"], response
            data = response["data"]
            np.testing.assert_array_equal(data["gti_list"], raw.gti)
            assert data["good_time_count_rate"] == float(inside / (high - low))
            assert data["gti_warnings"] == warnings
