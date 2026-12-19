"""Independent readers of complete pulsar exports and original input clocks."""

import json

from astropy import units as u
from astropy.io import fits
from astropy.table import Table
import numpy as np


def _plain(value):
    if isinstance(value, np.ndarray):
        return [_plain(item) for item in value]
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def _read_export(path, format_name):
    """Independent readers, including FITS checksums and JSON matrix cells."""
    if format_name == "ecsv":
        table = Table.read(path, format="ascii.ecsv")
        return table, table.meta
    if format_name == "json":
        payload = json.loads(path.read_text())
        assert payload["schema"] == "stingray-explorer.tabular.v1"
        table = Table()
        for name, values in payload["columns"].items():
            array = np.asarray(values)
            if array.dtype.kind == "O":
                mask = np.asarray(
                    [item is None for item in array.flat], dtype=bool
                ).reshape(array.shape)
                assert np.any(mask), "Unexpected object-valued scientific export"
                numeric = np.asarray(
                    [0 if item is None else item for item in array.flat], dtype=float
                ).reshape(array.shape)
                table[name] = np.ma.array(numeric, mask=mask)
            else:
                table[name] = array
            unit = payload["column_units"].get(name)
            if unit:
                table[name].unit = u.Unit(unit)
        return table, payload["metadata"]
    with fits.open(path, memmap=False, checksum=True) as archive:
        for hdu in archive:
            assert hdu.verify_checksum() == 1
            assert hdu.verify_datasum() == 1
        table = Table(archive[1].data)
        for column in archive[1].columns:
            values = np.asarray(table[column.name])
            if values.dtype.kind == "f" and np.any(np.isnan(values)):
                table[column.name] = np.ma.masked_invalid(values)
            if column.unit:
                table[column.name].unit = u.Unit(column.unit)
        metadata = json.loads(archive["METADATA"].data["JSON"][0])
    return table, metadata


def _assert_complete_export(record, table, metadata):
    """Every numerical array must occur as an original column or auxiliary axis."""
    assert metadata["schema"] == record["schema"]
    full_metadata = metadata["pulsar_product"]
    assert full_metadata["kind"] == record["kind"]
    np.testing.assert_array_equal(table["index"], np.arange(len(table)))
    for key in (
        "name",
        "result_id",
        "backend_session_id",
        "created_at",
        "source_event_list",
        "settings",
        "algorithm",
        "input_summary",
        "inference",
        "candidates",
        "warnings",
        "limitations",
        "public_api_calls",
        "provenance",
    ):
        assert full_metadata[key] == _plain(record[key])
    auxiliary = full_metadata["axes_and_auxiliary_arrays"]
    for key, values in record["arrays"].items():
        if key in table.colnames:
            assert np.shape(table[key]) == np.shape(values)
            actual = np.ma.asarray(table[key])
            mask = np.ma.getmaskarray(actual)
            if np.any(mask):
                assert key in {"rate", "rate_error", "rate_matrix", "rate_error_matrix"}
                flag_key = (
                    "valid_exposure_matrix"
                    if key.endswith("_matrix")
                    else "valid_exposure"
                )
                valid = np.asarray(record["arrays"][flag_key], dtype=bool)
                np.testing.assert_array_equal(mask, ~valid)
                np.testing.assert_array_equal(
                    actual.data[valid], np.asarray(values)[valid]
                )
            else:
                np.testing.assert_array_equal(np.asarray(actual), values)
        else:
            assert key in auxiliary, f"Full scientific array {key} omitted from export"
            np.testing.assert_array_equal(auxiliary[key], values)
    for key in ("time", "gti"):
        expected = record["input_snapshot"][key]
        encoded = full_metadata["input_snapshot"][key]
        if expected is None:
            assert encoded is None
        else:
            assert encoded["encoding"] == "exact-decimal-numeric-array.v1"
            assert encoded["dtype"] == expected.dtype.str
            assert encoded["shape"] == list(expected.shape)
            assert all(isinstance(value, str) for value in encoded["decimal"])
            restored = np.asarray(encoded["decimal"], dtype=expected.dtype).reshape(
                expected.shape
            )
            np.testing.assert_array_equal(restored, expected)
    for key in ("identity", "metadata", "source_digest"):
        assert full_metadata["input_snapshot"][key] == _plain(
            record["input_snapshot"][key]
        )
    if record["kind"] == "pulsar_search":
        for key in ("local_p_values", "local_log_p_values"):
            original = record["inference"][key]
            actual = np.ma.asarray(table[key])
            missing = np.asarray([item is None for item in original])
            np.testing.assert_array_equal(np.ma.getmaskarray(actual), missing)
            expected = np.asarray([0 if item is None else item for item in original])
            np.testing.assert_array_equal(actual.data[~missing], expected[~missing])
