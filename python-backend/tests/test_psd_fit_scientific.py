"""Independent distribution, estimator and recovery checks for PSD fitting.

The oracles below come from Gamma(shape=m, scale=model/m), analytic score
equations, and explicitly constructed model curves. Matching another fitting
adapter's optimum would not detect a likelihood or covariance scale error.
"""

from copy import deepcopy
from functools import lru_cache
import json

import numpy as np
import pytest
from scipy.optimize import brentq, minimize, minimize_scalar
from scipy.stats import gamma
from stingray import AveragedPowerspectrum

from services.psd_fit_math import (
    FitCancelled,
    evaluate_components,
    evaluate_model,
    fit_psd,
    gamma_log_likelihood,
    gamma_negative_log_likelihood,
)
from tests.mission_rxte import observed_window


@lru_cache
def _measured_spectrum(averages, dt=1 / 128):
    """Independent FFT of the measured M82 [0,64) s event selection."""
    events = observed_window()
    duration = 64 / averages
    n_bins = int(duration / dt)
    counts = np.diff(np.searchsorted(events.time, np.arange(averages * n_bins + 1) * dt))
    assert counts.sum() == len(events.time)
    blocks = counts.reshape(averages, n_bins)
    power = 2 * np.sum(abs(np.fft.rfft(blocks)[:, 1:-1]) ** 2, axis=0) / counts.sum()
    frequency = np.fft.rfftfreq(n_bins, dt)[1:-1]
    direct = AveragedPowerspectrum.from_events(
        events, dt=dt, segment_size=duration, norm="leahy", silent=True,
    )
    assert direct.m == averages
    np.testing.assert_array_equal(direct.freq, frequency)
    np.testing.assert_allclose(direct.power, power, rtol=2e-13, atol=1e-12)
    np.testing.assert_allclose(direct.power_err, power / np.sqrt(averages), rtol=2e-13, atol=1e-12)
    return frequency, power


def _measured_bins(averages, n_bins):
    frequency, power = _measured_spectrum(averages)
    assert n_bins <= len(power) and np.all(power[:n_bins] > 0)
    return frequency[:n_bins].copy(), power[:n_bins].copy()


def _nicer_peak_fit_input():
    # Measured 256 s MAXI J1820+070, PI [100,1000), four complete 64 s segments.
    # Rebuild from the actual CC BY tutorial archive with check_nicer_psd.py.
    from tests.check_nicer_psd import load_reference

    record = load_reference()
    frequency = np.asarray(record["freq_hz"])
    power = np.asarray(record["power"])
    m = record["calculation"]["m"]
    np.testing.assert_array_equal(frequency, np.fft.rfftfreq(8000, .008)[1:-1])
    np.testing.assert_array_equal(record["power_err"], power / np.sqrt(m))
    select = frequency <= 60
    # A descriptive fit to the measured broad excess, with interior bounds;
    # neither the selected component nor these errors establish a QPO.
    parameters = {
        "noise": _parameter(1.5, 0.01, 10),
        "continuum_amplitude": _parameter(200, 0.01, 2000),
        "continuum_index": _parameter(1.6, 0, 4),
        "lorentzian_amplitude": _parameter(50, 0, 1000),
        "lorentzian_frequency": _parameter(2, 0.001, 8),
        "lorentzian_fwhm": _parameter(2, 0.001, 20),
    }
    return frequency[select], power[select], m, parameters


def _parameter(value, lower, upper, fixed=False):
    return {"value": value, "lower": lower, "upper": upper, "fixed": fixed}


def _constant_parameters(value=1.0, lower=0.01, upper=50.0):
    return {"noise": _parameter(value, lower, upper)}


def _continuum_parameters(noise=2.0, amplitude=10.0, index=1.2):
    return {
        "noise": _parameter(noise, 0.05, 20.0),
        "continuum_amplitude": _parameter(amplitude, 0.01, 100.0),
        "continuum_index": _parameter(index, 0.0, 4.0),
    }


def _lorentzian_parameters():
    return {
        "noise": _parameter(2.2, 0.05, 10.0),
        "continuum_amplitude": _parameter(3.5, 0.05, 30.0),
        "continuum_index": _parameter(1.0, 0.0, 3.0),
        "lorentzian_amplitude": _parameter(6.0, 0.01, 30.0),
        "lorentzian_frequency": _parameter(4.7, 3.0, 7.0),
        "lorentzian_fwhm": _parameter(0.8, 0.05, 2.0),
    }


def _row(result, name):
    return next(item for item in result["parameters"] if item["name"] == name)


def _value(result, name):
    return _row(result, name)["value"]


@pytest.mark.parametrize("averages", [1, 2, 4, 16, 128])
def test_normalized_likelihood_matches_independent_gamma_density(averages):
    _, power = _measured_bins(averages, 4)
    model = np.array([0.7, 1.3, 3.7, 8.2])
    expected = np.sum(gamma.logpdf(power, a=averages, scale=model / averages))
    assert gamma_log_likelihood(power, model, averages) == pytest.approx(
        expected, rel=2e-12, abs=2e-11
    )
    assert gamma_negative_log_likelihood(power, model, averages) == pytest.approx(
        -expected, rel=2e-12, abs=2e-11
    )


def test_scalar_one_and_unit_averaging_vector_define_the_same_density():
    _, power = _measured_bins(1, 4)
    model = np.full(power.size, 3.7)
    scalar = gamma_log_likelihood(power, model, 1)
    vector = gamma_log_likelihood(power, model, np.ones(power.size))
    assert vector == pytest.approx(scalar, rel=1e-13, abs=1e-13)


def test_per_bin_gamma_shapes_match_the_distribution_oracle():
    _, measured = _measured_bins(1, 17)
    # Disjoint groups of measured Fourier bins with different Gamma shapes.
    groups = np.split(measured, [1, 3, 8])
    power = np.array([group.mean() for group in groups])
    model = np.array([0.7, 1.3, 3.7, 8.2])
    averages = np.array([len(group) for group in groups])
    expected = np.sum(gamma.logpdf(power, a=averages, scale=model / averages))
    assert gamma_log_likelihood(power, model, averages) == pytest.approx(
        expected, rel=2e-12, abs=2e-12
    )


@pytest.mark.parametrize("averages", [1e6, 1e12, 9e15])
def test_large_averaging_mode_density_avoids_gamma_normalization_cancellation(
    averages,
):
    # Directly subtracting m*log(m), gammaln(m) and m loses the entire density
    # near 2**53. scipy.stats.gamma.logpdf uses a similarly cancelling formula,
    # so a separately derived Stirling-series mode is the independent oracle.
    _, measured = _measured_bins(4, 1)
    model = float(measured[0])
    correction = (
        1 / (12 * averages) - 1 / (360 * averages**3) + 1 / (1260 * averages**5)
    )
    expected = 0.5 * np.log(averages / (2 * np.pi)) - np.log(model) - correction
    result = gamma_log_likelihood(np.array([model]), np.array([model]), averages)
    assert result == pytest.approx(expected, rel=2e-13, abs=2e-12)


@pytest.mark.parametrize("averages", [1e12, 9e15])
def test_large_averaging_density_retains_resolved_near_mode_curvature(averages):
    _, measured = _measured_bins(4, 1)
    model = float(measured[0])
    # Stress the mathematical density near its mode using a measured scale.
    power = model * (1 + 0.5 / np.sqrt(averages))
    delta = (power - model) / model
    mode = 0.5 * np.log(averages / (2 * np.pi)) - np.log(model) - 1 / (12 * averages)
    # Terms beyond delta**5 contribute below 1e-24 for these inputs. Writing
    # the expansion independently avoids the subtraction in log(1+d)-d.
    centered = -(delta**2) / 2 + delta**3 / 3 - delta**4 / 4 + delta**5 / 5
    expected = mode - np.log1p(delta) + averages * centered
    result = gamma_log_likelihood(np.array([power]), np.array([model]), averages)
    assert result == pytest.approx(expected, rel=2e-12, abs=2e-11)


@pytest.mark.parametrize("averages", [1e12, 9e15])
def test_large_averaging_saturated_deviance_retains_small_residuals(averages):
    frequency, measured = _measured_bins(4, 2)
    mean = float(measured.mean())
    offset = 0.5 / np.sqrt(averages)
    # Contract the measured residuals to the numerical precision regime.
    power = mean + (measured - mean) / abs(measured[0] - mean) * (mean * offset)
    result = fit_psd(
        frequency,
        power,
        averages,
        "constant",
        _constant_parameters(mean),
        starts=1,
    )
    fitted = power.mean()
    delta = (power - fitted) / fitted
    terms = delta**2 / 2 - delta**3 / 3 + delta**4 / 4 - delta**5 / 5
    expected = 2 * averages * terms.sum()
    assert result["statistics"]["saturated_deviance"] == pytest.approx(
        expected, rel=2e-8, abs=2e-10
    )


@pytest.mark.parametrize("averages", [1, 4, 32])
@pytest.mark.parametrize("scale", [1e-6, 3.7, 1e6])
def test_power_unit_change_has_the_exact_density_jacobian(averages, scale):
    _, power = _measured_bins(averages, 5)
    model = np.array([0.8, 1.5, 2.4, 6.0, 9.0])
    original = gamma_negative_log_likelihood(power, model, averages)
    changed_units = gamma_negative_log_likelihood(
        power * scale, model * scale, averages
    )
    assert changed_units - original == pytest.approx(
        power.size * np.log(scale), rel=2e-12, abs=2e-10
    )


@pytest.mark.parametrize("averages", [1, 4, 32])
def test_constant_score_and_curvature_follow_analytic_derivatives(averages):
    _, power = _measured_bins(averages, 4)
    trial = 1.7
    step = 1e-5

    def objective(value):
        return gamma_negative_log_likelihood(
            power, np.full(power.size, value), averages
        )

    numeric_score = (objective(trial + step) - objective(trial - step)) / (2 * step)
    exact_score = averages * (power.size / trial - power.sum() / trial**2)
    assert numeric_score == pytest.approx(exact_score, rel=2e-8, abs=2e-8)

    maximum = power.mean()
    curvature_step = maximum * 2e-4
    numeric_curvature = (
        objective(maximum + curvature_step)
        - 2 * objective(maximum)
        + objective(maximum - curvature_step)
    ) / curvature_step**2
    exact_curvature = averages * power.size / maximum**2
    assert numeric_curvature == pytest.approx(exact_curvature, rel=2e-6)


@pytest.mark.parametrize("averages", [1, 2, 4, 16, 128])
def test_constant_mle_and_error_have_the_correct_averaging_scale(averages):
    frequency, power = _measured_bins(averages, 4)
    result = fit_psd(
        frequency,
        power,
        averages,
        "constant",
        _constant_parameters(),
        starts=1,
    )
    estimate = power.mean()
    expected_variance = estimate**2 / (averages * power.size)
    assert result["convergence"]["success"] is True
    assert _value(result, "noise") == pytest.approx(estimate, rel=2e-5)
    assert result["uncertainty"]["status"] == "available"
    assert result["uncertainty"]["parameter_order"] == ["noise"]
    assert _row(result, "noise")["standard_error"] == pytest.approx(
        np.sqrt(expected_variance), rel=2e-3
    )
    np.testing.assert_allclose(
        result["uncertainty"]["covariance"], [[expected_variance]], rtol=4e-3
    )
    expected_log_likelihood = gamma.logpdf(
        power, a=averages, scale=estimate / averages
    ).sum()
    assert result["statistics"]["log_likelihood"] == pytest.approx(
        expected_log_likelihood, abs=2e-8
    )
    assert result["statistics"]["deviance"] == pytest.approx(
        -2 * expected_log_likelihood, abs=4e-8
    )
    json.dumps(result, allow_nan=False)


def test_reported_statistics_use_the_declared_likelihood_and_free_count():
    frequency, power = _measured_bins(8, 20)
    result = fit_psd(frequency, power, 8, "constant", _constant_parameters(), starts=1)
    mean = _value(result, "noise")
    log_likelihood = gamma.logpdf(power, a=8, scale=mean / 8).sum()
    expected_saturated_deviance = 2 * np.sum(
        8 * (power / mean - 1 - np.log(power / mean))
    )
    statistics = result["statistics"]
    assert statistics["n_free"] == 1
    assert statistics["n_bins"] == len(power)
    assert statistics["aic"] == pytest.approx(2 - 2 * log_likelihood)
    assert statistics["bic"] == pytest.approx(np.log(len(power)) - 2 * log_likelihood)
    assert statistics["saturated_deviance"] == pytest.approx(
        expected_saturated_deviance, rel=2e-10
    )
    assert statistics["saturated_deviance"] >= 0


def test_multi_parameter_covariance_matches_independent_observed_information():
    from tests.test_psd_assessment_scientific import _cyg_band

    _, frequency, power, averages = _cyg_band()
    result = fit_psd(
        frequency, power, averages, "power_law_constant",
        _continuum_parameters(noise=1.0, amplitude=0.4, index=1.2), starts=3,
    )
    assert result["convergence"]["success"] is True
    assert result["uncertainty"]["status"] == "available"
    score, information = _independent_continuum_score_and_hessian(
        frequency, power, averages, result
    )
    assert np.linalg.eigvalsh(information).min() > 0
    expected_covariance = np.linalg.inv(information)
    assert np.sqrt(score @ expected_covariance @ score) < 0.1
    order = result["uncertainty"]["parameter_order"]
    assert order == ["noise", "continuum_amplitude", "continuum_index"]
    np.testing.assert_allclose(
        result["uncertainty"]["covariance"], expected_covariance,
        rtol=0.015, atol=2e-7,
    )
    for position, name in enumerate(order):
        assert _row(result, name)["standard_error"] == pytest.approx(
            np.sqrt(expected_covariance[position, position]), rel=0.01
        )


def test_lorentzian_amplitude_is_peak_height_and_width_is_fwhm():
    frequency = np.array([4.5, 5.0, 5.5])
    parameters = {
        "noise": 2.0,
        "continuum_amplitude": 3.0,
        "continuum_index": 2.0,
        "lorentzian_amplitude": 8.0,
        "lorentzian_frequency": 5.0,
        "lorentzian_fwhm": 1.0,
    }
    components = evaluate_components(
        frequency, "power_law_lorentzian_constant", parameters
    )
    np.testing.assert_allclose(components["lorentzian"], [4.0, 8.0, 4.0])
    np.testing.assert_allclose(components["continuum"], 3 / frequency**2)
    np.testing.assert_array_equal(components["noise"], [2, 2, 2])
    np.testing.assert_allclose(
        evaluate_model(frequency, "power_law_lorentzian_constant", parameters),
        2 + 3 / frequency**2 + np.array([4, 8, 4]),
    )


def test_fixed_parameter_is_not_counted_or_given_a_fitted_uncertainty():
    from tests.test_psd_assessment_scientific import _cyg_band

    _, frequency, power, averages = _cyg_band()
    fixed_index = 1.2
    parameters = _continuum_parameters(1, 0.4, fixed_index)
    parameters["continuum_index"]["fixed"] = True
    continuum = frequency ** -fixed_index

    def objective(values):
        model = values[0] + values[1] * continuum
        return averages * np.sum(np.log(model) + power / model)

    oracle = minimize(objective, [1, 0.4], jac="cs", method="SLSQP",
                      bounds=[(0.05, 20), (0.01, 100)], options={"ftol": 1e-11})
    assert oracle.success, oracle.message
    result = fit_psd(frequency, power, averages, "power_law_constant", parameters, starts=1)
    assert result["convergence"]["success"] is True
    assert result["statistics"]["n_free"] == 2
    assert _value(result, "continuum_index") == fixed_index
    assert _row(result, "continuum_index")["fixed"] is True
    assert _row(result, "continuum_index")["standard_error"] is None
    assert "continuum_index" not in result["uncertainty"]["parameter_order"]
    assert _value(result, "noise") == pytest.approx(oracle.x[0], rel=2e-4)
    assert _value(result, "continuum_amplitude") == pytest.approx(oracle.x[1], rel=2e-4)


def test_all_fixed_model_evaluates_without_inventing_fit_parameters():
    frequency, power = _measured_bins(4, 16)
    parameters = _constant_parameters(3)
    parameters["noise"]["fixed"] = True
    result = fit_psd(frequency, power, 4, "constant", parameters, starts=1)
    assert result["convergence"]["success"] is True
    assert result["statistics"]["n_free"] == 0
    assert result["uncertainty"]["status"] == "fixed"
    assert _row(result, "noise")["standard_error"] is None
    np.testing.assert_array_equal(result["model_power"], np.full(16, 3.0))


def test_bound_limited_fit_does_not_report_symmetric_local_error():
    frequency, power = _measured_bins(16, 8)
    upper = float(power.mean() * .8)
    result = fit_psd(
        frequency,
        power,
        16,
        "constant",
        _constant_parameters(value=upper / 2, lower=0.1, upper=upper),
        starts=1,
    )
    assert result["convergence"]["success"] is True
    assert _value(result, "noise") == pytest.approx(upper, abs=1e-7)
    assert _row(result, "noise")["at_bound"] is True
    assert _row(result, "noise")["standard_error"] is None
    assert result["uncertainty"]["status"] == "unavailable"
    assert result["uncertainty"]["limitations"]
    assert result["warnings"]


def test_nonidentifiable_constant_components_have_no_fabricated_errors():
    frequency, power = _measured_bins(16, 128)
    parameters = {
        "noise": _parameter(power.mean() / 2, 0.01, 20.0),
        "continuum_amplitude": _parameter(power.mean() / 2, 0.01, 20.0),
        "continuum_index": _parameter(0.0, 0.0, 4.0, fixed=True),
    }
    result = fit_psd(frequency, power, 16, "power_law_constant", parameters, starts=1)
    assert result["convergence"]["success"] is True
    assert result["uncertainty"]["status"] == "unavailable"
    assert result["uncertainty"]["covariance"] is None
    assert _row(result, "noise")["standard_error"] is None
    assert _row(result, "continuum_amplitude")["standard_error"] is None
    assert result["uncertainty"]["limitations"]
    json.dumps(result, allow_nan=False)


def test_iteration_exhaustion_is_a_failed_fit_with_unavailable_errors():
    frequency, power = _measured_bins(8, 511)
    parameters = _lorentzian_parameters()
    parameters["noise"]["value"] = 8.0
    parameters["continuum_amplitude"]["value"] = 20.0
    parameters["continuum_index"]["value"] = 2.8
    parameters["lorentzian_frequency"]["value"] = 6.5
    result = fit_psd(
        frequency,
        power,
        8,
        "power_law_lorentzian_constant",
        parameters,
        max_iterations=1,
        starts=1,
    )
    assert result["convergence"]["success"] is False
    assert result["convergence"]["message"]
    assert result["uncertainty"]["status"] == "unavailable"
    assert all(item["standard_error"] is None for item in result["parameters"])
    assert result["warnings"]


def test_fit_does_not_mutate_scientific_arrays_or_requested_parameters():
    frequency, power = _measured_bins(8, 32)
    frequency.setflags(write=False)
    power.setflags(write=False)
    before_frequency, before_power = frequency.tobytes(), power.tobytes()
    parameters = _constant_parameters()
    before_parameters = deepcopy(parameters)
    result = fit_psd(frequency, power, 8, "constant", parameters, starts=1)
    assert result["convergence"]["success"] is True
    assert frequency.tobytes() == before_frequency
    assert power.tobytes() == before_power
    assert not frequency.flags.writeable and not power.flags.writeable
    assert parameters == before_parameters


@pytest.mark.parametrize("bad_power", [0.0, -1.0, np.nan, np.inf])
def test_invalid_power_is_refused_before_optimization(bad_power):
    frequency, power = _measured_bins(4, 4)
    power[1] = bad_power
    with pytest.raises(ValueError):
        fit_psd(
            frequency,
            power,
            4,
            "constant",
            _constant_parameters(),
            starts=1,
        )


@pytest.mark.parametrize("averages", [0, -1, np.nan, np.inf])
def test_invalid_averaging_is_refused(averages):
    _, power = _measured_bins(4, 2)
    with pytest.raises(ValueError):
        gamma_log_likelihood(power, np.full(power.shape, 2), averages)


@pytest.mark.parametrize("damage", ["zero", "duplicate", "descending", "nan"])
def test_nonphysical_frequency_coordinates_are_refused(damage):
    frequency, power = _measured_bins(4, 4)
    if damage == "zero":
        frequency[0] = 0
    elif damage == "duplicate":
        frequency[2] = frequency[1]
    elif damage == "descending":
        frequency[1:3] = frequency[1:3][::-1]
    else:
        frequency[1] = np.nan
    with pytest.raises(ValueError):
        fit_psd(frequency, power, 4, "constant", _constant_parameters(), starts=1)


def test_measured_high_frequency_ensemble_has_the_expected_local_error_scale():
    # The upper half of the measured M82 Leahy spectrum is compared with the
    # nominal Poisson level. This empirical sanity check cannot establish
    # repeated-observation error coverage or independence of adjacent bins.
    averages, nominal_noise = 8, 2.0
    frequency, measured = _measured_spectrum(averages, dt=1 / 4096)
    standardized = []
    for indices in np.split(np.arange(frequency.size - 8192, frequency.size), 64):
        result = fit_psd(
            frequency[indices], measured[indices], averages, "constant",
            _constant_parameters(1.5), starts=1,
        )
        assert result["convergence"]["success"] is True
        row = _row(result, "noise")
        standardized.append((row["value"] - nominal_noise) / row["standard_error"])
    standardized = np.asarray(standardized)
    assert abs(standardized.mean()) < 0.35
    assert 0.7 < standardized.std(ddof=1) < 1.3
    assert np.count_nonzero(np.abs(standardized) <= 1.96) >= 55


@pytest.mark.parametrize("n_bins", [17, 24, 33])
def test_measured_continuum_fit_matches_independent_optimum(n_bins):
    from tests.test_psd_assessment_scientific import _cyg_band

    _, frequency, power, averages = _cyg_band()
    frequency, power = frequency[:n_bins], power[:n_bins]
    parameters = _continuum_parameters(noise=2.5, amplitude=3, index=1)
    bounds = [(row["lower"], row["upper"]) for row in parameters.values()]

    def objective(values):
        model = values[0] + values[1] * frequency ** -values[2]
        return averages * np.sum(np.log(model) + power / model)

    reference = minimize(objective, [1.0, 0.4, 1.2], jac="cs", bounds=bounds,
                         method="SLSQP", options={"ftol": 1e-11, "maxiter": 500})
    assert reference.success, reference.message
    fit = fit_psd(frequency, power, averages, "power_law_constant", parameters, starts=3)
    assert fit["convergence"]["success"] is True
    values = np.array([_value(fit, name) for name in parameters])
    np.testing.assert_allclose(values, reference.x, rtol=2e-4, atol=1e-5)
    assert objective(values) == pytest.approx(reference.fun, abs=1e-6)


@pytest.mark.parametrize("frequency_limit", [30, 60])
def test_measured_continuum_and_lorentzian_match_independent_optimum(frequency_limit):
    frequency, power, averages, parameters = _nicer_peak_fit_input()
    select = frequency <= frequency_limit
    frequency, power = frequency[select], power[select]
    bounds = [(row["lower"], row["upper"]) for row in parameters.values()]

    def objective(values):
        noise, amplitude, index, height, center, width = values
        model = noise + amplitude * frequency ** -index + height / (
            1 + 4 * ((frequency - center) / width)**2
        )
        # Scale the loss for the independent optimizer's stopping criterion.
        return np.mean(np.log(model) + power / model)

    # Optimize positive power and width parameters in logarithmic coordinates
    # using a separately derived objective and complex-step gradient.
    log_indices = [0, 1, 3, 5]
    # Peak amplitude may reach zero; its finite positive lower trial is many
    # orders below any resolved component in the selected descriptive fit.
    bounds[3] = (1e-10, bounds[3][1])
    log_bounds = [(np.log(lo), np.log(hi)) if i in log_indices else (lo, hi)
                  for i, (lo, hi) in enumerate(bounds)]

    def decode(values):
        physical = values.copy()
        physical[log_indices] = np.exp(physical[log_indices])
        return physical

    initial = np.array([1.8, 40, 1.5, 200, .15, 2.0])
    initial[log_indices] = np.log(initial[log_indices])
    reference = minimize(lambda values: objective(decode(values)), initial, jac="cs",
                         bounds=log_bounds, method="SLSQP",
                         options={"ftol": 1e-14, "maxiter": 800})
    assert reference.success, reference.message
    fit = fit_psd(frequency, power, averages, "power_law_lorentzian_constant", parameters, starts=3)
    assert fit["convergence"]["success"] is True
    values = np.array([_value(fit, name) for name in parameters])
    np.testing.assert_allclose(values, decode(reference.x), rtol=2e-3, atol=1e-5)
    assert objective(values) == pytest.approx(reference.fun, abs=1e-8)


def test_lorentzian_covariance_matches_independent_observed_curvature():
    # Noisy powers make the second derivatives of the model contribute. The
    # oracle differentiates scipy's Gamma density, not production derivatives.
    frequency, power, averages, parameters = _nicer_peak_fit_input()
    result = fit_psd(
        frequency,
        power,
        averages,
        "power_law_lorentzian_constant",
        parameters,
        starts=3,
    )
    assert result["convergence"]["success"] is True
    assert result["uncertainty"]["status"] == "available"
    order = result["uncertainty"]["parameter_order"]
    optimum = np.array([_value(result, name) for name in order])
    steps = np.maximum(np.abs(optimum), 0.1) * 1e-4

    def independent_objective(values):
        params = dict(zip(order, values))
        model = (
            params["noise"]
            + params["continuum_amplitude"] * frequency ** (-params["continuum_index"])
            + params["lorentzian_amplitude"]
            / (
                1
                + 4
                * (
                    (frequency - params["lorentzian_frequency"])
                    / params["lorentzian_fwhm"]
                )
                ** 2
            )
        )
        return -gamma.logpdf(power, a=averages, scale=model / averages).sum()

    # Stingray's averaged PSD likelihood omits its normalization and uses
    # twice the Gamma log-likelihood difference. Compare its public model on
    # the identical measured bins, keeping the 1 Hz pivot fixed.
    from astropy.modeling.models import Const1D, Lorentz1D, PowerLaw1D
    from stingray.modeling import PSDLogLikelihood

    noise, amplitude, index, height, center, width = optimum
    model = Const1D(noise) + PowerLaw1D(amplitude, x_0=1, alpha=index) + Lorentz1D(
        height, x_0=center, fwhm=width
    )
    model.x_0_1.fixed = True
    np.testing.assert_allclose(model(frequency), result["model_power"], rtol=2e-13)
    likelihood = PSDLogLikelihood(frequency, power, model, m=averages)
    start = np.array([parameters[name]["value"] for name in order])
    assert likelihood(optimum) - likelihood(start) == pytest.approx(
        2 * (independent_objective(start) - independent_objective(optimum)), rel=2e-12
    )

    hessian = np.empty((len(order), len(order)))
    origin = independent_objective(optimum)
    for row in range(len(order)):
        delta_row = np.zeros(len(order))
        delta_row[row] = steps[row]
        hessian[row, row] = (
            independent_objective(optimum + delta_row)
            - 2 * origin
            + independent_objective(optimum - delta_row)
        ) / steps[row] ** 2
        for column in range(row):
            delta_column = np.zeros(len(order))
            delta_column[column] = steps[column]
            derivative = (
                independent_objective(optimum + delta_row + delta_column)
                - independent_objective(optimum + delta_row - delta_column)
                - independent_objective(optimum - delta_row + delta_column)
                + independent_objective(optimum - delta_row - delta_column)
            ) / (4 * steps[row] * steps[column])
            hessian[row, column] = hessian[column, row] = derivative
    assert np.linalg.eigvalsh(hessian).min() > 0
    numerical_covariance = np.linalg.inv(hessian)
    production_covariance = np.asarray(result["uncertainty"]["covariance"])
    standard_errors = np.sqrt(np.diag(numerical_covariance))
    # Compare correlation-scaled entries so almost-zero cross terms do not
    # require meaningless relative precision.
    np.testing.assert_allclose(
        (production_covariance - numerical_covariance)
        / np.outer(standard_errors, standard_errors),
        np.zeros_like(hessian),
        atol=0.003,
    )


@pytest.mark.parametrize("scale", [5e-5, 5e5])
def test_nonlinear_fit_and_covariance_transform_between_power_units(scale):
    frequency, power, averages, parameters = _nicer_peak_fit_input()
    original = fit_psd(
        frequency,
        power,
        averages,
        "power_law_lorentzian_constant",
        parameters,
        starts=3,
    )
    scaled_parameters = deepcopy(parameters)
    power_parameters = {"noise", "continuum_amplitude", "lorentzian_amplitude"}
    for name in power_parameters:
        for field in ("value", "lower", "upper"):
            scaled_parameters[name][field] *= scale
    changed = fit_psd(
        frequency,
        power * scale,
        averages,
        "power_law_lorentzian_constant",
        scaled_parameters,
        starts=3,
    )
    assert original["convergence"]["success"] is True
    assert changed["convergence"]["success"] is True
    np.testing.assert_allclose(
        np.asarray(changed["model_power"]) / scale,
        original["model_power"],
        rtol=3e-4,
    )
    np.testing.assert_allclose(changed["ratio"], original["ratio"], rtol=3e-4)
    order = original["uncertainty"]["parameter_order"]
    assert order == changed["uncertainty"]["parameter_order"]
    factors = np.array([scale if name in power_parameters else 1 for name in order])
    expected_covariance = (
        np.asarray(original["uncertainty"]["covariance"])
        * factors[:, None]
        * factors[None, :]
    )
    np.testing.assert_allclose(
        changed["uncertainty"]["covariance"], expected_covariance, rtol=0.005
    )


def test_cooperative_cancellation_cannot_return_a_successful_partial_fit():
    frequency, power = _measured_bins(16, 200)
    calls = 0

    def cancel():
        nonlocal calls
        calls += 1
        return calls >= 4

    with pytest.raises(FitCancelled, match="cancelled"):
        fit_psd(
            frequency,
            power,
            16,
            "power_law_lorentzian_constant",
            _lorentzian_parameters(),
            should_cancel=cancel,
        )
    assert calls >= 4


@pytest.mark.parametrize("height,sub_bin", [(3000, True), (700, False)])
def test_narrow_lorentzian_preserves_frequency_resolution_qualifications(height, sub_bin):
    frequency, power, averages, _ = _nicer_peak_fit_input()
    select = (frequency >= .25) & (frequency <= .70)
    frequency, power = frequency[select], power[select]
    bin_width = 1 / 64
    center = 27 / 64
    # Conditional localized fits on the measured broad excess. Keep the
    # continuum, center, and trial amplitude fixed to expose both numerical
    # linewidth qualification branches, without inferring a physical QPO.
    parameters = {
        "noise": _parameter(250, 1, 500, fixed=True),
        "continuum_amplitude": _parameter(34.4, 1, 100, fixed=True),
        "continuum_index": _parameter(1.704, 0, 4, fixed=True),
        "lorentzian_amplitude": _parameter(height, 1, 10000, fixed=True),
        "lorentzian_frequency": _parameter(center, .25, .70, fixed=True),
        "lorentzian_fwhm": _parameter(bin_width, .01 * bin_width, 8 * bin_width),
    }

    def objective(width_in_bins):
        model = 250 + 34.4 * frequency ** -1.704 + height / (
            1 + 4 * ((frequency - center) / (width_in_bins * bin_width)) ** 2
        )
        return -gamma.logpdf(power, a=averages, scale=model / averages).sum()

    reference = minimize_scalar(objective, bounds=(.01, 8), method="bounded",
                                options={"xatol": 1e-10})
    assert reference.success, reference.message
    assert (reference.x < 1) == sub_bin
    assert reference.x < 2
    result = fit_psd(frequency, power, averages, "power_law_lorentzian_constant",
                     parameters, starts=1)
    assert result["convergence"]["success"] is True
    assert _value(result, "lorentzian_fwhm") == pytest.approx(reference.x * bin_width, rel=1e-4)
    assert any("not well resolved" in warning for warning in result["warnings"])
    assert any("significance" in warning for warning in result["warnings"])
    if sub_bin:
        assert result["uncertainty"]["status"] == "unavailable"
        assert result["uncertainty"]["covariance"] is None
        assert _row(result, "lorentzian_fwhm")["standard_error"] is None
        assert any("unresolved" in warning for warning in result["warnings"])
    else:
        assert result["uncertainty"]["status"] == "available"


@pytest.mark.parametrize("initial_index", [4, 9])
def test_steep_low_frequency_start_cannot_masquerade_as_a_converged_continuum(
    initial_index,
):
    from tests.test_psd_assessment_scientific import _cyg_band

    # RXTE Cyg X-2, Standard 1, actual averaged count Leahy powers.
    _, frequency, power, averages = _cyg_band()
    parameters = {
        "noise": _parameter(1.0, 0.01, 20.0),
        "continuum_amplitude": _parameter(0.1, 0.0001, 100.0),
        "continuum_index": _parameter(initial_index, -0.5, 10),
    }
    def mean(values):
        return values[0] + values[1] * frequency ** (-values[2])

    reference = minimize(
        lambda values: averages * np.sum(np.log(mean(values)) + power / mean(values)),
        [1.0, 0.1, 1.0], jac="cs", bounds=[(0.01, 20), (0.0001, 100), (-0.5, 10)],
        method="SLSQP", options={"ftol": 1e-11, "maxiter": 500},
    )
    assert reference.success, reference.message
    # An extreme initial slope must not force every alternate start toward the
    # same flat, bound-limited local minimum on this measured red continuum.
    result = fit_psd(frequency, power, averages, "power_law_constant", parameters, starts=3)
    assert result["convergence"]["success"] is True
    np.testing.assert_allclose(result["model_power"], mean(reference.x), rtol=1e-4)
    np.testing.assert_allclose(
        [_value(result, key) for key in parameters], reference.x, rtol=1e-4
    )
    assert result["statistics"]["log_likelihood"] == pytest.approx(
        gamma.logpdf(power, a=averages, scale=mean(reference.x) / averages).sum(), abs=1e-6
    )
    assert result["uncertainty"]["status"] == "available"
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("power_scale", [1e-4, 1, 1e6])
@pytest.mark.parametrize("initial_factor", [1e-6, 1e6])
def test_six_order_start_separation_recovers_the_same_physical_noise(power_scale, initial_factor):
    from tests.test_psd_assessment_scientific import _cyg_band

    _, frequency, power, averages = _cyg_band()
    continuum = 0.4 * frequency ** -1.2

    def score(noise):
        model = noise + continuum
        return np.sum((model - power) / model**2)

    reference = brentq(score, .01, 20, xtol=1e-13)
    noise = reference * power_scale
    parameters = {
        "noise": _parameter(noise * initial_factor, noise * 1e-12, noise * 1e12),
        "continuum_amplitude": _parameter(.4 * power_scale, 0, 100 * power_scale, fixed=True),
        "continuum_index": _parameter(1.2, 0, 4, fixed=True),
    }
    result = fit_psd(frequency, power * power_scale, averages, "power_law_constant", parameters, starts=1)
    assert result["convergence"]["success"] is True
    assert _value(result, "noise") == pytest.approx(noise, rel=1e-5)
    assert result["uncertainty"]["status"] == "available"
    model = reference + continuum
    expected_standard_error = 1 / np.sqrt(np.sum(averages * (2 * power - model) / model**3))
    assert _row(result, "noise")["standard_error"] / power_scale == pytest.approx(
        expected_standard_error, rel=1e-4
    )


def test_finite_extreme_powers_use_a_representable_constant_mean():
    frequency, measured = _measured_bins(4, 4)
    power = measured / measured.max() * 1.1e308
    assert np.sum(power / 1e308) > np.finfo(float).max / 1e308
    result = fit_psd(
        frequency,
        power,
        4,
        "constant",
        _constant_parameters(1e308, 1e300, 1.5e308),
        starts=1,
    )
    # The sum overflows even though the MLE itself is representable. Compute
    # the independent average in smaller physical units before scaling back.
    expected = np.mean(power / 1e308) * 1e308
    assert result["convergence"]["success"] is True
    assert _value(result, "noise") == pytest.approx(expected, rel=2e-15)
    np.testing.assert_allclose(result["model_power"], expected, rtol=2e-15)
    assert _row(result, "noise")["at_bound"] is False
    # The physical covariance exceeds float64; it must not become an infinite
    # published variance or prevent serialization of the valid fit estimate.
    assert result["uncertainty"]["status"] == "unavailable"
    assert result["uncertainty"]["covariance"] is None
    json.dumps(result, allow_nan=False)


def _independent_continuum_score_and_hessian(frequency, power, averages, result):
    noise = _value(result, "noise")
    amplitude = _value(result, "continuum_amplitude")
    index = _value(result, "continuum_index")
    logarithm = np.log(frequency)
    continuum_shape = frequency**-index
    mean = noise + amplitude * continuum_shape
    first = np.column_stack(
        (
            np.ones(frequency.size),
            continuum_shape,
            -amplitude * continuum_shape * logarithm,
        )
    )
    fractional_residual = (mean - power) / mean
    first_over_mean = first / mean[:, None]
    score = averages * first_over_mean.T @ fractional_residual
    hessian = (
        averages
        * first_over_mean.T
        @ ((1 - 2 * fractional_residual)[:, None] * first_over_mean)
    )
    amplitude_index_term = averages * np.sum(
        fractional_residual * (-continuum_shape * logarithm) / mean
    )
    hessian[1, 2] += amplitude_index_term
    hessian[2, 1] += amplitude_index_term
    hessian[2, 2] += averages * np.sum(
        fractional_residual * amplitude * continuum_shape * logarithm**2 / mean
    )
    return score, hessian


@pytest.mark.parametrize("averages", [1e8, 2**53 - 1])
def test_convergence_precision_uses_the_full_gamma_statistical_scale(averages):
    from tests.test_psd_assessment_scientific import _cyg_band

    _, frequency, power, _ = _cyg_band()
    # The extreme averaging values isolate numerical precision qualification
    # on the actual measured bin vector. They do not describe the observation.
    result = fit_psd(
        frequency,
        power,
        averages,
        "power_law_constant",
        _continuum_parameters(2.5, 3, 1),
        starts=1,
    )
    # The optimizer omits m because it does not change the optimum, but a
    # numerical residual tolerable at m=1e8 is tens of local standard errors
    # at m=2**53-1. Independently differentiate the physical Gamma likelihood;
    # do not use the production optimizer gradient or covariance as an oracle.
    score, hessian = _independent_continuum_score_and_hessian(
        frequency, power, averages, result
    )
    displacement = np.sqrt(score @ np.linalg.solve(hessian, score))
    precision = result["convergence"]["precision"]
    assert precision["method"] == "full_gamma_score_observed_hessian"
    assert precision["maximum_displacement"] == pytest.approx(0.1)
    assert precision["newton_displacement"] == pytest.approx(
        displacement, rel=2e-6, abs=1e-8
    )
    if averages == 1e8:
        assert displacement < 0.1
        assert result["convergence"]["success"] is True
        assert precision["status"] == "passed"
        assert result["uncertainty"]["status"] == "available"
    else:
        assert displacement > 0.1
        assert result["convergence"]["success"] is False
        assert precision["status"] == "failed"
        assert result["uncertainty"]["status"] == "unavailable"
        assert result["uncertainty"]["covariance"] is None
        assert all(row["standard_error"] is None for row in result["parameters"])
        assert any("precision" in warning.lower() for warning in result["warnings"])
    json.dumps(result, allow_nan=False)


def test_exact_analytic_constant_remains_valid_at_maximum_averaging():
    averages = 2**53 - 1
    frequency, power = _measured_bins(4, 4)
    estimate = np.mean(power / power.max()) * power.max()
    result = fit_psd(
        frequency,
        power,
        averages,
        "constant",
        _constant_parameters(),
        starts=1,
    )
    assert result["convergence"]["success"] is True
    assert result["convergence"]["precision"]["status"] == "passed"
    assert result["convergence"]["precision"]["newton_displacement"] < 1e-6
    assert _value(result, "noise") == pytest.approx(estimate, rel=2e-15)
    assert result["uncertainty"]["status"] == "available"
    assert _row(result, "noise")["standard_error"] == pytest.approx(
        estimate / np.sqrt(4 * averages), rel=1e-10
    )
    json.dumps(result, allow_nan=False)
