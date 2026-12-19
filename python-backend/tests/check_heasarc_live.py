"""Opt-in HEASARC qualification with NASA's measured NICER observation.

Run with ``python -m tests.check_heasarc_live browse``, ``download``,
``disconnect``, ``concurrency``, ``publication`` or ``refusal`` from python-backend. The download checks cancel one genuine
partial transfer, then complete one authenticated SSE download into an isolated
temporary directory. The disconnect check closes a second, larger live transfer
after the first SSE progress event, before publication is possible. Concurrency
holds two measured partial transfers while duplicate and over-capacity requests
are refused. Publication closes an HTTP response at the commit point of a
distinct small NICER orbit product and verifies the retained FITS artifact.
Refusal obtains an actual HEASARC error for an unavailable object and checks
redaction and unrelated-file preservation.
Ordinary pytest runs require no archive network access.
"""

import argparse
import asyncio
from contextlib import AsyncExitStack, aclosing, asynccontextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import tempfile
import threading

import httpx
import numpy as np
import uvicorn
from astropy.io import fits
from starlette.requests import Request

from services.archive_service import (
    ARCHIVE_DOWNLOAD_COORDINATOR,
    MAX_AGGREGATE_ARCHIVE_DOWNLOAD_BYTES,
    MAX_ARCHIVE_DOWNLOAD_BYTES,
    MAX_CONCURRENT_ARCHIVE_DOWNLOADS,
    ArchiveService,
)
from services.remote_source import RemoteSourceClient
from services.secure_publication import PosixSecurePublication, WindowsSecurePublication, open_secure_publication
from tests.mission_nicer import OBSERVATION, SHA256, checked_observation
from tests.mission_session import _start_session, grant


OBSID = "2300020114"
ARCHIVE_URL = (
    "https://heasarc.gsfc.nasa.gov/FTP/nicer/data/obs/2019_12/"
    f"{OBSID}/xti/event_cl/{OBSERVATION.name}"
)
SIZE = 2_032_317
NUSTAR_NAME = "nu10002007001A01_cl.evt.gz"
NUSTAR_URL = (
    "https://heasarc.gsfc.nasa.gov/FTP/nustar/data/obs/00/1/10002007001/"
    f"event_cl/{NUSTAR_NAME}"
)
NUSTAR_SIZE = 343_254_700
NUSTAR_B_NAME = "nu10002007001B01_cl.evt.gz"
NUSTAR_B_URL = NUSTAR_URL.replace(NUSTAR_NAME, NUSTAR_B_NAME)
NUSTAR_B_SIZE = 329_791_003
ORBIT_NAME = "ni2300020114.orb.gz"
ORBIT_URL = (
    "https://heasarc.gsfc.nasa.gov/FTP/nicer/data/obs/2019_12/"
    f"{OBSID}/auxil/{ORBIT_NAME}"
)
ORBIT_SIZE = 40_712
ORBIT_SHA256 = "b1d0f7c944d9df62372b1eb3c3cbea7375ab4200c6744eaacfc349e5bcb6e94d"


@asynccontextmanager
async def backend():
    # Only the disposable test process receives these new session credentials.
    _start_session()
    from main import BACKEND_SESSION_HEADER, create_app

    token = secrets.token_hex(32)
    app = create_app(session_secret=token, file_grant_secret=secrets.token_hex(32))
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        address = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning"))
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(30):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("The test backend failed to start")
                    await asyncio.sleep(0.01)
            async with httpx.AsyncClient(
                base_url=address, headers={BACKEND_SESSION_HEADER: token},
                trust_env=False, timeout=120,
            ) as client:
                yield app, client, address
        finally:
            server.should_exit = True
            await task


def files_beneath(entries):
    for entry in entries:
        if entry["is_directory"]:
            yield from files_beneath(entry.get("children", []))
        else:
            yield entry


async def browse(client):
    response = await client.post("/api/archive/search/obsid", json={"obsid": OBSID, "mission": "NICER"})
    response.raise_for_status()
    search = response.json()
    assert search["success"], search
    observations = search["data"]["observations"]
    assert len(observations) == 1 and observations[0]["obsid"] == OBSID, observations
    observation = observations[0]
    print("HEASARC observation:", observation, flush=True)
    response = await client.post("/api/archive/list-files", json={
        "mission": "NICER", "obsid": OBSID, "obs_time": observation["time"],
        "recursive": True, "max_depth": 3,
    })
    response.raise_for_status()
    listing = response.json()
    assert listing["success"], listing
    files = list(files_beneath(listing["data"]["files"]))
    assert len(files) == listing["data"]["total_files"]
    cleaned = [entry for entry in files if entry["full_url"] == ARCHIVE_URL]
    assert len(cleaned) == 1, files
    assert cleaned[0]["file_type"] == "event" and cleaned[0]["name"] == OBSERVATION.name
    if cleaned[0]["size_bytes"] is not None:
        # Apache directory indices show rounded human-readable file sizes.
        assert abs(cleaned[0]["size_bytes"] - SIZE) <= SIZE * 0.06, cleaned
    print("HEASARC recursive index:", len(files), "files; cleaned event:", cleaned[0], flush=True)


async def sse(client, payload):
    async with client.stream("POST", "/api/archive/download-to-disk", json=payload) as response:
        response.raise_for_status()
        assert response.headers["content-type"].startswith("text/event-stream")
        async for line in response.aiter_lines():
            if line.startswith("data: "):
                event = json.loads(line.removeprefix("data: "))
                assert "destination_path" not in event and "destination_grant" not in event
                yield event


def assert_writer_joined():
    assert not any(t.name == "archive-artifact-writer" for t in threading.enumerate())


async def download(app, client, address, directory):
    times, channels, detectors, gtis = checked_observation()
    assert OBSERVATION.stat().st_size == SIZE
    target = directory / OBSERVATION.name
    payload = {
        "url": ARCHIVE_URL, "destination_path": str(target),
        "destination_grant": grant(target, "write"),
    }
    state = app.state.state_manager
    service = ArchiveService(state)
    cancel = asyncio.Event()
    # Deterministic mid-transfer cancellation on measured remote bytes. The
    # complete retry below uses the real HTTP SSE route, including publication.
    async with aclosing(service.download_file_to_disk(
        ARCHIVE_URL, str(target), payload["destination_grant"], cancel.is_set,
    )) as stream:
        first = await anext(stream)
        assert first["type"] == "progress", first
        assert 0 < first["bytes_downloaded"] < SIZE, first
        cancel.set()
        assert [event async for event in stream] == [{"type": "error", "error": "Download cancelled"}]
    assert not list(directory.iterdir()) and not state.list_event_names()
    assert_writer_joined()
    print("Cancelled genuine HEASARC transfer after", first["bytes_downloaded"], "bytes; no staging, destination or state", flush=True)

    payload["destination_grant"] = grant(target, "write")
    events = [event async for event in sse(client, payload)]
    assert len(events) >= 2, events
    progress = events[:-1]
    assert all(event["type"] == "progress" for event in progress), events
    sizes = [event["bytes_downloaded"] for event in progress]
    assert all(begin < end for begin, end in zip(sizes, sizes[1:])) and sizes[-1] == SIZE
    assert events[-1] == {
        "type": "complete", "file_name": target.name, "size_bytes": SIZE,
        "sha256": SHA256, "warnings": [],
    }, events[-1]
    assert target.stat().st_size == SIZE and sha256(target.read_bytes()).hexdigest() == SHA256
    assert list(directory.iterdir()) == [target] and not state.list_event_names()
    assert_writer_joined()
    print("Completed HTTP SSE download:", events[-1], flush=True)

    duplicate = [event async for event in sse(client, payload)]
    assert duplicate == [{"type": "error", "error": "A file already exists at the selected destination"}], duplicate
    other = directory / ("other-" + target.name)
    rejected = [event async for event in sse(client, {**payload, "destination_path": str(other)})]
    assert rejected == [{
        "type": "error", "error": "The save authorization is invalid or expired; choose the destination again",
    }], rejected
    outside_archive = [event async for event in sse(client, {
        "url": "https://heasarc.gsfc.nasa.gov/docs/nicer/", "destination_path": str(other),
        "destination_grant": grant(other, "write"),
    })]
    assert outside_archive == [{"type": "error", "error": "The selected URL is not an approved HEASARC archive download"}], outside_archive
    async with httpx.AsyncClient(base_url=address, trust_env=False, timeout=10) as unauthenticated:
        response = await unauthenticated.post("/api/archive/download-to-disk", json=payload)
        assert response.status_code == 401
    assert list(directory.iterdir()) == [target] and not state.list_event_names()
    assert_writer_joined()

    response = await client.post("/api/data/load", json={
        "name": "nicer_archive", "file_path": str(target), "file_grant": grant(target, "read"),
        "fmt": "ogip", "additional_columns": ["DET_ID"],
    })
    response.raise_for_status()
    assert response.json()["success"], response.json()
    assert state.list_event_names() == ["nicer_archive"]
    loaded = state.get_event_data("nicer_archive")
    for field, measured in (("time", times), ("pi", channels), ("detector_id", detectors),
                            ("det_id", detectors), ("gti", gtis)):
        np.testing.assert_array_equal(getattr(loaded, field), measured)
    assert sha256(target.read_bytes()).hexdigest() == SHA256
    assert list(directory.iterdir()) == [target]
    print("No overwrite, mismatched grant, source-policy and authentication refusals verified.", flush=True)
    print("Loaded", len(times), "photons and", len(gtis), "GTIs; exact time, PI, detector and GTI arrays.", flush=True)


async def disconnect(app, client, directory):
    target = directory / NUSTAR_NAME
    payload = {
        "url": NUSTAR_URL, "destination_path": str(target),
        "destination_grant": grant(target, "write"),
    }
    callback_checks = []

    def observe(frame, event, result):
        if event == "call" and frame.f_code is ArchiveService.download_file_to_disk.__code__:
            callback = frame.f_locals.get("cancellation_check")
            callback_checks.append(
                isinstance(getattr(callback, "__self__", None), Request)
                and getattr(callback, "__func__", None) is Request.is_disconnected
            )

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        async with aclosing(sse(client, payload)) as stream:
            first = await anext(stream)
            assert first["type"] == "progress", first
            assert 0 < first["bytes_downloaded"] < NUSTAR_SIZE, first
            if first["total_bytes"]:
                assert first["total_bytes"] == NUSTAR_SIZE, first
            assert not target.exists() and list(directory.iterdir())
            # Closing the real HTTP response exercises StreamingResponse's
            # disconnect and generator-close behavior.
        async with asyncio.timeout(30):
            while list(directory.iterdir()) or any(
                thread.name == "archive-artifact-writer" for thread in threading.enumerate()
            ):
                await asyncio.sleep(.05)
    finally:
        sys.setprofile(previous)
    assert callback_checks and all(callback_checks), callback_checks
    # A new genuine native grant for the same path can acquire the exclusive
    # claim immediately after disconnect, without repeating a data transfer.
    with open_secure_publication(str(target), grant(target, "write")) as publication:
        key = sha256(os.fsencode(os.path.normcase(str(publication.path)))).digest()
        with ARCHIVE_DOWNLOAD_COORDINATOR.claim(key):
            publication.assert_destination_available()
    assert not list(directory.iterdir())
    assert not app.state.state_manager.list_event_names()
    print("Closed NuSTAR HTTP SSE after", first["bytes_downloaded"], "bytes; actual request callback bound, claim released, no staging, destination or state", flush=True)


async def concurrency(app, directory):
    assert MAX_CONCURRENT_ARCHIVE_DOWNLOADS == 2
    assert MAX_AGGREGATE_ARCHIVE_DOWNLOAD_BYTES == MAX_CONCURRENT_ARCHIVE_DOWNLOADS * MAX_ARCHIVE_DOWNLOAD_BYTES
    state = app.state.state_manager
    sources = (
        (NUSTAR_URL, directory / NUSTAR_NAME, NUSTAR_SIZE),
        (NUSTAR_B_URL, directory / NUSTAR_B_NAME, NUSTAR_B_SIZE),
    )
    transfers = []
    remote_clients = []

    def observe(frame, event, _):
        if event == "call" and frame.f_code is RemoteSourceClient.__init__.__code__:
            remote_clients.append(frame.f_code.co_name)

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        async with AsyncExitStack() as stack:
            for url, target, size in sources:
                token = grant(target, "write")
                # Each transfer has a distinct service instance and owns its
                # actual remote connection while paused at first progress.
                stream = await stack.enter_async_context(aclosing(
                    ArchiveService(state).download_file_to_disk(url, str(target), token)
                ))
                first = await anext(stream)
                assert first["type"] == "progress", first
                assert 0 < first["bytes_downloaded"] < size, first
                if first["total_bytes"]:
                    assert first["total_bytes"] == size, first
                transfers.append((url, target, token, first["bytes_downloaded"]))
                assert not target.exists()

            url, target, token, _ = transfers[0]
            replay = [event async for event in ArchiveService(state).download_file_to_disk(url, str(target), token)]
            assert replay == [{"type": "error", "error": "A download is already using the selected destination"}], replay
            other = directory / ("other-" + NUSTAR_NAME)
            capacity = [event async for event in ArchiveService(state).download_file_to_disk(
                NUSTAR_URL, str(other), grant(other, "write"),
            )]
            assert capacity == [{"type": "error", "error": "Too many archive downloads are already active"}], capacity
            assert len(remote_clients) == MAX_CONCURRENT_ARCHIVE_DOWNLOADS and not other.exists()
            assert len(list(directory.iterdir())) == MAX_CONCURRENT_ARCHIVE_DOWNLOADS
    finally:
        sys.setprofile(previous)
    assert not list(directory.iterdir()) and not state.list_event_names()
    assert_writer_joined()
    print("Concurrent genuine NuSTAR FPMA/B partial transfers:", [transfer[-1] for transfer in transfers], "bytes; active replay and over-capacity refused; both cleaned", flush=True)


async def publication_boundary(app, client, address, directory):
    target = directory / ORBIT_NAME
    payload = {
        "url": ORBIT_URL, "destination_path": str(target),
        "destination_grant": grant(target, "write"),
    }
    published = threading.Event()
    response_closed = threading.Event()
    release = threading.Event()
    publication_closed = threading.Event()
    completion = []
    receipt_steps = []
    original_request = []
    publish_codes = {PosixSecurePublication.publish.__code__, WindowsSecurePublication.publish.__code__}
    close_codes = {PosixSecurePublication.close.__code__, WindowsSecurePublication.close.__code__}

    def observe(frame, event, result):
        # Coordinate a real HTTP close exactly after the successful native
        # publication, without replacing the publication or any network code.
        if event == "return" and frame.f_code in publish_codes and isinstance(result, list):
            assert target.exists()
            published.set()
            if not release.wait(10):
                raise TimeoutError("The HTTP client did not close at publication")
        elif event == "return" and frame.f_code in close_codes:
            publication_closed.set()
        elif event == "return" and frame.f_code is ArchiveService.download_file_to_disk.__code__:
            product = frame.f_locals.get("completion_event")
            if product and not completion:
                completion.append((product, publication_closed.is_set()))
        elif event == "return" and frame.f_code is Request.is_disconnected.__code__:
            if isinstance(result, bool):
                request_id = id(frame.f_locals["self"])
                if not original_request:
                    original_request.append(request_id)
                if completion and request_id == original_request[0]:
                    receipt_steps.append(("disconnected", result))
        elif event == "call" and frame.f_code is json.dumps.__code__:
            product = frame.f_locals.get("obj")
            if isinstance(product, dict) and product.get("type") == "complete":
                receipt_steps.append(("serialized", True))

    def close_client_after_publication():
        try:
            # The independent client thread can close the real connection
            # while the server is paused at native publication's return.
            with httpx.Client(base_url=address, headers=client.headers, trust_env=False, timeout=60) as connection:
                with connection.stream("POST", "/api/archive/download-to-disk", json=payload) as response:
                    response.raise_for_status()
                    for line in response.iter_lines():
                        if line.startswith("data: "):
                            event = json.loads(line.removeprefix("data: "))
                            assert event["type"] == "progress", event
                            assert published.wait(30), "Native publication was not reached"
                            break
                    else:
                        raise AssertionError("No actual transfer progress was received")
            response_closed.set()
        finally:
            release.set()

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        await asyncio.to_thread(close_client_after_publication)
        async with asyncio.timeout(15):
            while not publication_closed.is_set() or not completion:
                await asyncio.sleep(.01)
        assert response_closed.is_set() and published.is_set()
        product, handles_closed_before_completion = completion[0]
        assert handles_closed_before_completion
        assert product["type"] == "complete" and product["file_name"] == ORBIT_NAME
        assert product["warnings"] == []
        assert target.stat().st_size == product["size_bytes"] == ORBIT_SIZE
        digest = sha256(target.read_bytes()).hexdigest()
        assert digest == product["sha256"] == ORBIT_SHA256
        # A fresh granted retry must fail before network I/O, even when the
        # client never received the successful completion receipt.
        retry = [event async for event in sse(client, {
            **payload, "destination_grant": grant(target, "write"),
        })]
        assert retry == [{"type": "error", "error": "A file already exists at the selected destination"}], retry
        # A TCP close can reach the operating system before the ASGI request
        # notices it. If the route encodes a receipt it must still have seen
        # the request as connected; the closed client cannot receive it.
        if ("serialized", True) in receipt_steps:
            serialization = receipt_steps.index(("serialized", True))
            assert ("disconnected", False) in receipt_steps[:serialization], receipt_steps
            assert ("disconnected", True) not in receipt_steps[:serialization], receipt_steps
    finally:
        release.set()
        sys.setprofile(previous)
    assert list(directory.iterdir()) == [target] and not app.state.state_manager.list_event_names()
    assert_writer_joined()
    assert sha256(target.read_bytes()).hexdigest() == digest
    with fits.open(target) as hdus:
        records = [dict(name=hdu.name, rows=hdu.header.get("NAXIS2"), obsid=hdu.header.get("OBS_ID"),
                        mission=hdu.header.get("TELESCOP"), checksum=hdu.verify_checksum(),
                        datasum=hdu.verify_datasum()) for hdu in hdus]
        print("Closed actual HEASARC HTTP response after publication:", product, "FITS HDUs:", records, flush=True)
        assert all(record["checksum"] == record["datasum"] == 1 for record in records), records
        assert any(record["obsid"] == OBSID and record["mission"] == "NICER" for record in records), records
    print("ASGI receipt decisions:", receipt_steps, flush=True)
    print("Client closed before completion; publication handles closed; no-overwrite retry preserved exact artifact", flush=True)


async def remote_refusal(app, client, directory):
    checked_observation()
    unrelated = directory / OBSERVATION.name
    unrelated.write_bytes(OBSERVATION.read_bytes())
    target = directory / ORBIT_NAME
    marker = "PUBLIC-QUALIFICATION-MARKER"
    # The measured observation exists, but this object is absent from its
    # verified public archive index. Test the actual HTTP error, without a
    # fake response or any private credential in the query.
    unavailable = ORBIT_URL + ".not-present"
    events = [event async for event in sse(client, {
        "url": f"{unavailable}?qualification={marker}",
        "destination_path": str(target), "destination_grant": grant(target, "write"),
    })]
    assert len(events) == 1 and events[0]["type"] == "error", events
    assert events[0]["error"] in (
        "The HEASARC server returned HTTP 403", "The HEASARC server returned HTTP 404",
    ), events
    serialized = json.dumps(events)
    assert all(value not in serialized for value in (marker, unavailable, str(target), ORBIT_NAME))
    assert list(directory.iterdir()) == [unrelated]
    assert sha256(unrelated.read_bytes()).hexdigest() == SHA256
    assert not app.state.state_manager.list_event_names()
    assert_writer_joined()
    print("Actual HEASARC denial:", events[0]["error"], "only; unrelated measured NICER bytes and checksum preserved", flush=True)


async def main(mode):
    async with backend() as (app, client, address):
        if mode == "browse":
            await browse(client)
        else:
            with tempfile.TemporaryDirectory(prefix="stingray-heasarc-check.") as temporary:
                directory = Path(temporary).resolve()
                if mode == "download":
                    await download(app, client, address, directory)
                elif mode == "disconnect":
                    await disconnect(app, client, directory)
                elif mode == "concurrency":
                    await concurrency(app, directory)
                elif mode == "publication":
                    await publication_boundary(app, client, address, directory)
                else:
                    await remote_refusal(app, client, directory)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("browse", "download", "disconnect", "concurrency", "publication", "refusal"))
    asyncio.run(main(parser.parse_args().mode))
