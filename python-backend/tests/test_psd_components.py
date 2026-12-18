"""Independent function, finite-difference and recovery checks for component fits."""

import numpy as np
import pytest
from scipy.stats import gamma

from services import psd_fit_math as fit


def truth(model):
    _, family, count = model.split("_")
    values = {"noise": 1.4}
    if family != "flat":
        values.update(continuum_amplitude=2.3, continuum_index=0.7)
    if family == "bend":
        values.update(bend_frequency=1.6, steepening=1.8)
    if family == "cutoff":
        values.update(cutoff_frequency=3.5)
    for i in range(1, int(count) + 1):
        key = "lorentzian" if i == 1 else f"lorentzian_{i}"
        values.update(
            {
                key + "_amplitude": 3.2 / i,
                key + "_frequency": 2.0 * i,
                key + "_fwhm": 0.5 + i / 10,
            }
        )
    return values


def oracle(f, model, values):
    _, family, count = model.split("_")
    total = np.full_like(f, values["noise"])
    if family != "flat":
        base = values["continuum_amplitude"] * f ** (-values["continuum_index"])
        if family == "bend":
            b = values["bend_frequency"]
            base *= ((1 + 1 / b) / (1 + f / b)) ** values["steepening"]
        if family == "cutoff":
            base *= np.exp(-f / values["cutoff_frequency"])
        total += base
    for i in range(1, int(count) + 1):
        key = "lorentzian" if i == 1 else f"lorentzian_{i}"
        scale = (values[key + "_fwhm"] / 2) ** 2
        total += (
            values[key + "_amplitude"]
            * scale
            / ((f - values[key + "_frequency"]) ** 2 + scale)
        )
    return total


@pytest.mark.parametrize(
    "model",
    [
        "components_flat_1",
        "components_power_2",
        "components_bend_4",
        "components_cutoff_2",
        "components_bend_0",
    ],
)
def test_mean_and_both_derivative_orders_against_independent_formulas(model):
    f = np.geomspace(0.1, 10, 53)
    v = truth(model)
    names = list(v)
    y = oracle(f, model, v)
    np.testing.assert_allclose(fit.evaluate_model(f, model, v), y, rtol=2e-14)
    mean, first, second = fit._derivatives(f, model, v, names, second=True)
    np.testing.assert_allclose(mean, y, rtol=2e-14)
    step = 1e-5
    for column, name in enumerate(names):
        vp, vm = dict(v), dict(v)
        vp[name] += step
        vm[name] -= step
        expected = (oracle(f, model, vp) - oracle(f, model, vm)) / (2 * step)
        np.testing.assert_allclose(first[:, column], expected, atol=2e-8, rtol=1e-7)
        jac = (
            fit._derivatives(f, model, vp, names)[1]
            - fit._derivatives(f, model, vm, names)[1]
        ) / (2 * step)
        for i, peer in enumerate(names):
            actual = second.get((name, peer), second.get((peer, name), 0))
            np.testing.assert_allclose(jac[:, i], actual, atol=1e-7, rtol=2e-6)


def parameters(model):
    result = {}
    for key, value in truth(model).items():
        result[key] = dict(
            value=value, lower=value * 0.4, upper=value * 1.6, fixed=False
        )
    return result


@pytest.mark.parametrize(
    "model", ["components_flat_2", "components_cutoff_2", "components_bend_2"]
)
def test_two_peaks_recover_centroids_and_normalized_gamma_density(model):
    f = np.linspace(0.1, 9, 512)
    mean = oracle(f, model, truth(model))
    params = parameters(model)
    params["lorentzian_frequency"]["value"] = 1.9
    params["lorentzian_2_frequency"]["value"] = 4.12
    params["lorentzian_2_amplitude"]["value"] = 1.8
    fit_result = fit.fit_psd(f, mean, 32, model, params, starts=3)
    assert fit_result["convergence"]["success"], fit_result["convergence"]
    np.testing.assert_allclose(fit_result["model_power"], mean, rtol=5e-5)
    for item in fit_result["parameters"]:
        assert item["value"] == pytest.approx(truth(model)[item["name"]], rel=0.002)
    ll = np.sum(gamma.logpdf(mean, 32, scale=np.array(fit_result["model_power"]) / 32))
    assert fit_result["statistics"]["log_likelihood"] == pytest.approx(ll, abs=1e-9)
    assert fit_result["uncertainty"]["status"] == "available"


def test_repeated_peak_is_unidentified_and_width_domain_is_strict():
    model = "components_flat_2"
    params = parameters(model)
    for field in ("frequency", "fwhm"):
        params["lorentzian_2_" + field] = dict(params["lorentzian_" + field])
    f = np.linspace(0.25, 8, 200)
    power = oracle(f, model, {k: v["value"] for k, v in params.items()})
    result = fit.fit_psd(f, power, 4, model, params, starts=1)
    assert result["uncertainty"]["status"] == "unavailable"
    params["lorentzian_2_fwhm"]["lower"] = 0
    with pytest.raises(ValueError):
        fit.fit_psd(f, power, 4, model, params)


def test_component_sampling_limits_and_physical_prior_support():
    from services.psd_posterior_math import sampling_limits, validate_priors

    params = parameters("components_bend_4")
    priors = {k: dict(kind="uniform", lower=0.01, upper=15) for k in params}
    assert len(validate_priors("components_bend_4", params, priors)) == 17
    for name in (
        "bend_frequency",
        "lorentzian_4_fwhm",
        "lorentzian_2_frequency",
        "steepening",
    ):
        bad = {
            **priors,
            name: dict(
                kind="uniform",
                lower=0 if name in {"bend_frequency", "lorentzian_4_fwhm"} else -1,
                upper=15,
            ),
        }
        with pytest.raises(ValueError):
            validate_priors("components_bend_4", params, bad)
    assert sampling_limits(35, 17, 34, 20, 20)["total_parameter_cells"] == 34 * 40 * 20
    for n, walkers, steps in [(17, 32, 20), (18, 36, 20), (17, 40, 5200)]:
        with pytest.raises(ValueError):
            sampling_limits(35, n, walkers, 20, steps)
