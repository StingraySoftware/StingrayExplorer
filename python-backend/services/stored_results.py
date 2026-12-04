"""Stored records for var-energy, correlation and dead-time results.

The var-energy spectra (``stingray.varenergyspectrum``), the auto/cross
correlations (``stingray.crosscorrelation``) and the dead-time corrections
(``stingray.deadtime``) return JSON-like payloads to the renderer. When the
user gives an ``output_name`` the payload is also published to the
``analysis_results`` store as a record with:

* the response values, unchanged (the response itself is never modified);
* ``name``, the store name;
* ``metadata.units`` for the columns whose unit is fixed by Stingray's
  definition, and ``metadata.non_column_fields`` for the short lists (a
  frequency or reference band) that are settings rather than columns;
* ``provenance``: the operation, its inputs (event-list names and applied
  selections), its requested and effective parameters, the Stingray version
  and the backend session that computed it.

``result_registry`` identifies each record by ``provenance.operation``, so the
project codec saves and reopens it as plain JSON-like data (lossless: no
Stingray object is rebuilt) and General I/O exports it as a table whose
columns are the per-energy, per-lag or per-frequency arrays.
"""

from copy import deepcopy
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, Optional

from .utility_helpers import operation_provenance, validate_derived_name

#: operation -> (registry key, label, default plot)
STORED_OPERATIONS: Dict[str, tuple] = {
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
}


def output_name_error(state, name: Optional[str]) -> Optional[str]:
    """Reject an invalid or already used output name before any calculation."""
    if name is None:
        return None
    problem = validate_derived_name(name)
    if problem:
        return problem
    if state.has_analysis_result(name):
        return f"Analysis result '{name}' already exists; choose a new output name"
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
    )
    if not state.add_analysis_result_if_absent(name, record):
        return f"Analysis result '{name}' already exists; choose a new output name"
    return None
