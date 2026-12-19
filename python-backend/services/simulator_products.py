"""Saved time-domain observations and complete empirical recovery experiments.

These records contain actual numerical realizations, never executable recipes
or runtime sampler objects. Reading validates recorded arrays and equations;
it does not generate random data or refit a model.
"""

from collections import OrderedDict
from copy import deepcopy
from datetime import datetime, timezone
import json
import platform
import threading
from uuid import uuid4

import astropy
from astropy import units as u
from astropy.table import Table
import numpy as np
import scipy
import stingray

from .assessment_products import _digest, _equal
from .fit_products import _integer, _number, _text
from .spectrum_products import _plain

OBSERVATION_SCHEMA = "stingray-explorer.simulated-observation.v1"
OBSERVATION_VIEW_SCHEMA = "stingray-explorer.simulated-observation-view.v1"
RECOVERY_SCHEMA = "stingray-explorer.qpo-recovery.v1"
RECOVERY_VIEW_SCHEMA = "stingray-explorer.qpo-recovery-view.v1"
OBSERVATION_OPERATION = "simulate_observation"
RECOVERY_OPERATION = "qpo_injection_recovery"
MAX_SIMULATOR_BINS = 262_144
MAX_EVENTS = 100_000
MAX_RECOVERY_TRIALS = 4096
MAX_TRAJECTORY_CELLS = 4_000_000
MAX_PRODUCT_BYTES = 128 * 1024**2
MAX_METADATA_BYTES = 32 * 1024**2
DISPLAY_TIME_BINS = 1024
DISPLAY_FREQUENCIES = 512
DISPLAY_TRIALS = 512
STREAM_ORDER = ["red", "qpo", "poisson", "events"]
ROLE_NAMES = {0: "calibration_null", 1: "heldout_null", 2: "injected"}
_VALIDATED = OrderedDict()
_VALIDATED_LOCK = threading.Lock()


def claims_simulated_observation(value):
    return isinstance(value, dict) and (
        str(value.get("schema", "")).startswith(
            "stingray-explorer.simulated-observation"
        )
        or value.get("kind") == "simulated_observation"
        or isinstance(value.get("provenance"), dict)
        and value["provenance"].get("operation") == OBSERVATION_OPERATION
    )


def claims_qpo_recovery(value):
    return isinstance(value, dict) and (
        str(value.get("schema", "")).startswith("stingray-explorer.qpo-recovery")
        or value.get("kind") == "qpo_recovery"
        or isinstance(value.get("provenance"), dict)
        and value["provenance"].get("operation") == RECOVERY_OPERATION
    )


def claims_simulator_product(value):
    return claims_simulated_observation(value) or claims_qpo_recovery(value)


def validate_simulator_product(value):
    if claims_simulated_observation(value):
        return validate_simulated_observation(value)
    if claims_qpo_recovery(value):
        return validate_qpo_recovery(value)
    _fail("registered full product schema")


def _fail(field):
    raise ValueError(f"Invalid saved simulator product {field}")


def _preflight(value):
    """Bound the complete declarative record before array/list materialization."""
    active = set()
    pending = [(value, False, 0)]
    array_bytes = 0
    scalar_bytes = 0
    while pending:
        item, leaving, depth = pending.pop()
        if leaving:
            active.remove(id(item))
            continue
        if depth > 100:
            _fail("declarative nesting")
        if np.ma.isMaskedArray(item):
            _fail("hidden masks are not a saved stage-validity flag")
        if isinstance(item, (dict, list, tuple)):
            if id(item) in active or len(item) > MAX_PRODUCT_BYTES // 8:
                _fail("cyclic or oversized metadata")
            if isinstance(item, dict) and any(not isinstance(k, str) for k in item):
                _fail("metadata keys")
            active.add(id(item))
            pending.append((item, True, depth))
            children = item.values() if isinstance(item, dict) else item
            pending.extend((child, False, depth + 1) for child in children)
            scalar_bytes += 16 * len(item)
        elif isinstance(item, np.ndarray):
            if (
                item.dtype.kind not in "bifu"
                or item.nbytes > MAX_PRODUCT_BYTES
                or not np.isfinite(item).all()
            ):
                _fail("numeric array type, finite values or allocation")
            array_bytes += int(item.nbytes)
        elif item is None or isinstance(item, (bool, np.bool_, int, np.integer)):
            scalar_bytes += 16
        elif isinstance(item, str):
            scalar_bytes += len(item.encode("utf-8"))
        elif isinstance(item, (float, np.floating)) and np.isfinite(item):
            scalar_bytes += 16
        else:
            _fail("finite declarative metadata")
        if array_bytes + scalar_bytes > MAX_PRODUCT_BYTES:
            _fail("128 MiB full-product budget")
    return array_bytes + scalar_bytes


def _metadata_budget(value, reserve=0):
    pending = [value]
    estimated = reserve
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            estimated += 2 + sum(6 * len(k) + 4 for k in item)
            pending.extend(item.values())
        elif isinstance(item, (list, tuple)):
            estimated += 2 + len(item)
            pending.extend(item)
        elif isinstance(item, np.ndarray):
            estimated += 26 * int(item.size) + 2 * sum(item.shape)
        elif isinstance(item, str):
            estimated += 6 * len(item.encode("utf-8")) + 2
        else:
            estimated += 40
        if estimated > MAX_METADATA_BYTES:
            _fail("32 MiB metadata budget")
    if (
        reserve
        + len(
            json.dumps(
                _json_plain(value), allow_nan=False, separators=(",", ":")
            ).encode()
        )
        > MAX_METADATA_BYTES
    ):
        _fail("32 MiB metadata budget")


def _json_plain(value):
    # Spectrum's plain codec intentionally rejects np.bool_; these products
    # declare Boolean observation/stage masks and therefore handle them here.
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, np.ndarray) and value.ndim == 0:
        return _json_plain(value.item())
    if isinstance(value, dict):
        return {key: _json_plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, np.ndarray)):
        return [_json_plain(item) for item in value]
    return _plain(value)


def _array(value, field, *, shape=None, kind="fiu", positive=False):
    if np.ma.isMaskedArray(value):
        _fail("hidden mask in " + field)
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
        or any(not _text(value.get(key)) for key in value)
    ):
        _fail(field)
    return value


def _parent(record):
    return {key: record[key] for key in ("name", "result_id", "backend_session_id")}


def _versions():
    return {
        "python": platform.python_version(),
        "stingray": stingray.__version__,
        "numpy": np.__version__,
        "scipy": scipy.__version__,
        "astropy": astropy.__version__,
    }


def _header(record, schema, operation):
    if not isinstance(record, dict) or record.get("schema") != schema:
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
        raise ValueError("Invalid saved simulator completion time") from error
    for key in ("warnings", "limitations"):
        if not isinstance(record.get(key), list) or any(
            not isinstance(item, str) for item in record[key]
        ):
            _fail(key)
    if not record["limitations"]:
        _fail("scientific limitations")
    provenance = record.get("provenance")
    if (
        not isinstance(provenance, dict)
        or provenance.get("operation") != operation
        or not isinstance(provenance.get("versions"), dict)
        or any(not _text(provenance["versions"].get(key)) for key in _versions())
    ):
        _fail("scientific provenance")
    settings = record.get("settings")
    if (
        not isinstance(settings, dict)
        or any(
            not isinstance(settings.get(key), dict)
            for key in ("requested", "effective")
        )
        or settings["requested"].get("output_name") != record["name"]
    ):
        _fail("requested and effective settings")


def _indices(count, cap):
    return (
        np.arange(count, dtype=np.int64)
        if count <= cap
        else np.linspace(0, count - 1, cap, dtype=np.int64)
    )


def _canonical_recipe(record, *, recovery=False):
    from .simulator_math import validate_simulation_recipe

    recipe = record.get("recipe")
    if (
        not isinstance(recipe, dict)
        or set(recipe) != {"requested", "effective"}
        or not isinstance(recipe["requested"], dict)
    ):
        _fail("simulation recipe")
    requested = {**recipe["requested"]}
    if recovery:
        requested["generate_events"] = False
    expected = validate_simulation_recipe(requested)
    if not _equal(recipe["effective"], expected):
        _fail("effective simulation recipe")
    return recipe["requested"], expected


def validate_simulator_generation_storage_budget(recipe, generate_events):
    from .simulator_math import validate_simulation_recipe

    if (
        not isinstance(generate_events, bool)
        or recipe.get("generate_events") != generate_events
    ):
        _fail("event materialization request")
    effective = validate_simulation_recipe(recipe)
    n = int(effective["bins"])
    segment_bins = int(effective["segment_bins"])
    estimate = (
        33 * n + (8 * MAX_EVENTS if generate_events else 0) + 16 * (segment_bins // 2)
    )
    if estimate > MAX_PRODUCT_BYTES:
        _fail("128 MiB generation allocation budget")
    _metadata_budget(
        {"recipe": effective},
        reserve=(26 * MAX_EVENTS if generate_events else 0)
        + 52 * (segment_bins // 2)
        + 65_536,
    )
    return estimate


def validate_recovery_storage_budget(parent_observation, effective_protocol):
    if (
        not isinstance(parent_observation, dict)
        or parent_observation.get("schema") != OBSERVATION_SCHEMA
    ):
        _fail("recovery source observation")
    protocol = effective_protocol
    rows, bins, frequencies = (
        protocol.get(key) for key in ("total_trials", "time_bins", "n_bins")
    )
    if (
        not _integer(rows, 1)
        or rows > MAX_RECOVERY_TRIALS
        or not _integer(bins, 1)
        or bins > MAX_SIMULATOR_BINS
        or not _integer(frequencies, 1)
    ):
        _fail("recovery allocation dimensions")
    if 2 * rows * bins > MAX_TRAJECTORY_CELLS:
        _fail("four-million recovery trajectory cell budget")
    estimate = (
        16 * rows * bins
        + 8 * rows * frequencies
        + 8 * rows * (int(protocol.get("segments_used", 0)) + 32)
    )
    reserve = rows * (2048 + 1024 * int(protocol.get("starts", 1)))
    if estimate + reserve > MAX_PRODUCT_BYTES:
        _fail("128 MiB recovery allocation budget")
    _metadata_budget(
        {"protocol": protocol, "source_recipe": parent_observation["recipe"]},
        reserve=reserve,
    )
    return estimate + reserve


def _geometry(recipe):
    n, dt = int(recipe["bins"]), float(recipe["dt"])
    time = (np.arange(n, dtype=float) + 0.5) * dt
    gti = np.asarray(recipe["gti"], dtype=float)
    mask = np.zeros(n, dtype=bool)
    starts = []
    width = int(recipe["segment_bins"])
    for low, high in gti:
        first, stop = int(round(low / dt)), int(round(high / dt))
        mask[first:stop] = True
        starts.extend(range(first, stop - width + 1, width))
    freq = np.fft.fftfreq(width, dt)
    return time, mask, gti, np.asarray(starts, dtype=np.int64), freq[freq > 0]


def _window_metadata(effective):
    _, mask, _, starts, _ = _geometry(effective)
    segment_bins = effective["segment_bins"]
    tails = []
    for low, high in effective["gti_ticks"]:
        used_stop = low + ((high - low) // segment_bins) * segment_bins
        if used_stop < high:
            tails.append([used_stop, high])
    return {
        "segments_available": len(starts),
        "used_bins": len(starts) * segment_bins,
        "discarded_observed_bins": int(mask.sum()) - len(starts) * segment_bins,
        "discarded_tail_ranges": tails,
        "gap_bins": effective["bins"] - int(mask.sum()),
    }


def _required_generation_warnings(effective, observed_count=None):
    geometry = _window_metadata(effective)
    required = []
    if geometry["gap_bins"]:
        required.append(
            "The latent process and hypothetical counts evolve through GTI gaps; only observed-mask bins contribute to events and spectral products."
        )
    if geometry["discarded_observed_bins"]:
        required.append(
            "Incomplete observed GTI tails do not form a complete PSD segment; their original counts remain preserved in the observation."
        )
    if observed_count == 0:
        required.append(
            "This valid Poisson realization contains zero observed photons; no replacement draw was made and its PSD is unavailable."
        )
    return required


def _validate_generation_diagnostics(diagnostics, rate, counts, mask, effective):
    if not isinstance(diagnostics, dict):
        _fail("recorded generation diagnostics")
    exact = {
        **_window_metadata(effective),
        "expected_full_photons": effective["expected_full_photons"],
        "expected_observed_photons": effective["expected_observed_photons"],
        "realized_full_counts": int(counts.sum()),
        "realized_observed_counts": int(counts[mask].sum()),
        "observed_bins": int(mask.sum()),
        "observed_exposure": int(mask.sum()) * effective["dt"],
    }
    for key, value in exact.items():
        if diagnostics.get(key) != value:
            _fail("recorded generation diagnostic " + key)
    largest = float(np.max(rate))
    scaled = rate / largest
    mean = float(np.mean(scaled))
    for key, value in (
        ("conditional_full_photons", float(np.sum(rate * effective["dt"]))),
        ("conditional_observed_photons", float(np.sum(rate[mask] * effective["dt"]))),
        ("sample_rate_mean", largest * mean),
        ("sample_rate_fractional_rms", float(np.std(scaled) / mean)),
    ):
        _close(
            diagnostics.get(key),
            value,
            "recorded generation diagnostic " + key,
            rtol=1e-12,
            atol=0,
        )


def _rng(rng, *, seed, namespace, events_enabled=False, event_count=0, partial=False):
    from .simulator_math import SIMULATION_RNG_ALGORITHM

    if (
        not isinstance(seed, (int, np.integer))
        or isinstance(seed, (bool, np.bool_))
        or not 0 <= seed <= 2**32 - 1
    ):
        _fail("integer seed convention")
    if (
        not isinstance(rng, dict)
        or rng.get("seed") != seed
        or rng.get("stream_key") != list(namespace)
    ):
        _fail("recorded seed namespace")
    if partial and "initial_states" not in rng:
        return
    if (
        rng.get("stream_order") != STREAM_ORDER
        or rng.get("algorithm") != SIMULATION_RNG_ALGORITHM
    ):
        _fail("random stream order")
    initial = rng.get("initial_states")
    final = rng.get("final_states")
    if (
        not isinstance(initial, dict)
        or not isinstance(final, dict)
        or set(initial) != set(STREAM_ORDER)
        or set(final) != set(STREAM_ORDER)
    ):
        _fail("complete random stream states")
    children = np.random.SeedSequence(seed, spawn_key=tuple(namespace)).spawn(4)
    for name, child in zip(STREAM_ORDER, children):
        bit_generator = np.random.PCG64(child)
        if not _equal(initial[name], bit_generator.state):
            _fail("seed-derived " + name + " stream")
        try:
            probe = np.random.PCG64(0)
            probe.state = deepcopy(final[name])
        except (ValueError, TypeError, KeyError, OverflowError) as error:
            raise ValueError("Invalid saved simulator final random stream") from error
        if name == "events":
            if events_enabled:
                # Uniform event offsets consume one 64-bit word per photon.
                # Advancing validates the stream boundary without generating
                # any random realization during project reopening.
                bit_generator.advance(int(event_count))
            if not _equal(final[name], bit_generator.state):
                _fail("optional event stream consumption")


def _psd_from_counts(counts, effective):
    """Deterministic common-mean Leahy equations for the saved complete bins."""
    _, _, _, starts, frequency = _geometry(effective)
    segment_bins = int(effective["segment_bins"])
    if not len(starts):
        return frequency, None, np.empty(0, dtype=np.int64), starts
    totals = np.asarray(
        [
            np.sum(counts[start : start + segment_bins], dtype=np.int64)
            for start in starts
        ],
        dtype=np.int64,
    )
    if np.any(totals <= 0):
        return frequency, None, totals, starts
    raw = np.zeros(len(frequency))
    for start in starts:
        transform = np.fft.fft(
            np.asarray(counts[start : start + segment_bins], dtype=float)
        )
        raw += np.abs(transform[1 : len(frequency) + 1]) ** 2
    powers = 2 * (raw / len(starts)) / float(np.mean(totals))
    return frequency, powers, totals, starts


def _close(actual, expected, field, *, rtol=1e-10, atol=1e-12):
    try:
        a, b = np.asarray(actual), np.asarray(expected)
        correct = (
            a.shape == b.shape
            and a.dtype.kind in "bifu"
            and b.dtype.kind in "bifu"
            and np.isfinite(a).all()
            and np.isfinite(b).all()
            and np.allclose(a, b, rtol=rtol, atol=atol)
        )
    except (ValueError, TypeError, OverflowError):
        correct = False
    if not correct:
        _fail(field)


def _native_outputs(record):
    outputs = record.get("native_outputs")
    if not isinstance(outputs, dict) or set(outputs) != {
        "lightcurve",
        "events",
        "spectrum",
    }:
        _fail("native output descriptors")
    requested = record["recipe"]["requested"]
    roles = {
        "lightcurve": True,
        "events": requested["generate_events"],
        "spectrum": record["psd"]["status"] == "available",
    }
    suffix = {"lightcurve": "_lc", "events": "_events", "spectrum": "_psd"}
    identifiers = {record["result_id"]}
    names = {record["name"]}
    for role, present in roles.items():
        value = outputs[role]
        if not present:
            if value is not None:
                _fail("unavailable native output")
            continue
        _identity(value, "native " + role)
        if (
            value["name"] != record["name"] + suffix[role]
            or value["backend_session_id"] != record["backend_session_id"]
            or value["result_id"] in identifiers
            or value["name"] in names
        ):
            _fail("distinct native output identity")
        identifiers.add(value["result_id"])
        names.add(value["name"])


def _validate_observation_arrays(record, effective):
    time, mask, gti, _, _ = _geometry(effective)
    n = len(time)
    actual_time = _array(record.get("time"), "time", shape=(n,))
    rate = _array(
        record.get("latent_rate"), "positive latent rate", shape=(n,), positive=True
    )
    expected = _array(
        record.get("expected_counts"), "expected counts", shape=(n,), positive=True
    )
    counts = _array(record.get("counts"), "integer counts", shape=(n,), kind="iu")
    actual_mask = _array(
        record.get("observed_mask"), "observing mask", shape=(n,), kind="b"
    )
    actual_gti = _array(record.get("gti"), "GTIs", shape=gti.shape)
    if (
        not np.array_equal(actual_time, time)
        or not np.array_equal(actual_mask, mask)
        or not np.array_equal(actual_gti, gti)
    ):
        _fail("full grid and GTI membership")
    if (
        np.any(counts < 0)
        or np.any(counts > 2_000_000)
        or int(np.sum(counts, dtype=np.int64)) > 2_000_000
    ):
        _fail("realized count budget")
    _close(
        expected,
        rate * effective["dt"],
        "conditional Poisson bin means",
        rtol=1e-13,
        atol=0,
    )
    events = record.get("events")
    event_count = int(np.sum(counts[mask], dtype=np.int64))
    if effective["generate_events"]:
        events = _array(events, "event times", shape=(event_count,))
        if (
            event_count > MAX_EVENTS
            or np.any(np.diff(events) < 0)
            or event_count
            and (events[0] < 0 or events[-1] >= effective["duration"])
        ):
            _fail("observed event budget or ordering")
        edges = np.arange(n + 1, dtype=float) * effective["dt"]
        indices = np.searchsorted(edges, events, side="right") - 1
        if np.any(indices < 0) or np.any(indices >= n) or np.any(~mask[indices]):
            _fail("events outside observing bins")
        histogram = np.bincount(indices, minlength=n)
        expected_histogram = np.where(mask, counts, 0)
        if not np.array_equal(histogram, expected_histogram):
            _fail("event and observed count agreement")
    elif events is not None:
        _fail("unrequested event materialization")
    for key in ("latent_initial_state", "latent_final_state"):
        state = record.get(key)
        if (
            not isinstance(state, dict)
            or set(state) != {"red", "qpo_x", "qpo_y"}
            or any(not _number(value) for value in state.values())
        ):
            _fail("latent stationary state")
    variance = np.log1p(effective["red_rms"] ** 2) + np.log1p(effective["qpo_rms"] ** 2)
    for position, key in ((0, "latent_initial_state"), (-1, "latent_final_state")):
        state = record[key]
        predicted = effective["mean_rate"] * np.exp(
            state["red"] + state["qpo_x"] - variance / 2
        )
        _close(
            rate[position],
            predicted,
            "latent intensity boundary state",
            rtol=1e-12,
            atol=0,
        )
    return counts, rate, mask, event_count


def _validate_observation_psd(record, effective, counts):
    wrapper = record.get("psd")
    if (
        not isinstance(wrapper, dict)
        or set(wrapper) != {"status", "data", "reason", "diagnostics"}
        or not isinstance(wrapper["diagnostics"], dict)
        or wrapper["status"] not in {"available", "unavailable"}
    ):
        _fail("PSD availability")
    frequency, power, totals, starts = _psd_from_counts(counts, effective)
    if wrapper["status"] == "unavailable":
        if wrapper["data"] is not None or not _text(wrapper["reason"]):
            _fail("unavailable PSD explanation")
        if (
            power is not None
            and np.isfinite(frequency).all()
            and np.isfinite(power).all()
        ):
            _fail("available complete-count PSD cannot be relabelled unavailable")
        diagnostics = wrapper["diagnostics"]
        if not np.array_equal(
            diagnostics.get("segment_start_indices"), starts
        ) or not np.array_equal(diagnostics.get("segment_totals"), totals):
            _fail("unavailable PSD exact complete-segment accounting")
        return
    if wrapper["reason"] is not None or not isinstance(wrapper["data"], dict):
        _fail("available PSD snapshot")
    snapshot = wrapper["data"]
    if power is None:
        _fail("PSD cannot silently omit a complete zero-count segment")
    _close(snapshot.get("freq"), frequency, "PSD Fourier grid", rtol=1e-12, atol=0)
    _close(snapshot.get("power"), power, "PSD from recorded counts")
    if (
        snapshot.get("norm") != "leahy"
        or snapshot.get("m") != len(starts)
        or snapshot.get("segments_used") != len(starts)
        or snapshot.get("segment_bins") != effective["segment_bins"]
        or snapshot.get("n") != effective["segment_bins"]
        or snapshot.get("dt") != effective["dt"]
    ):
        _fail("PSD segmentation and averaging")
    _close(
        snapshot.get("df"),
        1 / effective["segment_size"],
        "PSD frequency resolution",
        rtol=1e-12,
        atol=0,
    )
    if snapshot.get("segment_size") != effective["segment_size"] or not isinstance(
        snapshot.get("warnings"), list
    ):
        _fail("PSD recorded calculation")
    if not np.array_equal(snapshot.get("segment_start_indices"), starts):
        _fail("PSD exact complete segments")
    if not np.array_equal(snapshot.get("segment_totals"), totals):
        _fail("PSD exact segment totals")
    for key, expected in {
        **_window_metadata(effective),
        "segment_bins": effective["segment_bins"],
        "use_common_mean": True,
    }.items():
        if snapshot.get(key) != expected:
            _fail("PSD complete window accounting " + key)
    _close(
        snapshot.get("mean_segment_counts"),
        float(np.mean(totals)),
        "PSD common-mean count normalization",
        rtol=1e-12,
        atol=0,
    )


def validate_simulated_observation(record):
    from .simulator_math import SIMULATION_LIMITATIONS

    _header(record, OBSERVATION_SCHEMA, OBSERVATION_OPERATION)
    requested, effective = _canonical_recipe(record)
    validate_simulator_generation_storage_budget(
        requested, requested["generate_events"]
    )
    counts, rate, mask, events = _validate_observation_arrays(record, effective)
    _validate_observation_psd(record, effective, counts)
    _native_outputs(record)
    request = record["settings"]["requested"]
    if (
        request.get("recipe") != requested
        or request.get("seed") != record.get("rng", {}).get("seed")
        or record.get("status") != "generated"
    ):
        _fail("generation requested settings")
    if record["settings"]["effective"] != {
        "recipe": effective,
        "seed": request["seed"],
        "native_outputs": record["native_outputs"],
    }:
        _fail("generation effective settings")
    _rng(
        record["rng"],
        seed=request["seed"],
        namespace=(0,),
        events_enabled=effective["generate_events"],
        event_count=events,
    )
    if not isinstance(record.get("diagnostics"), dict):
        _fail("generation diagnostics")
    diagnostics = record["diagnostics"]
    largest_rate = float(np.max(rate))
    scaled_rate = rate / largest_rate
    scaled_mean = float(np.mean(scaled_rate))
    stable_mean = largest_rate * scaled_mean
    stable_rms = float(np.std(scaled_rate) / scaled_mean)
    for key, expected in (
        ("realized_full_counts", int(counts.sum())),
        ("realized_observed_counts", int(counts[mask].sum())),
        ("observed_bins", int(mask.sum())),
    ):
        if diagnostics.get(key) != expected:
            _fail("generation diagnostic " + key)
    for key in ("expected_full_photons", "expected_observed_photons"):
        if diagnostics.get(key) != effective[key]:
            _fail("generation ensemble expectation")
    for key, expected in (
        ("conditional_full_photons", float(np.sum(rate * effective["dt"]))),
        ("conditional_observed_photons", float(np.sum(rate[mask] * effective["dt"]))),
        ("sample_rate_mean", stable_mean),
        ("sample_rate_fractional_rms", stable_rms),
        ("observed_exposure", int(mask.sum()) * effective["dt"]),
    ):
        _close(
            diagnostics.get(key),
            expected,
            "generation realization diagnostics",
            rtol=1e-12,
            atol=0,
        )
    if record["limitations"] != SIMULATION_LIMITATIONS:
        _fail("frozen count-process interpretation")
    _validate_theory(record.get("theory"), effective)
    _validate_generation_diagnostics(
        record["diagnostics"], rate, counts, mask, effective
    )
    required_warnings = _required_generation_warnings(
        effective, int(counts[mask].sum())
    )
    if record["psd"]["status"] == "available":
        required_warnings.extend(record["psd"]["data"]["warnings"])
    else:
        required_warnings.append(record["psd"]["reason"])
    if not set(required_warnings).issubset(record["warnings"]):
        _fail("preserved generator and PSD scientific warnings")
    if record["provenance"].get("native_outputs") != record["native_outputs"]:
        _fail("native publication provenance identities")
    _metadata_budget(_observation_metadata(record))
    return record


def build_simulated_observation_record(
    *, name, backend_session_id, request_dict, math_result, psd_result
):
    from .utility_helpers import validate_derived_name

    validate_simulator_generation_storage_budget(
        request_dict["recipe"], request_dict["recipe"]["generate_events"]
    )
    _preflight(math_result)
    record = deepcopy(math_result)
    for key in ("time", "latent_rate", "counts", "observed_mask", "gti"):
        record[key] = np.array(record[key], copy=True)
    if record["events"] is not None:
        record["events"] = np.array(record["events"], copy=True)
    record["expected_counts"] = (
        np.asarray(record["latent_rate"]) * record["recipe"]["effective"]["dt"]
    )
    record.update(
        schema=OBSERVATION_SCHEMA,
        name=name,
        result_id=str(uuid4()),
        backend_session_id=backend_session_id,
        created_at=datetime.now(timezone.utc).isoformat(),
        status="generated",
        psd={
            **deepcopy(psd_result),
            "diagnostics": deepcopy(psd_result.get("diagnostics", {})),
        },
    )
    record["native_outputs"] = {}
    for role, suffix, present in (
        ("lightcurve", "_lc", True),
        ("events", "_events", request_dict["recipe"]["generate_events"]),
        ("spectrum", "_psd", psd_result["status"] == "available"),
    ):
        output_name = name + suffix
        problem = validate_derived_name(output_name)
        if problem:
            raise ValueError(f"Generated {role} output name is invalid: {problem}")
        record["native_outputs"][role] = (
            {
                "name": output_name,
                "result_id": str(uuid4()),
                "backend_session_id": backend_session_id,
            }
            if present
            else None
        )
    record["settings"] = {
        "requested": deepcopy(request_dict),
        "effective": {
            "recipe": deepcopy(record["recipe"]["effective"]),
            "seed": request_dict["seed"],
            "native_outputs": deepcopy(record["native_outputs"]),
        },
    }
    record["provenance"] = {
        "operation": OBSERVATION_OPERATION,
        "versions": _versions(),
        "native_outputs": deepcopy(record["native_outputs"]),
    }
    psd_warnings = (
        record["psd"]["data"]["warnings"]
        if record["psd"]["status"] == "available"
        else [record["psd"]["reason"]]
    )
    record["warnings"] = list(dict.fromkeys([*record["warnings"], *psd_warnings]))
    return validate_simulated_observation(record)


def _observation_metadata(record):
    omitted = {"time", "latent_rate", "expected_counts", "counts", "observed_mask"}
    return {key: value for key, value in record.items() if key not in omitted}


def _validate_theory(theory, effective):
    if not isinstance(theory, dict):
        _fail("stationary process theory")
    variance = effective["red_log_variance"] + effective["qpo_log_variance"]
    mean_count = effective["mean_rate"] * effective["dt"]
    covariance = effective["red_log_variance"] * effective[
        "red_coefficient"
    ] + effective["qpo_log_variance"] * effective["qpo_damping"] * np.cos(
        effective["qpo_angle"]
    )
    expected = {
        "rate_mean": effective["mean_rate"],
        "rate_variance": effective["theoretical_rate_variance"],
        "count_mean_per_bin": mean_count,
        "count_variance_per_bin": mean_count
        + mean_count**2 * float(np.expm1(variance)),
        "count_covariance_lag_one": mean_count**2 * float(np.expm1(covariance)),
        "combined_rate_fractional_rms": effective["combined_rate_fractional_rms"],
        "log_rate_covariance": "v_red*phi**abs(k) + v_qpo*rho**abs(k)*cos(k*angle)",
        "rate_covariance": "mean_rate**2 * expm1(log_rate_covariance(k))",
        "count_covariance": "dt**2 * rate_covariance(k) + (mean_rate*dt if k==0 else 0)",
    }
    if set(theory) != set(expected):
        _fail("analytical ensemble process fields")
    for key, value in expected.items():
        if isinstance(value, str):
            if theory[key] != value:
                _fail("analytical process covariance interpretation")
        else:
            _close(
                theory[key],
                value,
                "analytical ensemble process moments",
                rtol=1e-12,
                atol=0,
            )


def _native_identity(record, role):
    descriptor = record["native_outputs"][role]
    if descriptor is None:
        return None
    parent = _parent(record)
    effective = record["recipe"]["effective"]
    if role == "spectrum":
        operation, kind = "averaged_power_spectrum", "spectrum"
        inputs = [deepcopy(record["native_outputs"]["lightcurve"])]
        parameters = {
            "dt": effective["dt"],
            "intensity_bin_dt": effective["dt"],
            "segment_size": effective["segment_size"],
            "norm": "leahy",
            "source_observation": parent,
        }
    elif role == "lightcurve":
        operation, kind = "simulated_lightcurve", "lightcurve"
        inputs = [parent]
        parameters = {
            "dt": effective["dt"],
            "intensity_bin_dt": effective["dt"],
            "observed_bins": int(np.count_nonzero(record["observed_mask"])),
            "gti": _json_plain(record["gti"]),
            "source_observation": parent,
        }
    else:
        return {
            "operation": "simulated_observation_events",
            "source_observation": parent,
            "dataset_identity": deepcopy(descriptor),
            "recipe": deepcopy(effective),
            "intensity_bin_dt": effective["dt"],
            "warnings": list(record["warnings"]),
            "versions": deepcopy(record["provenance"]["versions"]),
        }
    provenance = {
        "operation": operation,
        "input_source": {
            "kind": "simulated_observation" if role == "lightcurve" else "lightcurve",
            "names": [item["name"] for item in inputs],
        },
        "parameters": deepcopy(parameters),
        "original_parameters": deepcopy(parameters),
        "stingray_version": record["provenance"]["versions"]["stingray"],
        "versions": deepcopy(record["provenance"]["versions"]),
    }
    return {
        "schema": f"stingray-explorer.{kind}-result.v1",
        "result_id": descriptor["result_id"],
        "backend_session_id": descriptor["backend_session_id"],
        "operation": operation,
        "created_at": record["created_at"],
        "inputs": inputs,
        "parameters": parameters,
        "warnings": list(record["warnings"]),
        "provenance": provenance,
    }


def attach_native_observation_identities(
    record, lightcurve, events=None, spectrum=None
):
    """Attach deterministic independent output identities before atomic storage."""
    validate_simulated_observation(record)
    lightcurve.result_identity = _native_identity(record, "lightcurve")
    if events is not None:
        events.event_lineage = _native_identity(record, "events")
    if spectrum is not None:
        spectrum.result_identity = _native_identity(record, "spectrum")
    return validate_simulated_native_outputs(record, lightcurve, events, spectrum)


def _validate_native_relative_clock(obj):
    """The generator's clock is relative, without an absolute time solution."""
    epoch = getattr(obj, "mjdref", None)
    if np.ma.is_masked(epoch) or epoch not in (0, None):
        _fail("native simulated observation reference epoch")
    for field in ("timesys", "timeref", "ephem"):
        value = getattr(obj, field, None)
        if value is not None and (
            not isinstance(value, str)
            or value.strip().upper() not in ("", "UNKNOWN", "NONE", "UNDEFINED", "N/A")
        ):
            _fail("native simulated observation clock declaration " + field)


def _validate_native_poisson_errors(curve):
    # A Stingray light curve may defer computing its Poisson uncertainties.
    # Validate any cached arrays without materializing or altering them on
    # an object held by the project or a concurrent reader.
    raw = getattr(curve, "_counts_err", None)
    rate = getattr(curve, "_countrate_err", None)
    if raw is None and rate is None:
        return
    from stingray.utils import poisson_symmetrical_errors

    expected = poisson_symmetrical_errors(curve.counts)
    for actual, reference, field in (
        (raw, expected, "native light curve count errors"),
        (rate, expected / curve.dt, "native light curve count-rate errors"),
    ):
        if actual is not None:
            if np.ma.is_masked(actual):
                _fail(field)
            _close(actual, reference, field, rtol=1e-12, atol=0)


def validate_simulated_native_outputs(
    record,
    lightcurve=None,
    events=None,
    spectrum=None,
    *,
    available_only=False,
    event_dataset_id=None,
):
    effective = record["recipe"]["effective"]
    mask = np.asarray(record["observed_mask"])
    objects = {"lightcurve": lightcurve, "events": events, "spectrum": spectrum}
    for role, obj in objects.items():
        descriptor = record["native_outputs"][role]
        if obj is None:
            if descriptor is not None and not available_only:
                _fail("missing required native " + role)
            continue
        if descriptor is None:
            _fail("unexpected native " + role)
        _validate_native_relative_clock(obj)
        if role == "lightcurve":
            if (
                type(obj) is not stingray.Lightcurve
                or any(np.ma.is_masked(value) for value in (obj.time, obj.counts, obj.gti))
                or not np.array_equal(obj.time, np.asarray(record["time"])[mask])
                or not np.array_equal(obj.counts, np.asarray(record["counts"])[mask])
                or obj.dt != effective["dt"]
                or not np.array_equal(obj.gti, record["gti"])
                or obj.err_dist != "poisson"
                or not _equal(
                    getattr(obj, "result_identity", None),
                    _native_identity(record, role),
                )
            ):
                _fail("native light curve disagrees with full observation")
            _validate_native_poisson_errors(obj)
        elif role == "events":
            native_times = getattr(obj, "time", None)
            if native_times is None and len(record["events"]) == 0:
                native_times = np.empty(0, dtype=float)
            if (
                type(obj) is not stingray.EventList
                or np.ma.is_masked(native_times)
                or np.ma.is_masked(obj.gti)
                or not np.array_equal(native_times, record["events"])
                or obj.dt != 0
                or not np.array_equal(obj.gti, record["gti"])
                or not _equal(
                    getattr(obj, "event_lineage", None), _native_identity(record, role)
                )
                or event_dataset_id is not None
                and event_dataset_id != descriptor["result_id"]
            ):
                _fail("native EventList disagrees with full observation")
        else:
            snapshot = record["psd"]["data"]
            if (
                type(obj) is not stingray.AveragedPowerspectrum
                or any(
                    np.ma.is_masked(getattr(obj, field, None))
                    for field in (
                        "freq", "power", "power_err", "unnorm_power",
                        "unnorm_power_err", "dt", "df", "n", "nphots", "m", "gti",
                        "segment_size", "mean",
                    )
                )
                or not np.array_equal(obj.freq, snapshot["freq"])
                or not np.array_equal(obj.power, snapshot["power"])
                or not np.array_equal(obj.gti, record["gti"])
                or obj.m != snapshot["m"]
                or obj.n != snapshot["n"]
                or obj.dt != snapshot["dt"]
                or obj.segment_size != snapshot["segment_size"]
                or obj.norm != "leahy"
                or not _equal(
                    getattr(obj, "result_identity", None),
                    _native_identity(record, role),
                )
            ):
                _fail("native PSD disagrees with full observation")
            # The canonical record already verifies these Leahy estimates
            # against the complete, nonempty measured-count segments. The
            # native product must also preserve the raw power and statistical
            # errors used by downstream fits, normalizations and integrations.
            nphots = snapshot["mean_segment_counts"]
            normalized = np.asarray(snapshot["power"])
            unnormalized = normalized * nphots / 2
            _close(obj.df, snapshot["df"], "native PSD frequency resolution", rtol=1e-12, atol=0)
            _close(obj.nphots, nphots, "native PSD photon normalization", rtol=1e-12, atol=0)
            _close(obj.mean, nphots / snapshot["n"], "native PSD mean counts", rtol=1e-12, atol=0)
            _close(obj.unnorm_power, unnormalized, "native PSD unnormalized powers")
            _close(obj.power_err, normalized / np.sqrt(snapshot["m"]), "native PSD normalized errors")
            _close(
                obj.unnorm_power_err,
                unnormalized / np.sqrt(snapshot["m"]),
                "native PSD unnormalized errors",
            )
    return record


def _observation_projection_unchecked(record):
    time_indices = _indices(len(record["time"]), DISPLAY_TIME_BINS)
    omitted = {
        "schema",
        "time",
        "latent_rate",
        "expected_counts",
        "counts",
        "observed_mask",
        "events",
        "rng",
        "psd",
    }
    view = deepcopy({key: value for key, value in record.items() if key not in omitted})
    view.update(schema=OBSERVATION_VIEW_SCHEMA, product_schema=OBSERVATION_SCHEMA)
    for key in ("time", "latent_rate", "expected_counts", "counts", "observed_mask"):
        view[key] = np.asarray(record[key])[time_indices]
    view["rng"] = {
        key: deepcopy(record["rng"][key])
        for key in ("algorithm", "seed", "stream_key", "stream_order")
    }
    psd = record["psd"]
    frequency_indices = np.empty(0, dtype=np.int64)
    view["psd"] = deepcopy(psd)
    if psd["status"] == "available":
        frequency_indices = _indices(len(psd["data"]["freq"]), DISPLAY_FREQUENCIES)
        for key in ("freq", "power"):
            view["psd"]["data"][key] = np.asarray(psd["data"][key])[frequency_indices]
    view["display"] = {
        "projected": True,
        "display_only": True,
        "full_data_included": False,
        "export_full_product_available": True,
        "full_record_verified": True,
        "original_bins": len(record["time"]),
        "original_events": 0 if record["events"] is None else len(record["events"]),
        "event_times_included": False,
        "time_indices": time_indices,
        "psd_frequency_indices": frequency_indices,
        "original_psd_bins": 0
        if psd["status"] != "available"
        else len(psd["data"]["freq"]),
        "bin_sampling": "evenly_spaced_original_bins_no_sum",
    }
    return _json_plain(view)


def simulated_observation_projection(record):
    validate_simulated_observation(record)
    return validate_simulated_observation_view(
        _observation_projection_unchecked(record)
    )


def _view_header(view, schema, product_schema):
    if (
        not isinstance(view, dict)
        or view.get("schema") != schema
        or view.get("product_schema") != product_schema
    ):
        _fail("display schema")
    _preflight(view)
    for key in ("name", "result_id", "backend_session_id", "created_at"):
        if not _text(view.get(key)):
            _fail("display identity")
    display = view.get("display")
    if (
        not isinstance(display, dict)
        or display.get("projected") is not True
        or display.get("display_only") is not True
        or display.get("full_data_included") is not False
    ):
        _fail("display-only declaration")
    for key in ("export_full_product_available", "full_record_verified"):
        if key not in display:
            display[key] = False
        if not isinstance(display[key], bool):
            _fail("display verification flags")
    return display


def _canonical_view(view, expected):
    candidate = deepcopy(view)
    for key in ("export_full_product_available", "full_record_verified"):
        candidate["display"][key] = True
    if candidate != expected:
        _fail("display disagrees with full numerical product")


def validate_simulated_observation_view(view, canonical=None):
    from .simulator_math import SIMULATION_LIMITATIONS

    display = _view_header(view, OBSERVATION_VIEW_SCHEMA, OBSERVATION_SCHEMA)
    _header(view, OBSERVATION_VIEW_SCHEMA, OBSERVATION_OPERATION)
    _, effective = _canonical_recipe(view)
    n = int(effective["bins"])
    indices = _array(display.get("time_indices"), "display time indices", kind="iu")
    if (
        not np.array_equal(indices, _indices(n, DISPLAY_TIME_BINS))
        or display.get("original_bins") != n
        or display.get("event_times_included") is not False
        or display.get("bin_sampling") != "evenly_spaced_original_bins_no_sum"
    ):
        _fail("display time mapping")
    time, mask, gti, _, _ = _geometry(effective)
    for key in ("time", "latent_rate", "expected_counts", "counts", "observed_mask"):
        _array(
            view.get(key),
            "display " + key,
            shape=indices.shape,
            kind="b" if key == "observed_mask" else "iu" if key == "counts" else "fiu",
            positive=key in {"time", "latent_rate", "expected_counts"},
        )
    if (
        not np.array_equal(view["time"], time[indices])
        or not np.array_equal(view["observed_mask"], mask[indices])
        or not np.array_equal(view.get("gti"), gti)
    ):
        _fail("display grid and observing window")
    _close(
        view["expected_counts"],
        np.asarray(view["latent_rate"]) * effective["dt"],
        "display Poisson means",
        rtol=1e-13,
        atol=0,
    )
    if np.any(np.asarray(view["counts"]) < 0) or np.any(
        np.asarray(view["counts"]) > 2_000_000
    ):
        _fail("display nonnegative bounded hypothetical counts")
    if (
        not _integer(display.get("original_events"))
        or display["original_events"] > MAX_EVENTS
    ):
        _fail("display event count")
    if "events" in view:
        _fail("display cannot contain full event times")
    diagnostics = view.get("diagnostics")
    if (
        not isinstance(diagnostics, dict)
        or not _integer(diagnostics.get("realized_full_counts"))
        or not _integer(diagnostics.get("realized_observed_counts"))
    ):
        _fail("display original count diagnostics")
    full_counts, observed_counts = (
        diagnostics["realized_full_counts"],
        diagnostics["realized_observed_counts"],
    )
    sampled_counts = np.asarray(view["counts"])
    sampled_observed = np.asarray(view["observed_mask"])
    if (
        full_counts > 2_000_000
        or observed_counts > full_counts
        or full_counts < int(sampled_counts.sum())
        or observed_counts < int(sampled_counts[sampled_observed].sum())
    ):
        _fail("display count totals contradict sampled bins")
    if display["original_events"] != (
        observed_counts if effective["generate_events"] else 0
    ):
        _fail("display event materialization count")
    for key, expected in {
        **_window_metadata(effective),
        "observed_bins": int(mask.sum()),
        "expected_full_photons": effective["expected_full_photons"],
        "expected_observed_photons": effective["expected_observed_photons"],
    }.items():
        if diagnostics.get(key) != expected:
            _fail("display declared exposure diagnostics")
    if len(indices) == n:
        _validate_generation_diagnostics(
            diagnostics,
            np.asarray(view["latent_rate"]),
            sampled_counts,
            sampled_observed,
            effective,
        )
    psd = view.get("psd")
    if not isinstance(psd, dict) or psd.get("status") not in {
        "available",
        "unavailable",
    }:
        _fail("display PSD status")
    if psd["status"] == "available":
        if not isinstance(psd.get("data"), dict) or not _integer(
            display.get("original_psd_bins"), 1
        ):
            _fail("display PSD metadata")
        frequency_indices = _array(
            display.get("psd_frequency_indices"), "display frequency indices", kind="iu"
        )
        if not np.array_equal(
            frequency_indices,
            _indices(display["original_psd_bins"], DISPLAY_FREQUENCIES),
        ):
            _fail("display PSD mapping")
        _array(
            psd["data"].get("freq"),
            "display PSD frequency",
            shape=frequency_indices.shape,
            positive=True,
        )
        _array(
            psd["data"].get("power"),
            "display PSD powers",
            shape=frequency_indices.shape,
        )
        full_frequency = _geometry(effective)[4]
        if (
            display["original_psd_bins"] != len(full_frequency)
            or not np.array_equal(
                psd["data"]["freq"], full_frequency[frequency_indices]
            )
            or np.any(np.asarray(psd["data"]["power"]) < 0)
            or psd["data"].get("m") != len(_geometry(effective)[3])
            or psd["data"].get("norm") != "leahy"
        ):
            _fail("display physical PSD and declared Fourier grid")
    elif (
        psd.get("data") is not None
        or not _text(psd.get("reason"))
        or display.get("original_psd_bins") != 0
        or len(display.get("psd_frequency_indices", []))
    ):
        _fail("display unavailable PSD")
    _native_outputs(view)
    if (
        not isinstance(view.get("warnings"), list)
        or not isinstance(view.get("limitations"), list)
        or view["limitations"] != SIMULATION_LIMITATIONS
    ):
        _fail("display scientific qualification")
    if canonical is not None:
        validate_simulated_observation(canonical)
        _canonical_view(view, _observation_projection_unchecked(canonical))
    return view


def simulation_identity(record):
    if record.get("schema") == OBSERVATION_SCHEMA:
        validate_simulated_observation(record)
        fields = ("native_outputs",)
    elif record.get("schema") == RECOVERY_SCHEMA:
        validate_qpo_recovery(record)
        fields = ("parent_observation",)
    else:
        _fail("full scientific identity schema")
    return deepcopy(
        {
            key: record[key]
            for key in (
                "schema",
                "result_id",
                "backend_session_id",
                "created_at",
                "settings",
                "warnings",
                "provenance",
                *fields,
            )
        }
    )


def simulated_observation_table(record, *, schema_only=False):
    validate_simulated_observation(record)
    stop = 0 if schema_only else len(record["time"])
    table = Table()
    table["index"] = np.arange(stop, dtype=np.int64)
    table["index"].unit = u.dimensionless_unscaled
    for key in ("time", "latent_rate", "expected_counts", "counts", "observed_mask"):
        table[key] = np.array(record[key][:stop], copy=True)
        table[key].unit = (
            u.s
            if key == "time"
            else u.ct / u.s
            if key == "latent_rate"
            else u.ct
            if key in {"counts", "expected_counts"}
            else u.dimensionless_unscaled
        )
    table.meta["simulated_observation"] = _json_plain(
        deepcopy(_observation_metadata(record))
    )
    table.meta["result_identity"] = _json_plain(simulation_identity(record))
    table.meta["bin_column_convention"] = (
        "Every original bin is retained; counts outside observed_mask are hypothetical trajectory values, not measured zero flux. Complete optional event times remain in simulated_observation metadata."
    )
    return table


def simulator_table(record, *, schema_only=False):
    if record.get("schema") == OBSERVATION_SCHEMA:
        return simulated_observation_table(record, schema_only=schema_only)
    if record.get("schema") == RECOVERY_SCHEMA:
        return qpo_recovery_table(record, schema_only=schema_only)
    _fail("full export product schema")


RECOVERY_INTEGER_COLUMNS = ("index", "role", "injection_index", "trial_index", "m")
RECOVERY_BOOLEAN_COLUMNS = (
    "generation_success",
    "psd_success",
    "success",
    "detected",
    "decision_valid",
    "localized",
)
RECOVERY_FLOAT_COLUMNS = (
    "qpo_rms",
    "null_log_likelihood",
    "alternative_log_likelihood",
    "lrt",
    "fitted_centroid_offset_hz",
)
RECOVERY_MATRIX_COLUMNS = (
    "counts",
    "latent_rate",
    "psd_power",
    "segment_totals",
    "null_parameters",
    "alternative_parameters",
)
RECOVERY_COLUMNS = (
    *RECOVERY_INTEGER_COLUMNS,
    *RECOVERY_BOOLEAN_COLUMNS,
    *RECOVERY_FLOAT_COLUMNS,
    *RECOVERY_MATRIX_COLUMNS,
)


def _recovery_protocol(record):
    from .recovery_math import validate_recovery_inputs

    request = record["settings"]["requested"]
    expected = validate_recovery_inputs(
        record["recipe"]["requested"],
        {key: request[key] for key in ("min_freq", "max_freq", "parameters")},
        **{
            key: request[key]
            for key in (
                "injection_rms",
                "calibration_trials",
                "null_trials",
                "injection_trials",
                "alpha",
                "max_iterations",
                "starts",
            )
        },
        localization_tolerance_hz=request.get("localization_tolerance_hz"),
    )
    if not _equal(record.get("protocol"), expected):
        _fail("declared frozen recovery protocol")
    return expected


def _validate_recovery_source(record):
    parent = _identity(record.get("parent_observation"), "recovery source identity")
    if parent["result_id"] == record["result_id"]:
        _fail("distinct recovery source")
    snapshot = record.get("input_snapshot")
    if not isinstance(snapshot, dict) or set(snapshot) != {
        "observation_identity",
        "observation_recipe",
        "observation_digest",
    }:
        _fail("recovery captured source")
    identity = snapshot["observation_identity"]
    required_identity_fields = {
        "schema",
        "result_id",
        "backend_session_id",
        "created_at",
        "settings",
        "warnings",
        "provenance",
        "native_outputs",
    }
    if (
        not isinstance(identity, dict)
        or set(identity) != required_identity_fields
        or identity.get("schema") != OBSERVATION_SCHEMA
        or any(
            identity.get(key) != parent[key]
            for key in ("result_id", "backend_session_id")
        )
    ):
        _fail("recovery source snapshot identity")
    if (
        not isinstance(snapshot["observation_recipe"], dict)
        or snapshot["observation_recipe"].get("requested")
        != record["recipe"]["requested"]
    ):
        _fail("recovery source recipe snapshot")
    source_recipe = snapshot["observation_recipe"]
    _, source_effective = _canonical_recipe({"recipe": source_recipe})
    source_settings = identity["settings"]
    if (
        not isinstance(source_settings, dict)
        or set(source_settings) != {"requested", "effective"}
        or not isinstance(source_settings["requested"], dict)
        or set(source_settings["requested"]) != {"output_name", "recipe", "seed"}
    ):
        _fail("complete captured observation settings")
    if (
        source_settings["requested"]["output_name"] != parent["name"]
        or source_settings["requested"]["recipe"] != source_recipe["requested"]
        or source_settings["effective"]
        != {
            "recipe": source_effective,
            "seed": source_settings["requested"]["seed"],
            "native_outputs": identity["native_outputs"],
        }
    ):
        _fail("captured observation effective recipe and native outputs")
    if (
        not _integer(source_settings["requested"]["seed"])
        or source_settings["requested"]["seed"] > 2**32 - 1
    ):
        _fail("captured observation seed")
    provenance = identity["provenance"]
    if (
        not isinstance(provenance, dict)
        or provenance.get("operation") != OBSERVATION_OPERATION
        or provenance.get("native_outputs") != identity["native_outputs"]
        or not isinstance(provenance.get("versions"), dict)
        or any(not _text(provenance["versions"].get(key)) for key in _versions())
    ):
        _fail("captured observation scientific provenance")
    if (
        not isinstance(identity["warnings"], list)
        or any(not isinstance(item, str) for item in identity["warnings"])
        or not set(_required_generation_warnings(source_effective)).issubset(
            identity["warnings"]
        )
    ):
        _fail("captured observation scientific warnings")
    descriptors = identity["native_outputs"]
    if (
        not isinstance(descriptors, dict)
        or set(descriptors) != {"lightcurve", "events", "spectrum"}
        or descriptors["lightcurve"] is None
        or (descriptors["events"] is not None) != source_effective["generate_events"]
    ):
        _fail("captured observation native output set")
    ids = {parent["result_id"]}
    for key, suffix in (
        ("lightcurve", "_lc"),
        ("events", "_events"),
        ("spectrum", "_psd"),
    ):
        descriptor = descriptors[key]
        if descriptor is None:
            continue
        _identity(descriptor, "captured native descriptor")
        if (
            descriptor["name"] != parent["name"] + suffix
            or descriptor["backend_session_id"] != parent["backend_session_id"]
            or descriptor["result_id"] in ids
        ):
            _fail("captured observation distinct native outputs")
        ids.add(descriptor["result_id"])
    digest = snapshot["observation_digest"]
    if (
        not isinstance(digest, str)
        or len(digest) != 64
        or any(character not in "0123456789abcdef" for character in digest)
    ):
        _fail("recovery source scientific digest")
    request = record["settings"]["requested"]
    if (
        request.get("observation_name") != parent["name"]
        or request.get("expected_observation_id") != parent["result_id"]
    ):
        _fail("requested immutable recovery source")


def _schedule(protocol):
    result = []
    for role, count in (
        (0, protocol["calibration_trials"]),
        (1, protocol["null_trials"]),
    ):
        result.extend((role, -1, trial, 0.0) for trial in range(count))
    for level, amplitude in enumerate(protocol["injection_rms"]):
        result.extend(
            (2, level, trial, amplitude)
            for trial in range(protocol["injection_trials"])
        )
    return result


def _validate_recovery_rows(record, protocol, effective):
    rows, bins, frequencies = (
        protocol["total_trials"],
        effective["bins"],
        protocol["n_bins"],
    )
    trials = record.get("trials")
    if not isinstance(trials, dict) or set(trials) != set(RECOVERY_COLUMNS):
        _fail("complete recovery trial columns")
    arrays = {}
    for key in RECOVERY_INTEGER_COLUMNS:
        arrays[key] = _array(trials[key], key, shape=(rows,), kind="iu")
    for key in RECOVERY_BOOLEAN_COLUMNS:
        arrays[key] = _array(trials[key], key, shape=(rows,), kind="b")
    for key in RECOVERY_FLOAT_COLUMNS:
        arrays[key] = _array(trials[key], key, shape=(rows,))
    for key, shape, kind in (
        ("counts", (rows, bins), "iu"),
        ("latent_rate", (rows, bins), "fiu"),
        ("psd_power", (rows, frequencies), "fiu"),
        ("segment_totals", (rows, protocol["segments_used"]), "iu"),
        ("null_parameters", (rows, 3), "fiu"),
        ("alternative_parameters", (rows, 6), "fiu"),
    ):
        arrays[key] = _array(trials[key], key, shape=shape, kind=kind)
    if not np.array_equal(arrays["index"], np.arange(rows)):
        _fail("requested recovery row order")
    for i, (role, level, trial, amplitude) in enumerate(_schedule(protocol)):
        if any(
            arrays[key][i] != value
            for key, value in (
                ("role", role),
                ("injection_index", level),
                ("trial_index", trial),
                ("qpo_rms", amplitude),
            )
        ):
            _fail("disjoint role, injection and trial schedule")
    generated, psd_valid, fitted = (
        arrays[key] for key in ("generation_success", "psd_success", "success")
    )
    if np.any(psd_valid & ~generated) or np.any(fitted & ~psd_valid):
        _fail("monotonic recovery stage validity")
    if (
        np.any(arrays["counts"] < 0)
        or np.any(arrays["counts"] > 2_000_000)
        or np.any(arrays["segment_totals"] < 0)
        or np.any(arrays["segment_totals"] > 2_000_000)
    ):
        _fail("bounded nonnegative recovery counts")
    if np.any(np.sum(arrays["counts"], axis=1, dtype=np.int64) > 2_000_000):
        _fail("per-observation recovery count budget")
    for key in ("counts", "latent_rate", "segment_totals"):
        if np.any(arrays[key][~generated] != 0):
            _fail("failed generation finite placeholders")
    if np.any(arrays["latent_rate"][generated] <= 0):
        _fail("positive generated recovery intensity")
    for key in ("psd_power", "m"):
        if np.any(arrays[key][~psd_valid] != 0):
            _fail("failed PSD finite placeholders")
    if np.any(arrays["psd_power"][psd_valid] < 0) or np.any(
        arrays["psd_power"][fitted] <= 0
    ):
        _fail("PSD powers and Gamma fit eligibility")
    for key in (
        "null_parameters",
        "alternative_parameters",
        "null_log_likelihood",
        "alternative_log_likelihood",
        "lrt",
        "fitted_centroid_offset_hz",
    ):
        if np.any(arrays[key][~fitted] != 0):
            _fail("failed paired-fit finite placeholders")
    failures = record.get("failures")
    if (
        not isinstance(failures, list)
        or sorted(item.get("index", -1) for item in failures if isinstance(item, dict))
        != np.flatnonzero(~fitted).tolist()
        or any(
            not isinstance(item, dict)
            or not _text(item.get("stage"))
            or not _text(item.get("message"))
            for item in failures
        )
    ):
        _fail("complete recovery failure accounting")
    for key in ("fit_diagnostics", "generation_diagnostics"):
        if not isinstance(record.get(key), list) or len(record[key]) != rows:
            _fail("per-trial " + key)
    failure_by_index = {item["index"]: item for item in failures}
    for i in range(rows):
        info = record["fit_diagnostics"][i]
        if (
            not isinstance(info, dict)
            or info.get("index") != i
            or any(
                info.get(key) is not None and not isinstance(info[key], dict)
                for key in ("null", "alternative")
            )
        ):
            _fail("consistent per-row optimizer diagnostics")
        if fitted[i]:
            if any(
                not isinstance(info.get(key), dict)
                or info[key].get("success") is not True
                for key in ("null", "alternative")
            ):
                _fail("successful paired-fit diagnostics")
            continue
        stage = failure_by_index[i]["stage"]
        if not generated[i]:
            if any(info.get(key) is not None for key in ("null", "alternative")):
                _fail("unperformed fit cannot have convergence diagnostics")
            if (
                stage not in {"generation", "recipe"}
                and "initial_states" not in record["rng"]["trial_states"][i]
            ):
                _fail("post-draw generation failure cannot erase RNG provenance")
        elif not psd_valid[i]:
            generation_info = record["generation_diagnostics"][i]
            if (
                stage != "psd"
                or any(info.get(key) is not None for key in ("null", "alternative"))
                or not isinstance(generation_info, dict)
                or not isinstance(generation_info.get("psd_unavailable"), dict)
            ):
                _fail("unavailable PSD stage and diagnostics")
        elif stage == "null_fit":
            if (
                not isinstance(info.get("null"), dict)
                or info["null"].get("success") is not False
                or info.get("alternative") is not None
            ):
                _fail("failed null fit contradicts optimizer diagnostics")
        elif stage == "alternative_fit":
            if (
                not isinstance(info.get("null"), dict)
                or info["null"].get("success") is not True
                or not isinstance(info.get("alternative"), dict)
                or info["alternative"].get("success") is not False
            ):
                _fail("failed alternative contradicts optimizer diagnostics")
        elif stage == "nested_likelihood":
            if any(
                not isinstance(info.get(key), dict)
                or info[key].get("success") is not True
                for key in ("null", "alternative")
            ):
                _fail("nested likelihood failure requires fitted candidates")
        elif stage == "fit_input":
            if not np.any(arrays["psd_power"][i] <= 0) or any(
                info.get(key) is not None for key in ("null", "alternative")
            ):
                _fail("invalid Gamma input failure contradicts PSD")
        elif stage not in {"paired_fit", "numerical_refit"}:
            _fail("unknown paired-fit failure stage")
    return arrays


def _validate_recovery_numerics(record, protocol, effective, trials):
    from .psd_assessment_math import (
        NULL_PARAMETER_ORDER,
        ALTERNATIVE_PARAMETER_ORDER,
        alternative_refit_parameters,
        validate_refit_stationarity,
        likelihood_ratio_statistic,
    )
    from .psd_fit_math import evaluate_model, gamma_log_likelihood

    rng = record["rng"]
    if (
        not isinstance(rng, dict)
        or rng.get("seed") != record["settings"]["requested"]["seed"]
        or not isinstance(rng.get("trial_states"), list)
        or len(rng["trial_states"]) != protocol["total_trials"]
    ):
        _fail("complete recovery RNG states")
    configured = protocol["fit_protocol"]["parameters"]
    null_config = {name: deepcopy(configured[name]) for name in NULL_PARAMETER_ORDER}
    selected = np.asarray(protocol["selected_frequency_indices"], dtype=np.int64)
    frequency = np.asarray(record["axes"]["freq"])
    for i, (role, level, trial, _) in enumerate(_schedule(protocol)):
        _rng(
            rng["trial_states"][i],
            seed=rng["seed"],
            namespace=(1, role, level + 1, trial),
            partial=not trials["generation_success"][i],
        )
        if not trials["generation_success"][i]:
            continue
        counts, rate = trials["counts"][i], trials["latent_rate"][i]
        generation = record["generation_diagnostics"][i]
        if not isinstance(generation, dict) or not isinstance(
            generation.get("diagnostics"), dict
        ):
            _fail("successful generation diagnostics")
        diagnostics = generation["diagnostics"]
        mask = np.asarray(record["axes"]["observed_mask"])
        if (
            diagnostics.get("realized_full_counts") != int(counts.sum())
            or diagnostics.get("realized_observed_counts") != int(counts[mask].sum())
            or diagnostics.get("observed_bins") != int(mask.sum())
        ):
            _fail("recovery actual count and exposure diagnostics")
        _validate_generation_diagnostics(diagnostics, rate, counts, mask, effective)
        variance = np.log1p(effective["red_rms"] ** 2) + np.log1p(
            trials["qpo_rms"][i] ** 2
        )
        for position, key in ((0, "latent_initial_state"), (-1, "latent_final_state")):
            state = generation.get(key)
            if (
                not isinstance(state, dict)
                or set(state) != {"red", "qpo_x", "qpo_y"}
                or any(not _number(value) for value in state.values())
            ):
                _fail("recovery latent boundary states")
            predicted = effective["mean_rate"] * np.exp(
                state["red"] + state["qpo_x"] - variance / 2
            )
            _close(
                rate[position],
                predicted,
                "recovery intensity boundary state",
                rtol=1e-12,
                atol=0,
            )
        full_frequency, powers, totals, _ = _psd_from_counts(counts, effective)
        if not np.array_equal(trials["segment_totals"][i], totals):
            _fail("recovery complete segment totals")
        if not trials["psd_success"][i]:
            unavailable = generation.get("psd_unavailable")
            if (
                powers is not None
                or not isinstance(unavailable, dict)
                or not np.array_equal(
                    unavailable.get("segment_start_indices"),
                    protocol["segment_start_indices"],
                )
                or not np.array_equal(unavailable.get("segment_totals"), totals)
            ):
                _fail("available recovery PSD cannot be erased by a failed stage label")
            continue
        if powers is None or trials["m"][i] != protocol["segments_used"]:
            _fail("recovery PSD cannot drop zero-total complete segments")
        if not np.array_equal(full_frequency[selected], frequency):
            _fail("recovery exact selected Fourier frequencies")
        _close(
            trials["psd_power"][i],
            powers[selected],
            "recovery PSD from actual stored counts",
        )
        if not trials["success"][i]:
            continue
        fit_info = record["fit_diagnostics"][i]
        if not isinstance(fit_info, dict) or fit_info.get("index") != i:
            _fail("successful paired-fit diagnostics")
        null_values = dict(zip(NULL_PARAMETER_ORDER, trials["null_parameters"][i]))
        alternative_values = dict(
            zip(ALTERNATIVE_PARAMETER_ORDER, trials["alternative_parameters"][i])
        )
        alt_config = alternative_refit_parameters(null_config, configured, null_values)
        validate_refit_stationarity(
            frequency,
            powers[selected],
            trials["m"][i],
            "power_law_constant",
            null_config,
            null_values,
            fit_info.get("null"),
        )
        validate_refit_stationarity(
            frequency,
            powers[selected],
            trials["m"][i],
            "power_law_lorentzian_constant",
            alt_config,
            alternative_values,
            fit_info.get("alternative"),
        )
        null_mean = evaluate_model(frequency, "power_law_constant", null_values)
        alternative_mean = evaluate_model(
            frequency, "power_law_lorentzian_constant", alternative_values
        )
        _close(
            trials["null_log_likelihood"][i],
            gamma_log_likelihood(powers[selected], null_mean, trials["m"][i]),
            "recovery physical null likelihood",
            rtol=1e-11,
            atol=1e-8,
        )
        _close(
            trials["alternative_log_likelihood"][i],
            gamma_log_likelihood(powers[selected], alternative_mean, trials["m"][i]),
            "recovery physical alternative likelihood",
            rtol=1e-11,
            atol=1e-8,
        )
        lrt = likelihood_ratio_statistic(
            powers[selected], null_mean, alternative_mean, trials["m"][i]
        )
        if lrt < -1e-8:
            _fail("recovery alternative below exact nested null")
        _close(
            trials["lrt"][i],
            max(0.0, lrt),
            "recovery paired likelihood improvement",
            rtol=1e-9,
            atol=1e-8,
        )
        _close(
            trials["fitted_centroid_offset_hz"][i],
            alternative_values["lorentzian_frequency"]
            - protocol["localization_target_hz"],
            "descriptive fitted-centroid offset",
            rtol=1e-12,
            atol=1e-12,
        )


def _validate_recovery_decisions(record, trials, protocol):
    from .recovery_math import recovery_threshold, summarize_recovery

    calibration = trials["role"] == 0
    threshold = recovery_threshold(
        trials["lrt"][calibration], trials["success"][calibration], protocol["alpha"]
    )
    if record.get("threshold") != threshold:
        _fail("exact finite-rank calibration threshold")
    valid = (
        trials["success"]
        if threshold["status"] == "available"
        else np.zeros_like(trials["success"])
    )
    detected = (
        valid & (trials["lrt"] > threshold["value"])
        if threshold["status"] == "available"
        else np.zeros_like(valid)
    )
    localized = (
        (trials["role"] == 2)
        & detected
        & (
            np.abs(trials["fitted_centroid_offset_hz"])
            <= protocol["localization_tolerance_hz"]
        )
    )
    for key, expected in (
        ("decision_valid", valid),
        ("detected", detected),
        ("localized", localized),
    ):
        if not np.array_equal(trials[key], expected):
            _fail("strict recovery detection and localization decisions")
    heldout = trials["role"] == 1
    metrics = {
        "heldout_null": summarize_recovery(detected[heldout], valid[heldout]),
        "injected": [],
    }
    for level, amplitude in enumerate(protocol["injection_rms"]):
        group = (trials["role"] == 2) & (trials["injection_index"] == level)
        metrics["injected"].append(
            {
                "injection_index": level,
                "qpo_rms": amplitude,
                **summarize_recovery(detected[group], valid[group]),
                "localized_recovery": summarize_recovery(
                    localized[group], valid[group]
                ),
            }
        )
    if record.get("metrics") != metrics:
        _fail("held-out and injected denominators, rates and intervals")
    status = (
        "complete"
        if bool(np.all(trials["success"])) and threshold["status"] == "available"
        else "incomplete"
    )
    if record.get("status") != status:
        _fail("recovery result qualification")


def validate_qpo_recovery(record):
    from .recovery_math import RECOVERY_LIMITATIONS, RNG_NAMESPACE_CONVENTION

    _header(record, RECOVERY_SCHEMA, RECOVERY_OPERATION)
    _, effective = _canonical_recipe(record, recovery=True)
    _validate_recovery_source(record)
    protocol = _recovery_protocol(record)
    # Source content is represented by a digest and complete recipe snapshot;
    # complete generated trial arrays are the canonical recovery data.
    validate_recovery_storage_budget(
        {
            "schema": OBSERVATION_SCHEMA,
            "recipe": record["input_snapshot"]["observation_recipe"],
        },
        protocol,
    )
    time, mask, gti, starts, _ = _geometry(effective)
    axes = record.get("axes")
    if (
        not isinstance(axes, dict)
        or not np.array_equal(axes.get("time"), time)
        or not np.array_equal(axes.get("observed_mask"), mask)
        or not np.array_equal(axes.get("gti"), gti)
        or not np.array_equal(axes.get("segment_start_indices"), starts)
        or not np.array_equal(axes.get("freq"), protocol["selected_frequency"])
    ):
        _fail("recovery complete shared axes and observing window")
    trials = _validate_recovery_rows(record, protocol, effective)
    _validate_recovery_decisions(record, trials, protocol)
    if (
        record["limitations"] != RECOVERY_LIMITATIONS
        or record.get("effective_injection_rms") != protocol["injection_rms"]
    ):
        _fail("frozen recovery interpretation and injection grid")
    rng = record.get("rng")
    if (
        not isinstance(rng, dict)
        or rng.get("algorithm") != "Disjoint SeedSequence count-process recovery v1"
        or rng.get("namespace_convention") != RNG_NAMESPACE_CONVENTION
    ):
        _fail("disjoint recovery seed convention")
    request = record["settings"]["requested"]
    if rng.get("seed") != request.get("seed") or record["settings"]["effective"] != {
        "protocol": protocol,
        "seed": rng["seed"],
    }:
        _fail("recovery effective settings")
    if record["provenance"].get("parent_observation") != record["parent_observation"]:
        _fail("recovery source provenance")
    required_warnings = {
        "Rates, false-positive frequencies and localization recovery are conditional on this fixed process recipe and decision rule, not a general significance statement for an observed source.",
        "The source example is not an evaluation trial; calibration, held-out null and every injection level use separate SeedSequence namespaces.",
    }
    if record["failures"]:
        required_warnings.add(
            "Every failed generation, PSD or fit remains recorded; earlier valid trajectories and spectra are retained, and no observation was redrawn."
        )
    if record["threshold"]["status"] != "available":
        required_warnings.add(
            "A calibration-null score is unknown; the frozen threshold is unavailable and all evaluation point estimates are withheld."
        )
    for i in np.flatnonzero(trials["generation_success"]):
        mask = np.asarray(record["axes"]["observed_mask"])
        required_warnings.update(
            _required_generation_warnings(
                effective, int(trials["counts"][i, mask].sum())
            )
        )
    if not required_warnings.issubset(record["warnings"]):
        _fail("preserved empirical recovery scientific warnings")
    _metadata_budget(_recovery_metadata(record))
    fingerprint = _digest(record)
    with _VALIDATED_LOCK:
        cached = fingerprint in _VALIDATED
        if cached:
            _VALIDATED.move_to_end(fingerprint)
    if not cached:
        _validate_recovery_numerics(record, protocol, effective, trials)
        with _VALIDATED_LOCK:
            _VALIDATED[fingerprint] = True
            while len(_VALIDATED) > 16:
                _VALIDATED.popitem(last=False)
    return record


def build_qpo_recovery_record(
    *, name, backend_session_id, parent_observation, request_dict, math_result
):
    validate_simulated_observation(parent_observation)
    validate_recovery_storage_budget(parent_observation, math_result["protocol"])
    _preflight(math_result)
    record = deepcopy(math_result)
    record["trials"] = {
        key: np.array(value, copy=True) for key, value in record["trials"].items()
    }
    record.update(
        schema=RECOVERY_SCHEMA,
        name=name,
        result_id=str(uuid4()),
        backend_session_id=backend_session_id,
        created_at=datetime.now(timezone.utc).isoformat(),
        parent_observation=_parent(parent_observation),
        status="complete"
        if bool(np.all(record["trials"]["success"]))
        and record["threshold"]["status"] == "available"
        else "incomplete",
    )
    record["input_snapshot"] = {
        "observation_identity": simulation_identity(parent_observation),
        "observation_recipe": deepcopy(parent_observation["recipe"]),
        "observation_digest": _digest(parent_observation),
    }
    record["settings"] = {
        "requested": deepcopy(request_dict),
        "effective": {
            "protocol": deepcopy(record["protocol"]),
            "seed": request_dict["seed"],
        },
    }
    record["provenance"] = {
        "operation": RECOVERY_OPERATION,
        "parent_observation": deepcopy(record["parent_observation"]),
        "versions": _versions(),
    }
    return validate_qpo_recovery(record)


def validate_recovery_parent_input(record, parent_observation):
    validate_qpo_recovery(record)
    validate_simulated_observation(parent_observation)
    snapshot = record["input_snapshot"]
    if (
        _parent(parent_observation) != record["parent_observation"]
        or _digest(parent_observation) != snapshot["observation_digest"]
        or not _equal(parent_observation["recipe"], snapshot["observation_recipe"])
        or not _equal(
            simulation_identity(parent_observation), snapshot["observation_identity"]
        )
    ):
        _fail("available recovery source scientific snapshot")
    return record


def _recovery_metadata(record):
    return {key: value for key, value in record.items() if key != "trials"}


def _recovery_projection_unchecked(record):
    time_indices = _indices(len(record["axes"]["time"]), DISPLAY_TIME_BINS)
    frequency_indices = _indices(len(record["axes"]["freq"]), DISPLAY_FREQUENCIES)
    trial_indices = _indices(len(record["trials"]["index"]), DISPLAY_TRIALS)
    omitted = {
        "schema",
        "input_snapshot",
        "axes",
        "trials",
        "rng",
        "generation_diagnostics",
        "fit_diagnostics",
        "failures",
    }
    view = deepcopy({key: value for key, value in record.items() if key not in omitted})
    view.update(schema=RECOVERY_VIEW_SCHEMA, product_schema=RECOVERY_SCHEMA)
    view["axes"] = {
        "time": np.asarray(record["axes"]["time"])[time_indices],
        "observed_mask": np.asarray(record["axes"]["observed_mask"])[time_indices],
        "gti": np.asarray(record["axes"]["gti"]),
        "freq": np.asarray(record["axes"]["freq"])[frequency_indices],
    }
    view["trials"] = {
        key: np.asarray(record["trials"][key])[trial_indices]
        for key in (
            *RECOVERY_INTEGER_COLUMNS,
            *RECOVERY_BOOLEAN_COLUMNS,
            *RECOVERY_FLOAT_COLUMNS,
        )
    }
    view["rng"] = {
        key: deepcopy(record["rng"][key])
        for key in ("algorithm", "seed", "namespace_convention")
    }
    view["failures"] = [
        deepcopy(item) for item in record["failures"] if item["index"] in trial_indices
    ]
    view["display"] = {
        "projected": True,
        "display_only": True,
        "full_data_included": False,
        "export_full_product_available": True,
        "full_record_verified": True,
        "original_bins": len(record["axes"]["time"]),
        "original_frequency_bins": len(record["axes"]["freq"]),
        "original_trials": len(record["trials"]["index"]),
        "original_failed_trials": len(record["failures"]),
        "time_indices": time_indices,
        "frequency_indices": frequency_indices,
        "trial_indices": trial_indices,
        "trajectory_matrices_included": False,
        "trial_sampling": "evenly_spaced_original_rows_no_aggregation",
    }
    return _json_plain(view)


def qpo_recovery_projection(record):
    validate_qpo_recovery(record)
    return validate_qpo_recovery_view(_recovery_projection_unchecked(record))


def validate_qpo_recovery_view(view, canonical=None):
    from .recovery_math import (
        RECOVERY_LIMITATIONS,
        recovery_threshold,
        summarize_recovery,
    )

    display = _view_header(view, RECOVERY_VIEW_SCHEMA, RECOVERY_SCHEMA)
    _header(view, RECOVERY_VIEW_SCHEMA, RECOVERY_OPERATION)
    _, effective = _canonical_recipe(view, recovery=True)
    _identity(view.get("parent_observation"), "display recovery source")
    protocol = _recovery_protocol(view)
    if (
        display.get("original_bins") != effective["bins"]
        or display.get("original_frequency_bins") != protocol["n_bins"]
        or display.get("original_trials") != protocol["total_trials"]
        or not _integer(display.get("original_failed_trials"))
        or display["original_failed_trials"] > protocol["total_trials"]
    ):
        _fail("display recovery full counts")
    time_indices = _array(
        display.get("time_indices"), "display time indices", kind="iu"
    )
    frequency_indices = _array(
        display.get("frequency_indices"), "display frequency indices", kind="iu"
    )
    trial_indices = _array(
        display.get("trial_indices"), "display trial indices", kind="iu"
    )
    if (
        not np.array_equal(time_indices, _indices(effective["bins"], DISPLAY_TIME_BINS))
        or not np.array_equal(
            frequency_indices, _indices(protocol["n_bins"], DISPLAY_FREQUENCIES)
        )
        or not np.array_equal(
            trial_indices, _indices(protocol["total_trials"], DISPLAY_TRIALS)
        )
        or display.get("trajectory_matrices_included") is not False
        or display.get("trial_sampling") != "evenly_spaced_original_rows_no_aggregation"
    ):
        _fail("display declared recovery index mapping")
    time, mask, gti, _, _ = _geometry(effective)
    axes = view.get("axes")
    if (
        not isinstance(axes, dict)
        or not np.array_equal(axes.get("time"), time[time_indices])
        or not np.array_equal(axes.get("observed_mask"), mask[time_indices])
        or not np.array_equal(axes.get("gti"), gti)
        or not np.array_equal(
            axes.get("freq"),
            np.asarray(protocol["selected_frequency"])[frequency_indices],
        )
    ):
        _fail("display recovery sampled axes")
    trials = view.get("trials")
    if not isinstance(trials, dict) or set(trials) != {
        *RECOVERY_INTEGER_COLUMNS,
        *RECOVERY_BOOLEAN_COLUMNS,
        *RECOVERY_FLOAT_COLUMNS,
    }:
        _fail("display recovery scalar columns")
    count = len(trial_indices)
    for key in RECOVERY_INTEGER_COLUMNS:
        _array(trials.get(key), "display " + key, shape=(count,), kind="iu")
    for key in RECOVERY_BOOLEAN_COLUMNS:
        _array(trials.get(key), "display " + key, shape=(count,), kind="b")
    for key in RECOVERY_FLOAT_COLUMNS:
        _array(trials.get(key), "display " + key, shape=(count,))
    if not np.array_equal(trials["index"], trial_indices):
        _fail("display original recovery rows")
    generated = np.asarray(trials["generation_success"])
    psd_valid = np.asarray(trials["psd_success"])
    fitted = np.asarray(trials["success"])
    if np.any(psd_valid & ~generated) or np.any(fitted & ~psd_valid):
        _fail("display monotonic scientific stages")
    if np.any(np.asarray(trials["m"])[~psd_valid] != 0) or np.any(
        np.asarray(trials["m"])[psd_valid] != protocol["segments_used"]
    ):
        _fail("display PSD averaging validity")
    for key in (
        "null_log_likelihood",
        "alternative_log_likelihood",
        "lrt",
        "fitted_centroid_offset_hz",
    ):
        if np.any(np.asarray(trials[key])[~fitted] != 0):
            _fail("display invalid fit placeholders")
    if np.any(np.asarray(trials["lrt"]) < 0):
        _fail("display nonnegative likelihood improvement")
    sampled_failures = int(np.count_nonzero(~fitted))
    full_failures = display["original_failed_trials"]
    if (
        not sampled_failures
        <= full_failures
        <= protocol["total_trials"] - int(np.count_nonzero(fitted))
    ):
        _fail("display full failure count bounds")
    schedule = _schedule(protocol)
    for position, original in enumerate(trial_indices):
        role, level, index, amplitude = schedule[int(original)]
        if any(
            trials[key][position] != expected
            for key, expected in (
                ("role", role),
                ("injection_index", level),
                ("trial_index", index),
                ("qpo_rms", amplitude),
            )
        ):
            _fail("display recovery cohort schedule")
    threshold = view.get("threshold")
    if (
        not isinstance(threshold, dict)
        or threshold.get("calibration_trials") != protocol["calibration_trials"]
        or threshold.get("alpha") != protocol["alpha"]
    ):
        _fail("display calibration threshold")
    # The full distributions determine the threshold; a preview cannot
    # recompute it. Still validate its count/rank/qualification conventions.
    successes = threshold.get("successful_trials")
    if not _integer(successes) or successes > protocol["calibration_trials"]:
        _fail("display calibration validity counts")
    dummy = np.zeros(protocol["calibration_trials"])
    valid = np.arange(len(dummy)) < successes
    expected_threshold = recovery_threshold(dummy, valid, protocol["alpha"])
    if threshold.get("status") == "available":
        if not _number(threshold.get("value")) or threshold["value"] < 0:
            _fail("display finite threshold value")
        expected_threshold["value"] = threshold["value"]
    if threshold != expected_threshold:
        _fail("display finite-rank threshold conventions")
    sampled_calibration = np.asarray(trials["role"]) == 0
    known_calibration_successes = int(np.count_nonzero(fitted[sampled_calibration]))
    known_calibration_failures = int(np.count_nonzero(~fitted[sampled_calibration]))
    if (
        not known_calibration_successes
        <= threshold["successful_trials"]
        <= protocol["calibration_trials"] - known_calibration_failures
    ):
        _fail("display calibration counts contradict sampled trial validity")
    if full_failures < threshold["failed_trials"]:
        _fail("display calibration failures belong to full trials")
    valid_decisions = (
        fitted if threshold["status"] == "available" else np.zeros_like(fitted)
    )
    detections = (
        valid_decisions & (np.asarray(trials["lrt"]) > threshold["value"])
        if threshold["status"] == "available"
        else np.zeros_like(fitted)
    )
    localized = (
        (np.asarray(trials["role"]) == 2)
        & detections
        & (
            np.abs(trials["fitted_centroid_offset_hz"])
            <= protocol["localization_tolerance_hz"]
        )
    )
    if (
        not np.array_equal(trials["decision_valid"], valid_decisions)
        or not np.array_equal(trials["detected"], detections)
        or not np.array_equal(trials["localized"], localized)
    ):
        _fail("display strict detection and injected localization decisions")
    expected_status = (
        "incomplete"
        if full_failures or threshold["status"] != "available"
        else "complete"
    )
    if view.get("status") != expected_status:
        _fail("display full experiment qualification")
    metrics = view.get("metrics")
    groups = [
        (
            metrics.get("heldout_null") if isinstance(metrics, dict) else None,
            protocol["null_trials"],
        )
    ]
    injected = metrics.get("injected") if isinstance(metrics, dict) else None
    if not isinstance(injected, list) or len(injected) != len(
        protocol["injection_rms"]
    ):
        _fail("display separate injected level metrics")
    for level, (summary, amplitude) in enumerate(
        zip(injected, protocol["injection_rms"])
    ):
        if (
            not isinstance(summary, dict)
            or summary.get("injection_index") != level
            or summary.get("qpo_rms") != amplitude
        ):
            _fail("display injected level identity")
        groups.append(
            (
                {
                    key: value
                    for key, value in summary.items()
                    if key not in {"injection_index", "qpo_rms", "localized_recovery"}
                },
                protocol["injection_trials"],
            )
        )
        groups.append((summary.get("localized_recovery"), protocol["injection_trials"]))
    for summary, total in groups:
        if (
            not isinstance(summary, dict)
            or summary.get("total_trials") != total
            or not _integer(summary.get("detections"))
            or not _integer(summary.get("valid_trials"))
            or not 0 <= summary["detections"] <= summary["valid_trials"] <= total
        ):
            _fail("display evaluation counts")
        flags = np.arange(total) < summary["detections"]
        valid = np.arange(total) < summary["valid_trials"]
        if summary != summarize_recovery(flags, valid):
            _fail("display evaluation uncertainty and original denominator")
        if threshold["status"] != "available" and summary["valid_trials"] != 0:
            _fail("unavailable threshold cannot produce known evaluation decisions")

    def sampled_bounds(summary, group, decisions):
        known_valid = int(np.count_nonzero(valid_decisions[group]))
        known_unknown = int(np.count_nonzero(~valid_decisions[group]))
        known_detections = int(np.count_nonzero(decisions[group]))
        if (
            not known_valid
            <= summary["valid_trials"]
            <= summary["total_trials"] - known_unknown
        ):
            _fail("display cohort validity counts contradict sampled rows")
        if (
            not known_detections
            <= summary["detections"]
            <= summary["valid_trials"] - (known_valid - known_detections)
        ):
            _fail("display cohort detection counts contradict sampled rows")

    sampled_bounds(metrics["heldout_null"], np.asarray(trials["role"]) == 1, detections)
    evaluation_failures = metrics["heldout_null"]["unknown_trials"]
    for level, summary in enumerate(injected):
        group = (np.asarray(trials["role"]) == 2) & (
            np.asarray(trials["injection_index"]) == level
        )
        local = summary["localized_recovery"]
        if (
            any(
                local[key] != summary[key]
                for key in ("valid_trials", "unknown_trials", "total_trials")
            )
            or local["detections"] > summary["detections"]
        ):
            _fail(
                "localized recovery must be a subset of detections over the same outcomes"
            )
        sampled_bounds(summary, group, detections)
        sampled_bounds(local, group, localized)
        evaluation_failures += summary["unknown_trials"]
    if threshold["status"] == "available" and evaluation_failures != full_failures:
        _fail("display full failures disagree with held-out cohort accounting")
    if len(trial_indices) == protocol["total_trials"]:
        _validate_recovery_decisions(
            view, {key: np.asarray(value) for key, value in trials.items()}, protocol
        )
    if view.get("limitations") != RECOVERY_LIMITATIONS or not isinstance(
        view.get("warnings"), list
    ):
        _fail("display recovery scientific limitations")
    if canonical is not None:
        validate_qpo_recovery(canonical)
        _canonical_view(view, _recovery_projection_unchecked(canonical))
    return view


def qpo_recovery_table(record, *, schema_only=False):
    from .psd_assessment_math import NULL_PARAMETER_ORDER, ALTERNATIVE_PARAMETER_ORDER

    validate_qpo_recovery(record)
    stop = 0 if schema_only else len(record["trials"]["index"])
    table = Table()
    for key in RECOVERY_COLUMNS:
        table[key] = np.array(record["trials"][key][:stop], copy=True)
        table[key].unit = (
            u.ct
            if key in {"counts", "segment_totals"}
            else u.ct / u.s
            if key == "latent_rate"
            else u.Hz
            if key == "fitted_centroid_offset_hz"
            else None
            if key == "alternative_parameters"
            else u.dimensionless_unscaled
        )
    table.meta["qpo_recovery"] = _json_plain(deepcopy(_recovery_metadata(record)))
    table.meta["result_identity"] = _json_plain(simulation_identity(record))
    table.meta["parameter_columns"] = {
        "null_parameters": [
            {"name": name, "unit": ""} for name in NULL_PARAMETER_ORDER
        ],
        "alternative_parameters": [
            {
                "name": name,
                "unit": "Hz"
                if name in {"lorentzian_frequency", "lorentzian_fwhm"}
                else "",
            }
            for name in ALTERNATIVE_PARAMETER_ORDER
        ],
    }
    table.meta["trial_column_convention"] = (
        "Rows retain every original role/level/index. Counts, rates, selected PSD powers and fitted vectors are fixed-shape per-row arrays. Stage validity flags declare zero placeholders; earlier valid stages survive later failure. Alternative vector component units are declared individually in parameter_columns."
    )
    return table
