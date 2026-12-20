"""Independent statistical references for posterior-predictive PSD assessment.

Reference distributions below follow directly from Gamma powers, multinomial
simplex geometry and binomial counting. They do not use Stingray calibration
code or assert uniformity of posterior-predictive tail probabilities.
"""

import json
from copy import deepcopy
from hashlib import sha256
from decimal import Decimal, localcontext
from math import comb, floor
from functools import lru_cache
import warnings

import numpy as np
import pytest
from scipy.optimize import brentq
from scipy.stats import beta, chi2, gamma
from stingray import AveragedPowerspectrum

from models.event_selection import EventSelection
from services.modeling_service import eligible_psd
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.check_rxte_red_noise import CATALOG
from tests.mission_rxte import load_observation, reference_events

from services.psd_assessment_math import (
    assess_psd,
    highest_outlier,
    likelihood_ratio_statistic,
    summarize_tail,
    validate_assessment_budget,
    validate_assessment_inputs,
    validate_refit_stationarity,
)
from services.psd_fit_math import FitCancelled
from services.fit_products import build_psd_fit_record
from services.posterior_products import build_psd_posterior_record
from services.psd_fit_math import fit_psd
from services.psd_posterior_math import sample_psd_posterior


@lru_cache(maxsize=3)
def _leahy(averages):
    """Measured Fourier bins, checked against an independent timestamp histogram."""
    events = reference_events()
    origin = events.gti[0, 0]
    dt = 1 / 16384 if averages in (1, 8) else 1 / 256
    segment = 96 / averages if averages in (1, 8) else 1 / 16
    bins = round(segment / dt)
    # The short-segment reference must exclude empty FFTs, just as
    # Stingray does. Stop exactly after the 1024th populated segment.
    stops = origin + segment * np.arange(int(96 / segment) + 1)
    sizes = np.diff(np.searchsorted(events.time, stops))
    end = int(np.flatnonzero(sizes)[averages - 1] + 1) * bins
    counts = np.bincount(
        np.floor(
            (
                events.time[(events.time >= origin) & (events.time < origin + end * dt)]
                - origin
            )
            / dt
        ).astype(int),
        minlength=end,
    )
    curve = events.to_lc(dt=dt)[:end]
    np.testing.assert_array_equal(curve.counts, counts)
    direct = AveragedPowerspectrum.from_lightcurve(
        curve, segment_size=segment, norm="leahy", silent=True
    )
    assert direct.m == averages
    # Empty segments contribute neither photons nor squared amplitudes.
    fft = np.fft.rfft(counts.reshape(-1, bins))
    reference = 2 * np.sum(abs(fft) ** 2, axis=0)[1:-1] / counts.sum()
    # The direct FFT can retain the native clock's extended precision. Verify
    # the complete original grid in that precision before constructing the
    # float64 evaluation coordinates used by the statistical kernels below.
    frequency = np.asarray(direct.freq)
    native = frequency.dtype.type
    assert direct.n == bins and direct.dt == dt
    fundamental = native(1) / (native(bins) * native(dt))
    expected_native = np.arange(1, bins // 2, dtype=frequency.dtype) * fundamental
    np.testing.assert_array_equal(frequency, expected_native)
    assert direct.df == fundamental
    evaluated_frequency = frequency.astype(np.float64)
    numpy_frequency = np.fft.rfftfreq(bins, dt)[1:-1]
    if np.finfo(frequency.dtype).nmant <= np.finfo(np.float64).nmant:
        np.testing.assert_array_equal(evaluated_frequency, numpy_frequency)
    else:
        # For these exact binary bin widths and segment durations (96, 12,
        # or 1/16 s), NumPy's float64 reciprocal followed by multiplication
        # can differ by one adjacent float64 value from the rounded native
        # Fourier center. The native-grid equality above remains exact.
        assert np.all(evaluated_frequency >= np.nextafter(numpy_frequency, -np.inf))
        assert np.all(evaluated_frequency <= np.nextafter(numpy_frequency, np.inf))
    np.testing.assert_allclose(direct.power, reference, rtol=0, atol=1e-12)
    np.testing.assert_allclose(
        direct.power_err, reference / np.sqrt(averages), rtol=0, atol=1e-12
    )
    return evaluated_frequency, np.asarray(direct.power, dtype=np.float64)


def _maximum_cdf(value, averages, bins):
    """Known-mean maximum of 2*m*P/S, including all frequency trials."""
    return float(np.exp(bins * chi2.logcdf(value, df=2 * averages)))


def _simplex_maximum_cdf(value, bins):
    """m=1 powers divided by their fitted constant Gamma MLE."""
    if value <= 2:
        return 0.0
    if value >= 2 * bins:
        return 1.0
    coordinate = value / (2 * bins)
    return float(
        sum(
            (-1) ** index
            * comb(bins, index)
            * max(0.0, 1 - index * coordinate) ** (bins - 1)
            for index in range(min(bins, floor(1 / coordinate)) + 1)
        )
    )


def _counting_interval(exceedances, total, failures=0, confidence=0.95):
    """Conservative CP envelope with failed refits treated as unknown tails."""
    alpha = 1 - confidence
    lower = (
        0.0
        if exceedances == 0
        else beta.ppf(alpha / 2, exceedances, total - exceedances + 1)
    )
    possible = exceedances + failures
    upper = (
        1.0
        if possible == total
        else beta.ppf(1 - alpha / 2, possible + 1, total - possible)
    )
    return np.array([lower, upper])


@pytest.mark.parametrize("averages", [1, 8])
def test_outlier_statistic_has_the_declared_averaging_scale_and_first_tie(averages):
    frequency, power = (x[:3].copy() for x in _leahy(averages))
    # Evaluate a relative model with equal largest residuals in two bins.
    mean = power / 4
    mean[0] *= 2
    before = (power.copy(), mean.copy())
    record = highest_outlier(power, mean, averages, frequency)
    assert record == {"value": 8.0 * averages, "index": 1, "frequency": frequency[1]}
    np.testing.assert_array_equal(power, before[0])
    np.testing.assert_array_equal(mean, before[1])
    assert highest_outlier(power * 1e6, mean * 1e6, averages, frequency) == record


@pytest.mark.parametrize("averages", [1, 8])
@pytest.mark.parametrize("bins", [1, 7, 31])
def test_known_continuum_maximum_matches_independent_gamma_trial_distribution(
    averages, bins
):
    # Nonoverlapping frequency groups in the observed Leahy spectrum.
    # This is an empirical reference check for this exposure, not evidence
    # that an arbitrary astrophysical spectrum has independent white noise.
    freq, power = _leahy(averages)
    means = np.full(bins, 2.0)
    statistics = np.array(
        [
            highest_outlier(row, means, averages, frequencies)["value"]
            for row, frequencies in zip(
                power[: 2048 * bins].reshape(-1, bins),
                freq[: 2048 * bins].reshape(-1, bins),
            )
        ]
    )
    for probability in (0.1, 0.5, 0.9):
        threshold = chi2.ppf(probability ** (1 / bins), df=2 * averages)
        expected = _maximum_cdf(threshold, averages, bins)
        empirical = np.mean(statistics <= threshold)
        # Fixed in advance: a six-binomial-SD envelope plus two count units.
        tolerance = 6 * np.sqrt(expected * (1 - expected) / len(statistics))
        tolerance += 2 / len(statistics)
        assert abs(empirical - expected) < tolerance


def test_fitted_noise_maximum_has_a_simplex_law_rather_than_a_known_mean_law():
    bins, trials = 6, 4096
    frequencies, powers = (x[: trials * bins].reshape(trials, bins) for x in _leahy(1))
    statistics = np.array(
        [
            highest_outlier(row, np.full(bins, row.mean()), 1, frequency)["value"]
            for row, frequency in zip(powers, frequencies)
        ]
    )
    for probability in (0.1, 0.5, 0.9):
        threshold = brentq(
            lambda value: _simplex_maximum_cdf(value, bins) - probability,
            2.0,
            2.0 * bins,
            xtol=1e-12,
        )
        empirical = np.mean(statistics <= threshold)
        tolerance = 6 * np.sqrt(probability * (1 - probability) / trials) + 2 / trials
        assert abs(empirical - probability) < tolerance
    # The distinction matters when a continuum is estimated from these powers.
    assert np.max(statistics) < 2 * bins
    assert abs(_maximum_cdf(4.0, 1, bins) - _simplex_maximum_cdf(4.0, bins)) > 0.1


@pytest.mark.parametrize("argument", [0, 1, 3])
def test_outlier_refuses_complex_values_instead_of_silently_casting(argument):
    frequency, power = (x[:2].copy() for x in _leahy(8))
    arguments = [power, np.full(len(power), power.mean()), 8, frequency]
    arguments[argument] = arguments[argument].astype(complex) + 0.1j
    with pytest.raises(ValueError):
        highest_outlier(*arguments)


@pytest.mark.parametrize(
    "damage",
    [
        "mismatch",
        "zero_model",
        "zero",
        "negative",
        "nan",
        "infinite_model",
        "zero_m",
        "negative_m",
        "boolean_m",
        "nan_m",
        "frequency",
        "empty",
    ],
)
def test_outlier_refuses_undefined_or_misaligned_statistical_inputs(damage):
    frequency, power = (x[:2].copy() for x in _leahy(1))
    model = np.full(len(power), power.mean())
    m = {"zero_m": 0, "negative_m": -1, "boolean_m": True, "nan_m": np.nan}.get(
        damage, 1
    )
    if damage == "mismatch":
        model = model[:-1]
    elif damage == "zero_model":
        model[0] = 0
    elif damage == "zero":
        power[0] = 0
    elif damage == "negative":
        power[0] *= -1
    elif damage == "nan":
        power[0] = np.nan
    elif damage == "infinite_model":
        model[0] = np.inf
    elif damage == "frequency":
        frequency[0] = np.inf
    elif damage == "empty":
        power, model, frequency = power[:0], model[:0], frequency[:0]
    with pytest.raises(ValueError):
        highest_outlier(power, model, m, frequency)


@pytest.mark.parametrize("averages", [1, 8, 1024])
def test_likelihood_improvement_matches_the_complete_independent_gamma_density(
    averages,
):
    frequency, powers = (x[:5] for x in _leahy(averages))
    null = np.full_like(powers, 2.0)
    alternative = null + 1 / (1 + ((frequency - frequency[2]) / frequency[0]) ** 2)
    expected = 2 * (
        gamma.logpdf(powers, a=averages, scale=alternative / averages).sum()
        - gamma.logpdf(powers, a=averages, scale=null / averages).sum()
    )
    assert likelihood_ratio_statistic(
        powers, null, alternative, averages
    ) == pytest.approx(expected, rel=2e-12, abs=2e-12)
    assert likelihood_ratio_statistic(
        powers, alternative, null, averages
    ) == pytest.approx(-expected, rel=2e-12, abs=2e-12)


@pytest.mark.parametrize("exponent", [27, 28, 30])
def test_small_likelihood_improvement_survives_cancellation_of_huge_log_densities(
    exponent,
):
    baseline, epsilon = 2.0**40, 2.0**-exponent
    powers = _leahy(1)[1][:2]
    # Compare two very low model hypotheses with opposing score terms.
    offset = np.array([epsilon, -epsilon])
    null = powers / (baseline * (1 + 2 * offset))
    alternative = null * (1 + offset)
    with localcontext() as context:
        context.prec = 100
        expected = Decimal(0)
        for observed, simple, complex_ in zip(powers, null, alternative):
            observed, simple, complex_ = (
                Decimal.from_float(float(value))
                for value in (observed, simple, complex_)
            )
            expected += 2 * (
                (simple / complex_).ln() + observed * (1 / simple - 1 / complex_)
            )
    # At this separation a single rounding step can reverse the preferred
    # model. Orient the pair by the exact likelihood of the submitted floats.
    if expected < 0:
        null, alternative, expected = alternative, null, -expected
    assert 0 < expected < Decimal("0.001")
    assert likelihood_ratio_statistic(powers, null, alternative, 1) == pytest.approx(
        float(expected), rel=5e-10, abs=1e-15
    )


@pytest.mark.parametrize("ratio", [1e-16, 1e-15, 1e15])
@pytest.mark.parametrize("scale", [1e-100, 1.0, 1e100])
@pytest.mark.parametrize("averages", [1, 8])
def test_likelihood_improvement_handles_extreme_mean_ratios_without_delta_cancellation(
    ratio, scale, averages
):
    powers = _leahy(averages)[1][:3] * (ratio * scale)
    alternative = np.full_like(powers, powers.mean())
    null = alternative / ratio
    with localcontext() as context:
        context.prec = 100
        expected = Decimal(0)
        for observed, simple, complex_ in zip(powers, null, alternative):
            observed, simple, complex_ = (
                Decimal.from_float(float(value))
                for value in (observed, simple, complex_)
            )
            expected += (
                2
                * averages
                * ((simple / complex_).ln() + observed * (1 / simple - 1 / complex_))
            )
    value = likelihood_ratio_statistic(powers, null, alternative, averages)
    reverse = likelihood_ratio_statistic(powers, alternative, null, averages)
    assert value == pytest.approx(float(expected), rel=2e-13, abs=2e-12)
    assert reverse == pytest.approx(-float(expected), rel=2e-13, abs=2e-12)


def _threshold(statistics, exceedances):
    """Select a boundary by rank among measured values, including the endpoints."""
    ordered = np.sort(statistics)
    if not exceedances:
        return np.nextafter(ordered[-1], np.inf) if len(ordered) else 0.0
    return ordered[-exceedances]


@pytest.fixture(scope="module")
def calibrated_trials():
    from tests.test_assessment_persistence_export import _parent_template

    parents = _parent_template(search=True)
    result = assess_psd(
        parents["null_fit"],
        parents["alternative_fit"],
        parents["null_posterior"],
        simulations=512,
        seed=1729,
        max_iterations=20,
        starts=2,
    )
    trials = result["trials"]
    # Preserve the trial outcomes. Subsets below exercise counting identities
    # only and must never be reported as recalibrated probabilities.
    assert (~trials["success"]).sum() >= 32
    return trials


@pytest.mark.parametrize(
    "total,exceedances",
    [(1, 0), (1, 1), (32, 0), (32, 1), (32, 16), (32, 32), (2048, 0)],
)
def test_tail_intervals_match_independent_exact_binomial_reference(total, exceedances):
    statistics = _leahy(1)[1][:total]
    result = summarize_tail(
        _threshold(statistics, exceedances), statistics, np.isfinite(statistics)
    )
    assert result["exceedances"] == exceedances
    assert result["successful_trials"] == result["total_trials"] == total
    assert result["failed_trials"] == 0
    assert result["estimate"] == exceedances / total
    assert result["status"] == "complete"
    assert result["resolution"] == 1 / total
    assert result["confidence"] == 0.95
    np.testing.assert_allclose(
        result["interval"],
        _counting_interval(exceedances, total),
        rtol=2e-14,
        atol=1e-15,
    )
    if exceedances == 0:
        assert 0 < result["interval"][1] < 1
        expected_upper = -np.expm1(np.log(0.025) / total)
        assert result["interval"][1] == pytest.approx(expected_upper, rel=3e-14)


@pytest.mark.parametrize(
    "failures,exceedances", [(1, 0), (1, 15), (7, 3), (31, 1), (32, 0)]
)
def test_failed_refits_are_unknown_outcomes_in_the_full_trial_denominator(
    failures, exceedances, calibrated_trials
):
    total = 32
    success = calibrated_trials["success"]
    indices = np.sort(
        np.r_[
            np.flatnonzero(~success)[:failures],
            np.flatnonzero(success)[: total - failures],
        ]
    )
    valid = success[indices]
    statistics = calibrated_trials["highest_outlier"][indices]
    observed = _threshold(statistics[valid], exceedances)
    result = summarize_tail(observed, statistics, valid)
    assert result["total_trials"] == total
    assert result["failed_trials"] == failures
    assert result["successful_trials"] == total - failures
    assert result["exceedances"] == exceedances
    assert result["estimate"] is None
    assert result["status"] == "incomplete"
    np.testing.assert_allclose(
        result["interval"], _counting_interval(exceedances, total, failures), rtol=2e-14
    )
    if failures == total:
        assert result["interval"] == [0.0, 1.0]


def test_zero_likelihood_improvement_ties_are_all_exceedances(calibrated_trials):
    lrt = calibrated_trials["lrt"]
    valid = calibrated_trials["success"]
    ties = np.flatnonzero(valid & (lrt == 0))[:32]
    result = summarize_tail(0.0, lrt[ties], valid[ties])
    assert result["estimate"] == 1.0
    assert result["exceedances"] == result["total_trials"] == 32
    assert result["interval"][1] == 1.0


@pytest.mark.parametrize("confidence", [0.5, 0.9, 0.99])
def test_tail_confidence_is_used_without_assuming_posterior_tail_uniformity(confidence):
    statistics = _leahy(8)[1][:32]
    result = summarize_tail(
        _threshold(statistics, 5), statistics, np.isfinite(statistics), confidence
    )
    np.testing.assert_allclose(
        result["interval"], _counting_interval(5, 32, confidence=confidence), rtol=2e-14
    )


@pytest.mark.parametrize(
    "damage",
    [
        "nan_observed",
        "negative_observed",
        "infinite_stat",
        "nan_failed",
        "negative_failed",
        "integer_mask",
        "length",
        "matrix",
        "empty",
        "zero_confidence",
        "one_confidence",
        "boolean_confidence",
    ],
)
def test_tail_refuses_malformed_or_nonfinite_counts_and_confidence(
    damage, calibrated_trials
):
    ok = calibrated_trials["success"]
    indices = [np.flatnonzero(ok)[0], np.flatnonzero(~ok)[0]]
    statistics = calibrated_trials["highest_outlier"][indices]
    success = ok[indices]
    observed = statistics[0]
    confidence = {
        "zero_confidence": 0.0,
        "one_confidence": 1.0,
        "boolean_confidence": True,
    }.get(damage, 0.95)
    if damage == "nan_observed":
        observed = np.nan
    elif damage == "negative_observed":
        observed *= -1
    elif damage == "infinite_stat":
        statistics[0] = np.inf
    elif damage == "nan_failed":
        statistics[1] = np.nan
    elif damage == "negative_failed":
        statistics[1] = -observed
    elif damage == "integer_mask":
        success = success.astype(int)
    elif damage == "length":
        statistics = statistics[:1]
    elif damage == "matrix":
        statistics, success = statistics[None, :], success[None, :]
    elif damage == "empty":
        statistics, success = statistics[:0], success[:0]
    with pytest.raises(ValueError):
        summarize_tail(observed, statistics, success, confidence)


def _parameter(value, lower, upper, fixed=False):
    return {"value": value, "lower": lower, "upper": upper, "fixed": fixed}


def _fit_record(name, model, parameters, frequency, powers, averages, parent):
    result = fit_psd(
        frequency, powers, averages, model, parameters, starts=1, max_iterations=500
    )
    assert result["convergence"]["success"], result["convergence"]
    return build_psd_fit_record(
        name=name,
        backend_session_id=parent["backend_session_id"],
        parent_name="original-spectrum",
        parent_identity=parent,
        request_dict={
            "model": model,
            "parameters": parameters,
            "starts": 1,
            "max_iterations": 500,
            "min_freq": float(frequency[0]),
            "max_freq": float(frequency[-1]),
        },
        math_result=result,
        freq=frequency,
        power=powers,
        m=averages,
        frequency_indices=np.rint(frequency / np.diff(frequency)[0]).astype(int) - 1,
        norm="leahy",
    )


def _alternative_record(
    null, *, free_search=False, centroid=5.0, width=1.0, low_frequency=False
):
    parameters = {
        row["name"]: {key: row[key] for key in ("value", "lower", "upper", "fixed")}
        for row in null["parameters"]
    }
    if low_frequency:
        df = float(null["freq"][0])
        parameters.update(
            lorentzian_amplitude=_parameter(0.0, 0.0, 2000.0),
            lorentzian_frequency=_parameter(df, df, df, True),
            lorentzian_fwhm=_parameter(2 * df, 2 * df, 2 * df, True),
        )
    else:
        parameters.update(
            lorentzian_amplitude=_parameter(0.0, 0.0, 30.0),
            lorentzian_frequency=_parameter(centroid, 2.0, 8.0, not free_search),
            lorentzian_fwhm=_parameter(width, 0.5, 2.0, not free_search),
        )
    return _fit_record(
        "alternative-fit",
        "power_law_lorentzian_constant",
        parameters,
        null["freq"],
        null["power"],
        null["m"],
        null["input_snapshot"]["parent_identity"],
    )


def _real_parent_inputs(
    parent,
    frequency,
    powers,
    averages,
    *,
    parameters=None,
    priors=None,
    low_frequency=False,
    sample_steps=4000,
):
    upper = 200.0 if low_frequency else 20.0
    parameters = parameters or {
        "noise": _parameter(2.0, 0.1, upper),
        "continuum_amplitude": _parameter(0.0, 0.0, 0.0, True),
        "continuum_index": _parameter(1.0, 1.0, 1.0, True),
    }
    null = _fit_record(
        "null-fit",
        "power_law_constant",
        parameters,
        frequency,
        powers,
        averages,
        parent,
    )
    alternative = _alternative_record(null, low_frequency=low_frequency)
    priors = priors or {"noise": {"kind": "log_uniform", "lower": 0.1, "upper": upper}}
    controls = {
        "walkers": 8,
        "warmup_steps": 400,
        "sample_steps": sample_steps,
        "seed": 92415,
        "predictive_draws": 32,
    }
    posterior_math = sample_psd_posterior(
        frequency,
        powers,
        averages,
        "power_law_constant",
        null["parameters"],
        priors,
        **controls,
    )
    assert posterior_math["diagnostics"]["status"] == "adequate"
    posterior = build_psd_posterior_record(
        name="continuum-posterior",
        backend_session_id=parent["backend_session_id"],
        parent_fit=null,
        request_dict={
            "fit_name": null["name"],
            "expected_fit_id": null["result_id"],
            "output_name": "continuum-posterior",
            "priors": priors,
            **controls,
        },
        math_result=posterior_math,
    )
    return null, alternative, posterior


def _m82_band():
    """First 32 s of the common RXTE M82 window, 1 to 9 Hz inclusive."""
    state = StateManager()
    load_observation(state)
    events = reference_events()
    origin = events.gti[0, 0]
    selection = EventSelection(time_intervals=[(origin, origin + 32)])
    created = SpectrumService(state).create_averaged_power_spectrum(
        "m82",
        dt=1 / 32,
        segment_size=4,
        selection=selection,
        norm="leahy",
        output_name="original-spectrum",
    )
    assert created["success"], created
    ps = state.get_spectrum_data("original-spectrum")
    parent, frequency, powers, averages = eligible_psd(ps)
    counts = np.diff(np.searchsorted(events.time, origin + np.arange(1025) / 32))
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        curve = events.to_lc(dt=1 / 32)[:1024]
        direct = AveragedPowerspectrum.from_lightcurve(
            curve, segment_size=4, norm="leahy", silent=True
        )
    np.testing.assert_array_equal(curve.counts, counts)
    expected_warnings = list(dict.fromkeys(str(item.message) for item in caught))
    assert created["warnings"] == parent["warnings"] == expected_warnings
    reference = (
        2
        * np.sum(abs(np.fft.rfft(counts.reshape(8, 128))) ** 2, axis=0)[1:-1]
        / counts.sum()
    )
    assert averages == direct.m == 8
    for result in (direct, ps):
        np.testing.assert_array_equal(result.freq, np.fft.rfftfreq(128, 1 / 32)[1:-1])
        np.testing.assert_allclose(result.power, reference, rtol=2e-13)
        np.testing.assert_allclose(result.power_err, reference / np.sqrt(8), rtol=2e-13)
    band = (frequency >= 1) & (frequency <= 9)
    assert band.sum() == 33
    return parent, frequency[band], powers[band], averages


@pytest.fixture(scope="module")
def real_inputs():
    return _real_parent_inputs(*_m82_band())


def _cyg_band():
    """Verified total-count spectrum from tests.check_rxte_red_noise."""
    data = CATALOG.read_text(encoding="utf-8")
    assert (
        sha256(data.encode()).hexdigest()
        == "e7c5d436911c255ebf810741439599ad4442f7528db1e6c5ae6af87c1e7d1200"
    )
    record = json.loads(data)
    assert record["m"] == 80 and record["norm"] == "leahy"
    freq = np.asarray(record["freq_hz"])
    powers = np.asarray(record["power"])
    np.testing.assert_array_equal(freq, np.fft.rfftfreq(128)[1:-1])
    np.testing.assert_allclose(record["power_err"], powers / np.sqrt(80), rtol=2e-13)
    return record["identity"], freq[:33], powers[:33], record["m"]


def test_calibrated_assessment_preserves_recorded_v1_continuum_starts():
    from services.psd_assessment_math import _evaluate_dataset

    _, frequency, power, averages = _cyg_band()
    null = {
        "noise": _parameter(1.2, 1.2, 1.2, True),
        "continuum_amplitude": _parameter(0.9, 0.001, 100.0),
        "continuum_index": _parameter(1.1, 0.2, 3.0),
    }
    df = frequency[0]
    alternative = {
        **null,
        "lorentzian_amplitude": _parameter(0, 0, 2000),
        "lorentzian_frequency": _parameter(df, df, df, True),
        "lorentzian_fwhm": _parameter(2 * df, 2 * df, 2 * df, True),
    }
    result, failure, diagnostics = _evaluate_dataset(
        frequency, power, averages, null, alternative, 500, 3, lambda: False
    )
    assert failure is None, failure
    assert result["lrt"] >= 0
    # The archived v1 refit protocol specifies the previous deterministic
    # starting scheme. Preserve its exact third-start index in each refit.
    for role in ("null", "alternative"):
        attempts = diagnostics[role]["attempts"]
        assert len(attempts) == 3
        initial = attempts[0]["initial_values"]["continuum_index"]
        expected = np.clip(initial - 0.3, 0.2, 3.0)
        assert attempts[2]["initial_values"]["continuum_index"] == expected


@pytest.fixture(scope="module")
def excess_inputs():
    return _real_parent_inputs(*_cyg_band(), low_frequency=True)


@pytest.fixture(scope="module")
def red_continuum_inputs():
    parameters = {
        "noise": _parameter(1.2, 1.2, 1.2, True),
        "continuum_amplitude": _parameter(0.9, 0.001, 100.0),
        "continuum_index": _parameter(1.1, 0.2, 3.0),
    }
    priors = {
        "continuum_amplitude": {"kind": "log_uniform", "lower": 0.001, "upper": 100.0},
        "continuum_index": {"kind": "uniform", "lower": 0.2, "upper": 3.0},
    }
    # The measured two-parameter Cyg continuum requires a longer chain on
    # native x87: 4000 retained steps failed the half-chain autocorrelation
    # stability diagnostic for amplitude, while 8000 passed both parameters.
    return _real_parent_inputs(
        *_cyg_band(),
        parameters=parameters,
        priors=priors,
        low_frequency=True,
        sample_steps=8000,
    )


def _same_nested(actual, expected):
    if isinstance(expected, np.ndarray):
        assert isinstance(actual, np.ndarray)
        assert actual.dtype == expected.dtype
        np.testing.assert_array_equal(actual, expected)
    elif isinstance(expected, dict):
        assert actual.keys() == expected.keys()
        for key in expected:
            _same_nested(actual[key], expected[key])
    elif isinstance(expected, (list, tuple)):
        assert len(actual) == len(expected)
        for value, reference in zip(actual, expected):
            _same_nested(value, reference)
    else:
        assert actual == expected


def _replay_frequency(fit):
    """Use NumPy's binary64 Gamma input only for an exactly representable grid."""
    native = np.asarray(fit["freq"])
    frequency = native.astype(np.float64)
    np.testing.assert_array_equal(frequency.astype(native.dtype), native)
    return frequency


def _explicit_mean(frequency, parameter_values):
    values = dict(
        zip(("noise", "continuum_amplitude", "continuum_index"), parameter_values)
    )
    mean = (
        values["noise"]
        + values["continuum_amplitude"] * frequency ** -values["continuum_index"]
    )
    if len(parameter_values) == 6:
        amplitude, centroid, width = parameter_values[3:]
        mean = mean + amplitude / (1 + 4 * ((frequency - centroid) / width) ** 2)
    return mean


def test_real_refits_replay_every_gamma_draw_and_full_physical_density(real_inputs):
    before = deepcopy(real_inputs)
    legacy_state = np.random.get_state()
    result = assess_psd(
        *real_inputs, simulations=32, seed=28561, starts=1, max_iterations=200
    )
    after_state = np.random.get_state()
    _same_nested(after_state, legacy_state)
    _same_nested(real_inputs, before)
    null, alternative, posterior = real_inputs
    frequency, averages = _replay_frequency(null), null["m"]
    trials = result["trials"]
    assert len(trials["index"]) == len(trials["success"]) == 32
    np.testing.assert_array_equal(trials["index"], np.arange(32))
    selection = np.random.Generator(np.random.PCG64())
    selection.bit_generator.state = result["rng"]["selection_initial_state"]
    flat = posterior["chain"].reshape(-1, 1)
    indices = selection.integers(0, len(flat), size=32, dtype=np.int64)
    np.testing.assert_array_equal(trials["posterior_draw_index"], indices)
    assert selection.bit_generator.state == result["rng"]["selection_final_state"]
    generator = np.random.Generator(np.random.PCG64())
    generator.bit_generator.state = result["rng"]["power_initial_state"]
    for index in range(32):
        physical = np.array([flat[indices[index], 0], 0.0, 1.0])
        np.testing.assert_array_equal(trials["simulated_parameters"][index], physical)
        generated_mean = _explicit_mean(frequency, physical)
        powers = generator.gamma(
            averages, generated_mean / averages, size=frequency.shape
        )
        if not trials["success"][index]:
            for key in (
                "null_log_likelihood",
                "alternative_log_likelihood",
                "lrt",
                "highest_outlier",
            ):
                assert trials[key][index] == 0
            assert any(item["index"] == index for item in result["failures"])
            continue
        simple = _explicit_mean(frequency, trials["null_parameters"][index])
        complex_ = _explicit_mean(frequency, trials["alternative_parameters"][index])
        simple_ll = gamma.logpdf(powers, a=averages, scale=simple / averages).sum()
        complex_ll = gamma.logpdf(powers, a=averages, scale=complex_ / averages).sum()
        assert trials["null_log_likelihood"][index] == pytest.approx(
            simple_ll, rel=2e-12, abs=2e-11
        )
        assert trials["alternative_log_likelihood"][index] == pytest.approx(
            complex_ll, rel=2e-12, abs=2e-11
        )
        assert trials["lrt"][index] == pytest.approx(
            2 * (complex_ll - simple_ll), abs=2e-10
        )
        assert trials["null_parameters"][index, 0] == pytest.approx(
            powers.mean(), rel=3e-7
        )
        expected_outlier = 2 * averages * powers / simple
        maximum = int(np.argmax(expected_outlier))
        assert trials["highest_outlier"][index] == pytest.approx(
            expected_outlier[maximum], rel=2e-13
        )
        assert trials["highest_outlier_frequency"][index] == frequency[maximum]
    assert generator.bit_generator.state == result["rng"]["power_final_state"]
    source_warnings = null["input_snapshot"]["parent_identity"]["warnings"]
    assert set(source_warnings) <= set(null["warnings"])
    for parent in (null, alternative, posterior):
        assert set(parent["warnings"]) <= set(result["warnings"])
    assert any("empirical posterior" in item for item in result["limitations"])
    for key in ("lrt", "highest_outlier"):
        summary = result["tail"][key]
        expected_count = np.count_nonzero(
            trials["success"] & (trials[key] >= result["observed"][key])
        )
        failed = np.count_nonzero(~trials["success"])
        assert summary["total_trials"] == 32
        assert summary["exceedances"] == expected_count
        np.testing.assert_allclose(
            summary["interval"], _counting_interval(expected_count, 32, failed)
        )


def test_seeded_real_assessment_is_identical_and_different_seed_changes_experiment(
    real_inputs,
):
    first = assess_psd(
        *real_inputs, simulations=32, seed=6658, starts=1, max_iterations=200
    )
    second = assess_psd(
        *real_inputs, simulations=32, seed=6658, starts=1, max_iterations=200
    )
    third = assess_psd(
        *real_inputs, simulations=32, seed=6659, starts=1, max_iterations=200
    )
    _same_nested(first, second)
    assert not np.array_equal(
        first["trials"]["posterior_draw_index"], third["trials"]["posterior_draw_index"]
    )


def test_varying_red_continuum_draws_preserve_physical_order_and_full_gamma_replay(
    red_continuum_inputs,
):
    null, _, posterior = red_continuum_inputs
    assert posterior["parameter_order"] == ["continuum_amplitude", "continuum_index"]
    result = assess_psd(
        *red_continuum_inputs,
        simulations=32,
        seed=668192,
        starts=1,
        max_iterations=300,
    )
    trials = result["trials"]
    flat = posterior["chain"].reshape(-1, 2)
    selected = flat[trials["posterior_draw_index"]]
    np.testing.assert_array_equal(
        trials["simulated_parameters"][:, 0], np.full(32, 1.2)
    )
    np.testing.assert_array_equal(trials["simulated_parameters"][:, 1:], selected)
    assert np.ptp(selected[:, 0]) > 0
    assert np.ptp(selected[:, 1]) > 0
    generator = np.random.Generator(np.random.PCG64())
    generator.bit_generator.state = result["rng"]["power_initial_state"]
    frequency, averages = _replay_frequency(null), null["m"]
    for index in range(32):
        amplitude, continuum_index = selected[index]
        generating_mean = 1.2 + amplitude * frequency**-continuum_index
        assert generating_mean[0] > 4 * generating_mean[-1]
        powers = generator.gamma(
            averages, generating_mean / averages, size=frequency.shape
        )
        if not trials["success"][index]:
            continue
        simple = _explicit_mean(frequency, trials["null_parameters"][index])
        complex_ = _explicit_mean(frequency, trials["alternative_parameters"][index])
        simple_ll = gamma.logpdf(powers, a=averages, scale=simple / averages).sum()
        complex_ll = gamma.logpdf(powers, a=averages, scale=complex_ / averages).sum()
        assert trials["null_log_likelihood"][index] == pytest.approx(
            simple_ll, rel=2e-12, abs=2e-10
        )
        assert trials["alternative_log_likelihood"][index] == pytest.approx(
            complex_ll, rel=2e-12, abs=2e-10
        )
        assert trials["lrt"][index] == pytest.approx(
            2 * (complex_ll - simple_ll), abs=2e-9
        )
        assert trials["highest_outlier"][index] == pytest.approx(
            np.max(2 * averages * powers / simple), rel=2e-13
        )
        assert trials["null_parameters"][index, 0] == 1.2
        assert trials["alternative_parameters"][index, 0] == 1.2
    assert trials["success"].sum() >= 24
    assert generator.bit_generator.state == result["rng"]["power_final_state"]


def test_observed_low_frequency_excess_is_detectable_with_finite_mc_precision(
    excess_inputs,
):
    """Cyg X-2 has red noise. Rejecting a flat continuum does not identify a QPO."""
    result = assess_psd(
        *excess_inputs, simulations=32, seed=59127, starts=1, max_iterations=200
    )
    observed = result["observed"]
    null = observed["null_fit"]
    alternative = observed["alternative_fit"]
    assert observed["lrt"] > 25
    assert (
        alternative["statistics"]["log_likelihood"]
        > null["statistics"]["log_likelihood"]
    )
    valid = result["trials"]["success"]
    assert valid.sum() >= 28
    assert np.count_nonzero(valid & (result["trials"]["lrt"] >= observed["lrt"])) <= 3
    assert 0 < result["tail"]["lrt"]["interval"][1] < 1
    # This experiment conditions on one fixed template; it makes no claim of
    # a globally calibrated search over centroid or width.
    assert result["protocol"]["search"]["scope"] == "fixed_centroid_template"


def test_free_search_uses_bound_derived_starts_independent_of_observed_centroid_guess(
    real_inputs,
):
    null, _, posterior = real_inputs
    first_alternative = _alternative_record(
        null, free_search=True, centroid=2.5, width=0.75
    )
    second_alternative = _alternative_record(
        null, free_search=True, centroid=7.5, width=1.75
    )
    first = assess_psd(
        null,
        first_alternative,
        posterior,
        simulations=32,
        seed=9138,
        starts=2,
        max_iterations=200,
    )
    second = assess_psd(
        null,
        second_alternative,
        posterior,
        simulations=32,
        seed=9138,
        starts=2,
        max_iterations=200,
    )
    _same_nested(first, second)
    attempts = first["observed"]["alternative_fit"]["convergence"]["attempts"]
    assert len(attempts) == 2
    assert attempts[0]["initial_values"]["lorentzian_frequency"] == 5.0
    assert attempts[0]["initial_values"]["lorentzian_fwhm"] == 1.0
    assert first["protocol"]["search"]["scope"] == "declared_centroid_band"


def test_actual_failed_refits_remain_in_the_experiment_and_advance_gamma_rng(
    real_inputs,
):
    null, _, posterior = real_inputs
    parameters = {
        row["name"]: {key: row[key] for key in ("value", "lower", "upper", "fixed")}
        for row in null["parameters"]
    }
    parameters.update(
        lorentzian_amplitude=_parameter(0.0, 0.0, 100.0),
        lorentzian_frequency=_parameter(5.0, 1.0, 9.0),
        lorentzian_fwhm=_parameter(1.0, 0.25, 10.0),
    )
    alternative = _fit_record(
        "iteration-limited-alternative",
        "power_law_lorentzian_constant",
        parameters,
        null["freq"],
        null["power"],
        null["m"],
        null["input_snapshot"]["parent_identity"],
    )
    result = assess_psd(
        null,
        alternative,
        posterior,
        simulations=32,
        seed=92463,
        starts=2,
        max_iterations=20,
    )
    trials = result["trials"]
    failed = ~trials["success"]
    assert np.count_nonzero(failed) > 0
    assert len(trials["index"]) == 32
    assert {item["index"] for item in result["failures"]} == set(np.flatnonzero(failed))
    for key in (
        "null_log_likelihood",
        "alternative_log_likelihood",
        "lrt",
        "highest_outlier",
        "highest_outlier_frequency",
        "null_parameters",
        "alternative_parameters",
    ):
        assert np.isfinite(trials[key]).all()
        np.testing.assert_array_equal(
            trials[key][failed], np.zeros_like(trials[key][failed])
        )
    assert np.all(trials["simulated_parameters"][:, 0] > 0)
    generator = np.random.Generator(np.random.PCG64())
    generator.bit_generator.state = result["rng"]["power_initial_state"]
    frequency, averages = _replay_frequency(null), null["m"]
    for values in trials["simulated_parameters"]:
        mean = _explicit_mean(frequency, values)
        generator.gamma(averages, mean / averages, size=frequency.shape)
    assert generator.bit_generator.state == result["rng"]["power_final_state"]
    for key in ("lrt", "highest_outlier"):
        tail = result["tail"][key]
        count = np.count_nonzero(
            trials["success"] & (trials[key] >= result["observed"][key])
        )
        assert tail["estimate"] is None
        assert tail["total_trials"] == 32
        assert tail["failed_trials"] == np.count_nonzero(failed)
        np.testing.assert_allclose(
            tail["interval"], _counting_interval(count, 32, np.count_nonzero(failed))
        )


@pytest.mark.parametrize(
    "field",
    [
        "parent",
        "powers",
        "frequencies",
        "averaging",
        "normalization",
        "continuum_bounds",
        "continuum_fixed",
        "amplitude_boundary",
        "amplitude_fixed",
        "centroid_band",
        "width_resolution",
        "null_convergence",
        "preview_only",
        "inadequate_chain",
        "posterior_parent",
        "prior_truncation",
        "nonfinite_chain",
        "chain_support",
        "parameter_order",
        "nonuniform_bins",
    ],
)
def test_protocol_refuses_mismatched_or_unsupported_scientific_experiments(
    real_inputs, field
):
    null, alternative, posterior = deepcopy(real_inputs)
    if field == "parent":
        alternative["parent"]["result_id"] = "another-spectrum"
    elif field == "powers":
        alternative["power"][0] += 0.01
    elif field == "frequencies":
        alternative["freq"][0] += 0.01
    elif field == "averaging":
        alternative["m"] = 9
    elif field == "normalization":
        alternative["norm"] = "frac"
    elif field == "continuum_bounds":
        alternative["parameters"][0]["lower"] = 0.05
    elif field == "continuum_fixed":
        alternative["parameters"][1]["value"] = 0.01
        alternative["parameters"][1]["upper"] = 0.1
    elif field == "amplitude_boundary":
        alternative["parameters"][3]["lower"] = 0.01
        alternative["parameters"][3]["value"] = 0.01
    elif field == "amplitude_fixed":
        alternative["parameters"][3]["fixed"] = True
    elif field == "centroid_band":
        alternative["parameters"][4]["value"] = 0.5
        alternative["parameters"][4]["lower"] = 0.25
    elif field == "width_resolution":
        alternative["parameters"][5]["value"] = 0.1
        alternative["parameters"][5]["lower"] = 0.1
    elif field == "null_convergence":
        null["convergence"]["success"] = False
    elif field == "preview_only":
        posterior["schema"] = "stingray-explorer.psd-posterior-view.v1"
    elif field == "inadequate_chain":
        posterior["diagnostics"]["reliable"] = False
    elif field == "posterior_parent":
        posterior["parent_fit"]["result_id"] = "another-fit"
    elif field == "prior_truncation":
        posterior["priors"]["noise"]["upper"] = 21.0
    elif field == "nonfinite_chain":
        posterior["chain"][0, 0, 0] = np.nan
    elif field == "chain_support":
        posterior["chain"][0, 0, 0] = 21.0
    elif field == "parameter_order":
        posterior["parameter_order"] = ["continuum_index"]
    elif field == "nonuniform_bins":
        for record in (null, alternative, posterior):
            record["freq"][3] += 0.01
    with pytest.raises(ValueError):
        validate_assessment_inputs(null, alternative, posterior)


@pytest.mark.parametrize(
    "simulations,bins,iterations,starts",
    [
        (31, 33, 200, 1),
        (2049, 33, 200, 1),
        (True, 33, 200, 1),
        (32, 2, 200, 1),
        (32, 8193, 20, 1),
        (32, 100001, 200, 1),
        (32, 33, 19, 1),
        (32, 33, 3001, 1),
        (32, 33, 200, 0),
        (32, 33, 200, 6),
        (2048, 100000, 3000, 5),
    ],
)
def test_assessment_work_limits_refuse_invalid_or_excessive_work_before_allocation(
    simulations, bins, iterations, starts
):
    with pytest.raises(ValueError):
        validate_assessment_budget(simulations, bins, iterations, starts)


def test_assessment_work_estimate_accounts_for_both_fits_and_the_observation():
    assert validate_assessment_budget(32, 33, 200, 2) == 33 * 33 * 200 * 2 * 2
    assert validate_assessment_budget(32, 8192, 20, 1) == 33 * 8192 * 20 * 2


def test_free_centroid_search_requires_a_data_dependent_start(real_inputs):
    null, _, posterior = real_inputs
    alternative = _alternative_record(null, free_search=True)
    with pytest.raises(ValueError):
        assess_psd(
            null,
            alternative,
            posterior,
            simulations=32,
            seed=92,
            starts=1,
            max_iterations=200,
        )


def test_cancellation_propagates_before_and_during_the_real_replicated_experiment(
    real_inputs,
):
    with pytest.raises(FitCancelled):
        assess_psd(
            *real_inputs, simulations=32, seed=92, starts=1, should_cancel=lambda: True
        )
    cancelled = False
    progress = []

    def emit(kind, value):
        nonlocal cancelled
        if kind == "progress":
            progress.append(value)
            if "Assessed 3 of" in value[1]:
                cancelled = True

    with pytest.raises(FitCancelled):
        assess_psd(
            *real_inputs,
            simulations=32,
            seed=92,
            starts=1,
            max_iterations=200,
            emit=emit,
            should_cancel=lambda: cancelled,
        )
    assert any("Assessed 3 of" in value[1] for value in progress)
    assert not any("Assessed 4 of" in value[1] for value in progress)


@pytest.mark.parametrize(
    "forgery", [None, "changed_noise", "shrunk_scales", "fixed_value"]
)
def test_stored_refit_score_is_checked_against_actual_gamma_mle_not_claimed_metadata(
    forgery,
):
    frequency, power = (values[:17] for values in _leahy(8))
    parameters = {
        "noise": _parameter(float(power.mean()), 0.1, 20.0),
        "continuum_amplitude": _parameter(0.0, 0.0, 0.0, True),
        "continuum_index": _parameter(1.0, 1.0, 1.0, True),
    }
    fitted = fit_psd(frequency, power, 8, "power_law_constant", parameters, starts=1)
    assert fitted["convergence"]["success"]
    values = {row["name"]: row["value"] for row in fitted["parameters"]}
    assert values["noise"] == pytest.approx(power.mean(), rel=1e-10)
    convergence = deepcopy(fitted["convergence"])
    if forgery == "changed_noise":
        values["noise"] *= 1.05
        convergence["gradient_norm"] = 0.0
    elif forgery == "shrunk_scales":
        values["noise"] *= 1.05
        convergence["parameter_scales"]["noise"] *= 1e-20
        convergence["gradient_norm"] = 0.0
    elif forgery == "fixed_value":
        values["continuum_amplitude"] = 0.01
    if forgery is None:
        checked = validate_refit_stationarity(
            frequency, power, 8, "power_law_constant", parameters, values, convergence
        )
        assert checked["gradient_norm"] < 1e-8
        assert checked["precision"]["status"] == "passed"
    else:
        with pytest.raises(ValueError):
            validate_refit_stationarity(
                frequency,
                power,
                8,
                "power_law_constant",
                parameters,
                values,
                convergence,
            )
