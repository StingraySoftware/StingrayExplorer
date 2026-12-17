"""Real JobManager delivery tests independent of scientific worker execution."""

import asyncio
from time import monotonic

import pytest

from models.job import Job, JobStatus, JobType
from services.data_service import DataService
from services.job_manager import JobManager
from services.state_manager import StateManager


@pytest.fixture
def manager():
    state = StateManager()
    current = JobManager(state, DataService(state), max_workers=1)
    try:
        yield current
    finally:
        current.shutdown()


def _running_job(manager):
    """Register a real Job and use the same locked lifecycle as actual workers."""
    job = Job(type=JobType.ANALYSIS, display_name="PSD stream reference")
    with manager._lock:
        manager._jobs[job.id] = job
        assert manager._start_job(job)
    return job


def _job_status(event, job_id):
    if event.get("type") == "initial_state":
        return next(
            (job["status"] for job in event["jobs"] if job["id"] == job_id), None
        )
    job = event.get("job")
    return job["status"] if isinstance(job, dict) and job["id"] == job_id else None


async def _until_finished(stream, job_id, *, timeout=0.75, max_events=1100):
    async def consume():
        events = []
        for _ in range(max_events):
            event = await anext(stream)
            events.append(event)
            if _job_status(event, job_id) in {"completed", "cancelled", "failed"}:
                return events
        raise AssertionError(
            "A bounded listener must not retain the entire progress history"
        )

    return await asyncio.wait_for(consume(), timeout)


@pytest.mark.asyncio
async def test_empty_reconnect_always_sends_an_authoritative_empty_snapshot(manager):
    stream = manager.stream_updates(heartbeat_interval=0.01)
    try:
        event = await asyncio.wait_for(anext(stream), 0.5)
        assert event["type"] == "initial_state"
        assert event["jobs"] == []
    finally:
        await stream.aclose()


@pytest.mark.asyncio
async def test_two_live_listeners_both_receive_the_same_terminal_job(manager):
    job = _running_job(manager)
    streams = [manager.stream_updates(heartbeat_interval=0.01) for _ in range(2)]
    try:
        for stream in streams:
            initial = await asyncio.wait_for(anext(stream), 0.5)
            assert initial["type"] == "initial_state"
            assert _job_status(initial, job.id) == "running"
        assert manager._complete_running_job(
            job, {"name": "posterior", "kind": "psd_posterior", "result_id": "stored"}
        )
        received = await asyncio.gather(
            *(_until_finished(stream, job.id) for stream in streams)
        )
        assert all(
            _job_status(events[-1], job.id) == "completed" for events in received
        )
        assert all(
            events[-1]["job"]["result"]["result_id"] == "stored" for events in received
        )
    finally:
        for stream in streams:
            await stream.aclose()


@pytest.mark.asyncio
async def test_hundreds_of_queued_progress_events_do_not_delay_completion(manager):
    job = _running_job(manager)
    stream = manager.stream_updates(heartbeat_interval=0.01)
    try:
        assert (await anext(stream))["type"] == "initial_state"
        for index in range(550):
            assert manager._update_running_job(job, index / 551, "Sampling")
        assert manager._complete_running_job(job, {"name": "posterior"})
        started = monotonic()
        events = await _until_finished(stream, job.id)
        assert _job_status(events[-1], job.id) == "completed"
        assert monotonic() - started < 0.75
    finally:
        await stream.aclose()


@pytest.mark.asyncio
async def test_reconnect_starts_from_current_complete_state_without_pending_replay(
    manager,
):
    job = _running_job(manager)
    assert manager._update_running_job(job, 0.5, "Sampling")
    assert manager._complete_running_job(job, {"name": "posterior"})
    stream = manager.stream_updates(heartbeat_interval=0.01)
    try:
        initial = await asyncio.wait_for(anext(stream), 0.5)
        assert initial["type"] == "initial_state"
        assert _job_status(initial, job.id) == "completed"
        following = await asyncio.wait_for(anext(stream), 0.5)
        assert following["type"] == "heartbeat"
    finally:
        await stream.aclose()


@pytest.mark.asyncio
async def test_closing_immediately_after_initial_snapshot_unregisters_listener(manager):
    _running_job(manager)
    stream = manager.stream_updates()
    try:
        assert (await anext(stream))["type"] == "initial_state"
        assert manager.active_connections == 1
    finally:
        await stream.aclose()
    assert manager.active_connections == 0
    assert not manager._stream_subscribers


@pytest.mark.asyncio
async def test_slow_listener_is_bounded_and_recovers_latest_terminal_truth(manager):
    job = _running_job(manager)
    stream = manager.stream_updates(heartbeat_interval=0.01)
    try:
        assert (await anext(stream))["type"] == "initial_state"
        # This is much larger than the original bounded queue, and the stream
        # intentionally does not consume any progress while it is produced.
        for index in range(20000):
            assert manager._update_running_job(job, index / 20001, "Sampling")
        assert manager._complete_running_job(job, {"name": "posterior"})
        subscriber_queues = getattr(manager, "_stream_subscribers", ())
        if subscriber_queues:
            assert len(subscriber_queues) == 1
            queue = next(iter(subscriber_queues))
            assert queue.maxsize > 0 and queue.qsize() <= queue.maxsize
        events = await _until_finished(stream, job.id)
        assert len(events) <= 1100
        assert _job_status(events[-1], job.id) == "completed"
        following = await asyncio.wait_for(anext(stream), 0.5)
        assert following["type"] == "heartbeat"
        assert job.status == JobStatus.COMPLETED
        assert not manager._update_running_job(job, 0.1, "Obsolete progress")
    finally:
        await stream.aclose()


@pytest.mark.asyncio
async def test_cancelling_an_idle_stream_wait_unregisters_listener(manager):
    _running_job(manager)
    stream = manager.stream_updates(heartbeat_interval=30)
    assert (await anext(stream))["type"] == "initial_state"
    pending = asyncio.create_task(anext(stream))
    # Allow any already registered delivery to advance before cancelling its
    # next idle wait; cancellation must still close its generator resources.
    await asyncio.sleep(0)
    if pending.done():
        await pending
        pending = asyncio.create_task(anext(stream))
        await asyncio.sleep(0)
    pending.cancel()
    try:
        with pytest.raises(asyncio.CancelledError):
            await pending
    finally:
        await stream.aclose()
    assert manager.active_connections == 0


@pytest.mark.asyncio
async def test_repeated_subscribe_close_does_not_accumulate_delivery_resources(manager):
    _running_job(manager)
    for _ in range(40):
        stream = manager.stream_updates()
        assert (await anext(stream))["type"] == "initial_state"
        assert manager.active_connections == 1
        await stream.aclose()
        assert manager.active_connections == 0
        assert not manager._stream_subscribers


@pytest.mark.asyncio
async def test_history_eviction_reaches_all_listeners_after_final_worker(manager):
    from contextlib import ExitStack
    from threading import Event

    from services.job_manager import MAX_COMPLETED_JOBS, _JobResources

    history = []
    for _ in range(MAX_COMPLETED_JOBS):
        existing = _running_job(manager)
        assert manager._complete_running_job(existing, {"name": "retained"})
        history.append(existing.id)
    active = _running_job(manager)
    job = Job(type=JobType.ANALYSIS, display_name="Last worker")
    started, release = Event(), Event()

    def run(current):
        assert manager._start_job(current)
        started.set()
        assert release.wait(5)
        assert manager._complete_running_job(current, {"name": "new"})

    streams = [manager.stream_updates(heartbeat_interval=0.1) for _ in range(2)]
    try:
        manager._schedule(job, _JobResources(ExitStack()), run)
        assert started.wait(2)
        for stream in streams:
            initial = await anext(stream)
            assert len(initial["jobs"]) == MAX_COMPLETED_JOBS + 2
        release.set()
        for stream in streams:
            await _until_finished(stream, job.id)
            removal = await anext(stream)
            assert removal["type"] == "jobs_removed"
            assert removal["job_ids"] == history[:1]
        assert manager.get_job(history[0]) is None
        assert manager.get_job(active.id) is active
        assert manager.get_job(job.id) is job
        assert len(manager.list_jobs(limit=200)) == MAX_COMPLETED_JOBS + 1
        assert manager.clear_completed_jobs() == MAX_COMPLETED_JOBS
        for stream in streams:
            removal = await anext(stream)
            assert removal["type"] == "jobs_removed"
            assert removal["job_ids"] == [*history[1:], job.id]
        assert manager.list_jobs() == [active]
    finally:
        release.set()
        for stream in streams:
            await stream.aclose()


@pytest.mark.asyncio
async def test_clear_only_removes_drained_jobs_and_overflow_reconciles(manager):
    from contextlib import ExitStack
    from threading import Event

    from services.job_manager import MAX_STREAM_UPDATES, _JobResources

    started, release, closed = Event(), Event(), Event()
    stack = ExitStack()
    stack.callback(closed.set)
    draining = Job(type=JobType.ANALYSIS, display_name="Cancelling")

    def run(job):
        assert manager._start_job(job)
        started.set()
        assert release.wait(5)

    stream = manager.stream_updates(heartbeat_interval=0.01)
    try:
        manager._schedule(draining, _JobResources(stack), run)
        assert started.wait(2)
        assert manager.cancel_job(draining.id)
        failed = _running_job(manager)
        assert manager._fail_active_job(failed, "Failed")
        active = _running_job(manager)
        assert len((await anext(stream))["jobs"]) == 3
        for _ in range(MAX_STREAM_UPDATES):
            assert manager._update_running_job(active, 0.1, "Progress")
        assert manager.clear_completed_job_ids() == [failed.id]
        snapshot = await anext(stream)
        assert snapshot["type"] == "initial_state"
        assert {job["id"] for job in snapshot["jobs"]} == {active.id, draining.id}
        assert not closed.is_set()
        assert manager.clear_completed_jobs() == 0
        release.set()
        assert closed.wait(2)
        assert manager.clear_completed_job_ids() == [draining.id]
        assert (await anext(stream))["job_ids"] == [draining.id]
        assert manager.list_jobs() == [active]
    finally:
        release.set()
        await stream.aclose()


def test_targeted_clear_preserves_newer_finished_jobs_and_active_jobs(manager):
    selected, newer, active = [_running_job(manager) for _ in range(3)]
    for job in (selected, newer):
        assert manager._complete_running_job(job, {"name": "output"})
    assert manager.clear_completed_job_ids(set()) == []
    assert manager.clear_completed_job_ids({selected.id, active.id}) == [selected.id]
    assert manager.clear_completed_job_ids({selected.id}) == []
    assert manager.get_job(newer.id) is newer
    assert manager.get_job(active.id) is active
    assert manager.clear_completed_jobs() == 1
