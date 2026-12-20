"""Measured RXTE M82 dynamical renderer input and independent Fourier check."""

from contextlib import redirect_stdout
import json
from pathlib import Path
import sys

import numpy as np
from stingray import DynamicalPowerspectrum

from services.analysis_jobs import _preview
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import SHA256, load_observation, observed_window, reference_events


def capture():
    state = StateManager()
    load_observation(state)
    request = dict(
        event_list_name="m82",
        expected_dataset_id=state.get_event_identity("m82"),
        dt=.06250001,
        segment_size=8.01,
        norm="leahy",
        output_name="m82_dynamic",
    )
    result = SpectrumService(state).create_dynamical_power_spectrum(**request)
    assert result["success"], result["message"]
    stored = state.get_spectrum_data(request["output_name"])
    events = reference_events()
    direct = DynamicalPowerspectrum(events.to_lc(1 / 16), segment_size=8, norm="leahy")
    times = events.time - events.gti[0, 0]
    blocks = np.diff(np.searchsorted(times, np.arange(1537) / 16)).reshape(12, 128)
    assert blocks.sum() == 3311
    expected = 2 * abs(np.fft.rfft(blocks, axis=1)[:, 1:-1]) ** 2 / blocks.sum(axis=1).mean()
    np.testing.assert_array_equal(stored.freq, np.arange(1, 64) / 8)
    np.testing.assert_array_equal(stored.time, direct.time)
    np.testing.assert_array_equal(stored.freq, direct.freq)
    np.testing.assert_allclose(stored.dyn_ps, direct.dyn_ps, rtol=2e-12, atol=1e-13)
    np.testing.assert_allclose(stored.dyn_ps, expected.T, rtol=2e-12, atol=1e-13)
    np.testing.assert_array_equal(result["data"]["dyn_ps"], stored.dyn_ps)
    assert sum("time resolution" in w for w in result["warnings"]) == 1
    assert sum("FFT segments use" in w for w in result["warnings"]) == 1
    return dict(observation_sha256=SHA256, request=request, data=result["data"],
                warnings=result["warnings"])


def test_rxte_dynamical_renderer_capture():
    capture()


def capture_odd_grid():
    samples, windows = 2052, 3
    dt = 1 / 1024
    duration = samples * dt
    intervals = ((0, windows * duration),)
    events = observed_window(intervals)
    state = StateManager()
    state.add_event_data("m82_odd", events)
    request = dict(
        event_list_name="m82_odd",
        expected_dataset_id=state.get_event_identity("m82_odd"),
        dt=dt,
        segment_size=duration,
        norm="leahy",
        output_name="m82_odd_dynamic",
    )
    result = SpectrumService(state).create_dynamical_power_spectrum(**request)
    assert result["success"], result["message"]
    stored = state.get_spectrum_data(request["output_name"])
    direct = DynamicalPowerspectrum(events.to_lc(dt), segment_size=duration, norm="leahy")
    edges = np.arange(windows * samples + 1) * dt
    counts = np.diff(np.searchsorted(events.time, edges)).reshape(windows, samples)
    assert counts.sum() == len(events.time)
    assert np.all(counts.sum(axis=1) > 0)
    expected = 2 * abs(np.fft.rfft(counts, axis=1)[:, 1:-1]) ** 2 / counts.sum(axis=1).mean()
    np.testing.assert_array_equal(stored.freq, direct.freq)
    # The separate native direct Stingray check above is exact. The
    # NumPy binary64 FFT grid has one rounded step; compare its independent
    # arithmetic to the native-precision grid within one binary64 epsilon.
    np.testing.assert_allclose(
        stored.freq, np.fft.rfftfreq(samples, dt)[1:-1],
        rtol=np.finfo(float).eps, atol=0,
    )
    np.testing.assert_array_equal(stored.time, (np.arange(windows) + .5) * duration)
    np.testing.assert_array_equal(stored.time, direct.time)
    np.testing.assert_allclose(stored.dyn_ps, direct.dyn_ps, rtol=2e-12, atol=1e-13)
    np.testing.assert_allclose(stored.dyn_ps, expected.T, rtol=2e-12, atol=1e-13)
    assert stored.dyn_ps.shape == (1025, windows)
    # Historical renderer snapshots retained this entire numerical grid.
    # Reconstruct the old transport from the validated stored product.
    legacy = dict(result["data"])
    del legacy["display_projection"]
    legacy.update(
        time=np.asarray(stored.time, dtype=float).tolist(),
        freq=np.asarray(stored.freq, dtype=float).tolist(),
        shape=list(stored.dyn_ps.shape),
        dyn_ps=np.asarray(stored.dyn_ps, dtype=float).tolist(),
    )
    return dict(observation_sha256=SHA256, intervals=intervals,
                photons_per_window=counts.sum(axis=1).tolist(), request=request,
                legacy=legacy, warnings=result["warnings"])


def test_rxte_dynamical_odd_grid_capture():
    captured = capture_odd_grid()
    fixture = json.loads((Path(__file__).resolve().parents[2] /
                          "src/test/rxteDynamicalOdd.json").read_bytes())
    for key in ("observation_sha256", "intervals", "photons_per_window"):
        assert json.loads(json.dumps(captured[key])) == fixture[key]
    for key in ("time", "shape"):
        np.testing.assert_array_equal(captured["legacy"][key], fixture["legacy"][key])
    # The historical capture was generated with a binary64 FFT step, and
    # its exact stored coordinates stay unchanged. A wider native FFT step
    # rounded into the public array today can differ by one binary64 ULP.
    samples = round(captured["request"]["segment_size"] / captured["request"]["dt"])
    historical_freq = np.fft.rfftfreq(samples, captured["request"]["dt"])[1:-1]
    np.testing.assert_array_equal(fixture["legacy"]["freq"], historical_freq)
    np.testing.assert_array_max_ulp(captured["legacy"]["freq"], historical_freq, maxulp=1)
    np.testing.assert_allclose(captured["legacy"]["dyn_ps"], fixture["legacy"]["dyn_ps"],
                               rtol=2e-12, atol=1e-13)


def test_rxte_worker_projection_of_full_resolution_measurements():
    state = StateManager()
    load_observation(state)
    events = reference_events()
    n = 32768
    dt = 1 / n
    result = SpectrumService(state).create_dynamical_power_spectrum(
        "m82", dt, 1, norm="frac", output_name="dynamic_preview"
    )
    assert result["success"], result["message"]
    stored = state.get_spectrum_data("dynamic_preview")
    preview = _preview(state.get_event_data("m82"), dt, 1, "frac")
    direct = DynamicalPowerspectrum(events.to_lc(dt), segment_size=1, norm="frac")
    counts = np.diff(np.searchsorted(events.time - events.gti[0, 0],
                                     np.arange(99 * n + 1) / n)).reshape(99, n)
    assert counts.sum() == 3415
    assert counts[:16].sum() == 607
    edges = np.arange(513) * (n // 2 - 1) // 512
    for size, data in ((16, preview), (99, result["data"])):
        blocks = counts[:size]
        expected = 2 * dt * abs(np.fft.rfft(blocks, axis=1)[:, 1:-1]) ** 2 / (n * blocks.mean() ** 2)
        groups = np.vstack([
            expected[:, lo:hi].mean(axis=1)
            for lo, hi in zip(edges[:-1], edges[1:], strict=True)
        ])
        metadata = data["display_projection"]
        assert metadata["full_shape"] == [16383, size]
        assert metadata["display_shape"] == [512, size]
        assert metadata["time_gap_count"] == metadata["omitted_nonfinite"] == 0
        np.testing.assert_array_equal(metadata["frequency_index_edges"], edges)
        np.testing.assert_array_equal(data["freq"], (edges[:-1] + edges[1:] + 1) / 2)
        np.testing.assert_array_equal(data["time"], direct.time[:size])
        np.testing.assert_allclose(data["dyn_ps"], groups, rtol=2e-12, atol=2e-15)
        if size == 99:
            np.testing.assert_allclose(stored.dyn_ps, expected.T, rtol=2e-12, atol=2e-15)
    np.testing.assert_array_equal(stored.freq, direct.freq)
    np.testing.assert_array_equal(stored.time, direct.time)
    np.testing.assert_allclose(stored.dyn_ps, direct.dyn_ps, rtol=2e-12, atol=2e-15)


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        record = capture_odd_grid() if "--odd-grid" in sys.argv else capture()
    print(json.dumps(record, allow_nan=False, indent=2))
