"""Extended-precision (np.longdouble wider than float64) export round trips.

On Linux ``np.longdouble`` is 80-bit x87 (x86_64) or IEEE binary128 (aarch64),
and Stingray keeps times in it.  No export format stores that type portably,
so every export writes it as float64 parts whose exact sum is the source
value.  Where ``np.longdouble`` is float64 (macOS arm64, Windows) the same
tests check that exports are unchanged.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

import numpy as np
import pytest
from astropy import units as u
from astropy.io import fits
from astropy.table import Column, MaskedColumn, Table

import services.io_utility_service as io_module
from services.io_utility_service import IOUtilityService
from services.state_manager import StateManager
from tests.extended_precision import rebuild_column as rebuild
from tests.extended_precision import rebuild_metadata
from tests.mission_nicer import reference_events as nicer_events
from tests.mission_rxte import observed_window
from tests.mission_session import grant, grant_session as grant_session

WIDE = np.finfo(np.longdouble).nmant > np.finfo(np.float64).nmant
LD = np.longdouble


@lru_cache(maxsize=1)
def measured_clock():
    """Four actual NICER photons in one declared GTI, rebased to its integer day."""
    source = nicer_events()
    edges = np.searchsorted(source.time, source.gti)
    interval = np.flatnonzero(edges[:, 1] - edges[:, 0] >= 4)[0]
    first = edges[interval, 0]
    events = source.apply_mask(slice(first, first + 4), inplace=False)
    events.time = np.asarray(events.time, dtype=LD)
    events.gti = np.asarray(source.gti[interval:interval + 1], dtype=LD)
    epoch = LD(source.mjdref)
    integer_day = LD(int(epoch))
    shift = (epoch - integer_day) * LD(86400)
    rebased = events.change_mjdref(integer_day)
    np.testing.assert_array_equal(rebased.time, events.time + shift)
    np.testing.assert_array_equal(rebased.gti, events.gti + shift)
    np.testing.assert_array_equal(rebased.pi, source.pi[first:first + 4])
    np.testing.assert_array_equal(rebased.energy, source.energy[first:first + 4])
    assert np.all((events.time >= events.gti[0, 0]) & (events.time < events.gti[0, 1]))
    if WIDE:
        # The measured half-bin clock correction and exact rebasing must
        # exercise real extended precision on platforms that support it.
        assert _needs_residual(rebased.time)
        assert _needs_residual(rebased.gti)
    exposure = events.gti[0, 1] - events.gti[0, 0]
    mean_interval = exposure / LD(edges[interval, 1] - edges[interval, 0])
    return rebased, epoch, mean_interval


def _needs_residual(values):
    array = np.asarray(values, dtype=LD)
    return bool(np.any(array != array.astype(np.float64).astype(LD)))


def wide_times():
    return measured_clock()[0].time.copy()


def wide_gti():
    return measured_clock()[0].gti.copy()


def _expected_parts(values):
    array = np.asarray(values, dtype=LD)
    residual = array - array.astype(np.float64).astype(LD)
    if not np.any(residual != 0):
        return 1
    return 3 if _needs_residual(residual) else 2


def test_parts_are_exact_and_first_part_is_correctly_rounded():
    values = wide_times()
    parts = io_module._exact_float64_parts(values, "times")
    assert all(part.dtype == np.float64 for part in parts)
    np.testing.assert_array_equal(parts[0], values.astype(np.float64))
    total = parts[0].astype(LD)
    for part in parts[1:]:
        total = total + part.astype(LD)
    np.testing.assert_array_equal(total, values)
    assert len(parts) == _expected_parts(values)


def test_nonfinite_values_stay_in_the_first_part_with_zero_residuals():
    values = wide_times()
    # Deliberately corrupt three measured coordinates to exercise the exact
    # representation of nonfinite metadata alongside a valid arrival.
    values[:3] = [np.nan, np.inf, -np.inf]
    parts = io_module._exact_float64_parts(values, "values")
    np.testing.assert_array_equal(parts[0][:3], [np.nan, np.inf, -np.inf])
    for part in parts[1:]:
        np.testing.assert_array_equal(part[:3], [0.0, 0.0, 0.0])


@pytest.mark.parametrize("case", ["overflow", "underflow"])
def test_values_float64_cannot_hold_are_refused_not_rounded(case):
    finfo = np.finfo(LD)
    if case == "overflow":
        if finfo.max <= np.finfo(np.float64).max:
            pytest.skip("This native ABI has no finite longdouble beyond float64 range")
        value = np.ldexp(wide_times()[0], 1100)
        message = "outside the float64 range"
    else:
        if not WIDE:
            pytest.skip("This native ABI has no extended precision below float64 subnormal rounding")
        # A deliberately rescaled measured arrival is an encoding-boundary
        # control, with a residual below the smallest float64 subnormal.
        value = np.ldexp(wide_times()[0], -1097)
        assert value != LD(value.astype(np.float64))
        message = "cannot be written exactly"
    with pytest.raises(ValueError, match=message):
        io_module._exact_float64_parts(np.asarray([value]), "Column 'x'")


def test_table_split_keeps_units_order_masks_and_documents_every_split():
    events, mjdref, duration = measured_clock()
    exact = np.asarray(events.pi[:3], dtype=LD)
    inexact = wide_times()[:3]
    hidden = wide_times()[1:]
    if np.finfo(LD).max > np.finfo(np.float64).max:
        # Masked corrupt payload is not a recorded measurement.
        hidden[0] = np.ldexp(hidden[0], 1100)
    table = Table()
    table["exact"] = Column(exact, unit=u.ct)
    table["time"] = Column(inexact, unit=u.s, description="event times")
    table["masked"] = MaskedColumn(hidden, mask=[True, False, False], unit=u.s)
    table["PI"] = Column(events.pi[:3])
    table.meta["gti"] = wide_gti()
    table.meta["mjdref"] = mjdref
    table.meta["nested"] = {"values": [inexact[0], events.mission], "pair": (exact[0],)}
    table.meta["duration"] = u.Quantity(np.asarray([duration], dtype=LD), u.s)

    split = io_module._split_extended_precision(table)

    for name in ("exact", "time", "masked"):
        assert split[name].dtype == np.float64
    assert split["exact"].unit == u.ct
    assert split["time"].unit == u.s
    assert split["time"].description == "event times"
    np.testing.assert_array_equal(split["exact"], exact.astype(np.float64))
    np.testing.assert_array_equal(rebuild(split, "time"), inexact)
    assert list(split["masked"].mask) == [True, False, False]
    np.testing.assert_array_equal(rebuild(split, "masked")[1:], hidden[1:])
    np.testing.assert_array_equal(rebuild_metadata(split.meta, "gti"), wide_gti())
    np.testing.assert_array_equal(rebuild_metadata(split.meta, "mjdref"), mjdref)
    np.testing.assert_array_equal(rebuild_metadata(split.meta, "duration"), [duration])
    assert split.meta["gti"].dtype == np.float64
    assert np.asarray(split.meta["mjdref"]).dtype.itemsize == 8
    assert isinstance(split.meta["nested"]["pair"], tuple)
    assert split.meta["nested"]["values"][1] == events.mission
    assert split.meta["duration"].unit == u.s
    assert split.meta["duration"].dtype == np.float64

    if not WIDE:
        assert split.colnames == ["exact", "time", "masked", "PI"]
        assert "extended_precision" not in split.meta
        return
    residual_count = _expected_parts(inexact) - 1
    masked_count = _expected_parts(hidden[1:]) - 1
    time_parts = ["time"] + [f"time_residual{k}" for k in range(1, residual_count + 1)]
    assert split.colnames[1 : 2 + residual_count] == time_parts
    assert "exact_residual1" not in split.colnames
    for name in time_parts[1:]:
        assert split[name].unit == u.s
    for name in [f"masked_residual{k}" for k in range(1, masked_count + 1)]:
        assert list(split[name].mask) == [True, False, False]
    record = split.meta["extended_precision"]
    assert record["schema"] == io_module.EXTENDED_PRECISION_SCHEMA
    assert record["columns"]["time"]["parts"] == time_parts
    assert record["columns"]["time"]["source_dtype"] == str(np.dtype(LD))
    assert record["columns"]["time"]["source_mantissa_bits"] == np.finfo(LD).nmant + 1
    assert "exact" not in record["columns"]
    paths = [entry["path"] for entry in record["metadata"]]
    for path, value in (
        (["gti"], wide_gti()), (["mjdref"], mjdref),
        (["nested", "values", 0], inexact[0]), (["duration"], duration),
    ):
        assert (path in paths) is _needs_residual(value)
    np.testing.assert_array_equal(
        rebuild_metadata(split.meta, "nested", "values", 0), inexact[0],
    )


def test_residual_name_collision_and_reserved_key_are_refused():
    if WIDE:
        table = Table({"time": wide_times(), "time_residual1": measured_clock()[0].pi})
        with pytest.raises(ValueError, match="already in use"):
            io_module._split_extended_precision(table)
    reserved = Table({"time": wide_times()[:2]})
    reserved.meta["extended_precision"] = {}
    with pytest.raises(ValueError, match="reserves the top-level metadata key"):
        io_module._split_extended_precision(reserved)


def wide_state():
    state = StateManager()
    events = measured_clock()[0].apply_mask(slice(None), inplace=False)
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
def test_event_times_and_gtis_survive_every_format_exactly(tmp_path, export_format, grant_session):
    if export_format == "hdf5" and io_module._optional_hdf5_runtime()[0] is None:
        pytest.skip("Optional h5py runtime is unavailable")
    grant_session.submit(_event_times_and_gtis_survive_every_format, tmp_path, export_format).result(timeout=60)


def _event_times_and_gtis_survive_every_format(tmp_path, export_format):
    state = wide_state()
    path = tmp_path / f"events{io_module.EXPORT_EXTENSIONS[export_format]}"
    result = IOUtilityService(state).export_object(
        "event_list", "events", export_format, str(path), grant(path, "write")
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
    source = state.get_event_data("events")
    np.testing.assert_array_equal(source.time, wide_times())
    np.testing.assert_array_equal(source.gti, wide_gti())
    np.testing.assert_array_equal(table["pi"], source.pi)
    np.testing.assert_array_equal(table["energy"], source.energy)


def test_inexact_fill_value_of_a_masked_wide_column_is_refused():
    values = wide_times()
    fill_value = values[0]
    if WIDE:
        inexact = values != values.astype(np.float64).astype(LD)
        fill_value = values[np.flatnonzero(inexact)[0]]
    table = Table()
    table["value"] = MaskedColumn(
        values[:2], mask=[True, False], fill_value=fill_value,
    )
    if not WIDE:
        assert io_module._split_extended_precision(table)["value"].dtype == LD
        return
    with pytest.raises(ValueError, match="fill value that float64"):
        io_module._split_extended_precision(table)
    exact_fill = Table()
    exact_fill["value"] = MaskedColumn(
        wide_times()[:2], mask=[True, False], fill_value=LD(measured_clock()[0].pi[0])
    )
    assert io_module._split_extended_precision(exact_fill)["value"].fill_value == measured_clock()[0].pi[0]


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
        {"segment_start": values, "PI": measured_clock()[0].pi[:3]}, "analysis_result"
    )
    np.testing.assert_array_equal(rebuild(table, "segment_start")[[0, 2]], expected)
    assert list(table["segment_start"].mask) == [False, True, False]


def test_dynamical_parameters_keep_extended_precision_for_the_split():
    from services.spectrum_products import _export_scalar

    # Rate of actual measured M82 photons in the exact selected good time.
    observed = observed_window()
    meanrate = LD(len(observed.time)) / LD(np.diff(observed.gti)[0, 0])
    kept = _export_scalar(meanrate)
    assert kept == meanrate
    assert type(kept) is (LD if WIDE else float)
    assert _export_scalar(np.float64(0.5)) == 0.5
    assert _export_scalar(LD("nan")) is None
    from stingray import Powerspectrum

    spectrum = Powerspectrum(observed.to_lc(dt=0.5), norm="leahy")
    table = Table({"power": spectrum.power[:1]})
    table.meta["dynamical_parameters"] = {"meanrate": kept}
    split = io_module._split_extended_precision(table)
    assert rebuild_metadata(split.meta, "dynamical_parameters", "meanrate") == meanrate


def test_export_result_names_split_columns_in_a_warning(tmp_path, grant_session):
    grant_session.submit(_export_result_names_split_columns, tmp_path).result(timeout=60)


def _export_result_names_split_columns(tmp_path):
    path = tmp_path / "events.csv"
    result = IOUtilityService(wide_state()).export_object(
        "event_list", "events", "csv", str(path), grant(path, "write")
    )
    assert result["success"], result
    split_warning = [
        w for w in result["warnings"] if "time_residual1" in w or "'time'" in w
    ]
    assert bool(split_warning) == WIDE


def test_genuine_x87_epoch_splits_exactly_on_its_native_numeric_abi():
    from services import project_archive
    from tests.mission_rxte import reference_events
    from tests.test_project_numeric_platforms import intel_archive

    with intel_archive("epoch") as archive:
        manifest = json.loads(archive.read("manifest.json"))
        reference = manifest["refs"]["epoch"]
        descriptor = manifest["arrays"][reference["$array_file"]]
        if project_archive.compatible_numeric_dtype(descriptor) is None:
            # The original x87 bytes cannot be reconstructed at this ABI's
            # precision. The native reader must refuse rather than round them.
            with pytest.raises(ValueError, match="cannot be represented exactly"):
                project_archive.verify(archive, allocating=True)
            return
        verified = project_archive.verify(archive)
        measured = project_archive.ArrayReader(archive, verified)(reference)
        np.testing.assert_array_equal(measured, reference_events().mjdref)
        assert _needs_residual(measured)
        parts = io_module._exact_float64_parts(np.asarray(measured), "measured M82 epoch")
        np.testing.assert_array_equal(parts[0], np.asarray(measured).astype(np.float64))
        assert len(parts) == 2
        np.testing.assert_array_equal(parts[0].astype(LD) + parts[1].astype(LD), measured)
