"""Event partition checks against independent scalar row selections."""

import numpy as np
import pytest
from stingray import EventList

from services.event_splits import EventSplitRequest, EventSplitService
from services.scientific_compatibility import stored_gti
from services.state_manager import StateManager
from tests.test_process_jobs import _client, _wait, app as app


def install(state):
    events = EventList(
        time=[0, 0.5, 1, 1, 1.5, 2, 3.5, 4, 4.25, 5, 8],
        pi=np.arange(11) + 10,
        energy=np.arange(11) * 0.25,
        detector_id=np.array([2, 4, 4, 2, 2, 4, 2, 2, 2, 4, 4]),
        gti=[[0, 1], [1, 2], [3, 5], [7, 8]],
        mjdref=59000.125,
    )
    events.quality = np.arange(11) * 5
    events.timesys = "TT"
    events.gti_selection = {"extension": "GTI"}
    events.event_lineage = {"operation": "earlier"}
    state.add_event_data("source", events)
    return dict(
        event_list_name="source",
        expected_dataset_id=state.get_event_identity("source"),
        prefix="part",
    )


@pytest.mark.parametrize(
    "method,indices,windows",
    [
        ("detector", [[0, 3, 4, 6, 7, 8], [1, 2, 5, 9, 10]], None),
        (
            "gti",
            [[0, 1], [2, 3, 4], [6, 7, 8], []],
            [[[0, 1]], [[1, 2]], [[3, 5]], [[7, 8]]],
        ),
        (
            "time",
            [[0, 1, 2, 3, 4], [6], [7, 8], []],
            [[[0, 1], [1, 2]], [[3, 4]], [[4, 5]], [[7, 8]]],
        ),
    ],
)
def test_split_retains_aligned_columns_and_windows(method, indices, windows):
    state = StateManager()
    args = install(state)
    source = state.get_event_data("source")
    request = EventSplitRequest(
        **args, method=method, duration=2 if method == "time" else None
    )
    response = EventSplitService(state).run(request)
    assert response["success"], response
    items = response["data"]["products"]
    assert len(items) == len(indices)
    assert response["data"]["excluded"] == (0 if method == "detector" else 3)
    for i, item in enumerate(items):
        name = f"part_{i + 1:02}"
        assert item["name"] == name
        assert item["dataset_id"] == state.get_event_identity(name)
        child = state.get_event_data(name)
        for key in ["time", "pi", "energy", "detector_id", "quality"]:
            column = getattr(source, key)
            np.testing.assert_array_equal(getattr(child, key), column[indices[i]])
            assert not np.shares_memory(column, getattr(child, key))
        np.testing.assert_array_equal(
            child.gti, source.gti if windows is None else windows[i]
        )
        assert child.gti_selection == source.gti_selection
        assert child.mjdref == source.mjdref and child.timesys == "TT"
        (parent,) = child.event_lineage["parents"]
        assert parent["dataset_id"] == args["expected_dataset_id"]
        assert parent["lineage"] == source.event_lineage
        if method == "detector":
            assert item["detector_id"] == [2, 4][i]


def test_detector_split_does_not_invent_missing_gti():
    state = StateManager()
    args = install(state)
    state.get_event_data("source").gti = None
    response = EventSplitService(state).run(
        EventSplitRequest(**args, method="detector")
    )
    assert response["success"], response
    assert all(stored_gti(events) is None for name, events in state.get_event_data())


@pytest.mark.parametrize(
    "fault", ["collision", "replaced", "missing", "columns", "cap", "precision"]
)
def test_split_failure_publishes_no_partial_products(fault):
    state = StateManager()
    args = install(state)
    method = "gti"
    source = state.get_event_data("source")
    if fault == "collision":
        state.add_event_data("part_03", EventList(time=[4]))
    if fault == "replaced":
        install(state)
    if fault == "missing":
        source.gti = None
    if fault == "columns":
        source.detector_id = None
        method = "detector"
    if fault in ("cap", "precision"):
        args["duration"] = 0.01 if fault == "cap" else 1e-20
        method = "time"
        if fault == "precision":
            source.gti = [[1e9, 1e9 + 8]]
    before = state.event_catalog()[1]
    result = EventSplitService(state).run(EventSplitRequest(**args, method=method))
    assert not result["success"], result
    assert state.event_catalog()[1] == before


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["complete", "replace", "cancel"])
async def test_split_worker(app, action):
    state = app.state.state_manager
    existing = state.event_catalog()[1]
    args = dict(**install(state), method="time", duration=2, background=True)
    async with await _client(app) as client:
        if action == "replace":
            with state._lock:
                response = EventSplitService(state).run(
                    EventSplitRequest(**args), app.state.job_manager
                )
                install(state)
        else:
            response = (await client.post("/api/data/derived/split", json=args)).json()
        assert response["success"], response
        job_id = response["data"]["job_id"]
        if action == "cancel":
            assert (await client.post(f"/api/jobs/{job_id}/cancel")).json()["success"]
        job = await _wait(client, job_id)
        if action == "complete":
            assert job["status"] == "completed", job
            products = (await client.get(f"/api/jobs/{job_id}/result")).json()["data"][
                "products"
            ]
            assert [item["n_events"] for item in products] == [5, 1, 2, 0]
            assert set(state.list_event_names()) == set(existing) | {
                "source",
                "part_01",
                "part_02",
                "part_03",
                "part_04",
            }
        else:
            assert job["status"] == ("failed" if action == "replace" else "cancelled")
            assert set(state.list_event_names()) == set(existing) | {"source"}
        assert all(state.get_event_identity(k) == v for k, v in existing.items())


def test_decimal_duration_avoids_roundoff_only_tail():
    state = StateManager()
    args = install(state)
    state.get_event_data("source").gti = [[0, 0.9]]
    data = EventSplitService(state).run(
        EventSplitRequest(**args, method="time", duration=0.3)
    )
    assert data["success"], data
    assert len(data["data"]["products"]) == 3
    assert state.get_event_data("part_03").gti[-1, 1] == 0.9


def test_decimal_duration_preserves_a_real_tail_and_tied_boundary():
    state = StateManager()
    end = np.nextafter(0.9, np.inf)
    state.add_event_data("example", EventList(time=[0.3, 0.9, end], gti=[[0.0, end]]))
    request = EventSplitRequest(
        event_list_name="example",
        expected_dataset_id=state.get_event_identity("example"),
        method="time",
        duration=0.1,
        prefix="tiny",
    )
    response = EventSplitService(state).run(request)
    assert response["success"], response
    assert len(response["data"]["products"]) == 10
    np.testing.assert_array_equal(state.get_event_data("tiny_04").time, [0.3])
    np.testing.assert_array_equal(state.get_event_data("tiny_10").time, [0.9])
    np.testing.assert_array_equal(state.get_event_data("tiny_10").gti, [[0.9, end]])


def _crab_split(state):
    from tests.mission_astrosat import crab_events

    events = crab_events()
    assert stored_gti(events) is None
    state.add_event_data("crab", events)
    return EventSplitRequest(
        event_list_name="crab",
        expected_dataset_id=state.get_event_identity("crab"),
        prefix="laxpc",
        method="detector",
    )


@pytest.mark.parametrize("column", ["detector_id", "time"])
def test_crab_split_rejects_missing_partition_data_without_publication(column):
    state = StateManager()
    request = _crab_split(state)
    source = state.get_event_data("crab")
    # Exclude measurements from detector 2. Its first row is beyond the
    # first 100 photons, so a prefix-only validity check would miss it.
    mask = source.detector_id == 2
    setattr(source, column, np.ma.masked_where(mask, getattr(source, column)))
    assert np.ma.is_masked(getattr(source, column))
    before = state.event_catalog()[1]
    result = EventSplitService(state).run(request)
    assert not result["success"], result["data"]["products"]
    assert "masked" in result["message"].lower()
    assert state.event_catalog()[1] == before
    np.testing.assert_array_equal(np.ma.getmaskarray(getattr(source, column)), mask)


def test_crab_detector_split_preserves_missing_energy_and_absent_gti():
    from tests.mission_astrosat import checked_rows

    state = StateManager()
    request = _crab_split(state)
    source = state.get_event_data("crab")
    time, energy, detectors = checked_rows()
    mask = energy >= 10
    source.energy = np.ma.masked_where(mask, source.energy)
    result = EventSplitService(state).run(request)
    assert result["success"], result["message"]
    products = result["data"]["products"]
    assert [item["n_events"] for item in products] == [453, 547]
    assert result["data"]["excluded"] == 0
    for detector, item in enumerate(products, start=1):
        kept = detectors == detector
        child = state.get_event_data(item["name"])
        assert stored_gti(child) is None
        assert item["detector_id"] == detector
        assert child.event_lineage["parents"][0]["dataset_id"] == request.expected_dataset_id
        for key, values in (("time", time), ("energy", energy), ("detector_id", detectors)):
            column = getattr(child, key)
            assert not np.shares_memory(column, getattr(source, key))
            np.testing.assert_array_equal(np.asarray(column), values[kept])
        np.testing.assert_array_equal(np.ma.getmaskarray(child.energy), mask[kept])
    assert stored_gti(source) is None
