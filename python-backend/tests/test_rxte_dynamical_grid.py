"""RXTE PCA compressed display and full-resolution Fourier measurements."""

import numpy as np
from stingray import DynamicalPowerspectrum

from services.analysis_helpers import collect_warnings
from services.scientific_compatibility import compatible_event_lightcurve
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import observed_window


def dynamical_state():
    state = StateManager()
    width = 1049 * 2**-20
    events = observed_window(((0, 8192 * width),))
    state.add_event_data("ev1", events)
    result = SpectrumService(state).create_dynamical_power_spectrum(
        "ev1", 0.001, 2048 * width, norm="frac", output_name="dynamic"
    )
    assert result["success"], result["message"]
    spectrum = state.get_spectrum_data("dynamic")
    assert spectrum.result_identity["warnings"] == result["data"]["warnings"]
    assert np.shape(result["data"]["dyn_ps"]) == (512, 4)
    assert spectrum.dyn_ps.shape == (1023, 4)
    return state


def test_dynamic_m82_cells_match_instrument_bins():
    state = dynamical_state()
    spec = state.get_spectrum_data("dynamic")
    events = state.get_event_data("ev1")
    dt = 1049 * 2**-20
    counts = np.diff(np.searchsorted(events.time, np.arange(8193) * dt)).reshape(
        4, 2048
    )
    np.testing.assert_array_equal(counts.sum(axis=1), [58, 73, 81, 94])
    direct = DynamicalPowerspectrum(
        events.to_lc(dt=dt), segment_size=2048 * dt, norm="frac"
    )
    np.testing.assert_array_equal(spec.time, (np.arange(4) + 0.5) * 2048 * dt)
    np.testing.assert_array_equal(spec.freq, direct.freq)
    np.testing.assert_allclose(spec.freq, np.arange(1, 1024) / (2048 * dt), rtol=1e-14)
    fft = np.fft.rfft(counts, axis=1)[:, 1:-1]
    expected = 2 * dt * 2048 * abs(fft) ** 2 / counts.sum(axis=1).mean() ** 2
    for other in (direct.dyn_ps, expected.T):
        np.testing.assert_allclose(spec.dyn_ps, other, rtol=1e-12, atol=1e-14)
    notes = spec.result_identity["warnings"]
    assert sum("time resolution" in w for w in notes) == 1, notes


def test_distinct_rounded_widths_remain_separate():
    events = observed_window(((0, 2),))
    notes = []
    for requested in (0.001, 0.0016, 0.001):
        with collect_warnings(notes):
            compatible_event_lightcurve(events, requested)
    clocks = [w for w in notes if "time resolution" in w]
    assert len(clocks) == 2, clocks
    for note, ticks in zip(clocks, [1049, 1678], strict=True):
        assert str(ticks * 2**-20) in note
