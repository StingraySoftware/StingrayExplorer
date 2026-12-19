"""Stored records for var-energy, correlation, dead-time and colour results.

The var-energy spectra (``stingray.varenergyspectrum``), the auto/cross
correlations (``stingray.crosscorrelation``), the dead-time corrections
(``stingray.deadtime``) and the colour/intensity evolution
(``EventList.get_color_evolution``/``get_intensity_evolution``) return
JSON-like payloads to the renderer. When the user gives an ``output_name``
the payload is also published to the ``analysis_results`` store as a record
with:

* the response values, unchanged (the response itself is never modified);
* ``name``, the store name;
* ``metadata.units`` for the columns whose unit is fixed by Stingray's
  definition, and ``metadata.non_column_fields`` for the short lists (a
  frequency or reference band) that are settings rather than columns;
* ``provenance``: the operation, its inputs (event-list names and applied
  selections), its requested and effective parameters, the Stingray version,
  the backend session that computed it and a ``result_id`` written at publish
  time, so a page can tell its stored copy from a later record of the same
  name.

``result_registry`` identifies each record by ``provenance.operation``, so the
project codec saves and reopens it as plain JSON-like data (lossless: no
Stingray object is rebuilt) and General I/O exports it as a table whose
columns are the per-energy, per-lag or per-frequency arrays.
"""

from copy import deepcopy
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional
from uuid import uuid4

from stingray.bispectrum import Bispectrum

from .utility_helpers import operation_provenance, validate_derived_name

#: operation -> (registry key, label, default plot)
STORED_OPERATIONS: Dict[str, tuple] = {
    "psd_simulation": ("psd_simulation", "Timmer–Koenig simulation", "lightcurve"),
    "pulse_recovery": ("pulse_recovery", "Pulse injection and recovery", "spectrum"),
    "energy_transfer": ("energy_transfer", "Energy transfer", "table"),
    "harmonic_waveform": ("harmonic_waveform", "Harmonic waveform", "table"),
    "bayesian_excess_variance": ("bayesian_excess_variance", "Bayesian excess variance", "table"),
    "bayesian_blocks": ("bayesian_blocks", "Bayesian blocks", "lightcurve"),
    "lightcurve_segments": ("lightcurve_segments", "Light curve segment variability", "lightcurve"),
    "complex_covariance": ("complex_covariance", "Complex covariance", "spectrum"),
    "cospectral_significance": ("cospectral_significance", "Cospectral significance", "spectrum"),
    "dynamical_cross_spectrum": ("dynamical_cross_spectrum", "Dynamical cross spectrum", "image_2d"),
    "pulsar_scan": ("pulsar_scan", "Pulsation grid search", "spectrum"),
    "pulsed_fraction": ("pulsed_fraction", "Pulsed fractions by band", "spectrum"),
    "phase_dispersion": ("phase_dispersion", "Phase dispersion minimization", "spectrum"),
    "cross_delay": ("cross_delay", "Cross-spectrum delay fit", "spectrum"),
    "curve_likelihood": ("curve_likelihood", "Light curve likelihood", "table"),
    "psd_comparison": ("psd_comparison", "PSD fit comparison", "table"),
    "multitaper": ("multitaper", "Multitaper spectrum", "spectrum"),
    "gti_periodogram": ("gti_periodogram", "GTI-corrected periodogram", "spectrum"),
    "dynamical_diagnostic": ("dynamical_diagnostic", "Dynamical spectrum diagnostic", "spectrum"),
    "lomb_scargle": ("lomb_scargle", "Lomb–Scargle periodogram", "spectrum"),
    "varenergy_rms_spectrum": (
        "rms_energy_spectrum",
        "Rms spectrum",
        "energy_spectrum",
    ),
    "varenergy_lag_spectrum": (
        "lag_energy_spectrum",
        "Lag-energy spectrum",
        "energy_spectrum",
    ),
    "varenergy_excess_variance_spectrum": (
        "excess_variance_spectrum",
        "Excess-variance spectrum",
        "energy_spectrum",
    ),
    "varenergy_variable_energy_spectrum": (
        "variable_energy_spectrum",
        "Counts, rms and lag spectra",
        "variable_energy_spectrum",
    ),
    "varenergy_covariance_spectrum": (
        "covariance_spectrum",
        "Covariance spectrum",
        "energy_spectrum",
    ),
    "varenergy_averaged_covariance_spectrum": (
        "averaged_covariance_spectrum",
        "Averaged covariance spectrum",
        "energy_spectrum",
    ),
    "correlation_auto": ("auto_correlation", "Auto-correlation", "correlation"),
    "correlation_cross": ("cross_correlation", "Cross-correlation", "correlation"),
    "deadtime_pds_correction": (
        "deadtime_pds_correction",
        "Dead-time corrected PDS",
        "deadtime_pds",
    ),
    "deadtime_fad_correction": (
        "fad_correction",
        "FAD dead-time correction",
        "fad_correction",
    ),
    "color_evolution": (
        "color_evolution",
        "Colour-colour and hardness-intensity diagrams",
        "color_diagrams",
    ),
}


# These operations already have a project representation, including a native
# Bispectrum. Keep those shapes intact and use their existing provenance.
TIMING_KINDS = {
    "timing_power_colors": "power_colors",
    "timing_time_lags": "time_lags",
    "timing_coherence": "coherence",
}


def energy_amplitude_units(norm: str) -> dict[str, str]:
    """RMS and covariance are amplitudes, including their uncertainties."""
    if norm not in ("abs", "frac"):
        raise ValueError("Unknown energy spectrum normalization")
    amplitude = "ct / s" if norm == "abs" else ""
    return {"energy": "keV", "spectrum": amplitude, "spectrum_error": amplitude}


def variable_energy_units() -> dict[str, str]:
    """The combined spectrum always uses fractional rms, even for its error."""
    return {
        "energy": "keV",
        "counts": "ct",
        "counts_error": "ct",
        "rms": "",
        "rms_error": "",
        "lag": "s",
        "lag_error": "s",
    }


def deadtime_units(operation: str, norm: str) -> dict[str, str]:
    """Use the same power units as the underlying periodogram."""
    from astropy import units as u
    from .spectrum_products import _unit

    if operation == "deadtime_pds_correction" and norm == "leahy":
        columns = (
            "power_model", "power_uncorrected", "power_corrected",
            "power_uncorrected_err", "power_corrected_err",
        )
    elif operation == "deadtime_fad_correction" and norm in ("abs", "frac", "none", "leahy"):
        columns = ("pds1", "pds2", "ptot", "cs", "cs_real")
    else:
        # An unknown legacy convention cannot be inferred safely.
        return {}
    return {"freq": "Hz", **dict.fromkeys(columns, u.Unit(_unit(norm)).to_string())}


def correlation_units(norm: str) -> dict[str, str]:
    """Unnormalized sums of count products or a dimensionless variance ratio."""
    if norm not in ("none", "variance"):
        raise ValueError("Unknown correlation normalization")
    return {"time_lags": "s", "corr": "ct2" if norm == "none" else ""}


def _stored_kind(record: Any) -> Optional[str]:
    if isinstance(record, Bispectrum):
        return "bispectrum"
    if isinstance(record, dict) and isinstance(record.get("provenance"), dict):
        operation = record["provenance"].get("operation")
        if isinstance(operation, str):
            if operation in STORED_OPERATIONS:
                return STORED_OPERATIONS[operation][0]
            if operation == "verified_table_import":
                return "verified_table"
            return TIMING_KINDS.get(operation)
    return None


def claims_stored_record(value: Any) -> bool:
    """Protect both JSON records and native timing products against replacement."""
    return _stored_kind(value) is not None


def stored_identity(name: str, record: Any) -> Optional[Dict[str, Any]]:
    """Name, kind and identity, including legacy products without IDs."""
    kind = _stored_kind(record)
    if kind is None:
        return None
    provenance = (
        record["provenance"]
        if isinstance(record, dict)
        else getattr(record, "provenance", None)
    )
    if not isinstance(provenance, dict):
        provenance = {}
    return {
        "name": name,
        "kind": kind,
        "result_id": provenance.get("result_id"),
        "backend_session_id": provenance.get("backend_session_id"),
        "created_at": provenance.get("created_at"),
    }


def list_stored_records(state) -> List[Dict[str, Any]]:
    """Identity of every stored record, without building any export table."""
    entries = []
    for name, record in state.get_analysis_result():
        identity = stored_identity(name, record)
        if identity is not None:
            entries.append(identity)
    return entries


def stored_result_field(state, name: Optional[str]) -> Dict[str, Any]:
    """``{"stored_result": identity}`` for a response envelope, or ``{}``.

    It goes beside ``data`` so the response payload itself stays unchanged.
    """
    if name is None:
        return {}
    identity = stored_identity(name, state.get_analysis_result(name))
    return {} if identity is None else {"stored_result": identity}


def output_name_error(state, name: Optional[str]) -> Optional[str]:
    """Reject an invalid or already used output name before any calculation."""
    if name is None:
        return None
    problem = validate_derived_name(name)
    if problem:
        return problem
    if state.has_analysis_result(name):
        return f"Analysis result '{name}' already exists and cannot be replaced; choose a new output name"
    return None


def publish_record(
    state,
    name: Optional[str],
    data: Dict[str, Any],
    *,
    operation: str,
    input_source: Any,
    parameters: Dict[str, Any],
    units: Dict[str, str],
    non_column_fields: Iterable[str] = (),
    columns: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    """Publish the stored record for ``data`` under ``name``.

    Returns an error message when the name is invalid or was taken by a
    concurrent request, otherwise ``None``. ``columns`` replaces fields of
    the response that are nested (and so not tabular) with flat columns.
    ``data`` itself is never modified, so the response stays unchanged.
    """
    if name is None:
        return None
    if operation not in STORED_OPERATIONS:
        raise ValueError(f"Unknown stored operation '{operation}'")
    problem = validate_derived_name(name)
    if problem:
        return problem
    record = deepcopy(data)
    if columns:
        for key in columns:
            record.pop(key, None)
        record.update(deepcopy(columns))
    record["name"] = name
    record["metadata"] = {
        "units": dict(units),
        "non_column_fields": [field for field in non_column_fields if field in record],
    }
    record["provenance"] = operation_provenance(
        operation,
        input_source=deepcopy(input_source),
        parameters={**deepcopy(parameters), "output_name": name},
        backend_session_id=state.session_id,
        created_at=datetime.now(timezone.utc).isoformat(),
        result_id=uuid4().hex,
    )
    if not state.add_analysis_result_if_absent(name, record):
        return f"Analysis result '{name}' already exists and cannot be replaced; choose a new output name"
    return None
