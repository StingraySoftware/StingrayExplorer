"""Verify an actual scientific route runs blocking work off the event loop."""

import asyncio
import sys
import threading

import httpx
import numpy as np
import pytest

from services.lightcurve_service import LightcurveService
from services.state_manager import StateManager
from tests.backend_auth import TEST_BACKEND_AUTH_HEADERS, TEST_BACKEND_SESSION_SECRET
from tests.mission_rxte import observed_window
from utils.performance_monitor import PerformanceMonitor


@pytest.mark.asyncio
async def test_lightcurve_create_does_not_block_event_loop():
    from main import create_app

    app = create_app(session_secret=TEST_BACKEND_SESSION_SECRET)
    state = app.state.state_manager = StateManager()
    app.state.performance_monitor = PerformanceMonitor()
    measured = observed_window()
    state.add_event_data("x", measured)
    loop = asyncio.get_running_loop()
    event_loop_thread = threading.get_ident()
    entered = asyncio.Event()
    release = threading.Event()
    callers = []

    def observe(frame, event, result):
        if event == "call" and frame.f_code is LightcurveService.create_lightcurve_from_event_list.__code__:
            caller = threading.get_ident()
            callers.append(caller)
            loop.call_soon_threadsafe(entered.set)
            if caller != event_loop_thread:
                # Pause the real worker at its entry, without replacing the
                # service or scientific result. An actual health/request can
                # run concurrently while this computation is outstanding.
                release.wait(timeout=10)

    old_thread = threading.getprofile()
    old_main = sys.getprofile()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=TEST_BACKEND_AUTH_HEADERS) as client:
        threading.setprofile(observe)
        sys.setprofile(observe)
        task = asyncio.create_task(client.post("/api/lightcurve/from-event-list", json={
            "event_list_name": "x", "dt": 0.125, "output_name": "y",
            "expected_dataset_id": state.get_event_identity("x"),
        }))
        try:
            await asyncio.wait_for(entered.wait(), timeout=10)
            assert callers and callers[0] != event_loop_thread
            assert not task.done(), "scientific request completed before the real worker was released"
            response = await asyncio.wait_for(client.get("/"), timeout=5)
            assert response.status_code == 200
            assert not task.done()
        finally:
            release.set()
            threading.setprofile(old_thread)
            sys.setprofile(old_main)
            answer = await task
    assert answer.status_code == 200 and answer.json()["success"], answer.text
    actual = state.get_lightcurve_data("y")
    counts = np.diff(np.searchsorted(measured.time, np.arange(513) / 8))
    np.testing.assert_array_equal(actual.counts, counts)
