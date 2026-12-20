"""Dead-time spectra on LAXPC rows. The user window is not a live-time GTI."""

from copy import copy, deepcopy

import numpy as np
from stingray import AveragedPowerspectrum
from stingray.deadtime.fad import FAD

from services.deadtime_service import DeadtimeService
from tests.mission_astrosat import detector_pair


def _relative(events, origin):
    local = deepcopy(events)
    local.time = events.time - origin
    local.gti = events.gti - origin
    return local


def _independent_fractional_fad(a, b, dt, bins, sigma):
    """Histogram the measured arrivals, then compute fractional rms²/Hz."""
    start, stop = np.asarray(a.gti[0], dtype=np.longdouble)
    duration = bins * dt
    # Accept a final edge within Stingray's 10 microsecond tolerance.
    # Inputs have already been screened to the original half-open window.
    segments = int(np.ceil((stop - start + 1e-5) / duration)) - 1
    edges = np.arange(bins + 1) * dt
    rows = []
    for i in range(segments):
        counts = []
        for events in (a, b):
            local = events.time.astype(np.longdouble) - start - i * duration
            values = local[(local >= 0) & (local < duration)]
            counts.append(np.histogram(values, bins=edges)[0])
        rows.append(counts)
    return _fractional_fad_from_counts(rows, duration, bins, sigma)


def _fractional_fad_from_counts(rows, duration, bins, sigma):
    """Independent estimator for paired, screened segments in time order."""
    radius = int(4 * sigma + 0.5)
    kernel = np.exp(-0.5 * (np.arange(-radius, radius + 1) / sigma) ** 2)
    kernel /= kernel.sum()
    spectra, differences = [], []
    for counts in rows:
        n1, n2 = np.sum(counts, axis=1)
        if min(n1, n2) < 2:
            continue
        x, y = np.fft.rfft(counts, axis=1)[:, 1:-1]
        diff = x * np.sqrt(2 / n1) - y * np.sqrt(2 / n2)
        padded = np.pad(diff.real**2, radius, mode="symmetric")
        smooth = np.convolve(padded, kernel, mode="valid")
        differences.append(diff * np.sqrt(2 / smooth))
        spectra.append(4 * duration / smooth * np.array([
            np.abs(x / n1) ** 2, np.abs(y / n2) ** 2,
            np.abs((x + y) / (n1 + n2)) ** 2,
            y * x.conj() / (n1 * n2),
        ]))
    one, two, total, cross = np.mean(spectra, axis=0)
    scatter = np.std(np.mean(differences, axis=0))
    return {
        "freq": np.arange(1, bins // 2) / duration,
        "pds1": one.real, "pds2": two.real, "ptot": total.real,
        "cs": np.abs(cross), "cs_real": cross.real,
        "n_segments": len(spectra),
        "fad_delta": scatter * np.sqrt(len(spectra)) / 2 - 1,
    }


def test_fad_at_mission_epoch_matches_common_relative_histograms(state_manager):
    a, b = detector_pair()
    state_manager.add_event_data("one", a)
    state_manager.add_event_data("two", b)
    origin = a.gti[0, 0]
    dt, bins = float(20 * a.dt), 24
    expected = _independent_fractional_fad(a, b, dt, bins, 3)
    direct = FAD(
        _relative(a, origin), _relative(b, origin), bins * dt,
        dt=dt, norm="frac", smoothing_length=3, strict=False,
    )
    response = DeadtimeService(state_manager).calculate_fad_correction(
        "one", "two", dt, bins * dt, smoothing_length=3, output_name="pair"
    )
    assert response["success"], response["message"]
    data = response["data"]
    for field in ("freq", "pds1", "pds2", "ptot", "cs", "cs_real"):
        if field == "cs_real":
            reference = direct["cs"].real
        elif field == "cs":
            reference = np.abs(direct["cs"])
        else:
            reference = direct[field]
        np.testing.assert_allclose(reference, expected[field], rtol=2e-12, atol=2e-15)
        np.testing.assert_allclose(data[field], reference, rtol=2e-12, atol=2e-15)
    assert data["n_segments"] == direct.meta["M"] == expected["n_segments"] == 34
    np.testing.assert_allclose(data["fad_delta"], expected["fad_delta"], atol=2e-14, rtol=0)
    assert not data["is_compliant"] and not direct.meta["is_compliant"]
    warning, = (w for w in data["warnings"] if "diagnostic failed" in w)
    assert "corrected Fourier differences" in warning
    assert "5.68% below" in warning and "5%" in warning
    assert "independent" in warning and "simultaneous" in warning
    record = state_manager.get_analysis_result("pair")
    assert record["provenance"]["parameters"]["fad_tolerance"] == 0.05
    # A distant mission epoch only needs localization when the native
    # clock cannot represent the actual step. Quad precision can keep
    # this original measured clock with no shifted bins.
    increment = (np.longdouble(origin) + np.longdouble(bins * dt)) - np.longdouble(origin)
    expected_origin = 0 if increment == bins * dt else origin
    assert np.longdouble(record["provenance"]["parameters"]["fft_origin_s"]) == expected_origin


def test_model_at_mission_epoch_uses_same_photons_as_relative_fft(state_manager):
    _, events = detector_pair()
    state_manager.add_event_data("two", events)
    origin = events.gti[0, 0]
    local = _relative(events, origin)
    dt, bins = float(20 * events.dt), 24
    duration = bins * dt
    counts = np.histogram(local.time, bins=np.arange(39 * bins + 1) * dt)[0].reshape(39, bins)
    assert counts.sum() == 537 and counts.sum(axis=1).min() >= 2
    raw = np.fft.rfft(counts, axis=1)[:, 1:-1]
    expected = 2 * np.sum(np.abs(raw) ** 2, axis=0) / counts.sum()
    direct = AveragedPowerspectrum.from_events(
        local, dt=dt, segment_size=duration, norm="leahy"
    )
    # A user-specified response for a numerical check, not a calibration.
    dead_time = float(4 * events.dt)
    model_input = copy(direct)
    # The direct upstream Zhang JIT accepts the binary64 model bin width;
    # it still evaluates the unchanged measured Fourier frequencies.
    model_input.dt = float(direct.dt)
    corrected = model_input.deadtime_correct(
        dead_time=dead_time, rate=float(counts.sum()) / (39 * duration), limit_k=12
    )
    response = DeadtimeService(state_manager).calculate_pds_correction(
        "two", dt, duration, dead_time, limit_k=12, output_name="model"
    )
    assert response["success"], response["message"]
    data = response["data"]
    assert data["n_segments"] == 39 and data["n_events"] == counts.sum()
    np.testing.assert_allclose(data["freq"], np.arange(1, 12) / duration, rtol=2e-15)
    np.testing.assert_allclose(direct.power, expected, rtol=2e-12)
    np.testing.assert_allclose(data["power_uncorrected"], expected, rtol=2e-12)
    np.testing.assert_allclose(data["power_corrected"], corrected.power, rtol=2e-12)
    np.testing.assert_allclose(
        2 * expected / data["power_model"], corrected.power, rtol=2e-12
    )
    record = state_manager.get_analysis_result("model")
    increment = (np.longdouble(origin) + np.longdouble(duration)) - np.longdouble(origin)
    expected_origin = 0 if increment == duration else origin
    assert np.longdouble(record["provenance"]["parameters"]["fft_origin_s"]) == expected_origin
