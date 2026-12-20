"""Numerical PSD assessments, bounded display views and complete trial exports.

Validation replays recorded Gamma random draws and equations. It never reruns
an optimizer or sampler, and a renderer preview cannot authorize trial export.
"""

from collections import OrderedDict
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import platform
import threading
from uuid import uuid4

import astropy
from astropy import units as u
from astropy.table import Table
import numpy as np
import scipy
from scipy.stats import beta
import stingray

from . import bounded_priors
from .fit_products import (
    MODEL_PARAMETERS,
    _integer,
    _number,
    _text,
    build_psd_fit_record,
    validate_power_evaluation_encoding,
    validate_psd_fit,
)
from .posterior_products import (
    _parent_power_encoding,
    posterior_identity,
    validate_posterior_fit_input,
    validate_psd_posterior,
)
from .project_archive import CHUNK, exact_portable_dtype, floating_format
from .psd_fit_math import evaluate_model, gamma_log_likelihood
from .spectrum_products import _export_metadata, _plain, _public_lineage, _unit

ASSESSMENT_SCHEMA = "stingray-explorer.psd-assessment.v1"
ASSESSMENT_VIEW_SCHEMA = "stingray-explorer.psd-assessment-view.v1"
ASSESSMENT_OPERATION = "modeling_psd_assessment"
POSTERIOR_DIGEST_FORMAT = "canonical-numeric-v1"
_AUTO_POSTERIOR_DIGEST = object()
MAX_ASSESSMENT_TRIALS = 2048
MAX_ASSESSMENT_BINS = 8192
MAX_ASSESSMENT_CELLS = 6_000_000
MAX_ASSESSMENT_METADATA_BYTES = 32 * 1024**2
DISPLAY_FREQUENCIES = 512
DISPLAY_TRIALS = 512
_VALIDATED = OrderedDict()
_VALIDATED_LOCK = threading.Lock()
NULL_NAMES = MODEL_PARAMETERS["power_law_constant"]
ALTERNATIVE_NAMES = MODEL_PARAMETERS["power_law_lorentzian_constant"]
TRIAL_FLOATS = (
    "null_log_likelihood",
    "alternative_log_likelihood",
    "lrt",
    "highest_outlier",
    "highest_outlier_frequency",
)
TRIAL_PARAMETERS = {
    "null_parameters": ("null_param", NULL_NAMES),
    "alternative_parameters": ("alternative_param", ALTERNATIVE_NAMES),
    "simulated_parameters": ("simulated_param", NULL_NAMES),
}


def claims_psd_assessment(value):
    return isinstance(value, dict) and (
        str(value.get("schema", "")).startswith("stingray-explorer.psd-assessment")
        or value.get("kind") == "psd_assessment"
        or isinstance(value.get("provenance"), dict)
        and value["provenance"].get("operation") == ASSESSMENT_OPERATION
    )


def _fail(field):
    raise ValueError(f"Invalid saved PSD assessment {field}")


def _preflight(value):
    """Bound allocations and reject all executable/object/nonfinite values."""
    active = set()
    pending = [(value, False, 0)]
    cells = 0
    while pending:
        item, leaving, depth = pending.pop()
        if leaving:
            active.remove(id(item))
            continue
        if depth > 100:
            _fail("declarative nesting")
        if isinstance(item, (dict, list, tuple)):
            if id(item) in active or len(item) > MAX_ASSESSMENT_CELLS:
                _fail("cyclic or oversized metadata")
            if isinstance(item, dict) and any(not isinstance(k, str) for k in item):
                _fail("metadata keys")
            active.add(id(item))
            pending.append((item, True, depth))
            values = item.values() if isinstance(item, dict) else item
            pending.extend((child, False, depth + 1) for child in values)
        elif isinstance(item, np.ndarray):
            if (
                item.size > MAX_ASSESSMENT_CELLS
                or item.dtype.kind not in "bifu"
                or not np.isfinite(item).all()
            ):
                _fail("array budget, type or finite values")
            if np.ma.is_masked(item):
                _fail("masked array")
            cells += int(item.size)
        elif item is None or isinstance(item, (str, bool, np.bool_, int, np.integer)):
            if isinstance(item, str) and len(item.encode("utf-8")) > 1_048_576:
                _fail("metadata text size")
            cells += 1
        elif isinstance(item, (float, np.floating)) and np.isfinite(item):
            cells += 1
        else:
            _fail("declarative metadata")
        if cells > MAX_ASSESSMENT_CELLS:
            _fail("aggregate scalar budget")


def _array(value, field, *, shape=None, kind="fiu", positive=False):
    # All arbitrary list allocations are bounded by _preflight before this call.
    array = np.asarray(value)
    if (
        array.dtype.kind not in kind
        or not np.isfinite(array).all()
        or shape is not None
        and array.shape != shape
        or positive
        and np.any(array <= 0)
    ):
        _fail(field)
    return array


def _identity(value, field):
    if (
        not isinstance(value, dict)
        or set(value) != {"name", "result_id", "backend_session_id"}
        or any(not _text(value.get(k)) for k in value)
    ):
        _fail(field)
    return value


def _parent(record):
    return {k: record[k] for k in ("name", "result_id", "backend_session_id")}


def _equal(actual, expected):
    if isinstance(expected, np.ndarray):
        array = np.asarray(actual)
        return (
            array.dtype == expected.dtype
            and array.shape == expected.shape
            and np.array_equal(array, expected)
        )
    if isinstance(expected, dict):
        return (
            isinstance(actual, dict)
            and actual.keys() == expected.keys()
            and all(_equal(actual[k], v) for k, v in expected.items())
        )
    if isinstance(expected, (list, tuple)):
        return (
            isinstance(actual, (list, tuple))
            and len(actual) == len(expected)
            and all(_equal(a, b) for a, b in zip(actual, expected))
        )
    return actual == expected


def _digest(value, *, canonical=False):
    """Fingerprint scientific content; canonical parents omit nonnumeric padding."""
    digest = hashlib.sha256()

    def exact_float(item):
        numerator, denominator = item.as_integer_ratio()
        digest.update(
            b"negative-zero;" if numerator == 0 and np.signbit(item) else b"ratio:"
        )
        digest.update(f"{numerator}/{denominator};".encode())

    def visit_extended(array):
        portable = exact_portable_dtype(array)
        if portable is not None:
            # Match the archive's exact portable copy, including its dtype.
            digest.update(b"array" + portable.str.encode() + repr(array.shape).encode())
            block = max(1, CHUNK // array.dtype.itemsize)
            for start in range(0, array.size, block):
                digest.update(array.flat[start : start + block].astype(portable).tobytes())
            return
        # A wider value may require its original numerical ABI. Use its exact
        # binary value and floating format, including signed zero, irrespective
        # of x87 padding, storage layout or scalar decimal formatting.
        digest.update(
            b"extended-array:"
            + array.dtype.str.encode()
            + repr(array.shape).encode()
            + repr(floating_format(array.dtype)).encode()
        )
        for item in array.flat:
            exact_float(item)

    def visit(item):
        if isinstance(item, np.ndarray):
            if canonical and item.dtype.kind == "f" and item.dtype.itemsize > 8:
                visit_extended(item)
                return
            digest.update(
                b"array" + item.dtype.str.encode() + repr(item.shape).encode()
            )
            digest.update(np.ascontiguousarray(item).tobytes())
        elif isinstance(item, dict):
            digest.update(b"mapping{")
            for key in sorted(item):
                visit(key)
                visit(item[key])
            digest.update(b"}")
        elif isinstance(item, (list, tuple)):
            digest.update(b"list[")
            for child in item:
                visit(child)
            digest.update(b"]")
        elif isinstance(item, (bool, np.bool_)):
            digest.update(b"true" if item else b"false")
        elif isinstance(item, (int, np.integer)):
            digest.update(b"integer:" + str(int(item)).encode())
        elif isinstance(item, (float, np.floating)):
            converted = float(item)
            if canonical and isinstance(item, np.floating) and converted != item:
                digest.update(b"extended-float:" + item.dtype.str.encode())
                digest.update(repr(floating_format(item.dtype)).encode())
                exact_float(item)
            else:
                digest.update(b"float:" + converted.hex().encode())
        else:
            digest.update(type(item).__name__.encode() + b":" + repr(item).encode())

    visit(value)
    return digest.hexdigest()


def _metadata(record):
    return {key: value for key, value in record.items() if key != "trials"}


def _metadata_budget(value, *, reserved_bytes=0):
    # Estimate before converting NumPy arrays into Python scalar lists.
    pending = [value]
    estimate = reserved_bytes
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            estimate += 2 + sum(6 * len(k) + 4 for k in item)
            pending.extend(item.values())
        elif isinstance(item, (list, tuple)):
            estimate += 2 + len(item)
            pending.extend(item)
        elif isinstance(item, np.ndarray):
            estimate += int(item.size) * 26 + 2 * sum(item.shape)
        elif isinstance(item, str):
            estimate += 6 * len(item.encode("utf-8")) + 2
        else:
            estimate += 40
        if estimate > MAX_ASSESSMENT_METADATA_BYTES:
            raise ValueError("PSD assessment metadata exceeds the 32 MiB export limit")
    if (
        reserved_bytes
        + len(
            json.dumps(_plain(value), allow_nan=False, separators=(",", ":")).encode()
        )
        > MAX_ASSESSMENT_METADATA_BYTES
    ):
        raise ValueError("PSD assessment metadata exceeds the 32 MiB export limit")


def validate_assessment_storage_budget(
    null_fit, alternative_fit, null_posterior, simulations, starts
):
    """Preflight inherited numeric metadata before allocating experiment output."""
    if (
        not _integer(simulations, 32)
        or simulations > MAX_ASSESSMENT_TRIALS
        or not _integer(starts, 1)
        or starts > 5
    ):
        _fail("storage admission controls")
    if not 3 <= len(null_fit["freq"]) <= MAX_ASSESSMENT_BINS:
        _fail("assessment frequency budget (8192 fitted bins)")
    _metadata_budget(
        {
            "input_snapshot": {
                "null_fit": null_fit,
                "alternative_fit": alternative_fit,
                "null_posterior": _posterior_snapshot(null_posterior),
            },
            "observed": {"null_fit": null_fit, "alternative_fit": alternative_fit},
            "freq": null_fit["freq"],
            "power": null_fit["power"],
        },
        reserved_bytes=simulations * (4096 + 1024 * starts),
    )


def _requires_canonical_digest(value):
    # Inspect the representation, not the contents of ordinary large arrays.
    if isinstance(value, np.ndarray):
        return value.dtype.kind == "f" and value.dtype.itemsize > 8
    if isinstance(value, dict):
        return any(_requires_canonical_digest(item) for item in value.values())
    if isinstance(value, (tuple, list)):
        return any(_requires_canonical_digest(item) for item in value)
    return isinstance(value, np.floating) and float(value) != value


def _posterior_snapshot(posterior, *, digest_format=_AUTO_POSTERIOR_DIGEST):
    if digest_format is _AUTO_POSTERIOR_DIGEST:
        digest_format = (
            POSTERIOR_DIGEST_FORMAT if _requires_canonical_digest(posterior) else None
        )
    return {
        "identity": posterior_identity(posterior),
        "scientific_digest": _digest(posterior, canonical=digest_format is not None),
        **(
            {"scientific_digest_format": digest_format} if digest_format is not None else {}
        ),
        "chain_shape": list(np.asarray(posterior["chain"]).shape),
        **{
            key: deepcopy(posterior[key])
            for key in (
                "parameters",
                "parameter_order",
                "priors",
                "diagnostics",
                "sampling",
            )
        },
    }


def _same_input(null_fit, alternative_fit):
    for fit in (null_fit, alternative_fit):
        validate_psd_fit(fit)
    if (
        null_fit["model"] != "power_law_constant"
        or alternative_fit["model"] != "power_law_lorentzian_constant"
    ):
        _fail("comparison model pair")
    for key in ("parent", "norm", "m", "reference_frequency", "parameter_convention"):
        if not _equal(null_fit[key], alternative_fit[key]):
            _fail("matching comparison inputs")
    for key in ("freq", "power"):
        if not _equal(null_fit[key], alternative_fit[key]):
            _fail("matching comparison numerical inputs")
    if null_fit.get("power_evaluation_encoding") != alternative_fit.get("power_evaluation_encoding"):
        _fail("matching comparison normalized power evaluation")
    if not _equal(null_fit["input_snapshot"], alternative_fit["input_snapshot"]):
        _fail("matching comparison source snapshots")


def _tail(observed, values, success):
    n = len(success)
    valid = int(np.count_nonzero(success))
    k = int(np.count_nonzero(values[success] >= observed))
    return _tail_counts(observed, n, valid, k)


def _tail_counts(observed, n, valid, k):
    failures = n - valid
    alpha = (1 - 0.95) / 2
    low = 0.0 if k == 0 else float(beta.ppf(alpha, k, n - k + 1))
    high_k = k + failures
    high = 1.0 if high_k == n else float(beta.ppf(1 - alpha, high_k + 1, n - high_k))
    return {
        "observed": float(observed),
        "exceedances": k,
        "successful_trials": valid,
        "failed_trials": failures,
        "total_trials": n,
        "estimate": None if failures else k / n,
        "interval": [low, high],
        "confidence": 0.95,
        "method": "clopper_pearson_with_unknown_failures",
        "status": "incomplete" if failures else "complete",
        "resolution": 1 / n,
        "zero_exceedances": k == 0,
        "interpretation": "Conditional replicated-experiment Monte Carlo interval over the fixed empirical posterior; MCMC approximation uncertainty is not included",
    }


def _close(actual, expected, field, *, rtol=1e-9, atol=1e-10):
    if (
        not _number(actual)
        or not _number(expected)
        or not np.allclose(actual, expected, rtol=rtol, atol=atol)
    ):
        _fail(field)


def _lrt_v1(power, null_mean, alternative_mean, m):
    """The validated v1 stable full-Gamma likelihood difference."""
    from .psd_assessment_math import likelihood_ratio_statistic

    value = likelihood_ratio_statistic(power, null_mean, alternative_mean, m)
    if value < -1e-8:
        _fail("alternative fit below its nested null likelihood")
    return max(0.0, value)


def _validate_trial_parameters(values, rows, field):
    for column, row in enumerate(rows):
        samples = values[:, column]
        if np.any(samples < row["lower"]) or np.any(samples > row["upper"]):
            _fail(field + " parameter bounds")
        if row["fixed"] and np.any(samples != row["value"]):
            _fail(field + " fixed parameters")


def _generator(state, field):
    try:
        bit_generator = np.random.PCG64(0)
        bit_generator.state = deepcopy(state)
        return np.random.Generator(bit_generator)
    except (ValueError, TypeError, KeyError, OverflowError) as error:
        raise ValueError(f"Invalid saved PSD assessment {field}") from error


def _configuration(fit):
    return {
        row["name"]: {key: row[key] for key in ("value", "lower", "upper", "fixed")}
        for row in fit["parameters"]
    }


def _validate_refits(
    frequency,
    power,
    m,
    null_parent,
    alternative_parent,
    null_values,
    alternative_values,
    null_convergence,
    alternative_convergence,
):
    """Check actual bounded stationarity and precision, never repeat a fit."""
    from .psd_assessment_math import (
        alternative_refit_parameters,
        validate_refit_stationarity,
    )

    null_config = _configuration(null_parent)
    alternative_base = _configuration(alternative_parent)
    null_values = dict(zip(NULL_NAMES, null_values))
    validate_refit_stationarity(
        frequency,
        power,
        m,
        "power_law_constant",
        null_config,
        null_values,
        null_convergence,
    )
    alternate_config = alternative_refit_parameters(
        null_config, alternative_base, null_values
    )
    validate_refit_stationarity(
        frequency,
        power,
        m,
        "power_law_lorentzian_constant",
        alternate_config,
        dict(zip(ALTERNATIVE_NAMES, alternative_values)),
        alternative_convergence,
    )
    return null_config, alternate_config


# Expected (null, alternative) optimizer outcomes at each return path of
# _evaluate_dataset. None means the experiment has no fit for that stage.
_FAILURE_OUTCOMES = {
    "simulation_generation": (None, None),
    "numerical_refit": (None, None),
    "null_fit": (False, None),
    "alternative_fit": (True, False),
    "nested_likelihood": (True, True),
}


def _trial_index(value):
    return isinstance(value, (int, np.integer)) and not isinstance(value, bool)


def _failure_rows(failures, expected_indices):
    if not isinstance(failures, list) or len(failures) != len(expected_indices):
        _fail("complete failed-trial accounting")
    rows = {}
    for item in failures:
        if (
            not isinstance(item, dict)
            or not _trial_index(item.get("index"))
            or not _text(item.get("stage"))
            or item["stage"] not in _FAILURE_OUTCOMES
            or not _text(item.get("message"))
        ):
            _fail("failed trial identity, stage or message")
        rows[item["index"]] = item
    if rows.keys() != set(expected_indices):
        _fail("complete failed-trial accounting")
    return rows


def _validate_outcomes(diagnostics, failures, count):
    if not isinstance(diagnostics, list) or len(diagnostics) != count:
        _fail("per-trial fit diagnostics")
    for index, item in enumerate(diagnostics):
        if (
            not isinstance(item, dict)
            or not _trial_index(item.get("index"))
            or item["index"] != index
        ):
            _fail("per-trial fit diagnostics")
        failure = failures.get(index)
        outcomes = (
            (True, True) if failure is None else _FAILURE_OUTCOMES[failure["stage"]]
        )
        for key, expected in zip(("null", "alternative"), outcomes):
            fit = item.get(key)
            if expected is None:
                if fit is not None:
                    _fail("unexpected trial optimizer diagnostics")
            elif not isinstance(fit, dict) or fit.get("success") is not expected:
                _fail("trial optimizer outcome")
            elif not expected and fit.get("message") != failure["message"]:
                _fail("trial optimizer failure message")


def _validate_replay(record, null_fit, alternative_fit, snapshot, trials, success):
    n = len(success)
    rng = record["rng"]
    if (
        rng.get("bit_generator") != "PCG64"
        or not _integer(rng.get("seed"))
        or rng["seed"] > 2**32 - 1
    ):
        _fail("random generator convention")
    children = np.random.SeedSequence(rng["seed"]).spawn(2)
    expected_initial = [np.random.PCG64(child).state for child in children]
    if (
        rng.get("algorithm")
        != "SeedSequence.spawn(2); PCG64 selection then sequential Gamma powers v1"
        or not _equal(rng.get("selection_initial_state"), expected_initial[0])
        or not _equal(rng.get("power_initial_state"), expected_initial[1])
    ):
        _fail("seed-derived random generator streams")
    selection = _generator(rng.get("selection_initial_state"), "selection RNG")
    power_rng = _generator(rng.get("power_initial_state"), "power RNG")
    total_draws = int(np.prod(snapshot["chain_shape"][:2]))
    expected_indices = selection.integers(0, total_draws, size=n, dtype=np.int64)
    if not np.array_equal(
        trials["posterior_draw_index"], expected_indices
    ) or not _equal(selection.bit_generator.state, rng.get("selection_final_state")):
        _fail("recorded posterior selection stream")
    frequency = np.asarray(record["freq"])
    m = record["m"]
    null_rows = null_fit["parameters"]
    alternative_rows = alternative_fit["parameters"]
    generated = trials["simulated_parameters"]
    fixed = {row["name"]: row["value"] for row in null_rows if row["fixed"]}
    for column, name in enumerate(NULL_NAMES):
        if name in fixed:
            if np.any(generated[:, column] != fixed[name]):
                _fail("generating fixed parameter")
        else:
            prior = snapshot["priors"][name]
            if np.any(generated[:, column] < prior["lower"]) or np.any(
                generated[:, column] > prior["upper"]
            ):
                _fail("generating parameter prior support")
    _validate_trial_parameters(
        trials["null_parameters"][success], null_rows, "null trial"
    )
    _validate_trial_parameters(
        trials["alternative_parameters"][success], alternative_rows, "alternative trial"
    )
    stages = {item["index"]: item["stage"] for item in record["failures"]}
    for index in range(n):
        mean = evaluate_model(
            frequency, "power_law_constant", dict(zip(NULL_NAMES, generated[index]))
        )
        simulated = power_rng.gamma(m, mean / m, size=frequency.shape)
        invalid_generation = not np.isfinite(simulated).all() or np.any(simulated <= 0)
        failed_stage = stages.get(index)
        if invalid_generation:
            if success[index] or failed_stage != "simulation_generation":
                _fail("replayed invalid Gamma generation accounting")
            continue
        if failed_stage == "simulation_generation":
            _fail("replayed valid Gamma generation accounting")
        if not success[index]:
            continue
        null_mean = evaluate_model(
            frequency,
            "power_law_constant",
            dict(zip(NULL_NAMES, trials["null_parameters"][index])),
        )
        alternative_mean = evaluate_model(
            frequency,
            "power_law_lorentzian_constant",
            dict(zip(ALTERNATIVE_NAMES, trials["alternative_parameters"][index])),
        )
        diagnostics = record["fit_diagnostics"][index]
        _validate_refits(
            frequency,
            simulated,
            m,
            null_fit,
            alternative_fit,
            trials["null_parameters"][index],
            trials["alternative_parameters"][index],
            diagnostics["null"],
            diagnostics["alternative"],
        )
        _close(
            trials["null_log_likelihood"][index],
            gamma_log_likelihood(simulated, null_mean, m),
            "null trial physical likelihood",
            rtol=1e-11,
            atol=1e-8,
        )
        _close(
            trials["alternative_log_likelihood"][index],
            gamma_log_likelihood(simulated, alternative_mean, m),
            "alternative trial physical likelihood",
            rtol=1e-11,
            atol=1e-8,
        )
        _close(
            trials["lrt"][index],
            _lrt_v1(simulated, null_mean, alternative_mean, m),
            "trial likelihood ratio",
            rtol=1e-9,
            atol=1e-8,
        )
        ratio = (
            2
            * np.longdouble(m)
            * simulated.astype(np.longdouble)
            / null_mean.astype(np.longdouble)
        )
        peak = int(np.argmax(ratio))
        _close(
            trials["highest_outlier"][index],
            float(ratio[peak]),
            "trial highest normalized outlier",
        )
        if trials["highest_outlier_frequency"][index] != frequency[peak]:
            _fail("trial highest outlier frequency")
    if not _equal(power_rng.bit_generator.state, rng.get("power_final_state")):
        _fail("recorded Gamma power stream")


def _validate_snapshot(record):
    snapshot = record.get("input_snapshot")
    if not isinstance(snapshot, dict):
        _fail("input snapshots")
    null_fit = snapshot.get("null_fit")
    alternative_fit = snapshot.get("alternative_fit")
    _same_input(null_fit, alternative_fit)
    for key, fit in (("null_fit", null_fit), ("alternative_fit", alternative_fit)):
        if record[key] != _parent(fit) or fit["parent"] != record["source_spectrum"]:
            _fail("captured fit identities")
    for key in ("freq", "power"):
        if not _equal(record[key], null_fit[key]):
            _fail("captured numerical inputs")
    if record["m"] != null_fit["m"] or record["norm"] != null_fit["norm"]:
        _fail("captured normalization or averaging")
    posterior = snapshot.get("null_posterior")
    if not isinstance(posterior, dict):
        _fail("null posterior snapshot")
    identity = posterior.get("identity")
    if not isinstance(identity, dict) or any(
        identity.get(key) != record["null_posterior"][key]
        for key in ("result_id", "backend_session_id")
    ):
        _fail("captured posterior identity")
    if (
        identity.get("parent_fit") != record["null_fit"]
        or identity.get("source_spectrum") != record["source_spectrum"]
    ):
        _fail("captured posterior parents")
    posterior_settings = identity.get("settings", {})
    posterior_effective = posterior_settings.get("effective", {}) if isinstance(posterior_settings, dict) else None
    if (
        not isinstance(posterior_effective, dict)
        or posterior_effective.get("power_evaluation_encoding") != null_fit.get("power_evaluation_encoding")
    ):
        _fail("captured posterior normalized power evaluation")
    digest = posterior.get("scientific_digest")
    if (
        not isinstance(digest, str)
        or len(digest) != 64
        or any(c not in "0123456789abcdef" for c in digest)
    ):
        _fail("posterior scientific fingerprint")
    if (
        "scientific_digest_format" in posterior
        and posterior["scientific_digest_format"] != POSTERIOR_DIGEST_FORMAT
    ):
        _fail("posterior scientific fingerprint format")
    if posterior.get("parameters") != null_fit["parameters"]:
        _fail("captured posterior parameters")
    free = [row["name"] for row in null_fit["parameters"] if not row["fixed"]]
    shape = posterior.get("chain_shape")
    if (
        posterior.get("parameter_order") != free
        or not isinstance(shape, list)
        or len(shape) != 3
        or any(not _integer(v, 1) for v in shape)
        or shape[2] != len(free)
        or shape[0] * shape[1] > 200_000
    ):
        _fail("captured posterior chain shape")
    diagnostics = posterior.get("diagnostics")
    if (
        not isinstance(diagnostics, dict)
        or diagnostics.get("status") != "adequate"
        or diagnostics.get("reliable") is not True
    ):
        _fail("verified adequate null posterior requirement")
    priors = posterior.get("priors")
    if not isinstance(priors, dict) or set(priors) != set(free):
        _fail("captured priors")
    for row in null_fit["parameters"]:
        if row["fixed"]:
            continue
        prior = priors[row["name"]]
        bounded_priors.validate_shape(prior)
        if (
            not isinstance(prior, dict)
            or any(not _number(prior.get(key)) for key in ("lower", "upper"))
            or not row["lower"] <= prior["lower"] < prior["upper"] <= row["upper"]
            or prior["kind"] == "log_uniform"
            and prior["lower"] <= 0
        ):
            _fail("null prior support inside fitted bounds")
    return null_fit, alternative_fit, posterior


def _validate_protocol(record, null_fit, alternative_fit):
    protocol = record.get("protocol")
    request = record["settings"]["requested"]
    frequency = np.asarray(record["freq"])
    resolution = float(np.median(np.diff(frequency)))
    null_rows = {row["name"]: row for row in null_fit["parameters"]}
    alternate = {row["name"]: row for row in alternative_fit["parameters"]}
    for name in NULL_NAMES:
        if (
            any(
                null_rows[name][field] != alternate[name][field]
                for field in ("lower", "upper", "fixed")
            )
            or null_rows[name]["fixed"]
            and null_rows[name]["value"] != alternate[name]["value"]
        ):
            _fail("nested continuum parameter family")
    amplitude = alternate["lorentzian_amplitude"]
    centroid = alternate["lorentzian_frequency"]
    width = alternate["lorentzian_fwhm"]
    if amplitude["fixed"] or amplitude["lower"] != 0 or amplitude["upper"] <= 0:
        _fail("nested zero-amplitude alternative")
    center_range = (
        [centroid["value"], centroid["value"]]
        if centroid["fixed"]
        else [centroid["lower"], centroid["upper"]]
    )
    width_range = (
        [width["value"], width["value"]]
        if width["fixed"]
        else [width["lower"], width["upper"]]
    )
    if (
        center_range[0] < frequency[0]
        or center_range[1] > frequency[-1]
        or width_range[0] < resolution
        and not np.isclose(width_range[0], resolution, rtol=1e-12, atol=0)
    ):
        _fail("declared resolved search domain")
    if not isinstance(protocol, dict):
        _fail("simulation protocol")
    expected = {
        "version": "posterior_predictive_refit_v1",
        "method": "posterior_predictive_refit",
        "null_model": "power_law_constant",
        "alternative_model": "power_law_lorentzian_constant",
        "frequency_range": [float(frequency[0]), float(frequency[-1])],
        "frequency_resolution": resolution,
        "n_bins": len(frequency),
        "m": int(record["m"]),
        "norm": record["norm"],
        "null_parameter_order": list(NULL_NAMES),
        "alternative_parameter_order": list(ALTERNATIVE_NAMES),
        "negative_lrt_tolerance": 1e-8,
        "tail_confidence": 0.95,
        "search": {
            "centroid_fixed": centroid["fixed"],
            "centroid_range": center_range,
            "width_fixed": width["fixed"],
            "width_range": width_range,
            "scope": "fixed_centroid_template"
            if centroid["fixed"]
            else "declared_centroid_band",
        },
        "simulations": len(record["trials"]["index"]),
        "starts": request.get("starts"),
        "max_iterations": request.get("max_iterations"),
        "work_limit": 500_000_000,
    }
    for key, value in expected.items():
        if protocol.get(key) != value:
            _fail("declared protocol " + key)
    if (
        not _integer(protocol["starts"], 1)
        or protocol["starts"] > 5
        or not _integer(protocol["max_iterations"], 20)
        or protocol["max_iterations"] > 3000
    ):
        _fail("protocol optimizer controls")
    if not centroid["fixed"] and protocol["starts"] < 2:
        _fail("declared centroid search needs data-dependent starts")
    work = (
        (protocol["simulations"] + 1)
        * protocol["n_bins"]
        * protocol["starts"]
        * protocol["max_iterations"]
        * 2
    )
    if protocol.get("work_estimate") != work or work > protocol["work_limit"]:
        _fail("protocol resource admission")
    # These declarative v1 labels describe the actual replicated experiment.
    # A saved file cannot relabel a bounded search as a global significance.
    from .psd_assessment_math import (
        INVALID_TRIAL_CONVENTION,
        LIMITATIONS,
        SEARCH_STRATEGY,
    )

    if (
        protocol.get("search_strategy") != SEARCH_STRATEGY
        or protocol.get("invalid_trial_convention") != INVALID_TRIAL_CONVENTION
        or record["limitations"] != LIMITATIONS
    ):
        _fail("frozen v1 interpretation and search conventions")
    if (
        protocol.get("start_values")
        != "Captured continuum fitted values; free Lorentzian centroid starts at the declared-bound midpoint and free width at the declared-bound geometric mean; alternate embedded-null first point then the existing deterministic data-dependent starts"
        or protocol.get("failure_policy")
        != "All requested trials remain in the denominator; any failed whole-trial refit withholds the point tail estimate and widens the interval by treating failed outcomes as unknown"
    ):
        _fail("frozen v1 failure interpretation")
    definitions = protocol.get("statistic_definitions")
    expected_definitions = {
        "lrt": "Twice the full Gamma log-likelihood improvement, evaluated by stable mean-ratio differences; a materially negative nested improvement fails the trial",
        "highest_outlier": "Maximum over the complete fitted frequency band of 2 * m * observed_power / refitted_null_mean_power",
        "tail_comparison": "replicate statistic >= observed statistic; ties count as exceedances",
    }
    if definitions != expected_definitions:
        _fail("protocol statistic definitions")
    if protocol.get("limitations") != record["limitations"]:
        _fail("protocol scientific limitations")


def validate_psd_assessment(record):
    if not isinstance(record, dict) or record.get("schema") != ASSESSMENT_SCHEMA:
        _fail("schema")
    _preflight(record)
    for key in ("name", "result_id", "backend_session_id", "created_at"):
        if not _text(record.get(key)):
            _fail(key)
    try:
        if (
            datetime.fromisoformat(record["created_at"].replace("Z", "+00:00")).tzinfo
            is None
        ):
            _fail("timestamp offset")
    except ValueError as error:
        raise ValueError("Invalid saved PSD assessment completion time") from error
    parents = [
        _identity(record.get(key), key)
        for key in ("null_fit", "alternative_fit", "null_posterior", "source_spectrum")
    ]
    if len({record["result_id"], *(parent["result_id"] for parent in parents)}) != 5:
        _fail("distinct scientific identities")
    frequency = _array(record.get("freq"), "frequency", positive=True)
    if (
        frequency.ndim != 1
        or not 3 <= len(frequency) <= MAX_ASSESSMENT_BINS
        or np.any(np.diff(frequency) <= 0)
    ):
        _fail("frequency ordering")
    _array(record.get("power"), "powers", shape=frequency.shape, positive=True)
    if not _integer(record.get("m"), 1) or record.get("norm") not in {
        "leahy",
        "frac",
        "abs",
        "none",
    }:
        _fail("averaging or normalization")
    null_fit, alternative_fit, snapshot = _validate_snapshot(record)
    observed = record.get("observed")
    if not isinstance(observed, dict):
        _fail("observed assessment")
    for key, source in (("null_fit", null_fit), ("alternative_fit", alternative_fit)):
        fit = observed.get(key)
        validate_psd_fit(fit)
        if (
            fit["model"] != source["model"]
            or fit["m"] != record["m"]
            or fit["norm"] != record["norm"]
            or fit["parent"] != record["source_spectrum"]
            or fit["convergence"]["success"] is not True
            or fit.get("power_evaluation_encoding") != source.get("power_evaluation_encoding")
        ):
            _fail("observed refit identity or convergence")
        for array_key in ("freq", "power"):
            if not _equal(fit[array_key], record[array_key]):
                _fail("observed refit numerical inputs")
        for actual, original in zip(fit["parameters"], source["parameters"]):
            if any(
                actual[field] != original[field]
                for field in ("name", "lower", "upper", "fixed")
            ):
                _fail("observed refit parameter constraints")
    null_mean = np.asarray(observed["null_fit"]["model_power"])
    alternative_mean = np.asarray(observed["alternative_fit"]["model_power"])
    from .psd_assessment_math import evaluated_observed_power

    evaluated_power = evaluated_observed_power(null_fit)
    null_config, alternative_config = _validate_refits(
        frequency,
        evaluated_power,
        record["m"],
        null_fit,
        alternative_fit,
        [row["value"] for row in observed["null_fit"]["parameters"]],
        [row["value"] for row in observed["alternative_fit"]["parameters"]],
        observed["null_fit"]["convergence"],
        observed["alternative_fit"]["convergence"],
    )
    for key, configuration in (
        ("null_fit", null_config),
        ("alternative_fit", alternative_config),
    ):
        if any(
            row["initial_value"] != configuration[row["name"]]["value"]
            for row in observed[key]["parameters"]
        ):
            _fail("observed refit declared starting values")
    _close(
        observed.get("lrt"),
        _lrt_v1(evaluated_power, null_mean, alternative_mean, record["m"]),
        "observed likelihood ratio",
        rtol=1e-9,
        atol=1e-8,
    )
    normalized = (
        2
        * np.longdouble(record["m"])
        * np.asarray(evaluated_power, dtype=np.longdouble)
        / null_mean.astype(np.longdouble)
    )
    peak = int(np.argmax(normalized))
    if (
        observed.get("highest_outlier_index") != peak
        or observed.get("highest_outlier_frequency") != frequency[peak]
    ):
        _fail("observed highest outlier location")
    _close(
        observed.get("highest_outlier"),
        float(normalized[peak]),
        "observed highest outlier",
    )
    trials = record.get("trials")
    if not isinstance(trials, dict):
        _fail("trial table")
    index = _array(trials.get("index"), "trial indices", kind="iu")
    if index.ndim != 1:
        _fail("trial index dimensions")
    n = len(index)
    if (
        index.ndim != 1
        or not 32 <= n <= MAX_ASSESSMENT_TRIALS
        or not np.array_equal(index, np.arange(n))
    ):
        _fail("trial count or order")
    selected = _array(
        trials.get("posterior_draw_index"),
        "posterior draw indices",
        shape=(n,),
        kind="iu",
    )
    if np.any(selected >= np.prod(snapshot["chain_shape"][:2])):
        _fail("posterior draw range")
    success = _array(trials.get("success"), "trial success mask", shape=(n,), kind="b")
    for key in TRIAL_FLOATS:
        _array(trials.get(key), key, shape=(n,))
    for key, (_, names) in TRIAL_PARAMETERS.items():
        _array(trials.get(key), key, shape=(n, len(names)))
    if set(trials) != {
        "index",
        "posterior_draw_index",
        "success",
        *TRIAL_FLOATS,
        *TRIAL_PARAMETERS,
    }:
        _fail("declared trial columns")
    arrays = {key: np.asarray(value) for key, value in trials.items()}
    for key in (*TRIAL_FLOATS, "null_parameters", "alternative_parameters"):
        if np.any(arrays[key][~success] != 0):
            _fail("failed trial zero placeholders")
    failures = _failure_rows(record.get("failures"), np.flatnonzero(~success))
    _validate_outcomes(record.get("fit_diagnostics"), failures, n)
    tail = record.get("tail")
    if not isinstance(tail, dict) or set(tail) != {"lrt", "highest_outlier"}:
        _fail("tail summaries")
    for key in tail:
        expected = _tail(observed[key], arrays[key], success)
        if tail[key] != expected:
            _fail("tail counts, intervals or failure denominator")
    status = "complete" if bool(np.all(success)) else "incomplete"
    if record.get("status") != status:
        _fail("completion qualification")
    for key in ("warnings", "limitations"):
        if not isinstance(record.get(key), list) or any(
            not isinstance(item, str) for item in record[key]
        ):
            _fail(key)
    if not record["limitations"]:
        _fail("scientific limitations")
    settings = record.get("settings")
    if not isinstance(settings, dict) or any(
        not isinstance(settings.get(key), dict) for key in ("requested", "effective")
    ):
        _fail("settings")
    requested = settings["requested"]
    if requested.get("simulations") != n or requested.get("seed") != record.get(
        "rng", {}
    ).get("seed"):
        _fail("requested simulation controls")
    for key, parent in (
        ("null_fit_name", record["null_fit"]),
        ("alternative_fit_name", record["alternative_fit"]),
        ("posterior_name", record["null_posterior"]),
    ):
        if requested.get(key) != parent["name"]:
            _fail("requested parent names")
    if requested.get("output_name") != record["name"] or any(
        requested.get(key) != record[parent]["result_id"]
        for key, parent in (
            ("expected_null_fit_id", "null_fit"),
            ("expected_alternative_fit_id", "alternative_fit"),
            ("expected_posterior_id", "null_posterior"),
        )
    ):
        _fail("requested immutable identities or output name")
    if settings["effective"] != {
        "simulations": n,
        "seed": record["rng"]["seed"],
        "protocol": record["protocol"],
        "norm": record["norm"],
        "m": record["m"],
        "n_bins": len(frequency),
        **({"power_evaluation_encoding": null_fit["power_evaluation_encoding"]}
           if "power_evaluation_encoding" in null_fit else {}),
    }:
        _fail("effective simulation controls")
    _validate_protocol(record, null_fit, alternative_fit)
    provenance = record.get("provenance")
    if (
        not isinstance(provenance, dict)
        or provenance.get("operation") != ASSESSMENT_OPERATION
        or any(
            provenance.get(key) != record[key]
            for key in (
                "null_fit",
                "alternative_fit",
                "null_posterior",
                "source_spectrum",
            )
        )
        or not isinstance(provenance.get("versions"), dict)
    ):
        _fail("provenance")
    encoding = null_fit.get("power_evaluation_encoding")
    if _parent_power_encoding(provenance) != encoding:
        _fail("normalized power evaluation provenance")
    validate_power_evaluation_encoding(record["power"], encoding, record["warnings"])
    if any(
        not _text(provenance["versions"].get(key))
        for key in ("python", "stingray", "numpy", "scipy", "astropy")
    ):
        _fail("recorded scientific runtime versions")
    required_warnings = {
        *null_fit["warnings"],
        *alternative_fit["warnings"],
        *snapshot["identity"]["warnings"],
        *observed["null_fit"]["warnings"],
        *observed["alternative_fit"]["warnings"],
        "This is a conditional posterior-predictive model check; no posterior probability that a QPO exists is calculated.",
    }
    if not required_warnings.issubset(record["warnings"]):
        _fail("preserved parent and assessment scientific warnings")
    _metadata_budget(_metadata(record))
    fingerprint = _digest(record)
    with _VALIDATED_LOCK:
        cached = fingerprint in _VALIDATED
        if cached:
            _VALIDATED.move_to_end(fingerprint)
    if not cached:
        try:
            _validate_replay(
                record, null_fit, alternative_fit, snapshot, arrays, success
            )
        except ValueError as error:
            if provenance["versions"]["numpy"] != np.__version__:
                raise ValueError(
                    f"{error}. Recorded Gamma replay also requires a compatible scientific runtime; "
                    f"this product records NumPy {provenance['versions']['numpy']} and the current runtime is {np.__version__}"
                ) from error
            raise
        with _VALIDATED_LOCK:
            _VALIDATED[fingerprint] = True
            while len(_VALIDATED) > 16:
                _VALIDATED.popitem(last=False)
    return record


def build_psd_assessment_record(
    *,
    name,
    backend_session_id,
    null_fit,
    alternative_fit,
    null_posterior,
    request_dict,
    math_result,
):
    """Stamp complete numerical output without changing parent or trial values."""
    _same_input(null_fit, alternative_fit)
    validate_psd_posterior(null_posterior)
    validate_posterior_fit_input(null_posterior, null_fit)
    if (
        null_posterior["diagnostics"]["status"] != "adequate"
        or null_posterior["diagnostics"]["reliable"] is not True
    ):
        _fail("verified adequate null posterior requirement")
    validate_assessment_storage_budget(
        null_fit,
        alternative_fit,
        null_posterior,
        request_dict["simulations"],
        request_dict["starts"],
    )
    snapshot = {
        "null_fit": null_fit,
        "alternative_fit": alternative_fit,
        "null_posterior": _posterior_snapshot(null_posterior),
    }
    _metadata_budget(
        {
            "input_snapshot": snapshot,
            **{key: value for key, value in math_result.items() if key != "trials"},
        }
    )
    _preflight(math_result["trials"])
    record = deepcopy(math_result)
    for key, value in record["trials"].items():
        record["trials"][key] = np.array(value, copy=True)
    created = datetime.now(timezone.utc).isoformat()
    record.update(
        schema=ASSESSMENT_SCHEMA,
        name=name,
        result_id=str(uuid4()),
        backend_session_id=backend_session_id,
        created_at=created,
        null_fit=_parent(null_fit),
        alternative_fit=_parent(alternative_fit),
        null_posterior=_parent(null_posterior),
        source_spectrum=deepcopy(null_fit["parent"]),
        freq=np.array(null_fit["freq"], copy=True),
        power=np.array(null_fit["power"], copy=True),
        m=null_fit["m"],
        norm=null_fit["norm"],
        status="complete"
        if bool(np.all(record["trials"]["success"]))
        else "incomplete",
        input_snapshot=deepcopy(snapshot),
    )
    for key, parent_fit in (
        ("null_fit", null_fit),
        ("alternative_fit", alternative_fit),
    ):
        fit_math = record["observed"][key]
        refit_name = name + ":" + key + "_refit"
        if "power_evaluation_encoding" in parent_fit:
            suffix = "_" + key + "_refit"
            refit_name = name[:64 - len(suffix)] + suffix
        fit_request = {
            "name": parent_fit["parent"]["name"],
            "expected_result_id": parent_fit["parent"]["result_id"],
            "output_name": refit_name,
            "model": parent_fit["model"],
            "parameters": {
                row["name"]: {
                    "value": row["initial_value"],
                    "lower": row["lower"],
                    "upper": row["upper"],
                    "fixed": row["fixed"],
                }
                for row in fit_math["parameters"]
            },
            "min_freq": float(record["freq"][0]),
            "max_freq": float(record["freq"][-1]),
            "max_iterations": request_dict["max_iterations"],
            "starts": request_dict["starts"],
        }
        record["observed"][key] = build_psd_fit_record(
            name=fit_request["output_name"],
            backend_session_id=backend_session_id,
            parent_name=parent_fit["parent"]["name"],
            parent_identity=parent_fit["input_snapshot"]["parent_identity"],
            request_dict=fit_request,
            math_result=fit_math,
            freq=record["freq"],
            power=record["power"],
            m=record["m"],
            frequency_indices=parent_fit["input_snapshot"]["frequency_indices"],
            norm=record["norm"],
            power_encoding=parent_fit.get("power_evaluation_encoding"),
        )
    record["settings"] = {
        "requested": _public_lineage(deepcopy(request_dict)),
        "effective": {
            "simulations": len(record["trials"]["index"]),
            "seed": record["rng"]["seed"],
            "protocol": deepcopy(record["protocol"]),
            "norm": record["norm"],
            "m": record["m"],
            "n_bins": len(record["freq"]),
        },
    }
    if "power_evaluation_encoding" in null_fit:
        record["settings"]["effective"]["power_evaluation_encoding"] = deepcopy(null_fit["power_evaluation_encoding"])
    record["warnings"] = list(
        dict.fromkeys(
            [
                *null_fit.get("warnings", []),
                *alternative_fit.get("warnings", []),
                *null_posterior.get("warnings", []),
                *record.get("warnings", []),
            ]
        )
    )
    record["provenance"] = {
        "operation": ASSESSMENT_OPERATION,
        **{
            key: deepcopy(record[key])
            for key in (
                "null_fit",
                "alternative_fit",
                "null_posterior",
                "source_spectrum",
            )
        },
        "versions": {
            "python": platform.python_version(),
            "stingray": stingray.__version__,
            "numpy": np.__version__,
            "scipy": scipy.__version__,
            "astropy": astropy.__version__,
        },
        "parent_provenance": _public_lineage(deepcopy(null_fit["provenance"])),
    }
    return validate_psd_assessment(record)


def assessment_identity(record):
    validate_psd_assessment(record)
    return deepcopy(
        {
            key: record[key]
            for key in (
                "schema",
                "result_id",
                "backend_session_id",
                "created_at",
                "null_fit",
                "alternative_fit",
                "null_posterior",
                "source_spectrum",
                "settings",
                "warnings",
                "provenance",
            )
        }
    )


def validate_assessment_parent_inputs(
    record, null_fit, alternative_fit, null_posterior
):
    """Bind every available canonical parent, including its full posterior chain."""
    validate_psd_assessment(record)
    _same_input(null_fit, alternative_fit)
    validate_psd_posterior(null_posterior)
    validate_posterior_fit_input(null_posterior, null_fit)
    for key, fit in (("null_fit", null_fit), ("alternative_fit", alternative_fit)):
        if _parent(fit) != record[key] or not _equal(
            fit, record["input_snapshot"][key]
        ):
            _fail("available " + key + " scientific snapshot")
    expected_posterior = record["input_snapshot"]["null_posterior"]
    if _parent(null_posterior) != record["null_posterior"] or not _equal(
        _posterior_snapshot(
            null_posterior,
            digest_format=expected_posterior.get("scientific_digest_format"),
        ),
        expected_posterior,
    ):
        _fail("available full posterior scientific snapshot")
    chain = np.asarray(null_posterior["chain"]).reshape(
        -1, len(null_posterior["parameter_order"])
    )
    selected = chain[np.asarray(record["trials"]["posterior_draw_index"])]
    columns = {
        name: column for column, name in enumerate(null_posterior["parameter_order"])
    }
    generated = np.asarray(record["trials"]["simulated_parameters"])
    for column, row in enumerate(null_fit["parameters"]):
        expected = row["value"] if row["fixed"] else selected[:, columns[row["name"]]]
        if not np.array_equal(
            generated[:, column], np.broadcast_to(expected, generated[:, column].shape)
        ):
            _fail(
                "selected generating parameters disagree with canonical posterior draws"
            )
    return record


def validate_assessment_source_input(record, spectrum):
    """Bind an available matching-ID source; historical absence is caller policy."""
    from .modeling_service import eligible_psd, frequency_grid_encoding, power_evaluation_encoding

    identity, frequency, power, averages = eligible_psd(spectrum)
    if (
        identity.get("result_id") != record["source_spectrum"]["result_id"]
        or identity.get("backend_session_id")
        != record["source_spectrum"]["backend_session_id"]
    ):
        _fail("available original source identity")
    snapshot = record["input_snapshot"]["null_fit"]["input_snapshot"]
    indices = np.asarray(snapshot["frequency_indices"])
    if (
        np.any(indices < 0)
        or np.any(indices >= len(frequency))
        or frequency_grid_encoding(spectrum.freq, frequency) != record["input_snapshot"]["null_fit"].get("frequency_grid_encoding")
        or power_evaluation_encoding(spectrum, selected=slice(int(indices[0]), int(indices[-1]) + 1))
        != record["input_snapshot"]["null_fit"].get("power_evaluation_encoding")
        or not _equal(frequency[indices], record["freq"])
        or not _equal(power[indices], record["power"])
        or averages != record["m"]
        or spectrum.norm != record["norm"]
        or not _equal(_public_lineage(identity), snapshot["parent_identity"])
    ):
        _fail("available original source scientific inputs")
    return record


def _indices(count, cap):
    return (
        np.arange(count, dtype=np.int64)
        if count <= cap
        else np.linspace(0, count - 1, cap, dtype=np.int64)
    )


def _observed_view(fit, indices):
    omitted = {
        "schema",
        "name",
        "result_id",
        "backend_session_id",
        "created_at",
        "parent",
        "settings",
        "input_snapshot",
        "provenance",
        "freq",
        "power",
    }
    result = deepcopy({key: value for key, value in fit.items() if key not in omitted})
    result["view_kind"] = "psd_fit_summary"
    for key in ("model_power", "ratio"):
        result[key] = np.asarray(fit[key])[indices]
    result["components"] = {
        key: np.asarray(value)[indices] for key, value in fit["components"].items()
    }
    return result


def psd_assessment_projection(record):
    validate_psd_assessment(record)
    frequency_indices = _indices(len(record["freq"]), DISPLAY_FREQUENCIES)
    trial_indices = _indices(len(record["trials"]["index"]), DISPLAY_TRIALS)
    omitted = {
        "schema",
        "input_snapshot",
        "freq",
        "power",
        "observed",
        "trials",
        "rng",
        "fit_diagnostics",
        "failures",
    }
    view = deepcopy({key: value for key, value in record.items() if key not in omitted})
    view.update(schema=ASSESSMENT_VIEW_SCHEMA, product_schema=ASSESSMENT_SCHEMA)
    view["freq"] = np.asarray(record["freq"])[frequency_indices]
    view["power"] = np.asarray(record["power"])[frequency_indices]
    view["observed"] = deepcopy(
        {
            key: value
            for key, value in record["observed"].items()
            if key not in {"null_fit", "alternative_fit"}
        }
    )
    for key in ("null_fit", "alternative_fit"):
        view["observed"][key] = _observed_view(
            record["observed"][key], frequency_indices
        )
    view["trials"] = {
        key: np.asarray(value)[trial_indices] for key, value in record["trials"].items()
    }
    view["trials"]["success"] = view["trials"]["success"].tolist()
    view["failures"] = [
        deepcopy(item) for item in record["failures"] if item["index"] in trial_indices
    ]
    # Full PCG64 states contain 128-bit integers. Keep these in the scientific
    # product/export, never round-trip them through JavaScript's Number type.
    view["rng"] = {
        key: deepcopy(record["rng"][key])
        for key in ("seed", "bit_generator", "algorithm")
    }
    view["display"] = {
        "projected": True,
        "display_only": True,
        "full_trials_included": False,
        "export_full_trials_available": True,
        "full_calibration_verified": True,
        "original_bins": len(record["freq"]),
        "original_trials": len(record["trials"]["index"]),
        "original_failed_trials": len(record["failures"]),
        "frequency_indices": frequency_indices,
        "trial_indices": trial_indices,
        "highest_outlier_index_domain": "original fitted frequency bins",
    }
    return validate_psd_assessment_view(_plain(view))


def validate_psd_assessment_view(view, canonical=None):
    if (
        not isinstance(view, dict)
        or view.get("schema") != ASSESSMENT_VIEW_SCHEMA
        or view.get("product_schema") != ASSESSMENT_SCHEMA
    ):
        _fail("display schema")
    _preflight(view)
    for key in ("name", "result_id", "backend_session_id", "created_at"):
        if not _text(view.get(key)):
            _fail("display identity")
    for key in ("null_fit", "alternative_fit", "null_posterior", "source_spectrum"):
        _identity(view.get(key), "display " + key)
    display = view.get("display")
    if (
        not isinstance(display, dict)
        or any(display.get(key) is not True for key in ("projected", "display_only"))
        or display.get("full_trials_included") is not False
    ):
        _fail("display projection declaration")
    for key in ("export_full_trials_available", "full_calibration_verified"):
        if key not in display:
            display[key] = False
        if not isinstance(display[key], bool):
            _fail("display verification declaration")
    if (
        not _integer(display.get("original_bins"), 3)
        or display["original_bins"] > MAX_ASSESSMENT_BINS
        or not _integer(display.get("original_trials"), 32)
        or display["original_trials"] > MAX_ASSESSMENT_TRIALS
        or not _integer(display.get("original_failed_trials"))
        or display["original_failed_trials"] > display["original_trials"]
    ):
        _fail("display original counts")
    frequency_indices = _array(
        display.get("frequency_indices"), "display frequency indices", kind="iu"
    )
    trial_indices = _array(
        display.get("trial_indices"), "display trial indices", kind="iu"
    )
    for indices, count, cap in (
        (frequency_indices, display["original_bins"], DISPLAY_FREQUENCIES),
        (trial_indices, display["original_trials"], DISPLAY_TRIALS),
    ):
        if (
            indices.ndim != 1
            or not 1 <= len(indices) <= cap
            or np.any(np.diff(indices) <= 0)
            or indices[0] != 0
            or indices[-1] >= count
            or not np.array_equal(indices, _indices(count, cap))
        ):
            _fail("display declared index mapping")
    frequency = _array(
        view.get("freq"),
        "display frequency",
        shape=frequency_indices.shape,
        positive=True,
    )
    _array(view.get("power"), "display power", shape=frequency.shape, positive=True)
    if (
        np.any(np.diff(frequency) <= 0)
        or not _integer(view.get("m"), 1)
        or view.get("norm") not in {"leahy", "frac", "abs", "none"}
    ):
        _fail("display input conventions")
    observed = view.get("observed")
    if (
        not isinstance(observed, dict)
        or any(
            not _number(observed.get(key)) or observed[key] < 0
            for key in ("lrt", "highest_outlier")
        )
        or not _integer(observed.get("highest_outlier_index"))
        or observed["highest_outlier_index"] >= display["original_bins"]
        or not _number(observed.get("highest_outlier_frequency"))
    ):
        _fail("display observed statistics")
    for key, model in (
        ("null_fit", "power_law_constant"),
        ("alternative_fit", "power_law_lorentzian_constant"),
    ):
        fit = observed.get(key)
        if (
            not isinstance(fit, dict)
            or fit.get("view_kind") != "psd_fit_summary"
            or fit.get("model") != model
            or fit.get("convergence", {}).get("success") is not True
            or not isinstance(fit.get("parameters"), list)
            or [row.get("name") for row in fit["parameters"]]
            != list(MODEL_PARAMETERS[model])
        ):
            _fail("display observed refit summary")
        _array(
            fit.get("model_power"),
            "display model curve",
            shape=frequency.shape,
            positive=True,
        )
        _array(
            fit.get("ratio"),
            "display model ratio",
            shape=frequency.shape,
            positive=True,
        )
        if not isinstance(fit.get("statistics"), dict) or any(
            not _number(fit["statistics"].get(field))
            for field in ("log_likelihood", "aic", "bic")
        ):
            _fail("display observed likelihood statistics")
    trials = view.get("trials")
    if not isinstance(trials, dict) or set(trials) != {
        "index",
        "posterior_draw_index",
        "success",
        *TRIAL_FLOATS,
        *TRIAL_PARAMETERS,
    }:
        _fail("display trial columns")
    if not np.array_equal(trials["index"], trial_indices):
        _fail("display trial mapping")
    count = len(trial_indices)
    success = _array(trials["success"], "display trial mask", shape=(count,), kind="b")
    draws = _array(
        trials["posterior_draw_index"],
        "display selected draws",
        shape=(count,),
        kind="iu",
    )
    if np.any(draws < 0):
        _fail("display selected draws")
    _failure_rows(view.get("failures"), trial_indices[~success])
    n, failed = display["original_trials"], display["original_failed_trials"]
    visible_successes = int(np.count_nonzero(success))
    omitted_successes = n - failed - visible_successes
    if not 0 <= omitted_successes <= n - count:
        _fail("display full failure count bounds")
    for key in TRIAL_FLOATS:
        array = _array(trials[key], "display " + key, shape=(count,))
        if np.any(array[~success] != 0):
            _fail("display failed placeholder")
    for key, (_, names) in TRIAL_PARAMETERS.items():
        parameters = _array(trials[key], "display " + key, shape=(count, len(names)))
        if key != "simulated_parameters" and np.any(parameters[~success] != 0):
            _fail("display failed parameter placeholder")
    peaks = np.asarray(trials["highest_outlier_frequency"])[success]
    if (
        np.any(np.asarray(trials["lrt"]) < 0)
        or np.any(np.asarray(trials["highest_outlier"])[success] <= 0)
        or np.any(peaks < frequency[0])
        or np.any(peaks > frequency[-1])
        or (
            len(frequency) == display["original_bins"]
            and not np.isin(peaks, frequency).all()
        )
    ):
        _fail("display trial statistic or outlier frequency")
    tail = view.get("tail")
    if not isinstance(tail, dict) or set(tail) != {"lrt", "highest_outlier"}:
        _fail("display tail summaries")
    for key, summary in tail.items():
        # A standalone view can omit successful trials. Its full exceedance
        # count must still be possible given every visible trial.
        visible = int(
            np.count_nonzero(np.asarray(trials[key])[success] >= observed[key])
        )
        if (
            not isinstance(summary, dict)
            or summary.get("observed") != observed[key]
            or summary.get("total_trials") != n
            or summary.get("failed_trials") != failed
            or summary.get("successful_trials") != n - failed
            or not _integer(summary.get("exceedances"))
            or not visible <= summary["exceedances"] <= visible + omitted_successes
        ):
            _fail("display tail counts")
        if observed[key] == 0 and summary["exceedances"] != n - failed:
            _fail("display nonnegative tail at zero")
        expected = _tail_counts(observed[key], n, n - failed, summary["exceedances"])
        if summary != expected:
            _fail("display tail interval or qualification")
    expected_status = "incomplete" if display["original_failed_trials"] else "complete"
    if (
        view.get("status") != expected_status
        or not isinstance(view.get("warnings"), list)
        or not isinstance(view.get("limitations"), list)
        or not view["limitations"]
    ):
        _fail("display qualification")
    encoding = observed["null_fit"].get("power_evaluation_encoding")
    settings = view.get("settings", {})
    effective = settings.get("effective", {}) if isinstance(settings, dict) else None
    if (
        not isinstance(effective, dict)
        or observed["alternative_fit"].get("power_evaluation_encoding") != encoding
        or effective.get("power_evaluation_encoding") != encoding
        or _parent_power_encoding(view.get("provenance")) != encoding
    ):
        _fail("display normalized power evaluation lineage")
    validate_power_evaluation_encoding(view["power"], encoding, view["warnings"], projection=True)
    if canonical is not None:
        expected = psd_assessment_projection(canonical)
        comparable = deepcopy(view)
        comparable["display"]["export_full_trials_available"] = True
        comparable["display"]["full_calibration_verified"] = True
        if comparable != expected:
            _fail("display disagrees with the full scientific product")
    return view


def assessment_table(record, *, schema_only=False):
    validate_psd_assessment(record)
    stop = 0 if schema_only else len(record["trials"]["index"])
    trials = record["trials"]
    table = Table()
    for key in ("index", "posterior_draw_index", "success", *TRIAL_FLOATS):
        table[key] = np.array(trials[key][:stop], copy=True)
        table[key].unit = (
            u.Hz if key == "highest_outlier_frequency" else u.dimensionless_unscaled
        )
    parameter_columns = {}
    for key, (prefix, names) in TRIAL_PARAMETERS.items():
        parameter_columns[key] = {}
        for column, name in enumerate(names):
            label = f"{prefix}_{name}"
            table[label] = np.array(trials[key][:stop, column], copy=True)
            table[label].unit = (
                u.Hz
                if name in {"lorentzian_frequency", "lorentzian_fwhm"}
                else u.dimensionless_unscaled
                if name == "continuum_index"
                else _unit(record["norm"])
            )
            parameter_columns[key][name] = label
    table.meta["psd_assessment"] = _export_metadata(deepcopy(_metadata(record)))
    table.meta["result_identity"] = _plain(assessment_identity(record))
    table.meta["parameter_columns"] = parameter_columns
    table.meta["trial_column_convention"] = (
        "Rows are original requested simulation indices; false success rows retain their generating parameters and draw index, and fitted/statistic zero placeholders are invalid, not measured values."
    )
    return table
