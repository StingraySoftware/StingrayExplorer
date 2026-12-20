"""Declared posterior-predictive PSD refits and QPO-candidate assessments.

The reference experiment is conditional on an empirical, already validated
continuum posterior and an independent-bin Gamma PSD model.  Its tail areas
are posterior-predictive checks, not posterior model probabilities or assumed
uniform frequentist p-values.  No observed-data fit is substituted for a
replicate refit, and failed experiments are never silently discarded.
"""

from collections.abc import Callable, Mapping
from copy import deepcopy
from decimal import Decimal, localcontext
from numbers import Real

import numpy as np
from scipy.stats import beta

from . import bounded_priors
from .psd_groups import require_unmasked
from .psd_fit_math import (
    FitCancelled,
    _configured_parameters,
    _derivatives,
    _parameter_scales,
    _uncertainty,
    evaluate_model,
    fit_psd,
    gamma_log_likelihood,
)

NULL_MODEL = "power_law_constant"
ALTERNATIVE_MODEL = "power_law_lorentzian_constant"
NULL_PARAMETER_ORDER = ("noise", "continuum_amplitude", "continuum_index")
ALTERNATIVE_PARAMETER_ORDER = (
    *NULL_PARAMETER_ORDER,
    "lorentzian_amplitude",
    "lorentzian_frequency",
    "lorentzian_fwhm",
)
MIN_SIMULATIONS = 32
MAX_SIMULATIONS = 2048
MAX_ASSESSMENT_BINS = 8192
MAX_ASSESSMENT_WORK = 500_000_000
LRT_NEGATIVE_TOLERANCE = 1e-8
TAIL_CONFIDENCE = 0.95
PROTOCOL_VERSION = "posterior_predictive_refit_v1"
SEARCH_STRATEGY = "bounds_derived_embedded_null_then_data_dependent_starts_v1"
RNG_ALGORITHM = "SeedSequence.spawn(2); PCG64 selection then sequential Gamma powers v1"
INVALID_TRIAL_CONVENTION = (
    "A false success flag invalidates all fitted parameter and statistic slots; "
    "those finite slots are zero placeholders, not measured zero evidence. "
    "Generating parameters and posterior draw indices remain valid for every trial."
)
LIMITATIONS = [
    "Tail areas are posterior-predictive checks conditional on the declared priors, empirical continuum posterior and independent-bin Gamma model; they are not posterior model probabilities or assumed uniform frequentist p-values.",
    "Monte Carlo intervals describe the replicated experiment conditional on the fixed empirical posterior; they do not include approximation error from a finite or correlated MCMC chain.",
    "The same declared bounded, deterministic multi-start optimizer is used on observed and replicated spectra; it does not guarantee finding every likelihood mode or the global optimum.",
    "The PSD model is evaluated at Fourier-bin centers without observation-window convolution or frequency-bin integration; this experiment does not establish observation-window calibration or a universal physical QPO false-alarm probability.",
    "Search bounds and fixed templates are part of the declared experiment. Data-dependent choices outside that recorded experiment are not included in its trial accounting.",
]


def _number(value, label):
    if (
        isinstance(value, (bool, np.bool_))
        or not isinstance(value, Real)
        or not np.isfinite(value)
        or not np.isfinite(float(value))
    ):
        raise ValueError(f"{label} must be a finite real number")
    return float(value)


def _integer(value, label, lower, upper):
    if (
        isinstance(value, (bool, np.bool_))
        or not isinstance(value, (int, np.integer))
        or not lower <= value <= upper
    ):
        raise ValueError(f"{label} must be an integer between {lower} and {upper}")
    return int(value)


def _positive_vector(value, label):
    if np.ma.isMaskedArray(value) or np.ma.is_masked(value):
        raise ValueError(f"{label} cannot contain masked values")
    values = np.asarray(value)
    if (
        values.ndim != 1
        or not 1 <= values.size <= MAX_ASSESSMENT_BINS
        or values.dtype.kind not in "fiu"
        or not np.isfinite(values).all()
        or np.any(values <= 0)
    ):
        raise ValueError(f"{label} must be a finite positive real vector")
    cast = values.astype(float)
    if not np.isfinite(cast).all() or not np.array_equal(
        cast.astype(values.dtype), values
    ):
        raise ValueError(f"{label} must be exactly representable in float64")
    return cast


def evaluated_observed_power(record):
    """Use the declared float64 model evaluation without altering raw powers."""
    from .fit_products import validate_power_evaluation_encoding

    raw = record.get("power")
    encoding = record.get("power_evaluation_encoding")
    if encoding is not None:
        validate_power_evaluation_encoding(raw, encoding, record.get("warnings", []))
        if encoding.get("normalization") != record.get("norm"):
            raise ValueError("The normalized power evaluation disagrees with the fit")
        raw = np.asarray(raw, dtype=float)
    return _positive_vector(raw, "Observed powers")


def _identity(value, label):
    if not isinstance(value, Mapping) or any(
        not isinstance(value.get(key), str) or not value[key].strip()
        for key in ("name", "result_id", "backend_session_id")
    ):
        raise ValueError(f"The {label} scientific identity is unavailable")
    return {key: value[key] for key in ("name", "result_id", "backend_session_id")}


def _configuration(fit, names):
    rows = fit.get("parameters")
    if (
        not isinstance(rows, list)
        or any(not isinstance(row, Mapping) for row in rows)
        or [row.get("name") for row in rows] != list(names)
    ):
        raise ValueError("Fit parameters must use the canonical model order")
    result = {}
    for row in rows:
        name = row["name"]
        fixed = row.get("fixed")
        if not isinstance(fixed, bool):
            raise ValueError(f"The fixed status for {name} must be boolean")
        value, lower, upper = (
            _number(row.get(key), f"{name} {key}")
            for key in ("value", "lower", "upper")
        )
        if (
            lower > upper
            or (not fixed and lower == upper)
            or not lower <= value <= upper
        ):
            raise ValueError(f"The saved {name} values and bounds are incompatible")
        if name != "continuum_index" and lower < 0:
            raise ValueError(f"The lower bound for {name} must be nonnegative")
        if name in {"noise", "lorentzian_fwhm"} and lower <= 0:
            raise ValueError(f"The lower bound for {name} must be positive")
        result[name] = {"value": value, "lower": lower, "upper": upper, "fixed": fixed}
    return result


def validate_assessment_budget(simulations, bins, max_iterations, starts):
    """Return the declared conservative fit-cell estimate before worker admission."""
    simulations = _integer(simulations, "Simulations", MIN_SIMULATIONS, MAX_SIMULATIONS)
    bins = _integer(bins, "Frequency bins", 3, MAX_ASSESSMENT_BINS)
    max_iterations = _integer(max_iterations, "Maximum iterations", 20, 3000)
    starts = _integer(starts, "Starting attempts", 1, 5)
    work = (simulations + 1) * bins * starts * max_iterations * 2
    if work > MAX_ASSESSMENT_WORK:
        raise ValueError(
            "The requested simulations, bins and fit controls exceed the assessment work limit; "
            "reduce the simulation controls or fit a smaller declared frequency band"
        )
    return work


def validate_assessment_inputs(null_fit, alternative_fit, posterior):
    """Validate the numerical protocol after canonical product validation outside.

    The service/storage layer remains responsible for full saved-schema and
    cryptographic snapshot validation.  This pure layer validates every value
    used by the experiment and never mutates or truncates its captured inputs.
    """
    if not all(
        isinstance(value, Mapping) for value in (null_fit, alternative_fit, posterior)
    ):
        raise ValueError(
            "Assessment requires two stored fits and a full continuum posterior"
        )
    if any("grouping" in product for product in (null_fit, alternative_fit, posterior)):
        raise ValueError("Assessment requires original, ungrouped Fourier bins")
    if (
        null_fit.get("model") != NULL_MODEL
        or alternative_fit.get("model") != ALTERNATIVE_MODEL
    ):
        raise ValueError(
            "Compare a power-law-plus-constant continuum with that continuum plus one Lorentzian"
        )
    null_identity = _identity(null_fit, "continuum fit")
    alternative_identity = _identity(alternative_fit, "alternative fit")
    if null_identity["result_id"] == alternative_identity["result_id"]:
        raise ValueError("The continuum and alternative must be distinct stored fits")
    source = _identity(null_fit.get("parent"), "source spectrum")
    if (
        _identity(alternative_fit.get("parent"), "alternative source spectrum")
        != source
    ):
        raise ValueError("Both fits must refer to the exact same original spectrum")
    # array_equal compares underlying values even when a bin is withheld.
    for product in (null_fit, alternative_fit, posterior):
        require_unmasked(product.get("freq"), product.get("power"), product.get("m"))
    raw_frequency = np.asarray(null_fit.get("freq"))
    if raw_frequency.ndim == 1 and raw_frequency.size > MAX_ASSESSMENT_BINS:
        raise ValueError(
            f"PSD assessment is limited to {MAX_ASSESSMENT_BINS} fitted bins; create a fit over a smaller declared frequency band without silently rebinning or dropping bins"
        )
    frequency = _positive_vector(null_fit.get("freq"), "Frequency bins")
    raw_power = np.asarray(null_fit.get("power"))
    power = evaluated_observed_power(null_fit)
    encoding = null_fit.get("power_evaluation_encoding")
    if (
        frequency.size < 3
        or frequency.shape != power.shape
        or np.any(np.diff(frequency) <= 0)
    ):
        raise ValueError("Frequency bins and powers must be aligned and ordered")
    resolution = float(np.median(np.diff(frequency)))
    if not np.allclose(np.diff(frequency), resolution, rtol=1e-7, atol=0):
        raise ValueError("Assessment requires original uniformly spaced Fourier bins")
    m = _number(null_fit.get("m"), "Temporal averaging factor")
    if m < 1 or not m.is_integer() or m > 2**53 - 1:
        raise ValueError(
            "Assessment requires an original integer temporal averaging factor"
        )
    norm = null_fit.get("norm")
    if norm not in {"leahy", "frac", "abs", "none"}:
        raise ValueError("Assessment requires a supported PSD normalization")
    for fit in (null_fit, alternative_fit):
        if fit.get("convergence", {}).get("success") is not True:
            raise ValueError(
                "Assessment requires two successfully optimized stored fits"
            )
        if (
            fit.get("m") != m
            or fit.get("norm") != norm
            or not np.array_equal(fit.get("freq"), frequency)
            or not np.array_equal(fit.get("power"), raw_power)
            or fit.get("power_evaluation_encoding") != encoding
            or (encoding is not None and np.asarray(fit.get("power")).dtype != raw_power.dtype)
        ):
            raise ValueError(
                "Both fits must use identical observations, fitted bins, normalization and averaging"
            )
    null_parameters = _configuration(null_fit, NULL_PARAMETER_ORDER)
    alternative_parameters = _configuration(
        alternative_fit, ALTERNATIVE_PARAMETER_ORDER
    )
    for name in NULL_PARAMETER_ORDER:
        null_row, alternative_row = null_parameters[name], alternative_parameters[name]
        if any(
            null_row[key] != alternative_row[key] for key in ("lower", "upper", "fixed")
        ) or (null_row["fixed"] and null_row["value"] != alternative_row["value"]):
            raise ValueError(
                "The alternative must contain the exact continuum family, bounds and fixed values"
            )
    amplitude = alternative_parameters["lorentzian_amplitude"]
    if amplitude["fixed"] or amplitude["lower"] != 0 or amplitude["upper"] <= 0:
        raise ValueError(
            "The Lorentzian amplitude must be free with a zero lower bound and positive upper bound"
        )
    centroid = alternative_parameters["lorentzian_frequency"]
    width = alternative_parameters["lorentzian_fwhm"]
    centroid_interval = (
        [centroid["value"], centroid["value"]]
        if centroid["fixed"]
        else [centroid["lower"], centroid["upper"]]
    )
    if centroid_interval[0] < frequency[0] or centroid_interval[1] > frequency[-1]:
        raise ValueError(
            "The declared Lorentzian centroid search or fixed template must lie within the fitted frequency band"
        )
    minimum_width = width["value"] if width["fixed"] else width["lower"]
    if minimum_width < resolution and not np.isclose(
        minimum_width, resolution, rtol=1e-12, atol=0
    ):
        raise ValueError(
            "Assessment requires Lorentzian widths at least as large as the original Fourier resolution"
        )
    if posterior.get("schema") != "stingray-explorer.psd-posterior.v1":
        raise ValueError(
            "Choose the canonical full continuum posterior, not a bounded display preview"
        )
    _identity(posterior, "continuum posterior")
    if (
        posterior.get("model") != NULL_MODEL
        or posterior.get("parent_fit") != null_identity
        or posterior.get("source_spectrum") != source
        or posterior.get("norm") != norm
        or posterior.get("m") != m
        or not np.array_equal(posterior.get("freq"), frequency)
        or not np.array_equal(posterior.get("power"), raw_power)
        or posterior.get("settings", {}).get("effective", {}).get("power_evaluation_encoding") != encoding
        or (encoding is not None and np.asarray(posterior.get("power")).dtype != raw_power.dtype)
    ):
        raise ValueError(
            "The continuum posterior must belong to the exact selected fit and observations"
        )
    diagnostics = posterior.get("diagnostics", {})
    if (
        diagnostics.get("status") != "adequate"
        or diagnostics.get("reliable") is not True
    ):
        raise ValueError(
            "Choose a full continuum posterior with verified adequate sampling diagnostics"
        )
    free = [name for name, row in null_parameters.items() if not row["fixed"]]
    if not free or posterior.get("parameter_order") != free:
        raise ValueError(
            "The continuum posterior parameter order disagrees with the selected fit"
        )
    posterior_rows = _configuration(posterior, NULL_PARAMETER_ORDER)
    if posterior_rows != null_parameters:
        raise ValueError(
            "The posterior's captured fit parameter values, bounds or fixed values changed"
        )
    priors = posterior.get("priors")
    if not isinstance(priors, Mapping) or set(priors) != set(free):
        raise ValueError(
            "The continuum posterior must declare every free parameter prior"
        )
    for name in free:
        prior = priors[name]
        bounded_priors.validate_shape(prior)
        lower, upper = (
            _number(prior.get(key), f"{name} prior {key}") for key in ("lower", "upper")
        )
        if lower >= upper or (prior["kind"] == "log_uniform" and lower <= 0):
            raise ValueError("The continuum posterior prior support is invalid")
        if (
            lower < null_parameters[name]["lower"]
            or upper > null_parameters[name]["upper"]
        ):
            raise ValueError(
                "Assessment requires continuum prior support contained within the declared continuum fit bounds; create a compatible fit/posterior without truncating this posterior"
            )
    if np.ma.isMaskedArray(posterior.get("chain")) or np.ma.is_masked(posterior.get("chain")):
        raise ValueError(
            "The full continuum posterior chain cannot contain masked values"
        )
    chain = np.asarray(posterior.get("chain"))
    if (
        chain.ndim != 3
        or chain.shape[0] < 2
        or chain.shape[1] < 4
        or chain.shape[2] != len(free)
        or chain.dtype.kind not in "fiu"
        or not np.isfinite(chain).all()
        or chain.shape[0] * chain.shape[1] > 200_000
    ):
        raise ValueError("The full continuum posterior chain is invalid")
    for index, name in enumerate(free):
        if np.any(chain[..., index] < priors[name]["lower"]) or np.any(
            chain[..., index] > priors[name]["upper"]
        ):
            raise ValueError(
                "The continuum posterior chain lies outside its declared prior support"
            )
    return {
        "version": PROTOCOL_VERSION,
        "method": "posterior_predictive_refit",
        "null_model": NULL_MODEL,
        "alternative_model": ALTERNATIVE_MODEL,
        "search_strategy": SEARCH_STRATEGY,
        "start_values": "Captured continuum fitted values; free Lorentzian centroid starts at the declared-bound midpoint and free width at the declared-bound geometric mean; alternate embedded-null first point then the existing deterministic data-dependent starts",
        "frequency_range": [float(frequency[0]), float(frequency[-1])],
        "frequency_resolution": resolution,
        "n_bins": int(frequency.size),
        "m": int(m),
        "norm": norm,
        "null_parameter_order": list(NULL_PARAMETER_ORDER),
        "alternative_parameter_order": list(ALTERNATIVE_PARAMETER_ORDER),
        "search": {
            "centroid_fixed": centroid["fixed"],
            "centroid_range": centroid_interval,
            "width_fixed": width["fixed"],
            "width_range": [width["value"], width["value"]]
            if width["fixed"]
            else [width["lower"], width["upper"]],
            "scope": "fixed_centroid_template"
            if centroid["fixed"]
            else "declared_centroid_band",
        },
        "statistic_definitions": {
            "lrt": "Twice the full Gamma log-likelihood improvement, evaluated by stable mean-ratio differences; a materially negative nested improvement fails the trial",
            "highest_outlier": "Maximum over the complete fitted frequency band of 2 * m * observed_power / refitted_null_mean_power",
            "tail_comparison": "replicate statistic >= observed statistic; ties count as exceedances",
        },
        "negative_lrt_tolerance": LRT_NEGATIVE_TOLERANCE,
        "invalid_trial_convention": INVALID_TRIAL_CONVENTION,
        "failure_policy": "All requested trials remain in the denominator; any failed whole-trial refit withholds the point tail estimate and widens the interval by treating failed outcomes as unknown",
        "tail_confidence": TAIL_CONFIDENCE,
        "limitations": list(LIMITATIONS),
    }


def highest_outlier(power, mean_model, averages, frequency):
    """Maximum standardized Gamma power, including its actual stored bin."""
    observed = _positive_vector(power, "Outlier powers")
    mean = _positive_vector(mean_model, "Outlier mean spectrum")
    frequencies = _positive_vector(frequency, "Outlier frequencies")
    m = _number(averages, "Averaging factor")
    if m <= 0 or observed.shape != mean.shape or observed.shape != frequencies.shape:
        raise ValueError(
            "Outlier powers, model and frequencies must align with positive averaging"
        )
    with np.errstate(over="ignore", invalid="ignore"):
        statistics = (
            2
            * np.longdouble(m)
            * observed.astype(np.longdouble)
            / mean.astype(np.longdouble)
        )
    if not np.isfinite(statistics).all() or np.any(statistics > np.finfo(float).max):
        raise ValueError("The highest-outlier statistic is not representable")
    index = int(np.argmax(statistics))
    return {
        "value": float(statistics[index]),
        "index": index,
        "frequency": float(frequencies[index]),
    }


def likelihood_ratio_statistic(power, null_mean, alternative_mean, averages):
    """Stable twice-Gamma-log-likelihood difference without density constants."""
    observed = _positive_vector(power, "Likelihood-ratio powers").astype(np.longdouble)
    null = _positive_vector(null_mean, "Null mean spectrum").astype(np.longdouble)
    alternative = _positive_vector(
        alternative_mean, "Alternative mean spectrum"
    ).astype(np.longdouble)
    m = _number(averages, "Averaging factor")
    if m <= 0 or observed.shape != null.shape or observed.shape != alternative.shape:
        raise ValueError(
            "Likelihood-ratio powers and models must align with positive averaging"
        )
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        delta = (alternative - null) / null
        residual = (observed - null) / null
        # The residual/delta rearrangement is intended for nearby means.
        # Near delta=-1 it would cancel two large terms; use explicit log
        # means and observed/mean ratios in that distant-model regime too.
        ordinary = np.isfinite(delta) & (np.abs(delta) < np.longdouble("0.1"))
        terms = np.empty(observed.shape, dtype=np.longdouble)
        ordinary_delta = delta[ordinary]
        fraction = ordinary_delta / (1 + ordinary_delta)
        part = -np.log1p(ordinary_delta) + fraction
        close = np.abs(ordinary_delta) < np.longdouble("0.001")
        if np.any(close):
            small = ordinary_delta[close]
            term = small * small
            stable = -term / 2
            for order in range(3, 17):
                term *= small
                stable += (
                    ((-1) ** (order + 1)) * np.longdouble(order - 1) / order * term
                )
            part[close] = stable
        terms[ordinary] = part + residual[ordinary] * fraction
        # Both means and their individual Gamma likelihoods can be finite
        # when their ratio overflows or rounds to zero.  Log differences and
        # separate observed/mean ratios cover that distant-model regime.
        far = ~ordinary
        quotient = null[far] / alternative[far]
        finite_quotient = np.isfinite(quotient) & (quotient > 0)
        logarithm = np.log(null[far]) - np.log(alternative[far])
        logarithm[finite_quotient] = np.log(quotient[finite_quotient])
        terms[far] = (
            logarithm + observed[far] / null[far] - observed[far] / alternative[far]
        )
        total = np.sum(terms, dtype=np.longdouble)
        magnitude = np.sum(np.abs(terms), dtype=np.longdouble)
        statistic = 2 * np.longdouble(m) * total
    if np.any(~finite_quotient) or (
        magnitude > 0 and abs(total) <= np.longdouble("1e-7") * magnitude
    ):
        # Opposing bins can cancel even when every near-model term is stable.
        # macOS arm64 longdouble has only float64 precision.  Re-evaluate this
        # rare cancellation case from the exact input floats; ordinary fits
        # retain the bounded vector calculation above.
        with localcontext() as context:
            largest = np.max(np.abs(terms))
            term_digits = (
                max(0, int(np.ceil(np.log10(largest))))
                if largest > 0 and np.isfinite(largest)
                else 308
            )
            multiplier_digits = max(0, int(np.ceil(np.log10(m))))
            context.prec = max(80, term_digits + multiplier_digits + 80)
            exact = Decimal(0)
            for sample, simple, complex_ in zip(observed, null, alternative):
                sample, simple, complex_ = (
                    Decimal.from_float(float(value))
                    for value in (sample, simple, complex_)
                )
                exact += (
                    simple.ln() - complex_.ln() + sample * (1 / simple - 1 / complex_)
                )
            statistic = float(2 * Decimal.from_float(m) * exact)
    if not np.isfinite(statistic) or abs(statistic) > np.finfo(float).max:
        raise ValueError("The likelihood-ratio statistic is not representable")
    return float(statistic)


def summarize_tail(observed, statistics, success, confidence=TAIL_CONFIDENCE):
    """Exact conditional binomial interval with failed trials as unknown outcomes."""
    observed = _number(observed, "Observed statistic")
    confidence = _number(confidence, "Monte Carlo confidence")
    if np.ma.is_masked(statistics) or np.ma.is_masked(success):
        raise ValueError("Tail statistics and trial outcomes cannot contain masked values")
    values = np.asarray(statistics)
    valid = np.asarray(success)
    if (
        observed < 0
        or not 0 < confidence < 1
        or values.ndim != 1
        or not 1 <= values.size <= MAX_SIMULATIONS
        or values.dtype.kind not in "fiu"
        or valid.dtype.kind != "b"
        or valid.shape != values.shape
        or not np.isfinite(values).all()
        or np.any(values < 0)
    ):
        raise ValueError("Tail statistics, success mask or confidence are invalid")
    count = int(values.size)
    successful = int(np.count_nonzero(valid))
    failed = count - successful
    exceedances = int(np.count_nonzero(valid & (values >= observed)))
    alpha = (1 - confidence) / 2
    lower = (
        0.0
        if exceedances == 0
        else float(beta.ppf(alpha, exceedances, count - exceedances + 1))
    )
    maximum_exceedances = exceedances + failed
    upper = (
        1.0
        if maximum_exceedances == count
        else float(
            beta.ppf(1 - alpha, maximum_exceedances + 1, count - maximum_exceedances)
        )
    )
    return {
        "observed": observed,
        "exceedances": exceedances,
        "successful_trials": successful,
        "failed_trials": failed,
        "total_trials": count,
        "estimate": exceedances / count if failed == 0 else None,
        "interval": [lower, upper],
        "confidence": confidence,
        "method": "clopper_pearson_with_unknown_failures",
        "status": "complete" if failed == 0 else "incomplete",
        "resolution": 1 / count,
        "zero_exceedances": exceedances == 0,
        "interpretation": "Conditional replicated-experiment Monte Carlo interval over the fixed empirical posterior; MCMC approximation uncertainty is not included",
    }


def _fit_diagnostics(result):
    return {
        **deepcopy(result["convergence"]),
        "warnings": list(result.get("warnings", [])),
    }


def alternative_refit_parameters(
    null_parameters, alternative_parameters, null_fitted_values
):
    """Restore the exact bounds-derived embedded-null first search point."""
    configured = deepcopy(alternative_parameters)
    for name in NULL_PARAMETER_ORDER:
        configured[name]["value"] = _number(
            null_fitted_values[name], f"Refitted {name}"
        )
    configured["lorentzian_amplitude"]["value"] = 0.0
    centroid = configured["lorentzian_frequency"]
    width = configured["lorentzian_fwhm"]
    if not centroid["fixed"]:
        centroid["value"] = centroid["lower"] / 2 + centroid["upper"] / 2
    if not width["fixed"]:
        with np.errstate(over="ignore", under="ignore"):
            width["value"] = float(
                np.clip(
                    np.exp(np.log(width["lower"]) / 2 + np.log(width["upper"]) / 2),
                    width["lower"],
                    width["upper"],
                )
            )
    # Validate the constructed point without trusting caller-supplied scales.
    _configured_parameters(NULL_MODEL, null_parameters)
    _configured_parameters(ALTERNATIVE_MODEL, configured)
    return configured


def validate_refit_stationarity(
    frequency, power, averages, model, parameters, fitted_values, convergence
):
    """Check a stored successful refit analytically, without rerunning an optimizer.

    KKT checks use the original fit's coordinate transformation, scales derived
    from the replayed powers and configured starts, projected-gradient stopping
    threshold, and full Gamma observed-Hessian precision guard.  A stationary
    point is not a certificate of a global maximum or a replay of search paths.
    """
    frequencies = _positive_vector(frequency, "Refit frequencies")
    observed = _positive_vector(power, "Refit powers")
    m = _number(averages, "Refit averaging factor")
    if frequencies.shape != observed.shape or m <= 0:
        raise ValueError("Refit powers, frequencies and averaging are invalid")
    names, configured = _configured_parameters(model, parameters)
    if isinstance(fitted_values, Mapping):
        if set(fitted_values) != set(names):
            raise ValueError("The fitted parameter names disagree with the refit model")
        values = {
            name: _number(fitted_values[name], f"Fitted {name}") for name in names
        }
    else:
        require_unmasked(fitted_values)
        vector = np.asarray(fitted_values)
        if vector.shape != (len(names),) or vector.dtype.kind not in "fiu":
            raise ValueError(
                "The fitted parameter vector disagrees with the refit model"
            )
        values = {
            name: _number(value, f"Fitted {name}") for name, value in zip(names, vector)
        }
    for name in names:
        row = configured[name]
        if not row["lower"] <= values[name] <= row["upper"] or (
            row["fixed"] and values[name] != row["value"]
        ):
            raise ValueError(
                "A stored refit parameter lies outside its declared family"
            )
    if not isinstance(convergence, Mapping) or convergence.get("success") is not True:
        raise ValueError("A successful stored refit must record successful convergence")
    free = [name for name in names if not configured[name]["fixed"]]
    if (
        convergence.get("method")
        != ("analytic" if model == "constant" or not free else "L-BFGS-B")
        or convergence.get("coordinate_transform")
        != "log1p(value / scale) for nonnegative parameters; linear index"
        or convergence.get("optimization_objective")
        != "Mean log(model) + power/model; scalar m and additive terms omitted for optimization only"
    ):
        raise ValueError(
            "The stored refit optimizer convention disagrees with the declared experiment"
        )
    derived_scales = _parameter_scales(frequencies, observed, configured)
    recorded_scales = convergence.get("parameter_scales")
    if not isinstance(recorded_scales, Mapping) or set(recorded_scales) != set(free):
        raise ValueError("The stored refit coordinate scales are invalid")
    for name in free:
        if not np.isclose(
            _number(recorded_scales[name], f"Recorded {name} scale"),
            derived_scales[name],
            rtol=1e-12,
            atol=0,
        ):
            raise ValueError(
                "The stored refit coordinate scales disagree with its actual data"
            )
    if free:
        scales = np.asarray([derived_scales[name] for name in free])
        nonnegative = np.asarray(
            [name != "continuum_index" for name in free], dtype=bool
        )

        def pack(point):
            physical = np.asarray([point[name] for name in free])
            with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
                ratios = physical / scales
                coordinates = np.array(ratios, copy=True)
                coordinates[nonnegative] = np.log1p(ratios[nonnegative])
                overflow = nonnegative & np.isinf(ratios)
                coordinates[overflow] = np.log(physical[overflow]) - np.log(
                    scales[overflow]
                )
            return coordinates

        mean, jacobian, _ = _derivatives(frequencies, model, values, free)
        if (
            np.any(mean <= 0)
            or not np.isfinite(mean).all()
            or not np.isfinite(jacobian).all()
        ):
            raise ValueError("The stored refit has invalid model derivatives")
        physical = np.asarray([values[name] for name in free])
        chain = np.array(scales, copy=True)
        chain[nonnegative] += physical[nonnegative]
        with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
            gradient = (
                np.mean(
                    ((mean - observed) / mean)[:, None] * (jacobian / mean[:, None]),
                    axis=0,
                )
                * chain
            )
        if not np.isfinite(gradient).all():
            raise ValueError("The stored refit has a nonfinite analytic score")
        coordinates = pack(values)
        lower = pack({name: row["lower"] for name, row in configured.items()})
        upper = pack({name: row["upper"] for name, row in configured.items()})
        tolerance = 32 * np.finfo(float).eps * np.maximum(1, np.abs(coordinates))
        projected = np.array(gradient, copy=True)
        projected[(coordinates <= lower + tolerance) & (gradient > 0)] = 0
        projected[(coordinates >= upper - tolerance) & (gradient < 0)] = 0
        gradient_norm = float(np.max(np.abs(projected)))
    else:
        gradient_norm = 0.0
    reported_gradient = _number(
        convergence.get("gradient_norm"), "Recorded projected gradient"
    )
    if gradient_norm > 1e-4 or not np.isclose(
        reported_gradient, gradient_norm, rtol=1e-6, atol=1e-10
    ):
        raise ValueError(
            "The stored successful refit does not satisfy its actual projected-score convergence check"
        )
    _, _, _, precision = _uncertainty(
        frequencies, observed, m, model, values, names, configured, True
    )
    recorded_precision = convergence.get("precision")
    if (
        not isinstance(recorded_precision, Mapping)
        or any(
            recorded_precision.get(key) != precision[key]
            for key in ("method", "status", "maximum_displacement")
        )
        or precision["status"] == "failed"
    ):
        raise ValueError(
            "The stored refit precision claim disagrees with its actual full-Gamma curvature"
        )
    declared_displacement = recorded_precision.get("newton_displacement")
    if precision["newton_displacement"] is None:
        if declared_displacement is not None:
            raise ValueError("The stored refit has an unsupported Newton displacement")
    elif not np.isclose(
        _number(declared_displacement, "Recorded Newton displacement"),
        precision["newton_displacement"],
        rtol=1e-6,
        atol=1e-10,
    ):
        raise ValueError(
            "The stored refit Newton displacement disagrees with its actual score"
        )
    return {"gradient_norm": gradient_norm, "precision": precision}


def _evaluate_dataset(
    frequency,
    power,
    m,
    null_parameters,
    alternative_parameters,
    max_iterations,
    starts,
    should_cancel,
):
    null_fit = fit_psd(
        frequency,
        power,
        m,
        NULL_MODEL,
        null_parameters,
        max_iterations=max_iterations,
        starts=starts,
        # Preserve the recorded v1 calibrated-refit start protocol. New
        # standalone PSD fits can use the additional measured slope start.
        measured_continuum_start=False,
        should_cancel=should_cancel,
    )
    if not null_fit["convergence"]["success"]:
        return (
            None,
            {"stage": "null_fit", "message": null_fit["convergence"]["message"]},
            {"null": _fit_diagnostics(null_fit), "alternative": None},
        )
    null_values = {row["name"]: row["value"] for row in null_fit["parameters"]}
    configured = alternative_refit_parameters(
        null_parameters, alternative_parameters, null_values
    )
    nested_values = {name: row["value"] for name, row in configured.items()}
    nested_mean = evaluate_model(frequency, ALTERNATIVE_MODEL, nested_values)
    null_mean = np.asarray(null_fit["model_power"])
    if (
        not np.array_equal(nested_mean, null_mean)
        or gamma_log_likelihood(power, nested_mean, m)
        != null_fit["statistics"]["log_likelihood"]
    ):
        raise ValueError(
            "The embedded zero-amplitude alternative does not reproduce the continuum likelihood"
        )
    alternative_fit = fit_psd(
        frequency,
        power,
        m,
        ALTERNATIVE_MODEL,
        configured,
        max_iterations=max_iterations,
        starts=starts,
        measured_continuum_start=False,
        should_cancel=should_cancel,
    )
    diagnostics = {
        "null": _fit_diagnostics(null_fit),
        "alternative": _fit_diagnostics(alternative_fit),
    }
    if not alternative_fit["convergence"]["success"]:
        return (
            None,
            {
                "stage": "alternative_fit",
                "message": alternative_fit["convergence"]["message"],
            },
            diagnostics,
        )
    statistic = likelihood_ratio_statistic(
        power, null_mean, alternative_fit["model_power"], m
    )
    if statistic < -LRT_NEGATIVE_TOLERANCE:
        return (
            None,
            {
                "stage": "nested_likelihood",
                "message": "The alternative search returned a likelihood below its exact feasible nested continuum point",
            },
            diagnostics,
        )
    statistic = max(0.0, statistic)
    outlier = highest_outlier(power, null_mean, m, frequency)
    return (
        {
            "null_fit": null_fit,
            "alternative_fit": alternative_fit,
            "lrt": statistic,
            "highest_outlier": outlier["value"],
            "highest_outlier_frequency": outlier["frequency"],
            "highest_outlier_index": outlier["index"],
        },
        None,
        diagnostics,
    )


def assess_psd(
    null_fit,
    alternative_fit,
    posterior,
    *,
    simulations=256,
    seed,
    max_iterations=500,
    starts=3,
    emit=None,
    should_cancel: Callable[[], bool] | None = None,
):
    """Run the exact declared observed-and-replicate refit experiment."""
    protocol = validate_assessment_inputs(null_fit, alternative_fit, posterior)
    work = validate_assessment_budget(
        simulations, protocol["n_bins"], max_iterations, starts
    )
    if not protocol["search"]["centroid_fixed"] and starts < 2:
        raise ValueError(
            "A free-centroid assessment requires at least two starting attempts to include the per-spectrum residual-peak proposal"
        )
    seed = _integer(seed, "Random seed", 0, 2**32 - 1)
    cancel = should_cancel or (lambda: False)

    def check_cancelled():
        if cancel():
            raise FitCancelled("The PSD assessment was cancelled")

    frequency = np.asarray(null_fit["freq"], dtype=float)
    observed_power = np.asarray(null_fit["power"], dtype=float)
    null_parameters = _configuration(null_fit, NULL_PARAMETER_ORDER)
    alternative_parameters = _configuration(
        alternative_fit, ALTERNATIVE_PARAMETER_ORDER
    )
    check_cancelled()
    if emit is not None:
        emit(
            "progress",
            (0.02, "Refitting both declared models to the observed spectrum"),
        )
    observed, failure, _ = _evaluate_dataset(
        frequency,
        observed_power,
        protocol["m"],
        null_parameters,
        alternative_parameters,
        max_iterations,
        starts,
        cancel,
    )
    if failure:
        raise ValueError(
            f"The observed assessment refit failed at {failure['stage']}: {failure['message']}"
        )
    children = np.random.SeedSequence(seed).spawn(2)
    selection_rng = np.random.Generator(np.random.PCG64(children[0]))
    power_rng = np.random.Generator(np.random.PCG64(children[1]))
    selection_initial = deepcopy(selection_rng.bit_generator.state)
    power_initial = deepcopy(power_rng.bit_generator.state)
    chain = np.asarray(posterior["chain"])
    flattened = chain.reshape(-1, chain.shape[-1])
    selected = selection_rng.integers(
        0, len(flattened), size=simulations, dtype=np.int64
    )
    trials = {
        "index": np.arange(simulations, dtype=np.int64),
        "posterior_draw_index": selected,
        "success": np.zeros(simulations, dtype=bool),
        **{
            key: np.zeros(simulations, dtype=float)
            for key in (
                "null_log_likelihood",
                "alternative_log_likelihood",
                "lrt",
                "highest_outlier",
                "highest_outlier_frequency",
            )
        },
        "null_parameters": np.zeros(
            (simulations, len(NULL_PARAMETER_ORDER)), dtype=float
        ),
        "alternative_parameters": np.zeros(
            (simulations, len(ALTERNATIVE_PARAMETER_ORDER)), dtype=float
        ),
        "simulated_parameters": np.zeros(
            (simulations, len(NULL_PARAMETER_ORDER)), dtype=float
        ),
    }
    failures = []
    fit_diagnostics = []
    free = posterior["parameter_order"]
    fixed_values = {name: row["value"] for name, row in null_parameters.items()}
    for index in range(simulations):
        check_cancelled()
        values = {**fixed_values, **dict(zip(free, flattened[selected[index]]))}
        trials["simulated_parameters"][index] = [
            values[name] for name in NULL_PARAMETER_ORDER
        ]
        mean = evaluate_model(frequency, NULL_MODEL, values)
        # Exactly one full-frequency draw occurs before any fit, including for
        # trials whose subsequent fit fails.  This is a saved replay contract.
        with np.errstate(over="ignore", invalid="ignore", under="ignore"):
            replicated_power = power_rng.gamma(
                shape=protocol["m"], scale=mean / protocol["m"], size=frequency.shape
            )
        try:
            if not np.isfinite(replicated_power).all() or np.any(replicated_power <= 0):
                result, failure, diagnostics = (
                    None,
                    {
                        "stage": "simulation_generation",
                        "message": "The Gamma generator produced a zero or nonfinite power; no power was clipped, discarded or redrawn",
                    },
                    {"null": None, "alternative": None},
                )
            else:
                result, failure, diagnostics = _evaluate_dataset(
                    frequency,
                    replicated_power,
                    protocol["m"],
                    null_parameters,
                    alternative_parameters,
                    max_iterations,
                    starts,
                    cancel,
                )
        except FitCancelled:
            raise
        except (ValueError, FloatingPointError, OverflowError) as error:
            result, failure, diagnostics = (
                None,
                {"stage": "numerical_refit", "message": str(error)},
                {"null": None, "alternative": None},
            )
        fit_diagnostics.append({"index": index, **diagnostics})
        if failure:
            failures.append({"index": index, **failure})
        else:
            trials["success"][index] = True
            for key in ("lrt", "highest_outlier", "highest_outlier_frequency"):
                trials[key][index] = result[key]
            for model_key, parameter_order in (
                ("null", NULL_PARAMETER_ORDER),
                ("alternative", ALTERNATIVE_PARAMETER_ORDER),
            ):
                fit = result[f"{model_key}_fit"]
                trials[f"{model_key}_log_likelihood"][index] = fit["statistics"][
                    "log_likelihood"
                ]
                rows = {row["name"]: row["value"] for row in fit["parameters"]}
                trials[f"{model_key}_parameters"][index] = [
                    rows[name] for name in parameter_order
                ]
        if emit is not None:
            emit(
                "progress",
                (
                    0.08 + 0.88 * (index + 1) / simulations,
                    f"Assessed {index + 1} of {simulations} simulated spectra; {len(failures)} failed refits retained",
                ),
            )
    check_cancelled()
    tail = {
        key: summarize_tail(observed[key], trials[key], trials["success"])
        for key in ("lrt", "highest_outlier")
    }
    warnings = list(
        dict.fromkeys(
            [
                *null_fit.get("warnings", []),
                *alternative_fit.get("warnings", []),
                *posterior.get("warnings", []),
                *observed["null_fit"].get("warnings", []),
                *observed["alternative_fit"].get("warnings", []),
            ]
        )
    )
    warnings.append(
        "This is a conditional posterior-predictive model check; no posterior probability that a QPO exists is calculated."
    )
    if failures:
        warnings.append(
            "Some simulated refits failed. No point tail estimate is reported; conservative intervals include those unknown outcomes, and every failed trial remains recorded."
        )
    if any(summary["zero_exceedances"] for summary in tail.values()):
        warnings.append(
            "Zero observed simulation exceedances do not imply zero probability; use the finite Monte Carlo upper bound and increase simulations for a smaller resolvable tail."
        )
    return {
        "protocol": {
            **protocol,
            "simulations": simulations,
            "max_iterations": max_iterations,
            "starts": starts,
            "work_estimate": work,
            "work_limit": MAX_ASSESSMENT_WORK,
        },
        "observed": observed,
        "trials": trials,
        "failures": failures,
        "fit_diagnostics": fit_diagnostics,
        "tail": tail,
        "rng": {
            "algorithm": RNG_ALGORITHM,
            "seed": seed,
            "bit_generator": "PCG64",
            "selection_initial_state": selection_initial,
            "selection_final_state": deepcopy(selection_rng.bit_generator.state),
            "power_initial_state": power_initial,
            "power_final_state": deepcopy(power_rng.bit_generator.state),
            "selection_order": "All posterior indices drawn upfront with replacement from the step-major/walker-minor flattened empirical chain",
            "power_draw_order": "One rng.gamma(shape=m, scale=mean/m, size=frequency.shape) per trial in index order before refitting, including failed trials",
        },
        "warnings": list(dict.fromkeys(warnings)),
        "limitations": list(LIMITATIONS),
    }
