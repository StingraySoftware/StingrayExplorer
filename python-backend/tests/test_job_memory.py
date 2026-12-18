"""Independent admission arithmetic and real spawned-worker budget lifetimes."""

import json
import threading
import time
from contextlib import ExitStack

import httpx
import numpy as np
import psutil
import pytest

from main import create_app
from models.job import Job, JobStatus, JobType
from services.job_manager import JobManager, _JobResources
from services.job_memory import (
    FALLBACK_BUDGET_BYTES,
    JobMemoryBudget,
    payload_allocations,
)
from services.state_manager import StateManager
from tests.backend_auth import TEST_BACKEND_AUTH_HEADERS, TEST_BACKEND_SESSION_SECRET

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


def test_default_policy_leaves_host_headroom_and_reserves_complete_worker_caps():
    budget = JobMemoryBudget(4, memory_probe=lambda: (16_000, 8_000))
    status = budget.snapshot()
    assert status["budget_bytes"] == 4_000
    assert status["payload_budget_bytes"] == 1_000
    assert status["worker_budget_bytes"] == 3_000
    assert status["default_worker_cap_bytes"] == 1_500
    assert status["admission_headroom_bytes"] == 2_000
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
    budget = JobMemoryBudget(2, budget_bytes=4_000, memory_probe=_memory)
    with pytest.raises(ValueError, match="shared job memory budget"):
        budget.worker_cap(cap)


def test_payload_views_and_shared_observations_are_counted_once_until_last_release():
    array = np.arange(1024, dtype=np.float64)
    view = array[::2]
    budget = JobMemoryBudget(2, budget_bytes=256 * 1024, memory_probe=_memory)
    allocations = payload_allocations({"array": array, "view": view})
    assert allocations[id(array)] >= array.nbytes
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
    budget = JobMemoryBudget(2, budget_bytes=4096, memory_probe=_memory)
    with pytest.raises(RuntimeError, match="queued analysis inputs"):
        budget.retain_payload("oversized", np.ones(2048, dtype=np.float64))
    assert budget.snapshot()["reserved_bytes"] == 0
    assert budget.snapshot()["retained_payload_jobs"] == 0


def test_current_host_pressure_keeps_a_worker_pending_until_cancelled():
    available = [8_000]
    budget = JobMemoryBudget(
        1, budget_bytes=4_000, memory_probe=lambda: (16_000, available[0])
    )
    available[0] = 2_000
    cancelled = threading.Event()
    result = []
    waiting = threading.Thread(
        target=lambda: result.append(
            budget.acquire_worker("pressure", 3_000, cancelled.is_set)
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
    manager = _manager()
    try:
        first = _submit(manager, "sleeper_with_child", {})
        _wait(lambda: manager.get_analysis_output(first.id)["partials"])
        second = _submit(manager)
        _wait(lambda: manager.memory_status()["waiting_jobs"] == 1)
        assert manager.cancel_job(second.id)
        _wait(lambda: manager.memory_status()["waiting_jobs"] == 0)
        assert second.started_at is None
        assert manager.get_analysis_output(second.id)["response"] is None
        assert manager.memory_status()["worker_reserved_bytes"] == 600 * MIB
        assert first.status == JobStatus.RUNNING
        assert manager.cancel_job(first.id)
        _wait(lambda: _released(manager))
    finally:
        manager.shutdown()


@pytest.mark.parametrize("failure", ["worker", "publication", "spawn"])
def test_failures_release_input_and_worker_reservations(failure):
    manager = _manager()

    def reject_publication(_result):
        raise ValueError("Independent publication rejection")

    try:
        job = _submit(
            manager,
            "failing" if failure == "worker" else "staged",
            {"lock": threading.Lock()} if failure == "spawn" else None,
            reject_publication if failure == "publication" else None,
        )
        _wait(lambda: job.is_finished)
        assert job.status == JobStatus.FAILED
        _wait(lambda: _released(manager))
        assert manager.get_analysis_output(job.id)["response"] is None
    finally:
        manager.shutdown()


def test_executor_rejection_does_not_retain_inputs_or_a_public_job():
    manager = _manager()
    manager._executor.shutdown()
    try:
        with pytest.raises(RuntimeError):
            _submit(manager)
        assert manager.list_jobs() == []
        assert manager._analysis_outputs == {}
        assert _released(manager)
    finally:
        manager.shutdown()


def test_existing_configured_memory_ceiling_is_respected(monkeypatch):
    from services.process_jobs import run_process_job

    # Scientific worker startup RSS varies across Python, Stingray and native
    # library builds (about 300-330 MiB on Python 3.14). Configure a ceiling a
    # bounded allowance above the measured startup instead of a fixed figure,
    # so the test checks that the configured value is honoured, not the import
    # footprint of this machine.
    baseline = run_process_job(
        f"{TARGETS}:memory_baseline", {}, memory_cap_bytes=psutil.virtual_memory().total
    )
    assert baseline.status == "completed", baseline
    ceiling_mib = int(np.ceil(baseline.result["startup_peak_bytes"] / MIB)) + 64
    # The ceiling has to fit inside the 768 MiB worker share of _manager()'s budget.
    assert ceiling_mib < 768, ceiling_mib
    # This is a literal, non-secret test setting, never a user configuration read.
    monkeypatch.setenv("STINGRAY_JOB_MEMORY_CAP_MB", str(ceiling_mib))
    manager = _manager()
    try:
        job = manager.submit_analysis_job(
            target=f"{TARGETS}:staged",
            payload={"value": 2},
            display_name="Configured memory ceiling",
            publish=lambda result: (
                {"name": "configured"},
                {"success": True, "data": result},
            ),
        )
        _wait(lambda: job.is_finished)
        assert job.status == JobStatus.COMPLETED
        _wait(lambda: _released(manager))
        assert manager.memory_status()["peak_reserved_bytes"] < (ceiling_mib + 1) * MIB
    finally:
        manager.shutdown()


@pytest.mark.parametrize("configured", ["0", "-1", "nan"])
def test_invalid_configured_memory_ceiling_does_not_retain_a_submission(
    monkeypatch, configured
):
    monkeypatch.setenv("STINGRAY_JOB_MEMORY_CAP_MB", configured)
    manager = _manager()
    try:
        with pytest.raises(ValueError):
            manager.submit_analysis_job(
                target=f"{TARGETS}:staged",
                payload={"value": 2},
                display_name="Invalid configured cap",
                publish=lambda result: ({}, result),
            )
        assert manager.list_jobs() == []
        assert _released(manager)
    finally:
        manager.shutdown()


def test_shutdown_wakes_pending_admission_and_releases_after_running_cleanup():
    manager = _manager()
    try:
        first = _submit(manager, "sleeper_with_child", {})
        _wait(lambda: manager.get_analysis_output(first.id)["partials"])
        second = _submit(manager)
        _wait(lambda: manager.memory_status()["waiting_jobs"] == 1)
    finally:
        manager.shutdown()
    _wait(lambda: _released(manager))
    assert first.status == second.status == JobStatus.CANCELLED
    assert second.started_at is None
    with pytest.raises(RuntimeError, match="shutting down"):
        _submit(manager)
    assert _released(manager)


def test_shutdown_rejects_a_submission_that_already_retained_its_resources():
    manager = _manager()
    manager._reserve_submission(0)
    closed = []
    stack = ExitStack()
    stack.callback(lambda: closed.append(True))
    resources = _JobResources(stack, {}, lambda: manager._release_submission(0))
    manager.shutdown()
    with pytest.raises(RuntimeError, match="shutting down"):
        manager._schedule(Job(type=JobType.ANALYSIS), resources, lambda _job: None)
    assert closed == [True]
    assert manager.list_jobs() == []
    assert _released(manager)


@pytest.mark.asyncio
async def test_authenticated_resource_metrics_are_static_and_contain_no_private_payload():
    app = create_app(session_secret=TEST_BACKEND_SESSION_SECRET)
    manager = _manager()
    app.state.job_manager = manager
    try:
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
        assert "payload" not in body["data"]
        assert "grant" not in json.dumps(body)
    finally:
        manager.shutdown()
