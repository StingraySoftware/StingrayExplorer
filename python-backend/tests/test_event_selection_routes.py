"""Every application route that reads an EventList accepts and applies a selection."""

import itertools
import json

import httpx
import numpy as np
import pytest

from main import create_app
from services.state_manager import StateManager
from tests.backend_auth import TEST_BACKEND_AUTH_HEADERS, TEST_BACKEND_SESSION_SECRET
from tests.mission_astrosat import detector_pair
from tests.mission_rxte import observed_window

_names = (f"out{index}" for index in itertools.count())

SINGLE = {
    "/api/lightcurve/from-event-list": {"dt": 0.5},
    "/api/lightcurve/weighted": {"dt": 0.5, "weight_column": "relative_energy"},
    "/api/spectrum/power-spectrum": {"dt": 0.125},
    "/api/spectrum/averaged-power-spectrum": {"dt": 0.125, "segment_size": 8.0},
    "/api/spectrum/dynamical-power-spectrum": {"dt": 0.125, "segment_size": 8.0},
    "/api/timing/bispectrum": {"dt": 0.25, "maxlag": 10},
    "/api/timing/power-colors": {
        "dt": 0.0625,
        "segment_size": 8.0,
        "freq_ranges": {
            "A": (0.125, 0.5),
            "B": (0.5, 1.0),
            "C": (1.0, 2.0),
            "D": (2.0, 4.0),
        },
    },
    "/api/correlation/auto-correlation": {"dt": 0.125},
    "/api/deadtime/pds-correction": {
        "dt": 0.0625,
        "segment_size": 8.0,
        "dead_time": 0.0001,
    },
}
PAIR = {
    "/api/spectrum/cross-spectrum": {"dt": 0.125},
    "/api/spectrum/averaged-cross-spectrum": {"dt": 0.125, "segment_size": 8.0},
    "/api/timing/time-lags": {"dt": 0.125, "segment_size": 8.0},
    "/api/timing/coherence": {"dt": 0.125, "segment_size": 8.0},
    "/api/correlation/cross-correlation": {"dt": 0.125},
    "/api/deadtime/fad-correction": {"dt": 0.125, "segment_size": 8.0},
}
_BANDS = {"freq_min": 0.1, "freq_max": 1.0, "energy_min": 0.5, "energy_max": 80.0}
ENERGY_RESOLVED = {
    "/api/varenergy/rms-spectrum": {"bin_time": 0.125, "segment_size": 8.0, **_BANDS},
    "/api/varenergy/lag-spectrum": {"bin_time": 0.125, "segment_size": 8.0, **_BANDS},
    "/api/varenergy/excess-variance": {
        "bin_time": 0.125,
        "energy_min": 0.5,
        "energy_max": 80.0,
        "normalization": "none",
    },
    "/api/varenergy/variable-energy-spectrum": {
        "bin_time": 0.125,
        "segment_size": 8.0,
        **_BANDS,
    },
    "/api/varenergy/covariance-spectrum": {"bin_time": 0.125, **_BANDS},
    "/api/varenergy/avg-covariance-spectrum": {
        "bin_time": 0.125,
        "segment_size": 8.0,
        **_BANDS,
    },
    "/api/varenergy/color-evolution": {
        "color1_soft": [0.5, 4.0],
        "color1_hard": [4.0, 10.5],
        "intensity_band": [0.5, 10.5],
        "segment_size": 8.0,
    },
}
# Routes that read an EventList but deliberately take no selection.
EXEMPT = {
    "/api/utilities/gti/inspect": "reports the stored EventList's exposure exactly",
    "/api/utilities/gti/mask/preview": (
        "GTI masking is itself a time selection that derives a new EventList"
    ),
    "/api/utilities/gti/mask/save": (
        "GTI masking is itself a time selection that derives a new EventList"
    ),
    "/api/utilities/io/convert-event-list": (
        "converts or calibrates the stored object; derive a filtered EventList "
        "first to convert a selection"
    ),
    "/api/utilities/misc/energy-ranges": "describes the stored energy coverage",
    "/api/utilities/mission-io/convert-pi": (
        "calibrates the stored PI column; selections apply to its result"
    ),
    "/api/utilities/mission-io/identify": "reads the stored mission metadata",
    "/api/data/derived/split": "partitions an entire observation; filter it first",
    "/api/data/derived/join": "joins whole EventLists; filter each one first",
    "/api/data/derived/sort": "sorts a whole EventList; filter it first",
    "/api/data/derived/deadtime": "applies dead time to a whole EventList",
    "/api/pulsar/fold": (
        "captures one immutable EventList and its selection provenance; derive "
        "a filtered EventList first"
    ),
    "/api/pulsar/phaseogram": (
        "captures one immutable EventList and its selection provenance; derive "
        "a filtered EventList first"
    ),
    "/api/pulsar/search": (
        "captures one immutable EventList and its selection provenance; derive "
        "a filtered EventList first"
    ),
    "/api/pulsar/ephemeris": "reads the observation clock without counting photons",
    "/api/pulsar/correct-times": "transforms the selected dataset and its GTI boundaries together",
    "/api/pulsar/scan": "scans a fixed, identified event list including its selection provenance",
    "/api/pulsar/pulsed-fraction": "partitions the identified event list by its own band edges",
    "/api/simulator/pulse-recovery": "thins an identified source according to its injection model",
}
# Counts a selection for the renderer's live preview; publishes nothing.
PREVIEW = "/api/data/selection-preview"
# Stores the selected photons as a new, derived EventList.
FILTER = "/api/data/derived/filter"
EVENT_LIST_FIELDS = {
    "event_list_name",
    "event_list_1_name",
    "event_list_2_name",
    "event_list_names",
}
ENERGY_CUT = {"energy_range": [2.0, 5.0]}
TIME_CUT = {"time_intervals": [[0.0, 32.0]]}


@pytest.fixture
def selection_app():
    app = create_app(session_secret=TEST_BACKEND_SESSION_SECRET)
    app.state.state_manager = StateManager()
    app.state.performance_monitor = None
    # Disjoint PI partitions of the measured M82 photons, and the full
    # observation for routes that define their own energy bands.
    events = observed_window()
    app.state.state_manager.add_event_data("a", events.apply_mask(events.pi < 64))
    app.state.state_manager.add_event_data("b", events.apply_mask(events.pi >= 64))
    app.state.state_manager.add_event_data("v", events)
    return app


async def _post(app, path, body):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers=TEST_BACKEND_AUTH_HEADERS,
    ) as client:
        return await client.post(path, json=body)


def _body(path, **extra):
    if path in PAIR:
        names = {"event_list_1_name": "a", "event_list_2_name": "b"}
    elif path in ENERGY_RESOLVED:
        names = {"event_list_name": "v"}
    else:
        names = {"event_list_name": "a"}
    params = {**SINGLE, **PAIR, **ENERGY_RESOLVED}[path]
    body = {**names, **params, **extra}
    if path == "/api/lightcurve/from-event-list":
        body["output_name"] = next(_names)
    return body


_IGNORED = {
    "result_id",
    "backend_session_id",
    "dataset_id",
    "selection",
    "selections",
    "inputs",
    "provenance",
    "parameters",
    "original_parameters",
    "name",
    "output_name",
    "warnings",
}


def _numbers(value, key=None):
    """Numeric result leaves, ignoring identity and request echoes."""
    if key in _IGNORED:
        return []
    if isinstance(value, dict):
        return [n for k, v in sorted(value.items()) for n in _numbers(v, k)]
    if isinstance(value, list):
        return [n for item in value for n in _numbers(item)]
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return [value]
    return []


def _selection_records(value):
    """Distinct applied-selection records published anywhere in a payload."""
    unique = {json.dumps(record, sort_keys=True): record for record in _records(value)}
    return list(unique.values())


def _records(value):
    found = []
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "selection" and isinstance(item, dict):
                found.append(item)
            elif key == "selections" and isinstance(item, list):
                found.extend(record for record in item if record)
            else:
                found.extend(_records(item))
    elif isinstance(value, list):
        for item in value:
            found.extend(_records(item))
    return found


def _payload(response):
    assert response.status_code == 200, response.text
    payload = json.loads(response.content)
    assert payload["success"] is True, payload
    return payload


def _request_fields(app):
    """Body fields of every JSON POST route, from the public OpenAPI schema."""
    schema = app.openapi()
    components = schema["components"]["schemas"]
    fields = {}
    for path, operations in schema["paths"].items():
        body = operations.get("post", {}).get("requestBody")
        if body is None:
            continue
        reference = body["content"]["application/json"]["schema"].get("$ref", "")
        model = components.get(reference.rsplit("/", 1)[-1], {})
        fields[path] = set(model.get("properties", {}))
    return fields


def test_every_event_list_route_is_covered_or_exempt(selection_app):
    covered = set(SINGLE) | set(PAIR) | set(ENERGY_RESOLVED) | {PREVIEW, FILTER}
    fields = _request_fields(selection_app)
    readers = {path for path, names in fields.items() if names & EVENT_LIST_FIELDS}
    for path in covered:
        expected = {"selection_1", "selection_2"} if path in PAIR else {"selection"}
        assert expected <= fields[path], path
    assert readers - covered - set(EXEMPT) == set()
    assert set(EXEMPT) <= readers
    for path in EXEMPT:
        if path.startswith(("/api/pulsar/", "/api/simulator/")):
            assert {"expected_dataset_id", "expected_event_list_id"} & fields[path], path
            assert "selection" not in fields[path], path
    assert covered <= readers


@pytest.fixture
def selected_app():
    from tests.test_process_jobs import worker_application

    state = StateManager()
    state.add_event_data("input", observed_window())
    yield from worker_application(state)


async def _derive(app):
    _payload(await _post(app, FILTER, {
        "event_list_name": "input", "selection": ENERGY_CUT, "output_name": "chosen",
    }))
    state = app.state.state_manager
    source = state.get_event_data("input")
    selected = state.get_event_data("chosen")
    chosen = (source.energy >= 2) & (source.energy < 5)
    np.testing.assert_array_equal(selected.time, source.time[chosen])
    assert len(selected.time) == 207
    return selected, state.get_event_identity("chosen")


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["scan", "pulsed-fraction", "ephemeris"])
async def test_fixed_source_routes_bind_selected_photons(selected_app, operation):
    events, identity = await _derive(selected_app)
    state = selected_app.state.state_manager
    request = dict(event_list_name="chosen", expected_event_list_id=identity)
    if operation == "ephemeris":
        # Trial frequency with PEPOCH on the actual selected TDB clock.
        request["spin_ephemeris"] = (
            f"UNITS TDB\nTIMEREF SOLARSYSTEM\nEPHEM JPL-DE430\nPEPOCH {events.mjdref!s}\nF0 2"
        )
    elif operation == "scan":
        request.update(mode="acceleration", reference_time="0", frequency_min=0.5,
                       frequency_max=1.0, frequency_count=3, nharm=1,
                       acceleration_min=-1.0, acceleration_max=1.0, acceleration_count=3,
                       output_name="scan")
    else:
        request.update(axis="energy", edges=[2.0, 4.0, 5.0], frequency=2.0, nbin=8,
                       reference_time="0", output_name="pulsed-fraction")
    path = "/api/pulsar/" + operation
    stale = dict(request, expected_event_list_id=state.get_event_identity("input"))
    assert not (await _post(selected_app, path, stale)).json()["success"]
    assert not state.has_analysis_result(operation)
    data = _payload(await _post(selected_app, path, request))["data"]
    if operation == "ephemeris":
        assert float(data["reference_time"]) == 0 and data["frequency"] == 2
        return
    record = state.get_analysis_result(operation)
    parent = record["provenance"]["input_source"]
    assert parent["dataset_id"] == identity and parent["lineage"]["operation"] == "filter"
    if operation == "scan":
        t = events.time
        for freq, fdot, n, observed in zip(
            data["freq"], data["fdot"], data["photons"], data["statistic"], strict=True
        ):
            assert n == len(t)
            phase = freq * t + 0.5 * fdot * t**2
            expected = 2 * abs(np.exp(2j * np.pi * phase).sum()) ** 2 / n
            np.testing.assert_allclose(observed, expected, rtol=2e-12, atol=2e-12)
    else:
        for lo, hi, profile in zip((2, 4), (4, 5), data["profiles"], strict=True):
            ticks = events.time[(events.energy >= lo) & (events.energy < hi)]
            bins = np.floor((ticks * 2 % 1) * 8).astype(int)
            np.testing.assert_array_equal(profile, np.bincount(bins, minlength=8))


@pytest.mark.asyncio
async def test_correct_selected_photon_clock(selected_app):
    from tests.mission_rxte import geocentric_input

    selected, _ = await _derive(selected_app)
    source, direction = geocentric_input(selected)
    state = selected_app.state.state_manager
    state.add_event_data("earth", source)
    identity = state.get_event_identity("earth")
    result = _payload(await _post(selected_app, "/api/pulsar/correct-times", {
        "event_list_name": "earth", "expected_dataset_id": identity,
        "output_name": "corrected", "method": "geocentric", **direction,
    }))
    assert result["data"]["dataset_id"] != identity
    corrected = state.get_event_data("corrected")
    assert corrected.event_lineage["parents"][0]["dataset_id"] == identity
    for field in ("time", "gti"):
        np.testing.assert_allclose(getattr(corrected, field), getattr(selected, field),
                                   rtol=0, atol=1e-9)
    np.testing.assert_array_equal(corrected.energy, selected.energy)


@pytest.mark.asyncio
async def test_recovery_zero_amplitude_retains_only_the_selected_photons(selected_app):
    from tests.test_process_jobs import _client, _wait

    events, identity = await _derive(selected_app)
    # Zero amplitude keeps every selected arrival in both trial arms.
    result = _payload(await _post(selected_app, "/api/simulator/pulse-recovery", {
        "event_list_name": "chosen", "expected_event_list_id": identity,
        "frequency": 1.0, "step_hz": 0.125, "half_steps": 1, "amplitude": 0.0,
        "peak_phase": 0.0, "trials": 2, "seed": 41, "output_name": "unaltered",
    }))
    async with await _client(selected_app) as client:
        job = await _wait(client, result["data"]["job_id"])
        assert job["status"] == "completed", job
    record = selected_app.state.state_manager.get_analysis_result("unaltered")
    assert record["dataset_id"] == identity
    assert record["retained"] == [len(events.time)] * 2
    for freq, power in zip(record["frequency"], record["observed"], strict=True):
        expected = 2 * abs(np.exp(2j * np.pi * freq * events.time).sum()) ** 2 / len(events.time)
        np.testing.assert_allclose(power, expected, rtol=2e-12, atol=2e-12)
    for arm in ("injected", "control"):
        np.testing.assert_array_equal(record[arm + "_mean"], record["observed"])
        np.testing.assert_array_equal(record[arm + "_sd"], 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["fold", "phaseogram", "search"])
async def test_pulsar_routes_analyze_the_derived_selection(selection_app, operation):
    """The declared immutable-input workflow uses actual filtered photons."""
    state = selection_app.state.state_manager
    parent = state.get_event_data("a")
    parent_times = np.array(parent.time, copy=True)
    parent_energy = np.array(parent.energy, copy=True)
    chosen = (parent_energy >= 2.0) & (parent_energy < 5.0)
    assert 0 < chosen.sum() < len(parent_times)
    _payload(
        await _post(
            selection_app,
            FILTER,
            {
                "event_list_name": "a",
                "selection": ENERGY_CUT,
                "output_name": "pulsar_selected",
            },
        )
    )
    filtered = state.get_event_data("pulsar_selected")
    np.testing.assert_array_equal(filtered.time, parent_times[chosen])
    identity = state.get_event_identity("pulsar_selected")
    request = {
        "event_list_name": "pulsar_selected",
        "expected_event_list_id": identity,
        "output_name": "selected_pulsar_result",
        "reference_time": "0",
        "nbin": 8,
        "background": False,
    }
    if operation == "search":
        request.update(
            frequency_min=0.5,
            frequency_max=1.0,
            frequency_count=3,
            method="z2_n",
            nharm=1,
        )
    else:
        request["frequency"] = 1.0
    if operation == "phaseogram":
        request["nt"] = 4
    view = _payload(await _post(selection_app, f"/api/pulsar/{operation}", request))[
        "data"
    ]
    assert view["source_event_list"]["result_id"] == identity
    full = state.get_analysis_result("selected_pulsar_result")
    np.testing.assert_array_equal(full["input_snapshot"]["time"], parent_times[chosen])
    lineage = full["input_snapshot"]["metadata"]["event_lineage"]
    assert lineage == filtered.event_lineage
    assert lineage["operation"] == "filter"
    assert lineage["parents"][0]["dataset_id"] == state.get_event_identity("a")
    accepted = np.zeros(len(filtered.time), dtype=bool)
    for start, stop in filtered.gti:
        accepted |= (filtered.time >= start) & (filtered.time < stop)
    counts = full["arrays"]["count_profiles" if operation == "search" else "counts"]
    np.testing.assert_array_equal(np.sum(counts, axis=-1), accepted.sum())
    np.testing.assert_array_equal(parent.time, parent_times)
    np.testing.assert_array_equal(parent.energy, parent_energy)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", sorted(SINGLE) + sorted(ENERGY_RESOLVED))
async def test_single_list_routes_apply_the_selection(selection_app, path):
    cut = TIME_CUT if path in ENERGY_RESOLVED else ENERGY_CUT
    plain_body, cut_body = _body(path), _body(path, selection=cut)
    if path == "/api/lightcurve/weighted":
        state = selection_app.state.state_manager
        events = state.get_event_data("a")
        # Dimensionless measured energy weights on the original photon rows.
        events.relative_energy = events.energy / events.energy.max()
        for body in (plain_body, cut_body):
            body.update(expected_dataset_id=state.get_event_identity("a"), output_name=next(_names))
    plain = _payload(await _post(selection_app, path, plain_body))
    selected = _payload(await _post(selection_app, path, cut_body))

    records = _selection_records(selected["data"])
    assert len(records) == 1, records
    assert 0 < records[0]["n_events"] < records[0]["parent_n_events"]
    assert _selection_records(plain["data"]) == []
    assert _numbers(selected["data"]) != _numbers(plain["data"])
    if path == "/api/lightcurve/weighted":
        curve = state.get_lightcurve_data(cut_body["output_name"])
        keep = (events.energy >= 2.0) & (events.energy < 5.0)
        assert keep.sum() == records[0]["n_events"]
        for center, count, error in zip(curve.time, curve.counts, curve.counts_err, strict=True):
            weights = events.relative_energy[
                keep & (events.time >= center - 0.25) & (events.time < center + 0.25)
            ]
            assert count == pytest.approx(sum(weights), rel=2e-14)
            assert error**2 == pytest.approx(sum(weights**2), rel=2e-14)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", sorted(PAIR))
@pytest.mark.parametrize("side", ["selection_1", "selection_2"])
async def test_pair_routes_apply_each_selection(selection_app, path, side):
    params = _body(path)
    cut = TIME_CUT
    if path == "/api/deadtime/fad-correction":
        # Two energy bands from one PCU cannot serve as separate counters.
        first, second = detector_pair()
        state = selection_app.state.state_manager
        state.add_event_data("laxpc_1", first)
        state.add_event_data("laxpc_2", second)
        dt = float(20 * first.dt)
        params.update(event_list_1_name="laxpc_1", event_list_2_name="laxpc_2",
                      dt=dt, segment_size=24 * dt, smoothing_length=3)
        cut = {"time_intervals": [[float(first.gti[0, 0]), float(first.time[len(first.time) // 2])]]}
    plain = _payload(await _post(selection_app, path, params))
    selected = _payload(
        await _post(selection_app, path, {**params, side: cut})
    )
    records = _selection_records(selected["data"])
    assert len(records) == 1, records
    assert records[0]["time_intervals"] == cut["time_intervals"]
    source = selection_app.state.state_manager.get_event_data(
        params["event_list_1_name" if side == "selection_1" else "event_list_2_name"]
    )
    start, stop = cut["time_intervals"][0]
    assert records[0]["n_events"] == np.count_nonzero((source.time >= start) & (source.time < stop))
    assert _numbers(selected["data"]) != _numbers(plain["data"])


@pytest.mark.asyncio
@pytest.mark.parametrize("path", sorted(ENERGY_RESOLVED))
@pytest.mark.parametrize("cut", [ENERGY_CUT, {"pi_range": [0, 10]}])
async def test_energy_resolved_routes_reject_spectral_selection(
    selection_app, path, cut
):
    response = await _post(selection_app, path, _body(path, selection=cut))
    assert response.status_code == 422
    assert "energy settings" in response.text


@pytest.mark.asyncio
async def test_energy_cut_without_energy_column_is_a_422(selection_app):
    events = observed_window()
    events.energy = None
    selection_app.state.state_manager.add_event_data("pi_only", events)
    body = {"event_list_name": "pi_only", "dt": 0.125, "selection": ENERGY_CUT}
    response = await _post(selection_app, "/api/spectrum/power-spectrum", body)
    assert response.status_code == 422
    assert "PI range" in response.json()["detail"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "selection,message",
    [
        ({"energy_range": [130.0, 140.0]}, "leaves no events"),
        ({"time_intervals": [[100.0, 200.0]]}, "does not overlap"),
    ],
)
async def test_empty_selections_are_a_422(selection_app, selection, message):
    body = {"event_list_name": "a", "dt": 0.125, "selection": selection}
    response = await _post(selection_app, "/api/spectrum/power-spectrum", body)
    assert response.status_code == 422
    assert message in response.json()["detail"]


@pytest.mark.asyncio
async def test_inverted_ranges_are_a_422(selection_app):
    body = {"event_list_name": "a", "dt": 0.125, "selection": {"energy_range": [5, 2]}}
    response = await _post(selection_app, "/api/spectrum/power-spectrum", body)
    assert response.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path", sorted(path for path in PAIR if path != "/api/deadtime/fad-correction")
)
@pytest.mark.parametrize(
    "reference,overlaps",
    [([4.0, 10.0], True), ([5.0, 10.0], False)],
)
async def test_two_bands_of_one_list_warn_only_when_they_overlap(
    selection_app, path, reference, overlaps
):
    body = _body(
        path,
        event_list_2_name="a",
        selection_1={"energy_range": [0.5, 5.0]},
        selection_2={"energy_range": reference},
    )
    payload = _payload(await _post(selection_app, path, body))
    warnings = " ".join(payload["data"].get("warnings", []))
    assert ("share photons" in warnings) is overlaps
    assert len(_selection_records(payload["data"])) == 2


@pytest.mark.asyncio
async def test_fad_rejects_two_selections_of_one_detector(selection_app):
    body = _body(
        "/api/deadtime/fad-correction",
        event_list_2_name="a",
        selection_1={"energy_range": [0.5, 5.0]},
        selection_2={"energy_range": [5.0, 10.0]},
    )
    payload = json.loads(
        (await _post(selection_app, "/api/deadtime/fad-correction", body)).content
    )
    assert payload["success"] is False
    assert "independent detectors" in payload["message"]
    assert "dead time" in payload["message"]


@pytest.mark.asyncio
async def test_band_light_curves_sum_to_the_union_light_curve(selection_app):
    def curve(energy_range):
        return _post(
            selection_app,
            "/api/lightcurve/from-event-list",
            {
                "event_list_name": "a",
                "dt": 1.0,
                "output_name": next(_names),
                "max_points": 0,
                "selection": {"energy_range": energy_range},
            },
        )

    soft = _payload(await curve([0.5, 4.0]))["data"]
    hard = _payload(await curve([4.0, 10.5]))["data"]
    union = _payload(await curve([0.5, 10.5]))["data"]
    np.testing.assert_array_equal(
        np.add(soft["counts"], hard["counts"]), union["counts"]
    )
    assert soft["inputs"][0]["selection"]["energy_range_kev"] == [0.5, 4.0]


@pytest.mark.asyncio
@pytest.mark.parametrize("with_pi", [True, False])
async def test_selection_preview_counts_without_publishing(selection_app, with_pi):
    state = selection_app.state.state_manager
    stored = state.get_event_data("a")
    if not with_pi:
        stored.pi = None
    response = await _post(
        selection_app,
        "/api/data/selection-preview",
        {"event_list_name": "a", "selection": {"energy_range": [2.0, 5.0]}},
    )
    payload = _payload(response)["data"]
    energy = np.asarray(stored.energy)
    expected = int(np.count_nonzero((energy >= 2.0) & (energy < 5.0)))
    assert payload["n_events"] == expected
    assert payload["parent_n_events"] == len(stored.time) == 1084
    assert 2.0 <= payload["energy_coverage"][0] <= payload["energy_coverage"][1] < 5.0
    if with_pi:
        pi = stored.pi[(energy >= 2.0) & (energy < 5.0)]
        assert payload["pi_coverage"] == [pi.min(), pi.max()]
    else:
        assert payload["pi_coverage"] is None
    assert payload["exposure"] == pytest.approx(64.0)
    assert {name for name, _ in state.get_event_data()} == {"a", "b", "v"}


@pytest.mark.asyncio
async def test_selection_preview_reports_selection_errors(selection_app):
    response = await _post(
        selection_app,
        "/api/data/selection-preview",
        {"event_list_name": "a", "selection": {"energy_range": [130.0, 140.0]}},
    )
    assert response.status_code == 422
    assert "leaves no events" in response.json()["detail"]
