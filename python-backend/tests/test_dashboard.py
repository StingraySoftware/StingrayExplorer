"""Numerical, isolation and failure checks for reusable QuickLook reports."""

import numpy as np
from pydantic import ValidationError
import pytest
from stingray import EventList

from models.dashboard import DashboardConfig
from tests.test_process_jobs import _client, _wait, app as app

CONFIG = {
    "version": 1,
    "analysis": {"dt": 0.125, "norm": "leahy", "segment_size": 4.0},
    "panels": ["lightcurve", "power", "averaged_power"],
    "layout": {"columns": 2},
}


@pytest.mark.parametrize(
    "invalid",
    [
        {"version": 2},
        {"version": True},
        {"panels": []},
        {"panels": ["power", "power"]},
        {"panels": ["shell"]},
        {"layout": {"columns": 3}},
        {"dataset_id": "untrusted"},
        {"analysis": {"dt": 0.125, "segment_size": 0.25}},
        {"analysis": {"dt": float("inf"), "segment_size": 4}},
    ],
)
def test_config_rejects_invalid_or_bound_settings(invalid):
    with pytest.raises(ValidationError):
        DashboardConfig.model_validate({**CONFIG, **invalid})


@pytest.mark.asyncio
async def test_dashboard_worker_preserves_observations_and_reports_failures(app):
    state = app.state.state_manager
    bindings = []
    expected = {}
    for name, offset in [("soft", 2), ("hard", 8)]:
        counts = np.arange(256) % 7 + offset
        photons = np.repeat((np.arange(256) + 0.5) / 8, counts)
        state.add_event_data(name, EventList(time=photons, gti=[[0, 32]]))
        bindings.append({"name": name, "dataset_id": state.get_event_identity(name)})
        expected[name] = counts
    bindings.append({"name": "ev", "dataset_id": "stale"})
    state.add_event_data("long", EventList(time=[1, 200000], gti=[[0, 200001]]))
    bindings.append({"name": "long", "dataset_id": state.get_event_identity("long")})
    async with await _client(app) as client:
        submitted = (
            await client.post(
                "/api/dashboard/run", json={"config": CONFIG, "observations": bindings}
            )
        ).json()
        assert submitted["success"], submitted
        job = await _wait(client, submitted["data"]["job_id"])
        assert job["status"] == "completed", job
        report = (await client.get(f"/api/jobs/{job['id']}/result")).json()["data"]
    assert report["failures"] == 6
    assert report["config"] == CONFIG
    assert report["result_id"] == job["result"]["result_id"]
    rows = report["observations"]
    assert "replaced" in rows[2]["error"]
    assert "16384" in rows[3]["error"]
    for row in rows[:2]:
        counts = expected[row["name"]]
        panels = row["panels"]
        assert list(panels) == CONFIG["panels"]
        curve = panels["lightcurve"]["data"]
        np.testing.assert_array_equal(curve["counts"], counts)
        np.testing.assert_array_equal(curve["time"], (np.arange(256) + 0.5) / 8)
        for key, n in [("power", 256), ("averaged_power", 32)]:
            data = panels[key]["data"]
            assert data["inputs"][0]["dataset_id"] == row["dataset_id"]
            segments = counts.reshape(-1, n)
            powers = np.abs(np.fft.rfft(segments, axis=1)[:, 1:-1]) ** 2
            leahy = 2 * powers.mean(axis=0) / segments.sum(axis=1).mean()
            np.testing.assert_allclose(data["power"], leahy, atol=1e-12, rtol=1e-12)
            np.testing.assert_array_equal(data["freq"], np.fft.rfftfreq(n, 0.125)[1:-1])
    assert not state.list_lightcurve_names()
    assert not state.list_spectrum_names()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["cancel", "replace"])
async def test_dashboard_does_not_publish_cancelled_or_stale_panels(app, change):
    from models.dashboard import DashboardRun
    from services.dashboard_service import DashboardService

    state = app.state.state_manager
    item = {"name": "ev", "dataset_id": state.get_event_identity("ev")}
    request = DashboardRun(config=CONFIG, observations=[item])
    with state._lock:
        submitted = DashboardService(state).submit(app.state.job_manager, request)
        job_id = submitted["data"]["job_id"]
        if change == "replace":
            state.add_event_data("ev", EventList(time=[0.1, 0.3], gti=[[0, 1]]))
    async with await _client(app) as client:
        if change == "cancel":
            assert (await client.post(f"/api/jobs/{job_id}/cancel")).json()["success"]
        job = await _wait(client, job_id)
        response = (await client.get(f"/api/jobs/{job_id}/result")).json()
        if change == "cancel":
            assert job["status"] == "cancelled"
            assert not response["success"]
        else:
            assert job["status"] == "completed", job
            (row,) = response["data"]["observations"]
            assert "replaced" in row["error"] and "panels" not in row
    assert not state.list_lightcurve_names() and not state.list_spectrum_names()


def test_dashboard_selection_and_gaps_are_preserved_per_panel():
    from models.dashboard import DashboardRun
    from services.dashboard_service import dashboard_analysis

    events = EventList(
        time=(np.arange(64) + 0.5) / 8,
        pi=np.arange(64) % 4,
        gti=[[0, 2], [6, 8]],
    )
    request = DashboardRun(
        config={
            **CONFIG,
            "analysis": {**CONFIG["analysis"], "selection": {"pi_range": [1, 3]}},
        },
        observations=[{"name": "bands", "dataset_id": "original"}],
    )
    progress = []
    result = dashboard_analysis(
        {
            "events": {"bands": events},
            "request": request.model_dump(),
            "session_id": "session",
        },
        lambda kind, event: progress.append(event),
    )
    panels = result["observations"][0]["panels"]
    assert "continuous" in panels["power"]["error"]
    assert "error" in panels["averaged_power"]
    curve = panels["lightcurve"]["data"]
    np.testing.assert_array_equal(curve["counts"], np.tile([0, 1, 1, 0], 8))
    np.testing.assert_array_equal(
        curve["time"], np.r_[events.time[:16], events.time[48:]]
    )
    assert curve["inputs"][0]["selection"]["pi_range"] == [1, 3]
    assert len(progress) == 3 and len(events.time) == 64
