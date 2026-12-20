"""Independent priors, posterior, sampling and predictive-distribution oracles.

The expected distributions below are derived from the Gamma density and
explicit preset formulas. They do not compare the sampler with another
Stingray sampling adapter, or use production ESS to decide every tolerance.
"""

from copy import deepcopy
from decimal import Decimal, localcontext
from functools import lru_cache
import json
import struct

import numpy as np
import pytest
from scipy.integrate import quad
from scipy.stats import cauchy, gamma, invgamma, norm
from scipy.optimize import brentq
from stingray import AveragedPowerspectrum

from services.psd_posterior_math import (
    chain_diagnostics,
    inverse_prior_transform,
    log_prior,
    posterior_predictive,
    prior_transform,
    sample_psd_posterior,
    sampling_limits,
    validate_priors,
)
from services.psd_fit_math import FitCancelled, fit_psd
from tests.mission_rxte import reference_events


LEVELS = np.array([0.025, 0.16, 0.5, 0.84, 0.975])
DIFFICULT_LOG_PRIORS = [
    (1e12, 1e12 + 1),
    (1.0, 1.0 + 16 * np.spacing(1.0)),
    (1e-200, 1e-200 * (1 + 1e-8)),
    (1e-300, 1e300),
]


@lru_cache(maxsize=6)
def _spectrum(averages):
    """Leahy power on an integral number of complete RXTE segments."""
    raw = reference_events()
    segment = 12 if averages <= 8 else 96 / averages
    dt = 1 / (2048 if averages == 16 else 512)
    bins = round(segment / dt)
    curve = raw.to_lc(dt=dt)[: averages * bins]
    psd = AveragedPowerspectrum.from_lightcurve(
        curve, segment_size=segment, norm="leahy", silent=True
    )
    assert psd.m == averages
    edges = raw.gti[0, 0] + np.arange(averages * bins + 1) * dt
    counts = np.diff(np.searchsorted(raw.time, edges))
    np.testing.assert_array_equal(curve.counts, counts)
    fft = np.fft.rfft(counts.reshape(averages, bins))
    power = 2 * np.sum(abs(fft) ** 2, axis=0)[1:-1] / counts.sum()
    frequency = np.asarray(psd.freq)
    # The direct FFT grid can retain the native precision of the measured
    # light curve's bin width. Check every coordinate in that precision,
    # then use its nearest binary64 value for the model-facing math API.
    # The independent power and error calculations below still use the
    # actual measured event counts, never a reconstructed spectrum.
    native = frequency.dtype.type
    fundamental = native(1) / (native(bins) * native(curve.dt))
    expected_frequency = np.arange(1, bins // 2, dtype=frequency.dtype) * fundamental
    np.testing.assert_array_equal(frequency, expected_frequency)
    evaluated = frequency.astype(np.float64)
    # A reciprocal calculated directly in float64 can move a multiplied
    # frequency by one adjacent float64 value. The exact native proof above
    # is authoritative; explicitly check this separate NumPy calculation.
    binary64_grid = np.fft.rfftfreq(bins, dt)[1:-1]
    assert np.all((evaluated == binary64_grid)
                  | (evaluated == np.nextafter(binary64_grid, -np.inf))
                  | (evaluated == np.nextafter(binary64_grid, np.inf)))
    np.testing.assert_allclose(psd.power, power, rtol=0, atol=1e-12)
    np.testing.assert_allclose(
        psd.power_err, power / np.sqrt(averages), rtol=0, atol=1e-12
    )
    return evaluated, np.asarray(psd.power, dtype=float)


def _observed(averages, frequencies=(1, 2, 3, 4, 5, 6)):
    freq, power = _spectrum(averages)
    indices = np.searchsorted(freq, frequencies)
    np.testing.assert_array_equal(freq[indices], frequencies)
    return freq[indices], power[indices]


def _continuum_band():
    return _observed(8, (0.5, 1, 1.5, 2, 2.5, 3))


def _parameter(value, lower=0.01, upper=20.0, fixed=False):
    return {"value": value, "lower": lower, "upper": upper, "fixed": fixed}


def _prior(kind="log_uniform", lower=0.8, upper=6.0):
    return {"kind": kind, "lower": lower, "upper": upper}


def _constant_parameters(value=2.0):
    return {"noise": _parameter(value)}


def _invgamma_reference(power, averages, kind, lower=0.8, upper=6.0):
    shape = len(power) * averages - (kind == "uniform")
    scale = averages * np.sum(power)
    distribution = invgamma(a=shape, scale=scale)
    low, high = distribution.cdf([lower, upper])
    return distribution, low, high


def _truncated_moment(distribution, lower, upper, order):
    # Explicit numerical integration is independent of production summaries.
    normalization = distribution.cdf(upper) - distribution.cdf(lower)
    value, error = quad(
        lambda value: value**order * distribution.pdf(value),
        lower,
        upper,
        epsabs=1e-11,
        epsrel=1e-11,
    )
    assert error < 1e-8
    return value / normalization


def _batch_mcse(values, batches=20):
    """MCSE from temporal batches including ensemble cross-walker dependence."""
    values = np.asarray(values)
    steps = values.shape[0] // batches
    assert steps >= 10
    means = values[: steps * batches].reshape(batches, -1).mean(axis=1)
    return means.std(ddof=1) / np.sqrt(batches)


def _summary_row(result, name):
    return next(row for row in result["summaries"] if row["name"] == name)


def test_measured_zero_bound_priors_preserve_exact_support_under_strict_underflow():
    frequency, power = _continuum_band()
    model = "power_law_constant"
    fit = fit_psd(
        frequency, power, 8, model,
        {
            "noise": _parameter(2, 0.1, 10),
            "continuum_amplitude": _parameter(1, 0, 20),
            "continuum_index": _parameter(1, 0, 4, fixed=True),
        },
        starts=1,
    )
    assert fit["convergence"]["success"]
    parameters = fit["parameters"]
    names = ["noise", "continuum_amplitude"]
    priors = {"noise": _prior("uniform", 0.1, 10), names[1]: _prior("uniform", 0, 20)}
    original_policy = np.geterr().copy()
    with np.errstate(under="raise"):
        policy = np.geterr().copy()
        validated = validate_priors(model, parameters, priors)
        assert validated == priors
        unit = np.array([[0., 0.], [0.5, 0.5], [1., 1.]])
        physical = prior_transform(unit, validated, names)
        np.testing.assert_allclose(physical, [[0.1, 0], [5.05, 10], [10, 20]], rtol=0, atol=1e-14)
        np.testing.assert_allclose(inverse_prior_transform(physical, validated, names), unit)
        np.testing.assert_allclose(log_prior(physical, validated, names), -np.log(9.9) - np.log(20))

        for kind, law in (("truncated_normal", norm), ("truncated_cauchy", cauchy)):
            bounded = {**priors, names[1]: {
                "kind": kind, "lower": 0., "upper": 20., "location": 0., "scale": 1.,
            }}
            assert validate_priors(model, parameters, bounded) == bounded
            coordinates = np.array([[0.5, 0.1], [0.5, 0.5], [0.5, 0.9]])
            actual = prior_transform(coordinates, bounded, names)
            mass = law.cdf(20.) - law.cdf(0.)
            expected = law.ppf(law.cdf(0.) + coordinates[:, 1] * mass)
            np.testing.assert_allclose(actual[:, 1], expected, rtol=2e-13)
            np.testing.assert_allclose(inverse_prior_transform(actual, bounded, names), coordinates, atol=1e-14)
            np.testing.assert_allclose(
                log_prior(actual, bounded, names), law.logpdf(expected) - np.log(mass) - np.log(9.9), atol=1e-13,
            )

        # Consecutive positive binary64 encodings give an independent count
        # of representable interior points around the measured fit value.
        lower = next(row["value"] for row in parameters if row["name"] == names[1])
        assert lower >= 0
        bits = struct.unpack(">Q", struct.pack(">d", max(0., lower)))[0]
        for steps in (1, 2, 3):
            upper = struct.unpack(">d", struct.pack(">Q", bits + steps))[0]
            narrow = {**priors, names[1]: _prior("uniform", lower, upper)}
            if steps < 3:
                with pytest.raises(ValueError, match="finite representable interval"):
                    validate_priors(model, parameters, narrow)
            else:
                assert validate_priors(model, parameters, narrow) == narrow

        maximum = float(np.finfo(float).max)
        wide = {**priors, names[1]: _prior("uniform", 0, maximum)}
        assert validate_priors(model, parameters, wide) == wide
        unresolved = {**priors, names[1]: {
            "kind": "truncated_normal", "lower": 0., "upper": maximum,
            "location": maximum, "scale": maximum,
        }}
        # The existing spacing test refuses the largest finite location.
        with np.errstate(over="ignore"):
            with pytest.raises(ValueError, match="unresolved in floating-point coordinates"):
                validate_priors(model, parameters, unresolved)
        with pytest.raises(ValueError, match="noise prior lower bound must be positive"):
            validate_priors(model, parameters, {**priors, "noise": _prior("uniform", 0, 10)})
        with pytest.raises(ValueError, match="log-uniform prior requires positive log support"):
            validate_priors(model, parameters, {**priors, names[1]: _prior("log_uniform", 0, 20)})
        assert np.geterr() == policy
    assert np.geterr() == original_policy


@pytest.mark.parametrize("kind", ["uniform", "log_uniform"])
def test_prior_cdf_coordinates_have_the_normalized_physical_jacobian(kind):
    priors = {"noise": _prior(kind, 0.25, 20.0)}
    for unit in (0.05, 0.3, 0.75, 0.95):
        physical = prior_transform(np.array([unit]), priors, ["noise"])
        expected = (
            0.25 + (20 - 0.25) * unit
            if kind == "uniform"
            else 0.25 * (20 / 0.25) ** unit
        )
        assert physical[0] == pytest.approx(expected, rel=2e-14)
        restored = inverse_prior_transform(physical, priors, ["noise"])
        assert restored[0] == pytest.approx(unit, rel=2e-13, abs=2e-14)
        step = 1e-6
        derivative = (
            prior_transform(np.array([unit + step]), priors, ["noise"])[0]
            - prior_transform(np.array([unit - step]), priors, ["noise"])[0]
        ) / (2 * step)
        # A uniform unit-coordinate density must map to the declared physical
        # prior; omitting or duplicating this Jacobian changes the posterior.
        assert log_prior(physical, priors, ["noise"]) + np.log(
            derivative
        ) == pytest.approx(0.0, abs=2e-9)


def test_prior_transform_obeys_explicit_parameter_order_and_physical_units():
    priors = {
        "continuum_amplitude": _prior("log_uniform", 0.1, 30),
        "noise": _prior("uniform", 0.5, 5),
    }
    order = ["noise", "continuum_amplitude"]
    coordinate = np.array([0.2, 0.7])
    physical = prior_transform(coordinate, priors, order)
    np.testing.assert_allclose(physical, [1.4, 0.1 * 300**0.7], rtol=1e-14)
    scaled_priors = {
        key: {**value, "lower": value["lower"] * 1e6, "upper": value["upper"] * 1e6}
        for key, value in priors.items()
    }
    np.testing.assert_allclose(
        prior_transform(coordinate, scaled_priors, order), physical * 1e6, rtol=2e-14
    )
    assert log_prior(physical * 1e6, scaled_priors, order) - log_prior(
        physical, priors, order
    ) == pytest.approx(-2 * np.log(1e6), abs=2e-12)


@pytest.mark.parametrize("lower,upper", DIFFICULT_LOG_PRIORS)
def test_log_uniform_density_stays_normalized_for_narrow_or_huge_intervals(
    lower, upper
):
    prior = {"noise": _prior("log_uniform", lower, upper)}
    validate_priors(
        "constant",
        {"noise": _parameter(lower + (upper - lower) / 2, lower, upper)},
        prior,
    )
    with localcontext() as context:
        context.prec = 100
        low = Decimal.from_float(lower)
        high = Decimal.from_float(upper)
        log_width = (high / low).ln()
        for fraction in (0.125, 0.5, 0.875):
            # The high-precision oracle is independent of the float64 log1p
            # and inverse-CDF algorithms used by the production implementation.
            value = float(low * (Decimal.from_float(fraction) * log_width).exp())
            expected = -Decimal.from_float(value).ln() - log_width.ln()
            assert log_prior([value], prior, ["noise"]) == pytest.approx(
                float(expected), rel=2e-14, abs=3e-13
            )
        nodes, weights = np.polynomial.legendre.leggauss(32)
        # Integrate in logarithmic coordinates across wide support, avoiding
        # overflow of upper/lower and poor physical-space quadrature coverage.
        density = []
        for coordinate in (nodes + 1) / 2:
            value = float(
                low * (Decimal.from_float(float(coordinate)) * log_width).exp()
            )
            density.append(
                np.exp(
                    log_prior([value], prior, ["noise"])
                    + np.log(value)
                    + float(log_width.ln())
                )
            )
        assert np.dot(weights / 2, density) == pytest.approx(1.0, rel=2e-12)


@pytest.mark.parametrize("lower,upper", DIFFICULT_LOG_PRIORS)
def test_log_uniform_cdf_and_inverse_match_high_precision_on_difficult_support(
    lower, upper
):
    priors = {"noise": _prior("log_uniform", lower, upper)}
    with localcontext() as context:
        context.prec = 100
        low = Decimal.from_float(lower)
        high = Decimal.from_float(upper)
        log_width = (high / low).ln()
        for coordinate in (0.05, 0.25, 0.5, 0.9):
            expected = float(low * (Decimal.from_float(coordinate) * log_width).exp())
            actual = prior_transform([coordinate], priors, ["noise"])[0]
            if upper < 2 * lower:
                # For an interval just a few representable values wide, the
                # relevant accuracy is physical ULPs, not relative error in x.
                assert abs(actual - expected) <= 2 * np.spacing(expected)
            else:
                assert actual == pytest.approx(expected, rel=4e-13)
            assert lower <= actual <= upper
            expected_coordinate = (
                Decimal.from_float(float(actual)) / low
            ).ln() / log_width
            restored = inverse_prior_transform([actual], priors, ["noise"])[0]
            assert restored == pytest.approx(float(expected_coordinate), abs=3e-14)


@pytest.mark.parametrize("kind", ["uniform", "log_uniform"])
@pytest.mark.parametrize("value", [0.1, 6.1])
def test_prior_density_has_no_mass_outside_its_declared_support(kind, value):
    assert np.isneginf(log_prior([value], {"noise": _prior(kind)}, ["noise"]))


@pytest.mark.parametrize("value", [np.nan, np.inf, -np.inf, True, "2"])
def test_nonnumeric_or_nonfinite_prior_coordinates_are_refused(value):
    with pytest.raises((TypeError, ValueError)):
        log_prior([value], {"noise": _prior()}, ["noise"])


@pytest.mark.parametrize(
    "prior",
    [
        {"kind": "normal", "lower": 0.8, "upper": 6},
        _prior(lower=2, upper=2),
        _prior(lower=3, upper=2),
        _prior(lower=np.nan),
        _prior(upper=np.inf),
        _prior(lower=0),
        _prior(lower=-1),
        _prior(lower=True),
        _prior(upper="6"),
    ],
)
def test_invalid_or_improper_prior_definitions_are_refused(prior):
    with pytest.raises((TypeError, ValueError)):
        validate_priors("constant", _constant_parameters(), {"noise": prior})


@pytest.mark.parametrize("priors", [{}, {"noise": _prior(), "extra": _prior()}])
def test_prior_keys_must_exactly_match_free_parameters(priors):
    with pytest.raises(ValueError):
        validate_priors("constant", _constant_parameters(), priors)


def test_fixed_parameters_do_not_acquire_an_accidental_prior():
    parameters = {
        "noise": _parameter(2),
        "continuum_amplitude": _parameter(1.0, fixed=True),
        "continuum_index": _parameter(1.0, lower=0, upper=4, fixed=True),
    }
    with pytest.raises(ValueError):
        validate_priors(
            "power_law_constant",
            parameters,
            {"noise": _prior(), "continuum_amplitude": _prior()},
        )


@pytest.fixture(
    scope="module",
    params=[("uniform", 1), ("log_uniform", 1), ("uniform", 8), ("log_uniform", 8)],
)
def constant_posterior(request):
    kind, averages = request.param
    result = sample_psd_posterior(
        *_observed(averages),
        averages,
        "constant",
        _constant_parameters(),
        {"noise": _prior(kind)},
        walkers=16,
        warmup_steps=500,
        sample_steps=3000,
        seed=4108 + averages,
        predictive_draws=512,
    )
    return result, kind, averages


def test_constant_samples_follow_independently_normalized_posterior(constant_posterior):
    result, kind, averages = constant_posterior
    chain = np.asarray(result["chain"])
    assert chain.shape == (3000, 16, 1)
    values = chain[:, :, 0]
    assert np.all((values > 0.8) & (values < 6))
    distribution, lower_cdf, upper_cdf = _invgamma_reference(
        _observed(averages)[1], averages, kind
    )
    expected_quantiles = distribution.ppf(lower_cdf + LEVELS * (upper_cdf - lower_cdf))
    for probability, quantile in zip(LEVELS, expected_quantiles):
        indicators = values <= quantile
        tolerance = max(0.015, 5 * _batch_mcse(indicators))
        assert abs(indicators.mean() - probability) < tolerance
    expected_mean = _truncated_moment(distribution, 0.8, 6, 1)
    expected_variance = _truncated_moment(distribution, 0.8, 6, 2) - expected_mean**2
    assert abs(values.mean() - expected_mean) < max(
        0.04 * np.sqrt(expected_variance), 5 * _batch_mcse(values)
    )
    assert values.std() == pytest.approx(np.sqrt(expected_variance), rel=0.065)


def test_saved_sample_densities_use_physical_prior_and_full_gamma(constant_posterior):
    result, kind, averages = constant_posterior
    chain = np.asarray(result["chain"])
    for step, walker in ((0, 0), (100, 3), (900, 7), (2999, 15)):
        noise = chain[step, walker, 0]
        likelihood = gamma.logpdf(
            _observed(averages)[1], a=averages, scale=noise / averages
        ).sum()
        prior = (
            -np.log(6 - 0.8)
            if kind == "uniform"
            else -np.log(noise) - np.log(np.log(6 / 0.8))
        )
        assert np.asarray(result["log_likelihood"])[step, walker] == pytest.approx(
            likelihood, rel=3e-12, abs=3e-11
        )
        assert np.asarray(result["log_prior"])[step, walker] == pytest.approx(
            prior, rel=2e-13, abs=2e-13
        )
        assert np.asarray(result["log_posterior"])[step, walker] == pytest.approx(
            likelihood + prior, rel=3e-12, abs=3e-11
        )


def test_summaries_are_exact_functions_of_all_retained_physical_samples(
    constant_posterior,
):
    result, _, _ = constant_posterior
    values = np.asarray(result["chain"])[:, :, 0].reshape(-1)
    row = _summary_row(result, "noise")
    assert row["mean"] == pytest.approx(values.mean(), rel=2e-13)
    assert row["sd"] == pytest.approx(values.std(ddof=1), rel=2e-13)
    np.testing.assert_allclose(
        [row[key] for key in ("q025", "q16", "q50", "q84", "q975")],
        np.quantile(values, LEVELS),
        rtol=2e-13,
    )


@pytest.fixture(scope="module")
def correlated_posterior():
    frequency, power = _continuum_band()
    parameters = {
        "noise": _parameter(2.0, 0.1, 10),
        "continuum_amplitude": _parameter(1.0, 0, 20),
        "continuum_index": _parameter(1.0, 0, 4, fixed=True),
    }
    priors = {
        "noise": _prior("uniform", 0.5, 4),
        "continuum_amplitude": _prior("log_uniform", 0.1, 3),
    }
    return sample_psd_posterior(
        frequency,
        power,
        8,
        "power_law_constant",
        parameters,
        priors,
        walkers=24,
        warmup_steps=600,
        sample_steps=4000,
        seed=3185,
        predictive_draws=64,
    )


def _quadrature_continuum_moments(nodes):
    # Physical-coordinate tensor Gauss-Legendre integration. The model and
    # normalized Gamma density are written independently of production code.
    coordinates, weights = np.polynomial.legendre.leggauss(nodes)
    noise = 0.5 + (coordinates + 1) * (4 - 0.5) / 2
    amplitude = 0.1 + (coordinates + 1) * (3 - 0.1) / 2
    noise_grid, amplitude_grid = np.meshgrid(noise, amplitude, indexing="ij")
    frequency, observed = _continuum_band()
    model = noise_grid[:, :, None] + amplitude_grid[:, :, None] / frequency
    density = gamma.logpdf(observed, a=8, scale=model / 8).sum(axis=2)
    density -= np.log(amplitude_grid) + np.log(np.log(3 / 0.1))
    density -= np.log(4 - 0.5)
    density = np.exp(density - density.max())
    measure = weights[:, None] * weights[None, :] * density
    measure /= measure.sum()
    means = np.array([(measure * noise_grid).sum(), (measure * amplitude_grid).sum()])
    centered = np.stack([noise_grid - means[0], amplitude_grid - means[1]], axis=-1)
    covariance = np.einsum("ij,ijk,ijl->kl", measure, centered, centered)
    return means, covariance


def test_correlated_two_parameter_posterior_matches_independent_quadrature(
    correlated_posterior,
):
    mean, covariance = _quadrature_continuum_moments(64)
    refined_mean, refined_covariance = _quadrature_continuum_moments(96)
    np.testing.assert_allclose(mean, refined_mean, rtol=2e-10, atol=2e-12)
    np.testing.assert_allclose(covariance, refined_covariance, rtol=2e-10, atol=2e-12)
    chain = np.asarray(correlated_posterior["chain"])
    assert chain.shape == (4000, 24, 2)
    flat = chain.reshape(-1, 2)
    for index in range(2):
        tolerance = max(
            0.06 * np.sqrt(covariance[index, index]),
            5 * _batch_mcse(chain[:, :, index]),
        )
        assert abs(flat[:, index].mean() - mean[index]) < tolerance
    np.testing.assert_allclose(
        np.cov(flat, rowvar=False), covariance, rtol=0.12, atol=0.007
    )
    assert np.corrcoef(flat, rowvar=False)[0, 1] < -0.4


def test_fixed_model_parameter_does_not_enter_chain_or_density_dimension(
    correlated_posterior,
):
    result = correlated_posterior
    assert result["parameter_order"] == ["noise", "continuum_amplitude"]
    chain = np.asarray(result["chain"])
    for step, walker in ((0, 0), (250, 12), (3999, 23)):
        noise, amplitude = chain[step, walker]
        frequency, power = _continuum_band()
        expected = gamma.logpdf(
            power, a=8, scale=(noise + amplitude / frequency) / 8
        ).sum()
        assert np.asarray(result["log_likelihood"])[step, walker] == pytest.approx(
            expected, abs=3e-11
        )


@pytest.mark.parametrize("averages", [1, 8, 64])
def test_predictive_band_contains_observation_scatter_not_only_model_uncertainty(
    averages,
):
    frequency, power = (x[:256] for x in _spectrum(averages))
    sampled = sample_psd_posterior(
        frequency,
        power,
        averages,
        "constant",
        _constant_parameters(),
        {"noise": _prior()},
        walkers=8,
        warmup_steps=40,
        sample_steps=200,
        seed=4387,
        predictive_draws=512,
    )
    result = sampled["predictive"]
    levels = np.asarray(result["levels"])
    mean_band = np.asarray(result["mean_model_quantiles"])
    observed_band = np.asarray(result["observed_power_quantiles"])
    assert mean_band.shape == observed_band.shape == (len(levels), len(frequency))
    selected = sampled["chain"].ravel()[result["draw_indices"]]
    np.testing.assert_array_equal(
        mean_band,
        np.broadcast_to(np.quantile(selected, levels)[:, None], mean_band.shape),
    )
    # Invert the equally weighted mixture of the conditional Gamma CDFs.
    expected = [
        brentq(
            lambda p: gamma.cdf(p, averages, scale=selected / averages).mean() - level,
            0,
            selected.max() * gamma.ppf(0.99999, averages) / averages,
        )
        for level in levels
    ]
    np.testing.assert_allclose(
        observed_band.mean(axis=1), expected, rtol=0.04, atol=0.015
    )
    assert np.all(observed_band[0] < mean_band[0])
    assert np.all(observed_band[-1] > mean_band[-1])


def test_predictive_model_bands_reproduce_declared_posterior_draw_indices(
    constant_posterior,
):
    result, _, averages = constant_posterior
    predictive = posterior_predictive(
        _spectrum(averages)[0][:32],
        "constant",
        _constant_parameters(),
        ["noise"],
        np.asarray(result["chain"]),
        averages,
        draws=512,
        seed=714,
    )
    flattened = np.asarray(result["chain"]).reshape(-1, 1)
    selected = flattened[np.asarray(predictive["draw_indices"]), 0]
    expected = np.quantile(selected, predictive["levels"])
    np.testing.assert_allclose(
        predictive["mean_model_quantiles"],
        np.broadcast_to(expected[:, None], (len(expected), 32)),
        rtol=2e-13,
        atol=2e-13,
    )


def test_truncated_posterior_predictive_cdf_matches_independent_gamma_mixture(
    constant_posterior,
):
    result, kind, averages = constant_posterior
    # Averaging conditional CDFs across bins reduces observation-draw noise.
    predictive = posterior_predictive(
        _spectrum(averages)[0][:128],
        "constant",
        _constant_parameters(),
        ["noise"],
        np.asarray(result["chain"]),
        averages,
        draws=512,
        seed=191,
    )
    distribution, low, high = _invgamma_reference(
        _observed(averages)[1], averages, kind
    )
    normalization = high - low
    for probability, row in zip(
        predictive["levels"], predictive["observed_power_quantiles"]
    ):
        implied_cdf = []
        for value in np.asarray(row)[::8]:
            cdf, error = quad(
                lambda noise: (
                    gamma.cdf(value, a=averages, scale=noise / averages)
                    * distribution.pdf(noise)
                ),
                0.8,
                6,
                epsabs=1e-9,
                epsrel=1e-9,
            )
            assert error < 1e-7
            implied_cdf.append(cdf / normalization)
        assert np.mean(implied_cdf) == pytest.approx(probability, abs=0.055)


def test_measured_chain_autocorrelation_and_effective_sample_scale(
    correlated_posterior,
):
    # Evaluate each walker's autocovariance directly in the time domain,
    # then apply the five-autocorrelation-time window to their average.
    chain = correlated_posterior["chain"][:, :, 0]
    centered = chain - chain.mean(axis=0)
    norm = np.sum(centered**2, axis=0)
    tau = 1.0
    for lag in range(1, len(chain)):
        cov = np.sum(centered[lag:] * centered[:-lag], axis=0)
        tau += 2 * np.mean(cov / norm)
        if lag >= 5 * tau:
            break
    assert 1 < tau < len(chain) / 50
    row = correlated_posterior["diagnostics"]["per_parameter"][0]
    assert row["autocorrelation_time"] == pytest.approx(tau, rel=2e-12)
    assert row["effective_sample_size"] == pytest.approx(chain.size / tau, rel=2e-12)
    assert row["mcse_mean"] == pytest.approx(
        chain.std(ddof=1) / np.sqrt(chain.size / tau), rel=2e-12
    )


def test_walkers_with_different_frozen_positions_do_not_masquerade_as_mixing(
    correlated_posterior,
):
    # A run of rejected proposals leaves the physical positions unchanged.
    # Take a shared interval of real stalled walkers and keep the original steps.
    chain = correlated_posterior["chain"]
    for start in range(len(chain) - 5):
        block = chain[start : start + 6]
        held = np.all(block[1:] == block[:-1], axis=(0, 2))
        if held.sum() >= 2:
            break
    assert held.sum() >= 2
    frozen = block[:, held]
    assert np.ptp(frozen[0, :, 0]) > 0
    acceptance = np.any(frozen[1:] != frozen[:-1], axis=2).mean(axis=0)
    result = chain_diagnostics(
        frozen, correlated_posterior["parameter_order"], acceptance
    )
    assert result["reliable"] is False
    assert result["status"] == "insufficient"
    for row in result["per_parameter"]:
        assert row["autocorrelation_time"] is None
        assert row["stuck_walker_fraction"] == 1
    assert result["warnings"]


def test_short_chains_retain_an_explicit_insufficient_sampling_qualification():
    product = sample_psd_posterior(
        *_observed(2),
        2,
        "constant",
        _constant_parameters(),
        {"noise": _prior()},
        walkers=12,
        warmup_steps=20,
        sample_steps=20,
        seed=81,
        predictive_draws=16,
    )
    result = product["diagnostics"]
    assert result["reliable"] is False
    assert result["status"] == "insufficient"
    assert result["warnings"]
    assert result.get("rhat") is None


def test_explicit_prior_can_extend_beyond_the_old_optimizer_interval():
    parameters = {"noise": _parameter(2.0, lower=1.99, upper=2.01)}
    priors = {"noise": _prior("log_uniform", 0.8, 6.0)}
    result = sample_psd_posterior(
        *_observed(1),
        1,
        "constant",
        parameters,
        priors,
        walkers=12,
        warmup_steps=300,
        sample_steps=1000,
        seed=1044,
        predictive_draws=16,
    )
    values = np.asarray(result["chain"])[:, :, 0]
    assert np.mean((values < 1.99) | (values > 2.01)) > 0.95
    assert result["parameters"][0]["lower"] == 1.99
    assert result["parameters"][0]["upper"] == 2.01
    assert result["priors"]["noise"] == priors["noise"]


@pytest.fixture(scope="module")
def repeated_seed_runs():
    frequency, power = _observed(2)
    frequency.flags.writeable = False
    power.flags.writeable = False
    parameters = _constant_parameters()
    priors = {"noise": _prior()}
    before_parameters = deepcopy(parameters)
    before_priors = deepcopy(priors)
    global_before = np.random.get_state()
    results = [
        sample_psd_posterior(
            frequency,
            power,
            2,
            "constant",
            parameters,
            priors,
            walkers=8,
            warmup_steps=40,
            sample_steps=200,
            seed=31519,
            predictive_draws=draws,
        )
        for draws in (16, 128)
    ]
    return {
        "results": results,
        "frequency": frequency,
        "power": power,
        "parameters": parameters,
        "priors": priors,
        "before_parameters": before_parameters,
        "before_priors": before_priors,
        "global_before": global_before,
        "global_after": np.random.get_state(),
    }


def test_seeded_sampling_does_not_depend_on_predictive_plot_draw_count(
    repeated_seed_runs,
):
    first, second = repeated_seed_runs["results"]
    for key in ("chain", "log_likelihood", "log_prior", "log_posterior"):
        np.testing.assert_array_equal(first[key], second[key])
    assert first["rng"]["initial_state"] == second["rng"]["initial_state"]
    assert first["rng"]["final_state"] == second["rng"]["final_state"]
    json.dumps(first["rng"], allow_nan=False)


def test_sampling_preserves_inputs_and_global_numpy_rng_state(repeated_seed_runs):
    before, after = (
        repeated_seed_runs["global_before"],
        repeated_seed_runs["global_after"],
    )
    assert before[0] == after[0]
    np.testing.assert_array_equal(before[1], after[1])
    assert before[2:] == after[2:]
    frequency, power = _observed(2)
    np.testing.assert_array_equal(repeated_seed_runs["power"], power)
    np.testing.assert_array_equal(repeated_seed_runs["frequency"], frequency)
    assert not repeated_seed_runs["power"].flags.writeable
    assert not repeated_seed_runs["frequency"].flags.writeable
    assert repeated_seed_runs["parameters"] == repeated_seed_runs["before_parameters"]
    assert repeated_seed_runs["priors"] == repeated_seed_runs["before_priors"]


@pytest.mark.parametrize("scale", [1e-5, 1e5])
def test_power_units_preserve_posterior_distribution_and_density_jacobian(scale):
    arguments = dict(
        walkers=8, warmup_steps=40, sample_steps=200, seed=1956, predictive_draws=16
    )
    frequency, power = _observed(2)
    original = sample_psd_posterior(
        frequency,
        power,
        2,
        "constant",
        _constant_parameters(),
        {"noise": _prior()},
        **arguments,
    )
    changed = sample_psd_posterior(
        frequency,
        power * scale,
        2,
        "constant",
        {"noise": _parameter(2 * scale, 0.01 * scale, 20 * scale)},
        {"noise": _prior(lower=0.8 * scale, upper=6 * scale)},
        **arguments,
    )
    original_values = np.asarray(original["chain"])[:, :, 0]
    physical_values = np.asarray(changed["chain"])[:, :, 0]
    restored_values = physical_values / scale
    # Roundoff in logarithmic coordinates can grow along a seeded trajectory;
    # unit changes need preserve the distribution, not every MCMC proposal.
    uncertainty = np.hypot(_batch_mcse(original_values), _batch_mcse(restored_values))
    assert abs(original_values.mean() - restored_values.mean()) < max(
        0.02 * original_values.std(), 5 * uncertainty
    )
    assert restored_values.std() == pytest.approx(original_values.std(), rel=0.05)
    # Check the exact physical-density Jacobian at the SAME parameter values,
    # independently of whether the two floating-point trajectories diverged.
    reference_likelihood = gamma.logpdf(
        power, a=2, scale=restored_values[:, :, None] / 2
    ).sum(axis=2)
    reference_prior = -np.log(restored_values) - np.log(np.log(6 / 0.8))
    np.testing.assert_allclose(
        np.asarray(changed["log_likelihood"]) - reference_likelihood,
        -len(power) * np.log(scale),
        rtol=2e-12,
        atol=2e-10,
    )
    np.testing.assert_allclose(
        np.asarray(changed["log_prior"]) - reference_prior,
        -np.log(scale),
        rtol=2e-12,
        atol=2e-10,
    )
    np.testing.assert_allclose(
        np.asarray(changed["log_posterior"]) - reference_likelihood - reference_prior,
        -(len(power) + 1) * np.log(scale),
        rtol=2e-12,
        atol=2e-10,
    )


def test_cooperative_cancellation_after_sampling_starts_cannot_return_a_product():
    sampling_started = False
    progress = []

    def emit(kind, value):
        nonlocal sampling_started
        if kind == "progress":
            progress.append(value)
            sampling_started |= value[1].startswith("Sampling:")

    with pytest.raises(FitCancelled):
        sample_psd_posterior(
            *_observed(2),
            2,
            "constant",
            _constant_parameters(),
            {"noise": _prior()},
            walkers=8,
            warmup_steps=20,
            sample_steps=200,
            seed=517,
            predictive_draws=16,
            should_cancel=lambda: sampling_started,
            emit=emit,
        )
    assert sampling_started
    assert [item[0] for item in progress] == sorted(item[0] for item in progress)


@pytest.mark.parametrize("averages", [0, -1, np.nan, np.inf, True, 1 + 1j])
def test_invalid_averaging_metadata_cannot_enter_posterior_sampling(averages):
    with pytest.raises((TypeError, ValueError)):
        sample_psd_posterior(
            *_observed(2),
            averages,
            "constant",
            _constant_parameters(),
            {"noise": _prior()},
            walkers=8,
            warmup_steps=20,
            sample_steps=20,
            seed=6,
            predictive_draws=16,
        )


@pytest.mark.parametrize("damage", ["complex", "nan", "duplicate", "zero"])
def test_invalid_frequency_geometry_is_not_silently_repaired(damage):
    frequency, power = _observed(2)
    if damage == "complex":
        frequency = frequency.astype(complex) + 0.1j
    elif damage == "nan":
        frequency[4] = np.nan
    elif damage == "duplicate":
        frequency[3] = frequency[2]
    else:
        frequency[0] = 0
    with pytest.raises((TypeError, ValueError)):
        sample_psd_posterior(
            frequency,
            power,
            2,
            "constant",
            _constant_parameters(),
            {"noise": _prior()},
            walkers=8,
            warmup_steps=20,
            sample_steps=20,
            seed=6,
            predictive_draws=16,
        )


@pytest.mark.parametrize("damage", ["complex", "zero", "negative", "infinite"])
def test_invalid_powers_are_not_discarded_or_gaussianized(damage):
    frequency, power = _observed(2)
    if damage == "complex":
        power = power.astype(complex) + 0.1j
    elif damage == "zero":
        power.fill(0)
    elif damage == "negative":
        power *= -1
    else:
        power[2] = np.inf
    with pytest.raises((TypeError, ValueError)):
        sample_psd_posterior(
            frequency,
            power,
            2,
            "constant",
            _constant_parameters(),
            {"noise": _prior()},
            walkers=8,
            warmup_steps=20,
            sample_steps=20,
            seed=6,
            predictive_draws=16,
        )


def test_fully_fixed_model_is_not_presented_as_an_mcmc_run():
    with pytest.raises(ValueError, match="free parameter"):
        sample_psd_posterior(
            *_observed(2),
            2,
            "constant",
            {"noise": _parameter(2, fixed=True)},
            {},
            walkers=8,
            warmup_steps=20,
            sample_steps=20,
            seed=6,
            predictive_draws=16,
        )


def test_sampling_limits_account_for_every_retained_warmup_and_density_cell():
    limits = sampling_limits(123, 3, 12, 100, 500)
    assert limits["retained_draws"] == 12 * 500
    assert limits["total_draws"] == 12 * (100 + 500)
    assert limits["stored_parameter_cells"] == (3 + 3) * 12 * 500
    assert limits["total_parameter_cells"] == (3 + 3) * 12 * (100 + 500)
    assert limits["likelihood_bin_work"] == 123 * 12 * (100 + 500)
    assert limits["thin_by"] == 1
    assert limits["warmup_stored"] is False


@pytest.mark.parametrize(
    "arguments",
    [
        (6, 1, 3, 20, 20),
        (6, 6, 10, 20, 20),
        (6, 1, 8, 0, 20),
        (6, 1, 8, 20, 0),
        (6, 1, 128, 10000, 20000),
        (100000, 1, 8, 10000, 20000),
        (100001, 1, 8, 20, 20),
        (6, 1, True, 20, 20),
    ],
)
def test_invalid_or_excessive_sampling_work_is_refused_before_allocation(arguments):
    with pytest.raises((TypeError, ValueError)):
        sampling_limits(*arguments)


def test_six_parameter_lorentzian_run_keeps_physical_density_and_short_chain_warning():
    frequency, power = (x[2:84] for x in _spectrum(4))
    initial = {
        "noise": 2.0,
        "continuum_amplitude": 1.0,
        "continuum_index": 1.0,
        "lorentzian_amplitude": 3.0,
        "lorentzian_frequency": 3.0,
        "lorentzian_fwhm": 0.4,
    }
    parameters = {
        key: _parameter(
            value, lower=0.01 if key in {"noise", "lorentzian_fwhm"} else 0.0, upper=30
        )
        for key, value in initial.items()
    }
    priors = {
        "noise": _prior("uniform", 0.2, 10),
        "continuum_amplitude": _prior("log_uniform", 0.05, 10),
        "continuum_index": _prior("uniform", 0, 3),
        "lorentzian_amplitude": _prior("log_uniform", 0.05, 20),
        "lorentzian_frequency": _prior("uniform", 2, 4),
        "lorentzian_fwhm": _prior("log_uniform", 0.05, 2),
    }
    result = sample_psd_posterior(
        frequency,
        power,
        4,
        "power_law_lorentzian_constant",
        parameters,
        priors,
        walkers=16,
        warmup_steps=20,
        sample_steps=40,
        seed=1396,
        predictive_draws=16,
    )
    assert result["parameter_order"] == list(initial)
    chain = np.asarray(result["chain"])
    assert chain.shape == (40, 16, 6)
    assert result["diagnostics"]["reliable"] is False
    assert result["diagnostics"]["status"] == "insufficient"
    assert result["warnings"]
    for step, walker in ((0, 0), (20, 7), (39, 15)):
        noise, amplitude, index, height, centroid, width = chain[step, walker]
        model = (
            noise
            + amplitude * frequency ** (-index)
            + height / (1 + 4 * ((frequency - centroid) / width) ** 2)
        )
        expected_likelihood = gamma.logpdf(power, a=4, scale=model / 4).sum()
        expected_prior = 0.0
        for value, prior in zip(chain[step, walker], priors.values()):
            expected_prior -= (
                np.log(prior["upper"] - prior["lower"])
                if prior["kind"] == "uniform"
                else np.log(value) + np.log(np.log(prior["upper"] / prior["lower"]))
            )
        assert np.asarray(result["log_likelihood"])[step, walker] == pytest.approx(
            expected_likelihood, abs=1e-10
        )
        assert np.asarray(result["log_prior"])[step, walker] == pytest.approx(
            expected_prior, abs=1e-12
        )
        assert np.asarray(result["log_posterior"])[step, walker] == pytest.approx(
            expected_likelihood + expected_prior, abs=1e-10
        )


def test_predictive_tiles_preserve_every_frequency_and_its_physical_model():
    frequency, power = (x[:4097] for x in _spectrum(16))
    parameters = {
        "noise": _parameter(2.0),
        "continuum_amplitude": _parameter(0.5),
        "continuum_index": _parameter(1.0, fixed=True),
    }
    sampled = sample_psd_posterior(
        frequency,
        power,
        16,
        "power_law_constant",
        parameters,
        {"noise": _prior(), "continuum_amplitude": _prior("uniform", 0.01, 10)},
        walkers=8,
        warmup_steps=40,
        sample_steps=100,
        seed=1356,
        predictive_draws=16,
    )
    chain = sampled["chain"]
    result = posterior_predictive(
        frequency,
        "power_law_constant",
        parameters,
        ["noise", "continuum_amplitude"],
        chain,
        16,
        draws=512,
        seed=1356,
    )
    model_band = np.asarray(result["mean_model_quantiles"])
    observed_band = np.asarray(result["observed_power_quantiles"])
    assert model_band.shape == observed_band.shape == (5, 4097)
    selected = chain.reshape(-1, 2)[np.asarray(result["draw_indices"])]
    for index in (0, 63, 128, 1024, 4096):
        values = selected[:, 0] + selected[:, 1] / frequency[index]
        np.testing.assert_allclose(
            model_band[:, index], np.quantile(values, result["levels"]), rtol=2e-13
        )
    assert np.isfinite(observed_band).all()
    assert np.all(observed_band > 0)
