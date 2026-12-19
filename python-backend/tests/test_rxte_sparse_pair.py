"""Paired FFTs require simultaneous photon pairs in one complete window."""

import numpy as np
import pytest
from stingray import AveragedCrossspectrum

from services.spectrum_service import SpectrumService
from services.timing_service import TimingService
from tests.mission_rxte import observed_window


@pytest.mark.parametrize(
    "operation",
    ["create_averaged_cross_spectrum", "calculate_time_lags", "calculate_coherence"],
)
def test_no_shared_segment_with_two_photons_each(state_manager, operation):
    for pi in (148, 134):
        stream = observed_window(((27, 35), (47, 55)), pi=(pi, pi + 1))
        np.testing.assert_array_equal(
            np.diff(np.searchsorted(stream.time, stream.gti), axis=1).ravel(), [1, 1]
        )
        state_manager.add_event_data(str(pi), stream)
    service = SpectrumService if operation.startswith("create") else TimingService
    result = getattr(service(state_manager), operation)(
        "148", "134", dt=1 / 16, segment_size=8, output_name="empty"
    )
    assert not result["success"]
    assert "two photons in the same complete segment" in result["message"]
    assert not state_manager.has_spectrum_data("empty")
    assert not state_manager.has_analysis_result("empty")


def test_late_shared_segment_gives_signed_lags(state_manager):
    # The first window has no PI 161 photons. In the next, PI 161 trails
    # PI 147 by one and two bins. A software sign test, not a physical lag.
    streams, transforms = [], []
    for pi, ticks in ((147, [84, 122]), (161, [85, 124])):
        events = observed_window(((2, 18),), pi=(pi, pi + 1))
        streams.append(events)
        state_manager.add_event_data(str(pi), events)
        times = events.time[events.time >= 10]
        np.testing.assert_array_equal(np.floor((times - 10) * 16), ticks)
        counts = np.diff(np.searchsorted(times, 10 + np.arange(129) / 16))
        transforms.append(np.fft.rfft(counts)[1:-1])
    direct = AveragedCrossspectrum.from_events(
        *streams, dt=1 / 16, segment_size=8, norm="leahy", silent=True
    )
    assert direct.m == 1
    result = TimingService(state_manager).calculate_time_lags(
        "147", "161", dt=1 / 16, segment_size=8, freq_range=(0.25, 2.0)
    )
    assert result["success"], result["message"]
    data = result["data"]
    freq = np.arange(2, 17) / 8
    phase = np.angle(transforms[0].conj() * transforms[1])[1:16]
    np.testing.assert_array_equal(data["freq"], freq)
    np.testing.assert_allclose(data["phase_lags"], phase, rtol=0, atol=1e-12)
    np.testing.assert_allclose(
        data["time_lags"], phase / (2 * np.pi * freq), rtol=0, atol=1e-12
    )
    np.testing.assert_allclose(
        data["time_lags"], direct.time_lag()[0][1:16], rtol=0, atol=1e-12
    )
    assert np.median(data["time_lags"]) == pytest.approx(-0.09375, abs=1e-12)
