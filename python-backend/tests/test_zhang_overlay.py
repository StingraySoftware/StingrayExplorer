"""Finite two-term model and zero measured powers on the actual FFT grid."""

import numpy as np
import pytest
from stingray import EventList

from services.deadtime_service import DeadtimeService
from services.state_manager import StateManager


@pytest.mark.parametrize("background", [0.0, 20.0])
def test_model_zero_power_and_two_term_series(background):
    state = StateManager()
    # Four bins between photons. At most one detection in any two-bin
    # window, so B0 = 2(1-r dt), B1 = -4 r dt. Exact zero FFT bins.
    times = (np.arange(0, 640, 4) + 0.5) / 1000
    state.add_event_data("periodic", EventList(time=times, gti=[[0, 0.64]]))
    result = DeadtimeService(state).calculate_pds_correction(
        "periodic",
        dt=0.001,
        segment_size=0.064,
        dead_time=0.0025,
        background_rate=background,
        limit_k=2,
        output_name="periodic_model",
    )
    assert result["success"], result
    data = result["data"]
    assert np.count_nonzero(data["power_uncorrected"]) == 1
    assert data["rate"] == 250
    freq = np.array(data["freq"])
    n = 2 * int(max(freq))
    grid = np.arange(n // 2)
    occupancy = (250 + background) * 0.001
    model = 2 * (1 - occupancy) - (1 - 1 / n) * 4 * occupancy * np.cos(
        2 * np.pi * grid / n
    )
    model = 2 + (model - 2) * 250 / (250 + background)
    expected = np.interp(freq, grid / (n * 0.001), model)
    np.testing.assert_allclose(data["power_model"], expected, rtol=1e-12)
    np.testing.assert_allclose(
        data["power_corrected"],
        2 * np.array(data["power_uncorrected"]) / expected,
        rtol=1e-12,
    )
    assert (
        state.get_analysis_result("periodic_model")["power_model"]
        == data["power_model"]
    )
