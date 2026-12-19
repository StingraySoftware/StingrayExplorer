"""Registered-app smoke coverage for every Utilities category."""

import json
import math

import httpx
import numpy as np
import pytest

from main import (
    MAX_REQUEST_BODY_BYTES,
    MAX_SERIALIZED_VALIDATION_ERRORS,
    create_app,
)
from services.state_manager import StateManager
from tests.backend_auth import (
    TEST_BACKEND_AUTH_HEADERS,
    TEST_BACKEND_SESSION_SECRET,
)
from tests.mission_rxte import OBSERVATION, observed_window, reference_events
from tests.mission_session import grant, grant_session as grant_session, run_async


class _ChunkedBody(httpx.AsyncByteStream):
    """Stream a body without giving HTTPX a Content-Length value."""

    def __init__(self, size: int, chunk_size: int = 64 * 1024) -> None:
        self.size = size
        self.chunk_size = chunk_size

    async def __aiter__(self):
        remaining = self.size
        while remaining:
            size = min(remaining, self.chunk_size)
            yield b"x" * size
            remaining -= size


def _strict_json(response: httpx.Response):
    def reject_constant(value: str):
        raise AssertionError(f"Non-standard JSON constant in response: {value}")

    return json.loads(response.content, parse_constant=reject_constant)


@pytest.mark.asyncio
async def test_registered_utility_routes_execute_representative_operations():
    app = create_app(session_secret=TEST_BACKEND_SESSION_SECRET)
    state = app.state.state_manager = StateManager()
    events = observed_window(((0, 21), (26, 64)))
    state.add_event_data("m82", events)
    app.state.performance_monitor = None
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
        headers=TEST_BACKEND_AUTH_HEADERS,
    ) as client:
        responses = {
            "statistics": await client.post(
                "/api/utilities/statistics/gaussian",
                json={
                    "probability": 0.15865525393145707,
                    "sidedness": "one-sided",
                },
            ),
            "gti": await client.post(
                "/api/utilities/gti/validate",
                json={
                    "gtis": events.gti.astype(float).tolist(),
                    "time_reference": "relative_seconds",
                },
            ),
            "io": await client.get("/api/utilities/io/exportable-objects"),
            "mission_io": await client.get("/api/utilities/mission-io/capabilities"),
            "misc": await client.post(
                "/api/utilities/misc/window",
                json={"n_samples": 8, "window_type": "hamming"},
            ),
        }

    for category, response in responses.items():
        assert response.status_code == 200, (category, response.text)
        payload = response.json()
        assert set(("success", "data", "message", "error")) <= payload.keys()
        assert payload["success"] is True, (category, payload)

    assert math.isclose(responses["statistics"].json()["data"]["sigma"], 1.0)
    summary = responses["gti"].json()["data"]
    assert summary["interval_count"] == 2
    assert summary["total_exposure_s"] == float(np.diff(events.gti, axis=1).sum())
    item, = responses["io"].json()["data"]["objects"]
    assert item["name"] == "m82" and item["object_type"] == "event_list"
    assert item["row_count"] == len(events.time)
    assert item["exportable"]
    assert responses["mission_io"].json()["data"]["mission_count"] > 0
    assert len(responses["misc"].json()["data"]["window"]) == 8


@pytest.mark.asyncio
async def test_nonfinite_request_validation_is_itself_strict_json():
    app = create_app(session_secret=TEST_BACKEND_SESSION_SECRET)
    app.state.state_manager = StateManager()
    app.state.performance_monitor = None
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
        headers=TEST_BACKEND_AUTH_HEADERS,
    ) as client:
        response = await client.post(
            "/api/utilities/statistics/gaussian",
            content='{"probability":NaN,"sidedness":"one-sided"}',
            headers={"content-type": "application/json"},
        )

    assert response.status_code == 422
    payload = _strict_json(response)
    assert payload["detail"][0]["input"] is None
    assert "finite number" in payload["detail"][0]["msg"]


@pytest.mark.asyncio
@pytest.mark.parametrize("length_header", ["honest", "misleading", "missing"])
async def test_request_body_limit_rejects_declared_and_streamed_oversize_bodies(
    length_header,
):
    app = create_app(session_secret=TEST_BACKEND_SESSION_SECRET)
    transport = httpx.ASGITransport(app=app)
    oversized = MAX_REQUEST_BODY_BYTES + 1
    headers = {"content-type": "application/json"}

    if length_header == "missing":
        content = _ChunkedBody(oversized)
    else:
        content = b"x" * oversized
        if length_header == "misleading":
            headers["content-length"] = "1"

    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
        headers=TEST_BACKEND_AUTH_HEADERS,
    ) as client:
        response = await client.post(
            "/api/utilities/statistics/gaussian",
            content=content,
            headers=headers,
        )

    assert response.status_code == 413
    assert _strict_json(response) == {"detail": "Request body exceeds the 8 MiB limit"}


def test_request_body_limit_preserves_streaming_responses(grant_session):
    grant_session.submit(run_async, _actual_batch_stream).result(timeout=60)


async def _actual_batch_stream():
    app = create_app(session_secret=TEST_BACKEND_SESSION_SECRET)
    state = app.state.state_manager = StateManager()
    app.state.performance_monitor = None
    original = reference_events()
    transport = httpx.ASGITransport(app=app)
    selected = str(OBSERVATION)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
        headers=TEST_BACKEND_AUTH_HEADERS,
    ) as client:
        response = await client.post("/api/data/load-batch-stream", json={
            "use_same_settings": False,
            "files": [
                {"name": "complete", "file_path": selected, "file_grant": grant(OBSERVATION, "read")},
                {"name": "subset", "file_path": selected, "file_grant": grant(OBSERVATION, "read"),
                 "use_partial_loading": True, "partial_mode": "event_count",
                 "event_start_index": 123, "event_count": 478},
            ],
        })
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    messages = [json.loads(line[len("data: "):]) for line in response.text.splitlines() if line.startswith("data: ")]
    assert [message["type"] for message in messages] == ["file_complete", "file_complete", "complete"]
    assert {message["name"] for message in messages[:-1]} == {"complete", "subset"}
    assert all(message["success"] for message in messages[:-1])
    assert messages[-1]["success_count"] == 2 and messages[-1]["failure_count"] == 0
    assert messages[-1]["total_events"] == len(original.time) + 478
    for name, rows in (("complete", slice(None)), ("subset", slice(123, 601))):
        stored = state.get_event_data(name)
        for field in ("time", "pi", "energy", "detector_id"):
            np.testing.assert_array_equal(getattr(stored, field), getattr(original, field)[rows])


@pytest.mark.asyncio
async def test_validation_response_does_not_echo_large_rejected_input():
    app = create_app(session_secret=TEST_BACKEND_SESSION_SECRET)
    app.state.state_manager = StateManager()
    app.state.performance_monitor = None
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
        headers=TEST_BACKEND_AUTH_HEADERS,
    ) as client:
        response = await client.post(
            "/api/utilities/statistics/gaussian",
            json={"probability": 0.5, "sidedness": "x" * 1_000_000},
        )

    assert response.status_code == 422
    assert len(response.content) < 4_096
    payload = _strict_json(response)
    assert payload["detail"][0]["input"] is None
    assert "x" * 1_000 not in response.text


@pytest.mark.asyncio
async def test_validation_response_caps_the_number_of_serialized_errors():
    app = create_app(session_secret=TEST_BACKEND_SESSION_SECRET)
    app.state.state_manager = StateManager()
    app.state.performance_monitor = None
    transport = httpx.ASGITransport(app=app)
    invalid_values = [False] * (MAX_SERIALIZED_VALIDATION_ERRORS + 25)

    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
        headers=TEST_BACKEND_AUTH_HEADERS,
    ) as client:
        response = await client.post(
            "/api/utilities/misc/rebin/linear",
            json={"x": invalid_values, "y": invalid_values, "dx_new": 1.0},
        )

    assert response.status_code == 422
    payload = _strict_json(response)
    assert len(payload["detail"]) == MAX_SERIALIZED_VALIDATION_ERRORS + 1
    assert payload["detail"][-1]["type"] == "validation_errors_omitted"
    assert all(error["input"] is None for error in payload["detail"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "payload"),
    [
        (
            "/api/utilities/gti/validate",
            {"gtis": [[False, 2.0]], "time_reference": "relative_seconds"},
        ),
        (
            "/api/utilities/gti/validate",
            {"gtis": [["0", 2.0]], "time_reference": "relative_seconds"},
        ),
        (
            "/api/utilities/io/convert-pi",
            {"rmf_path": "/tmp/test.rmf", "rmf_grant": "grant", "pi_values": [True]},
        ),
        (
            "/api/utilities/io/convert-pi",
            {"rmf_path": "/tmp/test.rmf", "rmf_grant": "grant", "pi_values": ["2"]},
        ),
        (
            "/api/utilities/mission-io/convert-pi",
            {"pi_values": [True], "mission_override": "NICER"},
        ),
        (
            "/api/utilities/mission-io/convert-pi",
            {"pi_values": [2.0], "mission_override": "NICER", "epoch_mjd": "50000"},
        ),
    ],
)
async def test_utility_request_models_reject_coercion_dependent_values(path, payload):
    app = create_app(session_secret=TEST_BACKEND_SESSION_SECRET)
    app.state.state_manager = StateManager()
    app.state.performance_monitor = None
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
        headers=TEST_BACKEND_AUTH_HEADERS,
    ) as client:
        response = await client.post(path, json=payload)

    assert response.status_code == 422
