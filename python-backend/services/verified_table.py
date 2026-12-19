"""Lossless read-only import of a previously verified General I/O JSON table."""

from datetime import datetime, timezone
import json
from pathlib import Path
import re
from uuid import uuid4

from .explorer_tables import MAX_BYTES, SCHEMA, parse as parse
from .utility_helpers import (
    open_verified_read_grant,
    operation_provenance,
    validate_derived_name,
)

OPERATION = "verified_table_import"


def check_export(raw, digest):
    """Report read-only import eligibility independently of export fidelity."""
    try:
        return parse(raw, digest), None
    except ValueError as exc:
        # A valid export may exceed the narrower limits of the table reader.
        # The writer still verifies its own document before publication.
        return None, str(exc)


def claims(record):
    return (
        isinstance(record, dict)
        and isinstance(record.get("provenance"), dict)
        and record["provenance"].get("operation") == OPERATION
    )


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
