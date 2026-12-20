"""Independent FFT reference for grouped windows, ridges and fractional rms."""

from hashlib import sha256

import numpy as np
import pytest
from stingray import DynamicalPowerspectrum
from tests.mission_rxte import observed_window, reference_events
from services.dynamical_diagnostics import DiagnosticRequest, DiagnosticService
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.test_process_jobs import _client, _wait, app as app


ORIGIN = 25.25
CENTERS = ORIGIN + np.array([1, 3, 5, 11, 13, 15, 17])


def install(state, norm="leahy"):
    # These windows have distinct maxima in [1,5] Hz. They are a numerical
    # test of ridge tracking and carry no claim of astrophysical significance.
    events = observed_window(((ORIGIN, ORIGIN + 6), (ORIGIN + 10, ORIGIN + 18)))
    edges = CENTERS[:, None] - 1 + np.arange(33) / 16
    blocks = np.diff(np.searchsorted(events.time, edges), axis=1)
    np.testing.assert_array_equal(blocks.sum(axis=1), [71, 64, 59, 67, 64, 80, 62])
    state.add_event_data("events", events)
    result = SpectrumService(state).create_dynamical_power_spectrum(
        "events", 1 / 16, 2, norm=norm, output_name="dynamic"
    )
    assert result["success"], result
    direct = DynamicalPowerspectrum(events.to_lc(dt=1 / 16), segment_size=2, norm=norm)
    stored = state.get_spectrum_data("dynamic")
    for field in ("dyn_ps", "time", "freq", "df"):
        np.testing.assert_array_equal(getattr(stored, field), getattr(direct, field))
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
    np.testing.assert_array_equal(data["time"], ORIGIN + np.repeat([2, 12, 16], 5))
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
    positions = np.argmax(powers[:, 1:10], axis=1) + 1
    np.testing.assert_array_equal(positions, [9, 9, 3, 6, 3, 7, 8])
    assert ridge["data"]["freq"] == [(i + 1) / 2 for i in positions]
    np.testing.assert_array_equal(ridge["data"]["time"], CENTERS)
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
            assert response["data"]["freq"] == [5, 5, 2, 3.5, 2, 4, 4.5]
            assert (
                state.get_analysis_result("derived")["provenance"]["input_source"][
                    "result_id"
                ]
                == args["expected_result_id"]
            )


def test_rebin_resolves_mission_epoch_roundoff_without_bridging_gap():
    from services.dynamical_diagnostics import calculate

    from astropy.io import fits
    from tests.mission_astrosat import OBSERVATION, crab_events

    # Five measured windows of the Crab excerpt at the original UTC epoch.
    # The third window must not be joined to the fourth across the gap.
    events = crab_events()
    dt = 2000 * fits.getval(OBSERVATION, "TIMEDEL", ext=1)
    starts = np.array([0, 1, 2, 4, 5]) * 5 * dt
    edges = starts[:, None] + np.arange(6) * dt
    counts = np.diff(np.searchsorted(events.time - events.time[0], edges), axis=1)
    assert np.all(counts.sum(axis=1))
    powers = (
        2 * abs(np.fft.rfft(counts, axis=1)[:, 1:]) ** 2 / counts.sum(axis=1).mean()
    )
    times = events.time[0] + (starts + 2.5 * dt)
    payload = dict(
        request=dict(
            spectrum_name="LAXPC Crab",
            expected_result_id=sha256(powers.tobytes()).hexdigest(),
            method="rebin",
            time_factor=2,
            frequency_factor=2,
        ),
        df=1 / (5 * dt),
        norm="leahy",
        warnings=[],
        freq=np.fft.rfftfreq(5, dt)[1:],
        time=times,
        power=powers.T,
    )
    result = calculate(payload)
    np.testing.assert_allclose(
        result["power"], [powers[:2].mean(), powers[3:].mean()], rtol=1e-14
    )
    # The diagnostic table returns binary64 group centers; keep the
    # independent native mission-window means before that public rounding.
    np.testing.assert_array_equal(
        result["time"], [float(times[:2].mean()), float(times[3:].mean())]
    )
    assert result["df"] == 2 / (5 * dt)
    assert result["window_duration"] == pytest.approx(10 * dt)


def test_native_rxte_windows_cannot_be_resolved_as_float_julian_seconds():
    from services.dynamical_diagnostics import calculate

    events = reference_events()
    # Absolute Julian seconds lose the precision needed for five-tick
    # windows. Use two occupied groups and their measured Fourier powers.
    dt = events.dt
    start = events.gti[0, 0]
    ticks = np.floor((events.time - start) / dt).astype(int)
    starts = np.unique(ticks[ticks >= 0] // 5)[:2] * 5
    counts = np.diff(np.searchsorted(ticks, starts[:, None] + np.arange(6)), axis=1)
    assert np.all(counts.sum(axis=1))
    epoch = float(events.mjdref + 2400000.5) * 86400
    time = epoch + np.asarray(start + (starts + 2.5) * dt, dtype=float)
    assert np.spacing(time[0]) > 5 * dt
    powers = abs(np.fft.rfft(counts, axis=1)[:, 1:]) ** 2
    payload = dict(
        request=dict(
            method="rebin",
            spectrum_name="m82",
            expected_result_id=sha256(powers.tobytes()).hexdigest(),
        ),
        df=1 / (5 * dt),
        norm="none",
        warnings=[],
        freq=np.fft.rfftfreq(5, dt)[1:],
        time=time,
        power=powers.T,
    )
    with pytest.raises(ValueError, match="precision"):
        calculate(payload)
