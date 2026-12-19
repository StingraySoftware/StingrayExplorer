"""Regression coverage for the EventList format security boundary."""

from collections.abc import Callable
from contextlib import contextmanager
from functools import lru_cache
import asyncio
import secrets
import sys
from typing import Any

import httpx
import pytest
from pydantic import BaseModel, ValidationError

import services.data_service as data_service_module
from main import create_app
from models.event_formats import (
    CANONICAL_INPUT_EVENT_FORMATS,
    INPUT_EVENT_FORMATS,
    OUTPUT_EVENT_FORMATS,
    require_input_event_format,
    require_output_event_format,
)
from routes.data_routes import (
    BatchLoadEventListRequest,
    GetFileMetadataRequest,
    LoadByEventCountRequest,
    LoadByTimeRangeRequest,
    LoadEventListFromUrlRequest,
    LoadEventListRequest,
    SingleFileConfig,
)
from routes.job_routes import (
    FileConfig,
    SubmitBatchJobRequest,
    SubmitLoadJobRequest,
    SubmitUrlJobRequest,
)
from services.data_service import DataService
from services.job_manager import JobManager
from services.state_manager import StateManager
from tests.mission_nicer import OBSERVATION, checked_observation
from tests.mission_rxte import observed_window
from tests.mission_session import grant, grant_session as grant_session, run_async


UNSAFE_FORMATS = ("pickle", "unknown-format", "votable", "evt")
MISSION_URL = (
    "https://heasarc.gsfc.nasa.gov/FTP/nicer/data/obs/2019_12/2300020114/"
    "xti/event_cl/ni2300020114_0mpu7_cl.evt.gz"
)


@lru_cache(maxsize=1)
def _verified_path():
    checked_observation()
    return OBSERVATION.resolve()


def _native_inputs():
    path = _verified_path()
    return str(path), grant(path, "read"), path.stat().st_size


@pytest.fixture(scope="module")
def native_inputs(grant_session):
    return grant_session.submit(_native_inputs).result(timeout=60)

RequestBuilder = Callable[[str, str, str], BaseModel]
REQUEST_BUILDERS: tuple[tuple[str, RequestBuilder], ...] = (
    (
        "data-load",
        lambda fmt, path, token: LoadEventListRequest(
            file_path=path,
            file_grant=token,
            name="events",
            fmt=fmt,
        ),
    ),
    (
        "data-load-url",
        lambda fmt, path, token: LoadEventListFromUrlRequest(
            url=MISSION_URL, name="events", fmt=fmt
        ),
    ),
    (
        "data-time-range",
        lambda fmt, path, token: LoadByTimeRangeRequest(
            file_path=path,
            file_grant=token,
            name="events",
            start_time=187470933.0,
            end_time=187470953.0,
            fmt=fmt,
        ),
    ),
    (
        "data-event-count",
        lambda fmt, path, token: LoadByEventCountRequest(
            file_path=path,
            file_grant=token,
            name="events",
            fmt=fmt,
        ),
    ),
    (
        "data-metadata",
        lambda fmt, path, token: GetFileMetadataRequest(
            file_path=path,
            file_grant=token,
            fmt=fmt,
        ),
    ),
    (
        "data-batch-item",
        lambda fmt, path, token: SingleFileConfig(
            file_path=path,
            file_grant=token,
            name="events",
            fmt=fmt,
        ),
    ),
    (
        "data-batch-shared",
        lambda fmt, path, token: BatchLoadEventListRequest(
            files=[
                {
                    "file_path": path,
                    "file_grant": token,
                    "name": "events",
                }
            ],
            shared_fmt=fmt,
        ),
    ),
    (
        "data-batch-per-file",
        lambda fmt, path, token: BatchLoadEventListRequest(
            files=[
                {
                    "file_path": path,
                    "file_grant": token,
                    "name": "events",
                    "fmt": fmt,
                }
            ],
            use_same_settings=False,
        ),
    ),
    (
        "job-load",
        lambda fmt, path, token: SubmitLoadJobRequest(
            file_path=path,
            file_grant=token,
            name="events",
            fmt=fmt,
        ),
    ),
    (
        "job-batch-item",
        lambda fmt, path, token: FileConfig(
            file_path=path,
            file_grant=token,
            name="events",
            fmt=fmt,
        ),
    ),
    (
        "job-batch-shared",
        lambda fmt, path, token: SubmitBatchJobRequest(
            files=[
                {
                    "file_path": path,
                    "file_grant": token,
                    "name": "events",
                }
            ],
            shared_fmt=fmt,
        ),
    ),
    (
        "job-batch-per-file",
        lambda fmt, path, token: SubmitBatchJobRequest(
            files=[
                {
                    "file_path": path,
                    "file_grant": token,
                    "name": "events",
                    "fmt": fmt,
                }
            ],
            use_same_settings=False,
        ),
    ),
    (
        "job-url",
        lambda fmt, path, token: SubmitUrlJobRequest(
            url=MISSION_URL, name="events", fmt=fmt
        ),
    ),
)


@pytest.mark.parametrize("unsafe_format", UNSAFE_FORMATS)
@pytest.mark.parametrize(
    ("_case", "build_request"),
    REQUEST_BUILDERS,
    ids=[case for case, _builder in REQUEST_BUILDERS],
)
def test_request_models_reject_unsafe_input_formats(
    _case: str, build_request: RequestBuilder, unsafe_format: str, native_inputs
) -> None:
    path, token, _ = native_inputs
    with pytest.raises(ValidationError):
        build_request(unsafe_format, path, token)


@pytest.mark.parametrize("fmt", sorted(INPUT_EVENT_FORMATS))
@pytest.mark.parametrize(
    ("_case", "build_request"),
    REQUEST_BUILDERS,
    ids=[case for case, _builder in REQUEST_BUILDERS],
)
def test_request_models_preserve_supported_input_formats(
    _case: str, build_request: RequestBuilder, fmt: str, native_inputs
) -> None:
    path, token, _ = native_inputs
    data = build_request(fmt, path, token).model_dump()
    if "per-file" in _case:
        actual_format = data["files"][0]["fmt"]
    else:
        actual_format = data["shared_fmt" if "shared" in _case else "fmt"]
    assert actual_format == fmt


def test_batch_job_file_format_defaults_to_ogip_instead_of_none(native_inputs) -> None:
    path, token, _ = native_inputs
    config = FileConfig(
        file_path=path,
        file_grant=token,
        name="events",
    )
    assert config.fmt == "ogip"


@contextmanager
def _no_io_or_state_access(state, *, extra=()):
    """Observe genuine admission boundaries, stopping any unexpected I/O before it runs."""
    from concurrent.futures import ThreadPoolExecutor
    from services.remote_source import RemoteSourceClient
    from services.utility_helpers import open_verified_read_grant

    forbidden = (
        open_verified_read_grant.__wrapped__.__code__,
        data_service_module._open_granted_source.__wrapped__.__code__,
        RemoteSourceClient.__init__.__code__,
        httpx.AsyncClient.__init__.__code__,
        data_service_module.tempfile.NamedTemporaryFile.__code__,
        data_service_module.tempfile.SpooledTemporaryFile.__init__.__code__,
        data_service_module.os.path.getsize.__code__,
        data_service_module.os.makedirs.__code__,
        data_service_module.fits.open.__code__,
        data_service_module.FITSTimeseriesReader.__init__.__code__,
        data_service_module.EventList.read.__func__.__code__,
        ThreadPoolExecutor.__init__.__code__,
        ThreadPoolExecutor.submit.__code__,
        DataService._detect_fits_file_type.__code__,
        asyncio.to_thread.__code__,
        *extra,
    )

    def observe(frame, event, result):
        if event != "call":
            return
        if frame.f_code in forbidden or frame.f_locals.get("self") is state:
            raise AssertionError(
                f"Admission unexpectedly reached {frame.f_code.co_name} before validating the format"
            )

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        yield
    finally:
        sys.setprofile(previous)


@lru_cache(maxsize=1)
def _real_events():
    return observed_window()


def _real_state():
    state = StateManager()
    events = _real_events().apply_mask(slice(0, 20))
    state.add_event_data("keep", events)
    return state


@pytest.mark.parametrize(
    "endpoint", ["/api/data/load-url", "/api/data/load-url-stream"]
)
@pytest.mark.parametrize("unsafe_format", UNSAFE_FORMATS)
def test_url_routes_reject_unsafe_format_before_network(endpoint, unsafe_format, grant_session):
    grant_session.submit(run_async, _url_routes_reject_unsafe_format, endpoint, unsafe_format).result(timeout=60)


async def _url_routes_reject_unsafe_format(endpoint, unsafe_format):
    session_secret = secrets.token_hex(40)
    app = create_app(session_secret=session_secret)
    state = _real_state()
    app.state.state_manager = state
    app.state.performance_monitor = None
    before = state.workspace_status()
    # HTTPX is the actual local ASGI client; create it before observing
    # network and scientific service admission, then verify the route's 422.
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"X-Stingray-Session": session_secret},
    ) as client:
        with _no_io_or_state_access(state, extra=(
            DataService.load_event_list_from_url.__code__,
            DataService.load_event_list_from_url_stream.__code__,
        )):
            response = await client.post(
                endpoint,
                json={"url": MISSION_URL, "name": "events", "fmt": unsafe_format},
            )
    assert response.status_code == 422
    assert state.workspace_status() == before


ServiceCall = Callable[[DataService, str, str, str, int], Any]
DIRECT_SERVICE_CALLS: tuple[tuple[str, ServiceCall], ...] = (
    (
        "local-load",
        lambda service, fmt, path, token, size: service.load_event_list(
            path, "events", fmt=fmt, file_grant=token
        ),
    ),
    (
        "url-load",
        lambda service, fmt, path, token, size: service.load_event_list_from_url(
            MISSION_URL, "events", fmt=fmt
        ),
    ),
    (
        "time-range",
        lambda service, fmt, path, token, size: service.load_event_list_by_time_range(
            path, "events", 187470933.0, 187470953.0, fmt=fmt, file_grant=token
        ),
    ),
    (
        "event-count",
        lambda service, fmt, path, token, size: service.load_event_list_by_event_count(
            path, "events", fmt=fmt, file_grant=token
        ),
    ),
    (
        "metadata",
        lambda service, fmt, path, token, size: service.get_file_metadata(path, fmt=fmt, file_grant=token),
    ),
    (
        "memory-estimate",
        lambda service, fmt, path, token, size: service._estimate_memory_usage(size, fmt=fmt),
    ),
    (
        "memory-safety",
        lambda service, fmt, path, token, size: service._can_load_safely(size, fmt=fmt),
    ),
    (
        "batch-shared",
        lambda service, fmt, path, token, size: service.load_batch_event_lists(
            [{"file_path": path, "file_grant": token, "name": "events"}],
            shared_fmt=fmt,
        ),
    ),
    (
        "batch-item",
        lambda service, fmt, path, token, size: service.load_batch_event_lists(
            [
                {
                    "file_path": path,
                    "file_grant": token,
                    "name": "events",
                    "fmt": fmt,
                }
            ],
            use_same_settings=False,
        ),
    ),
    (
        "batch-ignored-item",
        lambda service, fmt, path, token, size: service.load_batch_event_lists(
            [
                {
                    "file_path": path,
                    "file_grant": token,
                    "name": "events",
                    "fmt": fmt,
                }
            ],
            shared_fmt="ogip",
        ),
    ),
)


@pytest.mark.parametrize("unsafe_format", UNSAFE_FORMATS)
@pytest.mark.parametrize("case", [case for case, _ in DIRECT_SERVICE_CALLS])
def test_direct_data_service_rejects_unsafe_input_before_io(case, unsafe_format, grant_session):
    grant_session.submit(_direct_data_service_rejects_unsafe_input, case, unsafe_format).result(timeout=60)


def _direct_data_service_rejects_unsafe_input(case, unsafe_format):
    path, token, size = _native_inputs()
    state = _real_state()
    before = state.workspace_status()
    service = DataService(state)
    invoke = dict(DIRECT_SERVICE_CALLS)[case]
    with _no_io_or_state_access(state):
        with pytest.raises(ValueError, match="Unsupported input EventList format"):
            invoke(service, unsafe_format, path, token, size)
    assert state.workspace_status() == before


@pytest.mark.parametrize("unsafe_format", UNSAFE_FORMATS)
@pytest.mark.parametrize("stream_kind", ["url", "batch-shared", "batch-item"])
def test_direct_streaming_services_reject_unsafe_input_before_io(unsafe_format, stream_kind, grant_session):
    grant_session.submit(run_async, _direct_streaming_services_reject_unsafe_input, unsafe_format, stream_kind).result(timeout=60)


async def _direct_streaming_services_reject_unsafe_input(unsafe_format, stream_kind):
    path, token, _ = _native_inputs()
    state = _real_state()
    before = state.workspace_status()
    service = DataService(state)
    item = {"file_path": path, "file_grant": token, "name": "events"}
    if stream_kind == "url":
        stream = service.load_event_list_from_url_stream(MISSION_URL, "events", fmt=unsafe_format)
    elif stream_kind == "batch-shared":
        stream = service.load_batch_event_lists_stream([item], shared_fmt=unsafe_format)
    else:
        stream = service.load_batch_event_lists_stream(
            [dict(item, fmt=unsafe_format)], use_same_settings=False,
        )

    with _no_io_or_state_access(state):
        with pytest.raises(ValueError, match="Unsupported input EventList format"):
            await anext(stream)
    assert state.workspace_status() == before


def test_legacy_data_save_surface_is_retired() -> None:
    app = create_app(session_secret=secrets.token_hex(40))
    route_paths = {
        (method, route.path)
        for route in app.routes
        for method in getattr(route, "methods", set())
    }
    assert ("POST", "/api/data/save") not in route_paths
    assert not hasattr(DataService, "save_event_list")


JobCall = Callable[[JobManager, str, str, str], Any]
DIRECT_JOB_CALLS: tuple[tuple[str, JobCall], ...] = (
    (
        "load",
        lambda manager, fmt, path, token: manager.submit_load_job(
            path, "events", fmt=fmt, file_grant=token
        ),
    ),
    (
        "url",
        lambda manager, fmt, path, token: manager.submit_url_load_job(
            MISSION_URL, "events", fmt=fmt
        ),
    ),
    (
        "batch-shared",
        lambda manager, fmt, path, token: manager.submit_batch_load_job(
            [{"file_path": path, "file_grant": token, "name": "events"}],
            shared_fmt=fmt,
        ),
    ),
    (
        "batch-item",
        lambda manager, fmt, path, token: manager.submit_batch_load_job(
            [
                {
                    "file_path": path,
                    "file_grant": token,
                    "name": "events",
                    "fmt": fmt,
                }
            ],
            use_same_settings=False,
        ),
    ),
    (
        "batch-ignored-item",
        lambda manager, fmt, path, token: manager.submit_batch_load_job(
            [
                {
                    "file_path": path,
                    "file_grant": token,
                    "name": "events",
                    "fmt": fmt,
                }
            ],
            shared_fmt="ogip",
        ),
    ),
)


@pytest.mark.parametrize("unsafe_format", UNSAFE_FORMATS)
@pytest.mark.parametrize("case", [case for case, _ in DIRECT_JOB_CALLS])
def test_job_manager_rejects_unsafe_formats_before_scheduling(case, unsafe_format, grant_session):
    grant_session.submit(_job_manager_rejects_unsafe_formats, case, unsafe_format).result(timeout=60)


def _job_manager_rejects_unsafe_formats(case, unsafe_format):
    path, token, _ = _native_inputs()
    state = _real_state()
    before = state.workspace_status()
    manager = JobManager(state, DataService(state), max_workers=1)
    invoke = dict(DIRECT_JOB_CALLS)[case]
    try:
        with _no_io_or_state_access(state, extra=(JobManager._pin_read.__code__,)):
            with pytest.raises(ValueError, match="Unsupported input EventList format"):
                invoke(manager, unsafe_format, path, token)
        assert not manager._executor._threads
        assert manager.list_jobs() == []
        assert manager._futures == {}
        assert manager._update_queue.empty()
        assert state.workspace_status() == before
    finally:
        manager.shutdown()


@pytest.mark.parametrize("fmt", sorted(INPUT_EVENT_FORMATS))
def test_format_policy_preserves_supported_input_values(fmt: str) -> None:
    expected = "ogip" if fmt == "hea" else fmt
    assert require_input_event_format(fmt) == expected


def test_hea_is_only_a_compatibility_alias() -> None:
    assert "hea" in INPUT_EVENT_FORMATS
    assert "hea" not in CANONICAL_INPUT_EVENT_FORMATS
    assert require_input_event_format("hea") == "ogip"


@pytest.mark.parametrize("fmt", sorted(OUTPUT_EVENT_FORMATS))
def test_format_policy_preserves_supported_output_values(fmt: str) -> None:
    assert require_output_event_format(fmt) == fmt
