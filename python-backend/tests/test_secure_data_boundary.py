"""Adversarial coverage for native-grant data and private job resources.

Actual public HTTPS downloads and cancellation are qualified separately via
``python -m tests.check_remote_data_live`` in the backend checkout, keeping
ordinary offline pytest runs independent of archive availability.
"""

from __future__ import annotations

import asyncio
import gzip
import logging
import threading
import time
from contextlib import chdir, contextmanager
from dataclasses import dataclass
from pathlib import Path

import h5py
import numpy as np
import pytest
from astropy.io import fits
from pydantic import ValidationError

import services.data_service as data_service_module
import services.job_manager as job_manager_module
from main import create_app
from models.job import Job
from routes.data_routes import (
    BatchFileSizeRequest,
    BatchLoadEventListRequest,
    LoadEventListRequest,
)
from routes.job_routes import (
    SubmitBatchJobRequest,
    SubmitLoadJobRequest,
)
from services.data_service import DataService
from services.job_manager import JobManager
from services.state_manager import StateManager
from services.utility_helpers import issue_file_grant
from tests.backend_auth import TEST_BACKEND_SESSION_SECRET
from tests.file_grants import rename_pinned
from tests.mission_session import grant_session as grant_session


def _grant(path: Path) -> str:
    return issue_file_grant(str(path), access="read").grant


def test_request_models_require_exact_grants_pairs_bounds_and_no_extras() -> None:
    with pytest.raises(ValidationError, match="file_grant"):
        LoadEventListRequest(file_path="/selected/events.evt", name="events")
    with pytest.raises(ValidationError, match="rmf_file and rmf_grant"):
        LoadEventListRequest(
            file_path="/selected/events.evt",
            file_grant="grant",
            name="events",
            rmf_file="/selected/cal.rmf",
        )
    with pytest.raises(ValidationError, match="extra_forbidden"):
        LoadEventListRequest(
            file_path="/selected/events.evt",
            file_grant="grant",
            name="events",
            surprise=True,
        )
    with pytest.raises(ValidationError, match="extra_forbidden"):
        LoadEventListRequest(
            file_path="/selected/events.evt",
            file_grant="grant",
            name="events",
            _file_source="forged-internal-capability",
        )
    with pytest.raises(ValidationError):
        LoadEventListRequest(
            file_path="/selected/events.evt",
            file_grant="grant",
            name="events",
            high_precision="false",
        )
    with pytest.raises(ValidationError):
        LoadEventListRequest(
            file_path="/selected/events.evt",
            file_grant="grant",
            name="/private/events",
        )
    with pytest.raises(ValidationError):
        BatchLoadEventListRequest(
            files=[
                {
                    "file_path": f"/selected/{index}.evt",
                    "file_grant": "grant",
                    "name": f"events-{index}",
                }
                for index in range(33)
            ]
        )
    BatchFileSizeRequest(
        files=[{"file_path": "/selected/events.evt", "file_grant": "grant"}]
    )
    with pytest.raises(ValidationError, match="shared_rmf"):
        SubmitBatchJobRequest(
            files=[
                {
                    "file_path": "/selected/events.evt",
                    "file_grant": "grant",
                    "name": "events",
                }
            ],
            shared_rmf_file="/selected/cal.rmf",
        )


def test_every_local_route_is_grant_shaped_and_legacy_save_is_absent() -> None:
    app = create_app(session_secret=TEST_BACKEND_SESSION_SECRET)
    route_paths = {
        (method, route.path)
        for route in app.routes
        for method in getattr(route, "methods", set())
    }
    assert ("POST", "/api/data/save") not in route_paths
    assert not hasattr(DataService, "save_event_list")
    assert {"file_path", "file_grant"} <= set(LoadEventListRequest.model_fields)
    assert {"files"} <= set(BatchFileSizeRequest.model_fields)
    assert {"file_path", "file_grant"} <= set(SubmitLoadJobRequest.model_fields)


def _write_measured_hdf5(path, start=0, count=2):
    from tests.mission_rxte import observed_window

    events = observed_window()
    selected = events.apply_mask(slice(start, start + count))
    assert len(selected.time) == count
    selected.write(str(path), fmt="hdf5")
    return selected


def _write_nustar_det3_excerpt(path, start=0, count=32):
    from tests.mission_nustar import observation_path, reference_events

    original_path = observation_path("A")
    measured = reference_events("A")
    with fits.open(original_path, memmap=False) as hdus:
        table = hdus["EVENTS"]
        indices = np.flatnonzero(table.data["DET_ID"] == 3)[start:start + count]
        assert len(indices) == count
        pi = table.data["PI"][indices].copy()
        np.testing.assert_array_equal(pi, measured.pi[indices])
        table.data = table.data[indices].copy()
        hdus.writeto(path, checksum=True)
    return pi


def test_hdf5_load_uses_h5py_over_anonymous_spool_not_selected_path(tmp_path, grant_session):
    grant_session.submit(_anonymous_hdf5, tmp_path).result(timeout=60)


def _anonymous_hdf5(tmp_path):
    import sys

    selected = tmp_path / "events.hdf5"
    with chdir(tmp_path):
        measured = _write_measured_hdf5(selected)
    seen = []

    def observe(frame, event, result):
        if event == "call" and frame.f_code is h5py.File.__init__.__code__:
            source = frame.f_locals["name"]
            seen.append(source)
            assert not isinstance(source, (str, bytes, Path))

    state = StateManager()
    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        result = DataService(state).load_event_list(str(selected), "events", fmt="hdf5", file_grant=_grant(selected))
    finally:
        sys.setprofile(previous)
    assert result["success"], result
    assert seen
    np.testing.assert_array_equal(state.get_event_data("events").time, measured.time)
    np.testing.assert_array_equal(state.get_event_data("events").pi, measured.pi)


def test_path_swap_after_grant_open_cannot_redirect_hdf5_read(tmp_path, grant_session):
    grant_session.submit(_hdf5_path_swap, tmp_path).result(timeout=60)


def _hdf5_path_swap(tmp_path):
    import sys

    selected = tmp_path / "selected.hdf5"
    original = tmp_path / "original.hdf5"
    alternate = tmp_path / "alternate.hdf5"
    with chdir(tmp_path):
        measured = _write_measured_hdf5(selected)
        different = _write_measured_hdf5(alternate, start=100)
    assert not np.array_equal(measured.time, different.time)
    grant = _grant(selected)
    swapped = False

    def observe(frame, event, result):
        nonlocal swapped
        if event == "call" and frame.f_code is data_service_module._spooled_copy.__wrapped__.__code__ and not swapped:
            swapped = True
            if rename_pinned(selected, original):
                alternate.rename(selected)

    state = StateManager()
    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        result = DataService(state).load_event_list(str(selected), "events", fmt="hdf5", file_grant=grant)
    finally:
        sys.setprofile(previous)
    assert swapped and result["success"], result
    np.testing.assert_array_equal(state.get_event_data("events").time, measured.time)
    np.testing.assert_array_equal(state.get_event_data("events").pi, measured.pi)


def test_native_open_failure_does_not_expose_selected_path(tmp_path, grant_session):
    grant_session.submit(_native_open_failure, tmp_path).result(timeout=60)


def _native_open_failure(tmp_path):
    selected = tmp_path / "private-selected-events.hdf5"
    moved = tmp_path / "moved.hdf5"
    with chdir(tmp_path):
        _write_measured_hdf5(selected)
    grant = _grant(selected)
    selected.rename(moved)
    with pytest.raises(PermissionError) as raised:
        DataService(StateManager()).load_event_list(str(selected), "events", fmt="hdf5", file_grant=grant)
    assert str(selected) not in str(raised.value)


def test_rmf_swap_after_grant_open_cannot_redirect_calibration(tmp_path, grant_session):
    grant_session.submit(_rmf_path_swap, tmp_path).result(timeout=60)


def _rmf_path_swap(tmp_path):
    import shutil
    import sys
    from tests.test_mission_response import RESPONSE, checked_bounds
    from tests.mission_rxte import OBSERVATION, checked_observation

    events = tmp_path / "events.evt"
    rmf = tmp_path / "selected.rmf"
    original_rmf = tmp_path / "original.rmf"
    pi = _write_nustar_det3_excerpt(events)
    _, lower, upper = checked_bounds()
    checked_observation()
    shutil.copyfile(RESPONSE, rmf)
    event_grant, rmf_grant = _grant(events), _grant(rmf)
    swapped = False

    def observe(frame, event, result):
        nonlocal swapped
        if event != "call" or frame.f_code is not data_service_module._spooled_copy.__wrapped__.__code__:
            return
        source = frame.f_locals["source"]
        if source.path == rmf.resolve() and not swapped:
            swapped = True
            if rename_pinned(rmf, original_rmf):
                # Deliberately replace with actual unrelated observation bytes.
                shutil.copyfile(OBSERVATION, rmf)

    state = StateManager()
    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        result = DataService(state).load_event_list(str(events), "events", fmt="ogip", rmf_file=str(rmf), file_grant=event_grant, rmf_grant=rmf_grant)
    finally:
        sys.setprofile(previous)
    assert swapped and result["success"], result
    np.testing.assert_array_equal(state.get_event_data("events").pi, pi)
    np.testing.assert_allclose(state.get_event_data("events").energy, ((lower.astype(float) + upper) / 2)[pi], rtol=2e-15, atol=1e-14)


def test_batch_rejects_one_bad_grant_before_any_load(tmp_path, grant_session):
    grant_session.submit(_batch_bad_grant, tmp_path).result(timeout=60)


def _batch_bad_grant(tmp_path):
    import sys

    first, second = tmp_path / "first.hdf5", tmp_path / "second.hdf5"
    with chdir(tmp_path):
        _write_measured_hdf5(first)
        _write_measured_hdf5(second, start=50)
    service = DataService(StateManager())
    calls = []

    def observe(frame, event, result):
        if event == "call" and frame.f_code is DataService.load_event_list.__code__:
            calls.append(True)

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        with pytest.raises(PermissionError):
            service.load_batch_event_lists([
                {"file_path": str(first), "file_grant": _grant(first), "name": "first"},
                {"file_path": str(second), "file_grant": _grant(first), "name": "second"},
            ])
    finally:
        sys.setprofile(previous)
    assert not calls
    assert service.state.list_event_names() == []


def test_shared_rmf_batch_is_serialized_to_avoid_seek_races(tmp_path, grant_session):
    grant_session.submit(_shared_rmf_batch, tmp_path).result(timeout=90)


def _shared_rmf_batch(tmp_path):
    import sys
    from tests.test_mission_response import RESPONSE, checked_bounds

    files = []
    measured = {}
    _, lower, upper = checked_bounds()
    for index in range(3):
        path = tmp_path / f"events-{index}.evt"
        name = f"events-{index}"
        measured[name] = _write_nustar_det3_excerpt(path, start=32*index)
        files.append({"file_path": str(path), "file_grant": _grant(path), "name": name})
    lock = threading.Lock()
    active = maximum_active = calls = 0

    def observe(frame, event, result):
        nonlocal active, maximum_active, calls
        if frame.f_code is DataService.load_event_list.__code__:
            with lock:
                if event == "call":
                    active += 1
                    calls += 1
                    maximum_active = max(maximum_active, active)
                elif event == "return":
                    active -= 1

    state = StateManager()
    old_thread, old_main = threading.getprofile(), sys.getprofile()
    try:
        threading.setprofile(observe)
        sys.setprofile(observe)
        result = DataService(state).load_batch_event_lists(files, shared_rmf_file=str(RESPONSE), shared_rmf_grant=_grant(RESPONSE), max_workers=3)
    finally:
        sys.setprofile(old_main)
        threading.setprofile(old_thread)
    assert result["success"], result
    assert result["data"]["summary"]["workers_used"] == 1
    assert maximum_active == 1 and calls == 3 and active == 0
    for name, pi in measured.items():
        actual = state.get_event_data(name)
        np.testing.assert_array_equal(actual.pi, pi)
        np.testing.assert_allclose(actual.energy, ((lower.astype(float) + upper) / 2)[pi], rtol=2e-15, atol=1e-14)


@contextmanager
def _held_job_manager(code, *, phase="call"):
    """Pause one real worker at a production code boundary by observing it."""
    started, release = threading.Event(), threading.Event()
    state = StateManager()
    manager = JobManager(state, DataService(state), max_workers=1)
    observed = []

    def observe(frame, event, result):
        if frame.f_code is code and event == phase and not started.is_set():
            observed.append(frame)
            if event == "return":
                observed.append(result)
            started.set()
            if not release.wait(30):
                raise TimeoutError("Test did not release its real worker")

    previous = threading.getprofile()
    try:
        threading.setprofile(observe)
        yield manager, state, started, release, observed
    finally:
        release.set()
        manager.shutdown()
        manager._executor.shutdown(wait=True, cancel_futures=True)
        threading.setprofile(previous)
        observed.clear()


def _await_cleanup(manager, job):
    deadline = time.monotonic() + 30
    while job.id in manager._resources or job.id in manager._futures:
        assert time.monotonic() < deadline, "Real worker never released its input capabilities"
        time.sleep(0.01)


def _job_file(directory, name, *, start=0, corrupt=False):
    path = directory / (name + ".hdf5")
    with chdir(directory):
        measured = _write_measured_hdf5(path, start=start)
    if corrupt:
        # Truncate genuine HDF5 derived from measured RXTE photons.
        with path.open("r+b") as stream:
            stream.truncate(7)
    return path, measured


def _submit_file(manager, path, name):
    return manager.submit_load_job(str(path), name, fmt="hdf5", file_grant=_grant(path))


def test_schedule_keeps_running_cancelled_job_owned_until_callback(tmp_path, grant_session):
    grant_session.submit(_actual_submitting_race, tmp_path).result(timeout=60)


def _actual_submitting_race(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    path, _ = _job_file(tmp_path, "selected")
    submitting, finish_submit = threading.Event(), threading.Event()
    worker_started, finish_worker = threading.Event(), threading.Event()
    state = StateManager()
    manager = JobManager(state, DataService(state), max_workers=1)
    observed = []
    submitted = []

    def observe(frame, event, result):
        if frame.f_code is JobManager._execute_load_job.__code__ and event == "call":
            worker_started.set()
            assert finish_worker.wait(30)
        if frame.f_code is ThreadPoolExecutor.submit.__code__ and event == "return" and frame.f_locals["self"] is manager._executor:
            assert worker_started.wait(30)
            observed.append(result)
            submitting.set()
            assert finish_submit.wait(30)

    previous = threading.getprofile()
    submit = threading.Thread(target=lambda: submitted.append(_submit_file(manager, path, "events")))
    try:
        threading.setprofile(observe)
        submit.start()
        assert submitting.wait(30)
        job, = manager.list_jobs()
        source = manager._resources[job.id].private["file_source"]
        assert manager._futures[job.id] is job_manager_module._SUBMITTING
        assert job.status.value == "pending"
        assert manager.cancel_job(job.id)
        assert manager.clear_completed_jobs() == 0
        assert manager.get_job(job.id) is job
        assert not source.stream.closed
        finish_submit.set()
        submit.join(30)
        assert not submit.is_alive() and submitted == [job]
        assert job.status.value == "cancelled" and observed[0].running()
        assert not source.stream.closed
        finish_worker.set()
        _await_cleanup(manager, job)
        assert source.stream.closed
        assert manager._reserved_jobs == manager._retained_capabilities == 0
        event_types = [update["type"] for update in manager._update_queue.queue]
        assert event_types.count("job_created") == 1
        assert "job_completed" not in event_types and "job_failed" not in event_types
    finally:
        finish_submit.set()
        finish_worker.set()
        submit.join(30)
        manager.shutdown()
        manager._executor.shutdown(wait=True, cancel_futures=True)
        threading.setprofile(previous)


def test_schedule_rolls_back_resources_when_executor_submit_fails(tmp_path, grant_session):
    grant_session.submit(_executor_rejects, tmp_path).result(timeout=60)


def _executor_rejects(tmp_path):
    path, _ = _job_file(tmp_path, "selected")
    state = StateManager()
    manager = JobManager(state, DataService(state), max_workers=1)
    manager._executor.shutdown(wait=True, cancel_futures=True)
    try:
        # The real executor refuses a submission after its own shutdown while
        # the manager is still accepting work, exercising resource rollback.
        with pytest.raises(RuntimeError, match="cannot schedule new futures after shutdown"):
            _submit_file(manager, path, "events")
        assert manager._jobs == manager._resources == manager._futures == {}
        assert manager._created_job_ids == set()
        assert manager._reserved_jobs == manager._retained_capabilities == 0
        assert manager._update_queue.empty()
    finally:
        manager.shutdown()


def test_queued_job_pins_before_return_redacts_and_cleans_after_success(tmp_path, grant_session):
    grant_session.submit(_queued_job_pins, tmp_path).result(timeout=60)


def _queued_job_pins(tmp_path):
    blocker, _ = _job_file(tmp_path, "blocker")
    selected, measured = _job_file(tmp_path, "selected")
    alternate, different = _job_file(tmp_path, "alternate", start=100)
    assert not np.array_equal(measured.time, different.time)
    original = tmp_path / "original.hdf5"
    with _held_job_manager(JobManager._execute_load_job.__code__) as (manager, state, started, release, _):
        first = _submit_file(manager, blocker, "blocker")
        assert started.wait(30)
        job = _submit_file(manager, selected, "events")
        assert job.status.value == "pending"
        assert "params" not in job.to_dict() and str(selected) not in repr(job.to_dict())
        assert job.id in manager._resources
        if rename_pinned(selected, original):
            alternate.rename(selected)
        release.set()
        _await_cleanup(manager, first)
        _await_cleanup(manager, job)
        assert job.status.value == "completed"
        np.testing.assert_array_equal(state.get_event_data("events").time, measured.time)
        np.testing.assert_array_equal(state.get_event_data("events").pi, measured.pi)
        assert str(selected) not in repr(job.to_dict())


def test_pending_job_cancel_closes_private_descriptor_and_redacts_updates(tmp_path, grant_session):
    grant_session.submit(_queued_cancel, tmp_path, False).result(timeout=60)


def _queued_cancel(tmp_path, shutdown):
    blocker, _ = _job_file(tmp_path, "blocker")
    selected, _ = _job_file(tmp_path, "selected")
    with _held_job_manager(JobManager._execute_load_job.__code__) as (manager, state, started, release, _):
        first = _submit_file(manager, blocker, "blocker")
        assert started.wait(30)
        job = _submit_file(manager, selected, "events")
        assert job.status.value == "pending"
        source = manager._resources[job.id].private["file_source"]
        if shutdown:
            manager.shutdown()
        else:
            assert manager.cancel_job(job.id)
        _await_cleanup(manager, job)
        assert job.status.value == "cancelled"
        assert source.stream.closed and not state.has_event_data("events")
        updates = list(manager._update_queue.queue)
        assert "job_failed" not in {update["type"] for update in updates}
        assert str(selected) not in repr(updates) and "file_grant" not in repr(updates)
        release.set()
        _await_cleanup(manager, first)


def test_running_job_cancel_defers_close_until_worker_exits(tmp_path, grant_session):
    grant_session.submit(_running_cancel, tmp_path, False).result(timeout=60)


def _running_cancel(tmp_path, shutdown):
    selected, _ = _job_file(tmp_path, "selected")
    with _held_job_manager(DataService.load_event_list.__code__) as (manager, state, started, release, _):
        job = _submit_file(manager, selected, "events")
        assert started.wait(30) and job.status.value == "running"
        source = manager._resources[job.id].private["file_source"]
        if shutdown:
            manager.shutdown()
        else:
            assert manager.cancel_job(job.id)
        assert not source.stream.closed
        assert manager.clear_completed_jobs() == 0
        assert manager.get_job(job.id) is job
        release.set()
        _await_cleanup(manager, job)
        assert job.status.value == "cancelled" and source.stream.closed
        assert not state.has_event_data("events")


def test_url_job_failure_redacts_url_and_cleans_pinned_rmf(tmp_path, grant_session):
    grant_session.submit(_url_job_failure, tmp_path).result(timeout=60)


def _url_job_failure(tmp_path):
    from tests.test_mission_response import RESPONSE, checked_bounds

    checked_bounds()
    supplied_url = "https://127.0.0.1/events.evt?private=query"
    with _held_job_manager(DataService.load_event_list_from_url.__code__) as (manager, state, started, release, _):
        job = manager.submit_url_load_job(supplied_url, "events", rmf_file=str(RESPONSE), rmf_grant=_grant(RESPONSE))
        assert started.wait(30)
        source = manager._resources[job.id].private["rmf_source"]
        assert supplied_url not in repr(job.to_dict())
        release.set()
        _await_cleanup(manager, job)
        public = job.to_dict()
        assert job.status.value == "failed"
        assert public["error"] in {"The background job could not be completed", "The remote event source could not be loaded"}
        assert supplied_url not in repr(public) and str(RESPONSE) not in repr(public)
        assert source.stream.closed and not state.has_event_data("events")


def test_batch_job_pins_all_inputs_before_return_and_cleans_on_failure(tmp_path, grant_session):
    grant_session.submit(_batch_job_failure, tmp_path).result(timeout=60)


def _batch_job_failure(tmp_path):
    paths = [_job_file(tmp_path, name, start=i*50, corrupt=True)[0] for i, name in enumerate(("first", "second"))]
    with _held_job_manager(JobManager._execute_batch_load_job.__code__) as (manager, state, started, release, _):
        job = manager.submit_batch_load_job([dict(file_path=str(path), file_grant=_grant(path), name=f"events-{i}", fmt="hdf5") for i, path in enumerate(paths)], use_same_settings=False)
        assert started.wait(30)
        sources = list(manager._resources[job.id].private["file_sources"])
        assert len(sources) == 2 and all(not source.stream.closed for source in sources)
        assert all(str(path) not in repr(job.to_dict()) for path in paths)
        release.set()
        _await_cleanup(manager, job)
        assert job.status.value == "failed"
        assert all(source.stream.closed for source in sources)
        assert all(str(path) not in repr(job.to_dict()) for path in paths)
        assert not state.list_event_names()


def test_shutdown_cancels_pending_job_and_closes_capabilities(tmp_path, grant_session):
    grant_session.submit(_queued_cancel, tmp_path, True).result(timeout=60)


def test_shutdown_marks_running_job_cancelled_and_cleans_after_worker_exit(tmp_path, grant_session):
    grant_session.submit(_running_cancel, tmp_path, True).result(timeout=60)


def test_job_public_result_recursively_drops_capability_fields() -> None:
    from tests.mission_rxte import observed_window
    measured = observed_window()
    bounds = [float(measured.time[0]), float(measured.time[-1])]
    job = Job(
        result={
            "n_events": len(measured.time),
            "time_range": bounds,
            "notes": "opened /private/source.evt with token=secret",
            "message": "https://user:secret@example.test/file?token=x",
            "stingray_warnings": ["unclosed /private/source.evt"],
            "nested": {
                "source_url": "https://user:secret@example.test/file?token=x",
                "file_path": "/private/file",
            },
        }
    )
    job.fail("do not expose /private/file or https://example.test/?token=x")

    public = job.to_dict()
    assert "params" not in public
    assert public["result"] == {
        "event_count": len(measured.time),
        "time_start": bounds[0],
        "time_end": bounds[1],
        "warnings": ["The scientific reader reported warnings"],
    }
    assert public["error"] == "The background job could not be completed"
    assert public["progress_message"] == "Failed"
    assert "/private/file" not in repr(public)
    assert "token=secret" not in repr(public)


def test_scientific_failures_do_not_expose_native_or_private_paths(tmp_path, grant_session):
    grant_session.submit(_corrupt_file_redaction, tmp_path).result(timeout=60)


def _corrupt_file_redaction(tmp_path):
    selected, _ = _job_file(tmp_path, "private-secret-events", corrupt=True)
    result = DataService(StateManager()).load_event_list(
        str(selected), "events", fmt="hdf5", file_grant=_grant(selected)
    )

    assert result["success"] is False
    assert result["error"] == "event_read_failed"
    assert str(selected) not in repr(result)
    assert "stingray-input-" not in repr(result)


def test_remote_policy_failures_do_not_expose_any_url() -> None:
    # The real HTTPS policy rejects this literal private endpoint before
    # any network connection. The test query is intentionally innocuous.
    supplied = "https://127.0.0.1/private/events.evt?qualification=private"
    service = DataService(StateManager())
    result = service.load_event_list_from_url(supplied, "events")

    async def collect_events():
        return [event async for event in service.load_event_list_from_url_stream(supplied, "streamed")]

    streamed = asyncio.run(collect_events())
    assert not result["success"]
    assert "https://" not in repr(result) and supplied not in repr(result)
    assert streamed[-1]["type"] == "error"
    assert "https://" not in repr(streamed) and supplied not in repr(streamed)


def test_job_submission_route_redacts_native_failure(tmp_path, grant_session):
    from tests.mission_session import run_async
    grant_session.submit(run_async, _native_route_refusal, tmp_path, "job").result(timeout=60)


def test_data_route_maps_native_failure_to_sanitized_envelope(tmp_path, grant_session):
    from tests.mission_session import run_async
    grant_session.submit(run_async, _native_route_refusal, tmp_path, "data").result(timeout=60)


async def _native_route_refusal(tmp_path, kind):
    import io
    from tests.test_process_jobs import _client
    from tests.test_workspace_workflow import _empty_app

    selected, _ = _job_file(tmp_path, "private-selected-events")
    grant = _grant(selected)
    selected.rename(tmp_path / "moved.hdf5")
    app = _empty_app()
    manager = app.state.job_manager = JobManager(app.state.state_manager, DataService(app.state.state_manager), max_workers=1)
    logs = io.StringIO()
    handler = logging.StreamHandler(logs)
    handler.setLevel(logging.ERROR)
    logging.getLogger().addHandler(handler)
    try:
        async with await _client(app) as client:
            response = await client.post("/api/jobs/submit-load" if kind == "job" else "/api/data/load", json={"file_path": str(selected), "file_grant": grant, "name": "events", "fmt": "hdf5"})
            assert response.status_code == 200
            body = response.json()
        assert not body["success"]
        assert body["error"] == ("job_submission_rejected" if kind == "job" else "data_input_rejected")
        assert str(selected) not in repr(body) and grant not in repr(body)
        assert str(selected) not in logs.getvalue() and grant not in logs.getvalue()
        assert not manager._resources and not app.state.state_manager.list_event_names()
    finally:
        logging.getLogger().removeHandler(handler)
        manager.shutdown()


def test_batch_stream_maps_bad_grant_to_sanitized_error(tmp_path, grant_session):
    from tests.mission_session import run_async
    grant_session.submit(run_async, _bad_batch_stream_grant, tmp_path).result(timeout=60)


async def _bad_batch_stream_grant(tmp_path):
    selected, _ = _job_file(tmp_path, "private-events")
    other, _ = _job_file(tmp_path, "other", start=50)
    mismatched = _grant(other)
    service = DataService(StateManager())
    events = [event async for event in service.load_batch_event_lists_stream([dict(file_path=str(selected), file_grant=mismatched, name="events", fmt="hdf5")], use_same_settings=False)]
    assert events == [{"type": "error", "error": "The selected batch could not be admitted or loaded"}]
    assert str(selected) not in repr(events) and mismatched not in repr(events)


def test_batch_stream_emits_each_file_before_the_slowest_worker_finishes(tmp_path, grant_session):
    from tests.mission_session import run_async
    grant_session.submit(run_async, _actual_batch_stream, tmp_path, False).result(timeout=60)


def test_batch_stream_cancellation_drains_worker_before_closing_sources(tmp_path, grant_session):
    from tests.mission_session import run_async
    grant_session.submit(run_async, _actual_batch_stream, tmp_path, True).result(timeout=60)


async def _actual_batch_stream(tmp_path, cancel):
    paths = [_job_file(tmp_path, "source-" + name, start=i*50)[0] for i, name in enumerate(("a", "b"))]
    state = StateManager()
    service = DataService(state)
    a_finished, b_started, release_b, cancellation_seen = (threading.Event() for _ in range(4))
    sources = {}
    during_cancel = []

    def observe(frame, event, result):
        if frame.f_code is not DataService.load_event_list.__code__:
            return
        name = frame.f_locals["name"]
        if event == "call":
            sources[name] = frame.f_locals["_file_source"]
            if name == "b":
                b_started.set()
                if cancel:
                    check = frame.f_locals["_cancellation_check"]
                    deadline = time.monotonic() + 30
                    while not check():
                        assert time.monotonic() < deadline
                        time.sleep(0.005)
                    during_cancel.append([source.stream.closed for source in sources.values()])
                    cancellation_seen.set()
                assert release_b.wait(30)
        elif event == "return" and name == "a":
            assert result["success"]
            a_finished.set()

    previous = threading.getprofile()
    try:
        threading.setprofile(observe)
        stream = service.load_batch_event_lists_stream([dict(file_path=str(path), file_grant=_grant(path), name=name, fmt="hdf5") for path, name in zip(paths, ("a", "b"))], use_same_settings=False, max_workers=2)
        first = await asyncio.wait_for(anext(stream), 30)
        assert a_finished.is_set() and await asyncio.to_thread(b_started.wait, 30)
        assert first["type"] == "file_complete" and first["name"] == "a" and first["success"]
        assert first["completed"] == 1 and first["total"] == 2 and first["data"]["n_events"] == 2
        assert all(not source.stream.closed for source in sources.values())
        if cancel:
            pending = asyncio.create_task(anext(stream))
            await asyncio.sleep(0)
            pending.cancel()
            assert await asyncio.to_thread(cancellation_seen.wait, 30)
            assert during_cancel == [[False, False]]
            release_b.set()
            with pytest.raises(asyncio.CancelledError):
                await pending
        else:
            release_b.set()
            remaining = [event async for event in stream]
            assert [event["type"] for event in remaining] == ["file_complete", "complete"]
            assert remaining[0]["name"] == "b" and remaining[-1]["total_events"] == 4
    finally:
        release_b.set()
        threading.setprofile(previous)
    assert all(source.stream.closed for source in sources.values())
    assert state.has_event_data("a") and state.has_event_data("b") is (not cancel)


def test_job_capability_budget_rejects_before_pinning_and_releases(tmp_path, grant_session):
    grant_session.submit(_actual_capability_budget, tmp_path).result(timeout=60)


def _actual_capability_budget(tmp_path):
    import sys

    first, _ = _job_file(tmp_path, "first")
    second, _ = _job_file(tmp_path, "second", start=50)
    grant = _grant(first)
    # Hold the real maximum number of pinned descriptors without reading or
    # fabricating data. Repeated selections of the measured input carry distinct
    # analysis names and each has a real native file descriptor.
    count = job_manager_module.MAX_RETAINED_CAPABILITIES
    files = [dict(file_path=str(first), file_grant=grant, name=f"source-{i}", fmt="hdf5") for i in range(count)]
    with _held_job_manager(JobManager._execute_batch_load_job.__code__) as (manager, state, started, release, _):
        first_job = manager.submit_batch_load_job(files, use_same_settings=False)
        assert started.wait(30)
        sources = manager._resources[first_job.id].private["file_sources"]
        assert len(sources) == count and all(not source.stream.closed for source in sources)
        before_pin = []
        def observe(frame, event, result):
            if event == "call" and frame.f_code is JobManager._pin_read.__code__:
                before_pin.append(True)
        previous = sys.getprofile()
        try:
            sys.setprofile(observe)
            with pytest.raises(RuntimeError, match="capacity"):
                _submit_file(manager, second, "second")
        finally:
            sys.setprofile(previous)
        assert not before_pin and manager._reserved_jobs == 1 and manager._retained_capabilities == count
        assert manager.cancel_job(first_job.id)
        release.set()
        _await_cleanup(manager, first_job)
        assert manager._reserved_jobs == manager._retained_capabilities == 0
        assert all(source.stream.closed for source in sources)
        second_job = _submit_file(manager, second, "second")
        _await_cleanup(manager, second_job)
        assert second_job.status.value == "completed" and state.has_event_data("second")


def test_job_reservation_released_when_grant_pin_fails(tmp_path, grant_session):
    grant_session.submit(_reservation_bad_grant, tmp_path).result(timeout=60)


def _reservation_bad_grant(tmp_path):
    selected, _ = _job_file(tmp_path, "selected")
    other, _ = _job_file(tmp_path, "other", start=50)
    state = StateManager()
    manager = JobManager(state, DataService(state), max_workers=1)
    try:
        with pytest.raises(PermissionError):
            manager.submit_load_job(str(selected), "events", fmt="hdf5", file_grant=_grant(other))
        assert manager._reserved_jobs == manager._retained_capabilities == 0
        assert manager._jobs == manager._resources == {}
    finally:
        manager.shutdown()


def test_cancel_wins_against_inflight_completion(tmp_path, grant_session):
    grant_session.submit(_cancel_actual_completion, tmp_path).result(timeout=60)


def _cancel_actual_completion(tmp_path):
    selected, measured = _job_file(tmp_path, "selected")
    with _held_job_manager(DataService.load_event_list.__code__, phase="return") as (manager, state, started, release, observed):
        job = _submit_file(manager, selected, "events")
        assert started.wait(30)
        assert observed[1]["success"]
        np.testing.assert_array_equal(state.get_event_data("events").time, measured.time)
        source = manager._resources[job.id].private["file_source"]
        assert manager.cancel_job(job.id)
        assert not source.stream.closed
        release.set()
        _await_cleanup(manager, job)
        assert job.status.value == "cancelled" and source.stream.closed
        assert "job_completed" not in {update["type"] for update in manager._update_queue.queue}


def test_batch_size_reports_exact_bytes_in_selection_order(tmp_path, grant_session):
    grant_session.submit(_actual_file_sizes, tmp_path).result(timeout=60)


def _actual_file_sizes(tmp_path):
    from tests.mission_nicer import OBSERVATION, checked_observation
    checked_observation()
    first = tmp_path / "small.evt"
    second = tmp_path / "events.evt.gz"
    first.write_bytes(gzip.decompress(OBSERVATION.read_bytes()))
    second.write_bytes(OBSERVATION.read_bytes())
    paths = [second, first]
    result = DataService(StateManager()).check_batch_file_size(
        [{"file_path": str(path), "file_grant": _grant(path)} for path in paths]
    )
    assert result["success"]
    sizes = [path.stat().st_size for path in paths]
    entries = result["data"]["files"]
    assert [row["file_name"] for row in entries] == [path.name for path in paths]
    assert [row["size_mb"] for row in entries] == [
        round(size / 1024**2, 1) for size in sizes
    ]
    assert [row["size_bytes"] for row in entries] == sizes


@dataclass(frozen=True)
class _MeasuredClock:
    time: np.ndarray
    pi: np.ndarray
    gti: np.ndarray
    dt: float
    mjdref: np.longdouble
    bounds: np.ndarray
    window: tuple[float, float]


def _write_slice_observation(path: Path, *, with_gti=True, large=False):
    """Re-encode actual NICER measured photons on a nearby integer-day epoch."""
    from tests.mission_nicer import OBSERVATION, checked_observation

    if large:
        from tests.test_io_utility_service import NICER_TUTORIAL, tutorial_rows
        if not NICER_TUTORIAL.is_file():
            pytest.skip("Optional verified NICER spectral timing tutorial observation unavailable")
        source = tutorial_rows(524288)
        time, pi, gtis = source.time, source.pi, source.gti
        base = int(time[0] // 86400) * 86400
        with fits.open(NICER_TUTORIAL, memmap=True) as original:
            h = original["EVENTS"].header
            mjd_integer = int(h["MJDREFI"]) + base // 86400
            mjd_fraction = h["MJDREFF"]
        dt = float(source.dt)
        system, reference = source.timesys.upper(), source.timeref.upper()
        bounds = np.asarray([time[0], time[-1]], dtype=np.longdouble)
        gtis = np.column_stack([np.maximum(gtis[:, 0], bounds[0]), np.minimum(gtis[:, 1], bounds[1])])
        gtis = gtis[gtis[:, 0] < gtis[:, 1]]
        obsid = "1200120106"
    else:
        time, pi, _, gtis = checked_observation()
        base = int(time[0] // 86400) * 86400
        with fits.open(OBSERVATION, memmap=False) as original:
            h = original["EVENTS"].header
            mjd_integer = int(h["MJDREFI"]) + base // 86400
            mjd_fraction = h["MJDREFF"]
            dt = h["TIMEDEL"]
            system, reference = h["TIMESYS"], h["TIMEREF"]
            bounds = np.array([h["TSTART"], h["TSTOP"]], dtype=np.longdouble) + h["TIMEZERO"]
            obsid = h["OBS_ID"]
    # Already centred measured photon times; TIMEPIXR=0.5 avoids applying a
    # second half-bin shift. The binary64 FITS column is in a nearby epoch.
    time = np.asarray(time - base, dtype=float)
    gtis = np.asarray(gtis - base, dtype=float)
    bounds = np.asarray(bounds - base, dtype=float)
    longest = gtis[np.argmax(np.diff(gtis, axis=1))]
    window = (float(longest[0] + 1), float(min(longest[1], longest[0] + 33)))
    assert np.any((time >= window[0]) & (time < window[1]))
    events = fits.BinTableHDU.from_columns([
        fits.Column(name="TIME", format="D", unit="s", array=time),
        fits.Column(name="PI", format="J", array=pi),
    ], name="EVENTS")
    events.header.update(
        TELESCOP="NICER", INSTRUME="XTI", OBS_ID=obsid,
        MJDREFI=mjd_integer, MJDREFF=mjd_fraction, TIMESYS=system,
        TIMEREF=reference, TIMEUNIT="s", TIMEDEL=dt, TIMEPIXR=0.5,
        TIMEZERO=0.0, TSTART=bounds[0], TSTOP=bounds[1],
    )
    primary = fits.PrimaryHDU()
    primary.header.update(TELESCOP="NICER", INSTRUME="XTI", OBS_ID=obsid)
    hdus = [primary, events]
    if with_gti:
        gti = fits.BinTableHDU.from_columns([
            fits.Column(name="START", format="D", unit="s", array=gtis[:, 0]),
            fits.Column(name="STOP", format="D", unit="s", array=gtis[:, 1]),
        ], name="GTI")
        gti.header.update(TIMEUNIT="s", TIMEZERO=0.0)
        hdus.append(gti)
    fits.HDUList(hdus).writeto(path, checksum=True)
    # Keep the original fractional-day word when moving the integer epoch.
    # The independent oracle must decode the two actual persisted FITS
    # cards at native precision, rather than pre-summing the epoch in float64.
    with fits.open(path, memmap=False) as written:
        header = written["EVENTS"].header
        assert header["MJDREFI"] == mjd_integer
        assert header["MJDREFF"] == mjd_fraction
        mjdref = np.longdouble(header["MJDREFI"]) + np.longdouble(header["MJDREFF"])
    return _MeasuredClock(time, pi, gtis, dt, mjdref, bounds, window)


def _close_time(actual, expected):
    expected = np.asarray(expected)
    # Binary64 encoding and unit conversion are compared within a few ULPs
    # at the largest returned coordinate; the tolerance is below a NICER tick.
    atol = 4 * np.spacing(float(np.max(np.abs(expected), initial=1.0)))
    np.testing.assert_allclose(actual, expected, rtol=0, atol=atol)


def _clip(gtis, start, stop):
    return np.array([[max(lo, start), min(hi, stop)] for lo, hi in gtis if lo < stop and start < hi]).reshape(-1, 2)


def _selection(measured, mode, start=None, stop=None):
    if mode == "full":
        return slice(None)
    if mode == "index":
        return slice(65534, 65637)
    if start is None:
        start, stop = measured.window
    return (measured.time >= start) & (measured.time < stop)


def _load_observation_slice(service, path, measured, mode, **kwargs):
    params = dict(file_path=str(path), file_grant=_grant(path), name="selected", notes="slice test", **kwargs)
    if mode == "time":
        return service.load_event_list_by_time_range(start_time=measured.window[0] - measured.gti[0, 0], end_time=measured.window[1] - measured.gti[0, 0], time_origin="gti_start", **params)
    if mode == "index":
        return service.load_event_list_by_event_count(start_index=65534, count=103, **params)
    return service.load_event_list(**params)


@pytest.mark.parametrize("mode", ["full", "time", "index"])
def test_ingestion_cannot_overwrite_a_late_name_claim(tmp_path, mode, grant_session):
    grant_session.submit(_late_claim, tmp_path, mode).result(timeout=60)


def _late_claim(tmp_path, mode):
    import sys
    from tests.mission_rxte import observed_window

    path = tmp_path / "events.evt"
    measured = _write_slice_observation(path)
    state = StateManager()
    winner = observed_window()
    claimed = []

    def claim_during_read(frame, event, arg):
        if event == "call" and frame.f_code is DataService._fix_inverted_gti.__code__ and not claimed:
            assert state.add_event_data_if_absent("selected", winner)
            claimed.append(state.get_event_identity("selected"))

    previous = sys.getprofile()
    try:
        sys.setprofile(claim_during_read)
        result = _load_observation_slice(DataService(state), path, measured, mode)
    finally:
        sys.setprofile(previous)
    assert claimed and not result["success"]
    assert "already exists" in result["message"]
    assert state.get_event_data("selected") is winner
    assert state.get_event_identity("selected") == claimed[0]


@pytest.mark.parametrize("mode", ["full", "time", "index"])
def test_ingestion_cancelled_during_validation_does_not_publish(tmp_path, mode, grant_session):
    grant_session.submit(_cancel_validation, tmp_path, mode).result(timeout=60)


def _cancel_validation(tmp_path, mode):
    import sys

    path = tmp_path / "events.evt"
    measured = _write_slice_observation(path)
    state = StateManager()
    cancelled = threading.Event()

    def cancel_during_validation(frame, event, arg):
        if event == "call" and frame.f_code is DataService._validate_data_quality.__code__:
            cancelled.set()

    previous = sys.getprofile()
    try:
        sys.setprofile(cancel_during_validation)
        result = _load_observation_slice(DataService(state), path, measured, mode, _cancellation_check=cancelled.is_set)
    finally:
        sys.setprofile(previous)
    assert cancelled.is_set()
    assert not state.has_event_data("selected") and not result["success"]


@pytest.mark.parametrize("mode", ["time", "index"])
@pytest.mark.parametrize("compressed", [False, True])
def test_partial_fits_uses_one_snapshot_without_reading_all_times(tmp_path, mode, compressed, grant_session):
    grant_session.submit(_partial_snapshot_once, tmp_path, mode, compressed).result(timeout=60)


def _partial_snapshot_once(tmp_path, mode, compressed):
    import sys

    path = tmp_path / "events.evt"
    measured = _write_slice_observation(path)
    if compressed:
        original = path
        path = path.with_suffix(".evt.gz")
        path.write_bytes(gzip.compress(original.read_bytes()))
    state = StateManager()
    service = DataService(state)
    full = service.load_event_list(str(path), "full", file_grant=_grant(path))
    assert full["success"], full
    reference = state.get_event_data("full")
    reader = data_service_module.FITSTimeseriesReader
    reader_paths, spools, time_slices = [], [], []

    def observe_reads(frame, event, arg):
        if event != "call":
            return
        if frame.f_code is data_service_module.tempfile.SpooledTemporaryFile.__init__.__code__:
            spools.append(True)
        if frame.f_code is reader.__init__.__code__:
            reader_paths.append(frame.f_locals["fname"])
        if frame.f_code is reader.__getitem__.__code__ and frame.f_locals["self"].data_kind == "times":
            time_slices.append(frame.f_locals["index"])

    previous = sys.getprofile()
    try:
        sys.setprofile(observe_reads)
        result = _load_observation_slice(service, path, measured, mode)
    finally:
        sys.setprofile(previous)
    assert result["success"], result
    summary = result["data"]
    info = summary["lazy_loading_info"]
    selection = _selection(measured, mode)
    selected = state.get_event_data("selected")
    np.testing.assert_array_equal(selected.time, measured.time[selection])
    np.testing.assert_array_equal(selected.time, reference.time[selection])
    np.testing.assert_array_equal(selected.pi, measured.pi[selection])
    np.testing.assert_array_equal(selected.gti, _clip(measured.gti, *measured.window) if mode == "time" else reference.gti)
    assert summary["notes"] == "slice test"
    assert selected.mjdref == reference.mjdref
    assert info["total_file_events"] == len(measured.time)
    assert info["total_file_duration"] == np.diff(measured.gti, axis=1).sum()
    assert info["events_loaded_percent"] == len(selected.time) / len(measured.time) * 100
    assert reader_paths and all(Path(name) != path and not Path(name).exists() for name in reader_paths)
    assert (len(set(reader_paths)), time_slices) == (1, [])
    assert len(spools) == int(compressed)
    assert selected.pi.flags.owndata


def test_partial_fits_duration_without_gti_includes_the_final_chunk(tmp_path, grant_session):
    grant_session.submit(_duration_final_chunk, tmp_path).result(timeout=60)


def _duration_final_chunk(tmp_path):
    path = tmp_path / "events.evt"
    measured = _write_slice_observation(path, with_gti=False)
    state = StateManager()
    result = _load_observation_slice(DataService(state), path, measured, "index")
    assert result["success"], result
    info = result["data"]["lazy_loading_info"]
    assert info["total_file_events"] == len(measured.time)
    assert info["total_file_duration"] == measured.time[-1] - measured.time[0]
    np.testing.assert_array_equal(state.get_event_data("selected").time, measured.time[65534:65637])


@pytest.mark.parametrize("compressed", [False, True])
@pytest.mark.parametrize("has_bounds", [False, True])
def test_metadata_preview_limits_fallback_to_two_time_cells(tmp_path, compressed, has_bounds, grant_session):
    grant_session.submit(_metadata_two_cells, tmp_path, compressed, has_bounds).result(timeout=60)


def _metadata_two_cells(tmp_path, compressed, has_bounds):
    import sys

    path = tmp_path / "events.evt"
    measured = _write_slice_observation(path)
    if not has_bounds:
        with fits.open(path, mode="update", memmap=False) as hdus:
            del hdus[1].header["TSTART"]
            del hdus[1].header["TSTOP"]
            # Equivalent binary coordinate encoding of measured times.
            hdus[1].data["TIME"] = 2 * (measured.time - 16)
            hdus[1].header.update(TSCAL1=0.5, TZERO1=16.0)
    if compressed:
        compressed_path = tmp_path / "events.evt.gz"
        compressed_path.write_bytes(gzip.compress(path.read_bytes()))
        path = compressed_path
    time_reads = []

    def observe_time_reads(frame, event, arg):
        if event == "call" and frame.f_code is fits.FITS_rec.field.__code__ and frame.f_locals["key"] == "TIME":
            time_reads.append(len(frame.f_locals["self"]))

    previous = sys.getprofile()
    try:
        sys.setprofile(observe_time_reads)
        result = DataService(StateManager()).get_file_metadata(str(path), file_grant=_grant(path))
    finally:
        sys.setprofile(previous)
    assert result["success"], result
    meta = result["data"]
    _close_time(meta["time_range"], measured.bounds if has_bounds else measured.time[[0, -1]])
    np.testing.assert_array_equal(meta["gti_list"], measured.gti)
    assert meta["total_gti_time"] == np.diff(measured.gti, axis=1).sum()
    assert meta["total_events"] == len(measured.time)
    assert meta["file_size_mb"] == path.stat().st_size / 1024**2
    assert time_reads == ([] if has_bounds else [1, 1])


@pytest.mark.parametrize("interrupt", ["cancel", "mutate"])
def test_partial_fits_fails_closed_during_snapshot(tmp_path, interrupt, grant_session):
    grant_session.submit(_snapshot_interrupted, tmp_path, interrupt).result(timeout=60)


def _snapshot_interrupted(tmp_path, interrupt):
    path = tmp_path / "events.evt"
    _write_slice_observation(path)
    state = StateManager()
    with data_service_module._open_granted_source(str(path), _grant(path), None) as source:
        triggered = False

        def check_copy():
            nonlocal triggered
            if triggered or source.stream.tell() < data_service_module.COPY_CHUNK_SIZE:
                return False
            triggered = True
            if interrupt == "cancel":
                return True
            with path.open("ab") as other:
                other.write(b"changed")
            return False

        error = InterruptedError if interrupt == "cancel" else OSError
        message = "cancelled" if interrupt == "cancel" else "changed"
        with pytest.raises(error, match=message):
            DataService(state).load_event_list_by_event_count(str(path), "selected", _file_source=source, _cancellation_check=check_copy)
    assert triggered and not state.has_event_data("selected")


def test_time_scan_releases_mapped_rows_and_respects_cancellation(tmp_path, grant_session):
    grant_session.submit(_mapped_scan, tmp_path).result(timeout=60)


def _mapped_scan(tmp_path):
    import weakref

    path = tmp_path / "events.evt"
    measured = _write_slice_observation(path)
    with fits.open(path, mode="update", memmap=False) as hdus:
        hdus[1].data["TIME"] = 2 * (measured.time - 16)
        hdus[1].header.update(TSCAL1=0.5, TZERO1=16.0, TIMEZERO=8.0)
    expected = measured.time + 8
    cancelled = threading.Event()
    with data_service_module._open_granted_source(str(path), _grant(path), None) as source:
        with data_service_module._partial_event_source(source, "ogip", None) as snapshot:
            with data_service_module._partial_fits_reader(snapshot, data_kind="times") as reader:
                first_map = weakref.ref(reader.data_hdu.data)
                chunks = data_service_module._fits_time_chunks(reader, len(expected), cancelled.is_set, window_bytes=12 * 65536)
                first, second = next(chunks), next(chunks)
                assert first_map() is None
                _close_time(first, expected[:65536])
                _close_time(second, expected[65536:])
                assert list(chunks) == []
                scan = data_service_module._fits_time_chunks(reader, len(expected), cancelled.is_set)
                np.testing.assert_array_equal(next(scan), first)
                cancelled.set()
                with pytest.raises(InterruptedError, match="cancelled"):
                    next(scan)


def test_snapshot_reader_closes_before_file_removal_even_if_reader_is_retained(tmp_path, grant_session):
    grant_session.submit(_snapshot_reader_closed, tmp_path).result(timeout=60)


def _snapshot_reader_closed(tmp_path):
    path = tmp_path / "events.evt"
    measured = _write_slice_observation(path)
    with data_service_module._open_granted_source(str(path), _grant(path), None) as source:
        with data_service_module._partial_event_source(source, "ogip", None) as snapshot:
            with data_service_module._partial_fits_reader(snapshot, data_kind="times") as reader:
                first = reader[:10]
                handle = reader.data_hdu.fileinfo()["file"]
                assert not handle.closed
            assert handle.closed
    np.testing.assert_array_equal(first, measured.time[:10])
    assert not Path(snapshot).exists()


@pytest.mark.parametrize("mode", ["full", "index", "time", "absolute"])
def test_event_timezero_keeps_photons_and_gtis_on_one_clock(tmp_path, mode, grant_session):
    grant_session.submit(_timezero_clock, tmp_path, mode).result(timeout=60)


def _timezero_clock(tmp_path, mode):
    path = tmp_path / "offset.evt"
    measured = _write_slice_observation(path)
    offset = 12345.25
    with fits.open(path, mode="update", memmap=False) as hdus:
        for hdu in hdus[1:]:
            hdu.header.update(TIMEZERO=offset, TIMEUNIT="s")
    state = StateManager()
    service = DataService(state)
    if mode == "absolute":
        start, stop = measured.window
        result = service.load_event_list_by_time_range(file_path=str(path), file_grant=_grant(path), name="selected", start_time=start+offset, end_time=stop+offset, time_origin="absolute")
    else:
        result = _load_observation_slice(service, path, measured, mode)
    assert result["success"], result
    events = state.get_event_data("selected")
    selection = _selection(measured, mode)
    expected_gti = (_clip(measured.gti, *measured.window) if mode in ("time", "absolute") else measured.gti) + offset
    _close_time(events.gti, expected_gti)
    if mode in ("time", "absolute"):
        _close_time(result["data"]["lazy_loading_info"]["actual_range"], np.array(measured.window) + offset)
    _close_time(events.time, measured.time[selection] + offset)
    np.testing.assert_array_equal(events.pi, measured.pi[selection])


@pytest.mark.parametrize("case", ["entire", "gap", "past_end"])
def test_offset_time_selection_clips_gtis_without_double_shift(tmp_path, case, grant_session):
    grant_session.submit(_offset_clips_gtis, tmp_path, case).result(timeout=60)


def _offset_clips_gtis(tmp_path, case):
    path = tmp_path / "offset.evt"
    measured = _write_slice_observation(path)
    offset = -5.125
    with fits.open(path, mode="update", memmap=False) as hdus:
        for hdu in hdus[1:]:
            hdu.header.update(TIMEZERO=offset, TIMEUNIT="s")
    if case == "entire":
        start, end = measured.bounds
    elif case == "gap":
        start, end = measured.gti[0].mean(), measured.gti[1].mean()
    else:
        start, end = measured.gti[-1].mean(), measured.bounds[1] + 10
    state = StateManager()
    result = DataService(state).load_event_list_by_time_range(file_path=str(path), file_grant=_grant(path), name="selected", start_time=float(start-measured.gti[0, 0]), end_time=float(end-measured.gti[0, 0]), time_origin="gti_start")
    assert result["success"], result
    events = state.get_event_data("selected")
    _close_time(events.gti, _clip(measured.gti, start, end) + offset)
    mask = (measured.time >= start) & (measured.time < end)
    _close_time(events.time, measured.time[mask] + offset)
    np.testing.assert_array_equal(events.pi, measured.pi[mask])
    _close_time(result["data"]["lazy_loading_info"]["actual_range"], np.array([max(start, measured.gti[0, 0]), min(end, measured.gti[-1, 1])]) + offset)


@pytest.mark.parametrize("offset", [0.0, 12345.25])
@pytest.mark.parametrize("case", ["first", "last", "later_hdu", "coincident"])
def test_time_slice_exact_fits_edges_and_selected_extension(tmp_path, case, offset, grant_session):
    grant_session.submit(_time_slice_edges, tmp_path, case, offset).result(timeout=60)


def _coincident_bounds(measured):
    pairs = np.flatnonzero(np.diff(measured.time) == 0)
    assert len(pairs) > 0
    i = pairs[0]
    return float(measured.time[i]), float(measured.time[i+2])


def _time_slice_edges(tmp_path, case, offset):
    path = tmp_path / "boundaries.evt"
    measured = _write_slice_observation(path)
    start, stop = measured.window
    with fits.open(path, mode="update", memmap=False) as hdus:
        for hdu in hdus[1:]:
            hdu.header.update(TIMEZERO=offset, TIMEUNIT="s")
        if case == "first":
            start, stop = measured.time[2], measured.bounds[1]
        if case == "last":
            start, stop = measured.bounds[0], measured.time[-2]
        if case == "coincident":
            start, stop = _coincident_bounds(measured)
        if case == "later_hdu":
            # Insert another actual recorded time column before EVENTS. Its
            # ancillary extension name must not make it the selected events.
            hdus.insert(1, fits.BinTableHDU.from_columns([
                fits.Column(name="TIME", format="D", array=measured.gti[:, 0]),
            ], name="HOUSEKEEPING"))
    state = StateManager()
    result = DataService(state).load_event_list_by_time_range(file_path=str(path), file_grant=_grant(path), name="selected", start_time=float(start-measured.gti[0,0]), end_time=float(stop-measured.gti[0,0]), time_origin="gti_start")
    assert result["success"], result
    events = state.get_event_data("selected")
    indices = _selection(measured, "time", start, stop)
    _close_time(events.time, measured.time[indices] + offset)
    np.testing.assert_array_equal(events.pi, measured.pi[indices])
    _close_time(events.gti, _clip(measured.gti, start, stop) + offset)
    assert result["data"]["lazy_loading_info"]["total_file_events"] == len(measured.time)


@pytest.mark.parametrize("case", ["first", "coincident"])
def test_absolute_fits_slice_compares_to_the_returned_photon_clock(tmp_path, case, grant_session):
    grant_session.submit(_absolute_edges, tmp_path, case).result(timeout=60)


def _absolute_edges(tmp_path, case):
    path = tmp_path / "absolute.evt"
    measured = _write_slice_observation(path)
    offset = 12345.25
    with fits.open(path, mode="update", memmap=False) as hdus:
        for hdu in hdus[1:]:
            hdu.header.update(TIMEZERO=offset, TIMEUNIT="s")
    start, stop = (float(measured.time[2]), float(measured.bounds[1])) if case == "first" else _coincident_bounds(measured)
    state = StateManager()
    service = DataService(state)
    assert _load_observation_slice(service, path, measured, "full")["success"]
    reference = state.get_event_data("selected")
    start_time, end_time = start + offset, stop + offset
    result = service.load_event_list_by_time_range(file_path=str(path), file_grant=_grant(path), name="window", start_time=start_time, end_time=end_time, time_origin="absolute")
    assert result["success"], result
    events = state.get_event_data("window")
    selected = (reference.time >= start_time) & (reference.time < end_time)
    np.testing.assert_array_equal(events.time, reference.time[selected])
    np.testing.assert_array_equal(events.pi, reference.pi[selected])


def test_import_gti_warnings_stay_with_dataset_after_summary_and_roundtrip(tmp_path, grant_session):
    grant_session.submit(_gti_warnings_roundtrip, tmp_path).result(timeout=60)


def _gti_warnings_roundtrip(tmp_path):
    from services.project_service import decode, encode
    from tests.mission_rxte import observed_window

    path = tmp_path / "clock.evt"
    measured = _write_slice_observation(path)
    with fits.open(path, mode="update", memmap=False) as hdus:
        hdus[1].header["TIMEZERO"] = 15
        hdus[2].header["TIMEZERO"] = 0
    state = StateManager()
    service = DataService(state)
    result = _load_observation_slice(service, path, measured, "full")
    assert result["success"], result
    expected = result["data"]["gti_warnings"]
    assert len(expected) == 2
    loaded = state.get_event_data("selected")
    identity = state.get_event_identity("selected")
    restored = StateManager()
    restored.add_event_data_with_identity("selected", decode(encode(loaded)), identity)
    for reader in (service, DataService(restored)):
        item, = reader.list_event_lists()["data"]
        assert item["dataset_id"] == identity
        assert item["gti_warnings"] == expected
        assert reader.get_event_list_info("selected")["data"]["gti_warnings"] == expected
        item["gti_warnings"].clear()
        assert reader.list_event_lists()["data"][0]["gti_warnings"] == expected
    state.add_event_data("selected", observed_window())
    assert "gti_warnings" not in service.list_event_lists()["data"][0]


@pytest.mark.parametrize("mode", ["full", "index", "time"])
def test_disjoint_corrected_gtis_do_not_imply_continuous_exposure(tmp_path, mode, grant_session):
    grant_session.submit(_disjoint_corrected_gtis, tmp_path, mode).result(timeout=60)


def _disjoint_corrected_gtis(tmp_path, mode):
    path = tmp_path / "disjoint.evt"
    measured = _write_slice_observation(path)
    # The intentionally conflicting repeated GTI extension must not produce
    # exposure. Disable mmap while appending the real copied HDU on Windows.
    with fits.open(path, mode="update", memmap=False) as hdus:
        hdus.append(hdus[2].copy())
        hdus[2].header["TIMEZERO"] = 0
        hdus[3].header["TIMEZERO"] = 2 * (measured.gti[-1, 1] - measured.gti[0, 0])
    state = StateManager()
    result = _load_observation_slice(DataService(state), path, measured, mode)
    if mode == "time":
        assert not result["success"] and not state.has_event_data("selected")
        return
    assert result["success"], result
    assert state.get_event_data("selected").gti.shape == (0, 2)
    assert result["data"]["gti_count"] == 0
    if mode == "index":
        assert result["data"]["lazy_loading_info"]["total_file_duration"] == 0


def _write_photon_units(path, header_unit, column_unit, *, with_gti=True, bounds=True):
    measured = _write_slice_observation(path, with_gti=with_gti)
    units = {"s": 1, "ms": 1000, "us": 1000000}
    offset = 12345.25
    with fits.open(path, mode="update", memmap=False) as hdus:
        events = hdus["EVENTS"]
        events.columns["TIME"].unit = column_unit
        events.data["TIME"] = measured.time * units[column_unit]
        factor = units[header_unit]
        events.header.update(TIMEUNIT=header_unit, TIMEZERO=offset * factor, TIMEDEL=factor * measured.dt,
                             TSTART=(offset + measured.bounds[0]) * factor, TSTOP=(offset + measured.bounds[1]) * factor)
        if not bounds:
            del events.header["TSTART"]
            del events.header["TSTOP"]
        if with_gti:
            hdus["GTI"].header.update(TIMEUNIT="ms", TIMEZERO=0)
            # Set column units explicitly to match GTI header units.
            for column in ("START", "STOP"):
                hdus["GTI"].columns[column].unit = "ms"
                hdus["GTI"].data[column] = (hdus["GTI"].data[column] + offset) * 1000
    return measured, offset


@pytest.mark.parametrize("header_unit,column_unit", [("s", "ms"), ("ms", "s"), ("ms", "us"), ("ms", "ms")])
@pytest.mark.parametrize("mode", ["full", "index", "time", "absolute"])
def test_photon_units_keep_selection_timing_and_identity(tmp_path, header_unit, column_unit, mode, grant_session):
    grant_session.submit(_photon_units_identity, tmp_path, header_unit, column_unit, mode).result(timeout=60)


def _photon_units_identity(tmp_path, header_unit, column_unit, mode):
    path = tmp_path / "units.evt"
    measured, offset = _write_photon_units(path, header_unit, column_unit)
    state = StateManager()
    service = DataService(state)
    if mode == "absolute":
        result = service.load_event_list_by_time_range(str(path), "selected", start_time=measured.window[0]+offset, end_time=measured.window[1]+offset, file_grant=_grant(path), time_origin="absolute")
    else:
        result = _load_observation_slice(service, path, measured, mode)
    assert result["success"], result
    events = state.get_event_data("selected")
    selected = _selection(measured, mode)
    expected_gti = (_clip(measured.gti, *measured.window) if mode in ("time", "absolute") else measured.gti) + offset
    if mode in ("time", "absolute"):
        _close_time(result["data"]["lazy_loading_info"]["actual_range"], np.array(measured.window) + offset)
    _close_time(events.time, measured.time[selected] + offset)
    np.testing.assert_array_equal(events.pi, measured.pi[selected])
    _close_time(events.gti, expected_gti)
    assert events.dt == pytest.approx(measured.dt, rel=2e-15) and events.timezero == offset
    _close_time([events.t_start, events.t_stop], measured.bounds + offset)
    assert events.mjdref == measured.mjdref and events.timesys == "tt"
    header = fits.Header.fromstring(events.header) if isinstance(events.header, str) else events.header
    assert header["TIMEUNIT"] == header_unit and header["TUNIT1"] == column_unit
    if mode != "full":
        expected_duration = np.diff(measured.gti, axis=1).sum()
        assert result["data"]["lazy_loading_info"]["total_file_duration"] == pytest.approx(expected_duration, abs=1e-8)


@pytest.mark.parametrize("bounds", [True, False])
def test_photon_units_metadata_reports_seconds(tmp_path, bounds, grant_session):
    grant_session.submit(_photon_units_metadata, tmp_path, bounds).result(timeout=60)


def _photon_units_metadata(tmp_path, bounds):
    path = tmp_path / "units.evt"
    measured, offset = _write_photon_units(path, "ms", "us", bounds=bounds)
    result = DataService(StateManager()).get_file_metadata(str(path), file_grant=_grant(path))
    assert result["success"], result
    meta = result["data"]
    expected = (measured.bounds if bounds else measured.time[[0, -1]]) + offset
    _close_time(meta["time_range"], expected)
    assert meta["duration"] == pytest.approx(expected[1]-expected[0], abs=1e-8)
    assert meta["total_gti_time"] == pytest.approx(np.diff(measured.gti, axis=1).sum(), abs=1e-8)
    _close_time(meta["gti_list"], measured.gti + offset)


def test_photon_units_no_gti_duration_and_chunked_clock(tmp_path, grant_session):
    grant_session.submit(_photon_units_no_gti, tmp_path).result(timeout=60)


def _photon_units_no_gti(tmp_path):
    path = tmp_path / "no-gti.evt"
    measured, offset = _write_photon_units(path, "ms", "us", with_gti=False)
    state = StateManager()
    result = _load_observation_slice(DataService(state), path, measured, "index")
    assert result["success"], result
    _close_time(state.get_event_data("selected").time, measured.time[65534:65637] + offset)
    assert result["data"]["lazy_loading_info"]["total_file_duration"] == pytest.approx(measured.time[-1] - measured.time[0], abs=1e-8)


@pytest.mark.parametrize("mode", ["full", "time", "index"])
def test_split_event_zero_and_pixel_offset_use_header_units(tmp_path, mode, grant_session):
    grant_session.submit(_split_event_zero, tmp_path, mode).result(timeout=60)


def _split_event_zero(tmp_path, mode):
    path = tmp_path / "split.evt"
    measured = _write_slice_observation(path)
    with fits.open(path, mode="update", memmap=False) as hdus:
        hdus[1].header.pop("TIMEZERO")
        hdus[1].header.update(TIMEZERI=12345, TIMEZERF=0.25, TIMEPIXR=0.0)
        hdus[2].header.pop("TIMEZERO")
    state = StateManager()
    outcome = _load_observation_slice(DataService(state), path, measured, mode)
    assert outcome["success"], outcome
    offset = 12345.25 + 0.5 * measured.dt
    events = state.get_event_data("selected")
    _close_time(events.time, measured.time[_selection(measured, mode)] + offset)
    assert events.timezero == pytest.approx(offset, abs=1e-11)
    expected = _clip(measured.gti, *measured.window) if mode == "time" else measured.gti
    _close_time(events.gti, expected + offset)


@pytest.mark.parametrize("key,value", [("TIMESYS", "TDB"), ("MJDREF", 58500), ("TIMEREF", "SOLARSYSTEM")])
@pytest.mark.parametrize("mode", ["full", "index", "time"])
def test_clock_conflict_keeps_upstream_values_and_warns(tmp_path, key, value, mode, grant_session):
    grant_session.submit(_clock_conflict, tmp_path, key, value, mode).result(timeout=60)


def _clock_conflict(tmp_path, key, value, mode):
    path = tmp_path / "reference.evt"
    measured = _write_slice_observation(path)
    with fits.open(path, mode="update", memmap=False) as hdus:
        hdus[2].header[key] = value
        hdus[2].header["TIMEZERO"] = 100
    state = StateManager()
    result = _load_observation_slice(DataService(state), path, measured, mode)
    assert result["success"], result
    assert "could not be reconciled" in result["data"]["gti_warnings"][0]
    events = state.get_event_data("selected")
    _close_time(events.time, measured.time[_selection(measured, mode)])
    _close_time(events.gti, _clip(measured.gti, *measured.window) if mode == "time" else measured.gti)


def test_photon_clock_conversion_cancelled_in_second_block_never_publishes(tmp_path, grant_session):
    grant_session.submit(_clock_cancel_second_block, tmp_path).result(timeout=60)


def _clock_cancel_second_block(tmp_path):
    import sys
    from services.event_gti_clock import EventClock

    path = tmp_path / "units.evt"
    measured, _ = _write_photon_units(path, "s", "ms")
    state = StateManager()
    cancelled = threading.Event()

    def cancel_after_block(frame, event, arg):
        if event == "return" and frame.f_code is EventClock.seconds.__code__ and len(arg) == 65536:
            cancelled.set()

    previous = sys.getprofile()
    try:
        sys.setprofile(cancel_after_block)
        result = _load_observation_slice(DataService(state), path, measured, "full", _cancellation_check=cancelled.is_set)
    finally:
        sys.setprofile(previous)
    assert cancelled.is_set() and not result["success"]
    assert state.list_event_names() == []


@pytest.mark.parametrize("scan_all_times", [False, True])
def test_photon_units_exact_edges_preserve_coincident_photons(tmp_path, scan_all_times, grant_session):
    grant_session.submit(_units_coincident, tmp_path, scan_all_times).result(timeout=60)


def _units_coincident(tmp_path, scan_all_times):
    path = tmp_path / "edges.evt"
    measured, offset = _write_photon_units(path, "s", "us")
    state = StateManager()
    service = DataService(state)
    assert _load_observation_slice(service, path, measured, "full")["success"]
    full = state.get_event_data("selected")
    _close_time(full.time, measured.time + offset)
    i = np.flatnonzero(np.diff(measured.time) == 0)[0]
    with fits.open(path) as hdus:
        physical_seconds = hdus["EVENTS"].data["TIME"].astype(np.longdouble) / 1_000_000 + offset
    np.testing.assert_array_equal(full.time, physical_seconds)

    def request_edges(photon):
        # The public API accepts binary64. On x87 a native event coordinate
        # can fall strictly between two representable request values.
        before = float(photon)
        if np.longdouble(before) > photon:
            before = float(np.nextafter(before, -np.inf))
        after = float(np.nextafter(before, np.inf))
        assert np.longdouble(before) <= photon < np.longdouble(after)
        return before, after

    lower_before, lower_after = request_edges(physical_seconds[i])
    upper_before, upper_after = request_edges(physical_seconds[i+2])
    for lower, upper, count in (
        (lower_before, upper_before, 2),
        (lower_before, upper_after, 3),
        (lower_after, upper_before, 0),
        (lower_after, upper_after, 1),
    ):
        name = f"window-{count}"
        expected = (physical_seconds >= lower) & (physical_seconds < upper)
        assert expected.sum() == count
        result = service.load_event_list_by_time_range(
            str(path), name, start_time=lower, end_time=upper, file_grant=_grant(path),
            time_origin="absolute", scan_all_times=scan_all_times,
        )
        if count:
            assert result["success"], result
            np.testing.assert_array_equal(state.get_event_data(name).time, physical_seconds[expected])
            np.testing.assert_array_equal(state.get_event_data(name).pi, full.pi[expected])
        else:
            assert not result["success"] and result["error"] == "Empty time range"
            assert not state.has_event_data(name)


@pytest.mark.parametrize("unit", ["s", "us"])
def test_scanning_event_units_does_not_copy_entire_fits_columns(tmp_path, unit, grant_session):
    grant_session.submit(_scan_memory, tmp_path, unit).result(timeout=90)


def _scan_memory(tmp_path, unit):
    import tracemalloc

    path = tmp_path / "scan.evt"
    measured = _write_slice_observation(path, large=True)
    if unit == "us":
        with fits.open(path, mode="update", memmap=False) as hdus:
            hdus[1].columns["TIME"].unit = unit
            hdus[1].data["TIME"] = measured.time * 1_000_000
    with data_service_module._partial_fits_reader(str(path), data_kind="times") as reader:
        assert len(reader.data_hdu.data) == len(measured.time)
        chunks = data_service_module._fits_time_chunks(reader, len(measured.time), None, chunk_size=4096, window_bytes=12 * 4096)
        tracemalloc.start()
        try:
            first, second = next(chunks), next(chunks)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        _close_time(first, measured.time[:4096])
        _close_time(second, measured.time[4096:8192])
        assert peak < 2 * 1024**2


@pytest.mark.parametrize("header_unit,column_unit", [("s", "s"), ("ms", "us")])
@pytest.mark.parametrize("mode", ["full", "index", "time"])
def test_missing_observation_bounds_preserve_times_and_energy(tmp_path, header_unit, column_unit, mode, grant_session):
    grant_session.submit(_missing_obs_bounds, tmp_path, header_unit, column_unit, mode).result(timeout=60)


def _missing_obs_bounds(tmp_path, header_unit, column_unit, mode):
    path = tmp_path / "no_bounds.evt"
    measured, offset = _write_photon_units(path, header_unit, column_unit, bounds=False)
    state = StateManager()
    result = _load_observation_slice(DataService(state), path, measured, mode)
    assert result["success"], result
    events = state.get_event_data("selected")
    selected = _selection(measured, mode)
    _close_time(events.time, measured.time[selected] + offset)
    np.testing.assert_array_equal(events.pi, measured.pi[selected])
    np.testing.assert_allclose(events.energy, measured.pi[selected] / 100, rtol=2e-15)
    assert result["data"]["calibration"] == {"method": "reader_derived"}
    assert any("Missing TSTART" in note for note in result["data"]["gti_warnings"])
    _close_time([events.t_start, events.t_stop], measured.time[[0, -1]] + offset)


@pytest.mark.parametrize("mode", ["full", "index", "time"])
def test_split_observation_bounds_override_photon_fallback(tmp_path, mode, grant_session):
    grant_session.submit(_split_obs_bounds, tmp_path, mode).result(timeout=60)


def _split_obs_bounds(tmp_path, mode):
    path = tmp_path / "split-epoch.evt"
    measured, offset = _write_photon_units(path, "ms", "us", bounds=False)
    start, stop = (measured.bounds + offset) * 1000
    with fits.open(path, mode="update", memmap=False) as hdus:
        hdus[1].header.update(TSTARTI=int(start), TSTARTF=start-int(start), TSTOPI=int(stop), TSTOPF=stop-int(stop))
    state = StateManager()
    result = _load_observation_slice(DataService(state), path, measured, mode)
    assert result["success"], result
    events = state.get_event_data("selected")
    _close_time([events.t_start, events.t_stop], measured.bounds + offset)
    assert not any("Missing TSTART" in note for note in result["data"]["gti_warnings"])


@pytest.mark.parametrize("mode", ["direct", "single", "shared", "individual"])
def test_scan_setting_reaches_each_ingestion_route(tmp_path, mode, grant_session):
    from tests.mission_session import run_async
    grant_session.submit(run_async, _scan_setting_routes, tmp_path, mode).result(timeout=90)


async def _scan_setting_routes(tmp_path, mode):
    from services.job_manager import JobManager
    from tests.test_process_jobs import _client, _wait
    from tests.test_workspace_workflow import _empty_app

    path = tmp_path / "scattered.evt"
    measured = _write_slice_observation(path)
    start, stop = measured.window
    candidate = np.flatnonzero(_selection(measured, "time"))[0]
    with fits.open(path, mode="update", memmap=False) as hdus:
        data = hdus[1].data
        # Move one actual photon with all its observed columns far from its
        # sorted position. This deliberately disorders the measured file.
        for key in ("TIME", "PI"):
            column = data[key]
            column[candidate], column[61801] = column[61801], column[candidate]
        times = data["TIME"].copy()
        channels = data["PI"].copy()
    app = _empty_app()
    state = app.state.state_manager
    jobs = app.state.job_manager = JobManager(state, DataService(state), max_workers=1)
    item = dict(file_path=str(path), file_grant=_grant(path), name="selected", scan_all_times=True)
    params = dict(use_partial_loading=True, partial_mode="time_range",
                  time_range_start=start, time_range_end=stop)
    if mode == "direct":
        endpoint = "/api/data/load-by-time-range"
        body = dict(**item, start_time=start, end_time=stop)
    elif mode == "single":
        endpoint = "/api/jobs/submit-load"
        body = dict(**item, **params)
    else:
        endpoint = "/api/jobs/submit-batch"
        if mode == "shared":
            body = dict(files=[item], use_same_settings=True,
                        **{f"shared_{key}": value for key, value in params.items()})
        else:
            body = dict(files=[dict(**item, **params)], use_same_settings=False)
    try:
        async with await _client(app) as client:
            response = await client.post(endpoint, json=body)
            assert response.status_code == 200
            assert response.json()["success"]
            if mode != "direct":
                job = await _wait(client, response.json()["data"]["id"])
                assert job["status"] == "completed"
            else:
                info = response.json()["data"]["lazy_loading_info"]
                assert info["loaded_duration"] == stop - start
                assert info["actual_range"] == [start, stop]
                assert info["scanned_all_times"] is True
        events = state.get_event_data("selected")
        mask = (times >= start) & (times < stop)
        np.testing.assert_array_equal(events.time, times[mask])
        np.testing.assert_array_equal(events.pi, channels[mask])
    finally:
        jobs.shutdown()


@pytest.mark.parametrize("kind", ["mixed", "missing", "unitless", "duplicate"])
def test_ingestion_response_normalizes_bounds_and_checks_channels(tmp_path, kind, grant_session):
    grant_session.submit(_ingestion_rmf_channels, tmp_path, kind).result(timeout=90)


def _ingestion_rmf_channels(tmp_path, kind):
    from tests.test_io_utility_service import actual_response, measured_response_copy

    events = tmp_path / "input.evt"
    response = tmp_path / "response.rmf"
    pi = _write_nustar_det3_excerpt(events)
    _, (channels, lo, hi) = actual_response()
    observed = int(pi[0])
    order = np.arange(len(channels) - 1, -1, -1)
    if kind == "missing":
        order = order[channels[order] != observed]
    def mutate(channels, lower, upper):
        if kind == "duplicate":
            index = np.flatnonzero(channels == observed)[0]
            channels[(index + 1) % len(channels)] = observed
        if kind != "unitless":
            lower *= 1000
        return channels, lower, upper
    measured_response_copy(response, rows=order, units=(None, None) if kind == "unitless" else ("eV", "keV"), mutate=mutate)
    state = StateManager()
    result = DataService(state).load_event_list(str(events), "source", fmt="ogip", rmf_file=str(response), file_grant=_grant(events), rmf_grant=_grant(response))
    if kind == "mixed":
        assert result["success"], result
        data = state.get_event_data("source")
        np.testing.assert_array_equal(data.pi, pi)
        np.testing.assert_allclose(data.energy, ((lo.astype(float) + hi) / 2)[pi], rtol=2e-15, atol=1e-14)
        assert data.rmf_conversion_provenance["energy_unit"] == "keV"
        assert str(tmp_path) not in repr(data.rmf_conversion_provenance)
    else:
        assert not result["success"] and not state.has_event_data("source")
