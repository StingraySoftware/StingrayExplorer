"""Numerical, isolation and failure checks for reusable QuickLook reports."""

import numpy as np
from pydantic import ValidationError
import pytest

from models.dashboard import DashboardConfig
from tests.mission_rxte import observed_window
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


@pytest.mark.parametrize("ticks,bins", [(64.25, 16385), (63.75, 16384)])
def test_dashboard_limit_uses_actual_clock(state_manager, ticks, bins):
    from services.dashboard_service import dashboard_analysis

    # Both requests use 64 actual RXTE ticks. Their nominal widths put
    # them on the wrong side of the panel limit in opposite directions.
    events = observed_window(((0, bins / 16384),))
    state_manager.add_event_data("m82", events)
    width = ticks * events.dt
    config = {**CONFIG, "analysis": {"dt": width}, "panels": ["lightcurve"]}
    item = {"name": "m82", "dataset_id": state_manager.get_event_identity("m82")}
    progress = []
    report = dashboard_analysis(
        {
            "events": {"m82": events},
            "session_id": state_manager.session_id,
            "request": {"config": config, "observations": [item]},
        },
        lambda kind, event: progress.append(event),
    )
    (row,) = report["observations"]
    if bins > 16384:
        assert "16384" in row.get("error", "") and not progress
        return
    assert "panels" in row, row
    data = row["panels"]["lightcurve"]["data"]
    assert data["n_bins"] == bins and data["parameters"]["requested_dt"] == width
    assert data["dt"] == events.dt * 64
    assert any("time resolution" in w for w in data["warnings"])
    edges = np.arange(bins + 1) / 16384
    np.testing.assert_array_equal(
        data["counts"], np.diff(np.searchsorted(events.time, edges))
    )
    np.testing.assert_array_equal(data["time"], edges[:-1] + 1 / 32768)


@pytest.mark.asyncio
async def test_dashboard_worker_preserves_observations_and_reports_failures(app):
    state = app.state.state_manager
    bindings = []
    expected = {}
    config = {
        **CONFIG,
        "analysis": {"dt": 1 / 256, "norm": "leahy", "segment_size": 0.125},
    }
    for name, band in [("soft", (0, 64)), ("hard", (64, 256))]:
        events = observed_window(((5, 6),), pi=band)
        counts = np.diff(np.searchsorted(events.time, 5 + np.arange(257) / 256))
        assert np.all(counts.reshape(8, 32).sum(axis=1))
        state.add_event_data(name, events)
        bindings.append({"name": name, "dataset_id": state.get_event_identity(name)})
        expected[name] = counts
    bindings.append({"name": "ev", "dataset_id": state.get_event_identity("ev")})
    state.add_event_data("ev", observed_window(((8, 88),)))
    state.add_event_data("long", observed_window(((0, 80),)))
    bindings.append({"name": "long", "dataset_id": state.get_event_identity("long")})
    async with await _client(app) as client:
        submitted = (
            await client.post(
                "/api/dashboard/run", json={"config": config, "observations": bindings}
            )
        ).json()
        assert submitted["success"], submitted
        job = await _wait(client, submitted["data"]["job_id"])
        assert job["status"] == "completed", job
        report = (await client.get(f"/api/jobs/{job['id']}/result")).json()["data"]
    assert report["failures"] == 6
    assert report["config"] == config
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
        np.testing.assert_array_equal(curve["time"], 5 + (np.arange(256) + 0.5) / 256)
        for key, n in [("power", 256), ("averaged_power", 32)]:
            data = panels[key]["data"]
            assert data["inputs"][0]["dataset_id"] == row["dataset_id"]
            segments = counts.reshape(-1, n)
            powers = np.abs(np.fft.rfft(segments, axis=1)[:, 1:-1]) ** 2
            leahy = 2 * powers.mean(axis=0) / segments.sum(axis=1).mean()
            np.testing.assert_allclose(data["power"], leahy, atol=1e-12, rtol=1e-12)
            np.testing.assert_array_equal(
                data["freq"], np.fft.rfftfreq(n, 1 / 256)[1:-1]
            )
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
            state.add_event_data("ev", observed_window(((8, 88),)))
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


def test_dashboard_selection_and_gaps_are_preserved_per_panel(state_manager):
    from models.dashboard import DashboardRun
    from services.dashboard_service import dashboard_analysis

    events = observed_window(((0, 8),))
    original = events.time.copy()
    events.gti = np.array([[0, 2], [6, 8]])
    state_manager.add_event_data("bands", events)
    request = DashboardRun(
        config={
            **CONFIG,
            "analysis": {**CONFIG["analysis"], "selection": {"pi_range": [2, 64]}},
        },
        observations=[
            {"name": "bands", "dataset_id": state_manager.get_event_identity("bands")}
        ],
    )
    progress = []
    result = dashboard_analysis(
        {
            "events": {"bands": events},
            "request": request.model_dump(),
            "session_id": state_manager.session_id,
        },
        lambda kind, event: progress.append(event),
    )
    panels = result["observations"][0]["panels"]
    assert "continuous" in panels["power"]["error"]
    assert "error" in panels["averaged_power"]
    curve = panels["lightcurve"]["data"]
    kept = np.r_[0:16, 48:64]
    times = original[(events.pi >= 2) & (events.pi < 64)]
    counts = np.diff(np.searchsorted(times, np.arange(65) / 8))
    assert counts[16:48].sum() > 0
    np.testing.assert_array_equal(curve["counts"], counts[kept])
    np.testing.assert_array_equal(curve["time"], (kept + 0.5) / 8)
    assert curve["inputs"][0]["selection"]["pi_range"] == [2, 64]
    assert len(progress) == 3
    np.testing.assert_array_equal(events.time, original)
