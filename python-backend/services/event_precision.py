"""Reconstruct the portable float64 parts of exported event tables exactly."""

import numpy as np
from astropy import units as u
from astropy.table import MaskedColumn
from astropy.utils.masked import Masked

from .event_gti_clock import EventTableError


_SOURCE_DTYPES = {"float96", "float128", "<f12", ">f12", "<f16", ">f16"}
_RECORD_FIELDS = {"source_dtype", "source_mantissa_bits"}


def _invalid(reason):
    raise EventTableError(f"Invalid event table split precision record: {reason}.")


def _source_bits(record, fields):
    if not isinstance(record, dict) or set(record) != _RECORD_FIELDS | fields:
        _invalid("unexpected record fields")
    bits = record["source_mantissa_bits"]
    if (
        not isinstance(record["source_dtype"], str)
        or record["source_dtype"] not in _SOURCE_DTYPES
        or type(bits) is not int
        or bits not in (64, 113)
        or (bits == 113 and record["source_dtype"] in {"float96", "<f12", ">f12"})
    ):
        _invalid("unsupported source floating-point representation")
    return bits


def _rebuild(parts, bits):
    from .io_utility_service import _exact_float64_parts

    if not 2 <= len(parts) <= (2 if bits == 64 else 3):
        _invalid("unexpected number of float64 parts")
    values = [np.asarray(part) for part in parts]
    shape = values[0].shape
    if any(value.dtype.kind != "f" or value.dtype.itemsize != 8 or value.shape != shape for value in values):
        _invalid("parts must be identically shaped float64 values")
    with np.errstate(over="ignore", under="ignore", invalid="ignore"):
        rebuilt = values[0].astype(np.longdouble)
        for value in values[1:]:
            # Adding a zero residual must retain the sign of a zero main value.
            np.add(rebuilt, value.astype(np.longdouble), out=rebuilt, where=value != 0)
        if bits < np.finfo(np.longdouble).nmant + 1:
            significand = np.ldexp(np.frexp(rebuilt)[0], bits)
            if np.any(np.isfinite(rebuilt) & (significand != np.trunc(significand))):
                _invalid("values exceed the declared source precision")
    # Re-splitting is the inverse of the exporter and checks each original
    # part. Merely adding the parts would silently round an x87 arrival or
    # clock on a float64-only platform.
    try:
        canonical = _exact_float64_parts(rebuilt, "Event table value")
    except ValueError as error:
        raise EventTableError(
            "Split precision values cannot be represented exactly on this platform. "
            "Use the original project for analysis."
        ) from error
    if len(canonical) != len(values) or any(
        not np.array_equal(expected, actual, equal_nan=True)
        for expected, actual in zip(canonical, values, strict=True)
    ) or np.any((values[0] == 0) & (np.signbit(canonical[0]) != np.signbit(values[0]))):
        raise EventTableError(
            "Split precision values are malformed or cannot be represented exactly on this platform. "
            "Use the original project for analysis."
        )
    return rebuilt


def _is_residual_column(column):
    description = getattr(column, "description", None)
    return isinstance(description, str) and (
        description.startswith("Exact float64 residual ")
        and description.endswith("; see metadata.extended_precision")
    )


def _restore_columns(table, records):
    from .io_utility_service import _replace_table_column

    used = set()
    declared = set()
    names = {name.lower(): name for name in table.colnames}
    if len(names) != len(table.colnames):
        _invalid("ambiguous column names")
    for name, record in records.items():
        if not isinstance(name, str) or not name:
            _invalid("invalid split column name")
        bits = _source_bits(record, {"parts"})
        parts = record["parts"]
        if (
            not isinstance(parts, list) or not 2 <= len(parts) <= (2 if bits == 64 else 3)
            or any(type(part) is not str for part in parts)
        ):
            _invalid("invalid split column parts")
        if parts != [name] + [f"{name}_residual{index}" for index in range(1, len(parts))]:
            _invalid("incorrect residual column names")
        normalized = [part.lower() for part in parts]
        if used.intersection(normalized) or not set(normalized) <= names.keys():
            _invalid("missing or duplicate residual columns")
        used.update(normalized)
        declared.add(normalized[0])
        cols = [table[names[part]] for part in normalized]
        base = cols[0]
        mask = np.ma.getmaskarray(base)
        if any(col.unit != base.unit or not np.array_equal(np.ma.getmaskarray(col), mask) for col in cols):
            _invalid("residual column units or masks differ from the main column")
        # Hidden masked values are not measurements. The exporter uses zero
        # for those cells before splitting, independently of the fill value.
        values = [np.asarray(np.ma.asarray(col).data) for col in cols]
        if any(value.dtype.kind != "f" or value.dtype.itemsize != 8 for value in values):
            _invalid("split columns must use their original float64 storage")
        values = [np.where(mask, np.zeros((), dtype=value.dtype), value) for value in values]
        rebuilt = _rebuild(values, bits)
        masked = isinstance(base, MaskedColumn) or np.ma.isMaskedArray(base)
        _replace_table_column(
            table, base.name, rebuilt, masked=masked, mask=mask if masked else None,
            fill_value=base.fill_value if masked else None,
        )
        table.remove_columns([names[part] for part in normalized[1:]])
    for column in table.itercols():
        stem, marker, suffix = column.name.lower().rpartition("_residual")
        if _is_residual_column(column) or (marker and suffix in ("1", "2") and stem in declared):
            _invalid("unlisted residual column")


def _metadata_path(root, path):
    parents = []
    value = root
    for key in path:
        if isinstance(value, dict) and isinstance(key, str) and key in value:
            pass
        elif type(value) in (tuple, list) and type(key) is int and 0 <= key < len(value):
            pass
        else:
            _invalid("metadata residual path does not exist")
        parents.append((value, key))
        value = value[key]
    return value, parents


def _restore_metadata(meta, records):
    keys = {key.lower(): key for key in meta if isinstance(key, str)}
    if len(keys) != len(meta):
        _invalid("ambiguous metadata names")
    paths = {}
    for record in records:
        if not isinstance(record, dict):
            _invalid("invalid metadata residual record")
        fields = {"path", "residuals"} | ({"unit"} if "unit" in record else set())
        bits = _source_bits(record, fields)
        path = record["path"]
        if (
            not isinstance(path, list) or not path or type(path[0]) is not str
            or any(type(key) not in (str, int) for key in path)
            or path[0].lower() not in keys or path[0].lower() == "extended_precision"
            or not isinstance(record["residuals"], list)
        ):
            _invalid("invalid metadata residual path or parts")
        path = (keys[path[0].lower()], *path[1:])
        if path in paths:
            _invalid("duplicate metadata residual path")
        paths[path] = (record, bits)
    if any(path[:size] in paths for path in paths for size in range(1, len(path))):
        _invalid("overlapping metadata residual paths")

    for path, (record, bits) in paths.items():
        value, parents = _metadata_path(meta, path)
        if isinstance(value, Masked) or np.ma.isMaskedArray(value):
            _invalid("masked metadata residual value")
        quantity = isinstance(value, u.Quantity)
        if quantity != ("unit" in record) or (quantity and record["unit"] != value.unit.to_string()):
            _invalid("metadata residual unit differs from the original")
        parts = [value.value if quantity else value, *record["residuals"]]
        rebuilt = _rebuild(parts, bits)
        replacement = (
            u.Quantity(rebuilt, value.unit, copy=False) if quantity
            else rebuilt[()] if rebuilt.ndim == 0 and not isinstance(value, np.ndarray)
            else rebuilt
        )
        for container, key in reversed(parents):
            if type(container) is tuple:
                replaced = list(container)
                replaced[key] = replacement
                replacement = tuple(replaced)
            else:
                container[key] = replacement
                replacement = container


def restore_event_precision(table):
    """Consume only verified, exactly representable splits from the exporter."""
    # Ordinary external tables do not need the export services or their
    # optional scientific dependencies just to open a native event list.
    if "extended_precision" not in table.meta:
        if any(_is_residual_column(column) for column in table.itercols()):
            _invalid("metadata describing the residual columns is missing")
        return

    from .io_utility_service import (
        EXTENDED_PRECISION_META_KEY,
        EXTENDED_PRECISION_RECONSTRUCTION,
        EXTENDED_PRECISION_SCHEMA,
        MAX_EXPORT_CELLS,
        MAX_EXPORT_COLUMNS,
        MAX_EXPORT_ESTIMATED_BYTES,
        MAX_EXPORT_ROWS,
        _estimated_value_bytes,
    )

    schema = table.meta[EXTENDED_PRECISION_META_KEY]
    if (
        not isinstance(schema, dict)
        or set(schema) != {"schema", "reconstruction", "columns", "metadata"}
        or schema["schema"] != EXTENDED_PRECISION_SCHEMA
        or schema["reconstruction"] != EXTENDED_PRECISION_RECONSTRUCTION
        or not isinstance(schema["columns"], dict)
        or not isinstance(schema["metadata"], list)
        or not (schema["columns"] or schema["metadata"])
    ):
        _invalid("unknown or incomplete schema")
    if (
        len(table) > MAX_EXPORT_ROWS or len(table.colnames) > MAX_EXPORT_COLUMNS
        or len(table) * len(table.colnames) > MAX_EXPORT_CELLS
    ):
        _invalid("split table exceeds the export size limits")
    try:
        metadata_bytes = _estimated_value_bytes(table.meta, MAX_EXPORT_ESTIMATED_BYTES)
    except (ValueError, RecursionError) as error:
        raise EventTableError("Invalid metadata in the split precision event table.") from error
    if metadata_bytes > MAX_EXPORT_ESTIMATED_BYTES:
        _invalid("split metadata exceeds the export size limit")
    _restore_columns(table, schema["columns"])
    _restore_metadata(table.meta, schema["metadata"])
    del table.meta[EXTENDED_PRECISION_META_KEY]
