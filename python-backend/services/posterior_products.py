"""Versioned numerical PSD posteriors, bounded views and full sample exports."""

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
from scipy.special import gammaln
import stingray

from . import bounded_priors
from . import psd_components as builder
from . import psd_groups
from .fit_products import (
    MAX_FIT_BINS,
    MODEL_PARAMETERS,
    PARAMETER_CONVENTION,
    _integer,
    _mapping,
    _number,
    _text,
    fit_identity,
    validate_power_evaluation_encoding,
    validate_psd_fit,
)
from .spectrum_products import _export_metadata, _plain, _public_lineage, _unit

POSTERIOR_SCHEMA = "stingray-explorer.psd-posterior.v1"
POSTERIOR_VIEW_SCHEMA = "stingray-explorer.psd-posterior-view.v1"
POSTERIOR_OPERATION = "modeling_psd_posterior"
MAX_POSTERIOR_DRAWS = 200_000
MAX_POSTERIOR_CELLS = 4_000_000
MAX_POSTERIOR_METADATA_BYTES = 32 * 1024**2
DISPLAY_FREQUENCIES = 512
DISPLAY_SAMPLES = 1024
DISPLAY_TRACE_STEPS = 256
DISPLAY_TRACE_WALKERS = 16
QUANTILE_LEVELS = [0.025, 0.16, 0.5, 0.84, 0.975]
_DENSITIES = ("log_likelihood", "log_prior", "log_posterior")
_SUMMARY_QUANTILES = ("q025", "q16", "q50", "q84", "q975")
_VALIDATED = OrderedDict()
_VALIDATED_LOCK = threading.Lock()
DENSITY_CONVENTION = {
    "sampler_target": "Full normalized Gamma log likelihood in unit-prior CDF coordinates",
    "physical_prior": "Normalized independent physical-coordinate prior density",
    "physical_log_posterior": "Log likelihood plus log prior; unnormalized posterior density, with evidence not computed",
    "coordinate_jacobian": "The inverse-prior-CDF Jacobian cancels the normalized physical prior in the unit-cube target",
}


def claims_psd_posterior(value):
    """Recognize malformed and future claims before the generic-table fallback."""
    return isinstance(value, dict) and (
        str(value.get("schema", "")).startswith("stingray-explorer.psd-posterior")
        or value.get("kind") == "psd_posterior"
        or isinstance(value.get("provenance"), dict)
        and value["provenance"].get("operation") == POSTERIOR_OPERATION
    )


def _fail(field):
    raise ValueError(f"Invalid saved PSD posterior {field}")


def _preflight(value):
    """Cap every array before finite checks or serializer materialization."""
    active = set()
    pending = [(value, False, 0)]
    cells = 0
    while pending:
        item, leaving, depth = pending.pop()
        if leaving:
            active.remove(id(item))
            continue
        if depth > 128:
            _fail("declarative nesting")
        if isinstance(item, (dict, list, tuple)):
            if id(item) in active or len(item) > MAX_POSTERIOR_CELLS:
                _fail("cyclic or oversized metadata")
            active.add(id(item))
            pending.append((item, True, depth))
            values = item.values() if isinstance(item, dict) else item
            pending.extend((child, False, depth + 1) for child in values)
        elif isinstance(item, np.ndarray):
            if item.size > MAX_POSTERIOR_CELLS or item.dtype.kind not in "fiu":
                _fail("array budget or dtype")
            if np.ma.is_masked(item):
                _fail("masked array")
            cells += int(item.size)
        else:
            cells += 1
        if cells > MAX_POSTERIOR_CELLS + 2_000_000:
            _fail("aggregate scalar budget")


def _identity(value, field):
    _mapping(value, field)
    if any(
        not _text(value.get(key)) for key in ("name", "result_id", "backend_session_id")
    ):
        _fail(field)
    return value


def _array(value, field, *, ndim=None, shape=None, positive=False, integers=False):
    # Bound arbitrary JSON lists before allowing NumPy to allocate a dense copy.
    if isinstance(value, (list, tuple)):
        pending = [value]
        cells = 0
        while pending:
            item = pending.pop()
            if isinstance(item, (list, tuple)):
                if len(item) > MAX_POSTERIOR_CELLS:
                    _fail(field)
                pending.extend(item)
            else:
                cells += 1
                if cells > MAX_POSTERIOR_CELLS or not _number(item):
                    _fail(field)
    array = np.asarray(value)
    if (
        array.size > MAX_POSTERIOR_CELLS
        or array.dtype.kind not in ("iu" if integers else "fiu")
        or not np.isfinite(array).all()
        or ndim is not None
        and array.ndim != ndim
        or shape is not None
        and array.shape != shape
        or positive
        and np.any(array <= 0)
    ):
        _fail(field)
    return array


def _metadata(record):
    return {
        key: value for key, value in record.items() if key not in {"chain", *_DENSITIES}
    }


def _parent_power_encoding(provenance):
    parent = provenance.get("parent_provenance") if isinstance(provenance, dict) else None
    parameters = parent.get("parameters") if isinstance(parent, dict) else None
    return parameters.get("power_evaluation_encoding") if isinstance(parameters, dict) else None


def _metadata_budget(value):
    """Conservative pre-copy JSON/FITS expansion budget, then exact JSON bytes."""
    pending = [value]
    estimated = 0
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            estimated += 2 + sum(6 * len(str(key)) + 4 for key in item)
            pending.extend(item.values())
        elif isinstance(item, (tuple, list)):
            estimated += 2 + len(item)
            pending.extend(item)
        elif isinstance(item, np.ndarray):
            estimated += int(item.size) * 26 + 2 * sum(item.shape)
        elif isinstance(item, str):
            estimated += len(item.encode("utf-8")) * 6 + 2
        else:
            estimated += 26
        if estimated > MAX_POSTERIOR_METADATA_BYTES:
            raise ValueError("PSD posterior metadata exceeds the 32 MiB export limit")
    encoded = json.dumps(_plain(value), allow_nan=False, separators=(",", ":")).encode()
    if len(encoded) > MAX_POSTERIOR_METADATA_BYTES:
        raise ValueError("PSD posterior metadata exceeds the 32 MiB export limit")


def _digest(value):
    digest = hashlib.sha256()

    def visit(item):
        if isinstance(item, np.ndarray):
            digest.update(
                b"array" + item.dtype.str.encode() + repr(item.shape).encode()
            )
            digest.update(np.ascontiguousarray(item).tobytes())
        elif isinstance(item, dict):
            digest.update(b"dict{")
            for key in sorted(item):
                visit(key)
                visit(item[key])
            digest.update(b"}")
        elif isinstance(item, (tuple, list)):
            digest.update(b"list[")
            for child in item:
                visit(child)
            digest.update(b"]")
        else:
            digest.update(
                type(item).__name__.encode() + b":" + repr(item).encode() + b";"
            )

    visit(value)
    return digest.hexdigest()


def _parameter_rows(record):
    model = record.get("model")
    if model not in MODEL_PARAMETERS or record.get("norm") not in {
        "leahy",
        "frac",
        "abs",
        "none",
    }:
        _fail("model or normalization")
    convention = {**PARAMETER_CONVENTION, **builder.conventions(model)}
    if "grouping" in record:
        convention["frequency_evaluation"] = psd_groups.CONVENTION
    if record.get("reference_frequency") != 1.0 or record.get(
        "parameter_convention"
    ) != convention:
        _fail("model conventions")
    rows = record.get("parameters")
    if not isinstance(rows, list) or [
        row.get("name") if isinstance(row, dict) else None for row in rows
    ] != list(MODEL_PARAMETERS[model]):
        _fail("parameters")
    for row in rows:
        if not isinstance(row.get("fixed"), bool) or not _number(row.get("value")):
            _fail("parameter values")
        if any(
            not _number(row.get(key)) for key in ("initial_value", "lower", "upper")
        ) or not isinstance(row.get("at_bound"), bool):
            _fail("original fitted parameter metadata")
        if (
            row["lower"] > row["upper"]
            or not row["fixed"]
            and row["lower"] == row["upper"]
            or not row["lower"] <= row["value"] <= row["upper"]
            or not row["lower"] <= row["initial_value"] <= row["upper"]
        ):
            _fail("original fitted parameter bounds")
        if row.get("standard_error") is not None and (
            not _number(row["standard_error"])
            or row["standard_error"] < 0
            or row["fixed"]
        ):
            _fail("original fitted parameter error")
        if row["name"] != "continuum_index" and row["value"] < 0:
            _fail("physical parameter")
        if builder.positive(row["name"]) and row["value"] <= 0:
            _fail("positive parameter")
    if model in builder.MODELS:
        builder.check_domain({row["name"]: row["lower"] for row in rows})
    free = [row["name"] for row in rows if not row["fixed"]]
    if not free or record.get("parameter_order") != free:
        _fail("free parameter order")
    priors = record.get("priors")
    if not isinstance(priors, dict) or set(priors) != set(free):
        _fail("priors")
    for row in rows:
        if row["fixed"]:
            continue
        prior = priors[row["name"]]
        if not isinstance(prior, dict):
            _fail("prior definition")
        bounded_priors.validate_shape(prior)
        lower, upper = prior.get("lower"), prior.get("upper")
        if (
            not _number(lower)
            or not _number(upper)
            or not lower < upper
            or not lower <= row["value"] <= upper
        ):
            _fail("prior interval or starting value")
        with np.errstate(over="ignore"):
            span = upper - lower
        if not np.isfinite(span) or np.nextafter(lower, upper) >= np.nextafter(
            upper, lower
        ):
            _fail("representable prior interval")
        if prior["kind"] == "log_uniform" and lower <= 0:
            _fail("log-uniform prior support")
        if (
            row["name"] != "continuum_index"
            and lower < 0
            or builder.positive(row["name"])
            and lower <= 0
        ):
            _fail("physical prior support")
    return rows, free, priors


def _density_values(record, flat, free, priors):
    expected_prior = np.zeros(len(flat))
    for index, name in enumerate(free):
        prior = priors[name]
        values = flat[:, index]
        if np.any(values < prior["lower"]) or np.any(values > prior["upper"]):
            _fail("samples outside explicit prior")
        if prior["kind"] in bounded_priors.KINDS:
            expected_prior += bounded_priors.log_density(prior, values)
        elif prior["kind"] == "uniform":
            expected_prior -= np.log(prior["upper"] - prior["lower"])
        else:
            relative = (prior["upper"] - prior["lower"]) / prior["lower"]
            log_span = (
                np.log1p(relative)
                if np.isfinite(relative) and relative < 0.5
                else np.log(prior["upper"]) - np.log(prior["lower"])
            )
            expected_prior -= np.log(values) + np.log(log_span)
    actual = np.asarray(record["log_prior"]).reshape(-1)
    if not np.allclose(actual, expected_prior, rtol=1e-11, atol=1e-10):
        _fail("physical log-prior densities")
    if not np.allclose(
        record["log_posterior"],
        np.asarray(record["log_likelihood"]) + record["log_prior"],
        rtol=1e-11,
        atol=1e-9,
    ):
        _fail("log posterior sum")


def _model_block(record, samples, frequency):
    rows = record["parameters"]
    values = {row["name"]: np.full((len(samples), 1), row["value"]) for row in rows}
    for index, name in enumerate(record["parameter_order"]):
        values[name] = samples[:, index, None]
    freq = np.asarray(frequency)[None, :]
    if record["model"] in builder.MODELS:
        curves, _, _ = builder.evaluate(freq, record["model"], values)
        return sum(curves.values())
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        mean = np.broadcast_to(values["noise"], (len(samples), len(frequency))).copy()
        if record["model"] != "constant":
            continuum = values["continuum_amplitude"] * np.exp(
                -values["continuum_index"] * np.log(freq)
            )
            mean += np.where(values["continuum_amplitude"] == 0, 0, continuum)
        if record["model"] == "power_law_lorentzian_constant":
            mean += values["lorentzian_amplitude"] / (
                1
                + (
                    2
                    * (freq - values["lorentzian_frequency"])
                    / values["lorentzian_fwhm"]
                )
                ** 2
            )
    return mean


def _likelihood_values(record, flat, rows, free):
    """Check every saved density in bounded sample/frequency tiles, never refit."""
    power = np.asarray(record["power"], dtype=float)
    frequency = np.asarray(record["freq"], dtype=float)
    shape = psd_groups.effective_averages(record)
    inverse = 1 / shape
    if np.ndim(shape) == 0:
        normalizer = (
            (
                0.5 * np.log(shape)
                - 0.5 * np.log(2 * np.pi)
                - inverse / 12
                + inverse**3 / 360
                - inverse**5 / 1260
                + inverse**7 / 1680
                - inverse**9 / 1188
            )
            if shape >= 1e4
            else shape * np.log(shape) - gammaln(shape) - shape
        )
    else:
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
    actual = np.asarray(record["log_likelihood"]).reshape(-1)
    for start in range(0, len(flat), 128):
        likelihood = np.zeros(min(128, len(flat) - start))
        for offset in range(0, len(frequency), 512):
            observed = power[None, offset : offset + 512]
            tile_shape = shape if np.ndim(shape) == 0 else shape[offset : offset + 512]
            tile_normalizer = normalizer if np.ndim(shape) == 0 else normalizer[offset : offset + 512]
            with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
                mean = _model_block(
                    record, flat[start : start + 128], frequency[offset : offset + 512]
                )
                relative = (observed - mean) / mean
                deviation = np.log(observed) - np.log(mean) - observed / mean + 1
                near = np.abs(relative) < 1e-3
                delta = relative[near]
                polynomial = np.zeros(delta.shape)
                for degree in range(16, 1, -1):
                    polynomial = ((-1.0) ** (degree + 1) / degree) + delta * polynomial
                deviation[near] = delta**2 * polynomial
                likelihood += np.sum(
                    tile_normalizer - np.log(observed) + tile_shape * deviation, axis=1
                )
        if not np.isfinite(likelihood).all() or not np.allclose(
            actual[start : start + 128], likelihood, rtol=1e-10, atol=1e-7
        ):
            _fail("Gamma likelihood disagrees with saved samples")


def _summary_values(record, flat, free):
    summaries = record.get("summaries")
    if (
        not isinstance(summaries, list)
        or [row.get("name") if isinstance(row, dict) else None for row in summaries]
        != free
    ):
        _fail("parameter summaries")
    quantiles = np.quantile(flat, QUANTILE_LEVELS, axis=0)
    for index, row in enumerate(summaries):
        values = flat[:, index]
        scale = max(float(np.max(np.abs(values))), np.finfo(float).tiny)
        expected = {
            "mean": float(np.mean(values / scale) * scale),
            "sd": float(np.std(values / scale, ddof=1) * scale),
        }
        expected.update(
            {
                name: quantiles[position, index]
                for position, name in enumerate(_SUMMARY_QUANTILES)
            }
        )
        if any(
            not _number(row.get(name))
            or not np.isclose(row[name], value, rtol=1e-10, atol=1e-12 * scale)
            for name, value in expected.items()
        ):
            _fail("summary disagrees with saved samples")
        if row.get("mcse_mean") is not None and (
            not _number(row["mcse_mean"]) or row["mcse_mean"] < 0
        ):
            _fail("mean Monte Carlo error")


def _diagnostics(record, steps, walkers, free):
    diagnostics = record.get("diagnostics")
    if (
        not isinstance(diagnostics, dict)
        or diagnostics.get("status") not in {"adequate", "insufficient"}
        or diagnostics.get("reliable") is not (diagnostics.get("status") == "adequate")
    ):
        _fail("diagnostic reliability")
    if (
        diagnostics.get("method") != "integrated_autocorrelation_time"
        or diagnostics.get("rhat") is not None
    ):
        _fail("diagnostic method")
    for key in ("warnings", "limitations"):
        if not isinstance(diagnostics.get(key), list) or any(
            not isinstance(value, str) for value in diagnostics[key]
        ):
            _fail("diagnostic limitations")
    fractions = _array(
        diagnostics.get("acceptance_fraction"), "acceptance fractions", shape=(walkers,)
    )
    if np.any(fractions < 0) or np.any(fractions > 1):
        _fail("acceptance fractions")
    # The sampler resets after warmup and retains every subsequent proposal.
    accepted = fractions * steps
    if not np.allclose(
        accepted, np.rint(accepted), rtol=0, atol=8 * np.finfo(float).eps * steps
    ):
        _fail("acceptance fractions require whole retained proposals")
    if diagnostics["reliable"] and not 0.05 <= np.mean(fractions) <= 0.95:
        _fail("extreme acceptance declared reliable")
    rows = diagnostics.get("per_parameter")
    if (
        not isinstance(rows, list)
        or [row.get("name") if isinstance(row, dict) else None for row in rows] != free
    ):
        _fail("parameter diagnostics")
    for row, summary in zip(rows, record["summaries"]):
        if (
            not _number(row.get("boundary_fraction"))
            or not 0 <= row["boundary_fraction"] <= 1
        ):
            _fail("prior-boundary fraction")
        if (
            not _number(row.get("stuck_walker_fraction"))
            or not 0 <= row["stuck_walker_fraction"] <= 1
            or not isinstance(row.get("autocorrelation_stable"), bool)
        ):
            _fail("mixing diagnostics")
        if diagnostics["reliable"] and (
            row["stuck_walker_fraction"] != 0 or not row["autocorrelation_stable"]
        ):
            _fail("poor mixing declared reliable")
        tau = row.get("autocorrelation_time")
        if tau is None:
            if (
                diagnostics["reliable"]
                or any(
                    row.get(key) is not None
                    for key in ("effective_sample_size", "mcse_mean", "steps_per_tau")
                )
                or summary["mcse_mean"] is not None
            ):
                _fail("unavailable autocorrelation diagnostics")
            continue
        if not _number(tau) or tau <= 0:
            _fail("autocorrelation time")
        for key, expected in (
            ("effective_sample_size", steps * walkers / tau),
            ("steps_per_tau", steps / tau),
            ("mcse_mean", summary["sd"] / np.sqrt(steps * walkers / tau)),
        ):
            if not _number(row.get(key)) or not np.isclose(
                row[key], expected, rtol=1e-10, atol=1e-12
            ):
                _fail("diagnostic arithmetic")
        if summary["mcse_mean"] is None or not np.isclose(
            summary["mcse_mean"], row["mcse_mean"], rtol=1e-10, atol=1e-12
        ):
            _fail("summary Monte Carlo error")
        if diagnostics["reliable"] and (steps / tau < 50 or summary["sd"] <= 0):
            _fail("insufficient chain declared reliable")


def _iat_v1(values):
    """Frozen v1 windowed ensemble ACF, independent of sampler objects."""
    length, walkers = values.shape
    scaled = values / np.max(np.abs(values))
    transform_length = 2 * (1 << (length - 1).bit_length())
    average = np.zeros(length)
    for walker in range(walkers):
        centered = scaled[:, walker] - np.mean(scaled[:, walker])
        transform = np.fft.fft(centered, n=transform_length)
        covariance = np.fft.ifft(transform * np.conjugate(transform)).real[:length]
        if not np.isfinite(covariance[0]) or covariance[0] <= 0:
            return None
        average += covariance / covariance[0]
    average /= walkers
    integrated = 2 * np.cumsum(average) - 1
    outside = np.flatnonzero(np.arange(length) >= 5 * integrated)
    index = int(outside[0]) if len(outside) else length - 1
    result = float(integrated[index])
    return result if np.isfinite(result) and result > 0 else None


def _chain_diagnostics(record, chain):
    """Check observable walker counts even for provisional chains."""
    diagnostics = record["diagnostics"]
    steps = chain.shape[0]
    moved = chain[1:] != chain[:-1]
    # The first proposal has no stored predecessor. Rounding a transformed
    # draw can hide an accepted step, so observed changes are a lower bound.
    changed = np.any(moved, axis=2).sum(axis=0)
    accepted = np.rint(np.asarray(diagnostics["acceptance_fraction"]) * steps)
    if np.any(accepted < changed):
        _fail("acceptance fractions contradict changed retained samples")
    for index, row in enumerate(diagnostics["per_parameter"]):
        stuck = np.mean(~np.any(moved[:, :, index], axis=0))
        if row["stuck_walker_fraction"] != stuck:
            _fail("stuck walker fraction contradicts retained samples")
        if not diagnostics["reliable"]:
            continue
        values = chain[:, :, index]
        tau = _iat_v1(values)
        prefix = _iat_v1(values[: steps // 2]) if steps >= 8 else None
        if (
            tau is None
            or prefix is None
            or steps / tau < 50
            or abs(prefix - tau) / tau > 0.2
        ):
            _fail("stored chain does not support adequate autocorrelation")
        if not np.isclose(row["autocorrelation_time"], tau, rtol=1e-8, atol=1e-10):
            _fail("autocorrelation disagrees with the stored chain")


def _sampling(record, steps, walkers, dimensions, bins):
    sampling = record.get("sampling")
    if (
        not isinstance(sampling, dict)
        or sampling.get("algorithm") != "emcee.StretchMove"
        or sampling.get("coordinates") != "unit_prior_cdf"
        or sampling.get("thin_by") != 1
        or sampling.get("warmup_stored") is not False
        or not _text(sampling.get("sampler_version"))
    ):
        _fail("sampling convention")
    if not _integer(sampling.get("warmup_steps")):
        _fail("warmup steps")
    expected = {
        "sample_steps": steps,
        "walkers": walkers,
        "retained_draws": steps * walkers,
        "total_draws": (steps + sampling["warmup_steps"]) * walkers,
        "free_parameters": dimensions,
        "frequency_bins": bins,
        "stored_parameter_cells": steps * walkers * (dimensions + 3),
        "total_parameter_cells": (steps + sampling["warmup_steps"])
        * walkers
        * (dimensions + 3),
        "likelihood_bin_work": (steps + sampling["warmup_steps"]) * walkers * bins,
    }
    if any(
        not _integer(sampling.get(key)) or sampling[key] != value
        for key, value in expected.items()
    ):
        _fail("sampling counters")
    if (
        sampling["total_draws"] > 250_000
        or sampling["total_parameter_cells"] > MAX_POSTERIOR_CELLS
        or sampling["likelihood_bin_work"] > 1_000_000_000
        or walkers > 128
    ):
        _fail("sampling resource limits")
    rng = record.get("rng")
    if (
        not isinstance(rng, dict)
        or rng.get("sampler_algorithm") != "MT19937"
        or not _integer(rng.get("sampler_seed"))
        or rng["sampler_seed"] >= 2**32
    ):
        _fail("sampler RNG")
    for key in ("initial_state", "final_state"):
        state = rng.get(key)
        if (
            not isinstance(state, dict)
            or state.get("algorithm") != "MT19937"
            or not _integer(state.get("position"))
            or state["position"] > 624
            or state.get("has_gauss") not in (0, 1)
            or not _number(state.get("cached_gaussian"))
        ):
            _fail("sampler RNG state")
        keys = _array(state.get("keys"), "RNG keys", shape=(624,), integers=True)
        if np.any(keys < 0) or np.any(keys >= 2**32):
            _fail("sampler RNG keys")
    for key in ("initialization", "predictive"):
        state = rng.get(key)
        if (
            not isinstance(state, dict)
            or state.get("algorithm") != "PCG64"
            or not _integer(state.get("seed"))
            or state["seed"] >= 2**32
        ):
            _fail("independent RNG stream")


def _predictive(record, bins, draws):
    predictive = record.get("predictive")
    if not isinstance(predictive, dict) or predictive.get("levels") != QUANTILE_LEVELS:
        _fail("predictive quantile levels")
    for key in ("mean_model_quantiles", "observed_power_quantiles"):
        values = _array(
            predictive.get(key), key, shape=(len(QUANTILE_LEVELS), bins), positive=True
        )
        if np.any(np.diff(values, axis=0) < 0):
            _fail("predictive quantile ordering")
    count = predictive.get("draws")
    if not _integer(count, 1) or count > 1024:
        _fail("predictive draw count")
    indices = _array(
        predictive.get("draw_indices"),
        "predictive draw indices",
        shape=(count,),
        integers=True,
    )
    if (
        np.any(indices < 0)
        or np.any(indices >= draws)
        or predictive.get("seed") != record["rng"]["predictive"]["seed"]
    ):
        _fail("predictive draw provenance")


def _predictive_model_values(record, flat):
    """Recheck deterministic mean-model bands, without rerunning old RNG draws."""
    predictive = record["predictive"]
    chosen = flat[np.asarray(predictive["draw_indices"], dtype=np.int64)]
    block = max(1, 262_144 // len(chosen))
    for offset in range(0, len(record["freq"]), block):
        modeled = _model_block(
            record, chosen, np.asarray(record["freq"])[offset : offset + block]
        )
        expected = np.quantile(modeled, QUANTILE_LEVELS, axis=0)
        actual = np.asarray(predictive["mean_model_quantiles"])[
            :, offset : offset + block
        ]
        if not np.isfinite(expected).all() or not np.allclose(
            actual, expected, rtol=1e-10, atol=0
        ):
            _fail("mean-model predictive bands disagree with selected samples")


def validate_psd_posterior(record):
    """Validate a full immutable product; a display view is not a product."""
    if not isinstance(record, dict) or record.get("schema") != POSTERIOR_SCHEMA:
        _fail("schema")
    _preflight(record)
    _mapping(record, "posterior declarative metadata")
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
        raise ValueError("Invalid saved PSD posterior completion time") from error
    fit = _identity(record.get("parent_fit"), "parent fit")
    spectrum = _identity(record.get("source_spectrum"), "source spectrum")
    if len({record["result_id"], fit["result_id"], spectrum["result_id"]}) != 3:
        _fail("distinct scientific identities")
    rows, free, priors = _parameter_rows(record)
    if record.get("density_convention") != DENSITY_CONVENTION:
        _fail("physical density convention")
    frequency = _array(record.get("freq"), "frequency", ndim=1, positive=True)
    if not 3 <= len(frequency) <= MAX_FIT_BINS or np.any(np.diff(frequency) <= 0):
        _fail("frequency ordering")
    _array(record.get("power"), "power", shape=frequency.shape, positive=True)
    if not _integer(record.get("m"), 1):
        _fail("averaging factor")
    if "grouping" in record:
        grouping = _mapping(record["grouping"], "grouping")
        if (
            not isinstance(grouping.get("bin_counts"), list)
            or grouping != psd_groups.geometry(frequency, record["m"], grouping["bin_counts"],
                                               grouping.get("fourier_resolution"))
        ):
            _fail("grouping geometry")
    chain = _array(record.get("chain"), "physical chain", ndim=3)
    steps, walkers, dimensions = chain.shape
    if (
        steps < 2
        or walkers < max(4, 2 * len(free))
        or walkers % 2
        or dimensions != len(free)
        or steps * walkers > MAX_POSTERIOR_DRAWS
    ):
        _fail("chain dimensions")
    if chain.size + 3 * steps * walkers > MAX_POSTERIOR_CELLS:
        _fail("stored chain budget")
    for key in _DENSITIES:
        _array(record.get(key), key, shape=(steps, walkers))
    _sampling(record, steps, walkers, dimensions, len(frequency))
    _predictive(record, len(frequency), steps * walkers)
    if not isinstance(record.get("warnings"), list) or any(
        not isinstance(value, str) for value in record["warnings"]
    ):
        _fail("warnings")
    if ("grouping" in record) != (psd_groups.LIMITATION in record["warnings"]):
        _fail("grouping scientific limitation")
    settings = record.get("settings")
    if not isinstance(settings, dict) or any(
        not isinstance(settings.get(key), dict) for key in ("requested", "effective")
    ):
        _fail("settings")
    for section in ("requested", "effective"):
        if "priors" in settings[section] and settings[section]["priors"] != priors:
            _fail("settings disagree with the sampled priors")
    snapshot = record.get("input_snapshot")
    if (
        not isinstance(snapshot, dict)
        or snapshot.get("fit_identity", {}).get("result_id") != fit["result_id"]
        or snapshot.get("fit_identity", {}).get("backend_session_id")
        != fit["backend_session_id"]
    ):
        _fail("fit snapshot identity")
    fit_settings = _mapping(snapshot["fit_identity"].get("settings", {}), "fit snapshot settings")
    requested_fit = _mapping(fit_settings.get("requested", {}), "fit snapshot request")
    effective = settings["effective"]
    if ("grouping" in record) != ("grouped_parent_id" in requested_fit):
        _fail("grouping disagrees with the fit snapshot")
    if "grouping" in record:
        fitted = snapshot["fit_identity"]
        fit_provenance = _mapping(fitted.get("provenance"), "grouped fit provenance")
        source_lineage = _mapping(fit_provenance.get("parent_provenance"), "grouped source provenance")
        original = _identity(source_lineage.get("parent_result"), "original unrebinned spectrum")
        fit_effective = _mapping(fit_settings.get("effective"), "grouped fit effective settings")
        if (
            fitted.get("parent") != spectrum
            or source_lineage.get("operation") != "rebin_spectrum"
            or original["result_id"] != requested_fit["grouped_parent_id"]
            or original["result_id"] == spectrum["result_id"]
            or fit_effective.get("fourier_resolution") != grouping["fourier_resolution"]
            or effective.get("averaging") != "temporal m times fourier_bins"
            or effective.get("fourier_resolution") != grouping["fourier_resolution"]
            or effective.get("group_range") != [min(grouping["bin_counts"]), max(grouping["bin_counts"])]
        ):
            _fail("grouped effective settings")
    provenance = record.get("provenance")
    if (
        not isinstance(provenance, dict)
        or provenance.get("operation") != POSTERIOR_OPERATION
        or provenance.get("parent_fit") != fit
        or provenance.get("source_spectrum") != spectrum
        or not isinstance(provenance.get("versions"), dict)
    ):
        _fail("provenance")
    encoding = effective.get("power_evaluation_encoding")
    validate_power_evaluation_encoding(record["power"], encoding, record["warnings"])
    fit_effective = fit_settings.get("effective")
    fit_encoding = fit_effective.get("power_evaluation_encoding") if isinstance(fit_effective, dict) else None
    if (
        fit_encoding != encoding
        or _parent_power_encoding(provenance) != encoding
        or (encoding is not None and encoding.get("normalization") != record["norm"])
    ):
        _fail("normalized power evaluation lineage")
    _metadata_budget(_metadata(record))
    key = _digest(record)
    with _VALIDATED_LOCK:
        cached = key in _VALIDATED
        if cached:
            _VALIDATED.move_to_end(key)
    if not cached:
        flat = chain.reshape(-1, dimensions)
        _density_values(record, flat, free, priors)
        _summary_values(record, flat, free)
        _diagnostics(record, steps, walkers, free)
        _chain_diagnostics(record, chain)
        _likelihood_values(record, flat, rows, free)
        _predictive_model_values(record, flat)
        with _VALIDATED_LOCK:
            _VALIDATED[key] = True
            while len(_VALIDATED) > 16:
                _VALIDATED.popitem(last=False)
    return record


def build_psd_posterior_record(
    *, name, backend_session_id, parent_fit, request_dict, math_result
):
    validate_psd_fit(parent_fit)
    _preflight(math_result)
    if math_result.get("grouping") != parent_fit.get("grouping"):
        _fail("sampled Fourier grouping disagrees with the parent fit")
    record = deepcopy(math_result)
    for key in ("chain", *_DENSITIES):
        record[key] = np.array(record[key], copy=True)
    for key in ("freq", "power"):
        record[key] = np.array(parent_fit[key], copy=True)
    record["predictive"] = deepcopy(math_result["predictive"])
    for key in ("mean_model_quantiles", "observed_power_quantiles", "draw_indices"):
        record["predictive"][key] = np.array(record["predictive"][key], copy=True)
    parent = {
        key: parent_fit[key] for key in ("name", "result_id", "backend_session_id")
    }
    spectrum = deepcopy(parent_fit["parent"])
    record.update(
        schema=POSTERIOR_SCHEMA,
        name=name,
        result_id=str(uuid4()),
        backend_session_id=backend_session_id,
        created_at=datetime.now(timezone.utc).isoformat(),
        parent_fit=parent,
        source_spectrum=spectrum,
        model=parent_fit["model"],
        norm=parent_fit["norm"],
        m=parent_fit["m"],
        reference_frequency=parent_fit["reference_frequency"],
        parameter_convention=deepcopy(parent_fit["parameter_convention"]),
        parameters=deepcopy(parent_fit["parameters"]),
    )
    record["warnings"] = list(
        dict.fromkeys([*parent_fit.get("warnings", []), *record.get("warnings", [])])
    )
    record["settings"] = {
        "requested": _public_lineage(deepcopy(request_dict)),
        "effective": {
            "model": record["model"],
            "norm": record["norm"],
            "m": record["m"],
            "n_bins": len(record["freq"]),
            "min_freq": float(record["freq"][0]),
            "max_freq": float(record["freq"][-1]),
            "priors": deepcopy(record["priors"]),
            "sampling": deepcopy(record["sampling"]),
        },
    }
    if "grouping" in record:
        grouping = record["grouping"]
        record["settings"]["effective"].update(
            averaging="temporal m times fourier_bins",
            fourier_resolution=grouping["fourier_resolution"],
            group_range=[min(grouping["bin_counts"]), max(grouping["bin_counts"])],
        )
    if "power_evaluation_encoding" in parent_fit:
        record["settings"]["effective"]["power_evaluation_encoding"] = deepcopy(
            parent_fit["power_evaluation_encoding"]
        )
    record["input_snapshot"] = {
        "fit_identity": fit_identity(parent_fit),
        "source_identity": deepcopy(spectrum),
    }
    record["provenance"] = {
        "operation": POSTERIOR_OPERATION,
        "parent_fit": deepcopy(parent),
        "source_spectrum": deepcopy(spectrum),
        "parent_provenance": _public_lineage(deepcopy(parent_fit["provenance"])),
        "versions": {
            "python": platform.python_version(),
            "stingray": stingray.__version__,
            "numpy": np.__version__,
            "scipy": scipy.__version__,
            "astropy": astropy.__version__,
            "emcee": record["sampling"]["sampler_version"],
        },
    }
    return validate_psd_posterior(record)


def posterior_identity(record):
    validate_psd_posterior(record)
    return deepcopy(
        {
            key: record[key]
            for key in (
                "schema",
                "result_id",
                "backend_session_id",
                "created_at",
                "parent_fit",
                "source_spectrum",
                "settings",
                "warnings",
                "provenance",
            )
        }
    )


def validate_posterior_fit_input(record, parent_fit):
    """Bind available parent objects to the captured numeric sampling input."""
    validate_psd_fit(parent_fit)
    expected_identity = {
        key: parent_fit[key] for key in ("name", "result_id", "backend_session_id")
    }
    if (
        record["parent_fit"] != expected_identity
        or record["source_spectrum"] != parent_fit["parent"]
    ):
        _fail("available parent identities")
    for key in (
        "model",
        "norm",
        "m",
        "reference_frequency",
        "parameter_convention",
        "parameters",
    ):
        if record[key] != parent_fit[key]:
            _fail("available parent fitted settings")
    for key in ("freq", "power"):
        actual, expected = np.asarray(record[key]), np.asarray(parent_fit[key])
        if actual.dtype != expected.dtype or not np.array_equal(actual, expected):
            _fail("available parent numerical inputs")
    if record["input_snapshot"]["fit_identity"] != fit_identity(parent_fit):
        _fail("available parent snapshot")
    if record.get("grouping") != parent_fit.get("grouping"):
        _fail("available parent grouping geometry")
    if record["settings"]["effective"].get("power_evaluation_encoding") != parent_fit.get("power_evaluation_encoding"):
        _fail("available parent normalized power evaluation")
    return record


def _indices(count, cap):
    return (
        np.arange(count, dtype=np.int64)
        if count <= cap
        else np.linspace(0, count - 1, cap, dtype=np.int64)
    )


def psd_posterior_projection(record):
    """A bounded declared preview; full samples remain in the backend product."""
    validate_psd_posterior(record)
    chain = np.asarray(record["chain"])
    steps, walkers, dimensions = chain.shape
    frequency_indices = _indices(len(record["freq"]), DISPLAY_FREQUENCIES)
    sample_indices = _indices(steps * walkers, DISPLAY_SAMPLES)
    trace_steps = _indices(steps, DISPLAY_TRACE_STEPS)
    trace_walkers = _indices(walkers, DISPLAY_TRACE_WALKERS)
    omitted = {"chain", *_DENSITIES, "input_snapshot", "freq", "power", "predictive", "grouping"}
    view = deepcopy({key: value for key, value in record.items() if key not in omitted})
    view.update(schema=POSTERIOR_VIEW_SCHEMA, product_schema=POSTERIOR_SCHEMA)
    view["freq"] = np.asarray(record["freq"])[frequency_indices]
    view["power"] = np.asarray(record["power"])[frequency_indices]
    if "grouping" in record:
        grouping = record["grouping"]
        view["grouping"] = {
            **grouping,
            "bin_counts": [grouping["bin_counts"][i] for i in frequency_indices],
        }
    view["predictive"] = {
        key: deepcopy(value)
        for key, value in record["predictive"].items()
        if key
        not in {"mean_model_quantiles", "observed_power_quantiles", "draw_indices"}
    }
    for key in ("mean_model_quantiles", "observed_power_quantiles"):
        view["predictive"][key] = np.asarray(record["predictive"][key])[
            :, frequency_indices
        ]
    flat = chain.reshape(-1, dimensions)
    view["posterior_samples"] = flat[sample_indices]
    view["traces"] = {
        "steps": trace_steps,
        "walker_indices": trace_walkers,
        "values": chain[trace_steps][:, trace_walkers],
    }
    with np.errstate(invalid="ignore", divide="ignore"):
        correlation = np.atleast_2d(np.corrcoef(flat, rowvar=False))
    view["correlation"] = (
        correlation
        if correlation.shape == (dimensions, dimensions)
        and np.isfinite(correlation).all()
        else None
    )
    view["display"] = {
        "projected": True,
        "display_only": True,
        "full_chain_included": False,
        "export_full_chain_available": True,
        "full_chain_diagnostics_verified": True,
        "original_bins": len(record["freq"]),
        "original_steps": steps,
        "original_walkers": walkers,
        "original_draws": steps * walkers,
        "frequency_indices": frequency_indices,
        "sample_indices": sample_indices,
        "trace_step_indices": trace_steps,
        "trace_walker_indices": trace_walkers,
    }
    return validate_psd_posterior_view(_plain(view))


def _validate_display_groups(view, frequency, indices):
    grouped = "grouping" in view
    settings = _mapping(view.get("settings"), "display settings")
    effective = _mapping(settings.get("effective"), "display effective settings")
    if grouped != (effective.get("averaging") == "temporal m times fourier_bins"):
        _fail("display grouping settings")
    if not grouped:
        return
    grouping = _mapping(view["grouping"], "display grouping")
    resolution = grouping.get("fourier_resolution")
    if (
        not _number(resolution) or resolution <= 0
        or not _integer(grouping.get("first_fourier_bin"), 1)
        or effective.get("fourier_resolution") != resolution
    ):
        _fail("display Fourier resolution")
    psd_groups.require_unmasked(grouping.get("bin_counts"))
    counts = _array(grouping.get("bin_counts"), "display group counts", shape=frequency.shape,
                    positive=True, integers=True)
    if np.any(counts > (2**53 - 1) // int(view["m"])):
        _fail("display group averaging")
    centers = frequency / resolution
    starts = centers - (counts.astype(float) - 1) / 2
    first = np.rint(starts)
    gap = first[1:] - first[:-1] - counts[:-1]
    skipped = np.diff(indices) - 1
    if (
        not np.isfinite(centers).all()
        or first[0] != grouping["first_fourier_bin"]
        or not np.allclose(starts, first, atol=1e-6, rtol=0)
        or np.any(centers > 2**52)
        or np.any(gap < skipped)
        or np.any((skipped == 0) & (gap != 0))
    ):
        _fail("display group membership")
    group_range = effective.get("group_range")
    if (
        not isinstance(group_range, list) or len(group_range) != 2
        or not all(_integer(v, 1) for v in group_range)
        or min(counts) < group_range[0] or max(counts) > group_range[1]
        or len(indices) == view["display"]["original_bins"]
        and group_range != [int(min(counts)), int(max(counts))]
    ):
        _fail("display group range")


def validate_psd_posterior_view(view, canonical=None):
    """Validate bounded renderer records; optionally bind every preview to source."""
    if (
        not isinstance(view, dict)
        or view.get("schema") != POSTERIOR_VIEW_SCHEMA
        or view.get("product_schema") != POSTERIOR_SCHEMA
    ):
        _fail("display schema")
    _preflight(view)
    _mapping(view, "posterior view")
    for key in ("name", "result_id", "backend_session_id", "created_at"):
        if not _text(view.get(key)):
            _fail("display identity")
    try:
        if (
            datetime.fromisoformat(view["created_at"].replace("Z", "+00:00")).tzinfo
            is None
        ):
            _fail("display timestamp offset")
    except ValueError as error:
        raise ValueError(
            "Invalid saved PSD posterior display completion time"
        ) from error
    _identity(view.get("parent_fit"), "display parent fit")
    _identity(view.get("source_spectrum"), "display source spectrum")
    _, free, priors = _parameter_rows(view)
    if view.get("density_convention") != DENSITY_CONVENTION or not _integer(
        view.get("m"), 1
    ):
        _fail("display density convention")
    display = view.get("display")
    if (
        not isinstance(display, dict)
        or display.get("projected") is not True
        or display.get("display_only") is not True
        or display.get("full_chain_included") is not False
        or not isinstance(display.get("export_full_chain_available"), bool)
        or not isinstance(display.get("full_chain_diagnostics_verified"), bool)
    ):
        _fail("display limits")
    for key in (
        "original_bins",
        "original_steps",
        "original_walkers",
        "original_draws",
    ):
        if not _integer(display.get(key), 1):
            _fail("display original dimensions")
    if (
        display["original_draws"]
        != display["original_steps"] * display["original_walkers"]
        or display["original_draws"] > MAX_POSTERIOR_DRAWS
        or display["original_bins"] > MAX_FIT_BINS
    ):
        _fail("display original dimensions")
    mappings = (
        ("frequency_indices", display["original_bins"], DISPLAY_FREQUENCIES),
        ("sample_indices", display["original_draws"], DISPLAY_SAMPLES),
        ("trace_step_indices", display["original_steps"], DISPLAY_TRACE_STEPS),
        ("trace_walker_indices", display["original_walkers"], DISPLAY_TRACE_WALKERS),
    )
    indices = {}
    for key, count, cap in mappings:
        values = _array(display.get(key), key, ndim=1, integers=True)
        if not np.array_equal(values, _indices(count, cap)):
            _fail("display index mapping")
        indices[key] = values
    frequency = _array(
        view.get("freq"),
        "display frequencies",
        shape=(len(indices["frequency_indices"]),),
        positive=True,
    )
    if np.any(np.diff(frequency) <= 0):
        _fail("display frequency ordering")
    _validate_display_groups(view, frequency, indices["frequency_indices"])
    _array(view.get("power"), "display powers", shape=frequency.shape, positive=True)
    samples = _array(
        view.get("posterior_samples"),
        "display samples",
        shape=(len(indices["sample_indices"]), len(free)),
    )
    for index, name in enumerate(free):
        if np.any(samples[:, index] < priors[name]["lower"]) or np.any(
            samples[:, index] > priors[name]["upper"]
        ):
            _fail("display sample prior support")
    traces = view.get("traces")
    if (
        not isinstance(traces, dict)
        or not np.array_equal(traces.get("steps"), indices["trace_step_indices"])
        or not np.array_equal(
            traces.get("walker_indices"), indices["trace_walker_indices"]
        )
    ):
        _fail("display traces")
    trace_values = _array(
        traces.get("values"),
        "display trace values",
        shape=(
            len(indices["trace_step_indices"]),
            len(indices["trace_walker_indices"]),
            len(free),
        ),
    )
    for index, name in enumerate(free):
        if np.any(trace_values[:, :, index] < priors[name]["lower"]) or np.any(
            trace_values[:, :, index] > priors[name]["upper"]
        ):
            _fail("display trace prior support")
    predictive = view.get("predictive")
    if not isinstance(predictive, dict) or predictive.get("levels") != QUANTILE_LEVELS:
        _fail("display predictive levels")
    for key in ("mean_model_quantiles", "observed_power_quantiles"):
        bands = _array(
            predictive.get(key), key, shape=(5, len(frequency)), positive=True
        )
        if np.any(np.diff(bands, axis=0) < 0):
            _fail("display predictive ordering")
    diagnostics = view.get("diagnostics")
    if (
        not isinstance(diagnostics, dict)
        or diagnostics.get("status") not in {"adequate", "insufficient"}
        or diagnostics.get("reliable") is not (diagnostics.get("status") == "adequate")
        or diagnostics.get("rhat") is not None
    ):
        _fail("display diagnostic reliability")
    summaries = view.get("summaries")
    if (
        not isinstance(summaries, list)
        or [row.get("name") if isinstance(row, dict) else None for row in summaries]
        != free
    ):
        _fail("display summaries")
    for row in summaries:
        if (
            any(
                not _number(row.get(key)) for key in ("mean", "sd", *_SUMMARY_QUANTILES)
            )
            or row["sd"] < 0
        ):
            _fail("display summary numbers")
        values = [row[key] for key in _SUMMARY_QUANTILES]
        prior = priors[row["name"]]
        if (
            any(left > right for left, right in zip(values, values[1:]))
            or not prior["lower"] <= values[0] <= values[-1] <= prior["upper"]
            or not prior["lower"] <= row["mean"] <= prior["upper"]
        ):
            _fail("display summary support or ordering")
    _sampling(
        view,
        display["original_steps"],
        display["original_walkers"],
        len(free),
        display["original_bins"],
    )
    _diagnostics(view, display["original_steps"], display["original_walkers"], free)
    correlation = view.get("correlation")
    if correlation is not None:
        array = _array(correlation, "display correlation", shape=(len(free), len(free)))
        if (
            not np.allclose(array, array.T, rtol=1e-12, atol=1e-12)
            or not np.allclose(np.diag(array), 1, rtol=1e-12, atol=1e-12)
            or np.any(np.abs(array) > 1 + 1e-12)
            or np.linalg.eigvalsh(array)[0] < -1e-10
        ):
            _fail("display correlation matrix")
    if not isinstance(view.get("warnings"), list) or any(
        not isinstance(value, str) for value in view["warnings"]
    ):
        _fail("display warnings")
    if ("grouping" in view) != (psd_groups.LIMITATION in view["warnings"]):
        _fail("display grouping scientific limitation")
    settings = view.get("settings")
    if not isinstance(settings, dict) or any(
        not isinstance(settings.get(key), dict) for key in ("requested", "effective")
    ):
        _fail("display settings")
    provenance = view.get("provenance")
    if (
        not isinstance(provenance, dict)
        or provenance.get("operation") != POSTERIOR_OPERATION
        or provenance.get("parent_fit") != view["parent_fit"]
        or provenance.get("source_spectrum") != view["source_spectrum"]
        or not isinstance(provenance.get("versions"), dict)
    ):
        _fail("display provenance")
    encoding = settings["effective"].get("power_evaluation_encoding")
    validate_power_evaluation_encoding(
        view["power"], encoding, view["warnings"], projection=True
    )
    if (
        _parent_power_encoding(provenance) != encoding
        or (encoding is not None and encoding.get("normalization") != view["norm"])
    ):
        _fail("display normalized power evaluation lineage")
    if any(key in view for key in ("chain", *_DENSITIES)):
        _fail("unbounded full chain in display")
    _metadata_budget(view)
    if canonical is not None:
        expected = psd_posterior_projection(canonical)
        comparable = deepcopy(view)
        comparable["display"]["export_full_chain_available"] = True
        comparable["display"]["full_chain_diagnostics_verified"] = True
        if comparable != expected:
            _fail("display disagrees with the stored scientific product")
    return view


def posterior_table(record, *, schema_only=False):
    validate_psd_posterior(record)
    chain = np.asarray(record["chain"])
    steps, walkers, dimensions = chain.shape
    stop = 0 if schema_only else steps * walkers
    table = Table()
    table["step"] = np.repeat(np.arange(steps, dtype=np.int64), walkers)[:stop]
    table["walker"] = np.tile(np.arange(walkers, dtype=np.int64), steps)[:stop]
    flat = chain.reshape(-1, dimensions)
    for index, name in enumerate(record["parameter_order"]):
        column = f"param_{name}"
        table[column] = np.array(flat[:stop, index], copy=True)
        table[column].unit = (
            u.Hz
            if name.endswith(("_frequency", "_fwhm"))
            else u.dimensionless_unscaled
            if name in {"continuum_index", "steepening"}
            else _unit(record["norm"])
        )
    for key in _DENSITIES:
        table[key] = np.array(np.asarray(record[key]).reshape(-1)[:stop], copy=True)
    for key in ("step", "walker", *_DENSITIES):
        table[key].unit = u.dimensionless_unscaled
    table.meta["psd_posterior"] = _export_metadata(deepcopy(_metadata(record)))
    table.meta["result_identity"] = _plain(posterior_identity(record))
    table.meta["parameter_columns"] = {
        name: f"param_{name}" for name in record["parameter_order"]
    }
    return table
