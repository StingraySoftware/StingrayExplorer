"""Event partition checks against independent scalar row selections."""

import numpy as np
import pytest
from astropy.io import fits

from services.derived_events import DerivedEventService
from services.event_splits import EventSplitRequest, EventSplitService
from services.scientific_compatibility import stored_gti
from services.state_manager import StateManager
from tests.mission_rxte import OBSERVATION, reference_events
from tests.test_process_jobs import _client, _wait, worker_application


STEP = 1 / 32


@pytest.fixture
def app():
    state = StateManager()
    state.add_event_data("existing", reference_events())
    yield from worker_application(state)


def install(state):
    # The 62nd RXTE photon lies exactly on a boundary shared by two
    # windows. Leave excluded photons and an exposed empty window.
    raw = reference_events()
    origin = raw.time[61] - STEP
    keep = (raw.time >= origin) & (raw.time < origin + 9 * STEP)
    events = raw.apply_mask(keep, inplace=False)
    assert len(events.time) == 20
    with fits.open(OBSERVATION) as hdus:
        events.anode = hdus["XTE_SE"].data["ANODEID"][keep].copy()
    windows = [[0, 1], [1, 2], [3, 5], [7, 8]]
    events.gti = origin + np.asarray(windows) * STEP
    events.gti_selection = {"intervals": events.gti.tolist()}
    state.add_event_data("excerpt", events)
    result = DerivedEventService(state).derive_sorted("excerpt", "source")
    assert result["success"], result["message"]
    return dict(
        event_list_name="source",
        expected_dataset_id=state.get_event_identity("source"),
        prefix="part",
    )


@pytest.mark.parametrize(
    "method,windows,counts",
    [
        ("detector", None, [20]),
        ("gti", [[[0, 1]], [[1, 2]], [[3, 5]], [[7, 8]]], [3, 4, 4, 0]),
        ("time", [[[0, 1], [1, 2]], [[3, 4]], [[4, 5]], [[7, 8]]], [7, 3, 1, 0]),
    ],
)
def test_split_retains_aligned_columns_and_windows(method, windows, counts):
    state = StateManager()
    args = install(state)
    source = state.get_event_data("source")
    request = EventSplitRequest(
        **args, method=method, duration=2 * STEP if method == "time" else None
    )
    response = EventSplitService(state).run(request)
    assert response["success"], response
    items = response["data"]["products"]
    assert [item["n_events"] for item in items] == counts
    assert response["data"]["excluded"] == (0 if method == "detector" else 9)
    for i, item in enumerate(items):
        name = f"part_{i + 1:02}"
        assert item["name"] == name
        assert item["dataset_id"] == state.get_event_identity(name)
        child = state.get_event_data(name)
        if method == "detector":
            assert item["detector_id"] == 2
            indices = np.flatnonzero(source.detector_id == 2)
            bounds = source.gti
        else:
            bounds = source.gti[0, 0] + np.asarray(windows[i]) * STEP
            indices = [
                row
                for row, t in enumerate(source.time)
                if any(start <= t < stop for start, stop in bounds)
            ]
        for key in ["time", "pi", "energy", "detector_id", "anode"]:
            column = getattr(source, key)
            np.testing.assert_array_equal(getattr(child, key), column[indices])
            assert not np.shares_memory(column, getattr(child, key))
        np.testing.assert_array_equal(child.gti, bounds)
        assert child.gti_selection == source.gti_selection
        assert child.mjdref == source.mjdref and child.timesys == source.timesys
        (parent,) = child.event_lineage["parents"]
        assert parent["dataset_id"] == args["expected_dataset_id"]
        assert parent["lineage"] == source.event_lineage


def test_detector_split_does_not_invent_missing_gti():
    state = StateManager()
    request = _crab_split(state)
    response = EventSplitService(state).run(request)
    assert response["success"], response
    assert len(response["data"]["products"]) == 2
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
        state.add_event_data("part_03", reference_events())
    if fault == "replaced":
        state.add_event_data("source", reference_events())
    if fault == "missing":
        source.gti = None
    if fault == "columns":
        source.detector_id = None
        method = "detector"
    if fault in ("cap", "precision"):
        args["duration"] = 0.001 if fault == "cap" else 1e-20
        method = "time"
    before = state.event_catalog()[1]
    result = EventSplitService(state).run(EventSplitRequest(**args, method=method))
    assert not result["success"], result
    expected = {
        "collision": "already exists",
        "replaced": "removed or replaced",
        "missing": "explicit good-time intervals",
        "columns": "integer detector ID",
        "cap": "at most 64 time windows",
        "precision": "below the available timestamp precision",
    }
    assert expected[fault] in result["message"], result["message"]
    assert state.event_catalog()[1] == before


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["complete", "replace", "cancel"])
async def test_split_worker(app, action):
    state = app.state.state_manager
    existing = state.event_catalog()[1]
    args = dict(**install(state), method="time", duration=2 * STEP, background=True)
    async with await _client(app) as client:
        if action == "replace":
            with state._lock:
                response = EventSplitService(state).run(
                    EventSplitRequest(**args), app.state.job_manager
                )
                state.add_event_data("source", reference_events())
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
            assert [item["n_events"] for item in products] == [7, 3, 1, 0]
            assert set(state.list_event_names()) == set(existing) | {
                "source",
                "excerpt",
                "part_01",
                "part_02",
                "part_03",
                "part_04",
            }
        else:
            assert job["status"] == ("failed" if action == "replace" else "cancelled")
            assert set(state.list_event_names()) == set(existing) | {
                "source",
                "excerpt",
            }
        assert all(state.get_event_identity(k) == v for k, v in existing.items())


def _relative_rxte_slice(state, anchor, stop):
    # Express the observation in elapsed seconds relative to an actual
    # arrival. Apply one common translation to all photons and GTIs.
    raw = reference_events()
    # These decimal controls specifically exercise the binary64 timestamp
    # grid. The original FITS arrivals and both GTI edges are exactly
    # representable there, including TIMEPIXR's photon-centering offset.
    raw_time = np.asarray(raw.time, dtype=np.float64)
    raw_gti = np.asarray(raw.gti, dtype=np.float64)
    np.testing.assert_array_equal(raw_time, raw.time)
    np.testing.assert_array_equal(raw_gti, raw.gti)
    raw.time, raw.gti = raw_time, raw_gti
    relative = raw.shift(-float(raw_time[1600])).shift(anchor)
    assert relative.gti[0, 0] < 0 < stop < relative.gti[0, 1]
    events = relative.apply_mask((relative.time >= 0) & (relative.time <= stop))
    events.gti = [[0, stop]]
    assert np.count_nonzero(events.time == anchor) == 1
    state.add_event_data("example", events)
    return dict(
        event_list_name="example",
        expected_dataset_id=state.get_event_identity("example"),
        method="time",
        prefix="tiny",
    )


def test_decimal_duration_avoids_roundoff_only_tail():
    state = StateManager()
    args = _relative_rxte_slice(state, 0.9, 0.9)
    data = EventSplitService(state).run(EventSplitRequest(**args, duration=0.3))
    assert data["success"], data
    assert len(data["data"]["products"]) == 3
    assert data["data"]["excluded"] == 1
    assert state.get_event_data("tiny_03").gti[-1, 1] == 0.9


@pytest.mark.parametrize("anchor,part", [(0.3, "tiny_04"), (0.9, "tiny_10")])
def test_decimal_duration_preserves_a_real_tail_and_tied_boundary(anchor, part):
    state = StateManager()
    end = np.nextafter(0.9, np.inf)
    args = _relative_rxte_slice(state, anchor, end)
    response = EventSplitService(state).run(EventSplitRequest(**args, duration=0.1))
    assert response["success"], response
    assert len(response["data"]["products"]) == 10
    assert state.get_event_data(part).time[0] == anchor
    np.testing.assert_array_equal(state.get_event_data("tiny_10").gti, [[0.9, end]])


def test_native_clock_split_retains_exact_translated_arrivals():
    state = StateManager()
    raw = reference_events()
    # Translate the genuine measured clock by one native representable step.
    # The same photon is the boundary on each ABI, including binary128.
    center = np.longdouble(raw.time[61])
    offset = np.nextafter(center, np.longdouble(np.inf)) - center
    raw.high_precision = True
    translated = raw.shift(offset)
    expected_time = np.asarray(raw.time, dtype=np.longdouble) + offset
    np.testing.assert_array_equal(translated.time, expected_time)
    start = translated.time[61] - STEP
    edges = start + np.arange(4, dtype=np.longdouble) * STEP
    assert translated.gti[0, 0] <= edges[0] < edges[-1] <= translated.gti[0, 1]
    if np.finfo(np.longdouble).nmant > np.finfo(np.float64).nmant:
        assert np.any(edges != edges.astype(np.float64))
    keep = (translated.time >= edges[0]) & (translated.time < edges[-1])
    events = translated.apply_mask(keep, inplace=False)
    events.gti = edges[[0, -1]].reshape(1, 2)
    state.add_event_data("measured", events)
    request = EventSplitRequest(
        event_list_name="measured", expected_dataset_id=state.get_event_identity("measured"),
        method="time", duration=STEP, prefix="native",
    )
    result = EventSplitService(state).run(request)
    assert result["success"], result
    assert len(result["data"]["products"]) == 3
    assert result["data"]["excluded"] == 0
    for index, (first, last) in enumerate(zip(edges[:-1], edges[1:], strict=True)):
        child = state.get_event_data(f"native_{index + 1:02}")
        selected = (events.time >= first) & (events.time < last)
        np.testing.assert_array_equal(child.gti, [[first, last]])
        for name in ("time", "pi", "energy", "detector_id"):
            np.testing.assert_array_equal(getattr(child, name), getattr(events, name)[selected])
    assert translated.time[61] in state.get_event_data("native_02").time


def test_tied_crab_arrivals_both_follow_the_half_open_boundary():
    from tests.mission_astrosat import crab_events

    state = StateManager()
    events = crab_events()
    # Two distinct LAXPC detectors recorded the same timestamp.
    edge = events.time[987]
    assert (
        edge == events.time[988] and events.detector_id[987] != events.detector_id[988]
    )
    events.gti = [[events.time[986], edge], [edge, events.time[989]]]
    state.add_event_data("crab", events)
    request = EventSplitRequest(
        event_list_name="crab",
        expected_dataset_id=state.get_event_identity("crab"),
        method="gti",
        prefix="tie",
    )
    response = EventSplitService(state).run(request)
    assert response["success"], response
    np.testing.assert_array_equal(
        state.get_event_data("tie_01").time, events.time[986:987]
    )
    np.testing.assert_array_equal(
        state.get_event_data("tie_02").time, events.time[987:989]
    )
    np.testing.assert_array_equal(
        state.get_event_data("tie_02").detector_id, events.detector_id[987:989]
    )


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
        assert (
            child.event_lineage["parents"][0]["dataset_id"]
            == request.expected_dataset_id
        )
        for key, values in (
            ("time", time),
            ("energy", energy),
            ("detector_id", detectors),
        ):
            column = getattr(child, key)
            assert not np.shares_memory(column, getattr(source, key))
            np.testing.assert_array_equal(np.asarray(column), values[kept])
        np.testing.assert_array_equal(np.ma.getmaskarray(child.energy), mask[kept])
    assert stored_gti(source) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["gti", "energy_mask"])
async def test_split_worker_rejects_same_id_measurement_changes(app, change):
    state = app.state.state_manager
    args = install(state)
    source = state.get_event_data("source")
    if change == "energy_mask":
        source.energy = np.ma.masked_where(source.pi >= 64, source.energy)
    original = state.event_catalog()[1]
    async with await _client(app) as client:
        with state._lock:
            submitted = EventSplitService(state).run(
                EventSplitRequest(**args, method="gti", background=True),
                app.state.job_manager,
            )
            assert submitted["success"], submitted["message"]
            if change == "gti":
                source.gti[0, 0] = source.time[1]
            else:
                # The underlying energy array stays identical.
                source.energy.mask = source.pi >= np.median(source.pi)
                assert np.any(source.energy.mask != (source.pi >= 64))
        job = await _wait(client, submitted["data"]["job_id"])
        assert job["status"] == "failed", job["status"]
        assert "changed" in job["error"]
        assert state.event_catalog()[1] == original
