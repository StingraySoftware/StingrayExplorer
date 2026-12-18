"""Lossless read-only import of a previously verified General I/O JSON table."""

from datetime import datetime, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from uuid import uuid4

from .utility_helpers import (
    open_verified_read_grant,
    operation_provenance,
    validate_derived_name,
)

OPERATION = "verified_table_import"
SCHEMA = "stingray-explorer.tabular.v1"
MAX_BYTES = 8 * 1024**2
MAX_CELLS = 500_000


def claims(record):
    return (
        isinstance(record, dict)
        and isinstance(record.get("provenance"), dict)
        and record["provenance"].get("operation") == OPERATION
    )


def _unique(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("Duplicate JSON field")
        if any(
            word in key.lower()
            for word in ("grant", "secret", "credential", "password", "token")
        ):
            raise ValueError("Unexpected private field in export")
        result[key] = value
    return result


def _validate_tree(value, depth=0):
    if depth > 32:
        raise ValueError("Export metadata is too deeply nested")
    if isinstance(value, dict):
        for key, item in value.items():
            key.encode("utf-8")
            _validate_tree(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _validate_tree(item, depth + 1)
    elif isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Expected finite values or nulls in the export")
    elif isinstance(value, str):
        value.encode("utf-8")


def _shape(values, budget, depth=0):
    if not isinstance(values, list):
        if isinstance(values, dict):
            raise ValueError("Table cells must be scalar values or fixed-size arrays")
        budget[0] -= 1
        if budget[0] < 0:
            raise ValueError("Choose a table with at most 500,000 scalar cells")
        return ()
    if depth >= 8 or (depth and not values):
        raise ValueError("Invalid array column dimensions")
    shape = None
    for value in values:
        child = _shape(value, budget, depth + 1)
        if shape is not None and shape != child:
            raise ValueError("Array-valued cells must have a fixed shape")
        shape = child
    return (len(values), *(shape or ()))


def parse(raw, digest):
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError("Choose a nonempty General I/O JSON export up to 8 MiB")
    if sha256(raw).hexdigest() != digest:
        raise ValueError("SHA-256 does not match the export receipt")
    try:
        table = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        _validate_tree(table)
    except (UnicodeError, RecursionError, json.JSONDecodeError) as exc:
        raise ValueError("Expected a UTF-8 JSON table") from exc
    if (
        not isinstance(table, dict)
        or set(table)
        != {
            "schema",
            "object_type",
            "object_name",
            "row_count",
            "columns",
            "column_units",
            "metadata",
        }
        or table["schema"] != SCHEMA
    ):
        raise ValueError("Expected a Stingray Explorer tabular v1 export")
    rows = table["row_count"]
    columns = table["columns"]
    units = table["column_units"]
    if (
        table["object_type"]
        not in ("event_list", "lightcurve", "spectrum", "analysis_result")
        or not isinstance(table["object_name"], str)
        or not 1 <= len(table["object_name"]) <= 4096
        or type(rows) is not int
        or not 0 <= rows <= MAX_CELLS
        or not isinstance(columns, dict)
        or not 1 <= len(columns) <= 256
        or not isinstance(units, dict)
        or units.keys() != columns.keys()
        or not isinstance(table["metadata"], dict)
    ):
        raise ValueError("Invalid table source, dimensions, metadata or units")
    budget = [MAX_CELLS]
    for key, values in columns.items():
        unit = units[key]
        if (
            not 1 <= len(key) <= 512
            or not isinstance(values, list)
            or len(values) != rows
            or unit is not None
            and (not isinstance(unit, str) or len(unit) > 512)
        ):
            raise ValueError("Misaligned columns or invalid unit label")
        _shape(values, budget)
    return table


def _source(table, digest):
    return {
        "schema": SCHEMA,
        "object_type": table["object_type"],
        "object_name": table["object_name"],
        "row_count": table["row_count"],
        "sha256": digest,
    }


def read_record(path, grant, digest, name, session):
    problem = validate_derived_name(name)
    if problem:
        raise ValueError(problem)
    if Path(path).suffix.lower() != ".json":
        raise ValueError("Choose a .json export")
    with open_verified_read_grant(path, grant) as source:
        raw = source.stream.read(MAX_BYTES + 1)
    digest = digest.lower()
    table = parse(raw, digest)
    provenance = operation_provenance(
        OPERATION,
        input_source=_source(table, digest),
        parameters={"output_name": name},
        result_id=uuid4().hex,
        backend_session_id=session,
        created_at=datetime.now(timezone.utc).isoformat(),
    )
    # Retain exact JSON spelling, including integers outside JavaScript's safe
    # range, original metadata and nested masks. Never rebuild a live object.
    return {
        "name": name,
        "document": raw.decode("utf-8"),
        "provenance": provenance,
    }, table


def verify(record, name):
    provenance = record["provenance"]
    source = provenance.get("input_source")
    if (
        not isinstance(source, dict)
        or not isinstance(record.get("document"), str)
        or len(record["document"]) > MAX_BYTES
        or not isinstance(source.get("sha256"), str)
        or not re.fullmatch(r"[a-f0-9]{64}", source["sha256"])
        or record.get("name") != name
        or provenance.get("parameters") != {"output_name": name}
        or not all(
            isinstance(provenance.get(k), str) and provenance[k]
            for k in ("result_id", "backend_session_id", "created_at")
        )
    ):
        raise ValueError("Invalid verified table identity")
    raw = record["document"].encode("utf-8")
    table = parse(raw, source["sha256"])
    if source != _source(table, source["sha256"]):
        raise ValueError("Verified table source has changed")
    return raw, table


def describe(record, table):
    """Bound previews and send values as text to avoid browser rounding."""
    columns = []
    for key, values in list(table["columns"].items())[:32]:
        preview = json.dumps(values[:3], ensure_ascii=False)
        columns.append(
            {
                "name": key,
                "unit": table["column_units"][key],
                "preview": preview[:256] + ("…" if len(preview) > 256 else ""),
            }
        )
    metadata = json.dumps(table["metadata"], ensure_ascii=False, indent=2)
    return {
        "name": record["name"],
        "result_id": record["provenance"]["result_id"],
        "backend_session_id": record["provenance"]["backend_session_id"],
        "provenance": record["provenance"],
        "columns": columns,
        "column_count": len(table["columns"]),
        "metadata_preview": metadata[:8192] + ("…" if len(metadata) > 8192 else ""),
    }


def export_copy(publication, record, name, expected_result_id, fmt):
    if (
        fmt != "json"
        or not expected_result_id
        or record["provenance"]["result_id"] != expected_result_id
    ):
        raise ValueError("Select the identified imported table and choose JSON")
    raw, table = verify(record, name)
    publication.reserve_staging(".json")
    with publication.open_writer("wb", encoding=None) as stream:
        stream.write(raw)
    with publication.open_reader("rb", encoding=None) as stream:
        if stream.read(MAX_BYTES + 1) != raw:
            raise ValueError("The re-exported JSON table changed")
    if publication.verified_size() != len(raw):
        raise ValueError("The re-exported size changed")
    provenance = record["provenance"]
    data = {
        "path": str(publication.path),
        "bytes": len(raw),
        "format": "json",
        "row_count": table["row_count"],
        "object_type": "analysis_result",
        "object_name": name,
        "verified": True,
        "sha256": provenance["input_source"]["sha256"],
        "result_id": expected_result_id,
        "backend_session_id": provenance["backend_session_id"],
        "provenance": operation_provenance(
            "export_loaded_object",
            input_source=provenance,
            parameters={
                "format": fmt,
                "exclusive_non_overwrite": True,
                "reopen_verified": True,
            },
        ),
    }
    data["warnings"] = list(publication.publish())
    return data
