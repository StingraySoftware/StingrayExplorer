"""Versioned PSD-fit records, immutable identities and scientific exports.

A saved fit is numeric data and declarative settings, never an executable
Astropy model, optimizer object or callable. Validation does not refit or
replace historical values.
"""

from copy import deepcopy
from datetime import datetime, timezone
import platform
from uuid import uuid4

import astropy
from astropy import units as u
from astropy.table import Table
import numpy as np
import scipy
from scipy.special import gammaln
import stingray

from . import psd_components as builder
from . import psd_groups
from .spectrum_products import _plain, _public_lineage, _unit

FIT_SCHEMA = "stingray-explorer.psd-fit.v1"
FIT_OPERATION = "modeling_psd_fit"
MAX_FIT_BINS = 100_000
FOURIER_GRID_ROUNDING_WARNING = (
    "The source Fourier frequency coordinates retain their native precision; "
    "the fitted model uses their nearest float64 centers."
)
POWER_EVALUATION_ROUNDING_WARNING = (
    "The source normalized powers retain their native precision; the fitted model uses "
    "their nearest float64 values after verifying the original normalization."
)
POWER_NORMALIZATION_PROOFS = {
    "original_common_mean_factor_first",
    "renormalized_array_first",
    "grouped_linear_native_exact",
}
PARAMETER_CONVENTION = {
    "frequency_evaluation": "Mean model evaluated at original Fourier-bin centers; no finite-window convolution or frequency-bin integration",
    "power_law": "A * (frequency / 1 Hz) ** (-index)",
    "lorentzian": "peak_height / (1 + 4 * ((frequency - centroid) / FWHM) ** 2)",
    "lorentzian_amplitude": "peak height in parent power units, not integrated rms",
}
MODEL_PARAMETERS = {
    **builder.PARAMETERS,
    "constant": ("noise",),
    "power_law_constant": ("noise", "continuum_amplitude", "continuum_index"),
    "power_law_lorentzian_constant": (
        "noise",
        "continuum_amplitude",
        "continuum_index",
        "lorentzian_amplitude",
        "lorentzian_frequency",
        "lorentzian_fwhm",
    ),
}


def claims_psd_fit(value):
    """Recognize even malformed/future fit claims before generic dict fallback."""
    return isinstance(value, dict) and (
        str(value.get("schema", "")).startswith("stingray-explorer.psd-fit")
        or value.get("kind") == "psd_fit"
        or "power_evaluation_encoding" in value
        or (
            isinstance(value.get("provenance"), dict)
            and value["provenance"].get("operation") == FIT_OPERATION
        )
    )


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 4096


def _number(value):
    return (
        not isinstance(value, (bool, np.bool_))
        and isinstance(value, (int, float, np.integer, np.floating))
        and bool(np.isfinite(value))
    )


def _integer(value, minimum=0):
    return (
        _number(value) and float(value).is_integer() and minimum <= value <= 2**53 - 1
    )


def _mapping(value, field):
    if not isinstance(value, dict):
        raise ValueError(f"Invalid saved PSD fit {field}")
    pending = [(value, False, 0)]
    active = set()
    while pending:
        item, leaving, depth = pending.pop()
        if leaving:
            active.remove(id(item))
            continue
        if depth > 128:
            raise ValueError(f"Invalid saved PSD fit {field}")
        if isinstance(item, (dict, tuple, list)):
            if id(item) in active:
                raise ValueError(f"Invalid saved PSD fit {field}")
            active.add(id(item))
            pending.append((item, True, depth))
        if isinstance(item, dict):
            if any(not isinstance(key, str) for key in item):
                raise ValueError(f"Invalid saved PSD fit {field}")
            pending.extend((child, False, depth + 1) for child in item.values())
        elif isinstance(item, (tuple, list)):
            pending.extend((child, False, depth + 1) for child in item)
        elif isinstance(item, np.ndarray):
            if item.dtype.kind not in "fiu" or not np.isfinite(item).all():
                raise ValueError(f"Invalid saved PSD fit {field}")
            if item.dtype.kind == "f" and item.dtype.itemsize > 8:
                with np.errstate(over="ignore"):
                    if not np.isfinite(item.astype(float)).all():
                        raise ValueError(f"Invalid saved PSD fit {field}")
        elif isinstance(item, (float, np.floating)):
            if not np.isfinite(item) or not np.isfinite(float(item)):
                raise ValueError(f"Invalid saved PSD fit {field}")
        elif not (
            item is None
            or isinstance(item, (str, bool, int, np.integer))
            and not isinstance(item, np.bool_)
        ):
            raise ValueError(f"Invalid saved PSD fit {field}")
    return value


def _vector(value, field, count=None, *, positive=False):
    if isinstance(value, (tuple, list)) and (
        len(value) > MAX_FIT_BINS or any(not _number(item) for item in value)
    ):
        # A hostile project may declare a list rather than an array. Enforce
        # the vector cap and scalar elements before NumPy allocates a copy.
        raise ValueError(f"Invalid saved PSD fit {field}")
    psd_groups.require_unmasked(value)
    array = np.asarray(value)
    if (
        array.ndim != 1
        or not array.size
        or array.size > MAX_FIT_BINS
        or array.dtype.kind not in "fiu"
        or not np.isfinite(array).all()
        or (count is not None and array.size != count)
        or (positive and np.any(array <= 0))
    ):
        raise ValueError(f"Invalid saved PSD fit {field}")
    return array


def _validate_model_components(record, frequency, parameters):
    """Check the declared v1 formulas without replacing historical curves."""
    convention = {**PARAMETER_CONVENTION, **builder.conventions(record["model"])}
    if "grouping" in record:
        convention["frequency_evaluation"] = psd_groups.CONVENTION
    if (
        not _number(record.get("reference_frequency"))
        or record["reference_frequency"] != 1.0
        or record.get("parameter_convention") != convention
    ):
        raise ValueError("Invalid saved PSD fit parameter convention")
    values = {item["name"]: np.longdouble(item["value"]) for item in parameters}
    for key in (
        "noise",
        "continuum_amplitude",
        "lorentzian_amplitude",
        "lorentzian_frequency",
    ):
        if key in values and values[key] < 0:
            raise ValueError("Invalid saved PSD fit physical parameter")
    if "lorentzian_fwhm" in values and values["lorentzian_fwhm"] <= 0:
        raise ValueError("Invalid saved PSD fit Lorentzian FWHM")
    frequencies = np.asarray(frequency, dtype=np.longdouble)
    expected = {"noise": np.full(frequencies.shape, values["noise"])}
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        if record["model"] in builder.MODELS:
            family, peaks = builder.MODELS[record["model"]]
            builder.check_domain(values)
            builder.check_domain({row["name"]: row["lower"] for row in parameters})
            if family != "flat":
                exponent = -values["continuum_index"] * np.log(frequencies)
                if family == "bend":
                    bend = values["bend_frequency"]
                    exponent += values["steepening"] * np.log(
                        (1 + bend) / (frequencies + bend)
                    )
                if family == "cutoff":
                    exponent -= frequencies / values["cutoff_frequency"]
                amplitude = values["continuum_amplitude"]
                expected["continuum"] = (
                    amplitude * np.exp(exponent)
                    if amplitude
                    else np.zeros_like(frequencies)
                )
            for peak in peaks:
                distance = frequencies - values[peak + "_frequency"]
                half_width = values[peak + "_fwhm"] / 2
                expected[peak] = values[peak + "_amplitude"] / (
                    1 + (distance / half_width) ** 2
                )
        elif record["model"] != "constant":
            expected["continuum"] = (
                np.zeros(frequencies.shape, dtype=np.longdouble)
                if values["continuum_amplitude"] == 0
                else values["continuum_amplitude"]
                * np.exp(-values["continuum_index"] * np.log(frequencies))
            )
        if record["model"] == "power_law_lorentzian_constant":
            coordinate = (
                2
                * (frequencies - values["lorentzian_frequency"])
                / values["lorentzian_fwhm"]
            )
            expected["lorentzian"] = values["lorentzian_amplitude"] / (
                1 + coordinate**2
            )
    for key, values in expected.items():
        # The v1 numerical model uses float64. Preserve declared underflow to
        # zero while retaining the original stored input and curve dtypes.
        with np.errstate(over="ignore", under="ignore"):
            values = np.asarray(values, dtype=float)
        if not np.isfinite(values).all() or not np.allclose(
            record["components"][key], values, rtol=1e-10, atol=0
        ):
            raise ValueError("Saved PSD fit component disagrees with its parameters")


def _validate_uncertainty(uncertainty, parameters, convergence):
    free = [item for item in parameters if not item["fixed"]]
    if (
        uncertainty.get("method") != "observed_hessian"
        or uncertainty.get("status") not in {"available", "unavailable", "fixed"}
        or uncertainty.get("parameter_order") != [item["name"] for item in free]
        or not isinstance(uncertainty.get("limitations"), list)
        or any(not isinstance(item, str) for item in uncertainty["limitations"])
    ):
        raise ValueError("Invalid saved PSD fit uncertainty description")
    status = uncertainty["status"]
    if (status == "fixed") != (not free):
        raise ValueError("Invalid saved PSD fit fixed-parameter uncertainty")
    precision = _mapping(convergence.get("precision"), "convergence precision")
    if (
        not {
            "method",
            "status",
            "newton_displacement",
            "maximum_displacement",
        }.issubset(precision)
        or precision.get("method") != "full_gamma_score_observed_hessian"
        or precision.get("status") not in {"unavailable", "fixed", "failed", "passed"}
        or not _number(precision.get("maximum_displacement"))
        or precision["maximum_displacement"] != 0.1
    ):
        raise ValueError("Invalid saved PSD fit convergence precision description")
    precision_status = precision["status"]
    displacement = precision["newton_displacement"]
    if (precision_status == "fixed") != (not free):
        raise ValueError("Invalid saved PSD fit fixed-parameter precision")
    if precision_status == "fixed":
        if not _number(displacement) or displacement != 0:
            raise ValueError("Invalid saved PSD fit fixed-parameter displacement")
    elif precision_status == "unavailable":
        if displacement is not None or status != "unavailable":
            raise ValueError("Unavailable PSD-fit precision cannot carry displacement")
    elif precision_status == "failed":
        if (
            convergence["success"]
            or status != "unavailable"
            or displacement is not None
            and (
                not _number(displacement)
                or displacement <= precision["maximum_displacement"]
            )
        ):
            raise ValueError(
                "Failed PSD-fit precision cannot claim successful convergence"
            )
    elif (
        not convergence["success"]
        or not _number(displacement)
        or not 0 <= displacement <= precision["maximum_displacement"]
    ):
        raise ValueError("Invalid saved PSD fit passed precision displacement")
    if status == "available" and precision_status != "passed":
        raise ValueError(
            "Available PSD-fit errors require passed convergence precision"
        )
    if any(item["standard_error"] is not None for item in parameters if item["fixed"]):
        raise ValueError("A fixed PSD-fit parameter cannot have an estimated error")
    if status != "available":
        if (
            uncertainty.get("covariance") is not None
            or uncertainty.get("correlation") is not None
            or uncertainty.get("condition_number") is not None
            or any(item["standard_error"] is not None for item in free)
        ):
            raise ValueError(
                "Unavailable PSD-fit uncertainty cannot carry finite errors"
            )
        return
    if (
        not free
        or not convergence["success"]
        or any(
            item["at_bound"]
            or item["value"] == item["lower"]
            or item["value"] == item["upper"]
            for item in free
        )
        or not _number(uncertainty.get("condition_number"))
        or uncertainty["condition_number"] < 1
    ):
        raise ValueError("Invalid saved PSD fit available uncertainty")
    matrices = []
    for key in ("covariance", "correlation"):
        psd_groups.require_unmasked(uncertainty.get(key))
        array = np.asarray(uncertainty.get(key))
        if (
            array.shape != (len(free), len(free))
            or array.dtype.kind not in "fiu"
            or not np.isfinite(array).all()
            or not np.allclose(array, array.T, rtol=1e-10, atol=0)
        ):
            raise ValueError("Invalid saved PSD fit covariance matrix")
        matrices.append(np.asarray(array, dtype=float))
    covariance, correlation = matrices
    variances = np.diag(covariance)
    if np.any(variances <= 0):
        raise ValueError("Invalid saved PSD fit covariance variance")
    errors = np.sqrt(variances)
    for item, error in zip(free, errors):
        if item["standard_error"] is None or not np.isclose(
            item["standard_error"], error, rtol=1e-10, atol=0
        ):
            raise ValueError("Saved PSD fit error disagrees with its covariance")
    normalized = covariance / errors[:, None] / errors[None, :]
    if not np.allclose(correlation, normalized, rtol=1e-10, atol=1e-12):
        raise ValueError("Saved PSD fit correlation disagrees with its covariance")
    if not np.allclose(np.diag(correlation), 1, rtol=1e-10, atol=1e-12):
        raise ValueError("Invalid saved PSD fit correlation diagonal")
    try:
        # Normalize first: a covariance expressed in widely different physical
        # units can be ill-scaled even when its correlation is positive definite.
        np.linalg.cholesky(normalized)
    except np.linalg.LinAlgError as error:
        raise ValueError("Saved PSD fit covariance is not positive definite") from error


def power_rounding_bounds(power):
    """Quantify actual nearest-float64 rounding of an unmasked native vector.

    This is only a numerical representation check, not source authorization.
    The spectrum service's canonical producer proof is verified separately.
    """
    psd_groups.require_unmasked(power)
    native = np.asarray(power)
    f64 = np.finfo(np.float64)
    if (
        native.ndim != 1
        or not native.size
        or native.dtype.kind != "f"
        or np.finfo(native.dtype).nmant <= f64.nmant
        or not np.isfinite(native).all()
        or np.any(native < f64.tiny)
        or np.any(native > f64.max)
    ):
        raise ValueError(
            "Native PSD powers must be positive finite normal float64-scale values"
        )
    converted = native.astype(np.float64)
    restored = converted.astype(native.dtype)
    if not np.isfinite(converted).all() or np.any(converted < f64.tiny):
        raise ValueError(
            "Native PSD powers have no finite normal float64 representation"
        )
    error = np.abs(native - restored)
    maximum = np.max(error)
    if maximum == 0:
        return None
    relative = np.max(error / native)
    if relative > f64.eps / 2:
        raise ValueError("Native PSD powers exceed nearest-float64 rounding error")
    # Outward rounding makes these stored float64 diagnostics conservative,
    # including a positive native absolute error below float64's subnormal scale.
    with np.errstate(under="ignore"):
        return {
            "max_absolute_rounding_error": float(np.nextafter(float(maximum), np.inf)),
            "max_relative_rounding_error": float(np.nextafter(float(relative), np.inf)),
        }


def validate_power_evaluation_encoding(power, encoding, warnings, projection=False):
    """Validate the model-power declaration without discarding the native array."""
    if encoding is None:
        if POWER_EVALUATION_ROUNDING_WARNING in warnings:
            raise ValueError("Missing PSD power evaluation encoding")
        psd_groups.require_unmasked(power)
        values = np.asarray(power)
        if values.dtype.kind not in "fiu" or not np.isfinite(values).all():
            raise ValueError("Invalid PSD power evaluation values")
        with np.errstate(over="ignore", invalid="ignore", under="ignore"):
            evaluated = values.astype(np.float64)
            restored = evaluated.astype(values.dtype)
        if not np.isfinite(evaluated).all() or not np.array_equal(values, restored):
            raise ValueError(
                "Missing PSD power evaluation encoding for nonrepresentable native values"
            )
        return
    fields = {
        "normalization",
        "source_precision_bits",
        "model_power_dtype",
        "normalization_proof",
        "max_absolute_rounding_error",
        "max_relative_rounding_error",
    }
    if (
        not isinstance(encoding, dict)
        or set(encoding) != fields
        or encoding.get("normalization") not in ("frac", "abs")
        or not _integer(encoding.get("source_precision_bits"), 54)
        or encoding["source_precision_bits"] > 113
        or encoding.get("model_power_dtype") != "float64"
        or encoding.get("normalization_proof") not in tuple(POWER_NORMALIZATION_PROOFS)
        or POWER_EVALUATION_ROUNDING_WARNING not in warnings
        or any(
            not _number(encoding[key]) or encoding[key] <= 0
            for key in ("max_absolute_rounding_error", "max_relative_rounding_error")
        )
        or encoding["max_relative_rounding_error"]
        > np.nextafter(np.finfo(np.float64).eps / 2, np.inf)
    ):
        raise ValueError("Invalid PSD power evaluation encoding")
    psd_groups.require_unmasked(power)
    values = np.asarray(power)
    if projection:
        # Renderer JSON carries model-facing float64 values only. It cannot
        # supply the canonical source proof or authorize scientific publication.
        if (
            values.dtype != np.dtype(np.float64)
            or not np.isfinite(values).all()
            or np.any(values < np.finfo(np.float64).tiny)
        ):
            raise ValueError("Invalid rendered PSD power evaluation values")
        return
    if (
        values.dtype.kind != "f"
        or np.finfo(values.dtype).nmant + 1 != encoding["source_precision_bits"]
    ):
        raise ValueError(
            "Native PSD power evaluation requires the original numeric array"
        )
    bounds = power_rounding_bounds(values)
    if bounds is None or any(bounds[key] != encoding[key] for key in bounds):
        raise ValueError(
            "PSD power evaluation rounding bounds disagree with the native powers"
        )


def validate_psd_fit(record, *, projection=False):
    """Reject incomplete, inconsistent or future records before publication."""
    if not isinstance(record, dict) or record.get("schema") != FIT_SCHEMA:
        raise ValueError("Invalid saved PSD fit schema")
    for key in ("name", "result_id", "backend_session_id", "created_at"):
        if not _text(record.get(key)):
            raise ValueError(f"Invalid saved PSD fit {key}")
    try:
        stamp = datetime.fromisoformat(record["created_at"].replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            raise ValueError("Missing timestamp offset")
    except ValueError as error:
        raise ValueError("Invalid saved PSD fit completion time") from error
    parent = _mapping(record.get("parent"), "parent")
    if any(
        not _text(parent.get(key))
        for key in ("name", "result_id", "backend_session_id")
    ):
        raise ValueError("Invalid saved PSD fit parent identity")
    if record["result_id"] == parent["result_id"]:
        raise ValueError("A saved PSD fit must have its own result identity")
    model = record.get("model")
    if not isinstance(model, str) or model not in MODEL_PARAMETERS:
        raise ValueError("Invalid saved PSD fit model")
    if record.get("norm") not in {"leahy", "frac", "abs", "none"}:
        raise ValueError("Invalid saved PSD fit normalization")
    frequency = _vector(record.get("freq"), "frequencies", positive=True)
    count = frequency.size
    if np.any(np.diff(frequency) <= 0):
        raise ValueError("Invalid saved PSD fit frequency ordering")
    power = _vector(record.get("power"), "powers", count, positive=True)
    modeled = _vector(record.get("model_power"), "model powers", count, positive=True)
    ratio = _vector(record.get("ratio"), "ratio", count, positive=True)
    if not np.allclose(ratio, power / modeled, rtol=1e-12, atol=0):
        raise ValueError("Invalid saved PSD fit observed/model ratio")
    if not _integer(record.get("m"), 1):
        raise ValueError("Invalid saved PSD fit averaging factor")
    components = record.get("components")
    expected_components = {"noise"}
    if model in builder.MODELS:
        family, peaks = builder.MODELS[model]
        expected_components.update(peaks)
        if family != "flat":
            expected_components.add("continuum")
    elif model != "constant":
        expected_components.add("continuum")
    if model == "power_law_lorentzian_constant":
        expected_components.add("lorentzian")
    if not isinstance(components, dict) or set(components) != expected_components:
        raise ValueError("Invalid saved PSD fit components")
    total = np.zeros(count, dtype=np.longdouble)
    for key, value in components.items():
        array = _vector(value, f"component {key}", count)
        if np.any(array < 0):
            raise ValueError("Invalid saved PSD fit component powers")
        total += array
    if not np.allclose(total, modeled, rtol=1e-12, atol=0):
        raise ValueError("Invalid saved PSD fit component sum")
    parameters = record.get("parameters")
    if not isinstance(parameters, list) or len(parameters) != len(
        MODEL_PARAMETERS[model]
    ):
        raise ValueError("Invalid saved PSD fit parameters")
    names = [
        item.get("name") if isinstance(item, dict) else None for item in parameters
    ]
    if (
        any(not isinstance(name, str) for name in names)
        or len(set(names)) != len(names)
        or names != list(MODEL_PARAMETERS[model])
    ):
        raise ValueError("Invalid saved PSD fit parameter names")
    for item in parameters:
        if any(
            not _number(item.get(key))
            for key in ("value", "initial_value", "lower", "upper")
        ):
            raise ValueError("Invalid saved PSD fit parameter values")
        if (
            item["lower"] > item["upper"]
            or (not item.get("fixed") and item["lower"] == item["upper"])
            or not item["lower"] <= item["value"] <= item["upper"]
        ):
            raise ValueError("Invalid saved PSD fit parameter bounds")
        if not item["lower"] <= item["initial_value"] <= item["upper"]:
            raise ValueError("Invalid saved PSD fit initial parameter")
        if not isinstance(item.get("fixed"), bool) or not isinstance(
            item.get("at_bound"), bool
        ):
            raise ValueError("Invalid saved PSD fit parameter flags")
        error = item.get("standard_error")
        if error is not None and (not _number(error) or error < 0):
            raise ValueError("Invalid saved PSD fit parameter uncertainty")
    _validate_model_components(record, frequency, parameters)
    free_names = [item["name"] for item in parameters if not item["fixed"]]
    statistics = _mapping(record.get("statistics"), "statistics")
    if (
        not _integer(statistics.get("n_bins"), 1)
        or not _integer(statistics.get("n_free"))
        or statistics["n_bins"] != count
        or statistics["n_free"] != len(free_names)
    ):
        raise ValueError("Invalid saved PSD fit degrees of freedom")
    for key in (
        "log_likelihood",
        "negative_log_likelihood",
        "deviance",
        "saturated_deviance",
        "aic",
        "bic",
    ):
        if not _number(statistics.get(key)):
            raise ValueError("Invalid saved PSD fit statistic")
    if not np.isclose(
        statistics["negative_log_likelihood"],
        -statistics["log_likelihood"],
        rtol=1e-12,
        atol=1e-10,
    ):
        raise ValueError("Invalid saved PSD fit log-likelihood sign")
    if not np.isclose(
        statistics["deviance"],
        -2 * statistics["log_likelihood"],
        rtol=1e-12,
        atol=1e-10,
    ):
        raise ValueError("Invalid saved PSD fit deviance scale")
    nll = statistics["negative_log_likelihood"]
    for key, expected in (
        ("aic", 2 * len(free_names) + 2 * nll),
        ("bic", np.log(count) * len(free_names) + 2 * nll),
    ):
        if not np.isclose(statistics[key], expected, rtol=1e-12, atol=1e-10):
            raise ValueError("Invalid saved PSD fit information criterion")
    if statistics["saturated_deviance"] < -1e-8:
        raise ValueError("Invalid saved PSD fit saturated deviance")
    # The saved likelihood is a normalized Gamma density with shape m and
    # scale S/m. Check that declaration from frozen observed/model arrays;
    # this does not optimize, update parameters, or replace historical data.
    observed = np.asarray(power, dtype=float)
    mean = np.asarray(modeled, dtype=float)
    if "grouping" in record:
        geometry = _mapping(record["grouping"], "grouping")
        counts = geometry.get("bin_counts")
        if (
            not isinstance(counts, list)
            or len(counts) != count
            or not _integer(geometry.get("first_fourier_bin"), 1)
            or geometry
            != psd_groups.geometry(
                frequency, record["m"], counts, geometry.get("fourier_resolution")
            )
        ):
            raise ValueError("Invalid grouped PSD bin geometry")
    shape = psd_groups.effective_averages(record)
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        relative = (observed - mean) / mean
        deviation = np.log(observed) - np.log(mean) - observed / mean + 1
        near = np.abs(relative) < 1e-3
        delta = relative[near]
        # log(1+d)-d: direct subtraction destroys the O(d**2) term
        # near the mode and its effect becomes material when m is large.
        series = np.zeros(delta.shape)
        for degree in range(16, 1, -1):
            series = (-1.0) ** (degree + 1) / degree + delta * series
        deviation[near] = delta**2 * series
        inverse = 1 / shape
        normalizer = np.where(
            shape >= 1e4,
            (
                0.5 * np.log(shape)
                - 0.5 * np.log(2 * np.pi)
                - inverse / 12
                + inverse**3 / 360
                - inverse**5 / 1260
                + inverse**7 / 1680
                - inverse**9 / 1188
            ),
            shape * np.log(shape) - gammaln(shape) - shape,
        )
        expected_likelihood = float(
            np.sum(normalizer - np.log(observed) + shape * deviation)
        )
        expected_saturated = max(0.0, float(-2 * np.sum(shape * deviation)))
    for key, expected in (
        ("log_likelihood", expected_likelihood),
        ("saturated_deviance", expected_saturated),
    ):
        if not np.isfinite(expected) or not np.isclose(
            statistics[key], expected, rtol=1e-10, atol=1e-8
        ):
            raise ValueError(
                "Saved PSD fit likelihood disagrees with its stored powers"
            )
    convergence = _mapping(record.get("convergence"), "convergence")
    if not isinstance(convergence.get("success"), bool) or not isinstance(
        convergence.get("message"), str
    ):
        raise ValueError("Invalid saved PSD fit convergence status")
    for key in (
        "iterations",
        "evaluations",
        "selected_start",
        "starts_attempted",
        "starts_converged",
    ):
        if not _integer(convergence.get(key)):
            raise ValueError("Invalid saved PSD fit optimizer counters")
    uncertainty = _mapping(record.get("uncertainty"), "uncertainty")
    _validate_uncertainty(uncertainty, parameters, convergence)
    settings = _mapping(record.get("settings"), "settings")
    _mapping(settings.get("requested"), "requested settings")
    _mapping(settings.get("effective"), "effective settings")
    snapshot = _mapping(record.get("input_snapshot"), "input snapshot")
    saved_parent = _mapping(snapshot.get("parent_identity"), "parent snapshot")
    if (
        saved_parent.get("result_id") != parent["result_id"]
        or saved_parent.get("backend_session_id") != parent["backend_session_id"]
    ):
        raise ValueError("Invalid saved PSD fit parent snapshot identity")
    indices = _vector(snapshot.get("frequency_indices"), "frequency indices", count)
    if (
        indices.dtype.kind not in "iu"
        or np.any(indices < 0)
        or np.any(np.diff(indices) != 1)
    ):
        raise ValueError("Invalid saved PSD fit frequency indices")
    warnings = record.get("warnings")
    if not isinstance(warnings, list) or any(
        not isinstance(item, str) for item in warnings
    ):
        raise ValueError("Invalid saved PSD fit warnings")
    encoding = record.get("frequency_grid_encoding")
    if encoding is not None:
        if (
            not isinstance(encoding, dict)
            or set(encoding) != {"grid", "source_precision_bits", "model_frequency_dtype"}
            or encoding.get("grid") != (
                "grouped_linear_fourier_centers" if "grouping" in record else "original_uniform_fourier"
            )
            or not _integer(encoding.get("source_precision_bits"), 54)
            or encoding["source_precision_bits"] > 113
            or encoding.get("model_frequency_dtype") != "float64"
            or frequency.dtype != np.dtype(np.float64)
            or FOURIER_GRID_ROUNDING_WARNING not in warnings
        ):
            raise ValueError("Invalid saved PSD fit Fourier grid evaluation encoding")
    elif "frequency_grid_encoding" in record or FOURIER_GRID_ROUNDING_WARNING in warnings:
        raise ValueError("Missing PSD fit Fourier grid evaluation encoding")
    power_encoding = record.get("power_evaluation_encoding")
    validate_power_evaluation_encoding(power, power_encoding, warnings, projection=projection)
    if power_encoding is not None:
        proof = power_encoding["normalization_proof"]
        source_lineage = _mapping(saved_parent.get("provenance"), "parent power lineage")
        operations = {
            "original_common_mean_factor_first": ("power_spectrum", "averaged_power_spectrum"),
            "renormalized_array_first": ("renormalize_spectrum",),
            "grouped_linear_native_exact": ("rebin_spectrum",),
        }
        if (
            power_encoding["normalization"] != record["norm"]
            or (proof == "grouped_linear_native_exact") != ("grouping" in record)
            or source_lineage.get("operation") not in operations[proof]
            or (proof == "grouped_linear_native_exact"
                and (source_lineage.get("parameters") or {}).get("log") is not False)
        ):
            raise ValueError("PSD power evaluation disagrees with the fit normalization or source lineage")
    elif "power_evaluation_encoding" in record:
        raise ValueError("Missing PSD power evaluation encoding")
    provenance = _mapping(record.get("provenance"), "provenance")
    if (
        provenance.get("operation") != FIT_OPERATION
        or provenance.get("parent_result") != parent
    ):
        raise ValueError("Invalid saved PSD fit provenance")
    if power_encoding is None and (
        "power_evaluation_encoding" in settings["effective"]
        or "power_evaluation_encoding" in (provenance.get("parameters") or {})
    ):
        raise ValueError("Missing PSD power evaluation encoding from the fit record")
    if ("grouping" in record) != ("grouped_parent_id" in settings["requested"]):
        raise ValueError("Saved PSD grouping disagrees with the fit request")
    if "grouping" in record:
        lineage = _mapping(saved_parent.get("provenance"), "grouped parent lineage")
        original = _mapping(lineage.get("parent_result"), "original spectrum")
        if (
            lineage.get("operation") != "rebin_spectrum"
            or not _text(original.get("name"))
            or original.get("result_id") != settings["requested"]["grouped_parent_id"]
            or not _text(original.get("result_id"))
            or not _text(original.get("backend_session_id"))
            or psd_groups.LIMITATION not in warnings
            or (encoding is not None and (lineage.get("parameters") or {}).get("log") is not False)
        ):
            raise ValueError("Invalid original spectrum for grouped likelihood")
    if model in builder.MODELS or "grouping" in record or encoding is not None or power_encoding is not None:
        from models.modeling import PsdFitRequest

        request = PsdFitRequest.model_validate(settings["requested"])
        effective = _effective_settings(record, record["norm"], record["m"], indices)
        if (
            request.name != parent["name"]
            or request.expected_result_id != parent["result_id"]
            or request.model != model
            or request.output_name != record["name"]
            or request.min_freq > frequency[0]
            or request.max_freq < frequency[-1]
            or settings["effective"] != effective
            or provenance.get("parameters") != effective
            or any(
                request.parameters[row["name"]].model_dump()
                != dict(
                    value=row["initial_value"],
                    lower=row["lower"],
                    upper=row["upper"],
                    fixed=row["fixed"],
                )
                or (row["fixed"] and row["value"] != row["initial_value"])
                for row in parameters
            )
        ):
            raise ValueError("Saved PSD fit settings disagree with its components")
    _mapping(provenance.get("versions"), "software versions")
    # Extra metadata must obey the same non-executable, finite declarative
    # contract as known fields. In particular, a project codec may understand
    # Stingray objects but a PSD-fit record must never contain one.
    _mapping(record, "record metadata")
    return record


def _effective_settings(record, norm, m, indices):
    return {
        "model": record["model"],
        "norm": norm,
        "m": float(m),
        **({"frequency_grid_encoding": deepcopy(record["frequency_grid_encoding"])}
           if "frequency_grid_encoding" in record else {}),
        **({"power_evaluation_encoding": deepcopy(record["power_evaluation_encoding"])}
           if "power_evaluation_encoding" in record else {}),
        **(
            {
                "averaging": "temporal m times fourier_bins",
                "fourier_resolution": record["grouping"]["fourier_resolution"],
            }
            if "grouping" in record
            else {}
        ),
        "min_freq": float(record["freq"][0]),
        "max_freq": float(record["freq"][-1]),
        "n_bins": int(len(indices)),
        "frequency_index_start": int(indices[0]),
        "frequency_index_stop_exclusive": int(indices[-1]) + 1,
        "reference_frequency": record.get("reference_frequency", 1.0),
        "parameters": [
            {
                key: item[key]
                for key in ("name", "initial_value", "lower", "upper", "fixed")
            }
            for item in record["parameters"]
        ],
    }


def build_psd_fit_record(
    *,
    name,
    backend_session_id,
    parent_name,
    parent_identity,
    request_dict,
    math_result,
    freq,
    power,
    m,
    frequency_indices,
    norm=None,
    frequency_encoding=None,
    power_encoding=None,
):
    """Stamp a detached record without changing the parent or optimizer output."""
    record = deepcopy(math_result)
    if frequency_encoding is not None:
        record["frequency_grid_encoding"] = deepcopy(frequency_encoding)
        record["warnings"] = [*record.get("warnings", []), FOURIER_GRID_ROUNDING_WARNING]
    if power_encoding is not None:
        record["power_evaluation_encoding"] = deepcopy(power_encoding)
        record["warnings"] = [*record.get("warnings", []), POWER_EVALUATION_ROUNDING_WARNING]
    for key, value in (
        ("freq", freq),
        ("power", power),
        ("model_power", math_result["model_power"]),
        ("ratio", math_result["ratio"]),
    ):
        psd_groups.require_unmasked(value)
        record[key] = np.array(value, copy=True)
    psd_groups.require_unmasked(frequency_indices, *math_result["components"].values())
    record["components"] = {
        key: np.array(value, copy=True)
        for key, value in math_result["components"].items()
    }
    parent = {
        "name": parent_name,
        "result_id": parent_identity["result_id"],
        "backend_session_id": parent_identity["backend_session_id"],
    }
    requested = _public_lineage(deepcopy(request_dict))
    indices = np.array(frequency_indices, dtype=np.int64, copy=True)
    effective = _effective_settings(record, norm, m, indices)
    warning_messages = list(
        dict.fromkeys(
            [*parent_identity.get("warnings", []), *record.get("warnings", [])]
        )
    )
    record.update(
        {
            "schema": FIT_SCHEMA,
            "name": name,
            "result_id": str(uuid4()),
            "backend_session_id": backend_session_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "parent": parent,
            "m": float(m),
            "norm": norm,
            "settings": {"requested": requested, "effective": effective},
            "input_snapshot": {
                "parent_identity": _public_lineage(deepcopy(parent_identity)),
                "frequency_indices": indices,
            },
            "warnings": warning_messages,
            "provenance": {
                "operation": FIT_OPERATION,
                "parent_result": deepcopy(parent),
                "parent_provenance": _public_lineage(
                    deepcopy(parent_identity.get("provenance", {}))
                ),
                "versions": {
                    "python": platform.python_version(),
                    "stingray": stingray.__version__,
                    "numpy": np.__version__,
                    "scipy": scipy.__version__,
                    "astropy": astropy.__version__,
                },
                "parameters": deepcopy(effective),
            },
        }
    )
    return validate_psd_fit(record)


def fit_identity(record):
    validate_psd_fit(record)
    return deepcopy(
        {
            key: record[key]
            for key in (
                "schema",
                "result_id",
                "backend_session_id",
                "created_at",
                "parent",
                "settings",
                "warnings",
                "provenance",
            )
        }
    )


def psd_fit_projection(record):
    """Strict JSON-safe view; original numeric arrays remain in backend storage."""
    validate_psd_fit(record)
    return _plain(record)


def fit_table(record, *, schema_only=False):
    validate_psd_fit(record)
    stop = 0 if schema_only else len(record["freq"])
    table = Table()
    for key in ("freq", "power", "model_power", "ratio"):
        table[key] = np.array(record[key][:stop], copy=True)
    if "grouping" in record:
        table["m"] = psd_groups.effective_averages(record)[:stop]
        table["fourier_bins"] = np.asarray(
            record["grouping"]["bin_counts"], dtype=np.int64
        )[:stop]
    else:
        table["m"] = np.full(stop, record["m"], dtype=float)
    for key, values in record["components"].items():
        table[f"component_{key}"] = np.array(values[:stop], copy=True)
    table["freq"].unit = u.Hz
    for key in table.colnames:
        if key != "freq":
            table[key].unit = (
                u.dimensionless_unscaled
                if key in {"ratio", "m", "fourier_bins"}
                else _unit(record["norm"])
            )
    curve_keys = {"freq", "power", "model_power", "ratio", "components"}
    table.meta = _plain(
        {key: deepcopy(value) for key, value in record.items() if key not in curve_keys}
    )
    table.meta["psd_fit"] = deepcopy(table.meta)
    table.meta["result_identity"] = _plain(fit_identity(record))
    table.meta["component_columns"] = {
        key: f"component_{key}" for key in record["components"]
    }
    return table
