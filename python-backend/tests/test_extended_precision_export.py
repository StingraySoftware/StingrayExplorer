"""Extended-precision (np.longdouble wider than float64) export round trips.

On Linux ``np.longdouble`` is 80-bit x87 (x86_64) or IEEE binary128 (aarch64),
and Stingray keeps times in it.  No export format stores that type portably,
so every export writes it as float64 parts whose exact sum is the source
value.  Where ``np.longdouble`` is float64 (macOS arm64, Windows) the same
tests check that exports are unchanged.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np
import pytest
from astropy import units as u
from astropy.io import fits
from astropy.table import Column, MaskedColumn, Table
from stingray import EventList

import services.io_utility_service as io_module
from services.io_utility_service import IOUtilityService
from services.state_manager import StateManager
from tests.extended_precision import rebuild_column as rebuild
from tests.extended_precision import rebuild_metadata
from tests.file_grants import sign_grant

TEST_SECRET = "extended-precision-test-file-grant-secret"
WIDE = np.finfo(np.longdouble).nmant > np.finfo(np.float64).nmant
LD = np.longdouble


@pytest.fixture(autouse=True)
def file_grant_secret(monkeypatch):
    monkeypatch.setenv("STINGRAY_FILE_GRANT_SECRET", TEST_SECRET)


def write_grant(path: Path) -> str:
    return sign_grant(TEST_SECRET, path, "write", expires=int(time.time()) + 300)


def wide_times() -> np.ndarray:
    # Thirds of a second after 1e8 s need more than float64's 53 bits.
    return LD(100_000_000) + np.arange(4, dtype=LD) / LD(3)


def wide_gti() -> np.ndarray:
    return np.asarray(
        [[LD(100_000_000) - LD(1) / LD(7), LD(100_000_002) + LD(1) / LD(9)]],
        dtype=LD,
    )


def test_parts_are_exact_and_first_part_is_correctly_rounded():
    values = wide_times()
    parts = io_module._exact_float64_parts(values, "times")
    assert all(part.dtype == np.float64 for part in parts)
    np.testing.assert_array_equal(parts[0], values.astype(np.float64))
    total = parts[0].astype(LD)
    for part in parts[1:]:
        total = total + part.astype(LD)
    np.testing.assert_array_equal(total, values)
    assert len(parts) == (2 if WIDE and np.finfo(LD).nmant < 100 else 3 if WIDE else 1)


def test_nonfinite_values_stay_in_the_first_part_with_zero_residuals():
    values = np.asarray([np.nan, np.inf, -np.inf, 1.0], dtype=LD)
    if WIDE:
        values[3] = LD(1) + np.ldexp(LD(1), -60)
    parts = io_module._exact_float64_parts(values, "values")
    np.testing.assert_array_equal(parts[0][:3], [np.nan, np.inf, -np.inf])
    for part in parts[1:]:
        np.testing.assert_array_equal(part[:3], [0.0, 0.0, 0.0])


@pytest.mark.parametrize("case", ["overflow", "underflow"])
def test_values_float64_cannot_hold_are_refused_not_rounded(case):
    finfo = np.finfo(LD)
    if case == "overflow":
        if finfo.max <= np.finfo(np.float64).max:
            return  # no such value exists when longdouble is float64
        value = np.ldexp(LD(1), 1100)
        message = "outside the float64 range"
    else:
        if not WIDE:
            return
        # A float64 subnormal leading part leaves a residual of ~2**-1130,
        # below the smallest float64 subnormal.
        value = np.ldexp(LD(1) + np.ldexp(LD(1), -60), -1070)
        message = "cannot be written exactly"
    with pytest.raises(ValueError, match=message):
        io_module._exact_float64_parts(np.asarray([value]), "Column 'x'")


def test_table_split_keeps_units_order_masks_and_documents_every_split():
    exact = np.asarray([1.5, 2.25, -3.0], dtype=LD)
    inexact = wide_times()[:3]
    hidden = np.asarray([0.0, 1.0, 2.0], dtype=LD) / LD(3)
    if np.finfo(LD).max > np.finfo(np.float64).max:
        # A masked payload is not data; even an unrepresentable one is ignored.
        hidden[0] = np.ldexp(LD(1), 1100)
    table = Table()
    table["exact"] = Column(exact, unit=u.s)
    table["time"] = Column(inexact, unit=u.s, description="event times")
    table["masked"] = MaskedColumn(hidden, mask=[True, False, False], unit=u.Hz)
    table["count"] = Column([1, 2, 3])
    table.meta["gti"] = wide_gti()
    mjdref = LD(58_000) + LD(1) / LD(3)
    table.meta["mjdref"] = mjdref
    table.meta["nested"] = {"values": [LD(1) / LD(3), "label"], "pair": (LD(2),)}
    table.meta["duration"] = u.Quantity(np.asarray([LD(1) / LD(7)]), u.s)

    split = io_module._split_extended_precision(table)

    for name in ("exact", "time", "masked"):
        assert split[name].dtype == np.float64
    assert split["exact"].unit == u.s
    assert split["time"].unit == u.s
    assert split["time"].description == "event times"
    np.testing.assert_array_equal(split["exact"], exact.astype(np.float64))
    np.testing.assert_array_equal(rebuild(split, "time"), inexact)
    assert list(split["masked"].mask) == [True, False, False]
    np.testing.assert_array_equal(rebuild(split, "masked")[1:], hidden[1:])
    np.testing.assert_array_equal(rebuild_metadata(split.meta, "gti"), wide_gti())
    np.testing.assert_array_equal(rebuild_metadata(split.meta, "mjdref"), mjdref)
    assert split.meta["gti"].dtype == np.float64
    assert np.asarray(split.meta["mjdref"]).dtype.itemsize == 8
    assert isinstance(split.meta["nested"]["pair"], tuple)
    assert split.meta["nested"]["values"][1] == "label"
    assert split.meta["duration"].unit == u.s
    assert split.meta["duration"].dtype == np.float64

    if not WIDE:
        assert split.colnames == ["exact", "time", "masked", "count"]
        assert "extended_precision" not in split.meta
        return
    residual_count = 1 if np.finfo(LD).nmant < 100 else 2
    time_parts = ["time"] + [f"time_residual{k}" for k in range(1, residual_count + 1)]
    assert split.colnames[1 : 2 + residual_count] == time_parts
    assert "exact_residual1" not in split.colnames
    for name in time_parts[1:]:
        assert split[name].unit == u.s
    for name in [f"masked_residual{k}" for k in range(1, residual_count + 1)]:
        assert list(split[name].mask) == [True, False, False]
    record = split.meta["extended_precision"]
    assert record["schema"] == io_module.EXTENDED_PRECISION_SCHEMA
    assert record["columns"]["time"]["parts"] == time_parts
    assert record["columns"]["time"]["source_dtype"] == str(np.dtype(LD))
    assert record["columns"]["time"]["source_mantissa_bits"] == np.finfo(LD).nmant + 1
    assert "exact" not in record["columns"]
    paths = [entry["path"] for entry in record["metadata"]]
    assert ["gti"] in paths
    assert ["mjdref"] in paths
    assert ["nested", "values", 0] in paths
    assert ["duration"] in paths
    nested = next(e for e in record["metadata"] if e["path"] == ["nested", "values", 0])
    total = LD(split.meta["nested"]["values"][0])
    for residual in nested["residuals"]:
        total = total + LD(residual)
    assert total == LD(1) / LD(3)


def test_residual_name_collision_and_reserved_key_are_refused():
    if WIDE:
        table = Table({"time": wide_times(), "time_residual1": np.zeros(4)})
        with pytest.raises(ValueError, match="already in use"):
            io_module._split_extended_precision(table)
    reserved = Table({"time": np.zeros(2)})
    reserved.meta["extended_precision"] = {}
    with pytest.raises(ValueError, match="reserves the top-level metadata key"):
        io_module._split_extended_precision(reserved)


@pytest.fixture
def wide_state() -> StateManager:
    state = StateManager()
    events = EventList(
        time=wide_times(),
        energy=np.asarray([1.0, 2.0, 3.0, 4.0]),
        gti=wide_gti(),
        mjdref=58_000.125,
        high_precision=True,
    )
    if WIDE:
        # Keep the test meaningful: Stingray must still hold the wide type.
        assert np.asarray(events.time).dtype == np.dtype(LD)
        assert np.asarray(events.gti).dtype == np.dtype(LD)
    state.add_event_data("events", events)
    return state


def read_back(path: Path, export_format: str) -> tuple[Table, dict | None, dict]:
    """Read each format with its own library, not the application's reader."""
    gti_columns: dict = {}
    if export_format in {"csv", "ecsv"}:
        table = Table.read(path, format=f"ascii.{export_format}")
        metadata = dict(table.meta) if export_format == "ecsv" else None
    elif export_format == "fits":
        with fits.open(path, checksum=True, memmap=False) as hdul:
            assert all(hdu.verify_checksum() == 1 for hdu in hdul)
            table = Table(hdul["EVENTS"].data)
            metadata = json.loads(hdul["METADATA"].data["JSON"][0])
            gti_columns = {
                name: np.asarray(hdul["GTI"].data[name])
                for name in hdul["GTI"].columns.names
            }
    elif export_format == "hdf5":
        table = Table.read(path, format="hdf5", path="stingray_explorer/table")
        metadata = dict(table.meta)
    else:
        payload = json.loads(path.read_text(encoding="utf-8"))
        table = Table({name: values for name, values in payload["columns"].items()})
        metadata = payload["metadata"]
    return table, metadata, gti_columns


@pytest.mark.parametrize("export_format", ["csv", "ecsv", "json", "fits", "hdf5"])
def test_event_times_and_gtis_survive_every_format_exactly(
    wide_state, tmp_path, export_format
):
    if export_format == "hdf5" and io_module._optional_hdf5_runtime()[0] is None:
        pytest.skip("Optional h5py runtime is unavailable")
    path = tmp_path / f"events{io_module.EXPORT_EXTENSIONS[export_format]}"
    result = IOUtilityService(wide_state).export_object(
        "event_list", "events", export_format, str(path), write_grant(path)
    )
    assert result["success"], result

    table, metadata, gti_columns = read_back(path, export_format)
    assert np.asarray(table["time"]).dtype.newbyteorder("=") == np.float64
    np.testing.assert_array_equal(table["time"], wide_times().astype(np.float64))
    np.testing.assert_array_equal(rebuild(table, "time"), wide_times())
    assert ("time_residual1" in table.colnames) == WIDE
    if metadata is not None:
        np.testing.assert_array_equal(rebuild_metadata(metadata, "gti"), wide_gti())
        assert ("extended_precision" in metadata) == WIDE
    if export_format == "fits":
        assert ("START_residual1" in gti_columns) == WIDE
        np.testing.assert_array_equal(rebuild(gti_columns, "START"), wide_gti()[:, 0])
        np.testing.assert_array_equal(rebuild(gti_columns, "STOP"), wide_gti()[:, 1])
    # The loaded object itself is untouched by the export.
    np.testing.assert_array_equal(
        wide_state.get_event_data("events").time, wide_times()
    )


def test_inexact_fill_value_of_a_masked_wide_column_is_refused():
    table = Table()
    table["value"] = MaskedColumn(
        wide_times()[:2], mask=[True, False], fill_value=LD(1) / LD(3)
    )
    if not WIDE:
        assert io_module._split_extended_precision(table)["value"].dtype == LD
        return
    with pytest.raises(ValueError, match="fill value that float64"):
        io_module._split_extended_precision(table)
    exact_fill = Table()
    exact_fill["value"] = MaskedColumn(
        wide_times()[:2], mask=[True, False], fill_value=LD(0.25)
    )
    assert io_module._split_extended_precision(exact_fill)["value"].fill_value == 0.25


def test_nullable_analysis_column_keeps_extended_precision_for_the_split():
    values = [wide_times()[1], None, wide_times()[2]]
    normalized = io_module._analysis_column_array(
        np.asarray(values, dtype=object), "segment_start"
    )
    assert list(np.ma.getmaskarray(normalized)) == [False, True, False]
    expected = np.asarray([values[0], values[2]], dtype=LD)
    np.testing.assert_array_equal(
        np.asarray(normalized.data, dtype=LD)[[0, 2]], expected
    )
    assert normalized.dtype == (np.dtype(LD) if WIDE else np.float64)
    table = io_module._export_table_for_object(
        {"segment_start": values, "count": [1, 2, 3]}, "analysis_result"
    )
    np.testing.assert_array_equal(rebuild(table, "segment_start")[[0, 2]], expected)
    assert list(table["segment_start"].mask) == [False, True, False]


def test_dynamical_parameters_keep_extended_precision_for_the_split():
    from services.spectrum_products import _export_scalar

    meanrate = LD(100) / LD(3)
    kept = _export_scalar(meanrate)
    assert kept == meanrate
    assert type(kept) is (LD if WIDE else float)
    assert _export_scalar(np.float64(0.5)) == 0.5
    assert _export_scalar(LD("nan")) is None
    table = Table({"power": [1.0]})
    table.meta["dynamical_parameters"] = {"meanrate": kept}
    split = io_module._split_extended_precision(table)
    assert rebuild_metadata(split.meta, "dynamical_parameters", "meanrate") == meanrate


def test_export_result_names_split_columns_in_a_warning(wide_state, tmp_path):
    path = tmp_path / "events.csv"
    result = IOUtilityService(wide_state).export_object(
        "event_list", "events", "csv", str(path), write_grant(path)
    )
    assert result["success"], result
    split_warning = [
        w for w in result["warnings"] if "time_residual1" in w or "'time'" in w
    ]
    assert bool(split_warning) == WIDE
