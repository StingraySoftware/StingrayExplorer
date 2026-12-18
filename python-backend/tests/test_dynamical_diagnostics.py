"""Independent FFT reference for grouped windows, ridges and fractional rms."""

import numpy as np
import pytest
from stingray import EventList
from services.dynamical_diagnostics import DiagnosticRequest, DiagnosticService
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.test_process_jobs import _client, _wait, app as app


def install(state, norm="leahy"):
    n = 32
    bins = np.arange(n)
    peaks = np.array([4, 5, 6, 8, 4, 5, 6])
    blocks = np.rint(
        50 + np.arange(7)[:, None] + 20 * np.sin(2 * np.pi * peaks[:, None] * bins / n)
    ).astype(int)
    starts = np.array([0, 2, 4, 10, 12, 14, 16])
    times = (starts[:, None] + (bins + 0.5) / 16).ravel()
    events = EventList(time=np.repeat(times, blocks.ravel()), gti=[[0, 6], [10, 18]])
    state.add_event_data("events", events)
    result = SpectrumService(state).create_dynamical_power_spectrum(
        "events", 1 / 16, 2, norm=norm, output_name="dynamic"
    )
    assert result["success"], result
    args = {
        "spectrum_name": "dynamic",
        "expected_result_id": result["data"]["result_id"],
    }
    fft = np.fft.rfft(blocks, axis=1)[:, 1:-1]
    leahy = 2 * abs(fft) ** 2 / blocks.sum(axis=1).mean()
    return args, leahy, blocks.sum(axis=1).mean() / 2


def test_rebin_resets_at_gaps_and_keeps_parent():
    state = StateManager()
    args, powers, _ = install(state)
    source = state.get_spectrum_data("dynamic")
    before = source.dyn_ps.copy()
    request = DiagnosticRequest(
        **args, method="rebin", time_factor=2, frequency_factor=3, output_name="groups"
    )
    service = DiagnosticService(state)
    result = service.run(request)
    assert result["success"], result
    data = result["data"]
    np.testing.assert_array_equal(data["time"], np.repeat([2, 12, 16], 5))
    np.testing.assert_array_equal(data["freq"], np.tile([1, 2.5, 4, 5.5, 7], 3))
    expected = [
        powers[i : i + 2, j : j + 3].mean() for i in [0, 3, 5] for j in range(0, 15, 3)
    ]
    np.testing.assert_allclose(data["power"], expected, atol=1e-12)
    assert any("1 time columns" in s for s in data["warnings"])
    assert not service.run(request)["success"]
    np.testing.assert_array_equal(before, source.dyn_ps)


@pytest.mark.parametrize("norm", ["abs", "none", "frac", "leahy"])
def test_rms_fractional_edge_weights_and_negative_noise(norm):
    state = StateManager()
    args, leahy, rate = install(state, norm)
    for noise in (0, 0.002, 100):
        request = DiagnosticRequest(
            **args, method="band_rms", freq_min=1.6, freq_max=4.1, noise_density=noise
        )
        result = DiagnosticService(state).run(request)
        assert result["success"], result
        data = result["data"]
        # Half-Hz bins with centres 1.5 to 4 Hz. First and last contribute 0.15 and 0.35 Hz.
        expected = (leahy[:, 2:8] / rate) @ np.array(
            [0.15, 0.5, 0.5, 0.5, 0.5, 0.35]
        ) - 2.5 * noise
        np.testing.assert_allclose(data["variance"], expected, atol=1e-12)
        for actual, value in zip(data["rms"], expected):
            if value < 0:
                assert actual is None
            else:
                assert actual == pytest.approx(np.sqrt(value), abs=1e-12)


def test_ridge_shift_add_and_parent_identity():
    state = StateManager()
    args, powers, _ = install(state)
    service = DiagnosticService(state)
    options = dict(**args, freq_min=1, freq_max=5)
    ridge = service.run(DiagnosticRequest(**options, method="ridge"))
    positions = [3, 4, 5, 7, 3, 4, 5]
    assert ridge["data"]["freq"] == [(i + 1) / 2 for i in positions]
    assert ridge["data"]["time"] == [1, 3, 5, 11, 13, 15, 17]
    request = DiagnosticRequest(**options, method="shift_add", half_width=3)
    shifted = service.run(request)
    assert shifted["data"]["frequency_offset"] == list(np.arange(-3, 4) / 2)
    expected = np.mean(
        [row[i - 3 : i + 4] for row, i in zip(powers, positions)], axis=0
    )
    np.testing.assert_allclose(shifted["data"]["power"], expected, atol=1e-12)
    assert not service.run(
        DiagnosticRequest(**options, method="shift_add", half_width=4)
    )["success"]
    state.remove_spectrum_data("dynamic")
    install(state)
    assert not service.run(request)["success"]


@pytest.mark.parametrize(
    "issue", ["missing", "grid", "negative", "interval", "oversize", "overlap"]
)
def test_reject_invalid_grid_or_missing_values(issue):
    state = StateManager()
    args, _, _ = install(state)
    dp = state.get_spectrum_data("dynamic")
    if issue == "missing":
        dp.dyn_ps[0, 0] = np.nan
    if issue == "grid":
        dp.freq[1] += 0.01
    if issue == "negative":
        dp.dyn_ps[1, 2] = -1
    if issue == "overlap":
        dp.time[1] -= 0.01
    req = dict(method="ridge", freq_min=1, freq_max=8 if issue == "interval" else 5)
    if issue == "oversize":
        req = dict(method="rebin", time_factor=10)
    response = DiagnosticService(state).run(
        DiagnosticRequest(**args, **req, output_name="unsafe")
    )
    assert not response["success"]
    assert not state.list_analysis_result_names()


@pytest.mark.asyncio
@pytest.mark.parametrize("replace", [False, True])
async def test_worker_publication(app, replace):
    state = app.state.state_manager
    args, _, _ = install(state)
    request = DiagnosticRequest(
        **args,
        method="ridge",
        freq_min=1,
        freq_max=5,
        background=True,
        output_name="derived",
    )
    with state._lock:
        result = DiagnosticService(state).run(request, app.state.job_manager)
        assert result["success"], result
        if replace:
            state.remove_spectrum_data("dynamic")
            install(state)
    async with await _client(app) as client:
        job = await _wait(client, result["data"]["job_id"])
        if replace:
            assert job["status"] == "failed" and "replaced" in job["error"]
            assert not state.has_analysis_result("derived")
        else:
            assert job["status"] == "completed", job
            response = (await client.get(f"/api/jobs/{job['id']}/result")).json()
            assert response["data"]["freq"] == [2, 2.5, 3, 4, 2, 2.5, 3]
            assert (
                state.get_analysis_result("derived")["provenance"]["input_source"][
                    "result_id"
                ]
                == args["expected_result_id"]
            )


def test_rebin_resolves_mission_epoch_roundoff_without_bridging_gap():
    from services.dynamical_diagnostics import calculate

    times = 580000000.0 + np.array([0, 0.1, 0.2, 0.4, 0.5])
    payload = dict(
        request=dict(
            method="rebin",
            time_factor=2,
            frequency_factor=2,
            spectrum_name="dynamic",
            expected_result_id="checked",
        ),
        df=10.0,
        norm="frac",
        warnings=[],
        freq=np.array([10.0, 20.0]),
        time=times,
        power=np.array([[1, 2, 100, 4, 5], [6, 7, 100, 9, 10]]),
    )
    result = calculate(payload)
    assert result["power"] == [4.0, 7.0]
    assert result["df"] == 20.0
    assert result["window_duration"] == 0.2
    payload["time"] = 1e16 + times
    with pytest.raises(ValueError, match="precision"):
        calculate(payload)
