"""Independent function, finite-difference and recovery checks for component fits."""

import numpy as np
import pytest
from scipy.optimize import minimize
from stingray import AveragedPowerspectrum
from scipy.stats import gamma

from services import psd_fit_math as fit
from tests.mission_rxte import reference_events


@pytest.fixture(scope="module")
def observed():
    events = reference_events()
    spectrum = AveragedPowerspectrum.from_events(
        events, dt=.03125, segment_size=32., norm="leahy", silent=True
    )
    edges = events.gti[0, 0] + np.arange(3073) / 32
    counts = np.diff(np.searchsorted(events.time, edges)).reshape(3, 1024)
    power = 2 * (abs(np.fft.rfft(counts)[:, 1:-1]) ** 2).sum(axis=0) / counts.sum()
    np.testing.assert_array_equal(spectrum.freq, np.arange(1, 512) / 32)
    np.testing.assert_allclose(spectrum.power, power, atol=1e-12, rtol=1e-12)
    assert spectrum.m == 3
    return spectrum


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
    total = np.full_like(f, values["noise"], dtype=np.result_type(*values.values()))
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
def test_mean_and_both_derivative_orders_against_independent_formulas(model, observed):
    f = observed.freq[(observed.freq >= .1) & (observed.freq <= 10)]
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
@pytest.mark.parametrize("conditional", [False, True])
def test_two_peaks_recover_centroids_and_normalized_gamma_density(model, observed, conditional):
    # These are local fits to observed fluctuations, not QPO detections.
    select = observed.freq <= 9
    f, power, m = observed.freq[select], observed.power[select], observed.m
    params = parameters(model)
    params["lorentzian_frequency"]["value"] = 1.9
    params["lorentzian_2_frequency"]["value"] = 4.12
    params["lorentzian_2_amplitude"]["value"] = 1.8
    if conditional:
        # Keep the continuum shape and widths fixed to obtain an interior
        # solution with identifiable errors on this short exposure.
        centers = sorted(f[np.argsort(power)[-2:]])
        for key, spec in params.items():
            if key.startswith(("continuum", "bend", "steep", "cutoff")):
                spec["fixed"] = True
                if key == "continuum_amplitude":
                    spec.update(value=.2, lower=.01, upper=3.)
            if key.startswith("lorentzian") and key.endswith("frequency"):
                center = float(centers[int("_2_" in key)])
                spec.update(value=center - float(observed.df), lower=center - .18, upper=center + .18)
            if key.endswith("fwhm"):
                spec.update(value=.125, lower=.001, upper=1., fixed=True)
            if key.startswith("lorentzian") and key.endswith("amplitude"):
                spec.update(lower=0., upper=20.)
        params["noise"]["upper"] = 5.
    result = fit.fit_psd(f, power, m, model, params, starts=3)
    assert result["convergence"]["success"], result["convergence"]
    free = [key for key, row in params.items() if not row["fixed"]]
    values = {row["name"]: row["value"] for row in result["parameters"]}
    bounds = [(params[key]["lower"], params[key]["upper"]) for key in free]
    solution = np.array([values[key] for key in free])

    def prediction(x):
        return oracle(f, model, {**values, **dict(zip(free, x, strict=True))})

    def objective(x):
        mean = prediction(x)
        return m * np.sum(np.log(mean) + power / mean)

    # Independent constrained optimization in physical units. For the
    # multi-modal unrestricted case test stationarity in the selected basin.
    start = [params[key]["value"] for key in free] if conditional else solution
    ref = minimize(objective, start, jac="cs", bounds=bounds, method="SLSQP",
                   options={"ftol": 1e-11, "maxiter": 500})
    assert ref.success, ref.message
    np.testing.assert_allclose(solution, ref.x, rtol=2e-4, atol=2e-6)
    np.testing.assert_allclose(result["model_power"], prediction(ref.x), rtol=5e-5)
    ll = gamma.logpdf(power, m, scale=prediction(ref.x) / m).sum()
    assert result["statistics"]["log_likelihood"] == pytest.approx(ll, abs=1e-8, rel=0)
    if conditional:
        assert result["uncertainty"]["status"] == "available"
        # Finite differences of an independent complex-step gradient.
        def score(x):
            return np.array([objective(x + 1e-18j * e).imag / 1e-18 for e in np.eye(len(x))])

        hessian = np.array([(score(ref.x + e) - score(ref.x - e)) / 2e-5
                            for e in np.eye(len(free)) * 1e-5])
        expected = np.sqrt(np.diag(np.linalg.inv(hessian)))
        errors = {row["name"]: row["standard_error"] for row in result["parameters"]}
        np.testing.assert_allclose([errors[k] for k in free], expected, rtol=2e-4)
    else:
        assert any(row["at_bound"] for row in result["parameters"])
        assert result["uncertainty"]["status"] == "unavailable"


def test_repeated_peak_is_unidentified_and_width_domain_is_strict(observed):
    model = "components_flat_2"
    params = parameters(model)
    params["lorentzian_frequency"].update(
        value=float(observed.freq[observed.power.argmax()]), lower=.01, upper=16.
    )
    params["lorentzian_fwhm"].update(value=.125, lower=.01)
    for name in ("lorentzian_amplitude", "lorentzian_2_amplitude"):
        params[name].update(value=1., lower=0., upper=20.)
    for field in ("frequency", "fwhm"):
        params["lorentzian_" + field]["fixed"] = True
        params["lorentzian_2_" + field] = dict(params["lorentzian_" + field])
    f, power = observed.freq, observed.power
    result = fit.fit_psd(f, power, observed.m, model, params, starts=1)
    assert result["uncertainty"]["status"] == "unavailable"
    assert "separately identified" in " ".join(result["uncertainty"]["limitations"])
    params["lorentzian_2_fwhm"]["lower"] = 0
    with pytest.raises(ValueError):
        fit.fit_psd(f, power, observed.m, model, params)


def test_component_sampling_limits_and_physical_prior_support(observed):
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
    n_bins = len(observed.freq[:35])
    assert sampling_limits(n_bins, 17, 34, 20, 20)["total_parameter_cells"] == 34 * 40 * 20
    for n, walkers, steps in [(17, 32, 20), (18, 36, 20), (17, 40, 5200)]:
        with pytest.raises(ValueError):
            sampling_limits(n_bins, n, walkers, 20, steps)
