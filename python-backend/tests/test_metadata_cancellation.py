"""Exercise cancellation of granted FITS previews over an actual loopback connection."""

import asyncio
from pathlib import Path
import secrets
import socket
import threading

import httpx
import pytest
import uvicorn

from services import data_service as data
from services.event_gti_clock import _selected_extensions
from tests.mission_session import grant, grant_session as grant_session, run_async
from tests.test_event_time_ranges import _detector_selection


async def _disconnect(folder):
    from main import BACKEND_SESSION_HEADER, create_app

    source = folder / "selected.evt"
    times, _, _ = _detector_selection(source, "late_detector")
    session = secrets.token_hex(32)
    app = create_app(session_secret=session)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=0,
            access_log=False,
            log_level="error",
        )
    )
    loop = asyncio.get_running_loop()
    scanning = asyncio.Event()
    finished = asyncio.Event()
    snapshots = []
    published = []

    # Let the HTTP client close its own socket during actual GTI discovery.
    # No reader, transport, signal or service method is substituted.
    def observe(frame, event, result):
        if (
            event == "return"
            and frame.f_code is data._scientific_reader_source.__wrapped__.__code__
        ):
            if isinstance(result, str):
                snapshots.append(Path(result))
        if (
            not published
            and event == "call"
            and frame.f_code is _selected_extensions.__code__
        ):
            loop.call_soon_threadsafe(scanning.set)
            cancel = frame.f_locals["cancellation_check"]
            if cancel is not None:
                # The actual cancellation event is set by the disconnect.
                cancel.__self__.wait(5)
        if (
            event == "return"
            and frame.f_code is data.DataService.get_file_metadata.__code__
        ):
            published.append(bool(result and result["success"]))
            loop.call_soon_threadsafe(finished.set)

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        previous = threading.getprofile()
        threading.setprofile(observe)
        running = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(30):
                while not server.started:
                    if running.done():
                        await running
                        pytest.fail("The local application failed to start")
                    await asyncio.sleep(0.01)
                async with httpx.AsyncClient(
                    base_url=f"http://127.0.0.1:{port}",
                    headers={BACKEND_SESSION_HEADER: session},
                    trust_env=False,
                    timeout=15,
                ) as client:
                    endpoint = "/api/data/metadata"
                    request = dict(
                        file_path=str(source), file_grant=grant(source, "read")
                    )
                    pending = asyncio.create_task(client.post(endpoint, json=request))
                    await asyncio.wait_for(scanning.wait(), 10)
                    pending.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await pending
                    await asyncio.wait_for(finished.wait(), 10)
                    assert published == [False]
                    assert len(snapshots) == 1 and not snapshots[0].parent.exists()
                    # Retry with a fresh grant in the same backend session.
                    request["file_grant"] = grant(source, "read")
                    response = (await client.post(endpoint, json=request)).json()
                    assert response["success"], response["message"]
                    assert response["data"]["total_events"] == len(times)
                    assert response["data"]["gti_list"] == [times[[100, -80]].tolist()]
                    assert published == [False, True]
                    assert len(snapshots) == 2 and not snapshots[1].parent.exists()
        finally:
            threading.setprofile(previous)
            server.should_exit = True
            await running


def test_disconnected_detector_preview_stops_and_retries(grant_session, tmp_path):
    grant_session.submit(run_async, _disconnect, tmp_path).result(timeout=60)


def _cancel_snapshot():
    import os
    import sys

    from services.state_manager import StateManager
    from tests.mission_rxte import OBSERVATION, checked_observation

    checked_observation()
    service = data.DataService(StateManager())
    cancelled = threading.Event()
    snapshots = []

    def observe(frame, event, result):
        if (
            event == "c_call"
            and result is os.write
            and frame.f_code is data._scientific_reader_source.__wrapped__.__code__
        ):
            snapshots.append(frame.f_locals["snapshot"])
            cancelled.set()

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        with pytest.raises(InterruptedError, match="cancelled"):
            service.get_file_metadata(
                str(OBSERVATION),
                file_grant=grant(OBSERVATION, "read"),
                _cancellation_check=cancelled.is_set,
            )
    finally:
        sys.setprofile(previous)
    assert len(snapshots) == 1 and not snapshots[0].parent.exists()


def test_preview_stops_during_decoded_snapshot(grant_session):
    grant_session.submit(_cancel_snapshot).result()
