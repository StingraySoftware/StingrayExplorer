"""Portable HEASARC download boundary checks.

Genuine transfers are tested in check_heasarc_live. The controlled local
failure responses here carry the original measured NICER observation bytes.
"""

from __future__ import annotations

from contextlib import asynccontextmanager, contextmanager
from hashlib import sha256
from itertools import accumulate
import json
from unittest.mock import patch

import httpx
import pytest
import services.archive_service as archive_module
from fastapi import Request
from main import BACKEND_SESSION_HEADER, create_app
from pydantic import ValidationError
from routes.archive_routes import DownloadToDiskRequest, download_to_disk
from services.archive_service import (
    ARCHIVE_DOWNLOAD_CHUNK_BYTES,
    ARCHIVE_DOWNLOAD_TIMEOUTS,
    MAX_ARCHIVE_DOWNLOAD_BYTES,
    ArchiveService,
)
from services.remote_source import (
    HEASARC_ARCHIVE_POLICY,
    RemoteResponseInfo,
    RemoteSourceError,
)
from services.state_manager import StateManager
from tests.mission_nicer import OBSERVATION, SHA256
from tests.mission_session import grant, grant_session as grant_session, run_async

TEST_SECRET = "archive-download-test-secret-that-is-at-least-32-bytes"
APPROVED_URL = "https://heasarc.gsfc.nasa.gov/FTP/nicer/data/obs/2019_12/2300020114/xti/event_cl/ni2300020114_0mpu7_cl.evt.gz"
SESSION_SECRET = "archive-download-session-secret-at-least-32-bytes"
DOWNLOAD_ROUTE = "/api/archive/download-to-disk"


def _measured_archive_bytes():
    body = OBSERVATION.read_bytes()
    assert sha256(body).hexdigest() == SHA256
    assert APPROVED_URL.endswith(OBSERVATION.name)
    return body


class _ControlledArchiveResponse:
    """Local response boundary only; the actual archive writer still owns publication."""

    def __init__(self, chunks, content_length, status_code, failure, url):
        self.chunks = chunks
        self.failure = failure
        self.url = url
        self.calls = 0
        self.bytes_yielded = 0
        self.info = RemoteResponseInfo(
            display_url=APPROVED_URL,
            status_code=status_code,
            content_length=content_length,
            content_type="application/gzip",
            redirect_count=0,
        )

    @asynccontextmanager
    async def stream(self, url, *, max_bytes, cancellation_check=None):
        assert url == self.url
        assert max_bytes == MAX_ARCHIVE_DOWNLOAD_BYTES
        self.calls += 1
        yield self

    async def aiter_bytes(self):
        for chunk in self.chunks:
            self.bytes_yielded += len(chunk)
            yield chunk
        if self.failure is not None:
            raise self.failure


@contextmanager
def _controlled_response(
    chunks, *, content_length, status_code=200, failure=None, url=APPROVED_URL
):
    response = _ControlledArchiveResponse(
        chunks, content_length, status_code, failure, url
    )

    def create_client(policy, **kwargs):
        assert policy is HEASARC_ARCHIVE_POLICY
        assert kwargs == {
            "timeouts": ARCHIVE_DOWNLOAD_TIMEOUTS,
            "max_redirects": 5,
            "chunk_size": ARCHIVE_DOWNLOAD_CHUNK_BYTES,
        }
        return response

    # Confine the controlled response to this disposable, grant-owning process.
    # No HTTP request leaves it. All service and publication logic stays real.
    with patch.object(archive_module, "RemoteSourceClient", create_client):
        yield response


async def _download_events(destination, url=APPROVED_URL):
    return [
        event
        async for event in ArchiveService(StateManager()).download_file_to_disk(
            url=url,
            destination_path=str(destination),
            destination_grant=grant(destination, "write"),
        )
    ]


def test_download_request_requires_a_strict_bounded_grant():
    with pytest.raises(ValidationError):
        DownloadToDiskRequest.model_validate(
            {"url": APPROVED_URL, "destination_path": "/tmp/download.evt"}
        )
    with pytest.raises(ValidationError):
        DownloadToDiskRequest.model_validate(
            {
                "url": APPROVED_URL,
                "destination_path": "/tmp/download.evt",
                "destination_grant": "grant",
                "unexpected": True,
            }
        )
    with pytest.raises(ValidationError):
        DownloadToDiskRequest.model_validate(
            {
                "url": APPROVED_URL,
                "destination_path": "/tmp/download.evt",
                "destination_grant": "x" * 513,
            }
        )


@pytest.mark.asyncio
async def test_route_does_not_reflect_missing_or_malformed_grants(
    tmp_path, state_manager
):
    destination = tmp_path / "private-destination.evt"
    malformed = "malformed-secret-grant"
    app = create_app(
        session_secret=SESSION_SECRET,
        file_grant_secret=TEST_SECRET,
    )
    app.state.state_manager = state_manager
    app.state.performance_monitor = None
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={BACKEND_SESSION_HEADER: SESSION_SECRET},
    ) as client:
        missing = await client.post(
            DOWNLOAD_ROUTE,
            json={
                "url": APPROVED_URL,
                "destination_path": str(destination),
            },
        )
        rejected = await client.post(
            DOWNLOAD_ROUTE,
            json={
                "url": APPROVED_URL,
                "destination_path": str(destination),
                "destination_grant": malformed,
            },
        )

    assert missing.status_code == 422
    assert str(destination) not in missing.text
    assert rejected.status_code == 200
    assert "authorization is invalid" in rejected.text
    assert str(destination) not in rejected.text
    assert malformed not in rejected.text
    assert not destination.exists()


def test_disconnect_after_publication_suppresses_sse_but_preserves_commit(
    grant_session, tmp_path
):
    grant_session.submit(run_async, _disconnect_after_publication, tmp_path).result(
        timeout=60
    )


async def _disconnect_after_publication(tmp_path):
    body = _measured_archive_bytes()
    chunks = [
        body[offset : offset + ARCHIVE_DOWNLOAD_CHUNK_BYTES]
        for offset in range(0, len(body), ARCHIVE_DOWNLOAD_CHUNK_BYTES)
    ]
    destination = tmp_path / "committed.evt.gz"

    async def receive():
        if destination.exists():
            return {"type": "http.disconnect"}
        return {"type": "http.request", "body": b"", "more_body": False}

    request = Request(
        {"type": "http", "method": "POST", "path": DOWNLOAD_ROUTE}, receive
    )
    with _controlled_response(chunks, content_length=len(body)) as remote:
        response = await download_to_disk(
            DownloadToDiskRequest(
                url=APPROVED_URL,
                destination_path=str(destination),
                destination_grant=grant(destination, "write"),
            ),
            request,
            ArchiveService(StateManager()),
        )
        receipts = [
            json.loads(chunk.removeprefix("data: "))
            async for chunk in response.body_iterator
        ]
        assert await request.is_disconnected()
        assert [receipt["type"] for receipt in receipts] == ["progress"] * len(chunks)
        assert [receipt["bytes_downloaded"] for receipt in receipts] == list(
            accumulate(map(len, chunks))
        )
        assert all(receipt["total_bytes"] == len(body) for receipt in receipts)
        assert destination.read_bytes() == body
        assert list(tmp_path.glob(".stingray-export-*")) == []

        replay = await _download_events(destination)
        assert replay == [
            {"type": "error", "error": "A file already exists at the selected destination"}
        ]
        assert remote.calls == 1 and remote.bytes_yielded == len(body)
        assert destination.read_bytes() == body
        assert list(tmp_path.glob(".stingray-export-*")) == []


@pytest.mark.parametrize(
    "expected_error",
    [
        pytest.param(
            "The HEASARC download failed validation",
            id="failure1-The HEASARC download failed validation",
        )
    ],
)
def test_cancel_or_remote_failure_cleans_only_private_staging(
    expected_error, grant_session, tmp_path
):
    grant_session.submit(
        run_async, _remote_failure_after_partial, tmp_path, expected_error
    ).result(timeout=60)


async def _remote_failure_after_partial(tmp_path, expected_error):
    body = _measured_archive_bytes()
    partial = body[:ARCHIVE_DOWNLOAD_CHUNK_BYTES]
    destination = tmp_path / "download.evt.gz"
    unrelated = tmp_path / "unrelated.evt.gz"
    unrelated.write_bytes(body)
    url = APPROVED_URL + "?qualification=not-for-events"
    failure = RemoteSourceError(
        f"Controlled failure with private path {destination} and leaked public marker"
    )
    with _controlled_response(
        [partial], content_length=len(body), failure=failure, url=url
    ) as remote:
        events = await _download_events(destination, url)

    assert [event["type"] for event in events] == ["progress", "error"]
    assert events[0]["bytes_downloaded"] == remote.bytes_yielded == len(partial)
    assert events[0]["total_bytes"] == len(body) and remote.calls == 1
    assert events[-1] == {"type": "error", "error": expected_error}
    assert not destination.exists()
    assert unrelated.read_bytes() == body
    assert list(tmp_path.glob(".stingray-export-*")) == []
    serialized = json.dumps(events)
    assert str(destination) not in serialized
    assert "private" not in serialized
    assert "not-for-events" not in serialized
    assert "leaked" not in serialized


def test_content_length_mismatch_never_publishes(grant_session, tmp_path):
    grant_session.submit(run_async, _content_length_mismatch, tmp_path).result(
        timeout=60
    )


async def _content_length_mismatch(tmp_path):
    body = _measured_archive_bytes()
    partial = body[:ARCHIVE_DOWNLOAD_CHUNK_BYTES]
    destination = tmp_path / "download.evt.gz"
    with _controlled_response([partial], content_length=len(body)) as remote:
        events = await _download_events(destination)

    assert [event["type"] for event in events] == ["progress", "error"]
    assert events[0]["bytes_downloaded"] == remote.bytes_yielded == len(partial)
    assert events[0]["total_bytes"] == len(body) and remote.calls == 1
    assert events[-1] == {"type": "error", "error": "The HEASARC download failed validation"}
    assert not destination.exists()
    assert list(tmp_path.glob(".stingray-export-*")) == []


def test_partial_content_response_is_never_published(grant_session, tmp_path):
    grant_session.submit(run_async, _partial_content_response, tmp_path).result(
        timeout=60
    )


async def _partial_content_response(tmp_path):
    partial = _measured_archive_bytes()[:ARCHIVE_DOWNLOAD_CHUNK_BYTES]
    destination = tmp_path / "download.evt.gz"
    with _controlled_response([partial], content_length=len(partial), status_code=206) as remote:
        events = await _download_events(destination)

    assert events == [{"type": "error", "error": "The HEASARC download failed validation"}]
    assert remote.calls == 1 and remote.bytes_yielded == 0
    assert not destination.exists()
    assert list(tmp_path.glob(".stingray-export-*")) == []


def test_non_heasarc_url_is_rejected_without_leaking_query(grant_session, tmp_path):
    grant_session.submit(run_async, _refuse_non_heasarc_url, tmp_path).result(
        timeout=60
    )


async def _refuse_non_heasarc_url(tmp_path):
    destination = tmp_path / "ni2300020114_0mpu7_cl.evt.gz"
    marker = "PUBLIC-QUALIFICATION-MARKER"
    service = ArchiveService(StateManager())
    outside = APPROVED_URL.replace("heasarc.gsfc.nasa.gov", "evil.example")
    events = [
        event
        async for event in service.download_file_to_disk(
            url=f"{outside}?qualification={marker}",
            destination_path=str(destination),
            destination_grant=grant(destination, "write"),
        )
    ]
    assert events == [
        {
            "type": "error",
            "error": "The selected URL is not an approved HEASARC archive download",
        }
    ]
    assert marker not in json.dumps(events) and not destination.exists()
