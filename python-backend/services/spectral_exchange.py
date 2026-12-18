"""One-dimensional spectral vectors for external scientific tools."""

import base64
import json

import numpy as np
from astropy.table import Table

from .spectrum_binning import frequency_bin_widths
from .stored_results import stored_identity
from .utility_helpers import operation_provenance

MAX_SPECTRAL_ROWS = 32_768
ENERGY_OPERATIONS = {
    "varenergy_rms_spectrum",
    "varenergy_lag_spectrum",
    "varenergy_excess_variance_spectrum",
    "varenergy_variable_energy_spectrum",
    "varenergy_covariance_spectrum",
    "varenergy_averaged_covariance_spectrum",
}


def eligible(obj, object_type):
    if object_type == "spectrum":
        return getattr(obj, "dyn_ps", None) is None
    if object_type == "analysis_result" and isinstance(obj, dict):
        provenance = obj.get("provenance")
        return (
            isinstance(provenance, dict)
            and isinstance(provenance.get("result_id"), str)
            and bool(provenance["result_id"])
            and isinstance(provenance.get("operation"), str)
            and provenance.get("operation") in ENERGY_OPERATIONS
        )
    return False


def geometry(obj, kind, columns):
    """Match physical half widths to the actual stored axis."""
    if kind == "spectrum":
        axis = "freq"
        width = frequency_bin_widths(obj)
        if "power" in columns:
            pairs = [("power", "power_err")]
        else:
            pairs = [("power_real", "power_err_real"), ("power_imag", "power_err_imag")]
    else:
        axis = "energy"
        params = obj["provenance"]["parameters"]
        n = len(columns[axis])
        if params["n_bands"] != n:
            raise ValueError("Inconsistent energy band count")
        lo, hi = params["energy_min"], params["energy_max"]
        edges = (
            np.logspace(np.log10(lo), np.log10(hi), n + 1)
            if params["log_bands"]
            else np.linspace(lo, hi, n + 1)
        )
        if not np.allclose(
            columns[axis], (edges[1:] + edges[:-1]) / 2, rtol=1e-12, atol=0
        ):
            raise ValueError("Energy bins disagree with the recorded band definition")
        width = np.diff(edges)
        pairs = (
            [(key, key + "_error") for key in ("counts", "rms", "lag")]
            if obj["provenance"]["operation"] == "varenergy_variable_energy_spectrum"
            else [("spectrum", "spectrum_error")]
        )
    x = np.asarray(columns[axis], dtype=float)
    if (
        x.ndim != 1
        or x.shape != width.shape
        or not np.isfinite(x).all()
        or np.any(np.diff(x) <= 0)
        or not np.isfinite(width).all()
        or np.any(width <= 0)
    ):
        raise ValueError("Expected finite increasing centres and positive bin widths")
    return axis, width / 2, pairs


def _vectors(obj, payload):
    columns = payload["columns"]
    axis, half_width, pairs = geometry(obj, payload["object_type"], columns)
    names = [axis, "half_width"]
    values = [columns[axis], half_width.tolist()]
    symmetric = [1]
    for index, (key, error) in enumerate(pairs, 2):
        names.append(key)
        values.append(columns[key])
        if error in columns:
            if any(value is not None and value < 0 for value in columns[error]):
                raise ValueError(
                    "Negative uncertainties cannot be encoded as symmetric errors"
                )
            names.append(error)
            values.append(columns[error])
            symmetric.append(index)
    return names, values, symmetric


def encode_qdp(obj, payload):
    names, values, symmetric = _vectors(obj, payload)
    # Keep every auxiliary column (including precision residuals and m) and
    # every metadata field. Only numbers, NO and fixed syntax enter data rows.
    extra = {
        **payload,
        "columns": {k: v for k, v in payload["columns"].items() if k not in names},
        "column_order": list(payload["columns"]),
        "qdp_columns": names,
    }
    encoded = base64.b64encode(
        json.dumps(
            extra, ensure_ascii=True, allow_nan=False, separators=(",", ":")
        ).encode("ascii")
    ).decode("ascii")
    if len(encoded) > 4 * 1024**2:
        raise ValueError("QDP auxiliary fields exceed 4 MiB. Choose JSON or ECSV.")
    lines = [
        "! Stingray Explorer QDP v1",
        "READ SERR " + " ".join(map(str, symmetric)),
        "! " + " ".join(names),
        "! X half_width is the bin half width in "
        + ("Hz" if names[0] == "freq" else "keV"),
    ]
    lines.extend("! META64 " + encoded[i : i + 72] for i in range(0, len(encoded), 72))
    lines.extend(
        " ".join("NO" if value is None else repr(float(value)) for value in row)
        for row in zip(*values, strict=True)
    )
    return ("\n".join(lines) + "\n").encode("ascii")


def verify_qdp(raw, obj, payload):
    lines = raw.decode("ascii").splitlines()
    names, values, symmetric = _vectors(obj, payload)
    if lines[1] != "READ SERR " + " ".join(map(str, symmetric)) or lines[
        2
    ] != "! " + " ".join(names):
        raise ValueError("QDP vector or uncertainty order changed")
    chunks = "".join(line[9:] for line in lines if line.startswith("! META64 "))
    extra = json.loads(base64.b64decode(chunks, validate=True))
    if extra.pop("qdp_columns") != names or extra.pop("column_order") != list(
        payload["columns"]
    ):
        raise ValueError("QDP column mapping changed")
    # Astropy independently interprets READ SERR and NO. Exclude long metadata
    # from its comment accumulator, which can grow quadratically.
    table = Table.read(
        [line for line in lines if not line.startswith("!")],
        format="ascii.qdp",
        table_id=0,
    )
    if len(table) != payload["row_count"] or len(table.colnames) != len(names):
        raise ValueError("QDP shape changed")
    for key, column, expected in zip(names, table.itercols(), values, strict=True):
        observed = np.ma.asarray(column, dtype=float)
        if not np.array_equal(
            np.ma.getmaskarray(observed), [v is None for v in expected]
        ) or not np.array_equal(
            observed.filled(np.nan), np.asarray(expected, dtype=float), equal_nan=True
        ):
            raise ValueError("QDP values or masks changed")
        if key != "half_width":
            extra["columns"][key] = observed.tolist()
    if extra != payload:
        raise ValueError("QDP metadata, units or scientific columns changed")


def export_identity(obj, payload, expected_id, label):
    name = payload["object_name"]
    identity = (
        stored_identity(name, obj)
        if payload["object_type"] == "analysis_result"
        else obj.result_identity
    )
    if not identity or not expected_id or expected_id != identity["result_id"]:
        raise ValueError(f"Select the original spectrum by ID for {label} export")
    return identity


def export_qdp(publication, obj, payload, expected_id, warnings):
    identity = export_identity(obj, payload, expected_id, "QDP")
    raw = encode_qdp(obj, payload)
    return publish_spectral_file(
        publication,
        payload,
        identity,
        warnings,
        "qdp",
        ".qdp",
        raw,
        lambda reopened: verify_qdp(reopened, obj, payload),
        [
            "Astropy QDP vectors, bin widths and uncertainties",
            "Missing values, units, auxiliary columns and provenance",
        ],
    )


def publish_spectral_file(
    publication, payload, identity, warnings, fmt, suffix, raw, verify, checks
):
    """Verify bytes and semantics before granting exclusive visibility."""
    publication.reserve_staging(suffix)
    with publication.open_writer("wb", encoding=None) as stream:
        stream.write(raw)
    with publication.open_reader("rb", encoding=None) as stream:
        reopened = stream.read(len(raw) + 1)
        if reopened != raw:
            raise ValueError(f"Staged {fmt.upper()} file changed")
        verify(reopened)
    if publication.verified_size() != len(raw):
        raise ValueError(f"Staged {fmt.upper()} size changed")
    data = {
        "path": str(publication.path),
        "bytes": len(raw),
        "format": fmt,
        "row_count": payload["row_count"],
        "object_type": payload["object_type"],
        "object_name": payload["object_name"],
        "verified": True,
        "result_id": identity["result_id"],
        "backend_session_id": identity["backend_session_id"],
        "result_identity": identity,
        "verification": {
            "schema": f"stingray-explorer.{fmt}.v1",
            "semantic_round_trip": True,
            "metadata_preserved": True,
            "format": fmt,
            "checks": checks,
        },
        "provenance": operation_provenance(
            "export_loaded_object",
            input_source=identity,
            parameters={
                "format": fmt,
                "exclusive_non_overwrite": True,
                "reopen_verified": True,
            },
        ),
    }
    warnings.extend(publication.publish())
    data["warnings"] = warnings
    return data
