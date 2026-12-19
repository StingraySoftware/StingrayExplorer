"""Derived EventLists: filtered, joined, sorted and dead-time-applied copies."""

import json

import numpy as np
import pytest

from models.event_selection import EventSelection
from services.data_service import DataService
from services.derived_events import DerivedEventService
from services.project_service import decode, encode
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import reference_events
from tests.mission_session import grant, grant_session as grant_session
from tests.test_process_jobs import _client, worker_application


def mission_state():
    manager = StateManager()
    raw = reference_events()
    for name, band in (("a", [0, 64]), ("b", [64, 256])):
        manager.add_event_data(name, raw.filter_energy_range(band, use_pi=True))
    return manager


@pytest.fixture
def state():
    return mission_state()


@pytest.fixture
def service(state):
    return DerivedEventService(state)


def _ok(result):
    assert result["success"], result
    json.dumps(result, allow_nan=False)
    return result["data"]


def _lineage(state, name):
    return state.get_event_data(name).event_lineage


# --- filter --------------------------------------------------------------


def test_filter_stores_a_selected_copy_with_lineage(state, service):
    data = _ok(
        service.derive_filtered(
            "a", EventSelection(energy_range=[2.0, 5.0]), output_name="a 2-5 keV"
        )
    )
    derived = state.get_event_data("a 2-5 keV")
    assert data["name"] == "a 2-5 keV"
    assert data["n_events"] == len(derived.time)
    assert np.all((derived.energy >= 2.0) & (derived.energy < 5.0))
    source = state.get_event_data("a")
    assert len(source.time) == 1828
    np.testing.assert_array_equal(derived.time, source.filter_energy_range([2, 5]).time)
    lineage = _lineage(state, "a 2-5 keV")
    assert lineage["operation"] == "filter"
    assert lineage["parents"] == [
        {"name": "a", "dataset_id": state.get_event_identity("a"), "n_events": 1828}
    ]
    assert lineage["parameters"]["selection"]["energy_range_kev"] == [2.0, 5.0]
    assert data["lineage"] == lineage


def test_filter_requires_a_selection(service):
    result = service.derive_filtered("a", EventSelection(), output_name="nothing")
    assert result["success"] is False
    assert "selection" in result["message"].lower()


# --- join ----------------------------------------------------------------


def test_join_merges_bands_into_one_time_ordered_list(state, service):
    data = _ok(
        service.derive_joined(["a", "b"], output_name="M82 all channels", gti_strategy="infer")
    )
    joined = state.get_event_data("M82 all channels")
    assert data["n_events"] == 3518 == len(joined.time)
    assert np.all(np.diff(joined.time) >= 0)
    raw = reference_events()
    for column in ("time", "energy", "pi", "detector_id", "gti"):
        np.testing.assert_array_equal(getattr(joined, column), getattr(raw, column))
    lineage = _lineage(state, "M82 all channels")
    assert lineage["operation"] == "join"
    assert [parent["name"] for parent in lineage["parents"]] == ["a", "b"]
    assert lineage["parameters"] == {"gti_strategy": "infer"}


def test_join_needs_two_distinct_lists(service):
    result = service.derive_joined(["a", "a"], output_name="twice")
    assert result["success"] is False
    assert "two different" in result["message"]


# --- sort ----------------------------------------------------------------


def test_sort_orders_photons_and_keeps_their_columns(state, service):
    raw = reference_events()
    reverse = raw.apply_mask(np.arange(len(raw.time))[::-1], inplace=False)
    assert np.any(np.diff(reverse.time) < 0)
    state.add_event_data("shuffled", reverse)
    _ok(service.derive_sorted("shuffled", output_name="sorted"))
    ordered = state.get_event_data("sorted")
    assert np.all(np.diff(ordered.time) >= 0)
    direct = reverse.sort(inplace=False)
    for column in ("time", "energy", "pi", "detector_id", "gti"):
        np.testing.assert_array_equal(getattr(ordered, column), getattr(direct, column))
        np.testing.assert_array_equal(getattr(ordered, column), getattr(raw, column))
    assert _lineage(state, "sorted")["operation"] == "sort"


# --- dead time -----------------------------------------------------------


@pytest.mark.parametrize("paralyzable", [False, True])
def test_dead_time_removes_photons_inside_the_dead_window(state, service, paralyzable):
    data = _ok(
        service.derive_deadtime(
            "a", dead_time=0.01, paralyzable=paralyzable, output_name="dead"
        )
    )
    dead = state.get_event_data("dead")
    assert 0 < data["n_events"] == len(dead.time) < 1828
    source = state.get_event_data("a")
    direct = source.apply_deadtime(0.01, inplace=False, paralyzable=paralyzable)
    # A rejected photon extends the blind interval only for a paralyzable detector.
    kept = []
    last = -np.inf
    for i, t in enumerate(source.time):
        live = t - last >= 0.01
        if live:
            kept.append(i)
        if live or paralyzable:
            last = t
    assert np.min(np.diff(dead.time)) >= 0.01
    for column in ("time", "energy", "pi", "detector_id"):
        actual = getattr(dead, column)
        np.testing.assert_array_equal(actual, getattr(direct, column))
        np.testing.assert_array_equal(actual, getattr(source, column)[kept])
    np.testing.assert_array_equal(dead.gti, source.gti)
    lineage = _lineage(state, "dead")
    assert lineage["operation"] == "apply_deadtime"
    assert lineage["parameters"] == {
        "dead_time": 0.01,
        "paralyzable": paralyzable,
        "dt_sigma": None,
    }


@pytest.mark.parametrize("paralyzable", [False, True])
def test_dead_time_edges_on_mission_clock(state, service, paralyzable):
    raw = reference_events()
    times = raw.time.copy()
    state.add_event_data("m82", raw)
    # The first gap tests adding a delay to a large mission timestamp.
    # The shortest gap also occurs far from the origin of a relative clock.
    gap = np.diff(times)[0] if paralyzable else np.diff(times).min()
    for name, duration in (("equal", gap), ("inside", np.nextafter(gap, np.inf))):
        data = _ok(service.derive_deadtime("m82", duration, name, paralyzable))
        last = -np.inf
        keep = []
        for i, t in enumerate(times):
            accepted = t - last >= duration
            if accepted:
                keep.append(i)
            if accepted or paralyzable:
                last = t
        actual = state.get_event_data(name)
        assert data["n_events"] == len(keep)
        original = raw.apply_deadtime(float(duration), paralyzable=paralyzable)
        corrected = len(original.time) - len(keep)
        assert data["lineage"]["parameters"].get("boundary_corrections", 0) == corrected
        for column in ("time", "energy", "pi", "detector_id"):
            np.testing.assert_array_equal(getattr(actual, column), getattr(raw, column)[keep])
        np.testing.assert_array_equal(actual.gti, raw.gti)
        np.testing.assert_array_equal(state.get_event_data("m82").time, times)
    assert len(state.get_event_data("inside").time) < len(state.get_event_data("equal").time)


# --- shared behaviour ----------------------------------------------------


def test_existing_names_and_invalid_names_are_rejected(service):
    taken = service.derive_sorted("a", output_name="b")
    assert taken["success"] is False and "already exists" in taken["message"]
    invalid = service.derive_sorted("a", output_name=" spaced")
    assert invalid["success"] is False and "whitespace" in invalid["message"]


def test_missing_parent_is_reported(service):
    result = service.derive_sorted("missing", output_name="sorted")
    assert result["success"] is False and "not found" in result["message"]


def test_derived_lists_appear_in_pickers_with_lineage(state, service):
    _ok(service.derive_sorted("a", output_name="a sorted"))
    listed = DataService(state).list_event_lists()["data"]
    entry = next(item for item in listed if item["name"] == "a sorted")
    assert entry["lineage"]["operation"] == "sort"
    assert next(item for item in listed if item["name"] == "a")["lineage"] is None


def test_analyses_of_derived_lists_record_their_lineage(state, service):
    _ok(service.derive_sorted("a", output_name="a sorted"))
    result = SpectrumService(state).create_power_spectrum("a sorted", dt=0.125)
    assert result["success"], result
    assert result["data"]["inputs"][0]["lineage"]["operation"] == "sort"


def test_lineage_round_trips_through_the_project_codec(state, service):
    _ok(service.derive_joined(["a", "b"], output_name="joined"))
    restored = decode(encode(state.get_event_data("joined")))
    assert restored.event_lineage == _lineage(state, "joined")


def test_lineage_chains_through_derived_parents(state, service):
    _ok(service.derive_filtered("a", EventSelection(pi_range=None, energy_range=[1, 4]), output_name="soft"))
    _ok(service.derive_sorted("soft", output_name="soft sorted"))
    lineage = _lineage(state, "soft sorted")
    assert lineage["parents"][0]["name"] == "soft"
    assert lineage["parents"][0]["lineage"]["operation"] == "filter"


# --- routes --------------------------------------------------------------


@pytest.fixture
def app(state):
    yield from worker_application(state)


async def _post(app, path, body):
    async with await _client(app) as client:
        return await client.post(path, json=body)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path,body",
    [
        (
            "/api/data/derived/filter",
            {"event_list_name": "a", "selection": {"energy_range": [2, 5]}},
        ),
        ("/api/data/derived/join", {"event_list_names": ["a", "b"]}),
        ("/api/data/derived/sort", {"event_list_name": "a"}),
        ("/api/data/derived/deadtime", {"event_list_name": "a", "dead_time": 0.01}),
    ],
)
async def test_derived_routes_store_new_lists(app, state, path, body):
    response = await _post(app, path, {**body, "output_name": "derived"})
    assert response.status_code == 200, response.text
    assert response.json()["success"], response.json()
    assert state.get_event_data("derived").event_lineage["parents"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path,body",
    [
        ("/api/data/derived/deadtime", {"event_list_name": "a", "dead_time": 0}),
        ("/api/data/derived/deadtime", {"event_list_name": "a", "dead_time": -1}),
        ("/api/data/derived/join", {"event_list_names": ["a"]}),
        (
            "/api/data/derived/join",
            {"event_list_names": ["a", "b"], "gti_strategy": "guess"},
        ),
        (
            "/api/data/derived/filter",
            {"event_list_name": "a", "selection": {"energy_range": [5, 2]}},
        ),
    ],
)
async def test_derived_routes_reject_invalid_requests(app, path, body):
    response = await _post(app, path, {**body, "output_name": "derived"})
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_filter_route_reports_inapplicable_selection_as_422(app):
    response = await _post(
        app,
        "/api/data/derived/filter",
        {
            "event_list_name": "a",
            "selection": {"energy_range": [50, 60]},
            "output_name": "empty",
        },
    )
    assert response.status_code == 422
    assert "leaves no events" in response.json()["detail"]


def test_derived_lists_and_selected_results_survive_a_saved_project(
    tmp_path, grant_session
):
    grant_session.submit(_save_and_reopen, tmp_path).result()


def _save_and_reopen(tmp_path):
    from services.project_service import ProjectService

    state = mission_state()
    service = DerivedEventService(state)
    _ok(service.derive_filtered("a", EventSelection(energy_range=[2, 5]), "a mid"))
    _ok(service.derive_joined(["a mid", "b"], output_name="joined"))
    spectrum = SpectrumService(state).create_power_spectrum(
        "a",
        dt=0.125,
        output_name="soft pds",
        selection=EventSelection(energy_range=[0.5, 2.0]),
    )
    assert spectrum["success"], spectrum

    path = tmp_path / "selection.srproj"
    saved = ProjectService(state_manager=state).save(
        str(path), grant(path, "write"), {}, None
    )
    assert saved["success"], saved
    target = StateManager()
    opened = ProjectService(state_manager=target).reopen(
        str(path), grant(path, "read")
    )
    assert opened["success"], opened

    for name in ("a mid", "joined"):
        assert target.get_event_data(name).event_lineage == _lineage(state, name)
        assert target.get_event_identity(name) == state.get_event_identity(name)
    joined_parents = target.get_event_data("joined").event_lineage["parents"]
    assert joined_parents[0]["lineage"]["operation"] == "filter"
    identity = target.get_spectrum_data("soft pds").result_identity
    assert identity["inputs"][0]["selection"]["energy_range_kev"] == [0.5, 2.0]


def test_filter_replacement_between_capture_and_selection(state, service):
    import sys

    original = state.get_event_identity("a")
    replacement = reference_events().filter_energy_range([2, 5])

    def replace_parent(frame, event, arg):
        if (event == "return" and frame.f_code is DerivedEventService._capture.__code__
                and state.get_event_identity("a") == original):
            state.add_event_data("a", replacement)

    previous = sys.getprofile()
    try:
        sys.setprofile(replace_parent)
        result = service.derive_filtered("a", EventSelection(energy_range=[2, 5]), "unsafe")
    finally:
        sys.setprofile(previous)
    assert state.get_event_identity("a") != original
    assert not result["success"], result
    assert not state.has_event_data("unsafe")


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["filter", "join", "sort", "deadtime", "preview"])
async def test_selection_rejects_replaced_sources(app, state, operation):
    before = state.get_event_identity("a")
    args = {"event_list_name": "a", "expected_dataset_id": before}
    if operation in ("filter", "preview"):
        args["selection"] = {"energy_range": [2, 5]}
    elif operation == "join":
        args = {"event_list_names": ["b", "a"], "expected_dataset_ids": [state.get_event_identity("b"), before]}
    elif operation == "deadtime":
        args["dead_time"] = .01
    if operation != "preview":
        args["output_name"] = "output"
    path = "/api/data/" + ("selection-preview" if operation == "preview" else "derived/" + operation)
    state.add_event_data("a", reference_events().filter_energy_range([0, 32], use_pi=True))
    response = await _post(app, path, args)
    assert response.status_code == 200, response.text
    assert not response.json()["success"]
    assert not state.has_event_data("output")
    current = state.get_event_identity("a")
    if operation == "join":
        args["expected_dataset_ids"][1] = current
    else:
        args["expected_dataset_id"] = current
    response = await _post(app, path, args)
    assert response.status_code == 200, response.text
    data = _ok(response.json())
    if operation == "preview":
        assert data["dataset_id"] == current
    else:
        assert data["lineage"]["parents"][-1]["dataset_id"] == current
        assert data["dataset_id"] == state.get_event_identity("output")


@pytest.mark.parametrize("operation", ["sort", "deadtime"])
@pytest.mark.parametrize("column", ["time", "gti"])
def test_missing_clock_rows_prevent_derived_publication(state, service, column, operation):
    source = state.get_event_data("a")
    if column == "time":
        source.time = np.ma.masked_where(source.pi < 5, source.time)
    else:
        source._gti = np.ma.masked_equal(source.gti, source.gti[0, 1])
    assert np.ma.is_masked(getattr(source, column))
    before = state.event_catalog()[1]
    result = (service.derive_sorted("a", "child") if operation == "sort" else
              service.derive_deadtime("a", 0.01, "child"))
    assert not result["success"], result["message"]
    assert "masked" in result["message"].lower()
    assert state.event_catalog()[1] == before
    assert np.ma.is_masked(getattr(source, column))
