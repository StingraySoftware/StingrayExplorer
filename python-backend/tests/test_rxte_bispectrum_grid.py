"""Third-order cumulants on measured RXTE PCA photons only."""

import numpy as np
import pytest

from services.timing_service import TimingService
from tests.mission_rxte import load_observation, reference_events


def independent(events, dt, maxlag):
    """Average products at measured triples and zero only unsupported pairs."""
    start, stop = events.gti[0]
    n = int((stop - start) // dt)
    counts = np.diff(np.searchsorted(events.time - start, np.arange(n + 1) * dt))
    centered = counts - counts.mean()
    lag = np.arange(-maxlag, maxlag + 1)
    moments = np.zeros((len(lag), len(lag)))
    for i, k in enumerate(lag):
        for j, offset in enumerate(lag):
            index = np.arange(-min(0, k, offset), n - max(0, k, offset))
            if len(index):
                moments[i, j] = np.mean(
                    centered[index] * centered[index + k] * centered[index + offset]
                )
    windowed = moments * (np.abs(np.add.outer(lag, lag)) < maxlag)
    return counts, moments, np.fft.fftshift(np.fft.fft2(np.fft.ifftshift(windowed)))


@pytest.mark.parametrize("maxlag", [6, -6, 7, 25])
def test_maxlag_requires_observed_support(state_manager, maxlag):
    load_observation(state_manager)
    result = TimingService(state_manager).create_bispectrum(
        "m82", dt=16, maxlag=maxlag, output_name="limit"
    )
    assert not result["success"], (
        "lag at the length of the light curve wraps a sample from the opposite end"
    )
    assert "6 complete bins" in result["message"] and "5" in result["message"]
    assert not state_manager.has_analysis_result("limit")


@pytest.mark.parametrize("maxlag", [2, 5, -5])
def test_largest_supported_maxlag_and_partial_tail(state_manager, maxlag):
    load_observation(state_manager)
    result = TimingService(state_manager).create_bispectrum(
        "m82", dt=16, maxlag=maxlag, output_name="valid"
    )
    assert result["success"], result["message"]
    stored = state_manager.get_analysis_result("valid")
    counts, moments, spectrum = independent(reference_events(), 16, abs(maxlag))
    assert len(counts) == 6
    np.testing.assert_array_equal(stored.lc.counts, counts)
    np.testing.assert_allclose(stored.cum3, moments, rtol=1e-12, atol=1e-10)
    np.testing.assert_allclose(stored.bispec, spectrum, rtol=1e-12, atol=1e-9)
    assert any("6 complete bins" in w for w in result["warnings"])
    assert any("no overlapping triples" in w for w in stored.warnings) == (
        abs(maxlag) == 5
    )
    assert stored.warnings == result["data"]["warnings"] == result["warnings"]
