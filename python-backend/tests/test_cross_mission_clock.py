"""Paired FFTs must use the same bins on the Crab excerpt at either epoch."""

from copy import deepcopy

import numpy as np
from packaging.version import Version
import pytest
import stingray
from stingray import AveragedCrossspectrum

from services.spectrum_service import SpectrumService
from services.timing_service import TimingService
from tests.mission_astrosat import detector_pair
from tests.clock_oracles import expected_fft_origin


def _check(actual, reference):
    np.testing.assert_allclose(
        np.asarray(actual, dtype=complex if np.iscomplexobj(reference) else float), reference, rtol=2e-12, atol=2e-14, equal_nan=True
    )


@pytest.fixture
def pair(state_manager):
    a, b = detector_pair()
    dt, bins = float(20 * a.dt), 24
    segment = bins * dt
    origin = a.gti[0, 0]
    state_manager.add_event_data("first", a)
    state_manager.add_event_data("second", b)
    local = deepcopy((a, b))
    for events in local:
        events.time = events.time - origin
        events.gti = events.gti - origin
    direct = AveragedCrossspectrum.from_events(
        *local, dt=dt, segment_size=segment, norm="leahy", silent=True
    )
    # Independent grid. Keep the same whole segments for both counters.
    edges = np.arange(39 * bins + 1) * dt
    rows = np.array([np.histogram(ev.time, bins=edges)[0].reshape(39, bins) for ev in local])
    accepted = rows[:, np.all(rows.sum(axis=2) >= 2, axis=0)]
    m = accepted.shape[1]
    assert m == direct.m == 34
    n1, n2 = accepted.sum(axis=2).mean(axis=1)
    x, y = np.fft.rfft(accepted, axis=2)[:, :, 1:-1]
    cross = (x.conj() * y).mean(axis=0)
    first, second = [np.mean(np.abs(z) ** 2, axis=0) for z in (x, y)]
    bias = (first * second - (first - n1) * (second - n2)) / m
    coherence = np.maximum(np.abs(cross) ** 2 - bias, 0) / (first * second)
    _check(direct.power, 2 * cross / np.sqrt(n1 * n2))
    _check(direct.freq, np.arange(1, bins // 2) / segment)
    yield ("first", "second", dt, segment), direct, coherence, origin
    for name, stream in zip(("first", "second"), local):
        original = state_manager.get_event_data(name)
        np.testing.assert_array_equal(original.time, stream.time + origin)
        np.testing.assert_array_equal(original.gti, stream.gti + origin)


def test_paired_cross_spectrum_keeps_original_gti(state_manager, pair):
    args, direct, _, origin = pair
    result = SpectrumService(state_manager).create_averaged_cross_spectrum(
        *args, output_name="cross"
    )
    assert result["success"], result["message"]
    data = result["data"]
    _check(data["power"], np.abs(direct.power))
    _check(data["power_phase"], np.angle(direct.power))
    _check(data["freq"], direct.freq)
    assert data["metadata"]["units"] == {"freq": "Hz", "power": "", "power_phase": "rad"}
    assert np.longdouble(data["parameters"]["fft_origin_s"]) == expected_fft_origin(
        state_manager.get_event_data("first").gti, direct.segment_size
    )
    gti = state_manager.get_event_data("first").gti
    np.testing.assert_array_equal(np.array(data["parameters"]["analysis_gti"], dtype=np.longdouble), gti)
    stored = state_manager.get_spectrum_data("cross")
    for spectrum in (stored, stored.pds1, stored.pds2):
        np.testing.assert_array_equal(spectrum.gti, gti)


def test_paired_lags_use_relative_grid(state_manager, pair):
    args, direct, coherence, origin = pair
    result = TimingService(state_manager).calculate_time_lags(*args, output_name="lags")
    assert result["success"], result["message"]
    data = result["data"]
    _check(data["freq"], direct.freq)
    _check(data["phase_lags"], np.angle(direct.power))
    _check(data["time_lags"], direct.time_lag()[0])
    errors = np.full_like(coherence, np.nan)
    valid = coherence > 0
    assert valid.sum() == 4
    errors[valid] = np.sqrt((1 - coherence[valid]) / (2 * coherence[valid] * direct.m))
    _check(data["phase_lags_err"], errors)
    _check(data["time_lags_err"], errors / (2 * np.pi * direct.freq))
    if Version(stingray.__version__) >= Version("2.3"):
        _check(direct.phase_lag()[1][valid], errors[valid])
    assert data["metadata"]["units"]["time_lags_err"] == "s"
    assert data["metadata"]["units"]["phase_lags_err"] == "rad"
    assert np.longdouble(data["provenance"]["parameters"]["fft_origin_s"]) == expected_fft_origin(
        state_manager.get_event_data("first").gti, direct.segment_size
    )


def test_paired_coherence_uses_relative_grid(state_manager, pair):
    args, direct, coherence, origin = pair
    result = TimingService(state_manager).calculate_coherence(*args, output_name="coherence")
    assert result["success"], result["message"]
    data = result["data"]
    _check(data["freq"], direct.freq)
    _check(data["coherence"], coherence)
    errors = np.maximum(1 / direct.m, np.sqrt(2 * coherence / direct.m) * (1 - coherence))
    _check(data["coherence_err"], errors)
    if Version(stingray.__version__) >= Version("2.3"):
        measured, reported = direct.raw_coherence()
        _check(measured, coherence)
        _check(reported, errors)
    assert data["metadata"]["units"]["coherence"] == "1"
    assert np.longdouble(data["provenance"]["parameters"]["fft_origin_s"]) == expected_fft_origin(
        state_manager.get_event_data("first").gti, direct.segment_size
    )
