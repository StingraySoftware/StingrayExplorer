"""Colour diagrams must lead to the same observation, even after name reuse."""

import numpy as np
import pytest

from services.job_manager import JobManager
from tests.mission_rxte import observed_window
from tests.test_process_jobs import _client, _wait
from tests.test_workspace_workflow import _empty_app


COLOUR = "/api/varenergy/color-evolution"
CURVE = "/api/lightcurve/from-event-list"
POWER = "/api/timing/power-colors"
PARAMS = {
    COLOUR: dict(color1_soft=[0.5, 2], color1_hard=[2, 4], intensity_band=[1, 7], segment_size=8),
    CURVE: dict(dt=8, selection={"energy_range": [1, 7]}),
    POWER: dict(dt=0.0625, segment_size=8, freq_ranges={
        "A": [0.125, 0.5], "B": [0.5, 1], "C": [1, 2], "D": [2, 4],
    }),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("route,background", [
    (COLOUR, False), (COLOUR, True), (CURVE, False), (POWER, False), (POWER, True),
])
async def test_colour_destination_rejects_reused_observation_name(route, background):
    app = _empty_app()
    state = app.state.state_manager
    jobs = app.state.job_manager = JobManager(state, None, max_workers=1)
    state.add_event_data("obs", observed_window())
    original = state.get_event_identity("obs")
    try:
        async with await _client(app) as client:
            diagram = (await client.post(COLOUR, json={"event_list_name": "obs", **PARAMS[COLOUR]})).json()
            assert diagram["success"], diagram
            assert state.remove_event_data("obs")
            state.add_event_data("obs", observed_window(((8, 72),)))
            assert state.get_event_identity("obs") != original
            params = {**PARAMS[route], "event_list_name": "obs", "output_name": "followup",
                      "expected_dataset_id": original}
            if background:
                params["background"] = True
            response = (await client.post(route, json=params)).json()
            assert not response["success"], "Reused name accepted a different observation"
            assert "replaced" in response["message"].lower()
            assert state.get_lightcurve_data("followup") is None
            assert state.get_analysis_result("followup") is None
            # A fresh, explicit name-only selection remains supported.
            params.pop("expected_dataset_id")
            params.pop("background", None)
            assert (await client.post(route, json=params)).json()["success"]
    finally:
        jobs.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("background", [False, True])
async def test_colour_sources_and_selected_photons_survive_handoffs(background):
    app = _empty_app()
    state = app.state.state_manager
    jobs = app.state.job_manager = JobManager(state, None, max_workers=1)
    events = observed_window()
    state.add_event_data("obs", events)
    dataset_id = state.get_event_identity("obs")
    try:
        async with await _client(app) as client:
            async def submit(route, name, **options):
                body = {**PARAMS[route], "event_list_name": "obs", "output_name": name, **options}
                if background and route != CURVE:
                    body["background"] = True
                response = (await client.post(route, json=body)).json()
                assert response["success"], response
                if body.get("background"):
                    job_id = response["data"]["job_id"]
                    job = await _wait(client, job_id)
                    assert job["status"] == "completed", job
                    response = (await client.get(f"/api/jobs/{job_id}/result")).json()
                    assert response["success"], response
                return response["data"]

            diagram = await submit(COLOUR, "diagram", expected_dataset_id=dataset_id)
            assert diagram["source_dataset_id"] == dataset_id
            source = state.get_analysis_result("diagram")["provenance"]["input_source"]
            assert source["dataset_id"] == dataset_id
            curve = await submit(CURVE, "curve", expected_dataset_id=diagram["source_dataset_id"])
            assert curve["inputs"][0]["dataset_id"] == dataset_id
            inside = (events.energy >= 1) & (events.energy < 7)
            assert len(events.time) == 2198
            counts = np.diff(np.searchsorted(events.time[inside], np.arange(9) * 8))
            np.testing.assert_array_equal(curve["counts"], counts)
            np.testing.assert_array_equal(diagram["intensity"], counts / 8)
            power = await submit(POWER, "power", expected_dataset_id=diagram["source_dataset_id"])
            assert power["provenance"]["input_source"]["dataset_id"] == dataset_id
            # The power colours use the original full passband.
            np.testing.assert_array_equal(power["time"], diagram["time"])
            dt = PARAMS[POWER]["dt"]
            segments = np.histogram(events.time, np.arange(1025) * dt)[0].reshape(8, 128)
            freq = np.fft.rfftfreq(128, dt)[1:-1]
            transform = np.fft.rfft(segments, axis=1)[:, 1:-1]
            density = 2 * dt * abs(transform) ** 2 / (128 * segments.mean() ** 2)
            noise = 2 * dt * segments.mean(axis=1) / segments.mean() ** 2
            for label, (lo, hi) in PARAMS[POWER]["freq_ranges"].items():
                widths = np.maximum(0, np.minimum(freq + 1/16, hi) - np.maximum(freq - 1/16, lo))
                variance = (density - noise[:, None]) @ widths
                uncertainty = np.sqrt(np.sum((density * widths) ** 2, axis=1))
                np.testing.assert_allclose(power["power_colors"][label], variance, rtol=1e-12, atol=1e-14)
                np.testing.assert_allclose(
                    power["band_variance_errors"][label], uncertainty, rtol=1e-12, atol=1e-14
                )
    finally:
        jobs.shutdown()


@pytest.mark.parametrize("route", [COLOUR, CURVE, POWER])
def test_source_replaced_after_capture_prevents_publication(route):
    import sys

    from services.color_service import ColorService
    from services.lightcurve_service import LightcurveService
    from services.state_manager import StateManager
    from services.timing_service import TimingService

    state = StateManager()
    state.add_event_data("obs", observed_window())
    dataset_id = state.get_event_identity("obs")
    methods = {
        COLOUR: ColorService(state).color_evolution,
        CURVE: LightcurveService(state).create_lightcurve_from_event_list,
        POWER: TimingService(state).calculate_power_colors,
    }
    # Observe the real snapshot return, then reuse the name before publication.
    def replace_after_snapshot(frame, event, arg):
        if event == "return" and frame.f_code is StateManager.copy_event_data_with_identity.__code__:
            assert arg[1] == dataset_id
            assert state.remove_event_data("obs")
            state.add_event_data("obs", observed_window(((8, 72),)))

    params = {**PARAMS[route], "event_list_name": "obs", "output_name": "late"}
    if route != COLOUR:
        params["expected_dataset_id"] = dataset_id
    if route == CURVE:
        from models.event_selection import EventSelection
        params["selection"] = EventSelection(**params["selection"])
    previous = sys.getprofile()
    try:
        sys.setprofile(replace_after_snapshot)
        response = methods[route](**params)
    finally:
        sys.setprofile(previous)
    assert state.get_event_identity("obs") != dataset_id
    assert not response["success"]
    assert "replaced" in response["message"].lower()
    assert state.get_analysis_result("late") is None
    assert state.get_lightcurve_data("late") is None
