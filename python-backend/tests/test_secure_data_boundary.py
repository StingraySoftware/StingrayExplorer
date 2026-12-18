"""Adversarial coverage for native-grant data and private job resources."""

from __future__ import annotations

import asyncio
import gzip
import logging
import shutil
import threading
import time
from concurrent.futures import Future
from contextlib import asynccontextmanager, chdir, contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import h5py
import numpy as np
import pytest
from astropy.io import fits
from pydantic import ValidationError
from stingray import EventList

import services.data_service as data_service_module
import services.job_manager as job_manager_module
from main import create_app
from models.job import Job
from routes.data_routes import (
    BatchFileSizeRequest,
    BatchLoadEventListRequest,
    LoadEventListRequest,
    load_event_list as load_event_list_route,
)
from routes.job_routes import (
    SubmitBatchJobRequest,
    SubmitLoadJobRequest,
    submit_load_job,
)
from services.data_service import DataService
from services.job_manager import JobManager
from services.remote_source import GENERAL_HTTPS_POLICY, RemoteSourceError
from services.state_manager import StateManager
from services.utility_helpers import GrantedReadFile, issue_file_grant
from tests.backend_auth import TEST_BACKEND_SESSION_SECRET
from tests.file_grants import rename_pinned


SECRET = "secure-data-boundary-secret-at-least-32-bytes"


@pytest.fixture(autouse=True)
def file_grant_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STINGRAY_FILE_GRANT_SECRET", SECRET)


def _grant(path: Path) -> str:
    return issue_file_grant(str(path), access="read").grant


@pytest.fixture(autouse=True)
def isolated_writer_probes(tmp_path: Path):
    # EventList.write probes HDF5 support with a fixed relative filename.
    # Concurrent compatibility runs must never unlink each other's probes.
    with chdir(tmp_path):
        yield


def _write_hdf5(path: Path, times: list[float]) -> None:
    EventList(
        time=np.asarray(times, dtype=float),
        gti=np.asarray([[min(times), max(times)]], dtype=float),
    ).write(str(path), fmt="hdf5")


def _write_event_fits(path: Path) -> None:
    primary = fits.PrimaryHDU()
    primary.header["TELESCOP"] = "NICER"
    primary.header["INSTRUME"] = "XTI"
    events = fits.BinTableHDU.from_columns(
        [
            fits.Column(name="TIME", format="D", unit="s", array=[1.0, 2.0]),
            fits.Column(name="PI", format="J", array=[0, 1]),
        ],
        name="EVENTS",
    )
    events.header["MJDREFI"] = 58_000
    events.header["MJDREFF"] = 0.0
    events.header["TIMESYS"] = "TT"
    events.header["TIMEUNIT"] = "s"
    events.header["TSTART"] = 1.0
    events.header["TSTOP"] = 2.0
    fits.HDUList([primary, events]).writeto(path, checksum=True)


def _write_rmf(path: Path, energies: tuple[float, float]) -> None:
    ebounds = fits.BinTableHDU.from_columns(
        [
            fits.Column(name="CHANNEL", format="J", array=[0, 1]),
            fits.Column(
                name="E_MIN",
                format="D",
                unit="keV",
                array=[energies[0], energies[1]],
            ),
            fits.Column(
                name="E_MAX",
                format="D",
                unit="keV",
                array=[energies[0], energies[1]],
            ),
        ],
        name="EBOUNDS",
    )
    fits.HDUList([fits.PrimaryHDU(), ebounds]).writeto(path, checksum=True)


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


def test_hdf5_load_uses_h5py_over_anonymous_spool_not_selected_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    selected = tmp_path / "events.hdf5"
    _write_hdf5(selected, [1.0, 2.0])
    seen: list[Any] = []
    original_h5py_file = h5py.File

    class TrackedH5pyFile(original_h5py_file):
        def __init__(self, source, *args, **kwargs):
            seen.append(source)
            assert not isinstance(source, (str, bytes, Path))
            super().__init__(source, *args, **kwargs)

    monkeypatch.setattr(data_service_module.h5py, "File", TrackedH5pyFile)
    result = DataService(StateManager()).load_event_list(
        str(selected),
        "events",
        fmt="hdf5",
        file_grant=_grant(selected),
    )

    assert result["success"] is True, result
    assert seen


def test_path_swap_after_grant_open_cannot_redirect_hdf5_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    selected = tmp_path / "selected.hdf5"
    original = tmp_path / "original.hdf5"
    _write_hdf5(selected, [1.0, 2.0])
    grant = _grant(selected)
    original_spool = data_service_module._spooled_copy
    swapped = False

    @contextmanager
    def swap_then_spool(source, *, max_bytes, cancellation_check=None):
        nonlocal swapped
        if not swapped:
            swapped = True
            if rename_pinned(selected, original):
                _write_hdf5(selected, [90.0, 91.0])
        with original_spool(
            source,
            max_bytes=max_bytes,
            cancellation_check=cancellation_check,
        ) as stream:
            yield stream

    monkeypatch.setattr(data_service_module, "_spooled_copy", swap_then_spool)
    state = StateManager()
    result = DataService(state).load_event_list(
        str(selected), "events", fmt="hdf5", file_grant=grant
    )

    assert result["success"] is True, result
    assert state.get_event_data("events").time.tolist() == [1.0, 2.0]


def test_native_open_failure_does_not_expose_selected_path(tmp_path: Path) -> None:
    selected = tmp_path / "private-selected-events.hdf5"
    moved = tmp_path / "moved.hdf5"
    _write_hdf5(selected, [1.0, 2.0])
    grant = _grant(selected)
    selected.rename(moved)

    with pytest.raises(PermissionError) as raised:
        DataService(StateManager()).load_event_list(
            str(selected), "events", fmt="hdf5", file_grant=grant
        )

    assert str(selected) not in str(raised.value)


def test_rmf_swap_after_grant_open_cannot_redirect_calibration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = tmp_path / "events.evt"
    rmf = tmp_path / "selected.rmf"
    original_rmf = tmp_path / "original.rmf"
    _write_event_fits(events)
    _write_rmf(rmf, (1.0, 2.0))
    event_grant = _grant(events)
    rmf_grant = _grant(rmf)
    original_spool = data_service_module._spooled_copy
    swapped = False

    @contextmanager
    def swap_rmf_then_spool(source, *, max_bytes, cancellation_check=None):
        nonlocal swapped
        if source.path == rmf.resolve() and not swapped:
            swapped = True
            if rename_pinned(rmf, original_rmf):
                _write_rmf(rmf, (100.0, 200.0))
        with original_spool(
            source,
            max_bytes=max_bytes,
            cancellation_check=cancellation_check,
        ) as stream:
            yield stream

    monkeypatch.setattr(data_service_module, "_spooled_copy", swap_rmf_then_spool)
    state = StateManager()
    result = DataService(state).load_event_list(
        str(events),
        "events",
        fmt="ogip",
        rmf_file=str(rmf),
        file_grant=event_grant,
        rmf_grant=rmf_grant,
    )

    assert result["success"] is True, result
    assert state.get_event_data("events").energy.tolist() == [1.0, 2.0]


def test_gzip_ogip_load_is_preserved_without_reopening_selected_path(
    tmp_path: Path,
) -> None:
    uncompressed = tmp_path / "events.evt"
    selected = tmp_path / "events.evt.gz"
    _write_event_fits(uncompressed)
    with uncompressed.open("rb") as source, gzip.open(selected, "wb") as target:
        shutil.copyfileobj(source, target)

    result = DataService(StateManager()).load_event_list(
        str(selected), "events", fmt="ogip", file_grant=_grant(selected)
    )

    assert result["success"] is True, result
    assert result["data"]["n_events"] == 2
    assert "stingray-input-" not in repr(result)


def test_batch_rejects_one_bad_grant_before_any_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = tmp_path / "first.hdf5"
    second = tmp_path / "second.hdf5"
    _write_hdf5(first, [1.0, 2.0])
    _write_hdf5(second, [3.0, 4.0])
    service = DataService(StateManager())
    monkeypatch.setattr(
        service,
        "load_event_list",
        lambda *args, **kwargs: pytest.fail("load started before batch pinning"),
    )

    with pytest.raises(PermissionError):
        service.load_batch_event_lists(
            [
                {
                    "file_path": str(first),
                    "file_grant": _grant(first),
                    "name": "first",
                },
                {
                    "file_path": str(second),
                    "file_grant": "forged",
                    "name": "second",
                },
            ]
        )


def test_shared_rmf_batch_is_serialized_to_avoid_seek_races(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = []
    for index in range(3):
        path = tmp_path / f"events-{index}.evt"
        path.write_bytes(b"placeholder")
        files.append(
            {
                "file_path": str(path),
                "file_grant": _grant(path),
                "name": f"events-{index}",
            }
        )
    rmf = tmp_path / "shared.rmf"
    rmf.write_bytes(b"placeholder")
    lock = threading.Lock()
    active = 0
    maximum_active = 0

    def fake_load(*args, **kwargs):
        nonlocal active, maximum_active
        with lock:
            active += 1
            maximum_active = max(maximum_active, active)
        time.sleep(0.02)
        with lock:
            active -= 1
        return {
            "success": True,
            "data": {"n_events": 1},
            "message": "loaded",
            "error": None,
        }

    service = DataService(StateManager())
    monkeypatch.setattr(service, "load_event_list", fake_load)
    result = service.load_batch_event_lists(
        files,
        shared_rmf_file=str(rmf),
        shared_rmf_grant=_grant(rmf),
        max_workers=3,
    )

    assert result["success"] is True, result
    assert result["data"]["summary"]["workers_used"] == 1
    assert maximum_active == 1


class _CapturingExecutor:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, tuple[Any, ...]]] = []
        self.futures: list[Future] = []

    def submit(self, target, *args) -> Future:
        future = Future()
        self.calls.append((target, args))
        self.futures.append(future)
        return future

    def shutdown(self, *args, **kwargs) -> None:
        if kwargs.get("cancel_futures"):
            for future in self.futures:
                future.cancel()
        return None


class _GatedRunningExecutor:
    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.future = Future()
        self.job = None

    def submit(self, target, job) -> Future:
        self.job = job
        assert self.future.set_running_or_notify_cancel() is True
        self.started.set()
        assert self.release.wait(2.0)
        return self.future

    def shutdown(self, *args, **kwargs) -> None:
        return None


class _RejectingExecutor:
    def __init__(self) -> None:
        self.calls = 0

    def submit(self, target, job) -> Future:
        self.calls += 1
        raise RuntimeError("executor rejected submission")

    def shutdown(self, *args, **kwargs) -> None:
        return None


def _manager_with_captured_executor(
    state: StateManager,
) -> tuple[JobManager, _CapturingExecutor]:
    manager = JobManager(state, DataService(state), max_workers=1)
    manager._executor.shutdown(wait=False, cancel_futures=True)
    executor = _CapturingExecutor()
    manager._executor = executor
    return manager, executor


def test_schedule_keeps_running_cancelled_job_owned_until_callback(
    tmp_path: Path,
) -> None:
    selected = tmp_path / "selected.hdf5"
    _write_hdf5(selected, [1.0, 2.0])
    manager = JobManager(StateManager(), DataService(StateManager()), max_workers=1)
    manager._executor.shutdown(wait=False, cancel_futures=True)
    executor = _GatedRunningExecutor()
    manager._executor = executor

    submitted: list[Job] = []

    def submit() -> None:
        submitted.append(
            manager.submit_load_job(
                str(selected),
                "events",
                fmt="hdf5",
                file_grant=_grant(selected),
            )
        )

    thread = threading.Thread(target=submit)
    thread.start()
    assert executor.started.wait(2.0)
    job = executor.job
    assert job is not None
    source = manager._resources[job.id].private["file_source"]
    assert manager._futures[job.id] is job_manager_module._SUBMITTING
    assert job.status.value == "pending"

    assert manager.cancel_job(job.id) is True
    assert manager.clear_completed_jobs() == 0
    assert manager.get_job(job.id) is job
    assert source.stream.closed is False

    executor.release.set()
    thread.join(timeout=2.0)
    assert not thread.is_alive()
    assert submitted == [job]
    assert job.status.value == "cancelled"
    assert executor.future.cancel() is False
    executor.future.set_result(None)

    assert source.stream.closed is True
    assert job.id not in manager._resources
    assert job.id not in manager._futures
    assert manager._reserved_jobs == 0
    assert manager._retained_capabilities == 0
    event_types = [update["type"] for update in manager._update_queue.queue]
    assert event_types.count("job_created") == 1
    assert "job_completed" not in event_types
    assert "job_failed" not in event_types


def test_schedule_rolls_back_resources_when_executor_submit_fails(
    tmp_path: Path,
) -> None:
    selected = tmp_path / "selected.hdf5"
    _write_hdf5(selected, [1.0, 2.0])
    state = StateManager()
    manager = JobManager(state, DataService(state), max_workers=1)
    manager._executor.shutdown(wait=False, cancel_futures=True)
    executor = _RejectingExecutor()
    manager._executor = executor

    with pytest.raises(RuntimeError, match="rejected"):
        manager.submit_load_job(
            str(selected),
            "events",
            fmt="hdf5",
            file_grant=_grant(selected),
        )

    assert executor.calls == 1
    assert manager._jobs == {}
    assert manager._resources == {}
    assert manager._futures == {}
    assert manager._created_job_ids == set()
    assert manager._reserved_jobs == 0
    assert manager._retained_capabilities == 0
    assert manager._update_queue.empty()


def test_queued_job_pins_before_return_redacts_and_cleans_after_success(
    tmp_path: Path,
) -> None:
    selected = tmp_path / "selected.hdf5"
    original = tmp_path / "original.hdf5"
    _write_hdf5(selected, [1.0, 2.0])
    state = StateManager()
    manager, executor = _manager_with_captured_executor(state)
    job = manager.submit_load_job(
        str(selected),
        "events",
        fmt="hdf5",
        file_grant=_grant(selected),
    )
    public = job.to_dict()
    assert "params" not in public
    assert str(selected) not in repr(public)
    assert job.id in manager._resources

    if rename_pinned(selected, original):
        _write_hdf5(selected, [90.0, 91.0])
    target, args = executor.calls[0]
    target(*args)
    executor.futures[0].set_result(None)

    assert job.status.value == "completed"
    assert state.get_event_data("events").time.tolist() == [1.0, 2.0]
    assert job.id not in manager._resources
    assert str(selected) not in repr(job.to_dict())


def test_pending_job_cancel_closes_private_descriptor_and_redacts_updates(
    tmp_path: Path,
) -> None:
    selected = tmp_path / "selected.hdf5"
    _write_hdf5(selected, [1.0, 2.0])
    manager, _executor = _manager_with_captured_executor(StateManager())
    job = manager.submit_load_job(
        str(selected),
        "events",
        fmt="hdf5",
        file_grant=_grant(selected),
    )
    source = manager._resources[job.id].private["file_source"]

    assert manager.cancel_job(job.id) is True
    assert source.stream.closed is True
    assert job.id not in manager._resources
    updates = list(manager._update_queue.queue)
    assert "job_failed" not in {update["type"] for update in updates}
    assert str(selected) not in repr(updates)
    assert "file_grant" not in repr(updates)


def test_running_job_cancel_defers_close_until_worker_exits(tmp_path: Path) -> None:
    selected = tmp_path / "selected.hdf5"
    _write_hdf5(selected, [1.0, 2.0])
    manager, executor = _manager_with_captured_executor(StateManager())
    job = manager.submit_load_job(
        str(selected),
        "events",
        fmt="hdf5",
        file_grant=_grant(selected),
    )
    source = manager._resources[job.id].private["file_source"]
    assert executor.futures[0].set_running_or_notify_cancel() is True
    job.start()

    assert manager.cancel_job(job.id) is True
    assert source.stream.closed is False
    assert manager.clear_completed_jobs() == 0
    assert manager.get_job(job.id) is job
    assert source.stream.closed is False
    target, args = executor.calls[0]
    target(*args)
    executor.futures[0].set_result(None)

    assert job.status.value == "cancelled"
    assert source.stream.closed is True
    assert job.id not in manager._resources


def test_url_job_failure_redacts_url_and_cleans_pinned_rmf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rmf = tmp_path / "private-calibration.rmf"
    rmf.write_bytes(b"calibration")
    state = StateManager()
    manager, executor = _manager_with_captured_executor(state)

    def fail_remote_load(*args, **kwargs):
        raise RuntimeError(
            "do not expose https://user:password@example.test/file?token=secret"
        )

    monkeypatch.setattr(
        manager._data_service, "load_event_list_from_url", fail_remote_load
    )
    supplied_url = "https://example.test/events.evt?private=query"
    job = manager.submit_url_load_job(
        supplied_url,
        "events",
        rmf_file=str(rmf),
        rmf_grant=_grant(rmf),
    )
    source = manager._resources[job.id].private["rmf_source"]
    assert supplied_url not in repr(job.to_dict())

    target, args = executor.calls[0]
    target(*args)
    executor.futures[0].set_result(None)

    public = job.to_dict()
    assert job.status.value == "failed"
    assert public["error"] == "The background job could not be completed"
    assert supplied_url not in repr(public)
    assert str(rmf) not in repr(public)
    assert source.stream.closed is True
    assert job.id not in manager._resources


def test_batch_job_pins_all_inputs_before_return_and_cleans_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = [tmp_path / "first.hdf5", tmp_path / "second.hdf5"]
    for index, path in enumerate(paths):
        _write_hdf5(path, [float(index + 1), float(index + 2)])
    state = StateManager()
    manager, executor = _manager_with_captured_executor(state)

    def fail_load(*args, **kwargs):
        raise RuntimeError(f"do not expose {paths[0]}")

    monkeypatch.setattr(manager._data_service, "load_event_list", fail_load)
    job = manager.submit_batch_load_job(
        [
            {
                "file_path": str(path),
                "file_grant": _grant(path),
                "name": f"events-{index}",
            }
            for index, path in enumerate(paths)
        ]
    )
    sources = list(manager._resources[job.id].private["file_sources"])
    assert all(not source.stream.closed for source in sources)
    assert all(str(path) not in repr(job.to_dict()) for path in paths)

    target, args = executor.calls[0]
    target(*args)
    executor.futures[0].set_result(None)

    assert job.status.value == "failed"
    assert all(source.stream.closed for source in sources)
    assert job.id not in manager._resources
    assert all(str(path) not in repr(job.to_dict()) for path in paths)


def test_shutdown_cancels_pending_job_and_closes_capabilities(tmp_path: Path) -> None:
    selected = tmp_path / "selected.hdf5"
    _write_hdf5(selected, [1.0, 2.0])
    manager, _executor = _manager_with_captured_executor(StateManager())
    job = manager.submit_load_job(
        str(selected),
        "events",
        fmt="hdf5",
        file_grant=_grant(selected),
    )
    source = manager._resources[job.id].private["file_source"]

    manager.shutdown()

    assert job.status.value == "cancelled"
    assert "job_failed" not in {
        update["type"] for update in manager._update_queue.queue
    }
    assert source.stream.closed is True
    assert job.id not in manager._resources


def test_shutdown_marks_running_job_cancelled_and_cleans_after_worker_exit(
    tmp_path: Path,
) -> None:
    selected = tmp_path / "selected.hdf5"
    _write_hdf5(selected, [1.0, 2.0])
    manager, executor = _manager_with_captured_executor(StateManager())
    job = manager.submit_load_job(
        str(selected),
        "events",
        fmt="hdf5",
        file_grant=_grant(selected),
    )
    source = manager._resources[job.id].private["file_source"]
    assert executor.futures[0].set_running_or_notify_cancel() is True

    manager.shutdown()

    assert job.status.value == "cancelled"
    assert source.stream.closed is False
    target, args = executor.calls[0]
    target(*args)
    executor.futures[0].set_result(None)
    assert source.stream.closed is True
    assert job.id not in manager._resources


def test_job_public_result_recursively_drops_capability_fields() -> None:
    job = Job(
        result={
            "n_events": 2,
            "time_range": [1.0, 2.0],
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
        "event_count": 2,
        "time_start": 1.0,
        "time_end": 2.0,
        "warnings": ["The scientific reader reported warnings"],
    }
    assert public["error"] == "The background job could not be completed"
    assert public["progress_message"] == "Failed"
    assert "/private/file" not in repr(public)
    assert "token=secret" not in repr(public)


def test_scientific_failures_do_not_expose_native_or_private_paths(
    tmp_path: Path,
) -> None:
    selected = tmp_path / "private-secret-events.hdf5"
    selected.write_bytes(b"not hdf5")
    result = DataService(StateManager()).load_event_list(
        str(selected), "events", fmt="hdf5", file_grant=_grant(selected)
    )

    assert result["success"] is False
    assert result["error"] == "event_read_failed"
    assert str(selected) not in repr(result)
    assert "stingray-input-" not in repr(result)


def test_remote_loader_uses_general_policy_cap_and_returns_no_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "events.hdf5"
    _write_hdf5(source, [1.0, 2.0])
    body = source.read_bytes()
    observed: dict[str, Any] = {}

    class FakeRemoteStream:
        def __init__(self) -> None:
            self.info = SimpleNamespace(content_length=len(body))
            self.bytes_read = 0

        async def aiter_bytes(self):
            self.bytes_read = len(body)
            yield body

    class FakeRemoteClient:
        def __init__(self, policy) -> None:
            observed["policy"] = policy

        @asynccontextmanager
        async def stream(self, url, *, max_bytes, cancellation_check=None):
            observed["url"] = url
            observed["max_bytes"] = max_bytes
            yield FakeRemoteStream()

    monkeypatch.setattr(data_service_module, "RemoteSourceClient", FakeRemoteClient)
    supplied = "https://example.test/events.hdf5?private=query"
    result = DataService(StateManager()).load_event_list_from_url(
        supplied, "events", fmt="hdf5"
    )

    assert result["success"] is True, result
    assert observed["policy"] is GENERAL_HTTPS_POLICY
    assert observed["max_bytes"] == data_service_module.REMOTE_EVENT_LIMIT
    assert supplied not in repr(result)


def test_direct_remote_load_pins_optional_rmf_before_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = tmp_path / "events.evt"
    selected_rmf = tmp_path / "selected.rmf"
    original_rmf = tmp_path / "original.rmf"
    _write_event_fits(events)
    _write_rmf(selected_rmf, (1.0, 2.0))
    body = events.read_bytes()

    class FakeRemoteStream:
        info = SimpleNamespace(content_length=len(body))
        bytes_read = 0

        async def aiter_bytes(self):
            self.bytes_read = len(body)
            yield body

    class SwappingRemoteClient:
        def __init__(self, _policy) -> None:
            pass

        @asynccontextmanager
        async def stream(self, _url, *, max_bytes, cancellation_check=None):
            if rename_pinned(selected_rmf, original_rmf):
                _write_rmf(selected_rmf, (100.0, 200.0))
            yield FakeRemoteStream()

    monkeypatch.setattr(data_service_module, "RemoteSourceClient", SwappingRemoteClient)
    state = StateManager()
    result = DataService(state).load_event_list_from_url(
        "https://example.test/events.evt",
        "events",
        fmt="ogip",
        rmf_file=str(selected_rmf),
        rmf_grant=_grant(selected_rmf),
    )

    assert result["success"] is True, result
    assert state.get_event_data("events").energy.tolist() == [1.0, 2.0]


def test_streaming_remote_load_pins_optional_rmf_before_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = tmp_path / "events.evt"
    selected_rmf = tmp_path / "selected.rmf"
    original_rmf = tmp_path / "original.rmf"
    _write_event_fits(events)
    _write_rmf(selected_rmf, (1.0, 2.0))
    body = events.read_bytes()

    class FakeRemoteStream:
        info = SimpleNamespace(content_length=len(body))
        bytes_read = 0

        async def aiter_bytes(self):
            self.bytes_read = len(body)
            yield body

    class SwappingRemoteClient:
        def __init__(self, _policy) -> None:
            pass

        @asynccontextmanager
        async def stream(self, _url, *, max_bytes, cancellation_check=None):
            if rename_pinned(selected_rmf, original_rmf):
                _write_rmf(selected_rmf, (100.0, 200.0))
            yield FakeRemoteStream()

    monkeypatch.setattr(data_service_module, "RemoteSourceClient", SwappingRemoteClient)
    state = StateManager()
    service = DataService(state)

    async def collect_events():
        return [
            event
            async for event in service.load_event_list_from_url_stream(
                "https://example.test/events.evt",
                "events",
                fmt="ogip",
                rmf_file=str(selected_rmf),
                rmf_grant=_grant(selected_rmf),
            )
        ]

    streamed = asyncio.run(collect_events())

    assert streamed[-1]["type"] == "complete"
    assert state.get_event_data("events").energy.tolist() == [1.0, 2.0]


def test_remote_policy_failures_do_not_expose_any_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    supplied = "https://example.test/private/events.evt?token=secret"

    class RejectingRemoteClient:
        def __init__(self, _policy) -> None:
            pass

        @asynccontextmanager
        async def stream(self, url, *, max_bytes, cancellation_check=None):
            raise RemoteSourceError(f"rejected {url}")
            yield  # pragma: no cover

    monkeypatch.setattr(
        data_service_module, "RemoteSourceClient", RejectingRemoteClient
    )
    service = DataService(StateManager())
    result = service.load_event_list_from_url(supplied, "events")

    async def collect_events():
        return [
            event
            async for event in service.load_event_list_from_url_stream(
                supplied, "streamed"
            )
        ]

    streamed = asyncio.run(collect_events())

    assert result["success"] is False
    assert "https://" not in repr(result)
    assert supplied not in repr(result)
    assert "https://" not in repr(streamed)
    assert supplied not in repr(streamed)


def test_job_submission_route_redacts_native_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    selected = "/private/selected/events.hdf5"
    grant = "private-grant-token"

    class RejectingManager:
        def submit_load_job(self, **_kwargs):
            raise OSError(f"could not open {selected} using {grant}")

    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(job_manager=RejectingManager()))
    )
    body = SubmitLoadJobRequest(
        file_path=selected,
        file_grant=grant,
        name="events",
        fmt="hdf5",
    )
    with caplog.at_level(logging.ERROR):
        response = asyncio.run(submit_load_job(request, body))

    assert response.success is False
    assert response.error == "job_submission_rejected"
    assert selected not in repr(response)
    assert grant not in repr(response)
    assert selected not in caplog.text
    assert grant not in caplog.text


def test_data_route_maps_native_failure_to_sanitized_envelope(
    caplog: pytest.LogCaptureFixture,
) -> None:
    selected = "/private/selected/events.hdf5"
    grant = "private-grant-token"

    class RejectingService:
        def load_event_list(self, **_kwargs):
            raise OSError(f"could not open {selected} using {grant}")

    body = LoadEventListRequest(
        file_path=selected,
        file_grant=grant,
        name="events",
        fmt="hdf5",
    )
    with caplog.at_level(logging.ERROR):
        response = asyncio.run(load_event_list_route(body, RejectingService()))

    assert response["error"] == "data_input_rejected"
    assert selected not in repr(response)
    assert grant not in repr(response)
    assert selected not in caplog.text
    assert grant not in caplog.text


def test_stream_disconnect_signals_and_drains_worker_before_closing_resources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rmf = tmp_path / "selected.rmf"
    rmf.write_bytes(b"calibration")
    started = threading.Event()
    cancellation_seen = threading.Event()
    allow_worker_exit = threading.Event()
    observed: dict[str, Any] = {}

    class FakeRemoteStream:
        info = SimpleNamespace(content_length=4)
        bytes_read = 0

        async def aiter_bytes(self):
            self.bytes_read = 4
            yield b"data"

    class FakeRemoteClient:
        def __init__(self, _policy) -> None:
            pass

        @asynccontextmanager
        async def stream(self, _url, *, max_bytes, cancellation_check=None):
            yield FakeRemoteStream()

    service = DataService(StateManager())

    def wait_for_cancel(
        event_stream,
        _name,
        _fmt,
        _rmf_file,
        _rmf_grant,
        _columns,
        _high_precision,
        _skip_checks,
        _notes,
        rmf_source,
        cancellation_check,
    ):
        observed["rmf_source"] = rmf_source
        started.set()
        while not cancellation_check():
            time.sleep(0.001)
        cancellation_seen.set()
        assert allow_worker_exit.wait(2.0)
        observed["event_closed_during_worker"] = event_stream.closed
        observed["rmf_closed_during_worker"] = rmf_source.stream.closed
        return {"success": False, "message": "cancelled"}

    monkeypatch.setattr(data_service_module, "RemoteSourceClient", FakeRemoteClient)
    monkeypatch.setattr(service, "_load_remote_stream", wait_for_cancel)

    async def cancel_consumer() -> None:
        async def consume() -> None:
            async for _event in service.load_event_list_from_url_stream(
                "https://example.test/events.evt",
                "events",
                rmf_file=str(rmf),
                rmf_grant=_grant(rmf),
            ):
                pass

        task = asyncio.create_task(consume())
        assert await asyncio.to_thread(started.wait, 2.0)
        task.cancel()
        assert await asyncio.to_thread(cancellation_seen.wait, 2.0)
        task.cancel()
        await asyncio.sleep(0)
        assert observed["rmf_source"].stream.closed is False
        allow_worker_exit.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_consumer())

    assert observed["event_closed_during_worker"] is False
    assert observed["rmf_closed_during_worker"] is False
    assert observed["rmf_source"].stream.closed is True


def test_batch_stream_maps_bad_grant_to_sanitized_error(tmp_path: Path) -> None:
    selected = tmp_path / "private-events.hdf5"
    _write_hdf5(selected, [1.0, 2.0])
    service = DataService(StateManager())

    async def collect_events():
        return [
            event
            async for event in service.load_batch_event_lists_stream(
                [
                    {
                        "file_path": str(selected),
                        "file_grant": "forged-private-grant",
                        "name": "events",
                    }
                ]
            )
        ]

    events = asyncio.run(collect_events())

    assert events == [
        {
            "type": "error",
            "error": "The selected batch could not be admitted or loaded",
        }
    ]
    assert str(selected) not in repr(events)
    assert "forged-private-grant" not in repr(events)


def test_batch_stream_emits_each_file_before_the_slowest_worker_finishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = [tmp_path / "a.evt", tmp_path / "b.evt"]
    for index, path in enumerate(paths):
        _write_event_fits(path)
    service = DataService(StateManager())
    a_finished = threading.Event()
    b_started = threading.Event()
    release_b = threading.Event()
    observed_sources: dict[str, GrantedReadFile] = {}

    def fake_load(*args, **kwargs):
        name = args[1]
        observed_sources[name] = kwargs["_file_source"]
        if name == "a":
            a_finished.set()
            return {"success": True, "data": {"n_events": 1}, "message": "loaded"}
        b_started.set()
        assert release_b.wait(2.0)
        return {"success": True, "data": {"n_events": 2}, "message": "loaded"}

    monkeypatch.setattr(service, "load_event_list", fake_load)

    async def consume() -> list[dict[str, Any]]:
        stream = service.load_batch_event_lists_stream(
            [
                {
                    "file_path": str(paths[0]),
                    "file_grant": _grant(paths[0]),
                    "name": "a",
                },
                {
                    "file_path": str(paths[1]),
                    "file_grant": _grant(paths[1]),
                    "name": "b",
                },
            ],
            max_workers=2,
        )
        first = await anext(stream)
        assert await asyncio.to_thread(a_finished.wait, 2.0)
        assert await asyncio.to_thread(b_started.wait, 2.0)
        assert first == {
            "type": "file_complete",
            "name": "a",
            "success": True,
            "completed": 1,
            "total": 2,
            "data": {"n_events": 1},
        }
        assert observed_sources["a"].stream.closed is False
        assert observed_sources["b"].stream.closed is False
        release_b.set()
        remaining = [event async for event in stream]
        return [first, *remaining]

    events = asyncio.run(consume())
    assert [event["type"] for event in events] == [
        "file_complete",
        "file_complete",
        "complete",
    ]
    assert events[1]["name"] == "b"
    assert events[-1]["total_events"] == 3
    assert observed_sources["a"].stream.closed is True
    assert observed_sources["b"].stream.closed is True


def test_batch_stream_cancellation_drains_worker_before_closing_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = [tmp_path / "a.evt", tmp_path / "b.evt"]
    for path in paths:
        _write_event_fits(path)
    service = DataService(StateManager())
    b_started = threading.Event()
    cancellation_seen = threading.Event()
    observed_sources: dict[str, GrantedReadFile] = {}

    def fake_load(*args, **kwargs):
        name = args[1]
        observed_sources[name] = kwargs["_file_source"]
        if name == "a":
            return {"success": True, "data": {"n_events": 1}}
        b_started.set()
        while not kwargs["_cancellation_check"]():
            time.sleep(0.005)
        cancellation_seen.set()
        return {"success": False, "message": "cancelled"}

    monkeypatch.setattr(service, "load_event_list", fake_load)

    async def cancel_consumer() -> None:
        stream = service.load_batch_event_lists_stream(
            [
                {
                    "file_path": str(paths[0]),
                    "file_grant": _grant(paths[0]),
                    "name": "a",
                },
                {
                    "file_path": str(paths[1]),
                    "file_grant": _grant(paths[1]),
                    "name": "b",
                },
            ],
            max_workers=2,
        )
        await anext(stream)
        pending = asyncio.create_task(anext(stream))
        assert await asyncio.to_thread(b_started.wait, 2.0)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert await asyncio.to_thread(cancellation_seen.wait, 2.0)

    asyncio.run(cancel_consumer())
    assert observed_sources["a"].stream.closed is True
    assert observed_sources["b"].stream.closed is True


def test_job_capability_budget_rejects_before_pinning_and_releases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = tmp_path / "first.hdf5"
    second = tmp_path / "second.hdf5"
    _write_hdf5(first, [1.0, 2.0])
    _write_hdf5(second, [3.0, 4.0])
    monkeypatch.setattr(job_manager_module, "MAX_RETAINED_CAPABILITIES", 1)
    manager, _executor = _manager_with_captured_executor(StateManager())
    first_job = manager.submit_load_job(
        str(first), "first", fmt="hdf5", file_grant=_grant(first)
    )

    with pytest.raises(RuntimeError, match="capacity"):
        manager.submit_load_job(
            str(second), "second", fmt="hdf5", file_grant=_grant(second)
        )

    assert manager._reserved_jobs == 1
    assert manager._retained_capabilities == 1
    assert manager.cancel_job(first_job.id) is True
    assert manager._reserved_jobs == 0
    assert manager._retained_capabilities == 0


def test_job_reservation_released_when_grant_pin_fails(tmp_path: Path) -> None:
    selected = tmp_path / "selected.hdf5"
    _write_hdf5(selected, [1.0, 2.0])
    manager, _executor = _manager_with_captured_executor(StateManager())

    with pytest.raises(PermissionError):
        manager.submit_load_job(
            str(selected), "events", fmt="hdf5", file_grant="forged"
        )

    assert manager._reserved_jobs == 0
    assert manager._retained_capabilities == 0


def test_cancel_wins_against_inflight_completion(tmp_path: Path) -> None:
    selected = tmp_path / "selected.hdf5"
    _write_hdf5(selected, [1.0, 2.0])
    manager, executor = _manager_with_captured_executor(StateManager())
    started = threading.Event()
    finish = threading.Event()

    def delayed_success(*_args, **_kwargs):
        started.set()
        assert finish.wait(2.0)
        return {"success": True, "data": {"n_events": 2}}

    manager._data_service.load_event_list = delayed_success
    job = manager.submit_load_job(
        str(selected), "events", fmt="hdf5", file_grant=_grant(selected)
    )
    source = manager._resources[job.id].private["file_source"]
    assert executor.futures[0].set_running_or_notify_cancel() is True
    target, args = executor.calls[0]
    worker = threading.Thread(target=target, args=args)
    worker.start()
    assert started.wait(2.0)

    assert manager.cancel_job(job.id) is True
    finish.set()
    worker.join(timeout=2.0)
    assert not worker.is_alive()
    executor.futures[0].set_result(None)

    assert job.status.value == "cancelled"
    assert source.stream.closed is True
    event_types = [update["type"] for update in manager._update_queue.queue]
    assert "job_completed" not in event_types


def test_remote_scientific_failure_redacts_url_and_reader_details(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class BadRemoteStream:
        info = SimpleNamespace(content_length=9)
        bytes_read = 0

        async def aiter_bytes(self):
            self.bytes_read = 9
            yield b"not-hdf5"

    class BadRemoteClient:
        def __init__(self, _policy) -> None:
            pass

        @asynccontextmanager
        async def stream(self, _url, *, max_bytes, cancellation_check=None):
            yield BadRemoteStream()

    monkeypatch.setattr(data_service_module, "RemoteSourceClient", BadRemoteClient)
    supplied = "https://example.test/events.hdf5?token=private"
    result = DataService(StateManager()).load_event_list_from_url(
        supplied, "events", fmt="hdf5"
    )

    assert result["success"] is False
    assert result["error"] == "event_read_failed"
    assert supplied not in repr(result)
    assert "token=private" not in repr(result)


def test_batch_size_reports_exact_bytes_in_selection_order(tmp_path: Path) -> None:
    first = tmp_path / "small.evt"
    second = tmp_path / "events.evt.gz"
    _write_event_fits(first)
    second.write_bytes(gzip.compress(first.read_bytes()))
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


def _write_slice_observation(path: Path, *, with_gti=True, nrows=131072) -> np.ndarray:
    rows = np.arange(nrows)
    times = (rows + 0.5) / 256
    events = fits.BinTableHDU.from_columns(
        [
            fits.Column(name="TIME", format="D", unit="s", array=times),
            fits.Column(name="PI", format="J", array=100 + rows % 200),
        ],
        name="EVENTS",
    )
    events.header.update(
        TELESCOP="NICER",
        INSTRUME="XTI",
        MJDREFI=58000,
        MJDREFF=0.0,
        TIMESYS="TT",
        TIMEUNIT="s",
        TIMEDEL=1 / 256,
        TSTART=0.0,
        TSTOP=512.0,
    )
    hdus = [fits.PrimaryHDU(), events]
    if with_gti:
        hdus.append(
            fits.BinTableHDU.from_columns(
                [
                    fits.Column(name="START", format="D", array=[0.0, 224.0]),
                    fits.Column(name="STOP", format="D", array=[192.0, 512.0]),
                ],
                name="GTI",
            )
        )
    fits.HDUList(hdus).writeto(path, checksum=True)
    return times


def _load_observation_slice(service, path, mode, **kwargs):
    params = dict(
        file_path=str(path),
        file_grant=_grant(path),
        name="selected",
        notes="slice test",
        **kwargs,
    )
    if mode == "time":
        return service.load_event_list_by_time_range(
            start_time=128, end_time=160, **params
        )
    if mode == "index":
        return service.load_event_list_by_event_count(
            start_index=65534, count=103, **params
        )
    return service.load_event_list(**params)


@pytest.mark.parametrize("mode", ["full", "time", "index"])
def test_ingestion_cannot_overwrite_a_late_name_claim(tmp_path: Path, mode: str):
    import sys

    path = tmp_path / "events.evt"
    _write_slice_observation(path)
    state = StateManager()
    winner = EventList(time=np.array([9.0, 9.5]), gti=[[9.0, 10.0]])
    claimed = []

    # Insert another real observation after the reader has obtained the new
    # photons, before validation and publication. Leave every method intact.
    def claim_during_read(frame, event, arg):
        if event == "call" and frame.f_code is DataService._fix_inverted_gti.__code__:
            if not claimed:
                assert state.add_event_data_if_absent("selected", winner)
                claimed.append(state.get_event_identity("selected"))

    previous = sys.getprofile()
    try:
        sys.setprofile(claim_during_read)
        result = _load_observation_slice(DataService(state), path, mode)
    finally:
        sys.setprofile(previous)
    assert claimed and not result["success"]
    assert "already exists" in result["message"]
    assert state.get_event_data("selected") is winner
    assert state.get_event_identity("selected") == claimed[0]


@pytest.mark.parametrize("mode", ["full", "time", "index"])
def test_ingestion_cancelled_during_validation_does_not_publish(
    tmp_path: Path, mode: str
):
    import sys

    path = tmp_path / "events.evt"
    _write_slice_observation(path)
    state = StateManager()
    cancelled = threading.Event()

    def cancel_during_validation(frame, event, arg):
        if (
            event == "call"
            and frame.f_code is DataService._validate_data_quality.__code__
        ):
            cancelled.set()

    previous = sys.getprofile()
    try:
        sys.setprofile(cancel_during_validation)
        result = _load_observation_slice(
            DataService(state), path, mode, _cancellation_check=cancelled.is_set
        )
    finally:
        sys.setprofile(previous)
    assert cancelled.is_set()
    assert not state.has_event_data("selected")
    assert not result["success"]


@pytest.mark.parametrize("mode", ["time", "index"])
@pytest.mark.parametrize("compressed", [False, True])
def test_partial_fits_uses_one_snapshot_without_reading_all_times(
    tmp_path: Path, mode: str, compressed: bool
):
    import sys

    path = tmp_path / "events.evt"
    times = _write_slice_observation(path)
    if compressed:
        path = path.with_suffix(".evt.gz")
        path.write_bytes(gzip.compress((tmp_path / "events.evt").read_bytes()))
    state = StateManager()
    service = DataService(state)
    full = service.load_event_list(str(path), "full", file_grant=_grant(path))
    assert full["success"], full
    reference = state.get_event_data("full")
    reader = data_service_module.FITSTimeseriesReader
    reader_paths = []
    spools = []
    time_slices = []

    def observe_reads(frame, event, arg):
        if event != "call":
            return
        if (
            frame.f_code
            is data_service_module.tempfile.SpooledTemporaryFile.__init__.__code__
        ):
            spools.append(True)
        if frame.f_code is reader.__init__.__code__:
            reader_paths.append(frame.f_locals["fname"])
        if frame.f_code is reader.__getitem__.__code__:
            if frame.f_locals["self"].data_kind == "times":
                time_slices.append(frame.f_locals["index"])

    previous = sys.getprofile()
    try:
        sys.setprofile(observe_reads)
        result = _load_observation_slice(service, path, mode)
    finally:
        sys.setprofile(previous)
    assert result["success"], result
    summary = result["data"]
    info = summary["lazy_loading_info"]
    selection = slice(128 * 256, 160 * 256) if mode == "time" else slice(65534, 65637)
    selected = state.get_event_data("selected")
    np.testing.assert_array_equal(selected.time, times[selection])
    np.testing.assert_array_equal(selected.time, reference.time[selection])
    np.testing.assert_array_equal(selected.pi, reference.pi[selection])
    np.testing.assert_array_equal(
        selected.gti, [[128, 160]] if mode == "time" else reference.gti
    )
    assert summary["notes"] == "slice test"
    assert selected.mjdref == reference.mjdref
    assert info["total_file_events"] == len(times)
    assert info["total_file_duration"] == 480
    assert info["events_loaded_percent"] == len(selected.time) / len(times) * 100
    assert reader_paths and all(
        Path(name) != path and not Path(name).exists() for name in reader_paths
    )
    assert (len(set(reader_paths)), time_slices) == (1, [])
    assert len(spools) == int(compressed)
    assert selected.pi.flags.owndata


def test_partial_fits_duration_without_gti_includes_the_final_chunk(tmp_path: Path):
    path = tmp_path / "events.evt"
    times = _write_slice_observation(path, with_gti=False, nrows=131073)
    state = StateManager()
    result = _load_observation_slice(DataService(state), path, "index")
    assert result["success"], result
    info = result["data"]["lazy_loading_info"]
    assert info["total_file_events"] == len(times)
    assert info["total_file_duration"] == times[-1] - times[0]
    np.testing.assert_array_equal(
        state.get_event_data("selected").time, times[65534:65637]
    )


@pytest.mark.parametrize("compressed", [False, True])
@pytest.mark.parametrize("has_bounds", [False, True])
def test_metadata_preview_limits_fallback_to_two_time_cells(
    tmp_path, compressed, has_bounds
):
    import sys

    path = tmp_path / "events.evt"
    times = _write_slice_observation(path)
    if not has_bounds:
        with fits.open(path, mode="update") as hdus:
            del hdus[1].header["TSTART"]
            del hdus[1].header["TSTOP"]
            hdus[1].header.update(TSCAL1=0.5, TZERO1=16.0)
            times = times * 0.5 + 16
    if compressed:
        compressed_path = tmp_path / "events.evt.gz"
        compressed_path.write_bytes(gzip.compress(path.read_bytes()))
        path = compressed_path

    time_reads = []

    def observe_time_reads(frame, event, arg):
        if event == "call" and frame.f_code is fits.FITS_rec.field.__code__:
            if frame.f_locals["key"] == "TIME":
                time_reads.append(len(frame.f_locals["self"]))

    previous = sys.getprofile()
    try:
        sys.setprofile(observe_time_reads)
        result = DataService(StateManager()).get_file_metadata(
            str(path), file_grant=_grant(path)
        )
    finally:
        sys.setprofile(previous)
    assert result["success"], result
    meta = result["data"]
    assert meta["time_range"] == ([0.0, 512.0] if has_bounds else [times[0], times[-1]])
    assert meta["gti_list"] == [[0, 192], [224, 512]]
    assert meta["total_gti_time"] == 480
    assert meta["total_events"] == len(times)
    assert meta["file_size_mb"] == path.stat().st_size / 1024**2
    assert time_reads == ([] if has_bounds else [1, 1])


@pytest.mark.parametrize("interrupt", ["cancel", "mutate"])
def test_partial_fits_fails_closed_during_snapshot(tmp_path, interrupt):
    path = tmp_path / "events.evt"
    _write_slice_observation(path)
    state = StateManager()
    with data_service_module._open_granted_source(
        str(path), _grant(path), None
    ) as source:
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
            DataService(state).load_event_list_by_event_count(
                str(path),
                "selected",
                _file_source=source,
                _cancellation_check=check_copy,
            )
    assert triggered
    assert not state.has_event_data("selected")


def test_time_scan_releases_mapped_rows_and_respects_cancellation(tmp_path):
    import weakref

    path = tmp_path / "events.evt"
    times = _write_slice_observation(path)
    with fits.open(path, mode="update") as hdus:
        hdus[1].header.update(TSCAL1=0.5, TZERO1=16.0, TIMEZERO=8.0)
    expected = times * 0.5 + 24
    cancelled = threading.Event()
    with data_service_module._open_granted_source(
        str(path), _grant(path), None
    ) as source:
        with data_service_module._partial_event_source(
            source, "ogip", None
        ) as snapshot:
            with data_service_module._partial_fits_reader(
                snapshot, data_kind="times"
            ) as reader:
                first_map = weakref.ref(reader.data_hdu.data)
                chunks = data_service_module._fits_time_chunks(
                    reader, len(times), cancelled.is_set, window_bytes=12 * 65536
                )
                first = next(chunks)
                second = next(chunks)
                assert first_map() is None
                np.testing.assert_array_equal(first, expected[:65536])
                np.testing.assert_array_equal(second, expected[65536:])
                assert list(chunks) == []
                scan = data_service_module._fits_time_chunks(
                    reader, len(times), cancelled.is_set
                )
                np.testing.assert_array_equal(next(scan), first)
                cancelled.set()
                with pytest.raises(InterruptedError, match="cancelled"):
                    next(scan)


@pytest.mark.parametrize("offset, gti_offset, unit", [
    (0.0, None, "s"), (12345.25, 12345.25, "s"), (-5.125, -5.125, "s"),
    (12345.25, 0.0, "s"), (-5.125, 29.5, "s"), (12345.25, 0.0, "us"),
])
def test_fits_segment_scan_matches_loaded_observation_across_gti_gap(tmp_path, offset, gti_offset, unit):
    from stingray import AveragedPowerspectrum
    from services.spectrum_service import SpectrumService
    from services.streamed_spectrum import segment_counts

    path = tmp_path / "events.evt"
    rows = len(_write_slice_observation(path))
    # Vary counts from one segment to the next, including events in the gap.
    times = np.sort(np.random.default_rng(20261217).uniform(0, 512, rows))
    with fits.open(path, mode="update") as hdus:
        hdus[1].columns["TIME"].unit = unit
        hdus[1].data["TIME"] = times * (1000000 if unit == "us" else 1)
        if gti_offset is not None:
            hdus[1].header.update(TIMEZERO=offset, TIMEUNIT="s")
            hdus[2].header.update(TIMEZERO=gti_offset, TIMEUNIT="s")
            for key in ("START", "STOP"):
                hdus[2].data[key] += offset - gti_offset
    state = StateManager()
    loaded = _load_observation_slice(DataService(state), path, "full")
    assert loaded["success"], loaded
    np.testing.assert_array_equal(
        state.get_event_data("selected").gti, np.array([[0, 192], [224, 512]]) + offset
    )
    dt, length = 0.125, 32
    result = SpectrumService(state).create_averaged_power_spectrum(
        event_list_name="selected",
        dt=dt,
        segment_size=length,
        norm="leahy",
        output_name="full",
    )
    assert result["success"], result
    expected = state.get_spectrum_data("full")
    with data_service_module._open_granted_source(
        str(path), _grant(path), None
    ) as source:
        with data_service_module._partial_event_source(
            source, "ogip", None
        ) as snapshot:
            with data_service_module._partial_fits_reader(
                snapshot, data_kind="times"
            ) as reader:
                chunks = data_service_module._fits_time_chunks(
                    reader, rows, None, chunk_size=4093, window_bytes=12 * 16384
                )
                actual = AveragedPowerspectrum.from_lc_iterable(
                    segment_counts(chunks, data_service_module._fits_event_gtis(reader), dt, length),
                    dt,
                    segment_size=length,
                    norm="leahy",
                    silent=True,
                )
    for field in (
        "freq",
        "power",
        "power_err",
        "unnorm_power",
        "unnorm_power_err",
        "m",
        "nphots",
    ):
        np.testing.assert_array_equal(getattr(actual, field), getattr(expected, field))
    assert actual.m == 15
    counts, _ = np.histogram(times, np.arange(4097) * dt)
    good = np.delete(counts.reshape(16, 256), 6, axis=0)
    fft = np.fft.rfft(good, axis=1)[:, 1:-1]
    reference = 2 * np.mean(abs(fft) ** 2, axis=0) / good.sum(axis=1).mean()
    np.testing.assert_allclose(actual.power, reference, rtol=1e-12, atol=1e-12)
    np.testing.assert_allclose(
        actual.power_err, reference / np.sqrt(15), rtol=1e-12, atol=1e-12
    )


def test_snapshot_reader_closes_before_file_removal_even_if_reader_is_retained(
    tmp_path,
):
    path = tmp_path / "events.evt"
    _write_slice_observation(path)
    with fits.open(path, mode="update") as hdus:
        hdus[0].header.update(TELESCOP="NICER", INSTRUME="XTI")
    with data_service_module._open_granted_source(
        str(path), _grant(path), None
    ) as source:
        with data_service_module._partial_event_source(
            source, "ogip", None
        ) as snapshot:
            with data_service_module._partial_fits_reader(
                snapshot, data_kind="times"
            ) as reader:
                first = reader[:10]
                handle = reader.data_hdu.fileinfo()["file"]
                assert not handle.closed
            assert handle.closed
    np.testing.assert_array_equal(first, (np.arange(10) + 0.5) / 256)
    assert not Path(snapshot).exists()


def test_mission_reader_fallback_requires_a_unique_events_header(tmp_path):
    path = tmp_path / "events.evt"
    _write_slice_observation(path)
    with pytest.raises(KeyError) as missing:
        fits.Header()["TELESCOP"]
    check = data_service_module._event_extension_has_mission
    assert check(str(path), missing.value)
    assert not check(str(path), KeyError("TIME"))
    with fits.open(path, mode="update") as hdus:
        hdus[0].header["TELESCOP"] = "NICER"
    assert not check(str(path), missing.value)
    with fits.open(path, mode="update") as hdus:
        del hdus[0].header["TELESCOP"]
        hdus.append(hdus[1].copy())
    assert not check(str(path), missing.value)


def test_event_mission_in_extension_preserves_additional_columns(tmp_path):
    path = tmp_path / "events.evt"
    times = _write_slice_observation(path)
    channels = np.arange(len(times)) % 127
    with fits.open(path, mode="update") as hdus:
        hdus[1] = fits.BinTableHDU.from_columns(
            hdus[1].columns
            + fits.ColDefs([fits.Column(name="PHA", format="J", array=channels)]),
            header=hdus[1].header,
        )
    state = StateManager()
    result = _load_observation_slice(
        DataService(state), path, "full", additional_columns=["PHA"]
    )
    assert result["success"], result
    events = state.get_event_data("selected")
    np.testing.assert_array_equal(events.pha, channels)
    np.testing.assert_array_equal(events.time, times)
    assert events.mission == "nicer"
    assert events.mjdref == 58000


@pytest.mark.parametrize("mode", ["full", "index", "time", "absolute"])
def test_event_timezero_keeps_photons_and_gtis_on_one_clock(tmp_path, mode):
    path = tmp_path / "offset.evt"
    times = _write_slice_observation(path)
    offset = 12345.25
    with fits.open(path, mode="update") as hdus:
        for hdu in hdus[1:]:
            hdu.header.update(TIMEZERO=offset, TIMEUNIT="s")

    state = StateManager()
    service = DataService(state)
    if mode == "absolute":
        result = service.load_event_list_by_time_range(
            file_path=str(path), file_grant=_grant(path), name="selected",
            start_time=offset + 128, end_time=offset + 160,
        )
    else:
        result = _load_observation_slice(service, path, mode)
    assert result["success"], result
    events = state.get_event_data("selected")
    if mode in ("time", "absolute"):
        selected = np.flatnonzero((times >= 128) & (times < 160))
        expected_gti = np.array([[128, 160]]) + offset
        np.testing.assert_array_equal(events.gti, expected_gti)
        np.testing.assert_array_equal(
            result["data"]["lazy_loading_info"]["actual_range"], expected_gti[0]
        )
    else:
        selected = np.arange(len(times)) if mode == "full" else np.arange(65534, 65637)
        np.testing.assert_array_equal(events.gti, np.array([[0, 192], [224, 512]]) + offset)
    np.testing.assert_array_equal(events.time, times[selected] + offset)
    np.testing.assert_array_equal(events.pi, 100 + selected % 200)


@pytest.mark.parametrize("start,end", [(0, 512), (160, 256), (480, 580)])
def test_offset_time_selection_clips_gtis_without_double_shift(tmp_path, start, end):
    path = tmp_path / "offset.evt"
    times = _write_slice_observation(path)
    offset = -5.125
    with fits.open(path, mode="update") as hdus:
        for hdu in hdus[1:]:
            hdu.header.update(TIMEZERO=offset, TIMEUNIT="s")
    state = StateManager()
    result = DataService(state).load_event_list_by_time_range(
        file_path=str(path), file_grant=_grant(path), name="selected",
        start_time=start, end_time=end,
    )
    assert result["success"], result
    events = state.get_event_data("selected")
    intervals = np.array([
        [max(start, lo), min(end, hi)]
        for lo, hi in [(0, 192), (224, 512)] if lo < end and start < hi
    ])
    np.testing.assert_array_equal(events.gti, intervals + offset)
    np.testing.assert_array_equal(events.time, times[(times >= start) & (times < end)] + offset)
    np.testing.assert_array_equal(
        result["data"]["lazy_loading_info"]["actual_range"],
        np.array([start, min(end, 512)]) + offset,
    )


@pytest.mark.parametrize("offset", [0.0, 12345.25])
@pytest.mark.parametrize("case", ["first", "last", "later_hdu", "coincident"])
def test_time_slice_exact_fits_edges_and_selected_extension(tmp_path, case, offset):
    path = tmp_path / "boundaries.evt"
    times = _write_slice_observation(path)
    start, stop = 128.0, 160.0
    with fits.open(path, mode="update") as hdus:
        for hdu in hdus[1:]:
            hdu.header.update(TIMEZERO=offset, TIMEUNIT="s")
        # A sub-millisecond cut can exclude real photons even when both
        # requested GTI edges are close to the observation endpoints.
        if case in {"first", "last"}:
            times[:3] = [0.0, 0.00025, 0.0005]
            times[-3:] = [511.99925, 511.9995, 511.99975]
            start, stop = (0.0005, 512.0) if case == "first" else (0, 511.9995)
        if case == "coincident":
            start, stop = 255.9995, 256.0005
            times[65530:65542] = [start] * 4 + [256.0] * 4 + [stop] * 4
        hdus[1].data["TIME"] = times
        if case == "later_hdu":
            hdus[0].header.update(TELESCOP="NICER", INSTRUME="XTI")
            hdus.insert(1, fits.BinTableHDU.from_columns([
                fits.Column(name="TIME", format="D", array=[0.0, 512.0]),
            ], name="HOUSEKEEPING"))

    state = StateManager()
    result = DataService(state).load_event_list_by_time_range(
        file_path=str(path), file_grant=_grant(path), name="selected",
        start_time=start, end_time=stop,
    )
    assert result["success"], result
    events = state.get_event_data("selected")
    indices = np.flatnonzero((times >= start) & (times < stop))
    np.testing.assert_array_equal(events.time, times[indices] + offset)
    np.testing.assert_array_equal(events.pi, 100 + indices % 200)
    intervals = np.array([
        [max(start, lo), min(stop, hi)]
        for lo, hi in [(0, 192), (224, 512)] if lo < stop and start < hi
    ])
    np.testing.assert_array_equal(events.gti, intervals + offset)
    assert result["data"]["lazy_loading_info"]["total_file_events"] == len(times)


@pytest.mark.parametrize("start,stop", [(0.0005, 512.0), (255.9995, 256.0005)])
def test_absolute_fits_slice_compares_to_the_returned_photon_clock(tmp_path, start, stop):
    path = tmp_path / "absolute.evt"
    times = _write_slice_observation(path)
    offset = 12345.25
    with fits.open(path, mode="update") as hdus:
        for hdu in hdus[1:]:
            hdu.header.update(TIMEZERO=offset, TIMEUNIT="s")
        times[:3] = [0.0, 0.00025, 0.0005]
        times[65530:65542] = [255.9995] * 4 + [256.0] * 4 + [256.0005] * 4
        hdus[1].data["TIME"] = times
    state = StateManager()
    service = DataService(state)
    assert _load_observation_slice(service, path, "full")["success"]
    reference = state.get_event_data("selected")
    start_time, end_time = start + offset, stop + offset
    result = service.load_event_list_by_time_range(
        file_path=str(path), file_grant=_grant(path), name="window",
        start_time=start_time, end_time=end_time,
    )
    assert result["success"], result
    events = state.get_event_data("window")
    selected = (reference.time >= start_time) & (reference.time < end_time)
    np.testing.assert_array_equal(events.time, reference.time[selected])
    np.testing.assert_array_equal(events.pi, reference.pi[selected])


@pytest.mark.parametrize("mode", ["full", "index", "time", "absolute"])
@pytest.mark.parametrize("clock", ["explicit_zero", "split", "milliseconds", "inherited"])
def test_independent_gti_clock_uses_event_seconds(tmp_path, mode, clock):
    path = tmp_path / "independent.evt"
    times = _write_slice_observation(path)
    offset = 12345.25
    with fits.open(path, mode="update") as hdus:
        hdus[1].header["TIMEZERO"] = offset
        gti = hdus[2]
        if clock == "explicit_zero":
            gti.header.update(TIMEZERO=0.0, TIMEUNIT="s")
            for key in ("START", "STOP"):
                gti.data[key] += offset
        elif clock == "split":
            gti.header.update(TIMEZERI=12300, TIMEZERF=0.125, TIMEUNIT="s")
            for key in ("START", "STOP"):
                gti.data[key] += 45.125
        elif clock == "milliseconds":
            gti.header.update(TIMEZERO=12300000, TIMEUNIT="ms")
            gti.data["START"] = (gti.data["START"] + 45.25) * 1000
            gti.data["STOP"] += 45.25
            gti.columns["STOP"].unit = "s"
    state = StateManager()
    service = DataService(state)
    if mode == "absolute":
        result = service.load_event_list_by_time_range(
            file_path=str(path), file_grant=_grant(path), name="selected",
            start_time=offset + 128, end_time=offset + 160,
        )
    else:
        result = _load_observation_slice(service, path, mode)
    assert result["success"], result
    assert any("GTI table's own" in note for note in result["data"]["gti_warnings"] or []) == (
        clock != "inherited"
    )
    if clock == "milliseconds":
        assert any("Restored the GTIs" in note for note in result["data"]["gti_warnings"])
    events = state.get_event_data("selected")
    if mode in ("time", "absolute"):
        selected = np.flatnonzero((times >= 128) & (times < 160))
        expected_gti = np.array([[128, 160]]) + offset
        np.testing.assert_array_equal(
            result["data"]["lazy_loading_info"]["actual_range"], expected_gti[0]
        )
    else:
        selected = np.arange(len(times)) if mode == "full" else np.arange(65534, 65637)
        expected_gti = np.array([[0, 192], [224, 512]]) + offset
    np.testing.assert_array_equal(events.gti, expected_gti)
    np.testing.assert_array_equal(events.time, times[selected] + offset)
    np.testing.assert_array_equal(events.pi, 100 + selected % 200)
    if mode != "full":
        assert result["data"]["lazy_loading_info"]["total_file_duration"] == 480


@pytest.mark.parametrize("mode", ["full", "time", "index"])
@pytest.mark.parametrize("detectors", ["early", "late_detector", "late_detector_same_offset"])
def test_detector_gtis_intersect_after_clock_alignment(tmp_path, mode, detectors):
    path = tmp_path / "detectors.evt"
    times = _write_slice_observation(path, with_gti=False)
    ids = np.arange(len(times)) % 2 + 1
    if detectors != "early":
        ids[:65536] = 1
    with fits.open(path, mode="update") as hdus:
        hdus[1] = fits.BinTableHDU.from_columns(
            hdus[1].columns + fits.ColDefs([
                fits.Column(name="CCDNR", format="J", array=ids),
            ]), header=hdus[1].header,
        )
        for hdu in hdus:
            hdu.header.update(TELESCOP="XMM", INSTRUME="EPN")
        hdus[1].header["TIMEZERO"] = 12345.25
        first_zero = 12345.25 if detectors == "late_detector_same_offset" else 0
        for num, offset, start, stop in [
            (1, first_zero, 0, 500), (2, 12345.25, 16, 512), (3, 0, 32, 48),
        ]:
            table = fits.BinTableHDU.from_columns([
                fits.Column(name="START", format="D", array=[start + 12345.25 - offset]),
                fits.Column(name="STOP", format="D", array=[stop + 12345.25 - offset]),
            ], name=f"STDGTI{num:02d}")
            table.header.update(TIMEZERO=offset, TIMEUNIT="s")
            hdus.append(table)

    state = StateManager()
    result = _load_observation_slice(DataService(state), path, mode)
    assert result["success"], result
    events = state.get_event_data("selected")
    if mode == "time":
        selected = np.flatnonzero((times >= 144) & (times < 176))
        expected_gti = [[144, 176]]
    else:
        selected = np.arange(len(times)) if mode == "full" else np.arange(65534, 65637)
        expected_gti = [[16, 500]]
    np.testing.assert_array_equal(events.gti, np.array(expected_gti) + 12345.25)
    np.testing.assert_array_equal(events.time, times[selected] + 12345.25)
    np.testing.assert_array_equal(events.detector_id, ids[selected])
    assert any("after the first 100" in note for note in result["data"]["gti_warnings"]) == (
        detectors != "early"
    )
    if mode != "full":
        assert result["data"]["lazy_loading_info"]["total_file_duration"] == 484


def test_import_gti_warnings_stay_with_dataset_after_summary_and_roundtrip(tmp_path):
    from services.project_service import decode, encode

    path = tmp_path / "clock.evt"
    _write_slice_observation(path)
    with fits.open(path, mode="update") as hdus:
        hdus[1].header["TIMEZERO"] = 15
        hdus[2].header["TIMEZERO"] = 0
    state = StateManager()
    service = DataService(state)
    result = _load_observation_slice(service, path, "full")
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
    state.add_event_data("selected", EventList(time=[1, 2], gti=[[0, 3]]))
    assert "gti_warnings" not in service.list_event_lists()["data"][0]


@pytest.mark.parametrize("mode", ["full", "index", "time"])
def test_disjoint_corrected_gtis_do_not_imply_continuous_exposure(tmp_path, mode):
    path = tmp_path / "disjoint.evt"
    _write_slice_observation(path)
    with fits.open(path, mode="update") as hdus:
        hdus.append(hdus[2].copy())
        hdus[2].header["TIMEZERO"] = 0
        hdus[3].header["TIMEZERO"] = 1024
    state = StateManager()
    result = _load_observation_slice(DataService(state), path, mode)
    if mode == "time":
        assert not result["success"]
        assert not state.has_event_data("selected")
        return
    assert result["success"], result
    assert state.get_event_data("selected").gti.shape == (0, 2)
    assert result["data"]["gti_count"] == 0
    if mode == "index":
        assert result["data"]["lazy_loading_info"]["total_file_duration"] == 0


def _write_photon_units(path, header_unit, column_unit, *, with_gti=True, bounds=True):
    times = _write_slice_observation(path, with_gti=with_gti)
    units = {"s": 1, "ms": 1000, "us": 1000000}
    offset = 12345.25
    with fits.open(path, mode="update") as hdus:
        events = hdus["EVENTS"]
        events.columns["TIME"].unit = column_unit
        events.data["TIME"] = times * units[column_unit]
        factor = units[header_unit]
        events.header.update(
            TIMEUNIT=header_unit, TIMEZERO=offset * factor, TIMEDEL=factor / 256,
            TSTART=offset * factor, TSTOP=(offset + 512) * factor,
        )
        if not bounds:
            del events.header["TSTART"]
            del events.header["TSTOP"]
        if with_gti:
            hdus["GTI"].header.update(TIMEUNIT="ms", TIMEZERO=0)
            for column in ("START", "STOP"):
                hdus["GTI"].data[column] = (hdus["GTI"].data[column] + offset) * 1000
    return times + offset


@pytest.mark.parametrize("header_unit,column_unit", [("s", "ms"), ("ms", "s"), ("ms", "us"), ("ms", "ms")])
@pytest.mark.parametrize("mode", ["full", "index", "time", "absolute"])
def test_photon_units_keep_selection_timing_and_identity(tmp_path, header_unit, column_unit, mode):
    path = tmp_path / "units.evt"
    times = _write_photon_units(path, header_unit, column_unit)
    state = StateManager()
    service = DataService(state)
    if mode == "absolute":
        result = service.load_event_list_by_time_range(
            str(path), "selected", start_time=12473.25, end_time=12505.25, file_grant=_grant(path)
        )
    else:
        result = _load_observation_slice(service, path, mode)
    assert result["success"], result
    events = state.get_event_data("selected")
    if mode in ("time", "absolute"):
        selected = np.flatnonzero((times >= 12473.25) & (times < 12505.25))
        intervals = [[12473.25, 12505.25]]
        np.testing.assert_array_equal(result["data"]["lazy_loading_info"]["actual_range"], intervals[0])
    else:
        selected = np.arange(len(times)) if mode == "full" else np.arange(65534, 65637)
        intervals = [[12345.25, 12537.25], [12569.25, 12857.25]]
    np.testing.assert_array_equal(events.time, times[selected])
    np.testing.assert_array_equal(events.pi, 100 + selected % 200)
    np.testing.assert_array_equal(events.gti, intervals)
    assert events.dt == 1 / 256 and events.timezero == 12345.25
    assert (events.t_start, events.t_stop) == (12345.25, 12857.25)
    assert events.mjdref == 58000 and events.timesys == "tt"
    # Early 2.2 releases retain a mapping instead of a serialized FITS header.
    header = fits.Header.fromstring(events.header) if isinstance(events.header, str) else events.header
    assert header["TIMEUNIT"] == header_unit
    assert header["TUNIT1"] == column_unit
    if mode != "full":
        assert result["data"]["lazy_loading_info"]["total_file_duration"] == 480


@pytest.mark.parametrize("bounds", [True, False])
def test_photon_units_metadata_reports_seconds(tmp_path, bounds):
    path = tmp_path / "units.evt"
    times = _write_photon_units(path, "ms", "us", bounds=bounds)
    result = DataService(StateManager()).get_file_metadata(str(path), file_grant=_grant(path))
    assert result["success"], result
    meta = result["data"]
    expected = [12345.25, 12857.25] if bounds else [times[0], times[-1]]
    np.testing.assert_array_equal(meta["time_range"], expected)
    assert meta["duration"] == expected[1] - expected[0]
    assert meta["total_gti_time"] == 480
    np.testing.assert_array_equal(meta["gti_list"], [[12345.25, 12537.25], [12569.25, 12857.25]])


def test_photon_units_no_gti_duration_and_chunked_clock(tmp_path):
    path = tmp_path / "no-gti.evt"
    times = _write_photon_units(path, "ms", "us", with_gti=False)
    state = StateManager()
    result = _load_observation_slice(DataService(state), path, "index")
    assert result["success"], result
    np.testing.assert_array_equal(state.get_event_data("selected").time, times[65534:65637])
    assert result["data"]["lazy_loading_info"]["total_file_duration"] == times[-1] - times[0]


@pytest.mark.parametrize("mode", ["full", "time", "index"])
def test_split_event_zero_and_pixel_offset_use_header_units(tmp_path, mode):
    path = tmp_path / "split.evt"
    times = _write_slice_observation(path)
    with fits.open(path, mode="update") as hdus:
        hdus[1].header.update(TIMEZERI=12345, TIMEZERF=0.25, TIMEPIXR=0.0)
    state = StateManager()
    outcome = _load_observation_slice(DataService(state), path, mode)
    assert outcome["success"], outcome
    offset = 12345.25 + 0.5 / 256
    selected = {"full": slice(None), "index": slice(65534, 65637), "time": slice(32768, 40960)}[mode]
    events = state.get_event_data("selected")
    np.testing.assert_array_equal(events.time, times[selected] + offset)
    assert events.timezero == offset
    np.testing.assert_array_equal(
        events.gti, np.array([[128, 160]] if mode == "time" else [[0, 192], [224, 512]]) + offset
    )


@pytest.mark.parametrize("key,value", [("TIMESYS", "TDB"), ("MJDREF", 58500), ("TIMEREF", "SOLARSYSTEM")])
@pytest.mark.parametrize("mode", ["full", "index", "time"])
def test_clock_conflict_keeps_upstream_values_and_warns(tmp_path, key, value, mode):
    path = tmp_path / "reference.evt"
    times = _write_slice_observation(path)
    with fits.open(path, mode="update") as hdus:
        hdus[1].header.update(TIMEREF="LOCAL")
        hdus[2].header[key] = value
        hdus[2].header["TIMEZERO"] = 100
    state = StateManager()
    result = _load_observation_slice(DataService(state), path, mode)
    assert result["success"], result
    assert "could not be reconciled" in result["data"]["gti_warnings"][0]
    events = state.get_event_data("selected")
    index = {"full": slice(None), "time": slice(32768, 40960), "index": slice(65534, 65637)}[mode]
    np.testing.assert_array_equal(events.time, times[index])
    np.testing.assert_array_equal(events.gti, [[128, 160]] if mode == "time" else [[0, 192], [224, 512]])


def test_photon_clock_conversion_cancelled_in_second_block_never_publishes(tmp_path):
    import sys
    from services.event_gti_clock import EventClock

    path = tmp_path / "units.evt"
    _write_photon_units(path, "s", "ms")
    state = StateManager()
    cancelled = threading.Event()

    def cancel_after_block(frame, event, arg):
        if event == "return" and frame.f_code is EventClock.seconds.__code__:
            if len(arg) == 65536:
                cancelled.set()

    previous = sys.getprofile()
    try:
        sys.setprofile(cancel_after_block)
        result = _load_observation_slice(
            DataService(state), path, "full", _cancellation_check=cancelled.is_set
        )
    finally:
        sys.setprofile(previous)
    assert cancelled.is_set()
    assert not result["success"]
    assert state.list_event_names() == []


def test_photon_units_exact_edges_preserve_coincident_photons(tmp_path):
    path = tmp_path / "edges.evt"
    times = _write_photon_units(path, "s", "us")
    with fits.open(path, mode="update") as hdus:
        hdus[1].data["TIME"][65530:65542] = [255999500] * 4 + [256000000] * 4 + [256000500] * 4
    state = StateManager()
    service = DataService(state)
    assert _load_observation_slice(service, path, "full")["success"]
    full = state.get_event_data("selected")
    np.testing.assert_array_equal(full.time[:65530], times[:65530])
    lower, upper = float(full.time[65530]), float(full.time[65538])
    result = service.load_event_list_by_time_range(
        str(path), "window", start_time=lower, end_time=upper, file_grant=_grant(path)
    )
    assert result["success"], result
    expected = (full.time >= lower) & (full.time < upper)
    np.testing.assert_array_equal(state.get_event_data("window").time, full.time[expected])
    np.testing.assert_array_equal(state.get_event_data("window").pi, full.pi[expected])

@pytest.mark.parametrize("unit", ["s", "us"])
def test_scanning_event_units_does_not_copy_entire_fits_columns(tmp_path, unit):
    import tracemalloc

    path = tmp_path / "scan.evt"
    times = _write_slice_observation(path, nrows=524288)
    if unit == "us":
        with fits.open(path, mode="update") as hdus:
            hdus[1].columns["TIME"].unit = unit
            hdus[1].data["TIME"] = times * 1_000_000
    with data_service_module._partial_fits_reader(str(path), data_kind="times") as reader:
        # The reader has already mapped the table when the scan checks units.
        assert len(reader.data_hdu.data) == len(times)
        chunks = data_service_module._fits_time_chunks(
            reader, len(times), None, chunk_size=4096, window_bytes=12 * 4096
        )
        tracemalloc.start()
        try:
            first = next(chunks)
            second = next(chunks)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        np.testing.assert_array_equal(first, times[:4096])
        np.testing.assert_array_equal(second, times[4096:8192])
        # Each batch is 48 KiB. A single copy of TIME would be 4 MiB.
        assert peak < 2 * 1024**2


@pytest.mark.parametrize("header_unit,column_unit", [("s", "s"), ("ms", "us")])
@pytest.mark.parametrize("mode", ["full", "index", "time"])
def test_missing_observation_bounds_preserve_times_and_energy(tmp_path, header_unit, column_unit, mode):
    path = tmp_path / "no_bounds.evt"
    times = _write_photon_units(path, header_unit, column_unit, bounds=False)
    state = StateManager()
    result = _load_observation_slice(DataService(state), path, mode)
    assert result["success"], result
    events = state.get_event_data("selected")
    selected = {
        "full": np.arange(len(times)), "index": np.arange(65534, 65637),
        "time": np.arange(32768, 40960),
    }[mode]
    np.testing.assert_array_equal(events.time, times[selected])
    np.testing.assert_array_equal(events.pi, 100 + selected % 200)
    np.testing.assert_allclose(events.energy, (100 + selected % 200) / 100, rtol=1e-14)
    assert result["data"]["calibration"] == {"method": "reader_derived"}
    assert any("Missing TSTART" in note for note in result["data"]["gti_warnings"])
    assert events.t_start == times[0]
    assert events.t_stop == times[-1]


@pytest.mark.parametrize("mode", ["full", "index", "time"])
def test_split_observation_bounds_override_photon_fallback(tmp_path, mode):
    path = tmp_path / "split-epoch.evt"
    _write_photon_units(path, "ms", "us", bounds=False)
    with fits.open(path, mode="update") as hdus:
        hdus[1].header.update(TSTARTI=12345249, TSTARTF=0.5, TSTOPI=12857250, TSTOPF=0.5)
    state = StateManager()
    result = _load_observation_slice(DataService(state), path, mode)
    assert result["success"], result
    events = state.get_event_data("selected")
    assert events.t_start == np.longdouble("12345.2495")
    assert events.t_stop == np.longdouble("12857.2505")
    assert not any("Missing TSTART" in note for note in result["data"]["gti_warnings"])


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["direct", "single", "shared", "individual"])
async def test_scan_setting_reaches_each_ingestion_route(tmp_path, mode):
    from services.job_manager import JobManager
    from tests.test_process_jobs import _client, _wait
    from tests.test_workspace_workflow import _empty_app

    path = tmp_path / "scattered.evt"
    times = _write_slice_observation(path)
    with fits.open(path, mode="update") as hdus:
        times[61801] = 146.0
        hdus[1].data["TIME"] = times
    app = _empty_app()
    state = app.state.state_manager
    jobs = app.state.job_manager = JobManager(state, DataService(state), max_workers=1)
    item = dict(file_path=str(path), file_grant=_grant(path), name="selected", scan_all_times=True)
    params = dict(use_partial_loading=True, partial_mode="time_range",
                  time_range_start=128, time_range_end=160)
    if mode == "direct":
        endpoint = "/api/data/load-by-time-range"
        body = dict(**item, start_time=128, end_time=160)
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
        events = state.get_event_data("selected")
        np.testing.assert_array_equal(events.time, times[(times >= 128) & (times < 160)])
    finally:
        jobs.shutdown()


@pytest.mark.parametrize("kind", ["mixed", "missing", "unitless", "duplicate"])
def test_ingestion_response_normalizes_bounds_and_checks_channels(tmp_path, kind):
    from tests.test_io_utility_service import write_rmf

    events = tmp_path / "input.evt"
    response = tmp_path / "response.rmf"
    _write_event_fits(events)
    write_rmf(
        response, channels={"missing": (0, 3), "duplicate": (0, 0)}.get(kind, (1, 0)),
        e_min=(2000., 500.), e_max=(4., 1.5),
        units=(None, None) if kind == "unitless" else ("eV", "keV"),
    )
    state = StateManager()
    result = DataService(state).load_event_list(
        str(events), "source", fmt="ogip", rmf_file=str(response),
        file_grant=_grant(events), rmf_grant=_grant(response)
    )
    if kind == "mixed":
        assert result["success"], result
        data = state.get_event_data("source")
        np.testing.assert_allclose(data.energy, [1., 3.])
        np.testing.assert_array_equal(data.pi, [0, 1])
        assert data.rmf_conversion_provenance["energy_unit"] == "keV"
        assert str(tmp_path) not in repr(data.rmf_conversion_provenance)
    else:
        assert not result["success"]
        assert not state.has_event_data("source")
