"""Explicit-prior PSD posteriors with bounded, reproducible ensemble sampling.

The sampler operates in each normalized prior's CDF coordinate. Its target in
that unit cube is the full Gamma likelihood: the physical prior density and
the inverse-CDF Jacobian cancel. Saved densities are nevertheless expressed in
physical parameter coordinates, not confused with emcee's unit-cube target.
"""

from collections.abc import Callable, Mapping
from copy import deepcopy
from math import nextafter
from numbers import Integral, Real
import warnings

import numpy as np

from . import bounded_priors, psd_groups
from . import psd_components as builder
from .psd_fit_math import (
    FitCancelled,
    evaluate_model,
    gamma_log_likelihood,
    parameter_definitions,
)

MAX_WALKERS = 128
MAX_TOTAL_DRAWS = 250_000
MAX_RETAINED_DRAWS = 200_000
MAX_TOTAL_PARAMETER_CELLS = 4_000_000
MAX_LIKELIHOOD_CELLS = 1_000_000_000
MAX_FREQUENCY_BINS = 100_000
MAX_PREDICTIVE_DRAWS = 1024
PREDICTIVE_TILE_CELLS = 262_144
QUANTILE_LEVELS = (0.025, 0.16, 0.5, 0.84, 0.975)


def _number(value, label):
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, Real):
        raise ValueError(f"{label} must be a finite real number")
    result = float(value)
    if not np.isfinite(result):
        raise ValueError(f"{label} must be a finite real number")
    return result


def _integer(value, label, minimum, maximum):
    if (
        isinstance(value, (bool, np.bool_))
        or not isinstance(value, Integral)
        or not minimum <= value <= maximum
    ):
        raise ValueError(f"{label} must be an integer from {minimum} to {maximum}")
    return int(value)


def _log_ratio(value, lower):
    """log(value/lower), stable for nearby and widely separated positives."""
    value = np.asarray(value)
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        relative = (value - lower) / lower
        return np.where(
            np.abs(relative) <= 0.5,
            np.log1p(relative),
            np.log(value) - np.log(lower),
        )


def _parameter_rows(model, parameters):
    names = [item["name"] for item in parameter_definitions(model)]
    if isinstance(parameters, Mapping):
        if set(parameters) != set(names):
            raise ValueError("Parameters must match the selected PSD model")
        if any(
            not isinstance(parameters[name], Mapping)
            or parameters[name].get("name", name) != name
            for name in names
        ):
            raise ValueError("Parameter rows must agree with their declared names")
        rows = [{**parameters[name], "name": name} for name in names]
    elif isinstance(parameters, (list, tuple)):
        if len(parameters) != len(names) or any(
            not isinstance(row, Mapping) for row in parameters
        ):
            raise ValueError("Parameters must match the selected PSD model")
        by_name = {row.get("name"): row for row in parameters}
        if set(by_name) != set(names):
            raise ValueError("Parameters must match the selected PSD model")
        rows = [by_name[name] for name in names]
    else:
        raise ValueError("Parameters must be fitted parameter rows")
    result = []
    for row in rows:
        fixed = row.get("fixed", False)
        if not isinstance(fixed, bool):
            raise ValueError("Fixed parameter flags must be boolean")
        item = {
            "name": row["name"],
            "value": _number(row.get("value"), f"{row['name']} initial fit value"),
            "fixed": fixed,
        }
        for key in ("lower", "upper", "initial_value", "standard_error"):
            if key in row:
                item[key] = (
                    None
                    if key == "standard_error" and row[key] is None
                    else _number(row[key], f"{row['name']} {key}")
                )
        if "at_bound" in row:
            if not isinstance(row["at_bound"], bool):
                raise ValueError("Parameter boundary flags must be boolean")
            item["at_bound"] = row["at_bound"]
        result.append(item)
    if model in builder.MODELS:
        builder.check_domain({row["name"]: row["value"] for row in result})
    if not any(not row["fixed"] for row in result):
        raise ValueError("Posterior sampling requires at least one free parameter")
    return result


def validate_priors(model, parameters, priors):
    """Return detached proper priors, independent of optimizer constraints."""
    rows = _parameter_rows(model, parameters)
    free = [row["name"] for row in rows if not row["fixed"]]
    if not isinstance(priors, Mapping) or set(priors) != set(free):
        raise ValueError("Supply an explicit prior for every free parameter only")
    result = {}
    for row in rows:
        name = row["name"]
        if row["fixed"]:
            continue
        prior = priors[name]
        bounded_priors.validate_shape(prior)
        kind = prior["kind"]
        lower = _number(prior["lower"], f"{name} prior lower bound")
        upper = _number(prior["upper"], f"{name} prior upper bound")
        with np.errstate(over="ignore", invalid="ignore"):
            width = upper - lower
        # These endpoints are Python floats. Check their exact neighbors
        # without treating an intentional subnormal step from zero as a
        # NumPy arithmetic underflow.
        if (
            not lower < upper
            or not np.isfinite(width)
            or nextafter(lower, upper) >= nextafter(upper, lower)
        ):
            raise ValueError(f"{name} prior needs a finite representable interval")
        if builder.positive(name) and lower <= 0:
            raise ValueError(f"{name} prior lower bound must be positive")
        if name != "continuum_index" and lower < 0:
            raise ValueError(f"{name} prior lower bound cannot be negative")
        if kind == "log_uniform" and (lower <= 0 or not _log_ratio(upper, lower) > 0):
            raise ValueError(f"{name} log-uniform prior requires positive log support")
        if not lower <= row["value"] <= upper:
            raise ValueError(f"The fitted {name} value is outside its explicit prior")
        result[name] = {"kind": kind, "lower": lower, "upper": upper}
        if kind in bounded_priors.KINDS:
            result[name].update(
                location=float(prior["location"]), scale=float(prior["scale"])
            )
    return result


def _coordinate_array(values, priors, parameter_order):
    names = list(priors) if parameter_order is None else list(parameter_order)
    if not names or len(set(names)) != len(names) or set(names) != set(priors):
        raise ValueError("Prior parameter order must match the declared priors")
    if np.ma.isMaskedArray(values) or np.ma.is_masked(values):
        raise ValueError("Masked prior coordinates are not supported")
    raw = np.asarray(values)
    if raw.dtype.kind not in "fiu" or np.iscomplexobj(raw):
        raise ValueError("Prior coordinates must be real numeric values")
    array = np.asarray(raw, dtype=float)
    if array.ndim < 1 or array.shape[-1] != len(names) or not np.isfinite(array).all():
        raise ValueError("Prior coordinates must be finite and match parameter order")
    return array, names


def prior_transform(unit_coordinates, priors, parameter_order=None):
    """Map normalized prior-CDF coordinates to physical parameter values."""
    coordinates, names = _coordinate_array(unit_coordinates, priors, parameter_order)
    if np.any(coordinates < 0) or np.any(coordinates > 1):
        raise ValueError("Prior CDF coordinates must lie between zero and one")
    result = np.empty(coordinates.shape, dtype=float)
    with np.errstate(over="ignore", under="ignore", invalid="ignore"):
        for index, name in enumerate(names):
            prior = priors[name]
            lower, upper = prior["lower"], prior["upper"]
            unit = coordinates[..., index]
            if prior["kind"] in bounded_priors.KINDS:
                values = bounded_priors.quantile(prior, unit)
            elif prior["kind"] == "uniform":
                values = lower * (1 - unit) + upper * unit
            elif prior["kind"] == "log_uniform":
                span = float(_log_ratio(upper, lower))
                values = (
                    lower + lower * np.expm1(unit * span)
                    if span <= np.log(1.5)
                    else np.exp(np.log(lower) + unit * span)
                )
            else:
                raise ValueError("Unsupported prior kind")
            # Floating-point log/exp at the largest finite endpoint can round
            # upward. The mathematical inverse CDF remains inside its support.
            result[..., index] = np.clip(values, lower, upper)
    if not np.isfinite(result).all():
        raise ValueError("The declared prior transform is not representable")
    return result


def inverse_prior_transform(physical_coordinates, priors, parameter_order=None):
    """Map physical parameter values to normalized prior-CDF coordinates."""
    values, names = _coordinate_array(physical_coordinates, priors, parameter_order)
    result = np.empty(values.shape, dtype=float)
    for index, name in enumerate(names):
        prior = priors[name]
        lower, upper = prior["lower"], prior["upper"]
        value = values[..., index]
        if np.any(value < lower) or np.any(value > upper):
            raise ValueError("Physical coordinates are outside their prior support")
        if prior["kind"] in bounded_priors.KINDS:
            result[..., index] = bounded_priors.cdf(prior, value)
        elif prior["kind"] == "uniform":
            result[..., index] = (value - lower) / (upper - lower)
        elif prior["kind"] == "log_uniform":
            result[..., index] = _log_ratio(value, lower) / _log_ratio(upper, lower)
        else:
            raise ValueError("Unsupported prior kind")
    return result


def log_prior(physical_coordinates, priors, parameter_order=None):
    """Normalized density in physical coordinates; outside support is -inf."""
    values, names = _coordinate_array(physical_coordinates, priors, parameter_order)
    result = np.zeros(values.shape[:-1], dtype=float)
    supported = np.ones(values.shape[:-1], dtype=bool)
    for index, name in enumerate(names):
        prior = priors[name]
        value = values[..., index]
        lower, upper = prior["lower"], prior["upper"]
        supported &= (value >= lower) & (value <= upper)
        if prior["kind"] in bounded_priors.KINDS:
            result += bounded_priors.log_density(prior, value)
        elif prior["kind"] == "uniform":
            result -= np.log(upper - lower)
        elif prior["kind"] == "log_uniform":
            supported &= value > 0
            with np.errstate(divide="ignore", invalid="ignore"):
                result -= np.log(value) + np.log(_log_ratio(upper, lower))
        else:
            raise ValueError("Unsupported prior kind")
    result = np.where(supported, result, -np.inf)
    return float(result) if result.ndim == 0 else result


def sampling_limits(
    frequency_bins, free_parameters, walkers, warmup_steps, sample_steps
):
    """Validate work/storage bounds before an ensemble/backend allocates."""
    frequency_bins = _integer(frequency_bins, "Frequency bins", 1, MAX_FREQUENCY_BINS)
    free_parameters = _integer(
        free_parameters, "Free parameters", 1, builder.MAX_PARAMETERS
    )
    walkers = _integer(walkers, "Walkers", max(4, 2 * free_parameters), MAX_WALKERS)
    if walkers % 2:
        raise ValueError("Use an even number of ensemble walkers")
    warmup_steps = _integer(warmup_steps, "Warmup steps", 20, 10_000)
    sample_steps = _integer(sample_steps, "Retained steps", 20, 20_000)
    total_draws = walkers * (warmup_steps + sample_steps)
    retained_draws = walkers * sample_steps
    cells = (free_parameters + 3) * total_draws
    work = total_draws * frequency_bins
    if total_draws > MAX_TOTAL_DRAWS or retained_draws > MAX_RETAINED_DRAWS:
        raise ValueError("Reduce walkers or steps to stay within posterior draw limits")
    if cells > MAX_TOTAL_PARAMETER_CELLS:
        raise ValueError(
            "Reduce walkers or steps to stay within posterior storage limits"
        )
    if work > MAX_LIKELIHOOD_CELLS:
        raise ValueError(
            "Reduce the fitted band, walkers or steps for bounded sampling work"
        )
    return {
        "warmup_steps": warmup_steps,
        "sample_steps": sample_steps,
        "walkers": walkers,
        "thin_by": 1,
        "retained_draws": retained_draws,
        "total_draws": total_draws,
        "free_parameters": free_parameters,
        "frequency_bins": frequency_bins,
        "stored_parameter_cells": retained_draws * (free_parameters + 3),
        "total_parameter_cells": cells,
        "likelihood_bin_work": work,
        "warmup_stored": False,
    }


def _moments(values):
    scale = float(np.max(np.abs(values)))
    if scale == 0:
        return 0.0, 0.0
    normalized = values / scale
    return float(scale * np.mean(normalized)), float(scale * np.std(normalized, ddof=1))


def chain_diagnostics(chain, parameter_names, acceptance_fraction, priors=None):
    """Heuristic mean-sampling precision, never a proof of mode exploration."""
    import emcee

    psd_groups.require_unmasked(chain, acceptance_fraction)
    if np.ma.isMaskedArray(chain):
        raise ValueError("Masked posterior chains are not supported")
    values = np.asarray(chain)
    names = list(parameter_names)
    if (
        values.ndim != 3
        or values.shape[2] != len(names)
        or values.shape[0] < 2
        or values.shape[1] < 2
        or values.dtype.kind not in "fiu"
        or not np.isfinite(values).all()
        or not names
        or len(set(names)) != len(names)
    ):
        raise ValueError("Diagnostics require a finite step/walker/parameter chain")
    values = np.asarray(values, dtype=float)
    if np.shape(acceptance_fraction) != (values.shape[1],):
        raise ValueError("Acceptance fractions must match the ensemble walkers")
    acceptance = np.asarray(
        [_number(value, "Walker acceptance fraction") for value in acceptance_fraction]
    )
    if np.any((acceptance < 0) | (acceptance > 1)):
        raise ValueError("Acceptance fractions must match the ensemble walkers")
    result = {
        "status": "adequate",
        "reliable": True,
        "method": "integrated_autocorrelation_time",
        "per_parameter": [],
        "acceptance_fraction": acceptance.tolist(),
        "rhat": None,
        "warnings": [],
        "limitations": [
            "Autocorrelation, effective sample size and Monte Carlo errors are heuristic estimates for parameter means, not a proof of convergence or exploration of every mode.",
            "Walkers in one ensemble are not independent chains; R-hat is not computed from them. Independent ensembles and scientific prior checks remain advisable.",
            "Quantiles are conditional on the declared model and priors; finite-window effects and QPO detection significance are not calibrated.",
        ],
    }
    if np.mean(acceptance) < 0.05 or np.mean(acceptance) > 0.95:
        result["reliable"] = False
        result["warnings"].append(
            "The ensemble acceptance fraction is extreme; inspect mixing and the declared priors."
        )
    for index, name in enumerate(names):
        data = values[:, :, index]
        _, deviation = _moments(data.ravel())
        stuck_fraction = float(np.mean(np.all(np.diff(data, axis=0) == 0, axis=0)))
        tau, prefix_tau = None, None
        short = False
        if not stuck_fraction and deviation > 0:
            # IAT is unchanged by a constant physical-unit rescaling. Work at
            # order-one scale so FFT autocovariances do not overflow/underflow.
            autocorrelation_data = data / np.max(np.abs(data))
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                try:
                    estimate = emcee.autocorr.integrated_time(
                        autocorrelation_data, quiet=False
                    )
                except emcee.autocorr.AutocorrError as error:
                    estimate = error.tau
                    short = True
                if (
                    np.size(estimate) == 1
                    and np.isfinite(estimate[0])
                    and estimate[0] > 0
                ):
                    tau = float(estimate[0])
                if values.shape[0] >= 8:
                    try:
                        prefix = emcee.autocorr.integrated_time(
                            autocorrelation_data[: len(data) // 2], quiet=False
                        )
                    except emcee.autocorr.AutocorrError as error:
                        prefix = error.tau
                    if (
                        np.size(prefix) == 1
                        and np.isfinite(prefix[0])
                        and prefix[0] > 0
                    ):
                        prefix_tau = float(prefix[0])
        # Negative autocorrelation can legitimately give ESS greater than the
        # number of stored draws; this is a mean-estimation diagnostic.
        ess = float(data.size / tau) if tau is not None else None
        mcse = float(deviation / np.sqrt(ess)) if ess is not None else None
        if mcse is not None and (not np.isfinite(mcse) or mcse <= 0):
            mcse = None
        steps_per_tau = float(len(data) / tau) if tau is not None else None
        stable = (
            tau is not None
            and prefix_tau is not None
            and abs(prefix_tau - tau) / tau <= 0.2
        )
        adequate = (
            not stuck_fraction
            and not short
            and steps_per_tau is not None
            and steps_per_tau >= 50
            and stable
        )
        if not adequate:
            result["reliable"] = False
            result["warnings"].append(
                f"{name}: the chain is short, stuck or has unstable autocorrelation; summaries are provisional."
            )
        boundary_fraction = 0.0
        if priors is not None:
            coordinates = inverse_prior_transform(values, priors, names)[:, :, index]
            lower, upper = np.quantile(coordinates, [0.025, 0.975])
            edge = 0.02 * (upper - lower)
            boundary_fraction = float(
                np.mean((coordinates <= edge) | (coordinates >= 1 - edge))
            )
            if boundary_fraction > 0.01:
                result["warnings"].append(
                    f"{name}: posterior draws extend near a declared prior boundary; inspect prior sensitivity."
                )
        result["per_parameter"].append(
            {
                "name": name,
                "autocorrelation_time": tau,
                "effective_sample_size": ess,
                "mcse_mean": mcse,
                "steps_per_tau": steps_per_tau,
                "boundary_fraction": boundary_fraction,
                "stuck_walker_fraction": stuck_fraction,
                "autocorrelation_stable": bool(stable),
            }
        )
    result["status"] = "adequate" if result["reliable"] else "insufficient"
    result["warnings"] = list(dict.fromkeys(result["warnings"]))
    return result


def _seed(seed, tag):
    return int(
        np.random.SeedSequence([seed, tag]).generate_state(1, dtype=np.uint32)[0]
    )


def _random_state(value):
    algorithm, keys, position, has_gauss, cached = value
    return {
        "algorithm": algorithm,
        "keys": keys.tolist(),
        "position": int(position),
        "has_gauss": int(has_gauss),
        "cached_gaussian": float(cached),
    }


def _initial_cloud(rows, priors, walkers, frequency, power, generator):
    names = [row["name"] for row in rows if not row["fixed"]]
    fitted = np.asarray([row["value"] for row in rows if not row["fixed"]])
    center = inverse_prior_transform(fitted, priors, names)
    scales = []
    power_scale = float(np.median(power))
    for index, row in enumerate(row for row in rows if not row["fixed"]):
        prior = priors[row["name"]]
        lower, upper = prior["lower"], prior["upper"]
        value = row["value"]
        if (value > lower and center[index] <= 0) or (
            value < upper and center[index] >= 1
        ):
            raise ValueError(
                "The initial fit cannot be resolved in this prior's CDF coordinates; choose a narrower prior or log-uniform support"
            )
        standard_error = row.get("standard_error")
        if standard_error is not None and standard_error > 0:
            physical_scale = standard_error * 0.25
        elif row["name"] in {"continuum_index", "steepening"}:
            physical_scale = min((upper - lower) * 0.05, max(abs(value), 1.0) * 0.05)
        elif row["name"].endswith(("_frequency", "_fwhm")):
            physical_scale = (
                max(abs(value), float(np.median(np.diff(frequency)))) * 0.05
            )
        else:
            physical_scale = max(abs(value), power_scale) * 0.05
        low = max(lower, value - physical_scale)
        high = min(upper, value + physical_scale)
        pair = np.tile(fitted, (2, 1))
        pair[:, index] = [low, high]
        transformed = inverse_prior_transform(pair, priors, names)[:, index]
        scale = float((transformed[1] - transformed[0]) * 0.25)
        if not scale > 0 or not np.isfinite(scale):
            raise ValueError(
                "The initial ensemble cannot be represented inside the declared priors"
            )
        scales.append(scale)
    scales = np.asarray(scales)
    result = np.empty((walkers, len(names)))
    for walker in range(walkers):
        for attempt in range(1000):
            unit = center + generator.normal(size=len(names)) * scales
            if np.all((unit > 0) & (unit < 1)):
                result[walker] = unit
                break
        else:
            raise ValueError(
                "Could not initialize independent walkers inside the priors"
            )
    return result


def _predictive_shapes(averages, n_bins):
    psd_groups.require_unmasked(averages)
    if isinstance(averages, (tuple, list)) and any(
        isinstance(value, (bool, np.bool_)) for value in averages
    ):
        raise ValueError("Averaging factors must be real and aligned with frequency bins")
    raw = np.asarray(averages)
    if raw.ndim == 0:
        shape = _number(averages, "Averaging factor")
        if shape <= 0:
            raise ValueError("Averaging factor must be positive")
        return shape
    if raw.shape != (n_bins,) or raw.dtype.kind not in "fiu":
        raise ValueError("Averaging factors must be real and aligned with frequency bins")
    shapes = np.asarray(raw, dtype=float)
    if not np.isfinite(shapes).all() or np.any(shapes <= 0):
        raise ValueError("Averaging factors must be positive and finite")
    return shapes


def posterior_predictive(
    frequency,
    model,
    parameters,
    parameter_order,
    chain,
    averages,
    *,
    draws,
    seed,
    should_cancel=None,
):
    """Full-frequency conditional bands using bounded temporary matrix tiles."""
    rows = _parameter_rows(model, parameters)
    names = list(parameter_order)
    psd_groups.require_unmasked(chain, frequency)
    if np.ma.isMaskedArray(chain) or np.ma.isMaskedArray(frequency):
        raise ValueError("Masked predictive inputs are not supported")
    raw_chain = np.asarray(chain)
    if raw_chain.dtype.kind not in "fiu":
        raise ValueError("Predictive chain values must be real numeric values")
    values = np.asarray(raw_chain, dtype=float)
    if (
        values.ndim != 3
        or values.shape[2] != len(names)
        or not values.size
        or not np.isfinite(values).all()
    ):
        raise ValueError("Predictive simulation requires a finite posterior chain")
    if len(set(names)) != len(names) or set(names) != {
        row["name"] for row in rows if not row["fixed"]
    }:
        raise ValueError("Predictive parameter order must match free parameters")
    draws = _integer(draws, "Predictive draws", 1, MAX_PREDICTIVE_DRAWS)
    seed = _integer(seed, "Predictive seed", 0, 2**32 - 1)
    initial = {row["name"]: row["value"] for row in rows}
    evaluate_model(frequency, model, initial)
    frequencies = np.asarray(frequency, dtype=float)
    if not 1 <= len(frequencies) <= MAX_FREQUENCY_BINS:
        raise ValueError("Predictive frequency count exceeds its supported limit")
    shape = _predictive_shapes(averages, len(frequencies))
    generator = np.random.default_rng(seed)
    flattened = values.reshape(-1, len(names))
    indices = generator.integers(0, len(flattened), size=draws, dtype=np.int64)
    selected = flattened[indices]
    mean_bands = np.empty((len(QUANTILE_LEVELS), len(frequencies)))
    power_bands = np.empty_like(mean_bands)
    tile_columns = max(1, PREDICTIVE_TILE_CELLS // draws)
    for start in range(0, len(frequencies), tile_columns):
        if should_cancel is not None and should_cancel():
            raise FitCancelled("Posterior predictive calculation was cancelled")
        stop = min(len(frequencies), start + tile_columns)
        means = np.empty((draws, stop - start))
        for index, sampled in enumerate(selected):
            parameters_at_draw = {**initial, **dict(zip(names, sampled))}
            means[index] = evaluate_model(
                frequencies[start:stop], model, parameters_at_draw
            )
        # Gamma(shape=m, scale=mean/m), written as a unit-mean draw times
        # mean to avoid scale underflow for high m and small power units.
        tile_shape = shape if np.ndim(shape) == 0 else shape[start:stop]
        observed = means * generator.gamma(tile_shape, 1.0 / tile_shape, size=means.shape)
        if not np.isfinite(observed).all() or np.any(observed <= 0):
            raise ValueError(
                "Posterior predictive powers are not representable in float64"
            )
        mean_bands[:, start:stop] = np.quantile(means, QUANTILE_LEVELS, axis=0)
        power_bands[:, start:stop] = np.quantile(observed, QUANTILE_LEVELS, axis=0)
    if should_cancel is not None and should_cancel():
        raise FitCancelled("Posterior predictive calculation was cancelled")
    return {
        "levels": list(QUANTILE_LEVELS),
        "mean_model_quantiles": mean_bands,
        "observed_power_quantiles": power_bands,
        "draw_indices": indices,
        "draws": draws,
        "seed": seed,
        "tile_cells": PREDICTIVE_TILE_CELLS,
    }


def sample_psd_posterior(
    frequency,
    power,
    averages,
    model,
    parameters,
    priors,
    *,
    walkers=32,
    warmup_steps=500,
    sample_steps=2000,
    seed=0,
    predictive_draws=256,
    grouping=None,
    should_cancel: Callable[[], bool] | None = None,
    emit=None,
):
    """Sample a declared PSD posterior, preserving full physical densities."""
    import emcee

    rows = _parameter_rows(model, parameters)
    validated_priors = validate_priors(model, rows, priors)
    names = [row["name"] for row in rows if not row["fixed"]]
    psd_groups.require_unmasked(frequency, power)
    if np.ma.isMaskedArray(frequency) or np.ma.isMaskedArray(power):
        raise ValueError("Masked posterior inputs are not supported")
    observed = np.asarray(power)
    initial = {row["name"]: row["value"] for row in rows}
    initial_mean = evaluate_model(frequency, model, initial)
    frequencies = np.asarray(frequency, dtype=float)
    shape = _number(averages, "Averaging factor")
    if shape <= 0:
        raise ValueError("Averaging factor must be positive")
    if grouping is not None:
        if not isinstance(grouping, Mapping):
            raise ValueError("Grouped posterior geometry must be a mapping")
        expected = psd_groups.geometry(frequencies, shape, grouping.get("bin_counts"),
                                      grouping.get("fourier_resolution"))
        if dict(grouping) != expected:
            raise ValueError("Invalid grouped posterior Fourier geometry")
        shape = psd_groups.effective_averages({"m": shape, "grouping": expected})
    gamma_log_likelihood(observed, initial_mean, shape)
    observed = np.asarray(observed, dtype=float)
    limits = sampling_limits(
        len(frequencies), len(names), walkers, warmup_steps, sample_steps
    )
    seed = _integer(seed, "Sampler seed", 0, 2**32 - 1)
    predictive_draws = _integer(
        predictive_draws, "Predictive draws", 16, MAX_PREDICTIVE_DRAWS
    )
    cancel = should_cancel or (lambda: False)

    def check_cancelled():
        if cancel():
            raise FitCancelled("Posterior sampling was cancelled")

    check_cancelled()
    initialization_seed = _seed(seed, 1)
    predictive_seed = _seed(seed, 2)
    coordinates = _initial_cloud(
        rows,
        validated_priors,
        walkers,
        frequencies,
        observed,
        np.random.default_rng(initialization_seed),
    )
    random = np.random.RandomState(seed)
    initial_random_state = random.get_state()

    def probability(unit):
        check_cancelled()
        if not np.isfinite(unit).all() or np.any(unit <= 0) or np.any(unit >= 1):
            return -np.inf, -np.inf, -np.inf
        try:
            physical = prior_transform(unit, validated_priors, names)
            mean = evaluate_model(
                frequencies, model, {**initial, **dict(zip(names, physical))}
            )
            likelihood = gamma_log_likelihood(observed, mean, shape)
            prior = log_prior(physical, validated_priors, names)
        except (ValueError, FloatingPointError, OverflowError):
            return -np.inf, -np.inf, -np.inf
        return likelihood, likelihood, prior

    sampler = emcee.EnsembleSampler(
        walkers,
        len(names),
        probability,
        moves=emcee.moves.StretchMove(),
        blobs_dtype=[("log_likelihood", float), ("log_prior", float)],
    )
    state = emcee.State(coordinates, random_state=initial_random_state)
    for step, state in enumerate(
        sampler.sample(state, iterations=warmup_steps, store=False)
    ):
        check_cancelled()
        if emit is not None and (step % 10 == 0 or step + 1 == warmup_steps):
            emit(
                "progress",
                (
                    0.05 + 0.3 * (step + 1) / warmup_steps,
                    f"Warmup: {step + 1}/{warmup_steps} steps",
                ),
            )
    sampler.reset()
    for step, state in enumerate(
        sampler.sample(
            state, iterations=sample_steps, store=True, skip_initial_state_check=True
        )
    ):
        check_cancelled()
        if emit is not None and (step % 10 == 0 or step + 1 == sample_steps):
            emit(
                "progress",
                (
                    0.35 + 0.45 * (step + 1) / sample_steps,
                    f"Sampling: {step + 1}/{sample_steps} retained steps",
                ),
            )
    check_cancelled()
    chain = prior_transform(sampler.get_chain(), validated_priors, names)
    blobs = sampler.get_blobs()
    likelihoods = np.array(blobs["log_likelihood"], dtype=float, copy=True)
    prior_values = np.array(blobs["log_prior"], dtype=float, copy=True)
    posterior_values = likelihoods + prior_values
    if any(
        not np.isfinite(array).all()
        for array in (chain, likelihoods, prior_values, posterior_values)
    ):
        raise ValueError(
            "The retained posterior contains nonfinite values; no posterior product was produced"
        )
    diagnostics = chain_diagnostics(
        chain, names, sampler.acceptance_fraction, validated_priors
    )
    summaries = []
    for index, name in enumerate(names):
        data = chain[:, :, index].ravel()
        mean, deviation = _moments(data)
        quantiles = np.quantile(data, QUANTILE_LEVELS)
        summaries.append(
            {
                "name": name,
                "mean": mean,
                "sd": deviation,
                "mcse_mean": diagnostics["per_parameter"][index]["mcse_mean"],
                **dict(
                    zip(("q025", "q16", "q50", "q84", "q975"), map(float, quantiles))
                ),
            }
        )
    if emit is not None:
        emit("progress", (0.85, "Calculating conditional posterior predictive bands"))
    prediction = posterior_predictive(
        frequencies,
        model,
        rows,
        names,
        chain,
        shape,
        draws=predictive_draws,
        seed=predictive_seed,
        should_cancel=cancel,
    )
    check_cancelled()
    messages = list(diagnostics["warnings"])
    for width in builder.width_names(model):
        minimum_width = (
            float(np.min(chain[:, :, names.index(width)]))
            if width in names
            else initial[width]
        )
        resolution = (
            max(expected["bin_counts"]) * expected["fourier_resolution"]
            if grouping is not None
            else float(np.median(np.diff(frequencies))) if len(frequencies) > 1 else 0
        )
        if minimum_width < resolution:
            messages.append(
                "Posterior Lorentzian widths extend below the "
                + ("widest Fourier group" if grouping is not None else "original frequency resolution")
                + "; the bin-center model does not resolve their physical widths."
            )
            break
    messages.append(
        "Posterior summaries and predictive bands are conditional on the declared priors and bin-center Gamma model; they are not calibrated QPO significance or finite-window confidence coverage."
    )
    if grouping is not None:
        messages.append("Grouped Gamma posterior uses temporal averaging times the original Fourier count in each bin; model variation within a group is not integrated.")
    return {
        **({"grouping": expected} if grouping is not None else {}),
        "model": model,
        "reference_frequency": 1.0,
        "parameter_order": names,
        "parameters": deepcopy(rows),
        "priors": deepcopy(validated_priors),
        "chain": np.array(chain, dtype=float, copy=True),
        "log_likelihood": likelihoods,
        "log_prior": prior_values,
        "log_posterior": posterior_values,
        "summaries": summaries,
        "diagnostics": diagnostics,
        "predictive": prediction,
        "sampling": {
            "algorithm": "emcee.StretchMove",
            "sampler_version": emcee.__version__,
            "coordinates": "unit_prior_cdf",
            **limits,
        },
        "density_convention": {
            "sampler_target": "Full normalized Gamma log likelihood in unit-prior CDF coordinates",
            "physical_prior": "Normalized independent physical-coordinate prior density",
            "physical_log_posterior": "Log likelihood plus log prior; unnormalized posterior density, with evidence not computed",
            "coordinate_jacobian": "The inverse-prior-CDF Jacobian cancels the normalized physical prior in the unit-cube target",
        },
        "rng": {
            "sampler_algorithm": "MT19937",
            "sampler_seed": seed,
            "initial_state": _random_state(initial_random_state),
            "final_state": _random_state(sampler.random_state),
            "initialization": {"algorithm": "PCG64", "seed": initialization_seed},
            "predictive": {"algorithm": "PCG64", "seed": predictive_seed},
        },
        "warnings": list(dict.fromkeys(messages)),
    }
