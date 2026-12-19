"""Cancelled mission jobs cannot be cleared while their pinned files are closing."""

import threading
from time import monotonic, sleep

from services.data_service import DataService
from services.job_manager import JobManager, _JobResources
from services.state_manager import StateManager
from tests.mission_rxte import OBSERVATION, checked_observation
from tests.mission_session import grant, grant_session as grant_session


def _wait(condition):
    deadline = monotonic() + 10
    while not condition():
        assert monotonic() < deadline
        sleep(0.01)


def _cancel_during_native_read_cleanup():
    checked_observation()
    reading, finish_read = threading.Event(), threading.Event()
    closing, finish_close = threading.Event(), threading.Event()
    selected_resource = None

    def observe(frame, event, result):
        if event != "call":
            return
        if frame.f_code is DataService.load_event_list_by_event_count.__code__:
            reading.set()
            assert finish_read.wait(15)
        elif (
            frame.f_code is _JobResources.close.__code__
            and frame.f_locals.get("self") is selected_resource
        ):
            closing.set()
            assert finish_close.wait(15)

    previous = threading.getprofile()
    threading.setprofile(observe)
    state = StateManager()
    manager = JobManager(state, DataService(state), max_workers=1)
    try:
        job = manager.submit_load_job(
            str(OBSERVATION), "rxte-cancelled", use_partial_loading=True,
            partial_mode="event_count", event_start_index=123, event_count=17,
            file_grant=grant(OBSERVATION, "read"),
        )
        assert reading.wait(10)
        selected_resource = manager._resources[job.id]
        source = selected_resource.private["file_source"]
        assert manager.cancel_job(job.id)
        assert manager.clear_completed_job_ids() == []
        assert source.stream.closed is False
        finish_read.set()
        assert closing.wait(10)
        assert source.stream.closed is False
        assert manager.clear_completed_job_ids() == []
        assert manager.get_job(job.id) is job
        assert not state.list_event_names()
        finish_close.set()
        _wait(lambda: manager._retained_capabilities == 0)
        _wait(lambda: manager._reserved_jobs == 0)
        _wait(lambda: job.id not in manager._futures)
        assert source.stream.closed
        assert manager.clear_completed_job_ids() == [job.id]
    finally:
        finish_read.set()
        finish_close.set()
        threading.setprofile(previous)
        manager.shutdown()


def test_native_rxte_job_remains_in_history_until_its_grant_is_closed(grant_session):
    grant_session.submit(_cancel_during_native_read_cleanup).result(timeout=60)
