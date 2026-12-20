"""Significance and limits: confidence limits, upper limits and significant powers.

Every expected number here comes from Stingray 2.3.2 or from an independent
scipy calculation, so the same tests hold on every supported release.
"""

from functools import lru_cache
import json

import numpy as np
import pytest
import stingray
from packaging.version import Version
from scipy import optimize
from scipy import stats as scipy_stats
from scipy.special import ndtri_exp
from stingray import AveragedPowerspectrum, Powerspectrum
from stingray import stats as stingray_stats

from services.scientific_compatibility import (
    amplitude_from_signal_power,
    central_power_confidence_limits,
    verified_power_upper_limit,
)
from services.spectrum_service import SpectrumService
from services.statistics_service import StatisticsService

from tests.mission_cyg import TOTALS, add_count_curve
from tests.mission_rxte import load_observation, observed_window
from tests.mission_session import grant, grant_session as grant_session
from tests.rxte_power_cases import add_difference_curve
from tests.test_spectrum_identity_routes import client_for, scientific_app

RELEASE = Version(stingray.__version__)


@lru_cache(maxsize=4)
def measured_fourier(m):
    """Sum Leahy powers from complete 64/m-second windows of the measured M82 GTI."""
    events = observed_window()
    dt = 1 / 64
    counts = np.diff(np.searchsorted(events.time, np.arange(4097) * dt))
    photons = int(counts.sum())
    assert photons == 2198
    bins = counts.reshape(m, -1)
    summed = 2 * np.sum(abs(np.fft.rfft(bins)[:, 1:-1]) ** 2, axis=0) / photons * m
    frequency = np.arange(1, bins.shape[-1] // 2) / (64 / m)
    curve = events.to_lc(dt)
    if m == 1:
        direct = Powerspectrum(curve, norm="leahy")
    else:
        direct = AveragedPowerspectrum(curve, segment_size=64 / m, norm="leahy", silent=True)
    assert direct.m == m
    np.testing.assert_array_equal(frequency, direct.freq)
    np.testing.assert_allclose(summed, direct.power * m, rtol=2e-12, atol=1e-13)
    return summed, frequency, photons


def _limit_input():
    powers, frequency, counts = measured_fourier(1)
    peak = np.argmax(powers)
    return float(powers[peak]), counts, float(frequency[peak] / frequency[-1])


def _confidence_interval(power, n, confidence, averaged):
    scale = n if averaged else 1
    quantiles = [(1 - confidence) / 2, (1 + confidence) / 2]
    return scipy_stats.ncx2.ppf(quantiles, 2 * n, power * scale) / scale


def _signal_power_limit(summed_power, n, c):
    """The Vaughan et al. (1994) upper limit on a summed signal power, solved directly."""
    if summed_power < scipy_stats.chi2(2 * n).ppf(1 - c):
        return 0.0
    upper = 2 * scipy_stats.ncx2(2 * n, summed_power).ppf(c)
    return optimize.brentq(
        lambda signal: scipy_stats.ncx2(2 * n, signal).ppf(1 - c) - summed_power,
        0.0,
        upper,
        xtol=1e-10,
    )


def _amplitude_limit(average_power, m, counts_per_segment, c, nyq_ratio):
    """Stingray 2.3's modulation upper limit, computed without Stingray."""
    signal = _signal_power_limit(average_power * m, m, c) / m
    amplitude = np.sqrt(2 * signal / counts_per_segment) / np.sqrt(0.773)
    angle = np.pi / 2 * nyq_ratio
    return amplitude / (np.sin(angle) / angle)


def _assert_limit(limit, warning, expected):
    """The verified limit, or on 2.2.10 (whose solver often misses) a refusal."""
    if limit is None:
        assert RELEASE == Version("2.2.10"), warning
        assert "did not converge" in warning
        return
    assert warning is None
    assert limit == pytest.approx(expected, rel=1e-3)


def _success(result):
    assert result["success"], result
    json.dumps(result, allow_nan=False)
    return result["data"]


# Release conventions ---------------------------------------------------------


@pytest.mark.parametrize("n, averaged", [(1, False), (8, False), (1, True), (8, True)])
def test_confidence_limits_are_central_intervals_on_every_release(n, averaged):
    # Use a measured power as a hypothetical expected signal for this
    # mathematical check. This does not classify the observed peak as a signal.
    power = measured_fourier(n)[0].max() / (n if averaged else 1)
    actual = central_power_confidence_limits(power, n=n, c=.68, averaged=averaged)
    np.testing.assert_allclose(actual, _confidence_interval(power, n, .68, averaged), rtol=1e-12)
    if RELEASE >= Version("2.3.0"):
        native = stingray_stats.power_confidence_limits(power, n=n, c=.68, summed_flag=not averaged)
        np.testing.assert_allclose(actual, native, rtol=1e-12)


@pytest.mark.parametrize("n, c", [(1, .99), (1, .95), (8, .95), (64, .9)])
def test_power_upper_limit_solves_the_vaughan_equation(n, c):
    power = measured_fourier(n)[0].max()
    limit, warning = verified_power_upper_limit(power, n=n, c=c, averaged=False)
    _assert_limit(limit, warning, _signal_power_limit(power, n, c))


def test_power_upper_limit_matches_stingray_for_the_measured_peak():
    power, _, _ = _limit_input()
    limit, warning = verified_power_upper_limit(power, n=1, c=.99, averaged=False)
    _assert_limit(limit, warning, _signal_power_limit(power, 1, .99))
    if RELEASE >= Version("2.3.0"):
        assert limit == pytest.approx(stingray_stats.power_upper_limit(power, 1, .99), rel=1e-12)


def test_averaged_upper_limit_is_the_summed_limit_per_spectrum():
    power = measured_fourier(8)[0].max()
    averaged, warning = verified_power_upper_limit(power / 8, n=8, c=.95, averaged=True)
    _assert_limit(averaged, warning, _signal_power_limit(power, 8, .95) / 8)


def test_power_upper_limit_below_the_noise_is_zero():
    power = measured_fourier(8)[0].min()
    assert power < scipy_stats.chi2.ppf(.05, 16)
    limit, warning = verified_power_upper_limit(power, n=8, c=.95, averaged=False)
    assert limit == 0.0
    assert "below" in warning


def test_power_upper_limit_refuses_an_unconverged_release_solver():
    # The measured 8.125 Hz bin with eight 8 s integrations exposes the
    # same bounded-solver issue as the theoretical example on 2.2.10.
    powers, frequencies, _ = measured_fourier(8)
    power = powers[frequencies == 8.125].item()
    assert power == pytest.approx(11.988512765015217, rel=2e-12)
    limit, warning = verified_power_upper_limit(power, n=8, c=.95, averaged=False)
    if RELEASE == Version("2.2.10"):
        assert limit is None
        assert "2.2.10" in warning
    _assert_limit(limit, warning, _signal_power_limit(power, 8, .95))


@pytest.mark.parametrize("fft_corr, apply_nyquist", [(False, False), (True, False), (True, True)])
def test_amplitude_from_signal_power_matches_stingray(fft_corr, apply_nyquist):
    power, counts, ratio = _limit_input()
    nyq_ratio = ratio if apply_nyquist else 0
    limit, _ = verified_power_upper_limit(power, n=1, c=.99, averaged=False)
    amplitude = amplitude_from_signal_power(limit, counts, fft_corr=fft_corr, nyq_ratio=nyq_ratio)
    expected = np.sqrt(2 * _signal_power_limit(power, 1, .99) / counts)
    if fft_corr:
        expected /= np.sqrt(.773)
    expected /= np.sinc(nyq_ratio / 2)
    assert amplitude == pytest.approx(expected, rel=1e-3)
    if RELEASE >= Version("2.3.0"):
        native = stingray_stats.amplitude_upper_limit(
            power, counts, 1, .99, fft_corr=fft_corr, nyq_ratio=nyq_ratio
        )
        assert amplitude == pytest.approx(native, rel=1e-9)
    assert stingray_stats.pf_from_a(amplitude) == pytest.approx(2 * amplitude / (1 + amplitude))


# Statistical Functions -------------------------------------------------------


@pytest.fixture()
def statistics(state_manager):
    return StatisticsService(state_manager)


def test_confidence_limits_service(statistics):
    power = measured_fourier(8)[0].max() / 8
    data = _success(statistics.power_confidence_limits(power=power, n=8, confidence=.68, averaged=True))
    np.testing.assert_allclose(
        [data["lower"], data["upper"]], _confidence_interval(power, 8, .68, True), rtol=1e-12
    )
    assert data["interval"] == "central"
    assert data["averaged"] is True
    assert data["provenance"]["parameters"]["confidence"] == 0.68
    assert (
        "stingray.stats.power_confidence_limits"
        in data["provenance"]["public_api_calls"]
    )


def test_upper_limits_service_without_counts(statistics):
    power, _, _ = _limit_input()
    data = _success(statistics.power_upper_limits(power=power, n=1, confidence=.99))
    assert data["power_upper_limit"] == pytest.approx(_signal_power_limit(power, 1, .99), rel=1e-3)
    assert data["amplitude_upper_limit"] is None
    assert data["pulsed_fraction_upper_limit"] is None


def test_upper_limits_service_with_counts(statistics):
    power, counts, ratio = _limit_input()
    data = _success(
        statistics.power_upper_limits(
            power=power, n=1, confidence=.99, counts=counts, fft_corr=True, nyq_ratio=ratio
        )
    )
    expected = amplitude_from_signal_power(
        data["power_upper_limit"], counts, fft_corr=True, nyq_ratio=ratio
    )
    assert data["amplitude_upper_limit"] == pytest.approx(expected)
    assert data["pulsed_fraction_upper_limit"] == pytest.approx(
        stingray_stats.pf_from_a(expected)
    )
    assert data["fft_corr"] is True
    assert data["nyq_ratio"] == ratio


def test_upper_limits_service_reports_a_limit_below_the_noise(statistics):
    powers, _, counts = measured_fourier(8)
    data = _success(statistics.power_upper_limits(power=powers.min(), n=8, confidence=.95, counts=counts))
    assert data["power_upper_limit"] == 0.0
    assert data["amplitude_upper_limit"] == 0.0
    assert any("below" in warning for warning in data["warnings"])


@pytest.mark.parametrize(
    "arguments, message",
    [
        ({"power": -1.0}, "power"),
        ({"power": 10.0, "confidence": 1.0}, "confidence"),
        ({"power": 10.0, "n": 0}, "n"),
        ({"power": 10.0, "counts": 0}, "counts"),
        ({"power": 10.0, "counts": 100, "nyq_ratio": 1.5}, "nyq_ratio"),
    ],
)
def test_upper_limits_service_validates(statistics, arguments, message):
    result = statistics.power_upper_limits(**arguments)
    assert not result["success"]
    assert message in result["message"]


@pytest.mark.parametrize("quantity", ["amplitude", "pulsed_fraction", "signal_power"])
def test_modulation_conversion_round_trips(statistics, quantity):
    power, counts, _ = _limit_input()
    # Use the measured peak as a numerical conversion input, without assuming
    # the peak is wholly generated by a sinusoidal signal.
    amplitude = np.sqrt(2 * power / counts)
    fraction = 2 * amplitude / (1 + amplitude)
    values = {"amplitude": amplitude, "pulsed_fraction": fraction, "signal_power": power}
    data = _success(statistics.modulation_conversion(quantity=quantity, value=values[quantity], counts=counts))
    assert data["amplitude"] == pytest.approx(amplitude, rel=1e-9)
    assert data["pulsed_fraction"] == pytest.approx(fraction)
    assert data["signal_power"] == pytest.approx(power)
    assert data["signal_power"] == pytest.approx(stingray_stats.ssig_from_a(amplitude, counts))


def test_modulation_conversion_without_counts_has_no_signal_power(statistics):
    power, counts, _ = _limit_input()
    amplitude = np.sqrt(2 * power / counts)
    data = _success(statistics.modulation_conversion(quantity="amplitude", value=amplitude))
    assert data["pulsed_fraction"] == pytest.approx(stingray_stats.pf_from_a(amplitude))
    assert data["signal_power"] is None


@pytest.mark.parametrize(
    "arguments, message",
    [
        ({"quantity": "amplitude", "value": 1.5}, "at most 1"),
        ({"quantity": "pulsed_fraction", "value": -0.1}, "at least 0"),
        ({"quantity": "signal_power", "value": 10.0}, "counts"),
        ({"quantity": "flux", "value": 0.1}, "quantity"),
    ],
)
def test_modulation_conversion_validates(statistics, arguments, message):
    result = statistics.modulation_conversion(**arguments)
    assert not result["success"]
    assert message in result["message"]


# Stored power spectra --------------------------------------------------------


def _measured_spectra(state_manager):
    state_manager.add_event_data("m82", observed_window())
    service = SpectrumService(state_manager)
    single = service.create_power_spectrum("m82", dt=1 / 64, output_name="m82_ps")
    averaged = service.create_averaged_power_spectrum(
        "m82", dt=1 / 64, segment_size=4.0, norm="frac", output_name="m82_aps"
    )
    assert single["success"] and averaged["success"], (single, averaged)
    return service


@pytest.fixture()
def measured(state_manager):
    return _measured_spectra(state_manager)


def test_significant_powers_find_the_measured_energy_selected_peaks(state_manager):
    from models.event_selection import EventSelection

    load_observation(state_manager)
    service = SpectrumService(state_manager)
    created = _success(service.create_power_spectrum(
        "m82", dt=1 / 16, output_name="m82_band",
        selection=EventSelection(energy_range=(2, 10)),
    ))
    data = _success(service.significant_powers(
        "m82_band", threshold=.01, trial_correction=True,
        expected_result_id=created["result_id"],
    ))
    spectrum = state_manager.get_spectrum_data("m82_band")
    p_values, indices = spectrum.classical_significances(
        threshold=.01, trial_correction=True
    )
    assert data["n_significant"] == len(indices) == 2
    best = data["rows"][0]
    assert best["index"] == int(indices[np.argmin(p_values)])
    # The public overlay scalar is binary64; the index still selects
    # the exact stored native Fourier frequency.
    assert best["frequency"] == float(spectrum.freq[best["index"]])
    assert data["n_trials"] == spectrum.power.size == 791
    assert data["p_value_scope"] == "post-trial"
    by_index = dict(zip(indices.astype(int), p_values))
    for row in data["rows"]:
        assert row["p_value"] == pytest.approx(by_index[row["index"]], rel=1e-9)
        assert row["sigma"] == pytest.approx(scipy_stats.norm.isf(row["p_value"]), abs=1e-8)
    assert data["detection_level"] == pytest.approx(
        stingray_stats.pds_detection_level(epsilon=.01, ntrial=spectrum.power.size)
    )


def test_significant_powers_on_measured_m82_control_find_no_corrected_peaks(measured):
    data = _success(
        measured.significant_powers("m82_ps", threshold=.01, trial_correction=True)
    )
    assert data["n_significant"] == 0
    assert data["rows"] == []


def test_significant_powers_without_trial_correction_are_single_trial(measured):
    corrected = _success(measured.significant_powers("m82_ps", threshold=0.5))
    single = _success(
        measured.significant_powers("m82_ps", threshold=0.5, trial_correction=False)
    )
    assert single["p_value_scope"] == "single-trial"
    assert single["n_trials"] == 1
    assert single["n_significant"] > corrected["n_significant"]


def test_significant_powers_convert_other_normalisations_to_leahy(
    measured, state_manager
):
    data = _success(measured.significant_powers("m82_aps", threshold=0.1))
    assert data["norm"] == "frac"
    assert data["converted_to_leahy"] is True
    spectrum = state_manager.get_spectrum_data("m82_aps")
    leahy = spectrum.to_norm("leahy")
    best = data["rows"][0]
    assert best["power"] == pytest.approx(spectrum.power[best["index"]])
    assert best["leahy_power"] == pytest.approx(leahy.power[best["index"]])
    assert data["m"] == 16
    # The detection level is also given in the spectrum's own normalisation.
    assert data["detection_level_in_norm"] == pytest.approx(
        data["detection_level"]
        * spectrum.power[best["index"]]
        / leahy.power[best["index"]]
    )


def test_significant_powers_list_is_capped_but_counted(measured):
    data = _success(
        measured.significant_powers(
            "m82_ps", threshold=1.0, trial_correction=False, max_rows=5
        )
    )
    assert len(data["rows"]) == 5
    assert data["n_significant"] > 5
    p_values = [row["p_value"] for row in data["rows"]]
    assert p_values == sorted(p_values)


def test_significant_powers_keep_log_probability_after_underflow(state_manager):
    curve = add_count_curve(state_manager)
    service = SpectrumService(state_manager)
    created = _success(service.create_power_spectrum(
        lightcurve_name="cyg", expected_lightcurve_id=state_manager.get_lightcurve_identity("cyg"),
        norm="frac", output_name="cyg_frac",
    ))
    response = service.significant_powers(
        "cyg_frac", threshold=.01, expected_result_id=created["result_id"],
    )
    result = _success(response)
    assert sum("rounded to zero" in w and "ln p" in w for w in response["warnings"]) == 1
    direct = Powerspectrum(curve, norm="frac")
    leahy = direct.to_norm("leahy")
    np.testing.assert_array_equal(created["freq"], np.arange(1, 8) / 2048)
    np.testing.assert_array_equal(created["power"], direct.power)
    powers = 2 * abs(np.fft.rfft(TOTALS)[1:-1])**2 / sum(TOTALS)
    np.testing.assert_allclose(leahy.power, powers, rtol=2e-13)
    # This tests the conditional noise formula on real source variability.
    # No white-noise interpretation or detection is inferred for Cyg X-2.
    assert result["n_significant"] == result["n_trials"] == 7
    level = -2 * np.log(-np.expm1(np.log1p(-.01) / 7))
    assert result["detection_level_in_norm"] == pytest.approx(level * 2048 / sum(TOTALS), rel=2e-12)
    logs = stingray_stats.pds_logprobability(leahy.power, ntrial=7)
    for row, i in zip(result["rows"], np.argsort(-powers), strict=True):
        assert row["index"] == i and row["power"] == direct.power[i]
        assert row["log_p_value"] == logs[i]
        assert row["sigma"] == stingray_stats.equivalent_gaussian_Nsigma_from_logp(logs[i])
        # These tails are below 1e-100. The next term in the trials correction
        # is negligible. Stingray uses asymptotic gamma and Gaussian tails.
        exact_log = np.log(7) - powers[i] / 2
        assert row["log_p_value"] == pytest.approx(exact_log, abs=4e-4)
        assert row["sigma"] == pytest.approx(-ndtri_exp(exact_log), abs=5e-4)
    assert sum(row["p_value"] == 0 for row in result["rows"]) == 3
    best = result["rows"][0]
    assert best["p_value"] == 0.0
    assert best["log_p_value"] < -745
    assert best["sigma"] > 38


def test_significant_powers_validate_the_spectrum(measured, state_manager):
    assert not measured.significant_powers("m82_ps", threshold=0.0)["success"]
    assert not measured.significant_powers("m82_ps", threshold=1.5)["success"]
    sub = measured.subtract_white_noise("m82_ps", output_name="m82_nsub")
    assert sub["success"], sub
    refused = measured.significant_powers("m82_nsub", threshold=0.01)
    assert not refused["success"]
    assert "subtracted" in refused["message"]


def test_significance_and_limits_need_poisson_counts(state_manager):
    add_difference_curve(state_manager)
    service = SpectrumService(state_manager)
    stored = _success(service.create_power_spectrum(lightcurve_name="lc", output_name="ps_lc"))
    for result in (
        service.significant_powers("ps_lc", expected_result_id=stored["result_id"]),
        service.modulation_upper_limit("ps_lc", expected_result_id=stored["result_id"]),
    ):
        assert not result["success"]
        assert "Poisson" in result["message"]


def test_modulation_upper_limit_of_a_single_spectrum(measured, state_manager):
    data = _success(
        measured.modulation_upper_limit("m82_ps", min_freq=1.0, max_freq=4.0)
    )
    spectrum = state_manager.get_spectrum_data("m82_ps")
    mask = (spectrum.freq >= 1.0) & (spectrum.freq <= 4.0)
    peak = np.argmax(np.where(mask, spectrum.power, -np.inf))
    assert data["peak_frequency"] == pytest.approx(spectrum.freq[peak])
    assert data["peak_leahy_power"] == pytest.approx(spectrum.power[peak])
    nyq_ratio = spectrum.freq[peak] / spectrum.freq.max()
    assert data["nyq_ratio"] == pytest.approx(nyq_ratio)
    expected = _amplitude_limit(
        spectrum.power[peak], 1, spectrum.nphots, 0.95, nyq_ratio
    )
    assert data["amplitude_upper_limit"] == pytest.approx(expected, rel=1e-3)
    assert data["pulsed_fraction_upper_limit"] == pytest.approx(
        stingray_stats.pf_from_a(data["amplitude_upper_limit"])
    )
    if RELEASE >= Version("2.3.0"):
        native = spectrum.modulation_upper_limit(fmin=1.0, fmax=4.0, c=0.95)
        assert data["amplitude_upper_limit"] == pytest.approx(native, rel=1e-9)


def test_modulation_upper_limit_of_an_averaged_spectrum(measured, state_manager):
    # Releases before 2.2.10 multiplied an averaged power by m but divided by
    # the per-segment counts, inflating the limit by sqrt(m).
    data = _success(
        measured.modulation_upper_limit(
            "m82_aps", min_freq=6.0, max_freq=9.0, confidence=0.9
        )
    )
    spectrum = state_manager.get_spectrum_data("m82_aps").to_norm("leahy")
    peak = int(np.argmin(np.abs(spectrum.freq - data["peak_frequency"])))
    expected = _amplitude_limit(
        spectrum.power[peak], 16, spectrum.nphots, 0.9, data["nyq_ratio"]
    )
    assert data["m"] == 16
    assert data["n_photons_per_segment"] == pytest.approx(spectrum.nphots)
    assert data["amplitude_upper_limit"] == pytest.approx(expected, rel=1e-3)
    assert data["amplitude_upper_limit"] > 0


@pytest.mark.parametrize("source_name", ["m82_ps", "m82_aps"])
@pytest.mark.parametrize(
    "factor, logarithmic", [(4, False), (16, False), (64, False), (0.1, True)]
)
def test_modulation_limits_refuse_frequency_averaging_of_measured_spectra(
    measured, state_manager, source_name, factor, logarithmic
):
    """The native Fourier-bin limit is not valid on a coarsened measurement."""
    original = state_manager.get_spectrum_data(source_name)
    original_power = original.power.copy()
    original_identity = json.dumps(original.result_identity, sort_keys=True)
    supported = _success(
        measured.modulation_upper_limit(source_name, min_freq=6, max_freq=9)
    )
    leahy = original.to_norm("leahy")
    peak = np.flatnonzero(leahy.freq == supported["peak_frequency"])[0]
    expected = _amplitude_limit(
        leahy.power[peak], original.m, original.nphots, .95, supported["nyq_ratio"]
    )
    assert supported["amplitude_upper_limit"] == pytest.approx(expected, rel=1e-3)
    rebinned = measured.rebin_spectrum(
        source_name, factor, log=logarithmic, output_name="frequency_averaged"
    )
    assert rebinned["success"], rebinned
    derived = state_manager.get_spectrum_data("frequency_averaged")
    derived_power = derived.power.copy()
    derived_identity = json.dumps(derived.result_identity, sort_keys=True)
    result = measured.modulation_upper_limit("frequency_averaged", min_freq=6, max_freq=9)
    assert not result["success"], result
    assert "frequency-rebinned" in result["message"]
    assert "original" in result["message"]
    np.testing.assert_array_equal(original.power, original_power)
    np.testing.assert_array_equal(derived.power, derived_power)
    assert json.dumps(original.result_identity, sort_keys=True) == original_identity
    assert json.dumps(derived.result_identity, sort_keys=True) == derived_identity


def test_modulation_limit_refusal_survives_renormalisation(measured):
    assert measured.rebin_spectrum("m82_ps", 4, output_name="coarse")["success"]
    assert measured.renormalize_spectrum("coarse", "frac", output_name="coarse_frac")[
        "success"
    ]
    refused = measured.modulation_upper_limit("coarse_frac", min_freq=6, max_freq=9)
    assert not refused["success"]
    assert "frequency-rebinned" in refused["message"]
    # Changing normalisation without changing frequency bins remains supported,
    # including an averaged spectrum with m > 1.
    assert measured.renormalize_spectrum("m82_aps", "leahy", output_name="aps_leahy")[
        "success"
    ]
    original = _success(
        measured.modulation_upper_limit("m82_aps", min_freq=6, max_freq=9)
    )
    converted = _success(
        measured.modulation_upper_limit("aps_leahy", min_freq=6, max_freq=9)
    )
    assert converted["amplitude_upper_limit"] == pytest.approx(
        original["amplitude_upper_limit"]
    )


def test_modulation_limit_refuses_legacy_linear_rebin_without_recorded_operation(
    measured, state_manager
):
    assert measured.rebin_spectrum("m82_ps", 4, output_name="legacy")["success"]
    spectrum = state_manager.get_spectrum_data("legacy")
    # Older records may lack derivation ancestry. Linear rebinning is still
    # identifiable from df versus the original Fourier spacing 1/(n*dt).
    spectrum.result_identity["provenance"] = {}
    spectrum.result_identity["operation"] = "unrecorded_spectrum"
    result = measured.modulation_upper_limit("legacy", min_freq=6, max_freq=9)
    assert not result["success"]
    assert "frequency-rebinned" in result["message"]


def test_modulation_limit_refuses_legacy_log_rebin_with_missing_k(
    measured, state_manager
):
    assert measured.rebin_spectrum("m82_ps", 0.1, log=True, output_name="legacy")[
        "success"
    ]
    spectrum = state_manager.get_spectrum_data("legacy")
    # Compatibility migration supplies k=1 when an old archive omitted it;
    # the saved provenance must still prevent treating these bins as original.
    spectrum.k = 1
    result = measured.modulation_upper_limit("legacy", min_freq=6, max_freq=9)
    assert not result["success"]
    assert "frequency-rebinned" in result["message"]


def _round_trip(tmp_path):
    from services.project_service import ProjectService
    from services.state_manager import StateManager
    state_manager = StateManager()
    measured = _measured_spectra(state_manager)
    assert measured.rebin_spectrum("m82_ps", 0.1, log=True, output_name="coarse")[
        "success"
    ]
    path = tmp_path / "frequency-bins.srproj"
    saved = ProjectService(state_manager).save(str(path), grant(path, "write"), {})
    assert saved["success"], saved
    restored = StateManager()
    opened = ProjectService(restored).reopen(str(path), grant(path, "read"))
    assert opened["success"], opened
    restored_service = SpectrumService(restored)
    for name in ("m82_ps", "m82_aps", "coarse"):
        before = state_manager.get_spectrum_data(name)
        after = restored.get_spectrum_data(name)
        np.testing.assert_array_equal(after.power, before.power)
        assert after.result_identity == before.result_identity
    assert restored_service.modulation_upper_limit(
        "m82_aps", min_freq=6, max_freq=9
    )["success"]
    refused = restored_service.modulation_upper_limit("coarse", min_freq=6, max_freq=9)
    assert not refused["success"]
    assert "frequency-rebinned" in refused["message"]


def test_modulation_limit_guard_survives_project_round_trip(tmp_path, grant_session):
    grant_session.submit(_round_trip, tmp_path).result()


def test_modulation_upper_limit_validates_the_band(measured):
    for arguments in (
        {"min_freq": 5.0, "max_freq": 4.0},
        {"min_freq": 40.0, "max_freq": 50.0},
    ):
        result = measured.modulation_upper_limit("m82_ps", **arguments)
        assert not result["success"]
    assert not measured.modulation_upper_limit("m82_ps", confidence=1.0)["success"]


def test_modulation_upper_limit_refuses_noise_subtracted_spectra(measured):
    assert measured.subtract_white_noise("m82_ps", output_name="m82_nsub")[
        "success"
    ]
    result = measured.modulation_upper_limit("m82_nsub")
    assert not result["success"]
    assert "subtracted" in result["message"]


# Routes -----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_significance_and_limit_routes_round_trip():
    app = scientific_app()
    load_observation(app.state.state_manager)
    async with client_for(app) as client:
        created = await client.post(
            "/api/spectrum/power-spectrum",
            json={"event_list_name": "m82", "dt": 1 / 16, "output_name": "ps"},
        )
        result_id = created.json()["data"]["result_id"]
        significant = await client.post(
            "/api/spectrum/significant-powers",
            json={
                "name": "ps",
                "threshold": 0.01,
                "trial_correction": False,
                "expected_result_id": result_id,
            },
        )
        body = significant.json()
        assert body["success"], body
        assert body["data"]["rows"][0]["frequency"] == pytest.approx(
            44 / 99, rel=1e-12
        )
        limit = await client.post(
            "/api/spectrum/modulation-upper-limit",
            json={
                "name": "ps",
                "min_freq": 1.0,
                "max_freq": 4.0,
                "confidence": 0.95,
                "expected_result_id": result_id,
            },
        )
        assert limit.json()["data"]["amplitude_upper_limit"] > 0
        power, counts, ratio = _limit_input()
        averaged = measured_fourier(8)[0].max() / 8
        confidence = await client.post(
            "/api/utilities/statistics/limits/confidence",
            json={"power": averaged, "n": 8, "confidence": .68, "averaged": True},
        )
        assert confidence.json()["data"]["upper"] == pytest.approx(_confidence_interval(averaged, 8, .68, True)[1])
        upper = await client.post(
            "/api/utilities/statistics/limits/upper",
            json={"power": power, "n": 1, "confidence": .99, "counts": counts, "nyq_ratio": ratio},
        )
        amplitude = np.sqrt(2 * _signal_power_limit(power, 1, .99) / counts) / np.sinc(ratio / 2)
        assert upper.json()["data"]["pulsed_fraction_upper_limit"] == pytest.approx(
            2 * amplitude / (1 + amplitude), rel=1e-3
        )
        converted = await client.post(
            "/api/utilities/statistics/limits/convert",
            json={"quantity": "amplitude", "value": np.sqrt(2 * power / counts), "counts": counts},
        )
        assert converted.json()["data"]["signal_power"] == pytest.approx(power)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path, body",
    [
        ("/api/spectrum/significant-powers", {"name": "ps", "threshold": 0.0}),
        (
            "/api/spectrum/significant-powers",
            {"name": "ps", "threshold": 0.01, "max_rows": 0},
        ),
        ("/api/spectrum/modulation-upper-limit", {"name": "ps", "confidence": 1.0}),
        ("/api/spectrum/modulation-upper-limit", {"name": "ps", "min_freq": -1.0}),
        ("/api/utilities/statistics/limits/confidence", {"power": -1.0}),
        ("/api/utilities/statistics/limits/upper", {"power": 1.0, "nyq_ratio": 2.0}),
        ("/api/utilities/statistics/limits/upper", {"power": 1.0, "counts": 0}),
        (
            "/api/utilities/statistics/limits/convert",
            {"quantity": "flux", "value": 0.1},
        ),
    ],
)
async def test_significance_and_limit_routes_validate_requests(path, body):
    async with client_for(scientific_app()) as client:
        response = await client.post(path, json=body)
    assert response.status_code == 422, response.text
