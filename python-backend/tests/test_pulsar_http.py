"""Independent authenticated Pulsar admission, authority and worker regressions.

These tests use genuine EventLists, scientific calculations, secured routes,
state publication and spawned workers. They deliberately mutate or replace
caller-owned inputs at the boundary; no production calculation is substituted.
"""

import asyncio
from copy import deepcopy
import json
import time
from uuid import uuid4

import httpx
import numpy as np
import pytest
from stingray import Powerspectrum
from stingray.pulse.pulsar import ef_profile_stat, fold_events

from services.data_service import DataService
from services.job_manager import JobManager
from tests.mission_rxte import local_epoch_events
from tests.mission_session import grant as make_grant, grant_session as grant_session, run_async
from tests.test_modeling_workflow import _assert_exact, _new_app
from tests.test_spectrum_identity_routes import client_for


OPERATIONS = ("fold", "phaseogram", "search")
KINDS = {
    "fold": "pulsar_fold",
    "phaseogram": "pulsar_phaseogram",
    "search": "pulsar_search",
}


def _events(start=0):
    """Two gapped selections from the same clock-preserving RXTE reduction."""
    events = local_epoch_events()
    gtis = np.array([[0, 8], [12, 32]], dtype=np.longdouble) + start
    assert events.gti[0, 0] <= gtis[0, 0] < gtis[-1, 1] <= events.gti[0, 1]
    indices = np.searchsorted(events.time, gtis)
    rows = np.concatenate([np.arange(a, b) for a, b in indices])
    selected = events.apply_mask(rows, inplace=False)
    selected.gti = gtis
    np.testing.assert_array_equal(selected.time, events.time[rows])
    return selected


def _pulsar_app():
    app = _new_app()
    app.state.state_manager.add_event_data("photons", _events())
    return app


@pytest.fixture
def pulsar_app():
    return _pulsar_app()


def _request(app, operation, **changes):
    common = {
        "event_list_name": "photons",
        "expected_event_list_id": app.state.state_manager.get_event_identity("photons"),
        "output_name": f"http_{operation}",
        "reference_time": "0",
        "nbin": 16,
        "background": False,
    }
    if operation == "search":
        common.update(
            frequency_min=1.9,
            frequency_max=2.1,
            frequency_count=17,
            method="epoch_folding",
            nharm=2,
        )
    else:
        common["frequency"] = 2.0
        if operation == "phaseogram":
            common["nt"] = 8
    return {**common, **changes}


async def _post(client, operation, body):
    response = await client.post(f"/api/pulsar/{operation}", json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    json.dumps(result, allow_nan=False)
    return result


async def _success(client, operation, body):
    result = await _post(client, operation, body)
    assert result["success"], result
    return result["data"]


@pytest.mark.asyncio
async def test_all_pulsar_routes_require_the_private_session_credential(pulsar_app):
    state = pulsar_app.state.state_manager
    before = state.workspace_status()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=pulsar_app), base_url="http://test"
    ) as client:
        for endpoint in (
            "/configuration",
            "/results",
            "/results?kind=pulsar_fold",
            "/results/example?expected_result_id=example-id",
        ):
            assert (await client.get(f"/api/pulsar{endpoint}")).status_code == 401
        for operation in OPERATIONS:
            assert (
                await client.post(
                    f"/api/pulsar/{operation}", json=_request(pulsar_app, operation)
                )
            ).status_code == 401
    assert state.workspace_status() == before
    assert state.list_analysis_result_names() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize(
    "changes",
    [
        {"event_list_name": ""},
        {"expected_event_list_id": ""},
        {"output_name": ""},
        {"output_name": "../pulsar"},
        {"output_name": "x" * 65},
        {"reference_time": True},
        {"reference_time": 0.0},
        {"reference_time": "not-a-time"},
        {"reference_time": "NaN"},
        {"reference_time": "Infinity"},
        {"reference_time": "1e9999"},
        {"reference_time": "1e-9999"},
        {"nbin": True},
        {"nbin": 3},
        {"nbin": 257},
        {"nbin": 16.0},
        {"background": "false"},
        {"unrequested": 1},
    ],
)
async def test_malformed_common_controls_refuse_before_admission(
    pulsar_app, operation, changes
):
    state = pulsar_app.state.state_manager
    before = state.workspace_status()
    source = deepcopy(state.get_event_data("photons"))
    async with client_for(pulsar_app) as client:
        response = await client.post(
            f"/api/pulsar/{operation}", json=_request(pulsar_app, operation, **changes)
        )
        assert response.status_code == 422, response.text
    assert state.workspace_status() == before
    np.testing.assert_array_equal(state.get_event_data("photons").time, source.time)
    np.testing.assert_array_equal(state.get_event_data("photons").gti, source.gti)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ("fold", "phaseogram"))
@pytest.mark.parametrize("value", [True, "2.0", 0.0, -1.0])
async def test_invalid_fold_frequency_is_rejected_by_the_http_model(
    pulsar_app, operation, value
):
    state = pulsar_app.state.state_manager
    before = state.workspace_status()
    async with client_for(pulsar_app) as client:
        response = await client.post(
            f"/api/pulsar/{operation}",
            json=_request(pulsar_app, operation, frequency=value),
        )
        assert response.status_code == 422, response.text
    assert state.workspace_status() == before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"frequency_min": 0},
        {"frequency_max": -1.0},
        {"frequency_min": "1.9"},
        {"frequency_max": True},
        {"frequency_count": 1},
        {"frequency_count": 8193},
        {"frequency_count": True},
        {"frequency_count": 17.0},
        {"nharm": 0},
        {"nharm": 17},
        {"nharm": True},
        {"method": "not-a-search"},
    ],
)
async def test_malformed_search_controls_cannot_admit_a_worker(pulsar_app, changes):
    state = pulsar_app.state.state_manager
    before = state.workspace_status()
    async with client_for(pulsar_app) as client:
        response = await client.post(
            "/api/pulsar/search", json=_request(pulsar_app, "search", **changes)
        )
        assert response.status_code == 422, response.text
    assert state.workspace_status() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [0, 513, True, 8.0])
async def test_malformed_phaseogram_geometry_refuses_before_admission(pulsar_app, value):
    state = pulsar_app.state.state_manager
    before = state.workspace_status()
    async with client_for(pulsar_app) as client:
        response = await client.post(
            "/api/pulsar/phaseogram", json=_request(pulsar_app, "phaseogram", nt=value)
        )
        assert response.status_code == 422, response.text
    assert state.workspace_status() == before


@pytest.mark.asyncio
async def test_configuration_empty_catalog_and_identity_lookups_are_read_only(pulsar_app):
    state = pulsar_app.state.state_manager
    before = state.workspace_status()
    async with client_for(pulsar_app) as client:
        configuration = await client.get("/api/pulsar/configuration")
        assert configuration.status_code == 200 and configuration.json()["success"]
        for kind in (None, *KINDS.values()):
            response = await client.get(
                "/api/pulsar/results", params={} if kind is None else {"kind": kind}
            )
            assert response.status_code == 200 and response.json()["success"]
            assert response.json()["data"] == []
        missing_id = await client.get("/api/pulsar/results/unknown")
        assert missing_id.status_code == 422
        absent = await client.get(
            "/api/pulsar/results/unknown", params={"expected_result_id": str(uuid4())}
        )
        assert absent.status_code == 200 and not absent.json()["success"]
    assert state.workspace_status() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", OPERATIONS)
async def test_exact_source_and_result_handles_are_required(pulsar_app, operation):
    state = pulsar_app.state.state_manager
    async with client_for(pulsar_app) as client:
        before = state.workspace_status()
        stale = await _post(
            client,
            operation,
            _request(pulsar_app, operation, expected_event_list_id=str(uuid4())),
        )
        assert not stale["success"] and stale.get("warnings", []) == []
        missing = await _post(
            client,
            operation,
            _request(pulsar_app, operation, event_list_name="missing"),
        )
        assert not missing["success"]
        assert state.workspace_status() == before
        created = await _success(client, operation, _request(pulsar_app, operation))
        assert created["source_event_list"]["result_id"] == state.get_event_identity("photons")
        before = state.workspace_status()
        good = await client.get(
            f"/api/pulsar/results/{created['name']}",
            params={"expected_result_id": created["result_id"]},
        )
        assert good.status_code == 200 and good.json()["success"], good.text
        assert good.json()["data"] == created
        stale = await client.get(
            f"/api/pulsar/results/{created['name']}",
            params={"expected_result_id": str(uuid4())},
        )
        assert stale.status_code == 200 and not stale.json()["success"]
        catalog = (await client.get("/api/pulsar/results")).json()
        assert catalog["success"]
        assert [entry["result_id"] for entry in catalog["data"]] == [created["result_id"]]
        assert state.workspace_status() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("store", ("event", "lightcurve", "spectrum", "analysis"))
async def test_output_names_cannot_replace_any_native_scientific_product(
    pulsar_app, operation, store
):
    state = pulsar_app.state.state_manager
    if store == "event":
        state.add_event_data("protected", _events())
    elif store in ("lightcurve", "spectrum"):
        events = state.get_event_data("photons")
        if store == "lightcurve":
            curve = events.to_lc(0.5, tstart=0, tseg=1)
            assert len(curve.time) == 2
            state.add_lightcurve_data("protected", curve)
        else:
            curve = events.to_lc(0.5, tstart=0, tseg=8)
            assert len(curve.time) == 16
            state.add_spectrum_data("protected", Powerspectrum(curve))
    else:
        async with client_for(pulsar_app) as client:
            await _success(client, "fold", _request(pulsar_app, "fold", output_name="protected"))
    before = state.workspace_status()
    async with client_for(pulsar_app) as client:
        refused = await _post(
            client, operation, _request(pulsar_app, operation, output_name="protected")
        )
        assert not refused["success"], refused
    assert state.workspace_status() == before
    assert not state.has_analysis_result(f"http_{operation}")


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", OPERATIONS)
async def test_later_failure_and_name_reuse_leave_completed_product_unchanged(
    pulsar_app, operation
):
    state = pulsar_app.state.state_manager
    async with client_for(pulsar_app) as client:
        created = await _success(client, operation, _request(pulsar_app, operation))
        full = deepcopy(state.get_analysis_result(created["name"]))
        before = state.workspace_status()
        refused = await _post(client, operation, _request(pulsar_app, operation))
        assert not refused["success"]
        stale = await _post(
            client,
            operation,
            _request(
                pulsar_app,
                operation,
                output_name="failed_later",
                expected_event_list_id=str(uuid4()),
            ),
        )
        assert not stale["success"]
    assert state.workspace_status() == before
    _assert_exact(state.get_analysis_result(created["name"]), full)
    assert not state.has_analysis_result("failed_later")


@pytest.mark.parametrize("operation", OPERATIONS)
def test_restarted_backend_rejects_source_and_result_handles_from_old_session(
    grant_session, operation, tmp_path
):
    grant_session.submit(run_async, _restart_check, operation, tmp_path).result()


async def _restart_check(operation, tmp_path):
    pulsar_app = _pulsar_app()
    replacement = _new_app()
    replacement.state.state_manager.add_event_data("photons", _events())
    async with client_for(pulsar_app) as old_client, client_for(replacement) as new_client:
        old_request = _request(pulsar_app, operation)
        old = await _success(old_client, operation, old_request)
        before = replacement.state.state_manager.workspace_status()
        stale_source = await _post(new_client, operation, old_request)
        assert not stale_source["success"]
        assert replacement.state.state_manager.workspace_status() == before
        current = await _success(new_client, operation, _request(replacement, operation))
        assert old["backend_session_id"] != current["backend_session_id"]
        assert old["result_id"] != current["result_id"]
        before = replacement.state.state_manager.workspace_status()
        stale_result = await new_client.get(
            f"/api/pulsar/results/{current['name']}",
            params={"expected_result_id": old["result_id"]},
        )
        assert stale_result.status_code == 200 and not stale_result.json()["success"]
        destination = tmp_path / "stale-result.json"
        exported = await new_client.post(
            "/api/utilities/io/export",
            json={
                "object_type": "analysis_result",
                "object_name": current["name"],
                "expected_result_id": old["result_id"],
                "format": "json",
                "destination_path": str(destination),
                "destination_grant": make_grant(destination, "write"),
            },
        )
        assert exported.status_code == 200 and not exported.json()["success"], exported.text
        assert not destination.exists()
    assert replacement.state.state_manager.workspace_status() == before


def _mutate_source(state, field):
    source = state.get_event_data("photons")
    identity = state.get_event_identity("photons")
    if field == "time":
        source.time[0] += np.longdouble("0.0001")
    elif field == "gti":
        source.gti[0, 0] += np.longdouble("0.001")
    elif field == "mjdref":
        source.mjdref += np.longdouble("0.125")
    elif field == "dt":
        source.dt = 0.001
    else:
        setattr(source, field, "changed")
    assert state.get_event_identity("photons") == identity


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("field", ("time", "gti", "mjdref", "timesys", "timeref", "ephem", "dt"))
def test_matching_parent_mutation_invalidates_get_copy_and_export(
    grant_session, operation, field, tmp_path
):
    grant_session.submit(run_async, _mutation_check, operation, field, tmp_path).result()


async def _mutation_check(operation, field, tmp_path):
    pulsar_app = _pulsar_app()
    state = pulsar_app.state.state_manager
    async with client_for(pulsar_app) as client:
        created = await _success(client, operation, _request(pulsar_app, operation))
        full = deepcopy(state.get_analysis_result(created["name"]))
        _mutate_source(state, field)
        before = state.workspace_status()
        with pytest.raises(ValueError):
            state.copy_analysis_result(created["name"], expected_result_id=created["result_id"])
        response = await client.get(
            f"/api/pulsar/results/{created['name']}",
            params={"expected_result_id": created["result_id"]},
        )
        assert response.status_code == 200 and not response.json()["success"], response.text
        destination = tmp_path / "refused.json"
        exported = await client.post(
            "/api/utilities/io/export",
            json={
                "object_type": "analysis_result",
                "object_name": created["name"],
                "expected_result_id": created["result_id"],
                "format": "json",
                "destination_path": str(destination),
                "destination_grant": make_grant(destination, "write"),
            },
        )
        assert exported.status_code == 200 and not exported.json()["success"], exported.text
        assert list(tmp_path.iterdir()) == []
    assert state.workspace_status() == before
    _assert_exact(state.get_analysis_result(created["name"]), full)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("replacement", (False, True))
async def test_historical_product_remains_readable_after_source_removal_or_replacement(
    pulsar_app, operation, replacement
):
    state = pulsar_app.state.state_manager
    async with client_for(pulsar_app) as client:
        created = await _success(client, operation, _request(pulsar_app, operation))
        full = deepcopy(state.get_analysis_result(created["name"]))
        old_identity = state.get_event_identity("photons")
        assert state.remove_event_data("photons")
        if replacement:
            state.add_event_data("photons", _events(start=40))
            assert state.get_event_identity("photons") != old_identity
        before = state.workspace_status()
        copied = state.copy_analysis_result(created["name"], expected_result_id=created["result_id"])
        _assert_exact(copied, full)
        fetched = await client.get(
            f"/api/pulsar/results/{created['name']}",
            params={"expected_result_id": created["result_id"]},
        )
        assert fetched.status_code == 200 and fetched.json()["success"], fetched.text
        assert fetched.json()["data"] == created
    assert state.workspace_status() == before


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize(
    "change", ("time", "gti", "mjdref", "timesys", "replacement", "session", "name_collision")
)
def test_finished_calculation_cannot_publish_across_changed_authority(
    pulsar_app, operation, change
):
    from services.pulsar_service import PulsarService, compute_pulsar

    state = pulsar_app.state.state_manager
    service = PulsarService(state)
    payload = service._prepare(_request(pulsar_app, operation), KINDS[operation])
    detached = deepcopy(payload["source_snapshot"])
    outcome = compute_pulsar(payload)
    assert outcome["success"], outcome
    if change == "replacement":
        assert state.remove_event_data("photons")
        state.add_event_data("photons", _events(start=40))
    elif change == "session":
        state.session_id = str(uuid4())
    elif change == "name_collision":
        state.add_event_data(f"http_{operation}", _events())
    else:
        _mutate_source(state, change)
    before = state.workspace_status()
    with pytest.raises(ValueError):
        service._publish(payload, outcome)
    assert state.workspace_status() == before
    assert not state.has_analysis_result(f"http_{operation}")
    _assert_exact(payload["source_snapshot"], detached)


async def _wait_job(client, job_id, timeout=90.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = await client.get(f"/api/jobs/{job_id}")
        assert response.status_code == 200 and response.json()["success"], response.text
        job = response.json()["data"]
        if job["status"] in {"completed", "failed", "cancelled"}:
            return job
        await asyncio.sleep(0.05)
    raise AssertionError("Pulsar worker did not reach a terminal status")


@pytest.fixture
def worker_app(pulsar_app):
    state = pulsar_app.state.state_manager
    manager = JobManager(state, DataService(state), max_workers=1)
    pulsar_app.state.job_manager = manager
    yield pulsar_app
    manager.shutdown()
    manager._executor.shutdown(wait=True, cancel_futures=True)
    assert not manager.get_active_jobs()


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("invalid", ("missing_gti", "nonfinite_time", "masked_time", "event_budget"))
async def test_invalid_source_and_resource_budget_refuse_before_worker_submission(
    worker_app, operation, invalid
):
    state = worker_app.state.state_manager
    source = state.get_event_data("photons")
    if invalid == "missing_gti":
        source._gti = None
    elif invalid == "nonfinite_time":
        source._time = source.time.copy()
        source._time[1] = np.inf
    elif invalid == "masked_time":
        source._time = np.ma.array(source.time, copy=True)
        source._time[1] = np.ma.masked
    else:
        # Corrupt the index by referencing the first measured row 1,000,001
        # times. This allocation guard must run before any scientific work.
        source._time = np.broadcast_to(source.time[:1], (1_000_001,))
    before = state.workspace_status()
    async with client_for(worker_app) as client:
        result = await _post(
            client, operation, _request(worker_app, operation, background=True)
        )
        assert not result["success"], result
    assert state.workspace_status() == before
    assert state.list_analysis_result_names() == []
    assert worker_app.state.job_manager.list_jobs() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", OPERATIONS)
async def test_unresolvable_frequency_refuses_before_worker_submission(worker_app, operation):
    state = worker_app.state.state_manager
    changes = (
        {"frequency_min": 1e300, "frequency_max": 2e300}
        if operation == "search"
        else {"frequency": 1e300}
    )
    before = state.workspace_status()
    async with client_for(worker_app) as client:
        result = await _post(
            client, operation, _request(worker_app, operation, background=True, **changes)
        )
        assert not result["success"], result
    assert state.workspace_status() == before
    assert worker_app.state.job_manager.list_jobs() == []


def _check_photons(operation, arrays):
    # Rebuild the selection independently of the indexed HTTP input.
    raw = local_epoch_events().time
    times = raw[((raw >= 0) & (raw < 8)) | ((raw >= 12) & (raw < 32))]
    frequencies = np.linspace(1.9, 2.1, 17) if operation == "search" else [2.0]
    if operation == "search":
        np.testing.assert_array_equal(arrays["frequencies"], frequencies)
    for i, frequency in enumerate(frequencies):
        phases = times * frequency % 1
        counts = np.histogram(phases, bins=np.arange(17) / 16)[0]
        centers, direct, errors = fold_events(
            times, frequency, nbin=16, ref_time=0, gti=np.array([[0, 8], [12, 32]]),
            expocorr=False,
        )
        np.testing.assert_array_equal(direct, counts)
        if operation == "search":
            np.testing.assert_array_equal(arrays["count_profiles"][i], counts)
            statistic = np.sum((counts - len(times) / 16) ** 2) / (len(times) / 16)
            np.testing.assert_allclose(arrays["statistics"][i], statistic, rtol=1e-14)
            assert arrays["statistics"][i] == ef_profile_stat(direct)
        else:
            np.testing.assert_array_equal(arrays["phase_centers"], centers)
            np.testing.assert_array_equal(arrays["counts"], direct)
            np.testing.assert_array_equal(arrays["exposure"], 28 / 16)
            np.testing.assert_array_equal(arrays["rate_error"], errors / (28 / 16))
        if operation == "phaseogram":
            edges = np.arange(9) * 4
            matrix = np.histogram2d(times, phases, bins=[edges, np.arange(17) / 16])[0]
            np.testing.assert_array_equal(arrays["time_edges"], edges)
            np.testing.assert_array_equal(arrays["counts_matrix"], matrix)
            np.testing.assert_array_equal(arrays["exposure_matrix"][2], 0)
            np.testing.assert_array_equal(np.delete(arrays["exposure_matrix"], 2, axis=0), 4 / 16)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", OPERATIONS)
async def test_real_spawned_worker_matches_direct_scientific_product(worker_app, operation):
    state = worker_app.state.state_manager
    async with client_for(worker_app) as client:
        direct = await _success(client, operation, _request(worker_app, operation))
        submitted = await _success(
            client,
            operation,
            _request(worker_app, operation, output_name="worker_result", background=True),
        )
        job = await _wait_job(client, submitted["job_id"])
        assert job["status"] == "completed", job
        assert job["type"] == "analysis"
        response = await client.get(f"/api/jobs/{job['id']}/result")
        assert response.status_code == 200 and response.json()["success"], response.text
        result = response.json()["data"]
        direct_full = deepcopy(state.get_analysis_result(direct["name"]))
        worker_full = deepcopy(state.get_analysis_result(result["name"]))
        for metadata_key in ("name", "result_id", "created_at"):
            direct_full.pop(metadata_key, None)
            worker_full.pop(metadata_key, None)
        direct_full["settings"]["requested"].pop("output_name")
        worker_full["settings"]["requested"].pop("output_name")
        # Scientific arrays, settings, provenance, diagnostics and warnings
        # must not depend on whether the same calculation used a worker.
        _assert_exact(worker_full, direct_full)
        _check_photons(operation, worker_full["arrays"])
        assert result["result_id"] != direct["result_id"]


@pytest.mark.asyncio
async def test_cancelled_search_preserves_completed_result_and_publishes_nothing(worker_app):
    state = worker_app.state.state_manager
    async with client_for(worker_app) as client:
        completed = await _success(client, "fold", _request(worker_app, "fold"))
        full = deepcopy(state.get_analysis_result(completed["name"]))
        before = state.workspace_status()
        submitted = await _success(
            client,
            "search",
            _request(worker_app, "search", output_name="cancelled_search", background=True),
        )
        cancelled = await client.post(f"/api/jobs/{submitted['job_id']}/cancel")
        assert cancelled.status_code == 200 and cancelled.json()["success"], cancelled.text
        job = await _wait_job(client, submitted["job_id"])
        assert job["status"] == "cancelled", job
        output = (await client.get(f"/api/jobs/{submitted['job_id']}/result")).json()
        assert not output["success"]
    assert state.workspace_status() == before
    assert not state.has_analysis_result("cancelled_search")
    _assert_exact(state.get_analysis_result(completed["name"]), full)


@pytest.mark.asyncio
async def test_worker_source_replacement_is_a_failed_job_without_partial_publication(worker_app):
    state = worker_app.state.state_manager
    async with client_for(worker_app) as client:
        completed = await _success(client, "fold", _request(worker_app, "fold"))
        full = deepcopy(state.get_analysis_result(completed["name"]))
        submitted = await _success(
            client,
            "search",
            _request(worker_app, "search", output_name="stale_worker", background=True),
        )
        state.remove_event_data("photons")
        state.add_event_data("photons", _events(start=40))
        before = state.workspace_status()
        job = await _wait_job(client, submitted["job_id"])
        assert job["status"] == "failed", job
        result = (await client.get(f"/api/jobs/{submitted['job_id']}/result")).json()
        assert not result["success"]
    assert state.workspace_status() == before
    assert not state.has_analysis_result("stale_worker")
    _assert_exact(state.get_analysis_result(completed["name"]), full)
