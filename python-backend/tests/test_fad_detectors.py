"""Exercise the detector-independence precondition on measured event streams."""

from copy import deepcopy

import numpy as np
import pytest
from stingray.deadtime.fad import FAD

from models.event_selection import EventSelection
from services.derived_events import DerivedEventService
from services.state_manager import StateManager
from tests.mission_rxte import observed_window
from tests.test_process_jobs import _client, _wait, worker_application


@pytest.fixture()
def bands_app():
    state = StateManager()
    state.add_event_data("m82", observed_window())
    for name, bounds in (("soft", (0, 64)), ("hard", (64, 256))):
        result = DerivedEventService(state).derive_filtered(
            "m82", EventSelection(pi_range=bounds), name
        )
        assert result["success"], result["message"]
    yield from worker_application(state)


def test_diagnostic_can_pass_with_one_physical_detector(bands_app):
    # The numerical tolerance tests scatter, not independence. Both PI bands
    # were recorded by the very same PCU, despite having no photons in common.
    state = bands_app.state.state_manager
    a, b = [deepcopy(state.get_event_data(name)) for name in ("soft", "hard")]
    assert (len(a.time), len(b.time)) == (1084, 1114)
    for events in (a, b):
        np.testing.assert_array_equal(events.detector_id, 2)
    raw = FAD(a, b, 2, dt=1 / 512, norm="frac", strict=False)
    assert raw.meta["M"] == 32
    np.testing.assert_array_equal(raw["freq"], np.arange(1, 512) / 2)
    assert raw.meta["is_compliant"]


@pytest.mark.asyncio
@pytest.mark.parametrize("background", [False, True])
async def test_fad_refuses_separately_stored_pcu_bands(bands_app, background):
    state = bands_app.state.state_manager
    names = ("soft", "hard")
    ids = [state.get_event_identity(name) for name in names]
    original = [state.get_event_data(name).time.copy() for name in names]
    async with await _client(bands_app) as client:
        response = await client.post("/api/deadtime/fad-correction", json={
            "event_list_1_name": names[0],
            "event_list_2_name": names[1],
            "expected_dataset_ids": ids,
            "dt": 1 / 512,
            "segment_size": 2,
            "background": background,
            "output_name": "invalid_pair",
        })
        assert response.status_code == 200
        body = response.json()
        if background:
            assert body["success"], body["message"]
            job_id = body["data"]["job_id"]
            job = await _wait(client, job_id)
            assert job["status"] == "failed"
            message = job["error"]
            assert not (await client.get(f"/api/jobs/{job_id}/result")).json()["success"]
        else:
            assert not body["success"]
            message = body["message"]
        assert "independent detectors" in message and "PCU 2" in message
        assert not state.has_analysis_result("invalid_pair")
    assert ids == [state.get_event_identity(name) for name in names]
    for name, times in zip(names, original):
        np.testing.assert_array_equal(state.get_event_data(name).time, times)


def test_fad_checks_selected_laxpc_counters():
    from services.deadtime_service import DeadtimeService
    from tests.mission_astrosat import detector_pair

    state = StateManager()
    a, b = detector_pair()
    state.add_event_data("first", a)
    state.add_event_data("second", b)
    state.add_event_data("also_first", deepcopy(a))
    service = DeadtimeService(state)
    dt = float(100 * a.dt)
    rejected = service.calculate_fad_correction("first", "also_first", dt, 64 * dt)
    assert not rejected["success"]
    assert "AstroSat LAXPC 1" in rejected["message"]
    accepted = service.calculate_fad_correction(
        "first", "second", dt, 64 * dt, smoothing_length=3
    )
    assert accepted["success"], accepted["message"]
    assert accepted["data"]["n_segments"] == 2
