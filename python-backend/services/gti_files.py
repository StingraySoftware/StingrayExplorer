"""Portable START,STOP tables, with optional clock and selection metadata."""

from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re

import numpy as np
from pydantic import Field

from .gti_tables import Reference, Row, TableMetadata, TableModel, result, validated
from .secure_publication import open_secure_publication
from .utility_helpers import MAX_GTI_ROWS, open_verified_read_grant

MAX_BYTES = 1024 * 1024
PREFIX = "# stingray-gti-v1 "
NUMBER = re.compile(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


class TableFile(TableModel):
    path: str = Field(min_length=1, max_length=4096)
    grant: str = Field(min_length=1, max_length=512)


class ImportTable(TableFile):
    plain_time_reference: Reference | None = None


class ExportTable(TableFile):
    gtis: list[Row] = Field(min_length=1, max_length=MAX_GTI_ROWS)
    metadata: TableMetadata


def _check_path(path):
    if Path(path).suffix.lower() != ".csv":
        raise ValueError("Choose a .csv table")


def encode(array, metadata):
    rows = "START,STOP\n" + "".join(f"{float(a)!r},{float(b)!r}\n" for a, b in array)
    header = json.dumps(
        metadata.model_dump(exclude_none=True), allow_nan=False, separators=(",", ":")
    )
    payload = (header + "\n" + rows).encode("ascii")
    raw = (PREFIX + sha256(payload).hexdigest() + " ").encode("ascii") + payload
    if len(raw) > MAX_BYTES:
        raise ValueError("GTI table exceeds 1 MiB")
    return raw


def _unique(items):
    data = dict(items)
    if len(data) != len(items):
        raise ValueError("Duplicate GTI metadata field")
    return data


def decode(raw, plain_time_reference=None):
    if len(raw) > MAX_BYTES:
        raise ValueError("GTI table exceeds 1 MiB")
    try:
        text = raw.decode("utf-8-sig").replace("\r\n", "\n")
    except UnicodeError as exc:
        raise ValueError("Choose a UTF-8 START,STOP table") from exc
    if text.startswith(PREFIX):
        digest, _, payload = text[len(PREFIX) :].partition(" ")
        if digest != sha256(payload.encode("utf-8")).hexdigest():
            raise ValueError(
                "The GTI table checksum does not match the metadata and rows"
            )
        header, _, text = payload.partition("\n")
        if len(header) > 16384:
            raise ValueError("GTI metadata exceeds 16 KiB")
        try:
            meta = TableMetadata.model_validate(
                json.loads(header, object_pairs_hook=_unique)
            )
        except (ValueError, RecursionError) as exc:
            raise ValueError("Invalid GTI table metadata") from exc
    else:
        if not plain_time_reference:
            raise ValueError("Select the time reference of this plain CSV table first")
        meta = TableMetadata(
            time_reference=plain_time_reference, input_sha256=sha256(raw).hexdigest()
        )
    columns, _, body = text.partition("\n")
    if [name.strip().upper() for name in columns.split(",", 2)] != ["START", "STOP"]:
        raise ValueError("Expected a START,STOP header with values in seconds")
    if body.count("\n") > MAX_GTI_ROWS:
        raise ValueError("GTI tables cannot exceed 10,000 rows")
    rows = []
    for index, line in enumerate(body.removesuffix("\n").split("\n"), 1):
        fields = [cell.strip() for cell in line.split(",", 2)]
        if len(fields) != 2 or not all(
            len(s) <= 64 and NUMBER.fullmatch(s) for s in fields
        ):
            raise ValueError(f"Expected two decimal numbers in GTI row {index}")
        values = [float(s) for s in fields]
        if any(value == 0 and Decimal(s) != 0 for value, s in zip(values, fields)):
            raise ValueError(f"Value below timestamp precision in GTI row {index}")
        rows.append(values)
    return validated(rows), meta


def import_table(request):
    _check_path(request.path)
    with open_verified_read_grant(request.path, request.grant) as source:
        raw = source.stream.read(MAX_BYTES + 1)
    array, meta = decode(raw, request.plain_time_reference)
    origin = {"type": "gti_csv", "sha256": sha256(raw).hexdigest()}
    warnings = []
    if meta.time_reference == "absolute_mission_time" and meta.mjdref is None:
        warnings.append(
            "No MJDREF in this table. Verify the mission clock before reusing the rows."
        )
    return result(array, meta, "gti.import", origin, warnings)


def export_table(request):
    _check_path(request.path)
    array = validated(request.gtis)
    raw = encode(array, request.metadata)
    with open_secure_publication(request.path, request.grant) as publication:
        publication.assert_destination_available()
        publication.reserve_staging(".csv")
        with publication.open_writer("wb", encoding=None) as stream:
            stream.write(raw)
        with publication.open_reader("rb", encoding=None) as stream:
            check = stream.read(len(raw) + 1)
        if check != raw or publication.verified_size() != len(raw):
            raise ValueError("GTI table size or content changed during verification")
        restored, metadata = decode(check)
        if metadata != request.metadata or not np.array_equal(array, restored):
            raise ValueError("GTI table verification failed")
        warnings = publication.publish()
    return dict(
        verified=True,
        interval_count=len(array),
        sha256=sha256(raw).hexdigest(),
        warnings=warnings,
    )
