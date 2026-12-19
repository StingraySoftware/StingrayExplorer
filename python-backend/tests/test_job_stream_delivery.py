"""Job delivery and retention with granted RXTE mission reads."""

import asyncio
from contextlib import contextmanager
import threading
from time import monotonic, sleep

import numpy as np
import pytest

from models.job import JobStatus
from services.data_service import DataService
from services.job_manager import JobManager, MAX_COMPLETED_JOBS, MAX_STREAM_UPDATES
from services.state_manager import StateManager
from tests.mission_rxte import OBSERVATION, reference_events
from tests.mission_session import grant, grant_session as grant_session, run_async


class MissionJobs:
    """Use actual load threads, observing their entry to control scheduling."""

    def __init__(self, max_workers):
        self.state = StateManager()
        self.reference = reference_events()
        self.gates = {}
        self.manager = JobManager(self.state, DataService(self.state), max_workers=max_workers)

    def observe(self, frame, event, result):
        if event == "call" and frame.f_code is DataService.load_event_list_by_event_count.__code__:
            gate = self.gates.get(frame.f_locals["name"])
            if gate:
                entered, released = gate
                entered.set()
                assert released.wait(30), "test did not release the real load"

    def submit(self, name, *, paused=False, start=123, count=17):
        if paused:
            self.gates[name] = (threading.Event(), threading.Event())
        job = self.manager.submit_load_job(
            str(OBSERVATION), name, use_partial_loading=True, partial_mode="event_count",
            event_start_index=start, event_count=count, file_grant=grant(OBSERVATION, "read"),
        )
        if paused:
            assert self.gates[name][0].wait(15)
            assert job.status == JobStatus.RUNNING
        return job

    def release(self, name):
        self.gates[name][1].set()

    @staticmethod
    def _wait(condition):
        deadline = monotonic() + 15
        while not condition():
            assert monotonic() < deadline, "job did not drain"
            sleep(0.005)

    def drained(self, job):
        def condition():
            with self.manager._lock:
                return job.is_finished and job.id not in self.manager._futures and job.id not in self.manager._resources
        self._wait(condition)

    def verify(self, job, name, start=123, count=17):
        self.drained(job)
        assert job.status == JobStatus.COMPLETED, job.error
        saved = self.state.get_event_data(name)
        for field in ("time", "pi", "energy", "detector_id"):
            np.testing.assert_array_equal(getattr(saved, field), getattr(self.reference, field)[start:start + count])
        assert job.to_dict()["result"]["event_count"] == count

    def flood(self, job, count):
        # Stress the real delivery channel on a scheduled job using an
        # independent measured Fourier grid. The injected updates exercise
        # the manager's event queue; they are not worker execution evidence.
        raw = self.reference
        start = raw.gti[0, 0]
        edges = start + np.arange(65537, dtype=np.longdouble) / 1024
        arrivals = raw.time[(raw.time >= edges[0]) & (raw.time < edges[-1])]
        counts = np.histogram(arrivals, edges)[0]
        assert counts.sum() == len(arrivals)
        powers = np.abs(np.fft.rfft(counts)) ** 2
        assert np.isfinite(powers).all() and len(powers) >= count
        for index, power in enumerate(powers[:count], 1):
            assert self.manager._update_running_job(job, index / (count + 1), f"Checked Fourier bin {index}: {power:.6g}")


@contextmanager
def mission_jobs(max_workers=3):
    jobs = MissionJobs(max_workers)
    previous = threading.getprofile()
    threading.setprofile(jobs.observe)
    try:
        yield jobs
    finally:
        for _, released in jobs.gates.values():
            released.set()
        threading.setprofile(previous)
        jobs.manager.shutdown()
        jobs.manager._executor.shutdown(wait=True)


def _job_payload(event, job_id):
    if event.get("type") == "initial_state":
        return next((job for job in event["jobs"] if job["id"] == job_id), None)
    job = event.get("job")
    return job if isinstance(job, dict) and job["id"] == job_id else None


def _job_status(event, job_id):
    job = _job_payload(event, job_id)
    return job["status"] if job else None


async def _until_finished(stream, job_id, *, timeout=0.75, max_events=1100):
    async def consume():
        events = []
        for _ in range(max_events):
            event = await anext(stream)
            events.append(event)
            if _job_status(event, job_id) in {"completed", "cancelled", "failed"}:
                return events
        raise AssertionError("A bounded listener must not retain the entire progress history")

    return await asyncio.wait_for(consume(), timeout)


async def _empty_reconnect():
    with mission_jobs() as session:
        stream = session.manager.stream_updates(heartbeat_interval=0.01)
        try:
            event = await asyncio.wait_for(anext(stream), 0.5)
            assert event["type"] == "initial_state" and event["jobs"] == []
        finally:
            await stream.aclose()


def test_empty_reconnect_always_sends_an_authoritative_empty_snapshot(grant_session):
    grant_session.submit(run_async, _empty_reconnect).result(timeout=60)


async def _two_listeners():
    with mission_jobs() as session:
        manager = session.manager
        job = session.submit("rxte", paused=True)
        streams = [manager.stream_updates(heartbeat_interval=0.01) for _ in range(2)]
        try:
            for stream in streams:
                initial = await asyncio.wait_for(anext(stream), 0.5)
                assert initial["type"] == "initial_state"
                assert _job_status(initial, job.id) == "running"
            session.release("rxte")
            session.verify(job, "rxte")
            received = await asyncio.gather(*(_until_finished(stream, job.id) for stream in streams))
            assert all(_job_status(events[-1], job.id) == "completed" for events in received)
            assert all(_job_payload(events[-1], job.id) == job.to_dict() for events in received)
        finally:
            for stream in streams:
                await stream.aclose()


def test_two_live_listeners_both_receive_the_same_terminal_job(grant_session):
    grant_session.submit(run_async, _two_listeners).result(timeout=60)


async def _progress_burst(count):
    with mission_jobs() as session:
        manager = session.manager
        job = session.submit("rxte", paused=True)
        stream = manager.stream_updates(heartbeat_interval=0.01)
        try:
            assert (await anext(stream))["type"] == "initial_state"
            session.flood(job, count)
            session.release("rxte")
            session.verify(job, "rxte")
            assert len(manager._stream_subscribers) == 1
            queue = next(iter(manager._stream_subscribers))
            assert queue.maxsize > 0 and queue.qsize() <= queue.maxsize
            started = monotonic()
            events = await _until_finished(stream, job.id)
            assert _job_payload(events[-1], job.id) == job.to_dict()
            assert len(events) <= MAX_STREAM_UPDATES
            assert monotonic() - started < 0.75
            assert (await asyncio.wait_for(anext(stream), 0.5))["type"] == "heartbeat"
            assert not manager._update_running_job(job, 0.1, "Obsolete progress")
        finally:
            await stream.aclose()


def test_hundreds_of_queued_progress_events_do_not_delay_completion(grant_session):
    grant_session.submit(run_async, _progress_burst, 550).result(timeout=60)


def test_slow_listener_is_bounded_and_recovers_latest_terminal_truth(grant_session):
    grant_session.submit(run_async, _progress_burst, 20000).result(timeout=60)


async def _completed_reconnect():
    with mission_jobs() as session:
        job = session.submit("rxte")
        session.verify(job, "rxte")
        stream = session.manager.stream_updates(heartbeat_interval=0.01)
        try:
            initial = await asyncio.wait_for(anext(stream), 0.5)
            assert initial["type"] == "initial_state"
            assert _job_payload(initial, job.id) == job.to_dict()
            assert (await asyncio.wait_for(anext(stream), 0.5))["type"] == "heartbeat"
        finally:
            await stream.aclose()


def test_reconnect_starts_from_current_complete_state_without_pending_replay(grant_session):
    grant_session.submit(run_async, _completed_reconnect).result(timeout=60)


async def _subscribe_close(repetitions):
    with mission_jobs() as session:
        manager = session.manager
        job = session.submit("rxte", paused=True)
        for _ in range(repetitions):
            stream = manager.stream_updates()
            try:
                assert _job_status(await anext(stream), job.id) == "running"
                assert manager.active_connections == 1
            finally:
                await stream.aclose()
            assert manager.active_connections == 0
            assert not manager._stream_subscribers
        session.release("rxte")
        session.verify(job, "rxte")


def test_closing_immediately_after_initial_snapshot_unregisters_listener(grant_session):
    grant_session.submit(run_async, _subscribe_close, 1).result(timeout=60)


def test_repeated_subscribe_close_does_not_accumulate_delivery_resources(grant_session):
    grant_session.submit(run_async, _subscribe_close, 40).result(timeout=60)


async def _cancel_idle_wait():
    with mission_jobs() as session:
        manager = session.manager
        job = session.submit("rxte", paused=True)
        stream = manager.stream_updates(heartbeat_interval=30)
        assert _job_status(await anext(stream), job.id) == "running"
        pending = asyncio.create_task(anext(stream))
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
        session.release("rxte")
        session.verify(job, "rxte")


def test_cancelling_an_idle_stream_wait_unregisters_listener(grant_session):
    grant_session.submit(run_async, _cancel_idle_wait).result(timeout=60)


async def _history_eviction():
    with mission_jobs() as session:
        manager = session.manager
        history = []
        for index in range(MAX_COMPLETED_JOBS):
            name = f"rxte-{index}"
            existing = session.submit(name, start=index, count=17)
            session.verify(existing, name, start=index, count=17)
            history.append(existing.id)
        active = session.submit("active", paused=True)
        final = session.submit("final", paused=True)
        streams = [manager.stream_updates(heartbeat_interval=0.01) for _ in range(2)]
        try:
            for stream in streams:
                initial = await anext(stream)
                assert len(initial["jobs"]) == MAX_COMPLETED_JOBS + 2
            session.release("final")
            session.verify(final, "final")
            for stream in streams:
                await _until_finished(stream, final.id)
                removal = await asyncio.wait_for(anext(stream), 1)
                assert removal["type"] == "jobs_removed"
                assert removal["job_ids"] == history[:1]
            assert manager.get_job(history[0]) is None
            assert manager.get_job(active.id) is active
            assert manager.get_job(final.id) is final
            assert len(manager.list_jobs(limit=200)) == MAX_COMPLETED_JOBS + 1
            assert manager.clear_completed_jobs() == MAX_COMPLETED_JOBS
            for stream in streams:
                removal = await anext(stream)
                assert removal["type"] == "jobs_removed"
                assert removal["job_ids"] == [*history[1:], final.id]
            assert manager.list_jobs() == [active]
            session.release("active")
            session.verify(active, "active")
        finally:
            for stream in streams:
                await stream.aclose()


def test_history_eviction_reaches_all_listeners_after_final_worker(grant_session):
    grant_session.submit(run_async, _history_eviction).result(timeout=120)


async def _clear_overflow():
    with mission_jobs() as session:
        manager = session.manager
        draining = session.submit("draining", paused=True)
        source = manager._resources[draining.id].private["file_source"]
        assert manager.cancel_job(draining.id)
        failed = session.submit("failed", start=len(session.reference.time), count=1)
        session.drained(failed)
        assert failed.status == JobStatus.FAILED
        assert not session.state.get_event_data("failed")
        active = session.submit("active", paused=True)
        stream = manager.stream_updates(heartbeat_interval=0.01)
        try:
            assert len((await anext(stream))["jobs"]) == 3
            session.flood(active, MAX_STREAM_UPDATES)
            assert manager.clear_completed_job_ids() == [failed.id]
            snapshot = await anext(stream)
            assert snapshot["type"] == "initial_state"
            assert {job["id"] for job in snapshot["jobs"]} == {active.id, draining.id}
            assert not source.stream.closed
            assert manager.clear_completed_jobs() == 0
            session.release("draining")
            session.drained(draining)
            assert source.stream.closed
            assert manager.clear_completed_job_ids() == [draining.id]
            assert (await anext(stream))["job_ids"] == [draining.id]
            assert manager.list_jobs() == [active]
            session.release("active")
            session.verify(active, "active")
        finally:
            await stream.aclose()


def test_clear_only_removes_drained_jobs_and_overflow_reconciles(grant_session):
    grant_session.submit(run_async, _clear_overflow).result(timeout=60)


def _targeted_clear():
    with mission_jobs() as session:
        manager = session.manager
        selected = session.submit("selected")
        session.verify(selected, "selected")
        newer = session.submit("newer")
        session.verify(newer, "newer")
        active = session.submit("active", paused=True)
        assert manager.clear_completed_job_ids(set()) == []
        assert manager.clear_completed_job_ids({selected.id, active.id}) == [selected.id]
        assert manager.clear_completed_job_ids({selected.id}) == []
        assert manager.get_job(newer.id) is newer
        assert manager.get_job(active.id) is active
        assert manager.clear_completed_jobs() == 1
        session.release("active")
        session.verify(active, "active")


def test_targeted_clear_preserves_newer_finished_jobs_and_active_jobs(grant_session):
    grant_session.submit(_targeted_clear).result(timeout=60)


def _queued_cancel_and_shutdown():
    with mission_jobs(max_workers=1) as session:
        manager = session.manager
        active = session.submit("active", paused=True)
        active_source = manager._resources[active.id].private["file_source"]
        queued = session.submit("queued")
        queued_source = manager._resources[queued.id].private["file_source"]
        assert queued.status == JobStatus.PENDING
        assert manager.cancel_job(queued.id)
        session.drained(queued)
        assert queued_source.stream.closed
        assert manager.clear_completed_job_ids() == [queued.id]

        pending = session.submit("shutdown-queued")
        pending_source = manager._resources[pending.id].private["file_source"]
        assert pending.status == JobStatus.PENDING
        manager.shutdown()
        session.drained(pending)
        assert pending.status == JobStatus.CANCELLED
        assert pending_source.stream.closed
        assert not active_source.stream.closed
        assert manager.clear_completed_job_ids() == [pending.id]
        session.release("active")
        session.drained(active)
        assert active.status == JobStatus.CANCELLED
        assert active_source.stream.closed
        assert not session.state.list_event_names()
        assert manager.clear_completed_job_ids() == [active.id]
        assert manager._reserved_jobs == manager._retained_capabilities == 0


def test_queued_cancel_and_shutdown_close_real_pinned_inputs(grant_session):
    grant_session.submit(_queued_cancel_and_shutdown).result(timeout=60)
