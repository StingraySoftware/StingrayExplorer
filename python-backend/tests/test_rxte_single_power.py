"""RXTE PCA M82 single Leahy powers and candidate overlays on matched GTIs."""

import numpy as np
import pytest
from packaging.version import Version
from scipy.optimize import brentq
from scipy.stats import ncx2, norm
import stingray
from stingray import Powerspectrum, stats

from models.event_selection import EventSelection
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import load_observation, reference_events
from tests.rxte_power_cases import allowed_power_requests, single_request


@pytest.mark.parametrize("filtered", [False, True])
def test_m82_single_trial_and_corrected_peaks(filtered):
    state = StateManager()
    load_observation(state)
    service = SpectrumService(state)
    name = "m82_band" if filtered else "m82_ps"
    request = single_request(state.get_event_identity("m82"), name)
    events = reference_events()
    times = events.time
    if filtered:
        request["selection"] = EventSelection(energy_range=[2, 10])
        times = times[(events.energy >= 2) & (events.energy < 10)]
        events = events.filter_energy_range([2, 10])
        np.testing.assert_array_equal(events.time, times)
    response = service.create_power_spectrum(**request)
    assert response["success"], response["message"]
    saved = response["data"]
    product = state.get_spectrum_data(name)
    assert saved["dt"] == 1 / 16 and saved["parameters"]["requested_dt"] == request["dt"]
    assert saved["metadata"]["units"] == dict(freq="Hz", power="")
    assert saved["n_freq"] == 791
    independent = np.diff(np.searchsorted(times - events.gti[0, 0], np.arange(1585) / 16))
    direct = Powerspectrum(events.to_lc(1 / 16), norm="leahy")
    # The stored native product must match direct Stingray exactly;
    # the renderer payload is the declared binary64 representation.
    np.testing.assert_array_equal(product.freq, direct.freq)
    np.testing.assert_array_equal(product.power, direct.power)
    np.testing.assert_array_equal(saved["freq"], np.asarray(direct.freq, dtype=float))
    np.testing.assert_array_equal(saved["power"], np.asarray(direct.power, dtype=float))
    np.testing.assert_array_equal(product.power_err, direct.power_err)
    freq = np.fft.rfftfreq(1584, 1 / 16)[1:-1]
    power = 2 * abs(np.fft.rfft(independent)[1:-1]) ** 2 / independent.sum()
    np.testing.assert_allclose(saved["freq"], freq, rtol=2e-15)
    np.testing.assert_allclose(saved["power"], power, rtol=2e-12, atol=1e-13)
    np.testing.assert_allclose(product.power_err, power, rtol=2e-12, atol=1e-13)
    assert independent.sum() == (826 if filtered else 3415)
    if not filtered:
        assert np.argmax(power) == 43
    for correct in (True, False):
        response = service.significant_powers(
            name, threshold=.01, trial_correction=correct, expected_result_id=saved["result_id"]
        )
        assert response["success"], response["message"]
        data = response["data"]
        assert not any("rounded to zero" in w for w in response.get("warnings", []))
        trials = len(power) if correct else 1
        assert data["n_trials"] == trials
        # A two-degree-of-freedom Leahy power has exponential survival.
        survival = np.exp(-power / 2)
        probabilities = -np.expm1(trials * np.log1p(-survival))
        level = -2 * np.log(-np.expm1(np.log1p(-.01) / trials))
        assert data["detection_level"] == pytest.approx(level, rel=2e-12)
        indices = np.flatnonzero(probabilities < .01)
        indices = indices[np.argsort(-power[indices])]
        p, index = direct.classical_significances(threshold=.01, trial_correction=correct)
        np.testing.assert_array_equal(np.sort(indices), np.sort(index))
        assert data["n_significant"] == len(indices)
        if not filtered:
            assert len(indices) == (0 if correct else 7)
        for row, i in zip(data["rows"], indices, strict=True):
            assert row["index"] == i and row["frequency"] == float(direct.freq[i])
            assert row["power"] == row["leahy_power"] == float(direct.power[i])
            assert row["p_value"] == float(p[index == i][0])
            # This statistical helper consumes the public binary64 Leahy
            # power; the independent FFT probability is also checked below.
            direct_log = stats.pds_logprobability(float(direct.power[i]), ntrial=trials)
            assert row["log_p_value"] == float(direct_log)
            assert row["sigma"] == float(stats.equivalent_gaussian_Nsigma_from_logp(direct_log))
            # Stingray raises (1 - survival) to the trial count. Half a unit
            # of roundoff there can grow by up to n in the final probability.
            prob = probabilities[i]
            rounding = trials * np.spacing(1.0) / 2
            assert row["p_value"] == pytest.approx(prob, rel=2e-12, abs=rounding)
            log_error = max(2e-12, rounding / prob)
            assert row["log_p_value"] == pytest.approx(np.log(prob), abs=log_error)
            sigma = norm.isf(prob)
            assert row["sigma"] == pytest.approx(sigma, abs=log_error * prob / norm.pdf(sigma))


def test_m82_single_custom_rms_and_limit():
    state = StateManager()
    load_observation(state)
    service = SpectrumService(state)
    request = single_request(state.get_event_identity("m82"), "m82_limits")
    assert service.create_power_spectrum(**request)["success"]
    events = reference_events()
    direct = Powerspectrum(events.to_lc(1 / 16), norm="leahy")
    times = events.time - events.gti[0, 0]
    counts = np.diff(np.searchsorted(times, np.arange(1585) / 16))
    photons = counts.sum()
    powers = 2 * abs(np.fft.rfft(counts)[1:-1]) ** 2 / photons
    # Match the native represented Fourier grid independently. A clock-
    # ABI may represent the centers at the requested band edge differently.
    native = direct.freq.dtype.type
    frequencies = np.arange(1, 792) * (native(1) / native(99))
    np.testing.assert_array_equal(frequencies, direct.freq)
    results = {}
    for action in ("band-rms", "modulation-upper-limit"):
        invalid, valid = allowed_power_requests(state, action)
        run = getattr(service, action.replace("-", "_"))
        assert not run(**invalid)["success"]
        reply = run(**valid)
        assert reply["success"], reply
        results[action] = reply["data"]

    rms = results["band-rms"]
    assert rms["band"] == [4, 6] and rms["white_noise_level"] == 1.95
    chosen = powers[(frequencies >= 4) & (frequencies <= 6)]
    assert chosen.size == rms["n_bins"] == 198
    amplitude = np.sqrt((chosen - 1.95).sum() / photons)
    # Stingray estimates the M=1 uncertainty from complete groups of four
    # powers, rescaled for the two omitted samples at the end.
    groups = chosen[:196].reshape(-1, 4).mean(axis=1)
    error = np.linalg.norm(groups) * (198 / 196) / (photons * amplitude)
    measured = [rms["rms"], rms["rms_err"]]
    np.testing.assert_allclose(measured, direct.compute_rms(4, 6, 1.95), rtol=2e-12)
    np.testing.assert_allclose(measured, [amplitude, error], rtol=2e-12)
    overlap = np.maximum(0, np.minimum(6, frequencies + 1 / 198) - np.maximum(4, frequencies - 1 / 198))
    np.testing.assert_allclose(
        [rms["integrated_power"], rms["integrated_power_err"]],
        [(powers - 1.95) @ overlap, np.linalg.norm(powers * overlap)], rtol=2e-12,
    )

    limit = results["modulation-upper-limit"]
    assert limit["band"] == [.25, 1] and limit["confidence"] == .95
    peak = np.argmax(np.where((frequencies >= .25) & (frequencies <= 1), powers, -np.inf))
    assert peak == 43 and limit["peak_frequency"] == float(frequencies[peak])
    signal = brentq(lambda p: ncx2.cdf(powers[peak], 2, p) - .05, 0, 100)
    amp = np.sqrt(2 * signal / photons / .773) / np.sinc(frequencies[peak] / (2 * frequencies[-1]))
    measured = [limit["signal_power_upper_limit"], limit["amplitude_upper_limit"],
                limit["pulsed_fraction_upper_limit"]]
    if Version(stingray.__version__) == Version("2.2.10"):
        # This release inverts the quantile by minimizing the absolute PPF
        # residual with bounded Nelder-Mead (default xatol=fatol=1e-4).
        # Check both tolerances on this measured peak, and require the exact
        # upstream value rather than treating the tolerance as a guarantee.
        observed = float(direct.power[peak])
        raw = float(stats.power_upper_limit(observed, 1, .95, summed_flag=True))
        assert measured[0] == raw
        assert abs(raw - signal) <= 1e-4
        assert abs(ncx2.ppf(1 - .95, 2, raw) - observed) <= 1e-4
        assert ncx2.cdf(powers[peak], 2, signal + 1e-4) <= ncx2.cdf(
            powers[peak], 2, raw
        ) <= ncx2.cdf(powers[peak], 2, signal - 1e-4)
        raw_amp = np.sqrt(2 * raw / photons / .773) / np.sinc(
            frequencies[peak] / (2 * frequencies[-1])
        )
        np.testing.assert_allclose(
            measured[1:], [raw_amp, 2 * raw_amp / (1 + raw_amp)], rtol=2e-12, atol=0,
        )
        low_amp = amp * np.sqrt((signal - 1e-4) / signal)
        high_amp = amp * np.sqrt((signal + 1e-4) / signal)
        assert low_amp <= measured[1] <= high_amp
        assert 2 * low_amp / (1 + low_amp) <= measured[2] <= 2 * high_amp / (1 + high_amp)
    else:
        # Older releases invert the quantile using a different iterative solver.
        np.testing.assert_allclose(measured, [signal, amp, 2 * amp / (1 + amp)], rtol=2e-8, atol=0)
    if Version(stingray.__version__) >= Version("2.3.0"):
        np.testing.assert_allclose(direct.modulation_upper_limit(fmin=.25, fmax=1, c=.95), amp, rtol=2e-12)


def test_m82_weak_bin_limit():
    """The actual 643rd Fourier power exposes the 2.2.10 solver failure."""
    state = StateManager()
    load_observation(state)
    service = SpectrumService(state)
    request = single_request(state.get_event_identity("m82"), "m82_weak")
    assert service.create_power_spectrum(**request)["success"]
    inputs, = allowed_power_requests(state, "modulation-upper-limit")
    response = service.modulation_upper_limit(**inputs)
    assert response["success"]
    result = response["data"]
    events = reference_events()
    times = events.time - events.gti[0, 0]
    counts = np.diff(np.searchsorted(times, np.arange(1585) / 16))
    photons = counts.sum()
    # Direct complex projection of this bin, independent of the FFT.
    phasors = np.exp(-2j * np.pi * ((643 * np.arange(len(counts))) % len(counts)) / len(counts))
    power = 2 * abs(counts @ phasors) ** 2 / photons
    direct = Powerspectrum(events.to_lc(1 / 16), norm="leahy")
    np.testing.assert_array_equal(
        np.asarray(direct.freq[(direct.freq >= 6.493) & (direct.freq <= 6.497)], dtype=float),
        [result["peak_frequency"]],
    )
    assert result["peak_frequency"] == float(direct.freq[642])
    np.testing.assert_allclose([result["peak_leahy_power"], direct.power[642]], power, rtol=2e-13)
    signal = brentq(lambda p: ncx2.cdf(power, 2, p) - .05, 0, 100)
    amplitude = np.sqrt(2 * signal / photons / .773) / np.sinc(643 / 791 / 2)
    assert amplitude == pytest.approx(.011076507276182477, rel=2e-10)
    if Version(stingray.__version__) == Version("2.2.10"):
        raw = stats.power_upper_limit(direct.power[642], 1, .95, summed_flag=True)
        assert abs(ncx2.ppf(.05, 2, raw) - power) > .001
        assert any("solver did not converge" in w for w in response["warnings"])
        assert result["signal_power_upper_limit"] is None
        assert result["amplitude_upper_limit"] is None
        assert result["pulsed_fraction_upper_limit"] is None
    else:
        # Pre-2.3 minimize differentiates an absolute-value objective with a
        # 1e-8 step. Check that release directly as well as bounding the
        # discrepancy from independent inversion to one absolute step.
        modern = Version(stingray.__version__) >= Version("2.3.0")
        if not modern:
            raw = stats.power_upper_limit(direct.power[642], 1, .95)
            assert result["signal_power_upper_limit"] == pytest.approx(raw, rel=2e-12)
        np.testing.assert_allclose(
            [result["signal_power_upper_limit"], result["amplitude_upper_limit"],
             result["pulsed_fraction_upper_limit"]],
            [signal, amplitude, 2 * amplitude / (1 + amplitude)],
            rtol=2e-10, atol=0 if modern else 1e-8,
        )
        if modern:
            measured = direct.modulation_upper_limit(fmin=6.493, fmax=6.497, c=.95)
            np.testing.assert_allclose(measured, amplitude, rtol=2e-10)
