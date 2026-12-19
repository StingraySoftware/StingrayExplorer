"""Preset PSD models and a normalized independent-Gamma likelihood.

The likelihood describes original independent periodogram powers averaged in
time: P[j] ~ Gamma(shape=m, scale=S[j]/m).  It is deliberately evaluated here
rather than inferred from a Gaussian chi-square statistic or an optimizer's
approximate inverse Hessian.  Frequency-rebin support is an outer service
policy; these functions never rebin powers or evaluate user expressions.
"""

from collections.abc import Callable, Mapping
from copy import deepcopy
from numbers import Real
from typing import Any

import numpy as np
from scipy.optimize import minimize
from scipy.special import gammaln

from . import psd_components as builder
from . import psd_groups

REFERENCE_FREQUENCY = 1.0
MODEL_NAMES = (
    "constant",
    "power_law_constant",
    "power_law_lorentzian_constant",
)
_PARAMETERS = {
    "noise": {
        "label": "Constant noise",
        "default": 2.0,
        "lower": 1e-12,
        "upper": 1e12,
        "unit": "power",
        "description": "Constant mean power in the parent spectrum normalization",
    },
    "continuum_amplitude": {
        "label": "Power-law amplitude at 1 Hz",
        "default": 1.0,
        "lower": 0.0,
        "upper": 1e12,
        "unit": "power",
        "description": "Mean continuum power at the fixed reference frequency of 1 Hz",
    },
    "continuum_index": {
        "label": "Power-law index",
        "default": 1.0,
        "lower": -5.0,
        "upper": 10.0,
        "unit": "dimensionless",
        "description": "Continuum is amplitude * (frequency / 1 Hz) ** (-index)",
    },
    "lorentzian_amplitude": {
        "label": "Lorentzian peak height",
        "default": 10.0,
        "lower": 0.0,
        "upper": 1e12,
        "unit": "power",
        "description": "Peak mean power at the centroid; not integrated power or fractional rms",
    },
    "lorentzian_frequency": {
        "label": "Lorentzian centroid",
        "default": 1.0,
        "lower": 0.0,
        "upper": 1e6,
        "unit": "Hz",
        "description": "Centroid frequency of the Lorentzian component",
    },
    "lorentzian_fwhm": {
        "label": "Lorentzian FWHM",
        "default": 0.1,
        "lower": 1e-9,
        "upper": 1e6,
        "unit": "Hz",
        "description": "Full width at half maximum, strictly positive",
    },
}


class FitCancelled(RuntimeError):
    """Cooperative cancellation, distinct from a failed scientific fit."""


def parameter_definitions(model: str) -> list[dict[str, Any]]:
    """Return detached definitions in canonical parameter/covariance order."""
    if isinstance(model, str) and model in builder.MODELS:
        return builder.definitions(model, _PARAMETERS)
    if model not in MODEL_NAMES:
        raise ValueError("Unsupported PSD model preset")
    names = ["noise"]
    if model != "constant":
        names.extend(("continuum_amplitude", "continuum_index"))
    if model == "power_law_lorentzian_constant":
        names.extend(
            ("lorentzian_amplitude", "lorentzian_frequency", "lorentzian_fwhm")
        )
    return [{"name": name, **deepcopy(_PARAMETERS[name])} for name in names]


def _real_number(value: Any, label: str) -> float:
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, Real):
        raise ValueError(f"{label} must be a finite real number")
    result = float(value)
    if not np.isfinite(result):
        raise ValueError(f"{label} must be a finite real number")
    return result


def _frequency_array(frequency: Any) -> np.ndarray:
    psd_groups.require_unmasked(frequency)
    raw = np.asarray(frequency)
    if np.iscomplexobj(raw) or not np.issubdtype(raw.dtype, np.number):
        raise ValueError("Fit frequencies must be real and numeric")
    values = np.asarray(raw, dtype=float)
    if (
        values.ndim != 1
        or not values.size
        or not np.all(np.isfinite(values))
        or np.any(values <= 0)
        or np.any(np.diff(values) <= 0)
    ):
        raise ValueError("Fit frequencies must be finite, positive and increasing")
    return values


def _model_values(model: str, values: Mapping[str, Any]) -> dict[str, float]:
    names = [item["name"] for item in parameter_definitions(model)]
    if not isinstance(values, Mapping) or set(values) != set(names):
        raise ValueError("PSD model parameters do not match the selected preset")
    result = {name: _real_number(values[name], name) for name in names}
    if model in builder.MODELS:
        builder.check_domain(result)
    for name in (
        "noise",
        "continuum_amplitude",
        "lorentzian_amplitude",
        "lorentzian_frequency",
    ):
        if name in result and result[name] < 0:
            raise ValueError(f"{name} cannot be negative")
    if model == "constant" and result["noise"] <= 0:
        raise ValueError("A constant mean power must be strictly positive")
    if "lorentzian_fwhm" in result and result["lorentzian_fwhm"] <= 0:
        raise ValueError("Lorentzian FWHM must be strictly positive")
    return result


def _components(frequency: np.ndarray, model: str, values: dict) -> dict:
    if model in builder.MODELS:
        return builder.evaluate(frequency, model, values)[0]
    components = {"noise": np.full(frequency.shape, values["noise"], dtype=float)}
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        if model != "constant":
            components["continuum"] = (
                np.zeros(frequency.shape)
                if values["continuum_amplitude"] == 0
                else values["continuum_amplitude"]
                * np.exp(
                    -values["continuum_index"] * np.log(frequency / REFERENCE_FREQUENCY)
                )
            )
        if model == "power_law_lorentzian_constant":
            coordinate = (
                2
                * (frequency - values["lorentzian_frequency"])
                / values["lorentzian_fwhm"]
            )
            components["lorentzian"] = values["lorentzian_amplitude"] / (
                1 + coordinate**2
            )
    return components


def evaluate_components(frequency, model: str, parameter_values: Mapping) -> dict:
    """Evaluate the active preset components in the parent power units."""
    frequencies = _frequency_array(frequency)
    values = _model_values(model, parameter_values)
    components = _components(frequencies, model, values)
    if any(not np.all(np.isfinite(array)) for array in components.values()):
        raise ValueError("PSD model components are not finite over the fit band")
    return components


def evaluate_model(frequency, model: str, parameter_values: Mapping) -> np.ndarray:
    """Evaluate the positive total mean; Lorentzian amplitude is peak height."""
    components = evaluate_components(frequency, model, parameter_values)
    mean = np.sum(list(components.values()), axis=0)
    if not np.all(np.isfinite(mean)) or np.any(mean <= 0):
        raise ValueError(
            "PSD model must be finite and strictly positive over the fit band"
        )
    return mean


def _likelihood_arrays(power, mean_model, averages):
    psd_groups.require_unmasked(power, mean_model, averages)
    raw_power, raw_mean, raw_m = map(np.asarray, (power, mean_model, averages))
    if any(
        np.iscomplexobj(array)
        or not np.issubdtype(array.dtype, np.number)
        or np.issubdtype(array.dtype, np.bool_)
        for array in (raw_power, raw_mean, raw_m)
    ):
        raise ValueError("Gamma likelihood inputs must be real and numeric")
    observed, mean = (
        np.asarray(raw_power, dtype=float),
        np.asarray(raw_mean, dtype=float),
    )
    shape = np.asarray(raw_m, dtype=float)
    if observed.ndim != 1 or not observed.size or mean.shape != observed.shape:
        raise ValueError("Gamma powers and mean model must be aligned nonempty vectors")
    if shape.ndim != 0 and shape.shape != observed.shape:
        raise ValueError(
            "Gamma averaging factors must be scalar or aligned with the powers"
        )
    if any(
        not np.all(np.isfinite(array)) or np.any(array <= 0)
        for array in (observed, mean, shape)
    ):
        raise ValueError(
            "Gamma powers, mean model and averaging factors must be positive and finite"
        )
    return observed, mean, shape


def gamma_log_likelihood(power, mean_model, averages) -> float:
    """Full normalized Gamma log density, including parameter-independent terms.

    A scalar shape and an aligned positive-shape vector are both supported by
    this standalone oracle. The fitting workflow itself requires a scalar m.
    """
    observed, mean, shape = _likelihood_arrays(power, mean_model, averages)
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        inverse = 1 / shape
        # m*log(m)-gammaln(m)-m catastrophically cancels at large m.
        # The omitted Stirling term at this threshold is far below float64
        # precision; the small-m branch keeps the exact special function.
        normalizer = np.where(
            shape >= 1e4,
            0.5 * np.log(shape)
            - 0.5 * np.log(2 * np.pi)
            - inverse / 12
            + inverse**3 / 360
            - inverse**5 / 1260
            + inverse**7 / 1680
            - inverse**9 / 1188,
            shape * np.log(shape) - gammaln(shape) - shape,
        )
        terms = normalizer - np.log(observed) + shape * _gamma_deviation(observed, mean)
        result = float(np.sum(terms))
    if not np.isfinite(result):
        raise ValueError("Gamma log likelihood is not representable for these inputs")
    return result


def gamma_negative_log_likelihood(power, mean_model, averages) -> float:
    return -gamma_log_likelihood(power, mean_model, averages)


def _gamma_deviation(observed, mean):
    """log(P/S)-P/S+1, evaluated without near-mode cancellation."""
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        relative = (observed - mean) / mean
        result = np.log(observed) - np.log(mean) - observed / mean + 1
        near = np.abs(relative) < 1e-3
        delta = relative[near]
        polynomial = np.zeros(delta.shape)
        for degree in range(16, 1, -1):
            polynomial = ((-1.0) ** (degree + 1) / degree) + delta * polynomial
        result[near] = delta**2 * polynomial
    return result


def _configured_parameters(model, parameters):
    definitions = parameter_definitions(model)
    names = [item["name"] for item in definitions]
    if not isinstance(parameters, Mapping) or set(parameters) != set(names):
        raise ValueError("Fit parameter settings must match the selected preset")
    configured = {}
    for name in names:
        row = parameters[name]
        if not isinstance(row, Mapping) or set(row) - {
            "value",
            "lower",
            "upper",
            "fixed",
        }:
            raise ValueError(f"Invalid settings for {name}")
        if not {"value", "lower", "upper"}.issubset(row):
            raise ValueError(f"Finite value, lower and upper are required for {name}")
        fixed = row.get("fixed", False)
        if not isinstance(fixed, bool):
            raise ValueError(f"Fixed status for {name} must be boolean")
        value, lower, upper = (
            _real_number(row[key], f"{name} {key}")
            for key in ("value", "lower", "upper")
        )
        if (
            lower > upper
            or (not fixed and lower == upper)
            or not lower <= value <= upper
        ):
            raise ValueError(f"Invalid finite bounds or starting value for {name}")
        if name != "continuum_index" and lower < 0:
            raise ValueError(f"The lower bound for {name} cannot be negative")
        if name == "lorentzian_fwhm" and lower <= 0:
            raise ValueError("The Lorentzian FWHM lower bound must be positive")
        if name == "noise" and model == "constant" and lower <= 0:
            raise ValueError("The constant-noise lower bound must be positive")
        configured[name] = dict(value=value, lower=lower, upper=upper, fixed=fixed)
    if model in builder.MODELS:
        builder.check_domain({key: row["lower"] for key, row in configured.items()})
    return names, configured


def _derivatives(frequency, model, values, names, *, second=False):
    """Analytic model derivatives; second derivatives are sparse component pairs."""
    if model in builder.MODELS:
        curves, first, seconds = builder.evaluate(
            frequency, model, values, derivatives=True, second=second
        )
        jacobian = (
            np.column_stack([first[key] for key in names])
            if names
            else np.empty((len(frequency), 0))
        )
        return np.sum(list(curves.values()), axis=0), jacobian, seconds
    components = _components(frequency, model, values)
    mean = np.sum(list(components.values()), axis=0)
    first = {"noise": np.ones(frequency.shape)}
    seconds = {}
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        if model != "constant":
            logarithm = np.log(frequency / REFERENCE_FREQUENCY)
            shape = np.exp(-values["continuum_index"] * logarithm)
            continuum = components["continuum"]
            first["continuum_amplitude"] = shape
            first["continuum_index"] = -logarithm * continuum
            if second:
                seconds[("continuum_amplitude", "continuum_index")] = -logarithm * shape
                seconds[("continuum_index", "continuum_index")] = (
                    logarithm**2 * continuum
                )
        if model == "power_law_lorentzian_constant":
            height, width = values["lorentzian_amplitude"], values["lorentzian_fwhm"]
            coordinate = 2 * (frequency - values["lorentzian_frequency"]) / width
            denominator = 1 + coordinate**2
            first["lorentzian_amplitude"] = 1 / denominator
            first["lorentzian_frequency"] = (
                4 * height * coordinate / (width * denominator**2)
            )
            first["lorentzian_fwhm"] = (
                2 * height * coordinate**2 / (width * denominator**2)
            )
            if second:
                seconds[("lorentzian_amplitude", "lorentzian_frequency")] = (
                    4 * coordinate / (width * denominator**2)
                )
                seconds[("lorentzian_amplitude", "lorentzian_fwhm")] = (
                    2 * coordinate**2 / (width * denominator**2)
                )
                seconds[("lorentzian_frequency", "lorentzian_frequency")] = (
                    8 * height * (3 * coordinate**2 - 1) / (width**2 * denominator**3)
                )
                seconds[("lorentzian_frequency", "lorentzian_fwhm")] = (
                    8
                    * height
                    * coordinate
                    * (coordinate**2 - 1)
                    / (width**2 * denominator**3)
                )
                seconds[("lorentzian_fwhm", "lorentzian_fwhm")] = (
                    2
                    * height
                    * coordinate**2
                    * (coordinate**2 - 3)
                    / (width**2 * denominator**3)
                )
    jacobian = (
        np.column_stack([first[name] for name in names])
        if names
        else np.empty((frequency.size, 0))
    )
    return mean, jacobian, seconds


def _parameter_scales(frequency, power, configured):
    typical_power = max(_positive_median(power), np.finfo(float).tiny ** 0.25)
    typical_frequency = max(_positive_median(frequency), float(np.ptp(frequency)) / 4)
    index = configured.get("continuum_index", {}).get("value", 1.0)
    with np.errstate(over="ignore", invalid="ignore"):
        amplitude = typical_power * np.exp(index * np.log(typical_frequency))
    if not np.isfinite(amplitude) or amplitude <= 0:
        amplitude = typical_power
    result = {}
    for name, row in configured.items():
        if name in ("continuum_index", "steepening"):
            scale = max(1.0, abs(row["value"]))
        elif name == "continuum_amplitude":
            scale = amplitude
        elif name.endswith(("_frequency", "_fwhm")):
            scale = typical_frequency
        else:
            scale = typical_power
        result[name] = max(float(scale), np.finfo(float).tiny ** 0.25)
    return result


def _positive_mean(values):
    """Mean of finite positive values without an overflowing intermediate sum."""
    largest = float(np.max(values))
    return largest * float(np.mean(values / largest))


def _positive_median(values):
    """Median of finite positive values without summing the middle pair."""
    ordered = np.sort(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return float(ordered[middle])
    return float(ordered[middle - 1] / 2 + ordered[middle] / 2)


def _starting_values(frequency, power, model, configured, starts, measured_continuum_start):
    original = {name: row["value"] for name, row in configured.items()}
    candidates = [original]
    if starts == 1:
        return candidates
    guess = dict(original)
    count = max(1, frequency.size // 4)
    noise = _positive_mean(power[-count:])
    guess["noise"] = noise
    measured_index = None
    if "continuum_index" in original:
        index = original["continuum_index"]
        low_frequency = float(np.exp(np.mean(np.log(frequency[:count]))))
        low_power = _positive_mean(power[:count])
        excess = max(low_power - noise, noise * 0.1)
        with np.errstate(over="ignore", invalid="ignore"):
            amplitude = excess * np.exp(index * np.log(low_frequency))
        guess["continuum_amplitude"] = (
            amplitude if np.isfinite(amplitude) else original["continuum_amplitude"]
        )
        # A steep requested slope can send every alternate start toward the
        # same nearly flat boundary solution. Estimate a separate initial
        # slope from the measured band, so the subsequent attempts explore
        # substantially different continuum shapes.
        log_span = np.mean(np.log(frequency[-count:])) - np.log(low_frequency)
        if (
            measured_continuum_start
            and log_span > 0
            and not configured["continuum_index"]["fixed"]
        ):
            row = configured["continuum_index"]
            measured_index = float(np.clip(
                (np.log(low_power) - np.log(noise)) / log_span,
                row["lower"], row["upper"],
            ))
    for name, row in configured.items():
        guess[name] = (
            row["value"]
            if row["fixed"]
            else float(np.clip(guess[name], row["lower"], row["upper"]))
        )
    if model == "power_law_lorentzian_constant":
        baseline = _components(frequency, "power_law_constant", guess)
        residual = power - baseline["noise"] - baseline["continuum"]
        peak = int(np.argmax(residual))
        guess["lorentzian_frequency"] = float(frequency[peak])
        guess["lorentzian_amplitude"] = max(float(residual[peak]), noise)
        guess["lorentzian_fwhm"] = max(
            original["lorentzian_fwhm"], float(np.median(np.diff(frequency)))
        )
    if model in builder.MODELS:
        builder.seed_peaks(frequency, power, model, guess, configured)
    for candidate_index in range(1, starts):
        candidate = dict(guess)
        if candidate_index > 1:
            direction = -1 if candidate_index % 2 == 0 else 1
            candidate["noise"] *= 0.7 if direction < 0 else 1.3
            if "continuum_index" in candidate:
                candidate["continuum_index"] += direction * 0.3
                if candidate_index == 2 and measured_index is not None:
                    candidate["continuum_index"] = measured_index
                    with np.errstate(over="ignore", invalid="ignore"):
                        amplitude = excess * np.exp(measured_index * np.log(low_frequency))
                    if np.isfinite(amplitude):
                        candidate["continuum_amplitude"] = amplitude
            if model == "power_law_lorentzian_constant":
                candidate["lorentzian_fwhm"] *= 2 if direction < 0 else 0.5
                candidate["lorentzian_frequency"] = (
                    original["lorentzian_frequency"]
                    if candidate_index == 2
                    else candidate["lorentzian_frequency"]
                )
        for name, row in configured.items():
            candidate[name] = (
                row["value"]
                if row["fixed"]
                else float(np.clip(candidate[name], row["lower"], row["upper"]))
            )
        candidates.append(candidate)
    return candidates


def _at_bound(value, row, scale):
    lower_tolerance = max(
        1e-8 * scale,
        32
        * np.finfo(float).eps
        * max(abs(value), abs(row["lower"]), np.finfo(float).tiny),
    )
    upper_tolerance = max(
        1e-8 * scale,
        32
        * np.finfo(float).eps
        * max(abs(value), abs(row["upper"]), np.finfo(float).tiny),
    )
    return bool(
        value - row["lower"] <= lower_tolerance
        or row["upper"] - value <= upper_tolerance
    )


def _uncertainty(
    frequency,
    power,
    averages,
    model,
    values,
    names,
    configured,
    converged,
    group_width=None,
):
    free = [name for name in names if not configured[name]["fixed"]]
    result = {
        "method": "observed_hessian",
        "status": "unavailable",
        "parameter_order": free,
        "covariance": None,
        "correlation": None,
        "condition_number": None,
        "limitations": [
            "Local quadratic approximation for the declared PSD likelihood; not calibrated confidence coverage or QPO significance."
        ],
    }
    precision = {
        "method": "full_gamma_score_observed_hessian",
        "status": "unavailable",
        "newton_displacement": None,
        "maximum_displacement": 0.1,
    }
    scales = _parameter_scales(
        frequency,
        power,
        {name: {**configured[name], "value": values[name]} for name in names},
    )
    bounds = {
        name: _at_bound(values[name], configured[name], scales[name]) for name in free
    }
    if not free:
        result["status"] = "fixed"
        precision.update(status="fixed", newton_displacement=0.0)
        result["limitations"].append(
            "All parameters are fixed; no parameter uncertainties were estimated."
        )
        return result, {}, bounds, precision
    if not converged:
        result["limitations"].append(
            "The optimizer did not converge; parameter errors are unavailable."
        )
        return result, {}, bounds, precision
    if any(bounds.values()):
        result["limitations"].append(
            "At least one free parameter is at a bound; unconstrained local errors are unavailable."
        )
        return result, {}, bounds, precision
    if any(
        frequency.size < 2
        or values[key] < (group_width or float(np.median(np.diff(frequency))))
        for key in builder.width_names(model)
    ):
        result["limitations"].append(
            "The Lorentzian width is unresolved by the original frequency bins; the center-evaluated model has no finite-window convolution or bin integration, so local errors are unavailable."
        )
        return result, {}, bounds, precision
    mean, jacobian, second = _derivatives(frequency, model, values, free, second=True)
    scaling = np.asarray([max(abs(values[name]), scales[name] * 1e-3) for name in free])
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        standardized = jacobian * scaling
        normalized_jacobian = standardized / mean[:, None]
        if not np.all(np.isfinite(normalized_jacobian)):
            result["limitations"].append(
                "The model derivatives are not finite; local errors are unavailable."
            )
            return result, {}, bounds, precision
        if np.linalg.matrix_rank(normalized_jacobian) < len(free):
            result["limitations"].append(
                "The free parameters are not separately identified by this model and band."
            )
            return result, {}, bounds, precision
        ratio = power / mean
        # Dimensionless derivatives avoid overflow/underflow from mean**2 or
        # mean**3 when changing the spectrum's power units.
        first_weight = averages * ((mean - power) / mean)
        second_weight = averages * (2 * ratio - 1)
        hessian = normalized_jacobian.T @ (second_weight[:, None] * normalized_jacobian)
        positions = {name: index for index, name in enumerate(free)}
        for (first, last), derivative in second.items():
            if first not in positions or last not in positions:
                continue
            i, j = positions[first], positions[last]
            value = float(
                np.sum(first_weight * (derivative / mean) * scaling[i] * scaling[j])
            )
            hessian[i, j] += value
            if i != j:
                hessian[j, i] += value
        hessian = (hessian + hessian.T) / 2
    if not np.all(np.isfinite(hessian)):
        result["limitations"].append("The observed likelihood curvature is not finite.")
        return result, {}, bounds, precision
    eigenvalues = np.linalg.eigvalsh(hessian)
    if eigenvalues[0] <= 0 or eigenvalues[0] <= eigenvalues[-1] * 1e-12:
        result["limitations"].append(
            "Observed curvature is singular, indefinite or poorly conditioned."
        )
        return result, {}, bounds, precision
    condition = float(eigenvalues[-1] / eigenvalues[0])
    # The optimization objective omits scalar m for numerical conditioning.
    # At extremely large m, its stopping tolerance may still be coarse compared
    # with the full likelihood's local errors. The Newton decrement measures
    # the remaining displacement in the observed-Hessian metric, independently
    # of the chosen parameter coordinates or the spectrum's power units.
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        full_score = np.sum(first_weight[:, None] * normalized_jacobian, axis=0)
        whitened_score = np.linalg.solve(np.linalg.cholesky(hessian), full_score)
        displacement = float(np.linalg.norm(whitened_score))
    if (
        not np.isfinite(displacement)
        or displacement > precision["maximum_displacement"]
    ):
        precision.update(
            status="failed",
            newton_displacement=displacement if np.isfinite(displacement) else None,
        )
        result["limitations"].append(
            "Numerical optimizer precision is insufficient relative to the local statistical errors: the full Gamma score implies a remaining Newton displacement above 0.1 local standard errors."
        )
        return result, {}, bounds, precision
    precision.update(status="passed", newton_displacement=displacement)
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        covariance = np.linalg.inv(hessian) * scaling[:, None] * scaling[None, :]
    variance = np.diag(covariance)
    if not np.all(np.isfinite(covariance)) or np.any(variance <= 0):
        result["limitations"].append(
            "A finite positive covariance could not be established."
        )
        return result, {}, bounds, precision
    errors = np.sqrt(variance)
    correlation = covariance / np.outer(errors, errors)
    result.update(
        status="available",
        covariance=covariance.tolist(),
        correlation=correlation.tolist(),
        condition_number=condition,
    )
    return result, dict(zip(free, map(float, errors))), bounds, precision


def fit_psd(
    frequency,
    power,
    averages,
    model: str,
    parameters: Mapping,
    *,
    bin_counts=None,
    fourier_resolution=None,
    max_iterations: int = 1000,
    starts: int = 3,
    measured_continuum_start: bool = True,
    should_cancel: Callable[[], bool] | None = None,
) -> dict:
    """Fit a preset with deterministic starts and qualified observed-Hessian errors.

    Optimizing the mean parameter-dependent NLL avoids numerical scaling with
    bin count or scalar m. Reported likelihoods and curvature always use the
    full normalized Gamma density, never that scaled optimization objective.
    """
    frequencies = _frequency_array(frequency)
    psd_groups.require_unmasked(power)
    observed = np.asarray(power)
    if observed.shape != frequencies.shape:
        raise ValueError("Fit powers and frequencies must be aligned")
    shape = _real_number(averages, "Averaging factor")
    if shape <= 0:
        raise ValueError("The averaging factor must be positive")
    temporal = shape
    grouping = None
    group_width = None
    weights = None
    if bin_counts is not None or fourier_resolution is not None:
        grouping = psd_groups.geometry(
            frequencies, temporal, bin_counts, fourier_resolution
        )
        shape = temporal * np.asarray(grouping["bin_counts"], dtype=float)
        weights = shape / np.mean(shape)
        group_width = float(max(grouping["bin_counts"]) * fourier_resolution)
    observed, _, _ = _likelihood_arrays(observed, np.ones(frequencies.shape), shape)
    names, configured = _configured_parameters(model, parameters)
    free = [name for name in names if not configured[name]["fixed"]]
    if len(free) >= frequencies.size:
        raise ValueError("The fit needs more frequency bins than free parameters")
    for value, label, lower, upper in (
        (max_iterations, "Maximum iterations", 1, 3000),
        (starts, "Starting attempts", 1, 5),
    ):
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or not lower <= value <= upper
        ):
            raise ValueError(f"{label} must be an integer between {lower} and {upper}")
    cancel = should_cancel or (lambda: False)

    def check_cancelled():
        if cancel():
            raise FitCancelled("The PSD fit was cancelled")

    check_cancelled()
    initial_values = {name: row["value"] for name, row in configured.items()}
    initial_model = evaluate_model(frequencies, model, initial_values)
    gamma_log_likelihood(observed, initial_model, shape)
    scales_by_name = _parameter_scales(frequencies, observed, configured)
    scales = np.asarray([scales_by_name[name] for name in free])
    physical_lower = np.asarray([configured[name]["lower"] for name in free])
    physical_upper = np.asarray([configured[name]["upper"] for name in free])
    nonnegative = np.asarray([name != "continuum_index" for name in free], dtype=bool)

    def pack(values):
        physical = np.asarray([values[name] for name in free])
        with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
            ratios = physical / scales
            coordinates = np.array(ratios, copy=True)
            coordinates[nonnegative] = np.log1p(ratios[nonnegative])
            overflow = nonnegative & np.isinf(ratios)
            coordinates[overflow] = np.log(physical[overflow]) - np.log(
                scales[overflow]
            )
        return coordinates

    lower = pack({name: configured[name]["lower"] for name in free})
    upper = pack({name: configured[name]["upper"] for name in free})
    attempts = []
    candidates = []

    def unpack(coordinates):
        with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
            physical = coordinates * scales
            ordinary = nonnegative & (coordinates < 50)
            large = nonnegative & ~ordinary
            physical[ordinary] = scales[ordinary] * np.expm1(coordinates[ordinary])
            physical[large] = (
                np.exp(np.log(scales[large]) + coordinates[large]) - scales[large]
            )
            physical = np.clip(physical, physical_lower, physical_upper)
        return {**initial_values, **dict(zip(free, physical))}

    def objective(coordinates):
        check_cancelled()
        values = unpack(coordinates)
        mean, jacobian, _ = _derivatives(frequencies, model, values, free)
        if (
            np.any(mean <= 0)
            or not np.all(np.isfinite(mean))
            or not np.all(np.isfinite(jacobian))
        ):
            return np.inf, np.zeros(len(free))
        with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
            ratio = observed / mean
            terms = np.log(mean) + ratio
            residual = (mean - observed) / mean
            if weights is not None:
                terms *= weights
                residual *= weights
            value = float(np.mean(terms))
            chain = np.array(scales, copy=True)
            physical = np.asarray([values[name] for name in free])
            chain[nonnegative] += physical[nonnegative]
            gradient = (
                np.mean(
                    residual[:, None] * (jacobian / mean[:, None]),
                    axis=0,
                )
                * chain
            )
        if not np.isfinite(value) or not np.all(np.isfinite(gradient)):
            return np.inf, np.zeros(len(free))
        return value, gradient

    if not free or model == "constant":
        values = dict(initial_values)
        if free:
            values["noise"] = float(
                np.clip(
                    _positive_mean(observed)
                    if weights is None
                    else float(np.max(observed))
                    * float(np.average(observed / np.max(observed), weights=weights)),
                    configured["noise"]["lower"],
                    configured["noise"]["upper"],
                )
            )
        candidates.append(
            (
                True,
                0.0,
                values,
                0,
                1,
                0,
                "Analytic bounded constant Gamma MLE"
                if free
                else "All parameters are fixed",
                0,
                0.0,
            )
        )
        attempts.append(
            {
                "index": 0,
                "initial_values": dict(initial_values),
                "success": True,
                "status": 0,
                "message": candidates[0][6],
                "iterations": 0,
                "evaluations": 1,
            }
        )
    else:
        for index, start_values in enumerate(
            _starting_values(frequencies, observed, model, configured, starts,
                             measured_continuum_start)
        ):
            check_cancelled()
            start = pack(start_values)
            result = minimize(
                objective,
                start,
                jac=True,
                method="L-BFGS-B",
                bounds=list(zip(lower, upper)),
                options={
                    "maxiter": max_iterations,
                    "ftol": 1e-12,
                    "gtol": 1e-8,
                    "maxls": 40,
                },
            )
            value, gradient = objective(result.x)
            projected = np.array(gradient, copy=True)
            tolerance = 32 * np.finfo(float).eps * np.maximum(1, np.abs(result.x))
            projected[(result.x <= lower + tolerance) & (gradient > 0)] = 0
            projected[(result.x >= upper - tolerance) & (gradient < 0)] = 0
            gradient_norm = float(np.max(np.abs(projected)))
            success = bool(
                result.success and np.isfinite(value) and gradient_norm <= 1e-4
            )
            values = {name: float(number) for name, number in unpack(result.x).items()}
            message = str(result.message)
            if result.success and not success:
                message = (
                    "Optimizer stopped without a sufficiently small projected gradient"
                )
            attempts.append(
                {
                    "index": index,
                    "initial_values": dict(start_values),
                    "success": success,
                    "status": int(result.status),
                    "message": message,
                    "iterations": int(result.nit),
                    "evaluations": int(result.nfev),
                }
            )
            if np.isfinite(value):
                candidates.append(
                    (
                        success,
                        value,
                        values,
                        int(result.nit),
                        int(result.nfev),
                        int(result.status),
                        message,
                        index,
                        gradient_norm,
                    )
                )
    if not candidates:
        raise ValueError("No finite PSD fit candidate was found")
    converged = [candidate for candidate in candidates if candidate[0]]
    selected = min(converged or candidates, key=lambda candidate: candidate[1])
    (
        success,
        _,
        values,
        iterations,
        evaluations,
        status,
        message,
        selected_start,
        gradient_norm,
    ) = selected
    check_cancelled()
    mean = evaluate_model(frequencies, model, values)
    components = evaluate_components(frequencies, model, values)
    log_likelihood = gamma_log_likelihood(observed, mean, shape)
    ratio = observed / mean
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        saturated_deviance = float(
            -2 * shape * np.sum(_gamma_deviation(observed, mean))
            if weights is None
            else -2 * np.sum(shape * _gamma_deviation(observed, mean))
        )
    if not np.isfinite(saturated_deviance):
        raise ValueError("Fit deviance is not finite")
    if not np.isfinite(-2 * log_likelihood + len(free) * np.log(frequencies.size)):
        raise ValueError("Fit likelihood statistics are not representable")
    uncertainty, errors, bound_flags, precision = _uncertainty(
        frequencies,
        observed,
        shape,
        model,
        values,
        names,
        configured,
        success,
        group_width,
    )
    if precision["status"] == "failed":
        success = False
        status = 2
        message = (
            "Optimizer precision is insufficient relative to local statistical errors"
        )
        attempts[selected_start].update(success=False, status=status, message=message)
    warnings = []
    if not success:
        warnings.append(
            "The optimizer did not converge; this candidate must not be treated as a successful fit."
        )
    if free and uncertainty["status"] != "available":
        warnings.extend(uncertainty["limitations"][1:])
    if grouping:
        warnings.append(psd_groups.LIMITATION)
    if widths := builder.width_names(model):
        if frequencies.size < 2 or min(values[key] for key in widths) < 2 * (
            group_width or float(np.median(np.diff(frequencies)))
        ):
            warnings.append(
                "The fitted Lorentzian is not well resolved by the original frequency bins; its centroid and width should not be interpreted as precise measurements."
            )
        warnings.append(
            "A fitted Lorentzian component does not establish a calibrated QPO detection significance."
        )
    rows = [
        {
            "name": name,
            "value": float(values[name]),
            "initial_value": configured[name]["value"],
            "lower": configured[name]["lower"],
            "upper": configured[name]["upper"],
            "fixed": configured[name]["fixed"],
            "standard_error": errors.get(name),
            "at_bound": bound_flags.get(name, False),
        }
        for name in names
    ]
    return {
        "model": model,
        "reference_frequency": REFERENCE_FREQUENCY,
        "parameter_convention": {
            **builder.conventions(model),
            "frequency_evaluation": psd_groups.CONVENTION
            if grouping
            else "Mean model evaluated at original Fourier-bin centers; no finite-window convolution or frequency-bin integration",
            "power_law": "A * (frequency / 1 Hz) ** (-index)",
            "lorentzian": "peak_height / (1 + 4 * ((frequency - centroid) / FWHM) ** 2)",
            "lorentzian_amplitude": "peak height in parent power units, not integrated rms",
        },
        "freq": frequencies.tolist(),
        "power": observed.tolist(),
        "m": temporal,
        **({"grouping": grouping} if grouping else {}),
        "model_power": mean.tolist(),
        "ratio": ratio.tolist(),
        "components": {name: array.tolist() for name, array in components.items()},
        "parameters": rows,
        "statistics": {
            "log_likelihood": log_likelihood,
            "negative_log_likelihood": -log_likelihood,
            "deviance": -2 * log_likelihood,
            "saturated_deviance": max(0.0, saturated_deviance),
            "aic": 2 * len(free) - 2 * log_likelihood,
            "bic": len(free) * float(np.log(frequencies.size)) - 2 * log_likelihood,
            "n_bins": int(frequencies.size),
            "n_free": len(free),
        },
        "convergence": {
            "success": success,
            "status": status,
            "message": message,
            "iterations": iterations,
            "evaluations": evaluations,
            "selected_start": selected_start,
            "starts_attempted": len(attempts),
            "starts_converged": sum(attempt["success"] for attempt in attempts),
            "gradient_norm": gradient_norm,
            "precision": precision,
            "method": "analytic" if model == "constant" or not free else "L-BFGS-B",
            "optimization_objective": "Gamma shape weighted mean of log(model) + power/model"
            if grouping
            else "Mean log(model) + power/model; scalar m and additive terms omitted for optimization only",
            "coordinate_transform": "log1p(value / scale) for nonnegative parameters; linear index",
            "parameter_scales": {name: float(scales_by_name[name]) for name in free},
            "attempts": attempts,
        },
        "uncertainty": uncertainty,
        "warnings": list(dict.fromkeys(warnings)),
    }
