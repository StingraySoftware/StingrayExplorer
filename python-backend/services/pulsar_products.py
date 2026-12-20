"""Declarative, complete pulsar timing products and bounded display projections.

Projects retain native source arrays, including extended precision clocks.
Exports encode that source snapshot as explicit decimal strings, so a FITS or
JSON writer cannot silently round the photons before the scientific reader
sees them. Loading never starts a scientific worker or repeats a search.
"""

from copy import deepcopy
from collections import OrderedDict
from datetime import datetime, timezone
from bisect import bisect_right
import hashlib
import json
import platform
import threading
from uuid import uuid4

import astropy
from astropy import units as u
from astropy.table import Table, MaskedColumn
import numpy as np
import scipy
import stingray

from .assessment_products import _equal
from .fit_products import _text
from .pulsar_clock import clock_warnings, masked_pulsar_column
from .spin_ephemeris import validate_solution
from . import pulsar_calibration, pulsar_refinement, pulsar_arrivals
from .scientific_compatibility import stored_gti
from .simulator_products import _preflight, _json_plain

KINDS = ("pulsar_fold", "pulsar_search", "pulsar_phaseogram")
SCHEMAS = {
    kind: "stingray-explorer." + kind.replace("_", "-") + ".v1" for kind in KINDS
}
VIEW_SCHEMAS = {
    kind: schema.removesuffix(".v1") + "-view.v1" for kind, schema in SCHEMAS.items()
}
MAX_PRODUCT_BYTES = 128 * 1024**2
DISPLAY_SEARCH_POINTS = 1024
SOURCE_METADATA_FIELDS = (
    "mjdref",
    "dt",
    "timesys",
    "timeref",
    "ephem",
    "mission",
    "instr",
    "event_selection",
    "gti_selection",
    "event_lineage",
    "rmf_conversion_provenance",
    "mission_io_provenance_json",
)
_VALIDATED = OrderedDict()
_VALIDATED_LOCK = threading.Lock()


def _fail(field):
    raise ValueError(f"Invalid saved pulsar product {field}")


def claims_pulsar_product(value):
    """Recognise malformed and future claims before generic table fallback."""
    return isinstance(value, dict) and (
        str(value.get("schema", "")).startswith("stingray-explorer.pulsar-")
        or value.get("kind") in KINDS
        or isinstance(value.get("provenance"), dict)
        and value["provenance"].get("operation") in KINDS
    )


def claims_pulsar_kind(kind):
    return lambda value: (
        claims_pulsar_product(value)
        and (
            value.get("kind") == kind
            or str(value.get("schema", "")).startswith(
                "stingray-explorer." + kind.replace("_", "-")
            )
        )
    )


def _decimal(value):
    array = np.asarray(value)
    if array.ndim != 0 or array.dtype.kind not in "fiu" or not np.isfinite(array):
        _fail("finite scalar timing metadata")
    if array.dtype.kind in "iu":
        return str(int(array))
    return np.format_float_scientific(array[()], unique=True, trim="-")


def _snapshot_digest(snapshot):
    """Fingerprint numeric *values*, avoiding long-double padding bytes."""
    digest = hashlib.sha256()

    def visit(value, root=False):
        if isinstance(value, np.ndarray):
            digest.update(b"array:" + value.dtype.str.encode())
            digest.update(repr(value.shape).encode())
            if (
                value.dtype.kind in "biu"
                or value.dtype.kind == "f"
                and value.dtype.itemsize <= 8
            ):
                digest.update(np.ascontiguousarray(value).tobytes())
                return
            for scalar in value.flat:
                digest.update(
                    (b"true" if scalar else b"false") + b";"
                    if value.dtype.kind == "b"
                    else _decimal(scalar).encode() + b";"
                )
        elif isinstance(value, dict):
            digest.update(b"mapping{")
            for key in sorted(value):
                if root and key == "source_digest":
                    continue
                visit(key)
                visit(value[key])
            digest.update(b"}")
        elif isinstance(value, (list, tuple)):
            digest.update(b"list[")
            for item in value:
                visit(item)
            digest.update(b"]")
        elif isinstance(value, (float, np.floating)):
            digest.update(b"number:" + _decimal(value).encode())
        elif isinstance(value, np.generic):
            visit(value.item())
        else:
            digest.update(type(value).__name__.encode() + b":" + repr(value).encode())

    visit(snapshot, root=True)
    return digest.hexdigest()


def capture_pulsar_source_snapshot(events, identity):
    """Copy only the declared photons, GTIs and safe timing/selection metadata."""
    time = getattr(events, "time", None)
    if masked_pulsar_column(time):
        _fail("masked source photon times")
    if time is None:
        # Stingray represents an observed, valid empty EventList as time=None.
        # Its explicit GTIs still describe a real zero-photon observation.
        if stored_gti(events) is None:
            _fail("source photon times")
        time = np.empty(0, dtype=float)
    raw = np.asarray(time)
    if raw.ndim != 1 or raw.dtype.kind not in "fiu" or not np.isfinite(raw).all():
        _fail("source photon times")
    # This is the persisted input allowance, not a substitute for the kernel's
    # stricter event-by-frequency admission calculation.
    if raw.size > 1_000_000:
        _fail("source photon allocation")
    gti = stored_gti(events)
    if masked_pulsar_column(gti):
        _fail("masked source GTIs")
    if gti is not None:
        gti = np.asarray(gti)
        if gti.size > 2048 or gti.dtype.kind not in "fiu" or not np.isfinite(gti).all():
            _fail("source GTI allocation or values")
    metadata = {}
    for field in SOURCE_METADATA_FIELDS:
        if hasattr(events, field):
            value = getattr(events, field)
            if value is not None and field in {"mjdref", "dt"}:
                value = _decimal(value)
            metadata[field] = value
    snapshot = {
        "identity": identity,
        "time": raw,
        "gti": gti,
        "metadata": metadata,
    }
    # Admit references before any detached arrays or nested metadata are made.
    _preflight(snapshot)
    snapshot = deepcopy(snapshot)
    snapshot["source_digest"] = _snapshot_digest(snapshot)
    return snapshot


def validate_pulsar_source_snapshot(snapshot):
    if not isinstance(snapshot, dict) or set(snapshot) != {
        "identity",
        "time",
        "gti",
        "metadata",
        "source_digest",
    }:
        _fail("source snapshot fields")
    _preflight(snapshot)
    identity = snapshot["identity"]
    if (
        not isinstance(identity, dict)
        or set(identity) != {"name", "result_id", "backend_session_id"}
        or any(not _text(value) for value in identity.values())
    ):
        _fail("source identity")
    if masked_pulsar_column(snapshot["time"]) or masked_pulsar_column(snapshot["gti"]):
        _fail("masked source times or GTIs")
    time = np.asarray(snapshot["time"])
    if time.ndim != 1 or time.size > 1_000_000 or time.dtype.kind not in "fiu":
        _fail("source photon allocation")
    gti = snapshot["gti"]
    if gti is not None:
        gti = np.asarray(gti)
        if gti.ndim != 2 or gti.shape[1] != 2 or len(gti) > 1024:
            _fail("source GTI shape")
    if not isinstance(snapshot["metadata"], dict) or not set(
        snapshot["metadata"]
    ).issubset(SOURCE_METADATA_FIELDS):
        _fail("source metadata")
    for key in ("mjdref", "dt"):
        value = snapshot["metadata"].get(key)
        if value is not None:
            if not isinstance(value, str):
                _fail("exact decimal timing metadata")
            try:
                if not np.isfinite(np.longdouble(value)):
                    _fail("finite timing metadata")
            except (ValueError, TypeError, OverflowError):
                _fail("decimal timing metadata")
    if snapshot.get("source_digest") != _snapshot_digest(snapshot):
        _fail("source digest")
    return snapshot


def validate_pulsar_source_input(record, events, identity):
    expected = record["input_snapshot"]
    validate_pulsar_source_snapshot(expected)
    actual = capture_pulsar_source_snapshot(events, identity)
    if not _equal(actual, expected):
        _fail("available source changed under the captured identity")
    return record


def _versions():
    return {
        "python": platform.python_version(),
        "stingray": stingray.__version__,
        "numpy": np.__version__,
        "scipy": scipy.__version__,
        "astropy": astropy.__version__,
    }


def pulsar_source_warnings(snapshot, *, clock_policy="v2"):
    """Carry warnings only from the captured, declarative source provenance."""
    if clock_policy not in (None, "v1", "v2"):
        _fail("clock policy")
    found = (
        clock_warnings(snapshot["metadata"], policy=clock_policy)
        if clock_policy
        else []
    )
    pending = [snapshot.get("metadata", {})]
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            for key, child in value.items():
                if key == "warnings" and isinstance(child, list):
                    found.extend(item for item in child if isinstance(item, str))
                elif key == "warning" and isinstance(child, str):
                    found.append(child)
                elif key == "mission_io_provenance_json" and isinstance(child, str):
                    try:
                        pending.append(json.loads(child))
                    except (ValueError, TypeError):
                        pass
                elif isinstance(child, (dict, list, tuple)):
                    pending.append(child)
        elif isinstance(value, (list, tuple)):
            pending.extend(value)
    return list(dict.fromkeys(found))


QUANTIZED_EVENT_WARNING = (
    "The source declares positive event-time resolution (dt); continuous-phase "
    "Poisson chi-square probabilities are unavailable for quantized event times. "
    "Profiles and search statistics remain descriptive."
)


def _quantized_source(snapshot):
    resolution = snapshot.get("metadata", {}).get("dt")
    if resolution is None:
        return False
    try:
        value = np.longdouble(resolution)
    except (ValueError, TypeError, OverflowError):
        _fail("source time resolution")
    if not np.isfinite(value) or value < 0:
        _fail("nonnegative source time resolution")
    return bool(value > 0)


def _source_inference_policy(inference, snapshot):
    result = deepcopy(inference)
    if _quantized_source(snapshot):
        length = len(result["local_p_values"])
        result["local_p_values"] = [None] * length
        result["local_log_p_values"] = [None] * length
        result["local_probability_status"] = [
            "unavailable_quantized_event_times"
        ] * length
    return result


def _search_inference(record, settings, inference, statistics):
    if "calibration" not in settings:
        return inference
    if _quantized_source(record["input_snapshot"]):
        _fail("calibration on quantized event times")
    stored = record.get("inference")
    if not isinstance(stored, dict) or not isinstance(stored.get("calibration"), dict):
        _fail("missing calibration")
    if pulsar_calibration.WARNING not in record["warnings"]:
        _fail("calibration warnings")
    return pulsar_calibration.calibrated(
        inference,
        settings,
        np.max(statistics),
        stored["calibration"].get("maxima"),
        record["input_summary"]["selected_event_count"],
    )


def _expected_api_calls(kind, effective, selected_events):
    calls = ["stingray.pulse.pulsar.pulse_phase"]
    if selected_events >= 2:
        calls.append("stingray.pulse.pulsar.fold_events")
    if kind == "pulsar_search":
        calls.append(
            "stingray.pulse.pulsar.htest"
            if effective["method"] == "h_test"
            else "stingray.pulse.pulsar.z_n_events"
            if effective["method"] == "z2_n"
            else "stingray.pulse.pulsar.ef_profile_stat"
        )
    elif selected_events:
        calls.append("stingray.pulse.pulsar.ef_profile_stat")
    return calls


def build_pulsar_record(
    *, kind, name, backend_session_id, request_dict, math_result, source_snapshot
):
    if kind not in KINDS:
        _fail("kind")
    validate_pulsar_source_snapshot(source_snapshot)
    _preflight(math_result)
    record = deepcopy(math_result)
    effective = deepcopy(record.get("settings", {}))
    if isinstance(effective, dict) and "effective" in effective:
        effective = effective["effective"]
    record.update(
        schema=SCHEMAS[kind],
        kind=kind,
        name=name,
        result_id=str(uuid4()),
        backend_session_id=backend_session_id,
        created_at=datetime.now(timezone.utc).isoformat(),
        source_event_list=deepcopy(source_snapshot["identity"]),
        input_snapshot=deepcopy(source_snapshot),
        settings={"requested": deepcopy(request_dict), "effective": effective},
        provenance={"operation": kind, "versions": _versions(), "clock_policy": "v2"},
    )
    record["warnings"] = list(
        dict.fromkeys(
            [
                *pulsar_source_warnings(source_snapshot),
                *record.get("warnings", []),
            ]
        )
    )
    record["inference"] = _source_inference_policy(record["inference"], source_snapshot)
    if _quantized_source(source_snapshot):
        record["warnings"] = list(
            dict.fromkeys([*record["warnings"], QUANTIZED_EVENT_WARNING])
        )
        for candidate in record.get("candidates", []):
            candidate["local_p_value"] = None
            candidate["local_probability_status"] = "unavailable_quantized_event_times"
    return validate_pulsar_product(record)


def _header(record, *, view=False):
    if not isinstance(record, dict) or record.get("kind") not in KINDS:
        _fail("kind")
    kind = record["kind"]
    if record.get("schema") != (VIEW_SCHEMAS if view else SCHEMAS)[kind]:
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
            _fail("timestamp timezone")
    except ValueError:
        _fail("timestamp")
    for key in ("warnings", "limitations"):
        if not isinstance(record.get(key), list) or any(
            not isinstance(value, str) for value in record[key]
        ):
            _fail(key)
    if not record["limitations"]:
        _fail("scientific limitations")
    provenance = record.get("provenance")
    if not isinstance(provenance, dict) or provenance.get("operation") != kind:
        _fail("provenance")
    if not isinstance(provenance.get("versions"), dict) or any(
        not _text(provenance["versions"].get(key))
        for key in ("python", "stingray", "numpy", "scipy", "astropy")
    ):
        _fail("software versions")
    if "arrival_times" in record and kind != "pulsar_phaseogram":
        _fail("unexpected arrival times")
    if "refinement" in record and kind != "pulsar_search":
        _fail("unexpected refinement")
    return kind


def validate_pulsar_product(record):
    kind = _header(record)
    validate_pulsar_source_snapshot(record.get("input_snapshot"))
    if record.get("source_event_list") != record["input_snapshot"]["identity"]:
        _fail("source snapshot identity")
    settings = record.get("settings")
    if not isinstance(settings, dict) or set(settings) != {"requested", "effective"}:
        _fail("requested and effective settings")
    if not isinstance(settings["requested"], dict) or not isinstance(
        settings["effective"], dict
    ):
        _fail("settings mappings")
    request = settings["requested"]
    source = record["source_event_list"]
    if (
        request.get("event_list_name") != source["name"]
        or request.get("expected_event_list_id") != source["result_id"]
        or request.get("output_name") != record["name"]
    ):
        _fail("requested source and output identities")
    digest = _snapshot_digest(record)
    with _VALIDATED_LOCK:
        cached = digest in _VALIDATED
    if not cached:
        _validate_numerical_product(record, kind)
        with _VALIDATED_LOCK:
            _VALIDATED[digest] = True
            _VALIDATED.move_to_end(digest)
            while len(_VALIDATED) > 64:
                _VALIDATED.popitem(last=False)
    return record


def _validate_numerical_product(record, kind):
    from . import pulsar_math as math
    from models.pulsar import (
        PulsarFoldRequest,
        PulsarPhaseogramRequest,
        PulsarSearchRequest,
    )

    model = {
        "pulsar_fold": PulsarFoldRequest,
        "pulsar_search": PulsarSearchRequest,
        "pulsar_phaseogram": PulsarPhaseogramRequest,
    }[kind]
    requested = record["settings"]["requested"]
    canonical_request = model.model_validate(requested).model_dump(
        exclude={"background"}
    )
    if canonical_request != requested:
        _fail("canonical requested settings")
    controls = {
        key: value
        for key, value in requested.items()
        if key
        not in {
            "event_list_name",
            "expected_event_list_id",
            "output_name",
            "spin_ephemeris",
            "background",
        }
    }
    snapshot = record["input_snapshot"]
    validate_solution(requested, snapshot["metadata"])
    preflight = math.validate_pulsar_request(
        kind, snapshot["time"], snapshot["gti"], controls
    )
    effective = preflight["settings"]
    if (
        record["settings"]["effective"] != effective
        or record.get("input_summary") != preflight["input_summary"]
    ):
        _fail("effective timing settings or input summary")
    if record.get("algorithm") != math.algorithm(effective) or record.get(
        "limitations"
    ) != math.limitations(effective):
        _fail("algorithm and scientific limitations")
    if record.get("public_api_calls") != _expected_api_calls(
        kind, effective, preflight["input_summary"]["selected_event_count"]
    ):
        _fail("public API call record")
    data, _ = math._start(kind, snapshot["time"], snapshot["gti"], controls)
    required_warnings = [
        *pulsar_source_warnings(
            snapshot, clock_policy=record["provenance"].get("clock_policy")
        ),
        *data["warnings"],
    ]
    if _quantized_source(snapshot):
        required_warnings.append(QUANTIZED_EVENT_WARNING)
    if not set(required_warnings).issubset(record["warnings"]):
        _fail("preserved source and selection warnings")
    arrays = record.get("arrays")
    if not isinstance(arrays, dict) or not arrays:
        _fail("numerical arrays")
    nbin = effective["nbin"]

    def array(key, shape, *, integer=False, boolean=False):
        value = np.asarray(arrays.get(key))
        if (
            value.shape != shape
            or value.dtype.kind not in ("b" if boolean else "iu" if integer else "fiu")
            or not np.isfinite(value).all()
        ):
            _fail("array " + key)
        return value

    def close(actual, expected, field, *, rtol=2e-12, atol=1e-13):
        numeric = np.asarray(actual)
        if (
            numeric.dtype.kind not in "fiu"
            or not np.isfinite(numeric).all()
            or np.shape(actual) != np.shape(expected)
            or not np.allclose(actual, expected, rtol=rtol, atol=atol)
        ):
            _fail(field)

    def rates(counts, exposure, *, suffix=""):
        if np.any(counts < 0) or np.any(exposure < 0):
            _fail("nonnegative counts and absolute exposure")
        shape = counts.shape
        valid = array("valid_exposure" + suffix, shape, boolean=True)
        if not np.array_equal(valid, exposure > 0) or np.any((counts > 0) & ~valid):
            _fail("valid phase exposure")
        rate = array("rate" + suffix, shape)
        error = array("rate_error" + suffix, shape)
        # Integral-valued exposure is a valid JSON representation. Rates
        # and errors still require floating division; keep any native
        # floating exposure precision when allocating the output.
        rate_dtype = exposure.dtype if exposure.dtype.kind == "f" else np.float64
        expected_rate = np.divide(
            counts, exposure, out=np.zeros_like(exposure, dtype=rate_dtype), where=valid
        )
        expected_error = np.divide(
            np.sqrt(counts),
            exposure,
            out=np.zeros_like(exposure, dtype=rate_dtype),
            where=valid,
        )
        close(rate, expected_rate, "count/exposure rate", atol=0)
        close(error, expected_error, "Poisson descriptive error", atol=0)

    def ef_statistic(profile):
        total = profile.sum(axis=-1)
        mean = total / profile.shape[-1]
        denominator = np.expand_dims(mean, -1)
        return np.divide(
            ((profile - denominator) ** 2).sum(axis=-1),
            mean,
            out=np.zeros_like(mean, dtype=float),
            where=mean > 0,
        )

    if kind != "pulsar_search":
        phase_edges = array("phase_edges", (nbin + 1,))
        if not np.array_equal(phase_edges, np.linspace(0, 1, nbin + 1)):
            _fail("phase edges")
        close(
            array("phase_centers", (nbin,)),
            (phase_edges[:-1] + phase_edges[1:]) / 2,
            "phase centers",
            rtol=0,
            atol=0,
        )
        counts = array("counts", (nbin,), integer=True)
        exposure = array("exposure", (nbin,))
        expected_counts, expected_exposure, phases = math.pulsar_profile(
            data, effective["frequency"], nbin
        )
        if not np.array_equal(counts, expected_counts):
            _fail("folded photon histogram disagrees with source snapshot")
        close(exposure, expected_exposure, "absolute phase exposure", atol=0)
        rates(counts, exposure)
        statistic = float(ef_statistic(counts))
        close(record.get("statistic"), statistic, "raw folding statistic")
        inference = math.evaluate_pulsar_inference(
            [record["statistic"]], counts, exposure
        )
        inference = _source_inference_policy(inference, snapshot)
        if not _equal(record.get("inference"), inference):
            _fail("fold probability assumptions and values")
        if record.get("candidates") != []:
            _fail("fold candidates")
        expected_keys = {
            "phase_edges",
            "phase_centers",
            "counts",
            "exposure",
            "rate",
            "rate_error",
            "valid_exposure",
        }
        if kind == "pulsar_phaseogram":
            nt = effective["nt"]
            edges = array("time_edges", (nt + 1,))
            expected_edges = (
                math.phaseogram_time_edges(data, nt)
                if hasattr(math, "phaseogram_time_edges")
                else np.linspace(
                    data["gti_offsets"][0, 0], data["gti_offsets"][-1, 1], nt + 1
                )
            )
            if not np.array_equal(edges, expected_edges):
                _fail("phaseogram time edges")
            close(
                array("time_centers", (nt,)),
                (edges[:-1] + edges[1:]) / 2,
                "time centers",
                rtol=0,
                atol=0,
            )
            matrix = array("counts_matrix", (nt, nbin), integer=True)
            window = array("exposure_matrix", (nt, nbin))
            phases, near = math._phases(data, effective["frequency"], nbin)
            phase_index = np.minimum((phases * nbin).astype(int), nbin - 1)
            for index in np.flatnonzero(near):
                phase_index[index] = min(
                    nbin - 1,
                    int(
                        math._exact_phase(
                            data["times"][index],
                            effective["frequency"],
                            data["reference_fraction"],
                            data.get("derivatives", ()),
                        )
                        * nbin
                    ),
                )
            time_index = np.searchsorted(edges, data["time_offsets"], side="right") - 1
            edge_fractions = [math._rational(edge) for edge in edges]
            insertion = np.searchsorted(edges, data["time_offsets"])
            left = edges[np.maximum(insertion - 1, 0)]
            right = edges[np.minimum(insertion, nt)]
            distance = np.minimum(
                np.abs(data["time_offsets"] - left),
                np.abs(data["time_offsets"] - right),
            )
            near_time = distance <= 16 * np.finfo(float).eps * np.maximum(
                1, np.abs(data["time_offsets"])
            )
            for index in np.flatnonzero(near_time):
                relative = (
                    math._rational(data["times"][index]) - data["reference_fraction"]
                )
                time_index[index] = bisect_right(edge_fractions, relative) - 1
            if np.any((time_index < 0) | (time_index >= nt)):
                _fail("selected photons outside phaseogram time edges")
            expected_matrix = np.zeros_like(matrix)
            np.add.at(expected_matrix, (time_index, phase_index), 1)
            if not np.array_equal(matrix, expected_matrix):
                _fail("phaseogram photon histogram disagrees with source snapshot")
            exact_gtis = [
                (
                    math._rational(a) - data["reference_fraction"],
                    math._rational(b) - data["reference_fraction"],
                )
                for a, b in data["gti"]
            ]
            expected_window = np.zeros_like(window)
            for row, (start, stop) in enumerate(
                zip(edges[:-1], edges[1:], strict=True)
            ):
                first, last = math._rational(start), math._rational(stop)
                clipped = [
                    (max(first, a), min(last, b))
                    for a, b in exact_gtis
                    if a < last and b > first
                ]
                if clipped:
                    expected_window[row] = math._window(
                        data, effective["frequency"], nbin, clipped
                    )
            close(window, expected_window, "phaseogram cell exposure", atol=0)
            if not np.array_equal(matrix.sum(axis=0), counts):
                _fail("integrated phaseogram counts")
            close(
                window.sum(axis=0),
                exposure,
                "integrated phaseogram exposure",
                rtol=1e-10,
                atol=1e-12,
            )
            rates(matrix, window, suffix="_matrix")
            pulsar_arrivals.verify(record, matrix, window, edges, effective)
            expected_keys |= {
                "time_edges",
                "time_centers",
                "counts_matrix",
                "exposure_matrix",
                "rate_matrix",
                "rate_error_matrix",
                "valid_exposure_matrix",
            }
        if set(arrays) != expected_keys:
            _fail("fold and phaseogram array fields")
    else:
        count = effective["frequency_count"]
        frequencies = array("frequencies", (count,))
        if not np.array_equal(
            frequencies,
            np.linspace(effective["frequency_min"], effective["frequency_max"], count),
        ):
            _fail("search frequency grid")
        statistics = array("statistics", (count,))
        profiles = array("count_profiles", (count, nbin), integer=True)
        exposure = array("exposure_profiles", (count, nbin))
        uniform = array("phase_exposure_uniform", (count,), boolean=True)
        adaptive = effective["method"] == "h_test"
        harmonics = effective["nharm"] if effective["method"] != "epoch_folding" else 0
        cosine = array("harmonic_cos_sums", (count, harmonics))
        sine = array("harmonic_sin_sums", (count, harmonics))
        if set(arrays) != {
            "frequencies",
            "statistics",
            "count_profiles",
            "exposure_profiles",
            "phase_exposure_uniform",
            "harmonic_cos_sums",
            "harmonic_sin_sums",
        } | ({"selected_harmonics"} if adaptive else set()):
            _fail("search sufficient-statistic array fields")
        total = data["input_summary"]["selected_event_count"]
        if (
            not total
            or np.any(profiles < 0)
            or not np.all(profiles.sum(axis=1) == total)
            or np.any(exposure < 0)
        ):
            _fail("search count/exposure conservation")
        close(
            exposure.sum(axis=1),
            np.full(count, data["input_summary"]["observed_duration"]),
            "search exposure conservation",
            rtol=1e-10,
            atol=1e-12,
        )
        expected_uniform = np.asarray([math._uniform(row) for row in exposure])
        if not np.array_equal(uniform, expected_uniform):
            _fail("phase exposure uniformity flags")
        if harmonics:
            if np.any(np.abs(cosine) > total + 1e-9) or np.any(
                np.abs(sine) > total + 1e-9
            ):
                _fail("bounded harmonic sums")
            if adaptive:
                selected = array("selected_harmonics", (count,), integer=True)
                scores, chosen = math.harmonic_scores(cosine, sine, total)
                if not np.array_equal(selected, chosen):
                    _fail("adaptive harmonic selection")
                expected_statistics = scores.max(axis=1)
            else:
                expected_statistics = 2 / total * np.sum(cosine**2 + sine**2, axis=1)
        else:
            expected_statistics = ef_statistic(profiles)
        close(
            statistics,
            expected_statistics,
            "search sufficient-statistic relation",
            rtol=2e-11,
            atol=1e-11,
        )
        continuous = [
            math.continuous_phase_uniform(data, float(frequency))
            for frequency in frequencies
        ]
        inference = math.evaluate_pulsar_inference(
            statistics,
            profiles,
            exposure,
            effective["method"],
            effective["nharm"],
            continuous,
        )
        inference = _source_inference_policy(inference, snapshot)
        inference = _search_inference(record, effective, inference, statistics)
        if not _equal(record.get("inference"), inference):
            _fail("search local probabilities and global significance")
        maxima = [
            index
            for index in range(count)
            if (index == 0 or statistics[index] >= statistics[index - 1])
            and (index == count - 1 or statistics[index] > statistics[index + 1])
        ]
        ranked = sorted(maxima, key=lambda index: (-statistics[index], index))[:20]
        candidates = [
            {
                "rank": rank + 1,
                "index": index,
                "frequency": float(frequencies[index]),
                "statistic": float(statistics[index]),
                "local_p_value": inference["local_p_values"][index],
                "local_probability_status": inference["local_probability_status"][
                    index
                ],
            }
            for rank, index in enumerate(ranked)
        ]
        if record.get("candidates") != candidates:
            _fail("ranked sampled-grid candidates")
        _validate_refinement(record, effective, candidates)
        if effective.get("refine_peak"):
            candidate = candidates[0]
            phases, _ = math._phases(data, candidate["frequency"], nbin)
            expected = pulsar_refinement.refine(
                effective,
                data,
                candidate,
                phases,
                lambda: None,
                saved=record["refinement"],
            )
            for key, value in expected.items():
                stored = record["refinement"].get(key)
                if isinstance(value, float):
                    if stored is None or not np.isclose(
                        stored, value, rtol=2e-12, atol=0
                    ):
                        _fail("peak refinement")
                elif stored != value:
                    _fail("peak refinement")
        # This is deterministic verification of the saved sufficient statistics,
        # not a new native search or scientific worker. Verify every row once;
        # the bounded value-only cache avoids repeating this on each GET/export.
        for index in range(count):
            expected_counts, expected_exposure, phases = math.pulsar_profile(
                data, float(frequencies[index]), nbin
            )
            if not np.array_equal(profiles[index], expected_counts):
                _fail("search profile disagrees with source snapshot")
            close(exposure[index], expected_exposure, "search phase exposure", atol=0)
            if harmonics:
                expected_cosine = [
                    np.cos(2 * np.pi * harmonic * phases).sum()
                    for harmonic in range(1, harmonics + 1)
                ]
                expected_sine = [
                    np.sin(2 * np.pi * harmonic * phases).sum()
                    for harmonic in range(1, harmonics + 1)
                ]
                close(cosine[index], expected_cosine, "unbinned cosine sums")
                close(sine[index], expected_sine, "unbinned sine sums")
        if "calibration" not in effective and (
            "No calibrated searched-range false-alarm probability is supplied; oversampled grid points are not assumed independent."
            not in record["warnings"]
        ):
            _fail("searched-range significance warning")


def _validate_refinement(record, settings, candidates):
    if settings.get("refine_peak"):
        if pulsar_refinement.WARNING not in record["warnings"]:
            _fail("peak refinement warning")
        pulsar_refinement.validate_projection(
            record.get("refinement"), settings, candidates[0], record["input_summary"]
        )
    elif "refinement" in record:
        _fail("unexpected refinement")


def _projection(record):
    view = deepcopy(
        {key: value for key, value in record.items() if key != "input_snapshot"}
    )
    kind = record["kind"]
    view["schema"] = VIEW_SCHEMAS[kind]
    view["full_product_schema"] = SCHEMAS[kind]
    snapshot = record["input_snapshot"]
    view["input_snapshot"] = {
        "identity": deepcopy(snapshot["identity"]),
        "metadata": _json_plain(deepcopy(snapshot["metadata"])),
        "source_digest": snapshot["source_digest"],
        "event_count": len(snapshot["time"]),
        "gti_count": 0 if snapshot["gti"] is None else len(snapshot["gti"]),
    }
    display = {
        "export_full_product_available": True,
        "full_record_verified": True,
        "preview_only": True,
    }
    if kind == "pulsar_search":
        count = len(record["arrays"]["frequencies"])
        indices = np.unique(
            np.rint(
                np.linspace(0, count - 1, min(count, DISPLAY_SEARCH_POINTS))
            ).astype(int)
        )
        indices = np.unique(
            np.r_[indices, [row["index"] for row in record.get("candidates", [])]]
        )
        for key in (
            "count_profiles",
            "exposure_profiles",
            "harmonic_cos_sums",
            "harmonic_sin_sums",
        ):
            view["arrays"].pop(key, None)
        for key, value in view["arrays"].items():
            if isinstance(value, (list, np.ndarray)) and np.shape(value)[:1] == (
                count,
            ):
                view["arrays"][key] = np.asarray(value)[indices]
        for key in ("local_p_values", "local_log_p_values", "local_probability_status"):
            view["inference"][key] = [
                record["inference"][key][index] for index in indices
            ]
        display.update(
            original_frequency_count=count,
            frequency_indices=indices,
            displayed_frequency_count=len(indices),
            sampling="evenly_spaced_original_indices_plus_candidates",
        )
    else:
        values = (
            record["arrays"]["counts_matrix"]
            if kind == "pulsar_phaseogram"
            else record["arrays"]["counts"]
        )
        display.update(
            original_shape=list(np.shape(values)),
            displayed_shape=list(np.shape(values)),
            sampling="all_original_cells",
        )
    view["display"] = display
    return _json_plain(view)


def build_pulsar_view(record):
    validate_pulsar_product(record)
    return _projection(record)


def validate_pulsar_view(view, canonical=None):
    kind = _header(view, view=True)
    if view.get("full_product_schema") != SCHEMAS[kind]:
        _fail("full-product schema")
    display = view.get("display")
    if (
        not isinstance(display, dict)
        or any(
            not isinstance(display.get(key), bool)
            for key in (
                "export_full_product_available",
                "full_record_verified",
                "preview_only",
            )
        )
        or display.get("preview_only") is not True
    ):
        _fail("bounded display authority")
    if canonical is not None:
        validate_pulsar_product(canonical)
        expected = _projection(canonical)
        candidate = deepcopy(view)
        for key in ("export_full_product_available", "full_record_verified"):
            candidate["display"][key] = True
        if candidate != expected:
            _fail("display disagrees with full numerical record")
    else:
        snapshot = view.get("input_snapshot")
        if not isinstance(snapshot, dict) or "time" in snapshot or "gti" in snapshot:
            _fail("bounded source snapshot")
        if snapshot.get("identity") != view.get("source_event_list"):
            _fail("display source identity")
    _validate_view_structure(view)
    return view


def _validate_view_structure(view):
    """Check historical previews even when no full backend product is present."""
    from . import pulsar_math as math
    from models.pulsar import (
        PulsarFoldRequest,
        PulsarPhaseogramRequest,
        PulsarSearchRequest,
    )

    kind = view["kind"]
    source = view.get("source_event_list")
    if (
        not isinstance(source, dict)
        or set(source) != {"name", "result_id", "backend_session_id"}
        or any(not _text(value) for value in source.values())
    ):
        _fail("display source identity")
    settings = view.get("settings")
    if not isinstance(settings, dict) or set(settings) != {"requested", "effective"}:
        _fail("display settings")
    request = settings["requested"]
    model = {
        "pulsar_fold": PulsarFoldRequest,
        "pulsar_search": PulsarSearchRequest,
        "pulsar_phaseogram": PulsarPhaseogramRequest,
    }[kind]
    if model.model_validate(request).model_dump(exclude={"background"}) != request:
        _fail("display canonical request")
    if (
        request.get("event_list_name") != source["name"]
        or request.get("expected_event_list_id") != source["result_id"]
        or request.get("output_name") != view["name"]
    ):
        _fail("display requested identities")
    snapshot = view.get("input_snapshot")
    if (
        not isinstance(snapshot, dict)
        or set(snapshot)
        != {"identity", "metadata", "source_digest", "event_count", "gti_count"}
        or snapshot["identity"] != source
    ):
        _fail("display bounded source snapshot")
    for key, low, high in (("event_count", 0, 1_000_000), ("gti_count", 1, 1024)):
        if (
            not isinstance(snapshot[key], int)
            or isinstance(snapshot[key], bool)
            or not low <= snapshot[key] <= high
        ):
            _fail("display source counts")
    if (
        not isinstance(snapshot["source_digest"], str)
        or len(snapshot["source_digest"]) != 64
        or any(
            character not in "0123456789abcdef"
            for character in snapshot["source_digest"]
        )
    ):
        _fail("display source digest")
    metadata = snapshot["metadata"]
    if not isinstance(metadata, dict) or not set(metadata).issubset(
        SOURCE_METADATA_FIELDS
    ):
        _fail("display source metadata")
    for key in ("mjdref", "dt"):
        value = metadata.get(key)
        if value is not None and (
            not isinstance(value, str) or not np.isfinite(np.longdouble(value))
        ):
            _fail("display exact source clock metadata")
    summary = view.get("input_summary")
    required_summary = {
        "input_event_count",
        "selected_event_count",
        "excluded_event_count",
        "gti_count",
        "input_gti_count",
        "gti_convention",
        "reference_time",
        "observed_duration",
        "elapsed_duration",
        "input_sorted",
    }
    if not isinstance(summary, dict) or set(summary) != required_summary:
        _fail("display input summary")
    for key in (
        "input_event_count",
        "selected_event_count",
        "excluded_event_count",
        "gti_count",
        "input_gti_count",
    ):
        if (
            not isinstance(summary[key], int)
            or isinstance(summary[key], bool)
            or summary[key] < 0
        ):
            _fail("display input counts")
    if (
        summary["input_event_count"] != snapshot["event_count"]
        or summary["input_event_count"]
        != summary["selected_event_count"] + summary["excluded_event_count"]
        or summary["input_gti_count"] != snapshot["gti_count"]
        or not 1 <= summary["gti_count"] <= summary["input_gti_count"]
        or summary["gti_convention"] != "[start, stop)"
        or not isinstance(summary["input_sorted"], bool)
    ):
        _fail("display input accounting")
    if not all(
        isinstance(summary[key], (int, float))
        and not isinstance(summary[key], bool)
        and np.isfinite(summary[key])
        and summary[key] > 0
        for key in ("observed_duration", "elapsed_duration")
    ) or summary["observed_duration"] > summary["elapsed_duration"] * (1 + 1e-12):
        _fail("display observing exposure")
    controls = {
        key: value
        for key, value in request.items()
        if key
        not in {
            "event_list_name",
            "expected_event_list_id",
            "output_name",
            "spin_ephemeris",
            "background",
        }
    }
    validate_solution(request, metadata)
    expected_settings = math.validate_pulsar_settings(
        kind, controls, snapshot["event_count"], snapshot["gti_count"]
    )
    expected_settings["reference_time"] = math._epoch(summary["reference_time"])
    if (
        controls.get("reference_time") is not None
        and math._epoch(controls["reference_time"])
        != expected_settings["reference_time"]
    ):
        _fail("display reference epoch")
    if (
        settings["effective"] != expected_settings
        or view.get("algorithm") != math.algorithm(expected_settings)
        or view.get("limitations") != math.limitations(expected_settings)
    ):
        _fail("display effective settings and algorithm")
    if view.get("public_api_calls") != _expected_api_calls(
        kind, expected_settings, summary["selected_event_count"]
    ):
        _fail("display public API call record")
    if not set(
        pulsar_source_warnings(
            snapshot, clock_policy=view["provenance"].get("clock_policy")
        )
    ).issubset(view["warnings"]):
        _fail("display preserved source warnings")
    if _quantized_source(snapshot) and QUANTIZED_EVENT_WARNING not in view["warnings"]:
        _fail("display quantized clock warning")
    arrays = view.get("arrays")
    if not isinstance(arrays, dict):
        _fail("display numerical arrays")
    nbin = expected_settings["nbin"]
    total = summary["selected_event_count"]
    display = view["display"]

    def array(key, shape, *, integer=False, boolean=False):
        value = np.asarray(arrays.get(key))
        if (
            value.shape != shape
            or value.dtype.kind not in ("b" if boolean else "iu" if integer else "fiu")
            or not np.isfinite(value).all()
        ):
            _fail("display array " + key)
        return value

    def close(actual, expected, label, *, rtol=2e-12, atol=1e-13):
        numeric = np.asarray(actual)
        if (
            numeric.dtype.kind not in "fiu"
            or not np.isfinite(numeric).all()
            or np.shape(actual) != np.shape(expected)
            or not np.allclose(actual, expected, rtol=rtol, atol=atol)
        ):
            _fail("display " + label)

    def rates(counts, exposure, suffix=""):
        valid = array("valid_exposure" + suffix, counts.shape, boolean=True)
        if (
            np.any(counts < 0)
            or np.any(exposure < 0)
            or not np.array_equal(valid, exposure > 0)
            or np.any((counts > 0) & ~valid)
        ):
            _fail("display count/exposure validity")
        # The renderer serializes whole-second exposures as integer tokens.
        rate_dtype = exposure.dtype if exposure.dtype.kind == "f" else np.float64
        close(
            array("rate" + suffix, counts.shape),
            np.divide(
                counts,
                exposure,
                out=np.zeros_like(exposure, dtype=rate_dtype),
                where=valid,
            ),
            "rate",
            atol=0,
        )
        close(
            array("rate_error" + suffix, counts.shape),
            np.divide(
                np.sqrt(counts),
                exposure,
                out=np.zeros_like(exposure, dtype=rate_dtype),
                where=valid,
            ),
            "descriptive error",
            atol=0,
        )

    if kind != "pulsar_search":
        edges = array("phase_edges", (nbin + 1,))
        if not np.array_equal(edges, np.linspace(0, 1, nbin + 1)):
            _fail("display phase edges")
        close(
            array("phase_centers", (nbin,)),
            (edges[:-1] + edges[1:]) / 2,
            "phase centers",
            rtol=0,
            atol=0,
        )
        counts = array("counts", (nbin,), integer=True)
        exposure = array("exposure", (nbin,))
        if counts.sum() != total:
            _fail("display photon conservation")
        close(
            exposure.sum(),
            summary["observed_duration"],
            "exposure conservation",
            rtol=1e-10,
            atol=1e-12,
        )
        rates(counts, exposure)
        statistic = (
            float(np.sum((counts - total / nbin) ** 2) / (total / nbin))
            if total
            else 0.0
        )
        close(view.get("statistic"), statistic, "raw fold statistic")
        expected_inference = _source_inference_policy(
            math.evaluate_pulsar_inference([view["statistic"]], counts, exposure),
            snapshot,
        )
        if view.get("inference") != expected_inference or view.get("candidates") != []:
            _fail("display fold inference")
        shape = [nbin]
        if kind == "pulsar_phaseogram":
            nt = expected_settings["nt"]
            time_edges = array("time_edges", (nt + 1,))
            if not np.all(np.diff(time_edges) > 0):
                _fail("display time edges")
            close(
                array("time_centers", (nt,)),
                (time_edges[:-1] + time_edges[1:]) / 2,
                "time centers",
                rtol=0,
                atol=0,
            )
            matrix = array("counts_matrix", (nt, nbin), integer=True)
            window = array("exposure_matrix", (nt, nbin))
            if not np.array_equal(matrix.sum(axis=0), counts):
                _fail("display integrated phaseogram counts")
            close(
                window.sum(axis=0),
                exposure,
                "integrated phaseogram exposure",
                rtol=1e-10,
                atol=1e-12,
            )
            rates(matrix, window, "_matrix")
            pulsar_arrivals.verify(view, matrix, window, time_edges, expected_settings)
            shape = [nt, nbin]
        if (
            display.get("original_shape") != shape
            or display.get("displayed_shape") != shape
            or display.get("sampling") != "all_original_cells"
        ):
            _fail("display cell shape")
    else:
        count = expected_settings["frequency_count"]
        candidates = view.get("candidates")
        if not isinstance(candidates, list) or not 1 <= len(candidates) <= 20:
            _fail("display candidates")
        candidate_indices = []
        for rank, row in enumerate(candidates, start=1):
            if (
                not isinstance(row, dict)
                or set(row)
                != {
                    "rank",
                    "index",
                    "frequency",
                    "statistic",
                    "local_p_value",
                    "local_probability_status",
                }
                or row["rank"] != rank
                or not isinstance(row["index"], int)
                or isinstance(row["index"], bool)
                or not 0 <= row["index"] < count
            ):
                _fail("display candidate rows")
            candidate_indices.append(row["index"])
        _validate_refinement(view, expected_settings, candidates)
        if len(set(candidate_indices)) != len(candidate_indices):
            _fail("display duplicate candidates")
        indices = np.asarray(display.get("frequency_indices"))
        expected_indices = np.unique(
            np.r_[
                np.rint(
                    np.linspace(0, count - 1, min(count, DISPLAY_SEARCH_POINTS))
                ).astype(int),
                candidate_indices,
            ]
        )
        if (
            indices.dtype.kind not in "iu"
            or not np.array_equal(indices, expected_indices)
            or display.get("original_frequency_count") != count
            or display.get("displayed_frequency_count") != len(indices)
            or display.get("sampling")
            != "evenly_spaced_original_indices_plus_candidates"
        ):
            _fail("display frequency index mapping")
        keys = {"frequencies", "statistics", "phase_exposure_uniform"}
        if expected_settings["method"] == "h_test":
            keys.add("selected_harmonics")
            orders = array("selected_harmonics", (len(indices),), integer=True)
            if np.any((orders < 1) | (orders > expected_settings["nharm"])):
                _fail("display adaptive harmonic order")
        if set(arrays) != keys:
            _fail("display excludes full search sufficient-statistic arrays")
        frequencies = array("frequencies", (len(indices),))
        expected_grid = np.linspace(
            expected_settings["frequency_min"],
            expected_settings["frequency_max"],
            count,
        )
        if not np.array_equal(frequencies, expected_grid[indices]):
            _fail("display frequency grid")
        statistics = array("statistics", (len(indices),))
        uniform = array("phase_exposure_uniform", (len(indices),), boolean=True)
        if np.any(statistics < 0) or not total:
            _fail("display search statistics")
        inference = view.get("inference")
        if not isinstance(inference, dict):
            _fail("display inference")
        keys = ("local_p_values", "local_log_p_values", "local_probability_status")
        if any(
            not isinstance(inference.get(key), list)
            or len(inference[key]) != len(indices)
            for key in keys
        ):
            _fail("display local probability arrays")
        expected = math._inference(
            inference[keys[0]],
            inference[keys[1]],
            inference[keys[2]],
            expected_settings["method"],
        )
        if inference != _search_inference(
            view, expected_settings, expected, statistics
        ):
            _fail("display global significance")
        method = expected_settings["method"]
        degrees = (
            nbin - 1 if method == "epoch_folding" else 2 * expected_settings["nharm"]
        )
        for offset, statistic in enumerate(statistics):
            status = inference[keys[2]][offset]
            probability, logp = inference[keys[0]][offset], inference[keys[1]][offset]
            if _quantized_source(snapshot):
                if (
                    probability is not None
                    or logp is not None
                    or status != "unavailable_quantized_event_times"
                ):
                    _fail("display quantized-clock inference")
            elif method == "h_test":
                if (
                    status != "unavailable_adaptive_harmonics"
                    or probability is not None
                    or logp is not None
                ):
                    _fail("display unsupported adaptive-harmonic reference")
            elif status == "asymptotic_uniform_poisson_reference":
                if (
                    not uniform[offset]
                    or (method == "epoch_folding" and total / nbin < 10)
                    or (method == "z2_n" and total < 50)
                ):
                    _fail("display unsupported local reference")
                expected_log = math.chi_square_log_survival(float(statistic), degrees)
                from scipy.stats import chi2

                close(
                    probability,
                    float(chi2.sf(statistic, degrees)),
                    "local probability",
                    atol=0,
                )
                close(logp, expected_log, "local log probability", atol=1e-12)
            elif status in {
                "unavailable_nonuniform_phase_exposure",
                "unavailable_sparse_asymptotic_reference",
                "unavailable_no_photons",
            }:
                if (
                    probability is not None
                    or logp is not None
                    or status == "unavailable_no_photons"
                ):
                    _fail("display withheld local probability")
                if (
                    status == "unavailable_nonuniform_phase_exposure"
                    and method == "epoch_folding"
                    and uniform[offset]
                ):
                    _fail("display nonuniform exposure status")
                if status == "unavailable_sparse_asymptotic_reference" and (
                    (method == "epoch_folding" and total / nbin >= 10)
                    or (method == "z2_n" and total >= 50)
                ):
                    _fail("display sparse reference status")
            else:
                _fail("display local probability status")
        position = {int(index): offset for offset, index in enumerate(indices)}
        for row in candidates:
            offset = position[row["index"]]
            if (
                row["frequency"] != float(frequencies[offset])
                or row["statistic"] != float(statistics[offset])
                or row["local_p_value"] != inference[keys[0]][offset]
                or row["local_probability_status"] != inference[keys[2]][offset]
            ):
                _fail("display candidate values")
        if any(
            candidates[index]["statistic"] < candidates[index + 1]["statistic"]
            for index in range(len(candidates) - 1)
        ):
            _fail("display candidate ordering")


def pulsar_identity(record):
    validate_pulsar_product(record)
    return deepcopy(
        {
            key: record[key]
            for key in (
                "schema",
                "kind",
                "result_id",
                "backend_session_id",
                "created_at",
                "source_event_list",
                "settings",
                "warnings",
                "provenance",
            )
        }
    )


def _export_snapshot(snapshot):
    copied = deepcopy(snapshot)
    for key in ("time", "gti"):
        value = copied[key]
        if value is not None:
            array = np.asarray(value)
            copied[key] = {
                "encoding": "exact-decimal-numeric-array.v1",
                "dtype": array.dtype.str,
                "shape": list(array.shape),
                "decimal": [_decimal(value) for value in array.flat],
            }
    return _json_plain(copied)


def pulsar_table(record, *, schema_only=False):
    validate_pulsar_product(record)
    arrays = record["arrays"]
    table = Table()
    kind = record["kind"]
    if kind == "pulsar_search":
        row_keys = (
            "frequencies",
            "statistics",
            "count_profiles",
            "exposure_profiles",
            "phase_exposure_uniform",
        )
        if "selected_harmonics" in arrays:
            row_keys += ("selected_harmonics",)
        if np.shape(arrays["harmonic_cos_sums"])[1]:
            row_keys += ("harmonic_cos_sums", "harmonic_sin_sums")
        rows = len(arrays["frequencies"])
    elif kind == "pulsar_fold":
        row_keys = (
            "phase_centers",
            "counts",
            "exposure",
            "rate",
            "rate_error",
            "valid_exposure",
        )
        rows = len(arrays["counts"])
    else:
        row_keys = (
            "time_centers",
            "counts_matrix",
            "exposure_matrix",
            "rate_matrix",
            "rate_error_matrix",
            "valid_exposure_matrix",
        )
        rows = np.shape(arrays["counts_matrix"])[0]
    stop = 0 if schema_only else rows
    table["index"] = np.arange(stop, dtype=np.int64)
    for key in row_keys:
        value = arrays[key]
        if value is not None:
            value = np.array(value[:stop], copy=True)
            if value.dtype.kind == "b":
                value = value.astype(np.uint8)
            if key in {"rate", "rate_error", "rate_matrix", "rate_error_matrix"}:
                valid_key = (
                    "valid_exposure_matrix"
                    if key.endswith("_matrix")
                    else "valid_exposure"
                )
                value = MaskedColumn(value, mask=~np.asarray(arrays[valid_key][:stop]))
            table[key] = value
            table[key].unit = (
                u.Hz
                if key == "frequencies"
                else u.ct
                if key in {"counts", "counts_matrix", "count_profiles"}
                else u.s
                if key
                in {"time_centers", "exposure", "exposure_matrix", "exposure_profiles"}
                else u.ct / u.s
                if key in {"rate", "rate_error", "rate_matrix", "rate_error_matrix"}
                else u.dimensionless_unscaled
            )
    if "arrival_times" in record:
        arrivals = record["arrival_times"][:stop]
        for field in ("time_offset", "time_error", "phase", "phase_error", "cycle"):
            key = "toa_" + field
            table[key] = MaskedColumn(
                [row.get(field, 0) for row in arrivals],
                mask=[field not in row for row in arrivals],
                dtype=float,
            )
            table[key].unit = (
                u.s if field.startswith("time_") else u.dimensionless_unscaled
            )
    for key in ("local_p_values", "local_log_p_values"):
        probabilities = record["inference"][key]
        if kind == "pulsar_search":
            table[key] = MaskedColumn(
                [0.0 if value is None else value for value in probabilities[:stop]],
                mask=[value is None for value in probabilities[:stop]],
                dtype=float,
            )
            table[key].unit = u.dimensionless_unscaled
    metadata = deepcopy(
        {key: value for key, value in record.items() if key != "arrays"}
    )
    metadata["input_snapshot"] = _export_snapshot(record["input_snapshot"])
    metadata["axes_and_auxiliary_arrays"] = {
        key: value for key, value in arrays.items() if key not in row_keys
    }
    table.meta["pulsar_product"] = _json_plain(metadata)
    table.meta["result_identity"] = _json_plain(pulsar_identity(record))
    table.meta["schema"] = record["schema"]
    table.meta["column_convention"] = (
        "All original scientific rows and multidimensional cells are retained. valid_exposure marks cells with exposure; unavailable rate values are explicit masks. Complete native photon times and GTIs use exact decimal strings in pulsar_product.input_snapshot."
    )
    return table
