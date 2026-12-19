"""Detached assessment admission, atomic publication and actual worker lifetime."""

import asyncio
from copy import deepcopy
import time
from uuid import uuid4

import httpx
import numpy as np
import psutil
import pytest

from main import create_app
from services.assessment_service import AssessmentService, compute_psd_assessment
from services.data_service import DataService
from services.job_manager import JobManager
from services.modeling_service import ModelingService
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.backend_auth import TEST_BACKEND_AUTH_HEADERS, TEST_BACKEND_SESSION_SECRET
from tests.mission_rxte import load_observation, reference_events
from tests.test_assessment_auth_identity import create_canonical_inputs
from tests.test_modeling_workflow import _assert_exact


@pytest.fixture(scope="module")
def canonical():
    inputs = create_canonical_inputs()
    inputs["session_id"] = str(uuid4())
    return inputs


def _state(canonical):
    state = StateManager()
    state.session_id = canonical["session_id"]
    state.add_spectrum_data("spectrum", deepcopy(canonical["source"]))
    for name, record in canonical["records"].items():
        state.add_analysis_result(name, deepcopy(record))
    return state


@pytest.fixture
def state(canonical):
    return _state(canonical)


def _body(state, **changes):
    return {
        "null_fit_name": "null_fit",
        "expected_null_fit_id": state.get_analysis_result("null_fit")["result_id"],
        "alternative_fit_name": "alternative_fit",
        "expected_alternative_fit_id": state.get_analysis_result("alternative_fit")[
            "result_id"
        ],
        "posterior_name": "null_posterior",
        "expected_posterior_id": state.get_analysis_result("null_posterior")[
            "result_id"
        ],
        "output_name": "assessment",
        "simulations": 32,
        "seed": 200,
        "max_iterations": 500,
        "starts": 3,
        "background": False,
        **changes,
    }


@pytest.fixture(scope="module")
def computed(canonical):
    state = _state(canonical)
    payload = AssessmentService(state)._prepare(_body(state))
    outcome = compute_psd_assessment(payload)
    assert outcome["success"], outcome
    return payload, outcome


def test_capture_detaches_every_parent_chain_and_request(state):
    request = _body(state)
    captured = AssessmentService(state)._prepare(request)
    assert captured["session_id"] == state.session_id
    assert "background" not in captured["request"]
    for field in ("null_fit", "alternative_fit", "null_posterior"):
        _assert_exact(captured[field], state.get_analysis_result(field))
        captured[field]["power"][0] = captured[field]["power"][1]
        assert not np.array_equal(
            captured[field]["power"], state.get_analysis_result(field)["power"]
        )
    original_chain = state.get_analysis_result("null_posterior")["chain"].copy()
    captured["null_posterior"]["chain"][0, 0, 0] = original_chain[-1, -1, 0]
    assert captured["null_posterior"]["chain"][0, 0, 0] != original_chain[0, 0, 0]
    np.testing.assert_array_equal(
        state.get_analysis_result("null_posterior")["chain"], original_chain
    )
    request["simulations"] = 2048
    assert captured["request"]["simulations"] == 32


def test_preallocation_work_budget_uses_exact_integer_policy():
    from services.psd_assessment_math import validate_assessment_budget

    validate_assessment_budget(256, 321, 500, 3)
    with pytest.raises(ValueError, match="work|limit|budget"):
        validate_assessment_budget(2048, 8192, 3000, 5)
    # No input arrays or optimizer work are allocated in this budget probe.
    validate_assessment_budget(32, 8192, 20, 1)
    with pytest.raises(ValueError, match="8192"):
        validate_assessment_budget(32, 8193, 20, 1)


def test_inherited_metadata_is_refused_before_parent_copy_or_computation(state):
    # Record actual empty-bin times as text in chunks. Copying these
    # qualifications into both snapshots exceeds the export metadata limit.
    curve = reference_events().to_lc(dt=1/1024)
    empty = curve.time[curve.counts == 0]
    messages = [
        "Zero-count M82 bin centers in TDB seconds: " + ", ".join(map(str, chunk))
        for chunk in np.array_split(empty, 512)
    ]
    for name in ("null_fit", "alternative_fit"):
        state.get_analysis_result(name)["warnings"].extend(messages)
    before = state.workspace_status()
    original_chain = state.get_analysis_result("null_posterior")["chain"].copy()
    with pytest.raises(ValueError, match="metadata.*32 MiB"):
        AssessmentService(state)._prepare(_body(state))
    assert state.workspace_status() == before
    assert state.get_analysis_result("assessment") is None
    np.testing.assert_array_equal(
        state.get_analysis_result("null_posterior")["chain"], original_chain
    )


def test_catalog_marks_a_real_oversized_fit_ineligible_without_changing_its_bins(
    canonical,
):
    state = StateManager()
    load_observation(state, "dense_events")
    created = SpectrumService(state).create_averaged_power_spectrum(
        "dense_events", dt=1/1024, segment_size=32, output_name="dense_psd"
    )
    assert created["success"], created
    source = state.get_spectrum_data("dense_psd")
    original_power = source.power.copy()
    request = deepcopy(canonical["records"]["null_fit"]["settings"]["requested"])
    request.update(
        name="dense_psd",
        expected_result_id=source.result_identity["result_id"],
        output_name="dense_fit",
        min_freq=0.001,
        max_freq=400.,
        background=False,
    )
    fitted = ModelingService(state).fit(request)
    assert fitted["success"], fitted
    original_freq = state.get_analysis_result("dense_fit")["freq"].copy()
    assert len(original_freq) > 8192
    response = AssessmentService(state).list_inputs()
    assert response["success"], response
    entry = response["data"]["fits"][0]
    assert not entry["eligible"] and "8192" in entry["reason"]
    assert entry["n_bins"] == len(original_freq)
    np.testing.assert_array_equal(source.power, original_power)
    np.testing.assert_array_equal(
        state.get_analysis_result("dense_fit")["freq"], original_freq
    )


def test_free_centroid_requires_two_starts_before_worker_admission(state):
    with pytest.raises(ValueError, match="two starting"):
        AssessmentService(state)._prepare(_body(state, starts=1))


@pytest.mark.parametrize(
    "change",
    ["null_fit", "alternative_fit", "null_posterior", "spectrum", "session"],
)
def test_publication_rechecks_every_parent_source_and_session(state, computed, change):
    payload, outcome = deepcopy(computed)
    if change == "session":
        state.session_id = str(uuid4())
    elif change == "spectrum":
        state.remove_spectrum_data("spectrum")
    else:
        state.remove_analysis_result(change)
    with pytest.raises(ValueError):
        AssessmentService(state)._publish(payload, outcome)
    assert state.get_analysis_result("assessment") is None


def test_publication_rejects_same_id_source_numerical_mutation(state, computed):
    payload, outcome = deepcopy(computed)
    source = state.get_spectrum_data("spectrum")
    original_id = source.result_identity["result_id"]
    source.power[[3, 4]] = source.power[[4, 3]]
    assert source.result_identity["result_id"] == original_id
    with pytest.raises(ValueError, match="disagree|changed|captured|input"):
        AssessmentService(state)._publish(payload, outcome)
    assert state.get_analysis_result("assessment") is None


def test_publication_rejects_same_id_posterior_chain_mutation(state, computed):
    payload, outcome = deepcopy(computed)
    posterior = state.get_analysis_result("null_posterior")
    original_id = posterior["result_id"]
    posterior["chain"][0, 0, 0] = posterior["chain"][-1, -1, 0]
    assert posterior["result_id"] == original_id
    with pytest.raises(ValueError):
        AssessmentService(state)._publish(payload, outcome)
    assert state.get_analysis_result("assessment") is None


def test_name_race_preserves_the_already_published_product(state, computed):
    payload, outcome = deepcopy(computed)
    measured = state.get_spectrum_data("spectrum").power.copy()
    state.add_analysis_result("assessment", {"value": measured.copy()})
    with pytest.raises(ValueError, match="already uses"):
        AssessmentService(state)._publish(payload, outcome)
    np.testing.assert_array_equal(state.get_analysis_result("assessment")["value"], measured)


def test_publication_get_and_catalog_preserve_exact_identity(state, computed):
    payload, outcome = deepcopy(computed)
    service = AssessmentService(state)
    response = service._publish(payload, outcome)
    assert response["success"], response
    record = state.get_analysis_result("assessment")
    assert response["data"]["result_id"] == record["result_id"]
    for field in ("null_fit", "alternative_fit", "null_posterior"):
        assert record[field]["result_id"] == payload[field]["result_id"]
    retrieved = service.get_assessment("assessment", record["result_id"])
    assert retrieved["success"], retrieved
    _assert_exact(retrieved["data"], response["data"])
    assert not service.get_assessment("assessment", str(uuid4()))["success"]
    entries = service.list_assessments()["data"]
    assert len(entries) == 1 and entries[0]["result_id"] == record["result_id"]


def test_capture_preserves_historical_parents_and_current_publication_session(state):
    captured = AssessmentService(state)._prepare(_body(state))
    assert captured["session_id"] == state.session_id
    for field in ("null_fit", "alternative_fit", "null_posterior"):
        assert captured[field]["backend_session_id"] != state.session_id


async def _wait_job(client, job_id, predicate, timeout=180):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = (await client.get(f"/api/jobs/{job_id}")).json()["data"]
        if predicate(value):
            return value
        await asyncio.sleep(0.05)
    raise AssertionError(
        "The actual assessment worker did not reach its expected state"
    )


def _worker_gone(process):
    try:
        return not process.is_running() or process.status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


@pytest.mark.asyncio
async def test_real_spawned_assessment_matches_direct_and_cancel_releases_leases(
    state, computed
):
    _, direct = computed
    app = create_app(session_secret=TEST_BACKEND_SESSION_SECRET)
    app.state.state_manager = state
    app.state.performance_monitor = None
    manager = JobManager(state, DataService(state), max_workers=1)
    app.state.job_manager = manager
    process = psutil.Process()
    children = []
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers=TEST_BACKEND_AUTH_HEADERS,
        ) as client:
            submitted = (
                await client.post(
                    "/api/modeling/assess",
                    json=_body(state, output_name="worker_assessment", background=True),
                )
            ).json()
            assert submitted["success"], submitted
            completed = await _wait_job(
                client,
                submitted["data"]["job_id"],
                lambda job: job["status"] in {"completed", "failed"},
            )
            assert completed["status"] == "completed", completed
            result = (await client.get(f"/api/jobs/{completed['id']}/result")).json()
            assert result["success"], result
            worker = state.get_analysis_result("worker_assessment")
            for key in ("trials", "tail", "rng", "protocol"):
                _assert_exact(worker[key], direct["record"][key])
            baseline = {child.pid for child in process.children(recursive=True)}
            submitted = (
                await client.post(
                    "/api/modeling/assess",
                    json=_body(
                        state,
                        output_name="cancelled_assessment",
                        simulations=2048,
                        max_iterations=1000,
                        background=True,
                    ),
                )
            ).json()
            assert submitted["success"], submitted
            job_id = submitted["data"]["job_id"]
            await _wait_job(
                client,
                job_id,
                lambda job: job["status"] == "running" and job["progress"] > 0.02,
            )
            children = [
                child
                for child in process.children(recursive=True)
                if child.pid not in baseline
            ]
            assert children, "the actual assessment worker must have started"
            response = (await client.post(f"/api/jobs/{job_id}/cancel")).json()
            assert response["success"], response
            assert (
                await _wait_job(
                    client, job_id, lambda job: job["status"] == "cancelled"
                )
            )["status"] == "cancelled"
            assert state.get_analysis_result("cancelled_assessment") is None
            for key in ("trials", "tail", "rng", "protocol"):
                _assert_exact(
                    state.get_analysis_result("worker_assessment")[key], worker[key]
                )
    finally:
        manager.shutdown()
    deadline = time.monotonic() + 30
    while manager.memory_status()["reserved_bytes"] and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert manager.memory_status()["reserved_bytes"] == 0
    assert all(_worker_gone(child) for child in children)
