"""Versioned, non-executable, self-contained analysis session persistence."""

import base64
import copy
import io
import math
import json
import zipfile
from datetime import datetime, timezone
from numbers import Real

from astropy import units as u
from astropy.io import fits
from astropy.io.fits.header import _HeaderCommentaryCards
from astropy.table import Column, MaskedColumn
from astropy.utils.masked import Masked
import numpy as np
import stingray
from stingray import EventList, Lightcurve, DynamicalPowerspectrum

from .base_service import BaseService
from .project_compatibility import (
    checked_version,
    compatibility,
    migrate_defaults,
    pack_history,
    unpack_history,
)
from .result_registry import project_classes
from .secure_publication import open_secure_publication
from .utility_helpers import open_verified_read_grant

SCHEMA = "stingray-explorer.project.v1"
MAX_BYTES = 128 * 1024**2
# The registry names every class the codec may rebuild; their saved names
# (and so the project format) are unchanged by registration.
CLASSES = project_classes()
GROUPS = ("event_data", "lightcurve_data", "spectrum_data", "analysis_results")


def _project_unit(label):
    if not isinstance(label, str) or len(label) > 256:
        raise ValueError("Invalid project unit")
    unit = u.Unit(label, parse_strict="raise")
    if unit.to_string() != label:
        raise ValueError("Project unit is not in canonical form")
    return unit


def _unit_array(value, child):
    """Keep the numeric storage separate from its Astropy interpretation."""
    unit = value.unit.to_string()
    if _project_unit(unit) != value.unit:
        raise ValueError("Cannot preserve the scientific unit in this project")
    raw = np.asarray(value)
    if isinstance(value, Masked) or np.ma.isMaskedArray(value):
        raw = np.ma.array(
            raw,
            mask=value.mask,
            fill_value=getattr(value, "fill_value", None),
            copy=False,
        )
    column = isinstance(value, Column)
    return {
        "$unit_array": child(raw),
        "unit": unit,
        "kind": "column" if column else "quantity",
        "name": value.name if column else None,
    }


def _restore_unit_array(record, child):
    # Only the two supported array interfaces may be reconstructed. Never
    # select a class or a callable supplied by a project.
    unit = _project_unit(record["unit"])
    name = record["name"]
    raw = child(record["$unit_array"])
    if type(raw) not in (np.ndarray, np.ma.MaskedArray):
        raise ValueError("Invalid project unit array")
    masked = np.ma.isMaskedArray(raw)
    if record["kind"] == "column" and (name is None or isinstance(name, str)):
        if masked:
            return MaskedColumn(
                raw, unit=unit, name=name, copy=False, fill_value=raw.fill_value
            )
        return Column(raw, unit=unit, name=name, copy=False)
    if record["kind"] != "quantity" or name is not None or raw.dtype.kind not in "iufc":
        raise ValueError("Invalid project quantity")
    values = u.Quantity(np.asarray(raw), unit=unit, dtype=None, copy=False)
    return Masked(values, mask=raw.mask, copy=False) if masked else values


def encode(value, depth=0, budget=None, arrays=None):
    if depth > 40:
        raise ValueError("Project nesting exceeds the supported limit")
    if budget is None:
        budget = [0]
    budget[0] += (
        value.nbytes
        if isinstance(value, (np.ndarray, np.generic))
        else len(value)
        if isinstance(value, str)
        else 16
    )
    if arrays is None and budget[0] > MAX_BYTES:
        raise ValueError("Project exceeds the allocation limit")

    def child(item):
        return encode(item, depth + 1, budget, arrays)

    if isinstance(value, _HeaderCommentaryCards):
        return child(list(value))
    if isinstance(value, fits.Header):
        return {"$fits_header": value.tostring(sep="\n", endcard=False, padding=False)}
    if isinstance(value, (u.Quantity, Column)) and value.unit is not None:
        return _unit_array(value, child)
    if isinstance(value, Masked):
        # Astropy's MaskedNDArray is not a numpy.ma.MaskedArray. Passing it
        # directly to the ordinary array writer discards the rejection mask.
        # Reuse the existing masked-array record so older readers retain it.
        value = np.ma.array(value.unmasked, mask=value.mask, copy=False)
    if np.ma.isMaskedArray(value):
        return {
            "$masked": child(value.data),
            "mask": child(np.ma.getmaskarray(value)),
            "fill": child(value.fill_value),
        }
    if isinstance(value, (np.ndarray, np.generic)):
        if arrays is not None:
            return arrays(value)
        array = np.asarray(value)
        if array.dtype.hasobject or array.nbytes > MAX_BYTES:
            raise ValueError("Unsupported or oversized project array")
        stream = io.BytesIO()
        np.save(stream, array, allow_pickle=False)
        return {
            "$array": base64.b64encode(stream.getvalue()).decode("ascii"),
            "scalar": isinstance(value, np.generic),
        }
    if type(value).__name__ in CLASSES and type(value) is CLASSES[type(value).__name__]:
        attributes = vars(value)
        if isinstance(value, EventList) and callable(
            attributes.get("_mission_specific_processing")
        ):
            # Stingray's FITS reader attaches its own decoder to RXTE events.
            # The stored columns have already been decoded. Never serialize or
            # reapply that function, and never drop other callable attributes.
            from stingray.io import mission_specific_event_interpretation

            mission = attributes.get("mission")
            if isinstance(mission, str) and attributes[
                "_mission_specific_processing"
            ] is mission_specific_event_interpretation(mission):
                attributes = attributes.copy()
                del attributes["_mission_specific_processing"]
        return {"$object": type(value).__name__, "attributes": child(attributes)}
    if isinstance(value, dict):
        if not all(isinstance(key, str) for key in value):
            raise ValueError("Project mappings require string keys")
        return {
            "$dict": {
                key: child(item)
                for key, item in value.items()
                if not any(
                    word in key.lower()
                    for word in ("grant", "secret", "credential", "password", "token")
                )
            }
        }
    if isinstance(value, tuple):
        return {"$tuple": [child(item) for item in value]}
    if isinstance(value, list):
        return [child(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return {"$float": str(value)}
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, complex):
        return {"$complex": [value.real, value.imag]}
    raise ValueError(f"Unsupported project value: {type(value).__name__}")


def decode(value, depth=0, arrays=None):
    if depth > 40:
        raise ValueError("Project nesting exceeds the supported limit")

    def child(item):
        return decode(item, depth + 1, arrays)

    if isinstance(value, list):
        return [child(item) for item in value]
    if not isinstance(value, dict):
        return value
    if "$fits_header" in value and len(value) == 1:
        return fits.Header.fromstring(value["$fits_header"], sep="\n")
    if set(value) == {"$unit_array", "unit", "kind", "name"}:
        return _restore_unit_array(value, child)
    if "$masked" in value and set(value) == {"$masked", "mask", "fill"}:
        return np.ma.array(
            child(value["$masked"]),
            mask=child(value["mask"]),
            fill_value=child(value["fill"]),
        )
    if "$tuple" in value and len(value) == 1:
        return tuple(child(item) for item in value["$tuple"])
    if "$array_file" in value:
        if arrays is None:
            raise ValueError("External array outside a project archive")
        return arrays(value)
    if "$array" in value:
        if set(value) != {"$array", "scalar"} or not isinstance(value["scalar"], bool):
            raise ValueError("Invalid project array record")
        raw = base64.b64decode(value["$array"], validate=True)
        # Read and validate the header before allocating an array from untrusted dimensions.
        stream = io.BytesIO(raw)
        version = np.lib.format.read_magic(stream)
        if version == (1, 0):
            shape, _, dtype = np.lib.format.read_array_header_1_0(stream)
        elif version == (2, 0):
            shape, _, dtype = np.lib.format.read_array_header_2_0(stream)
        else:
            raise ValueError("Unsupported array encoding")

        size = math.prod(shape) * dtype.itemsize
        if dtype.hasobject or size > MAX_BYTES or size != len(raw) - stream.tell():
            raise ValueError("Invalid or oversized project array")
        array = np.load(io.BytesIO(raw), allow_pickle=False)
        return array[()] if value.get("scalar") else array
    if "$dict" in value and len(value) == 1:
        return {key: child(item) for key, item in value["$dict"].items()}
    if (
        "$float" in value
        and len(value) == 1
        and value["$float"] in {"nan", "inf", "-inf"}
    ):
        return float(value["$float"])
    if "$complex" in value and len(value) == 1:
        return complex(*value["$complex"])
    if "$object" in value and set(value) == {"$object", "attributes"}:
        cls = CLASSES.get(value["$object"])
        if cls is None:
            raise ValueError("Unsupported scientific object class")
        attributes = child(value["attributes"])
        if not isinstance(attributes, dict) or any(
            key.startswith("__") for key in attributes
        ):
            raise ValueError("Invalid scientific attributes")
        obj = cls.__new__(cls)
        vars(obj).update(attributes)
        return obj
    raise ValueError("Invalid project value encoding")


def validate_workspace(workspace):
    if workspace is not None:
        if (
            not isinstance(workspace, dict)
            or workspace.get("version") != 1
            or not isinstance(workspace.get("fields"), dict)
        ):
            raise ValueError("Unsupported workspace session")
        if "path" in workspace and (
            not isinstance(workspace["path"], str)
            or not workspace["path"].startswith("/")
            or workspace["path"].startswith("//")
        ):
            raise ValueError("Invalid workspace route")
        preferences = workspace.get("preferences", {})
        if (
            not isinstance(preferences, dict)
            or set(preferences) - {"logPanelOpen", "rightToolbarCollapsed"}
            or any(not isinstance(value, bool) for value in preferences.values())
        ):
            raise ValueError("Invalid workspace preferences")
        json.dumps(workspace, allow_nan=False)


def _validate_dashboard(renderer):
    record = renderer.get("QuickLook dashboard")
    if record is None:
        return
    from models.dashboard import DashboardReport

    report = DashboardReport.model_validate(record["result"])
    identity = record.get("resultIdentity") or {}
    if identity.get("resultId") != report.result_id or identity.get(
        "backendSessionId"
    ) != report.backend_session_id:
        raise ValueError("Dashboard identity differs from its saved report")


def validate_renderer_records(renderer):
    """Match renderer restoration checks before publishing any saved objects.

    Original projects can omit wrapper metadata: the renderer supplies those
    defaults without rewriting saved records. Explicitly malformed values are
    different from absent legacy fields and must reject the complete import.
    Reserved diagnostic records have an additional parent-bound schema.
    """
    if not isinstance(renderer, dict):
        raise ValueError("Invalid saved analysis records")
    _validate_renderer_fits(renderer)
    _validate_dashboard(renderer)
    json.dumps(renderer, allow_nan=False)
    for key, record in renderer.items():
        if not isinstance(record, dict) or "result" not in record:
            raise ValueError("Invalid saved analysis records")
        if (
            not isinstance(record.get("resultInputs"), (dict, type(None)))
            or not isinstance(record.get("warnings", []), list)
            or any(
                not isinstance(warning, str) for warning in record.get("warnings", [])
            )
            or not isinstance(record.get("stale", False), bool)
        ):
            raise ValueError("Invalid saved analysis metadata")
        identity = record.get("resultIdentity")
        if identity is not None:
            if not isinstance(identity, dict):
                raise ValueError("Invalid saved analysis identity")
            for field in ("resultId", "backendSessionId"):
                if identity.get(field) is not None and not isinstance(
                    identity[field], str
                ):
                    raise ValueError("Invalid saved analysis identity")
            generation = identity.get("backendGeneration")
            if generation is not None and (
                isinstance(generation, bool)
                or not isinstance(generation, (int, float))
                or not 0 <= generation <= 2**53 - 1
                or int(generation) != generation
            ):
                raise ValueError("Invalid saved analysis identity")
            if "completedAt" in identity and not isinstance(
                identity["completedAt"], str
            ):
                raise ValueError("Invalid saved analysis identity")

        if not key.startswith("__diagnostic__:"):
            continue
        result = record["result"]
        if not isinstance(result, dict):
            raise ValueError("Invalid saved diagnostic record")
        kinds = {
            "white-noise",
            "band-rms",
            "significance",
            "modulation-upper-limit",
        }
        data = result.get("data")
        if (
            result.get("schema") != "stingray-explorer.diagnostic.v1"
            or not isinstance(result.get("workspaceKey"), str)
            or not isinstance(result.get("parentName"), str)
            or not isinstance(result.get("parentResultId"), str)
            or not result["parentResultId"]
            or not isinstance(result.get("kind"), str)
            or result["kind"] not in kinds
            or not isinstance(result.get("inputs"), dict)
            or not isinstance(result.get("completedAt"), str)
            or not isinstance(data, dict)
            or data.get("name") != result["parentName"]
            or data.get("result_id") != result["parentResultId"]
            or not isinstance(record.get("warnings"), list)
        ):
            raise ValueError("Invalid saved diagnostic record")
        # JSON.stringify uses compact non-ASCII JSON and escapes unpaired
        # UTF-16 surrogates. Match that exact reserved-key contract so a key
        # the renderer would reject cannot partially import backend state.
        expected_key = "__diagnostic__:" + json.dumps(
            [
                result["workspaceKey"],
                result["kind"],
                result["parentName"],
                result["parentResultId"],
            ],
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8", errors="backslashreplace").decode("utf-8")
        if key != expected_key:
            raise ValueError("Invalid saved diagnostic record")


def _validate_renderer_fits(renderer):
    """Reject malformed fit projections before saving or publishing any state."""
    from .fit_products import claims_psd_fit, validate_psd_fit

    if not isinstance(renderer, dict):
        raise ValueError("Invalid saved analysis records")
    for wrapper in renderer.values():
        if not isinstance(wrapper, dict):
            continue
        result = wrapper.get("result")
        if not claims_psd_fit(result):
            continue
        validate_psd_fit(result, projection=True)
        identity = wrapper.get("resultIdentity")
        if identity is not None:
            if not isinstance(identity, dict) or any(
                identity.get(outer) is not None and identity[outer] != result[inner]
                for outer, inner in (
                    ("resultId", "result_id"),
                    ("backendSessionId", "backend_session_id"),
                )
            ):
                raise ValueError(
                    "Saved PSD fit wrapper identity does not match its result"
                )
    _validate_renderer_posteriors(renderer)
    _validate_renderer_simulators(renderer)
    _validate_renderer_pulsars(renderer)


def _validate_marked_fit_source(fit, spectrum, identity, spectra, state_manager):
    if "grouping" in fit:
        original = fit["input_snapshot"]["parent_identity"]["provenance"]["parent_result"]
        if identity.get("provenance", {}).get("parent_result") != original:
            raise ValueError("Saved PSD fit grouped source lineage disagrees with its identity")
        original_identity = getattr(spectra.get(original["name"]), "result_identity", {})
        if original_identity.get("result_id") != original["result_id"]:
            # A historical grouped fit can outlive its original spectrum.
            # Preserve the measured archived group values without conferring
            # authority to run a new grouping/likelihood against a missing root.
            from .modeling_service import frequency_grid_encoding
            from .psd_groups import geometry, require_unmasked_spectrum
            from .spectrum_binning import (
                frequency_bin_widths, native_index_centers, NATIVE_LINEAR_INDEX_GEOMETRY,
            )
            from .spectrum_products import _public_lineage

            require_unmasked_spectrum(spectrum)
            indices = np.asarray(fit["input_snapshot"]["frequency_indices"])
            selected = slice(int(indices[0]), int(indices[-1]) + 1)
            frequency = np.asarray(spectrum.freq)
            power = np.asarray(spectrum.power)
            grouping = fit["grouping"]
            resolution = grouping["fourier_resolution"]
            parameters = identity["provenance"].get("parameters") or {}
            factor = parameters.get("rebin_factor")
            indexed_geometry = "linear_bin_geometry" in parameters
            widths = frequency_bin_widths(spectrum) / resolution
            message = "The archived grouped spectrum bins disagree with the PSD fit"
            if (
                _public_lineage(identity) != fit["input_snapshot"]["parent_identity"]
                or parameters.get("log") is not False
                or indexed_geometry
                and parameters["linear_bin_geometry"] != NATIVE_LINEAR_INDEX_GEOMETRY
                or frequency.ndim != 1
                or power.shape != frequency.shape
                or selected.stop > len(frequency)
                or spectrum.norm != fit["norm"]
                or not isinstance(factor, Real)
                or isinstance(factor, (bool, np.bool_))
                or not np.isfinite(factor)
                or not 1 <= factor <= 2**53 - 1
                or factor != int(factor)
                or not np.allclose(widths, factor, rtol=0, atol=1e-7)
                or not np.all(np.broadcast_to(spectrum.m, frequency.shape) == fit["m"] * factor)
                or power[selected].dtype != np.asarray(fit["power"]).dtype
                or not np.array_equal(power[selected], fit["power"])
            ):
                raise ValueError(message)
            counts = np.full(frequency.shape, int(factor), dtype=np.int64)
            evaluated = frequency.astype(np.float64)
            encoding = frequency_grid_encoding(frequency, evaluated, grouped=True)
            if encoding is not None or indexed_geometry:
                # The original Fourier centers can still be reconstructed from
                # the retained grouped spectrum's FFT geometry, in native precision.
                native = frequency.dtype.type
                if not 4 <= spectrum.n <= 2**53 - 1 or spectrum.n != int(spectrum.n) or spectrum.dt <= 0:
                    raise ValueError(message)
                fundamental = native(1) / (native(spectrum.n) * native(spectrum.dt))
                width = fundamental * int(factor)
                if indexed_geometry:
                    expected = native_index_centers(fundamental, fundamental, factor, len(frequency))
                else:
                    center = (fundamental - 0.5 * fundamental) + 0.5 * width
                    expected = np.arange(len(frequency)) * width + center
                if (
                    float(fundamental) != resolution
                    or spectrum.df != width
                    or not np.array_equal(frequency, expected)
                ):
                    raise ValueError(message)
            if (
                encoding != fit.get("frequency_grid_encoding")
                or not np.array_equal(evaluated[selected], fit["freq"])
                or geometry(evaluated, fit["m"], counts, resolution)["first_fourier_bin"] != 1
                or geometry(evaluated[selected], fit["m"], counts[selected], resolution) != grouping
            ):
                raise ValueError(message)
            return
        if original_identity.get("backend_session_id") != original["backend_session_id"]:
            raise ValueError("Saved PSD fit original spectrum session disagrees with its identity")
    # The same check used during fit publication verifies the detached
    # archive's supplied spectra before any of them enter the live state.
    state_manager._check_fit_bins(spectrum, fit, source_lookup=spectra.get)


def _validate_available_fits(renderer, analyses, spectra, state_manager):
    """Keep marked renderer projections bound to their exact native fit."""
    from .fit_products import claims_psd_fit, psd_fit_projection, validate_psd_fit

    marker = "power_evaluation_encoding"
    available = {}
    for name, fit in analyses.items():
        if not claims_psd_fit(fit):
            continue
        validate_psd_fit(fit)
        if fit["name"] != name:
            raise ValueError("Invalid saved PSD fit store name")
        previous = available.get(fit["result_id"])
        if previous is not None and (marker in fit or marker in previous):
            raise ValueError("Duplicate marked PSD fit identity")
        available[fit["result_id"]] = fit
        if marker not in fit:
            continue
        parent = fit["parent"]
        spectrum = spectra.get(parent["name"])
        identity = getattr(spectrum, "result_identity", {})
        if identity.get("result_id") == parent["result_id"]:
            if identity.get("backend_session_id") != parent["backend_session_id"]:
                raise ValueError("Saved PSD fit source session disagrees with its identity")
            _validate_marked_fit_source(fit, spectrum, identity, spectra, state_manager)

    for wrapper in renderer.values():
        if not isinstance(wrapper, dict):
            continue
        view = wrapper.get("result")
        if not isinstance(view, dict) or not isinstance(view.get("result_id"), str):
            continue
        canonical = available.get(view["result_id"])
        if canonical is not None and (marker in view or marker in canonical):
            if view != psd_fit_projection(canonical):
                raise ValueError("Saved PSD fit renderer view differs from its canonical result")


def _validate_renderer_posteriors(renderer, analyses=None, spectra=None):
    """Bound previews and bind them to available full scientific products."""
    from .posterior_products import (
        POSTERIOR_SCHEMA,
        claims_psd_posterior,
        validate_psd_posterior_view,
    )

    available = {}
    if analyses is not None:
        from .posterior_products import validate_posterior_fit_input

        available = {
            value["result_id"]: value
            for value in analyses.values()
            if isinstance(value, dict) and value.get("schema") == POSTERIOR_SCHEMA
        }
        for posterior in available.values():
            fit = analyses.get(posterior["parent_fit"]["name"])
            if (
                isinstance(fit, dict)
                and fit.get("result_id") == posterior["parent_fit"]["result_id"]
            ):
                validate_posterior_fit_input(posterior, fit)
    for wrapper in renderer.values():
        if not isinstance(wrapper, dict):
            continue
        view = wrapper.get("result")
        if not claims_psd_posterior(view):
            continue
        canonical = available.get(view.get("result_id"))
        validate_psd_posterior_view(view, canonical=canonical)
        identity = wrapper.get("resultIdentity")
        if identity is not None and (
            not isinstance(identity, dict)
            or any(
                identity.get(outer) is not None and identity[outer] != view[inner]
                for outer, inner in (
                    ("resultId", "result_id"),
                    ("backendSessionId", "backend_session_id"),
                )
            )
        ):
            raise ValueError(
                "Saved PSD posterior wrapper identity does not match its result"
            )
        if analyses is not None:
            view["display"]["export_full_chain_available"] = canonical is not None
            view["display"]["full_chain_diagnostics_verified"] = canonical is not None
    _validate_renderer_assessments(renderer, analyses, spectra)


def _validate_renderer_assessments(renderer, analyses=None, spectra=None):
    """Keep bounded assessments distinct from complete calibrated trial products."""
    from .assessment_products import (
        ASSESSMENT_SCHEMA,
        claims_psd_assessment,
        validate_assessment_parent_inputs,
        validate_assessment_source_input,
        validate_psd_assessment,
        validate_psd_assessment_view,
    )

    available = {}
    if analyses is not None:
        available = {
            value["result_id"]: value
            for value in analyses.values()
            if isinstance(value, dict) and value.get("schema") == ASSESSMENT_SCHEMA
        }
        for assessment in available.values():
            validate_psd_assessment(assessment)
            if spectra is not None:
                source = spectra.get(assessment["source_spectrum"]["name"])
                identity = getattr(source, "result_identity", {})
                if (
                    identity.get("result_id")
                    == assessment["source_spectrum"]["result_id"]
                ):
                    validate_assessment_source_input(assessment, source)
            parents = []
            for key in ("null_fit", "alternative_fit", "null_posterior"):
                parent = analyses.get(assessment[key]["name"])
                if (
                    isinstance(parent, dict)
                    and parent.get("result_id") == assessment[key]["result_id"]
                ):
                    parents.append(parent)
                elif key != "null_posterior":
                    parents.append(assessment["input_snapshot"][key])
                else:
                    parents.append(None)
            if parents[2] is not None:
                validate_assessment_parent_inputs(assessment, *parents)
            else:
                for key, parent in zip(("null_fit", "alternative_fit"), parents[:2]):
                    from .assessment_products import _equal

                    if not _equal(parent, assessment["input_snapshot"][key]):
                        raise ValueError(
                            "Saved PSD assessment parent fit disagrees with its captured input"
                        )
    for wrapper in renderer.values():
        if not isinstance(wrapper, dict):
            continue
        view = wrapper.get("result")
        if not claims_psd_assessment(view):
            continue
        canonical = available.get(view.get("result_id"))
        validate_psd_assessment_view(view, canonical=canonical)
        identity = wrapper.get("resultIdentity")
        if identity is not None and (
            not isinstance(identity, dict)
            or any(
                identity.get(outer) is not None and identity[outer] != view[inner]
                for outer, inner in (
                    ("resultId", "result_id"),
                    ("backendSessionId", "backend_session_id"),
                )
            )
        ):
            raise ValueError(
                "Saved PSD assessment wrapper identity does not match its result"
            )
        if analyses is not None:
            view["display"]["export_full_trials_available"] = canonical is not None
            view["display"]["full_calibration_verified"] = canonical is not None


def _validate_renderer_simulators(
    renderer, analyses=None, native_state=None, event_ids=None, lightcurve_ids=None
):
    """Validate preview authority and every available matching native dataset."""
    from .simulator_products import (
        OBSERVATION_SCHEMA,
        RECOVERY_SCHEMA,
        claims_simulated_observation,
        claims_qpo_recovery,
        validate_simulator_product,
        validate_simulated_native_outputs,
        validate_simulated_observation_view,
        validate_qpo_recovery_view,
        validate_recovery_parent_input,
    )

    available = {}
    if analyses is not None:
        available = {
            value["result_id"]: value
            for value in analyses.values()
            if isinstance(value, dict)
            and value.get("schema") in {OBSERVATION_SCHEMA, RECOVERY_SCHEMA}
        }
        for record in available.values():
            validate_simulator_product(record)
            if record["schema"] == RECOVERY_SCHEMA:
                parent = analyses.get(record["parent_observation"]["name"])
                if (
                    isinstance(parent, dict)
                    and parent.get("result_id")
                    == record["parent_observation"]["result_id"]
                ):
                    validate_recovery_parent_input(record, parent)
            elif native_state is not None:
                objects = {}
                for role, store, ids in (
                    ("lightcurve", "lightcurve_data", lightcurve_ids),
                    ("events", "event_data", event_ids),
                    ("spectrum", "spectrum_data", None),
                ):
                    descriptor = record["native_outputs"][role]
                    obj = (
                        None
                        if descriptor is None
                        else native_state[store].get(descriptor["name"])
                    )
                    actual_id = (
                        ids.get(descriptor["name"])
                        if obj is not None and ids is not None
                        else getattr(obj, "result_identity", {}).get("result_id")
                    )
                    objects[role] = (
                        obj
                        if descriptor is not None
                        and actual_id == descriptor["result_id"]
                        else None
                    )
                descriptor = record["native_outputs"]["events"]
                validate_simulated_native_outputs(
                    record,
                    objects["lightcurve"],
                    objects["events"],
                    objects["spectrum"],
                    available_only=True,
                    event_dataset_id=event_ids.get(descriptor["name"])
                    if descriptor is not None and objects["events"] is not None
                    else None,
                )
    for wrapper in renderer.values():
        if not isinstance(wrapper, dict):
            continue
        view = wrapper.get("result")
        if not claims_simulated_observation(view) and not claims_qpo_recovery(view):
            continue
        canonical = available.get(view.get("result_id"))
        if claims_simulated_observation(view):
            validate_simulated_observation_view(view, canonical)
        else:
            validate_qpo_recovery_view(view, canonical)
        identity = wrapper.get("resultIdentity")
        if identity is not None and (
            not isinstance(identity, dict)
            or any(
                identity.get(outer) is not None and identity[outer] != view[inner]
                for outer, inner in (
                    ("resultId", "result_id"),
                    ("backendSessionId", "backend_session_id"),
                )
            )
        ):
            raise ValueError(
                "Saved simulator wrapper identity disagrees with its result"
            )
        if analyses is not None:
            view["display"]["export_full_product_available"] = canonical is not None
            view["display"]["full_record_verified"] = canonical is not None


def _validate_renderer_pulsars(renderer, analyses=None, events=None, event_ids=None):
    """Bind bounded timing views and every matching native source to full data."""
    from .pulsar_products import (
        SCHEMAS,
        claims_pulsar_product,
        validate_pulsar_product,
        validate_pulsar_view,
        validate_pulsar_source_input,
    )

    available = {}
    if analyses is not None:
        for name, record in analyses.items():
            if not claims_pulsar_product(record):
                continue
            validate_pulsar_product(record)
            if record["name"] != name or record["schema"] not in SCHEMAS.values():
                raise ValueError("Invalid saved pulsar product store name")
            available[record["result_id"]] = record
            identity = record["source_event_list"]
            if (
                events is not None
                and event_ids is not None
                and event_ids.get(identity["name"]) == identity["result_id"]
            ):
                source = events.get(identity["name"])
                if source is None:
                    raise ValueError(
                        "Saved pulsar source identity has no native dataset"
                    )
                validate_pulsar_source_input(record, source, identity)
    for wrapper in renderer.values():
        if not isinstance(wrapper, dict):
            continue
        view = wrapper.get("result")
        if not claims_pulsar_product(view):
            continue
        canonical = available.get(view.get("result_id"))
        validate_pulsar_view(view, canonical)
        identity = wrapper.get("resultIdentity")
        if identity is not None and (
            not isinstance(identity, dict)
            or any(
                identity.get(outer) is not None and identity[outer] != view[inner]
                for outer, inner in (
                    ("resultId", "result_id"),
                    ("backendSessionId", "backend_session_id"),
                )
            )
        ):
            raise ValueError("Saved pulsar wrapper identity disagrees with its result")
        if analyses is not None:
            view["display"]["export_full_product_available"] = canonical is not None
            view["display"]["full_record_verified"] = canonical is not None


class ProjectService(BaseService):
    def save(self, destination_path, destination_grant, renderer, workspace=None):
        try:
            validate_workspace(workspace)
            renderer = copy.deepcopy(renderer)
            # A checksum-valid archive must also satisfy the reader's record
            # contract. Check the exact snapshot before reserving an output.
            validate_renderer_records(renderer)
            checked_version(stingray.__version__)
            from .project_archive import (
                ArrayWriter,
                SCHEMA as ARCHIVE_SCHEMA,
                MANIFEST_LIMIT,
                verify,
            )

            with open_secure_publication(
                destination_path, destination_grant
            ) as publication:
                publication.assert_destination_available()
                publication.reserve_staging(".srproj")
                with publication.open_writer("wb", encoding=None) as stream:
                    with zipfile.ZipFile(
                        stream, "w", compression=zipfile.ZIP_STORED, allowZip64=True
                    ) as archive:
                        writer = ArrayWriter(archive)
                        # Serialize under the state lock: deletion must not clear
                        # source arrays during this coherent streaming snapshot.
                        with self.state._lock:
                            _validate_available_fits(
                                renderer,
                                self.state._analysis_results,
                                self.state._spectrum_data,
                                self.state,
                            )
                            _validate_renderer_posteriors(
                                renderer,
                                self.state._analysis_results,
                                self.state._spectrum_data,
                            )
                            _validate_renderer_simulators(
                                renderer,
                                self.state._analysis_results,
                                {
                                    key: getattr(self.state, "_" + key)
                                    for key in (
                                        "event_data",
                                        "lightcurve_data",
                                        "spectrum_data",
                                    )
                                },
                                self.state._event_identities,
                                self.state._lightcurve_identities,
                            )
                            _validate_renderer_pulsars(
                                renderer,
                                self.state._analysis_results,
                                self.state._event_data,
                                self.state._event_identities,
                            )
                            from . import verified_table

                            for name, obj in self.state._analysis_results.items():
                                if verified_table.claims(obj):
                                    verified_table.verify(obj, name)
                            snapshot_revision = self.state._state_revision
                            payload = {
                                "schema": ARCHIVE_SCHEMA,
                                "stingray_version": stingray.__version__,
                                "compatibility_history": pack_history(
                                    self.state._project_compatibility_history
                                ),
                                "created_at": datetime.now(timezone.utc).isoformat(),
                                "state": encode(
                                    {
                                        group: getattr(self.state, "_" + group)
                                        for group in GROUPS
                                    },
                                    arrays=writer,
                                ),
                                "event_ids": dict(self.state._event_identities),
                                "lightcurve_ids": dict(
                                    self.state._lightcurve_identities
                                ),
                                "renderer": encode(renderer, arrays=writer),
                                "workspace": encode(workspace, arrays=writer),
                                "arrays": writer.records,
                            }
                        metadata = json.dumps(payload, allow_nan=False).encode("utf-8")
                        if len(metadata) > MANIFEST_LIMIT:
                            raise ValueError(
                                "Project metadata exceeds the 64 MiB limit"
                            )
                        archive.writestr("manifest.json", metadata)
                with publication.open_reader("rb", encoding=None) as stream:
                    with zipfile.ZipFile(stream) as archive:
                        if verify(archive) != payload:
                            raise ValueError("Project manifest verification failed")
                byte_size = publication.verified_size()
                warnings = publication.publish()
            return self.create_result(
                success=True,
                data={
                    "bytes": byte_size,
                    "backend_session_id": self.state.session_id,
                    "state_revision": snapshot_revision,
                    **({"warnings": warnings} if warnings else {}),
                },
                message="Project saved" if not warnings else " ".join(["Project saved.", *warnings]),
            )
        except Exception as error:
            return self.handle_error(error, "Saving project")

    def reopen(self, file_path, file_grant, *, archive_budget_bytes=None):
        try:
            from .project_archive import ArrayReader, verify

            with open_verified_read_grant(file_path, file_grant) as granted:
                if zipfile.is_zipfile(granted.stream):
                    granted.stream.seek(0)
                    with zipfile.ZipFile(granted.stream) as archive:
                        payload = verify(
                            archive, allocating=True, archive_budget_bytes=archive_budget_bytes
                        )
                        report = compatibility(payload.get("stingray_version"))
                        reader = ArrayReader(archive, payload)
                        state = decode(payload["state"], arrays=reader)
                        renderer = decode(payload["renderer"], arrays=reader)
                        workspace = decode(payload.get("workspace"), arrays=reader)
                else:
                    # Preserve compatibility with the original bounded JSON format.
                    granted.stream.seek(0)
                    raw = granted.stream.read(MAX_BYTES + 1)
                    if len(raw) > MAX_BYTES:
                        raise ValueError("Legacy JSON project exceeds its size limit")

                    def reject_constant(value):
                        raise ValueError("Non-finite JSON constants are unsupported")

                    payload = json.loads(raw, parse_constant=reject_constant)
                    if payload.get("schema") != SCHEMA:
                        raise ValueError(
                            "Unsupported project schema or Stingray version"
                        )
                    report = compatibility(payload.get("stingray_version"))
                    state = decode(payload["state"])
                    renderer = decode(payload["renderer"])
                    workspace = (
                        decode(payload["workspace"]) if "workspace" in payload else None
                    )
            history = unpack_history(payload.get("compatibility_history", []))
            json.dumps(history, allow_nan=False)
            report["source_project_schema"] = payload["schema"]
            report["source_project_created_at"] = payload.get("created_at")
            migrate_defaults(state, report, CLASSES)
            validate_workspace(workspace)
            if set(state) != set(GROUPS) or not isinstance(renderer, dict):
                raise ValueError("Invalid project workspace")
            validate_renderer_records(renderer)
            for group in GROUPS:
                if not isinstance(state[group], dict) or any(
                    not isinstance(name, str) or not name for name in state[group]
                ):
                    raise ValueError("Invalid project object names")
                expected = (
                    EventList
                    if group == "event_data"
                    else Lightcurve
                    if group == "lightcurve_data"
                    else None
                )
                if expected and any(
                    not isinstance(obj, expected) for obj in state[group].values()
                ):
                    raise ValueError("Invalid project scientific object")
                if group == "spectrum_data" and any(
                    type(obj).__name__ not in CLASSES
                    or isinstance(obj, (EventList, Lightcurve))
                    for obj in state[group].values()
                ):
                    raise ValueError("Invalid project spectrum")
            from .spectrum_products import spectrum_identity

            for obj in state["event_data"].values():
                times = np.asarray(obj.time)
                if (
                    times.ndim != 1
                    or times.dtype.kind not in "fiu"
                    or not np.isfinite(times).all()
                ):
                    raise ValueError("Invalid saved event times")
            for obj in state["lightcurve_data"].values():
                if (
                    np.ndim(obj.time) != 1
                    or np.shape(obj.time) != np.shape(obj.counts)
                    or not np.isfinite(obj.dt)
                    or obj.dt <= 0
                ):
                    raise ValueError("Invalid saved light curve")
            for obj in state["spectrum_data"].values():
                if not isinstance(obj, DynamicalPowerspectrum):
                    # Validate the saved object without building a second full
                    # export table for a potentially multi-gigabyte spectrum.
                    spectrum_identity(obj)
                    frequency = np.asarray(obj.freq)
                    power = np.asarray(obj.power)
                    if (
                        frequency.ndim != 1
                        or not frequency.size
                        or frequency.dtype.kind not in "fiu"
                        or power.shape != frequency.shape
                        or power.dtype.kind not in "fiuc"
                        or obj.norm not in {"leahy", "frac", "abs", "none"}
                    ):
                        raise ValueError("Invalid saved spectrum")
                    for offset in range(0, len(frequency), 131072):
                        if not np.isfinite(frequency[offset : offset + 131072]).all():
                            raise ValueError("Invalid saved spectrum frequencies")
                    for attribute in ("power_err", "df", "m", "k"):
                        value = getattr(obj, attribute, None)
                        if value is not None:
                            array = np.asarray(value)
                            if array.dtype.kind not in "fiuc" or (
                                array.ndim != 0 and array.shape != frequency.shape
                            ):
                                raise ValueError("Invalid saved spectrum column")
            from .posterior_products import claims_psd_posterior, validate_psd_posterior
            from .assessment_products import (
                claims_psd_assessment,
                validate_psd_assessment,
            )
            from .simulator_products import (
                claims_simulator_product,
                validate_simulator_product,
            )

            from . import verified_table

            for name, obj in state["analysis_results"].items():
                if verified_table.claims(obj):
                    verified_table.verify(obj, name)
                if claims_psd_posterior(obj):
                    validate_psd_posterior(obj)
                    if obj["name"] != name:
                        raise ValueError("Invalid saved PSD posterior store name")
                if claims_psd_assessment(obj):
                    validate_psd_assessment(obj)
                    if obj["name"] != name:
                        raise ValueError("Invalid saved PSD assessment store name")
                if claims_simulator_product(obj):
                    validate_simulator_product(obj)
                    if obj["name"] != name:
                        raise ValueError("Invalid saved simulator product store name")
            _validate_available_fits(
                renderer, state["analysis_results"], state["spectrum_data"], self.state
            )
            _validate_renderer_posteriors(
                renderer, state["analysis_results"], state["spectrum_data"]
            )
            _validate_renderer_simulators(
                renderer,
                state["analysis_results"],
                state,
                payload["event_ids"],
                payload["lightcurve_ids"],
            )
            _validate_renderer_pulsars(
                renderer,
                state["analysis_results"],
                state["event_data"],
                payload["event_ids"],
            )
            for group, key in (
                ("event_data", "event_ids"),
                ("lightcurve_data", "lightcurve_ids"),
            ):
                if set(payload[key]) != set(state[group]) or any(
                    not isinstance(item, str) or not item
                    for item in payload[key].values()
                ):
                    raise ValueError("Invalid project dataset identities")
            with self.state._lock:
                was_empty = not any(
                    getattr(self.state, "_" + group) for group in GROUPS
                )
                for group in GROUPS:
                    if set(getattr(self.state, "_" + group)) & set(state[group]):
                        raise ValueError(
                            "Project names conflict with the current workspace; reopen in an empty backend"
                        )
                for group in GROUPS:
                    getattr(self.state, "_" + group).update(state[group])
                self.state._project_compatibility_history = [
                    *self.state._project_compatibility_history,
                    *history,
                    report,
                ]
                self.state._event_identities.update(payload["event_ids"])
                self.state._lightcurve_identities.update(payload["lightcurve_ids"])
                imported_revision = self.state._workspace_changed_locked()
            return self.create_result(
                success=True,
                data={
                    "compatibility": report,
                    "renderer": renderer,
                    "workspace": workspace,
                    "counts": {key: len(value) for key, value in state.items()},
                    "backend_session_id": self.state.session_id,
                    "state_revision": imported_revision,
                    "was_empty": was_empty,
                    "merged": not was_empty,
                },
                message=(
                    f"Project reopened: saved with Stingray {report['source_stingray_version']}, running {report['runtime_stingray_version']}. Original results and provenance preserved."
                    if report["cross_version"]
                    else "Project reopened"
                ),
                warnings=[
                    f"Saved with Stingray {report['source_stingray_version']}; reopened with {report['runtime_stingray_version']}. Saved values and original provenance are preserved; new calculations use the current runtime."
                ]
                if report["cross_version"]
                else [],
            )
        except Exception as error:
            return self.handle_error(error, "Reopening project")
