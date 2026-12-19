"""Independent admission arithmetic and real spawned-worker budget lifetimes."""

import json
import os
import threading
import time
from contextlib import contextmanager
from multiprocessing.process import BaseProcess

import httpx
import numpy as np
import psutil
import pytest

from main import create_app
from models.job import JobStatus
from services.data_service import DataService
from services.job_manager import JobManager
from services.job_memory import (
    FALLBACK_BUDGET_BYTES,
    JobMemoryBudget,
    payload_allocations,
)
from services.state_manager import StateManager
from services.spectrum_service import SpectrumService
from tests.backend_auth import TEST_BACKEND_AUTH_HEADERS, TEST_BACKEND_SESSION_SECRET
from tests.mission_rxte import observed_window, reference_events
from tests.mission_session import grant_session as grant_session

MIB = 1024**2
TARGETS = "tests.process_job_targets"


def _memory():
    return 8 * 1024 * MIB, 8 * 1024 * MIB


def _wait(predicate, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError("The expected job state did not arrive")


def _gone(pid):
    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


def _manager():
    budget = JobMemoryBudget(2, budget_bytes=1024 * MIB, memory_probe=_memory)
    return JobManager(StateManager(), None, max_workers=2, memory_budget=budget)


def _submit(manager, target="staged", payload=None, publish=None):
    return manager.submit_analysis_job(
        target=f"{TARGETS}:{target}",
        payload={"value": 2} if payload is None else payload,
        display_name="Memory admission regression",
        publish=publish
        or (
            lambda result: (
                {"name": "budget-result"},
                {"success": True, "data": result},
            )
        ),
        memory_cap_bytes=600 * MIB,
    )


def _released(manager):
    return (
        manager.memory_status()["reserved_bytes"] == 0 and manager._reserved_jobs == 0
    )


def _mission_manager():
    state = StateManager()
    state.add_event_data("m82", observed_window())
    # One full worker lease fills the aggregate worker share, while two
    # executor threads allow the next real submission to wait for admission.
    budget = JobMemoryBudget(1, budget_bytes=1024 * MIB)
    return JobManager(state, DataService(state), max_workers=2, memory_budget=budget), state


def _submit_mission(manager, state, name, *, segment_size=8):
    submitted = SpectrumService(state).submit_spectrum_job(
        manager, "averaged_power_spectrum",
        dict(event_list_name="m82", dt=1 / 64, segment_size=segment_size,
             norm="leahy", output_name=name, expected_dataset_id=state.get_event_identity("m82")),
    )
    assert submitted["success"], submitted
    return manager.get_job(submitted["data"]["job_id"])


@contextmanager
def _hold_first_mission_worker():
    manager, state = _mission_manager()
    started, release = threading.Event(), threading.Event()
    pids = []

    def observe(frame, event, result):
        if (
            event == "return" and frame.f_code is BaseProcess.start.__code__
            and frame.f_locals["self"].name == "stingray-analysis" and not pids
        ):
            pids.append(frame.f_locals["self"].pid)
            started.set()
            assert release.wait(30)

    previous = threading.getprofile()
    threading.setprofile(observe)
    try:
        first = _submit_mission(manager, state, "first")
        assert started.wait(15)
        assert pids[0] and not _gone(pids[0])
        assert first.status == JobStatus.RUNNING
        yield manager, state, first, pids[0], release
    finally:
        release.set()
        threading.setprofile(previous)
        manager.shutdown()
        manager._executor.shutdown(wait=True)


def test_measured_jobs_wait_for_cancelled_worker_death_and_release_every_allowance():
    with _hold_first_mission_worker() as (manager, state, first, worker, release):
        second = _submit_mission(manager, state, "second")
        _wait(lambda: manager.memory_status()["waiting_jobs"] == 1)
        assert second.status == JobStatus.PENDING and second.started_at is None
        assert second.to_dict()["progress_message"] == "Waiting for shared memory budget"
        assert manager.cancel_job(first.id)
        assert second.status == JobStatus.PENDING
        release.set()
        _wait(lambda: second.is_finished)
        assert second.status == JobStatus.COMPLETED, second.error
        assert _gone(worker)
        _wait(lambda: _released(manager))
        assert state.list_spectrum_names() == ["second"]
        spectrum = state.get_spectrum_data("second")
        events = state.get_event_data("m82")
        edges = np.arange(4097, dtype=np.longdouble) / 64
        counts = np.histogram(events.time, edges)[0].reshape(8, 512)
        expected = 2 * np.mean(abs(np.fft.rfft(counts, axis=1)[:, 1:-1]) ** 2, axis=0) / counts.sum(axis=1).mean()
        np.testing.assert_allclose(spectrum.power, expected, rtol=2e-13, atol=1e-13)
        status = manager.memory_status()
        assert status["peak_reserved_bytes"] <= status["budget_bytes"]


def test_default_policy_leaves_host_headroom_and_reserves_complete_worker_caps():
    status = JobMemoryBudget(4).snapshot()
    total = psutil.virtual_memory().total
    assert status["policy_source"] == "measured-memory"
    assert 4 <= status["budget_bytes"] <= total // 2
    assert status["payload_budget_bytes"] == status["budget_bytes"] // 4
    assert status["worker_budget_bytes"] == status["budget_bytes"] - status["payload_budget_bytes"]
    assert status["default_worker_cap_bytes"] == status["worker_budget_bytes"] // 2
    assert 0 < status["admission_headroom_bytes"] <= total // 8
    # A small explicit allowance avoids reserving half the host's available
    # memory while checking the same real admission mechanism at concurrency.
    budget = JobMemoryBudget(4, budget_bytes=4_000)
    release_a = budget.acquire_worker("a", 1_500, lambda: False)
    release_b = budget.acquire_worker("b", 1_500, lambda: False)
    assert budget.snapshot()["worker_reserved_bytes"] == 3_000
    assert budget.snapshot()["peak_reserved_bytes"] <= 4_000
    release_a()
    release_a()
    release_b()
    assert budget.snapshot()["reserved_bytes"] == 0


def test_unavailable_host_memory_probe_uses_a_finite_conservative_fallback():
    budget = JobMemoryBudget(4, memory_probe=lambda: None)
    status = budget.snapshot()
    assert status["policy_source"] == "conservative-fallback"
    assert status["budget_bytes"] == FALLBACK_BUDGET_BYTES
    assert 0 < status["default_worker_cap_bytes"] < FALLBACK_BUDGET_BYTES


@pytest.mark.parametrize("cap", [0, -1, True, 0.5, 1_000_000])
def test_worker_limits_cannot_disable_or_exceed_the_shared_allowance(cap):
    budget = JobMemoryBudget(2, budget_bytes=4_000)
    with pytest.raises(ValueError, match="shared job memory budget"):
        budget.worker_cap(cap)


def test_payload_views_and_shared_observations_are_counted_once_until_last_release():
    array = reference_events().time
    assert len(array) == 3518
    view = array[::2]
    owner = array
    while isinstance(owner.base, np.ndarray):
        owner = owner.base
    budget = JobMemoryBudget(2, budget_bytes=8 * (owner.nbytes + 4096))
    allocations = payload_allocations({"array": array, "view": view})
    assert allocations[id(owner)] >= array.nbytes
    assert id(view) not in allocations
    release_a = budget.retain_payload("a", {"array": array})
    first = budget.snapshot()["retained_payload_bytes"]
    release_b = budget.retain_payload("b", {"array": view})
    assert budget.snapshot()["retained_payload_bytes"] < first + 1024
    release_a()
    assert budget.snapshot()["retained_payload_bytes"] >= array.nbytes
    release_b()
    release_b()
    assert budget.snapshot()["retained_payload_bytes"] == 0


def test_input_admission_refuses_an_oversized_payload_without_reserving_anything():
    events = observed_window()
    budget = JobMemoryBudget(2, budget_bytes=4096)
    with pytest.raises(RuntimeError, match="queued analysis inputs"):
        budget.retain_payload("oversized", events.time)
    assert budget.snapshot()["reserved_bytes"] == 0
    assert budget.snapshot()["retained_payload_jobs"] == 0


def test_current_host_pressure_keeps_a_worker_pending_until_cancelled():
    # Ask to reserve more than the real physical-memory total under an
    # explicit larger allowance. Admission must refuse the reservation based
    # on actual available host memory; no large allocation is attempted.
    cap = psutil.virtual_memory().total + 1
    budget = JobMemoryBudget(1, budget_bytes=2 * cap)
    cancelled = threading.Event()
    result = []
    waiting = threading.Thread(
        target=lambda: result.append(
            budget.acquire_worker("pressure", cap, cancelled.is_set)
        )
    )
    waiting.start()
    _wait(lambda: budget.snapshot()["waiting_jobs"] == 1)
    assert budget.snapshot()["worker_reserved_bytes"] == 0
    cancelled.set()
    budget.wake()
    waiting.join(timeout=1)
    assert not waiting.is_alive()
    assert result == [None]
    assert budget.snapshot()["waiting_jobs"] == 0


def test_real_jobs_wait_for_previous_worker_death_and_release_every_allowance():
    manager = _manager()
    try:
        first = _submit(manager, "sleeper_with_child", {})
        pids = _wait(lambda: manager.get_analysis_output(first.id)["partials"])
        owned = pids[0]
        second = _submit(manager)
        _wait(lambda: manager.memory_status()["waiting_jobs"] == 1)
        assert second.status == JobStatus.PENDING
        assert second.started_at is None
        assert (
            second.to_dict()["progress_message"] == "Waiting for shared memory budget"
        )
        assert manager.memory_status()["worker_reserved_bytes"] == 600 * MIB
        assert manager.cancel_job(first.id)
        _wait(lambda: second.is_finished)
        assert second.status == JobStatus.COMPLETED
        assert _gone(owned["worker_pid"])
        assert _gone(owned["child_pid"])
        _wait(lambda: _released(manager))
        status = manager.memory_status()
        assert status["peak_reserved_bytes"] <= status["budget_bytes"]
    finally:
        manager.shutdown()


def test_cancelling_a_memory_waiter_never_launches_it_or_releases_a_running_lease():
    with _hold_first_mission_worker() as (manager, state, first, worker, release):
        allowance = manager.memory_status()["worker_reserved_bytes"]
        second = _submit_mission(manager, state, "second")
        _wait(lambda: manager.memory_status()["waiting_jobs"] == 1)
        assert manager.cancel_job(second.id)
        _wait(lambda: manager.memory_status()["waiting_jobs"] == 0)
        assert second.started_at is None
        assert manager.get_analysis_output(second.id)["response"] is None
        assert manager.memory_status()["worker_reserved_bytes"] == allowance
        assert first.status == JobStatus.RUNNING
        assert manager.cancel_job(first.id)
        release.set()
        _wait(lambda: _released(manager))
        assert _gone(worker)
        assert not state.list_spectrum_names()


def test_scientific_worker_failure_releases_input_and_worker_reservations():
    manager, state = _mission_manager()
    try:
        job = _submit_mission(manager, state, "too-long", segment_size=512)
        _wait(lambda: job.is_finished)
        assert job.status == JobStatus.FAILED
        _wait(lambda: _released(manager))
        assert manager.get_analysis_output(job.id)["response"] is None
        assert not state.list_spectrum_names()
    finally:
        manager.shutdown()


def test_scientific_publication_failure_releases_input_and_worker_reservations():
    with _hold_first_mission_worker() as (manager, state, first, worker, release):
        state.remove_event_data("m82")
        release.set()
        _wait(lambda: first.is_finished)
        assert first.status == JobStatus.FAILED
        assert "replaced" in first.error
        _wait(lambda: _released(manager))
        assert _gone(worker)
        assert manager.get_analysis_output(first.id)["response"] is None
        assert not state.list_spectrum_names()


def test_spawn_failure_releases_input_and_worker_reservations():
    manager, state = _mission_manager()
    try:
        # A nonserializable auxiliary attribute on otherwise measured data
        # exercises transfer rejection without substituting a worker target.
        state.get_event_data("m82").unsupported_metadata = threading.Lock()
        job = _submit_mission(manager, state, "transfer-failure")
        _wait(lambda: job.is_finished)
        assert job.status == JobStatus.FAILED
        _wait(lambda: _released(manager))
        assert manager.get_analysis_output(job.id)["response"] is None
    finally:
        manager.shutdown()


def test_executor_rejection_does_not_retain_inputs_or_a_public_job():
    manager, state = _mission_manager()
    manager._executor.shutdown()
    try:
        response = SpectrumService(state).submit_spectrum_job(
            manager, "averaged_power_spectrum",
            dict(event_list_name="m82", dt=1 / 64, segment_size=8, output_name="never"),
        )
        assert not response["success"]
        assert manager.list_jobs() == []
        assert manager._analysis_outputs == {}
        assert _released(manager)
        assert not state.list_spectrum_names()
    finally:
        manager.shutdown()


def test_existing_configured_memory_ceiling_is_respected(grant_session):
    grant_session.submit(_configured_mission_cap).result(timeout=60)


def _configured_mission_cap():
    # This non-secret setting belongs exclusively to the disposable test
    # session. It permits the real spectrum worker and fits below 768 MiB.
    ceiling_mib = 640
    os.environ["STINGRAY_JOB_MEMORY_CAP_MB"] = str(ceiling_mib)
    manager, state = _mission_manager()
    try:
        job = _submit_mission(manager, state, "configured")
        _wait(lambda: job.is_finished)
        assert job.status == JobStatus.COMPLETED, job.error
        _wait(lambda: _released(manager))
        peak = manager.memory_status()["peak_reserved_bytes"]
        assert ceiling_mib * MIB <= peak < (ceiling_mib + 1) * MIB
        assert state.list_spectrum_names() == ["configured"]
    finally:
        manager.shutdown()


@pytest.mark.parametrize("configured", ["0", "-1", "nan"])
def test_invalid_configured_memory_ceiling_does_not_retain_a_submission(
    grant_session, configured
):
    grant_session.submit(_invalid_mission_cap, configured).result(timeout=60)


def _invalid_mission_cap(configured):
    os.environ["STINGRAY_JOB_MEMORY_CAP_MB"] = configured
    manager, state = _mission_manager()
    try:
        response = SpectrumService(state).submit_spectrum_job(
            manager, "averaged_power_spectrum",
            dict(event_list_name="m82", dt=1 / 64, segment_size=8, output_name="never"),
        )
        assert not response["success"]
        assert manager.list_jobs() == []
        assert _released(manager)
        assert not state.list_spectrum_names()
    finally:
        manager.shutdown()


def test_shutdown_wakes_pending_admission_and_releases_after_running_cleanup():
    with _hold_first_mission_worker() as (manager, state, first, worker, release):
        second = _submit_mission(manager, state, "second")
        _wait(lambda: manager.memory_status()["waiting_jobs"] == 1)
        manager.shutdown()
        release.set()
        _wait(lambda: _released(manager))
        assert first.status == second.status == JobStatus.CANCELLED
        assert second.started_at is None
        assert _gone(worker)
        response = SpectrumService(state).submit_spectrum_job(
            manager, "averaged_power_spectrum",
            dict(event_list_name="m82", dt=1 / 64, segment_size=8, output_name="never"),
        )
        assert not response["success"] and "shutting down" in response["message"]
        assert _released(manager)
        assert not state.list_spectrum_names()


def test_shutdown_rejects_a_submission_that_already_retained_its_resources():
    manager, state = _mission_manager()
    retained, release = threading.Event(), threading.Event()
    responses = []

    def observe(frame, event, result):
        if event == "call" and frame.f_code is JobManager._schedule.__code__:
            retained.set()
            assert release.wait(15)

    def submit():
        responses.append(SpectrumService(state).submit_spectrum_job(
            manager, "averaged_power_spectrum",
            dict(event_list_name="m82", dt=1 / 64, segment_size=8, output_name="never"),
        ))

    previous = threading.getprofile()
    threading.setprofile(observe)
    thread = threading.Thread(target=submit)
    try:
        thread.start()
        assert retained.wait(10)
        assert manager.memory_status()["retained_payload_jobs"] == 1
        assert manager._reserved_jobs == 1
        manager.shutdown()
        release.set()
        thread.join(timeout=10)
        assert not thread.is_alive()
        assert len(responses) == 1 and not responses[0]["success"]
        assert "shutting down" in responses[0]["message"]
        assert manager.list_jobs() == []
        assert manager._analysis_outputs == {}
        assert _released(manager)
        assert not state.list_spectrum_names()
    finally:
        release.set()
        thread.join(timeout=15)
        threading.setprofile(previous)
        manager.shutdown()


@pytest.mark.asyncio
async def test_authenticated_resource_metrics_are_static_and_contain_no_private_payload():
    with _hold_first_mission_worker() as (manager, state, first, worker, release):
        app = create_app(session_secret=TEST_BACKEND_SESSION_SECRET)
        app.state.job_manager = manager
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            assert (await client.get("/api/jobs/resources")).status_code == 401
            response = await client.get(
                "/api/jobs/resources", headers=TEST_BACKEND_AUTH_HEADERS
            )
        assert response.status_code == 200
        body = response.json()
        assert body["success"] is True
        assert body["data"]["budget_bytes"] == 1024 * MIB
        assert body["data"]["scope"] == "analysis-workers-and-retained-inputs"
        assert body["data"]["retained_payload_jobs"] == 1
        assert body["data"]["worker_reserved_bytes"] > 0
        assert "payload" not in body["data"]
        assert "grant" not in json.dumps(body)
        assert "m82" not in json.dumps(body)
        assert manager.cancel_job(first.id)
        release.set()
        _wait(lambda: _released(manager))
        assert _gone(worker)
        assert not state.list_spectrum_names()
