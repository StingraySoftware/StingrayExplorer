"""Independent coherent signals, transient boundaries and worker publication."""

import numpy as np
import pytest
from stingray import EventList

from services.state_manager import StateManager
from tests.test_process_jobs import _client, _wait, app as app


def install(state, mode="acceleration"):
    if mode == "acceleration":
        # 8 Hz and -0.001 Hz/s at epoch 0, solved for emission phase 0.125.
        phase = np.arange(510) + 0.125
        time = 2 * phase / (8 + np.sqrt(64 - 0.002 * phase))
        gti = [[0.0, 64.0]]
        more = dict(
            acceleration_min=0.0, acceleration_max=74948.1145, acceleration_count=5
        )
    else:
        time = np.r_[0.0, 1.0, 2.0, 4.0, 5.0, 8 + np.arange(16) / 8, 10.0, 12.0, 12.5]
        gti = [[0.0, 4.0], [6.0, 12.5]]
        more = dict(window_s=2.0)
    events = EventList(time=time[::-1], gti=gti, dt=0, skip_checks=True)
    state.add_event_data("input", events)
    return dict(
        event_list_name="input",
        expected_event_list_id=state.get_event_identity("input"),
        mode=mode,
        frequency_min=7.95,
        frequency_max=8.05,
        frequency_count=5,
        nharm=2,
        output_name="trial",
        **more,
    )


def run(state, args):
    from services.pulsar_scan import ScanRequest, ScanService

    return ScanService(state).run(ScanRequest(**args))


def independent(times, frequency, drift):
    phase = times * frequency + 0.5 * drift * times**2
    return (
        2
        / len(times)
        * sum(abs(np.exp(2j * np.pi * h * phase).sum()) ** 2 for h in (1, 2))
    )


def test_acceleration_sign_and_all_grid_cells_match_complex_exponentials():
    state = StateManager()
    args = install(state)
    result = run(state, args)
    assert result["success"], result
    data = result["data"]
    time = state.get_event_data("input").time
    expected = []
    for acceleration in np.linspace(0, 74948.1145, 5):
        for frequency in np.linspace(7.95, 8.05, 5):
            expected.append(
                independent(time, frequency, -acceleration * frequency / 299792458)
            )
    np.testing.assert_allclose(data["statistic"], expected, rtol=1e-10, atol=1e-9)
    i = data["best_index"]
    assert any("relativistic" in warning for warning in data["warnings"])
    assert i == 12 and data["freq"][i] == 8
    assert data["fdot"][i] == pytest.approx(-0.001)
    assert data["statistic"][i] == pytest.approx(4 * len(time))
    assert "p_value" not in data


def test_transients_never_bridge_gaps_and_keep_quiet_windows():
    state = StateManager()
    args = install(state, "transient")
    result = run(state, args)
    assert result["success"], result
    data = result["data"]
    assert data["photons"][::5] == [2, 1, 0, 16, 1]
    assert np.asarray(data["windows"], float).tolist() == [
        [0, 2],
        [2, 4],
        [6, 8],
        [8, 10],
        [10, 12],
    ]
    assert data["statistic"][5:15] == [None] * 10
    assert data["best_index"] == 17
    expected = [
        independent(np.arange(16) / 8, f, 0) for f in np.linspace(7.95, 8.05, 5)
    ]
    np.testing.assert_allclose(data["statistic"][15:20], expected, atol=1e-10)


@pytest.mark.parametrize("case", ["stale", "work", "drift", "duration", "precision"])
def test_invalid_scan_does_not_publish(case):
    state = StateManager()
    args = install(state, "transient" if case == "duration" else "acceleration")
    args.update(
        {
            "stale": dict(expected_event_list_id="old"),
            "work": dict(frequency_count=8192, acceleration_count=256),
            "drift": dict(acceleration_max=3e8),
            "duration": dict(window_s=1e-10),
            "precision": dict(reference_time="1e25"),
        }[case]
    )
    assert not run(state, args)["success"]
    assert state.get_analysis_result("trial") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["cancel", "mutate"])
async def test_worker_guards(app, action):
    from services.pulsar_scan import ScanRequest, ScanService

    state = app.state.state_manager
    request = ScanRequest(**install(state), background=True)
    async with await _client(app) as client:
        with state._lock:
            response = ScanService(state).run(request, app.state.job_manager)
            if action == "mutate":
                state.get_event_data("input").time[0] += 0.125
        assert response["success"], response
        job_id = response["data"]["job_id"]
        if action == "cancel":
            assert (await client.post(f"/api/jobs/{job_id}/cancel")).json()["success"]
        job = await _wait(client, job_id)
        assert job["status"] == ("cancelled" if action == "cancel" else "failed")
        assert state.get_analysis_result("trial") is None


def test_decimal_windows_and_high_epoch_keep_half_open_bins():
    state = StateManager()
    args = install(state, "transient")
    origin = 300_000_000.0
    events = EventList(
        time=origin + np.array([0.0, 0.29, 0.3, 0.5, 0.6, 0.7, 0.9]),
        dt=0,
        gti=[[origin, origin + 0.9]],
        skip_checks=True,
    )
    state.add_event_data("input", events)
    result = run(
        state,
        dict(
            args, window_s=0.3, expected_event_list_id=state.get_event_identity("input")
        ),
    )
    assert result["success"], result
    assert result["data"]["photons"][::5] == [2, 2, 2]
