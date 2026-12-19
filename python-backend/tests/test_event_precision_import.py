"""Re-import portable split records from actual measured mission clocks."""

from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import numpy as np
import pytest
from astropy import units as u
from astropy.table import Column, Table

from services.data_service import DataService
from services.io_utility_service import IOUtilityService
from services.state_manager import StateManager
from tests.extended_precision import rebuild_column, rebuild_metadata
from tests.mission_rxte import observed_window
from tests.mission_session import grant, grant_session as grant_session
from tests.test_extended_precision_export import WIDE, measured_clock


FIXTURE = Path(__file__).parent / "fixtures" / "nicer_x87_event_export.ecsv"
SHA256 = "cf06b0c20ee84165e490213bf7cacaddee916145b45b9d2cd9dca511a6762401"


def precision_events():
    events, epoch, mean_interval = measured_clock()
    events = deepcopy(events)
    exposure = events.gti[0, 1] - events.gti[0, 0]
    # A dimensionless, signed time offset derived from these same measured
    # arrivals and their declared exposure. Its first value is negative zero.
    offsets = -(events.time - events.time[0]) / exposure
    assert np.signbit(offsets[0])
    mask = np.arange(len(offsets)) == 2
    events.signed_offset = np.ma.array(offsets, mask=mask)
    events.precision_context = {
        "epoch": epoch,
        "offsets": u.Quantity(offsets.copy(), u.dimensionless_unscaled),
        "mean_interval": (mean_interval,),
    }
    return events


def write_precision_export(path, fmt):
    source = precision_events()
    state = StateManager()
    state.add_event_data("measured", source)
    source_id = state.get_event_identity("measured")
    receipt = IOUtilityService(state).export_object(
        "event_list", "measured", fmt, str(path), grant(path, "write"), source_id,
    )
    assert receipt["success"], receipt
    return source, state, source_id


@pytest.mark.parametrize("fmt", ["ecsv", "hdf5"])
def test_identified_measured_splits_reimport_exactly_on_native_platform(tmp_path, fmt, grant_session):
    if fmt == "hdf5":
        pytest.importorskip("h5py")
    grant_session.submit(_native_roundtrip, tmp_path, fmt).result(timeout=60)


def _native_roundtrip(tmp_path, fmt):
    path = tmp_path / ("identified." + fmt)
    source, state, source_id = write_precision_export(path, fmt)
    table = Table.read(
        path, format="ascii.ecsv" if fmt == "ecsv" else "hdf5",
        **({} if fmt == "ecsv" else {"path": "stingray_explorer/table"}),
    )
    assert ("extended_precision" in table.meta) == WIDE
    assert ("time_residual1" in table.colnames) == WIDE
    if WIDE:
        assert "signed_offset_residual1" in table.colnames
        assert np.signbit(table["signed_offset"][0])
    original_bytes = path.read_bytes()
    result = DataService(state).load_event_list(str(path), "restored", file_grant=grant(path, "read"))
    assert result["success"], result
    restored = state.get_event_data("restored")
    for key in ("time", "gti", "dt", "mjdref", "pi", "energy", "timesys", "timeref", "mission", "instr"):
        np.testing.assert_array_equal(getattr(restored, key), getattr(source, key))
    np.testing.assert_array_equal(restored.signed_offset.mask, source.signed_offset.mask)
    np.testing.assert_array_equal(restored.signed_offset.compressed(), source.signed_offset.compressed())
    assert np.signbit(restored.signed_offset[0])
    assert not hasattr(restored, "extended_precision")
    assert not hasattr(restored, "time_residual1")
    assert not hasattr(restored, "signed_offset_residual1")
    for key in ("t_start", "t_stop", "timezero"):
        np.testing.assert_array_equal(getattr(restored, key), getattr(source, key))
    if "precision_context" in table.meta:
        # HDF5 exports preserve all declared metadata, including arbitrary
        # nested scientific fields omitted by Stingray's ordinary ECSV projection.
        assert restored.precision_context["offsets"].unit == u.dimensionless_unscaled
        np.testing.assert_array_equal(restored.precision_context["offsets"].value, source.precision_context["offsets"].value)
        assert np.signbit(restored.precision_context["offsets"].value[0])
        np.testing.assert_array_equal(restored.precision_context["epoch"], source.precision_context["epoch"])
        np.testing.assert_array_equal(restored.precision_context["mean_interval"], source.precision_context["mean_interval"])
    elif fmt == "hdf5":
        pytest.fail("The HDF5 export must preserve the measured precision metadata")
    assert state.get_event_identity("restored") != source_id
    assert restored.event_export_history[-1]["result_id"] == source_id
    assert path.read_bytes() == original_bytes


def captured_table():
    assert sha256(FIXTURE.read_bytes()).hexdigest() == SHA256
    table = Table.read(FIXTURE, format="ascii.ecsv")
    assert table.meta["extended_precision"]["columns"]["time"]["source_mantissa_bits"] == 64
    return table


def test_captured_measured_x87_export_imports_exactly_or_refuses_without_publication(grant_session):
    grant_session.submit(_captured_native).result(timeout=60)


def _captured_native():
    table = captured_table()
    actual = precision_events()
    np.testing.assert_array_equal(table["pi"], actual.pi)
    np.testing.assert_array_equal(table["energy"], actual.energy)
    state = StateManager()
    state.add_event_data("existing", observed_window())
    before = state.workspace_status()
    result = DataService(state).load_event_list(str(FIXTURE), "restored", file_grant=grant(FIXTURE, "read"))
    if not WIDE:
        assert not result["success"], result
        assert "represented exactly" in result["message"], result
        assert state.workspace_status() == before
        assert state.get_event_data("restored") is None
        return
    assert result["success"], result
    restored = state.get_event_data("restored")
    np.testing.assert_array_equal(restored.time, rebuild_column(table, "time"))
    np.testing.assert_array_equal(restored.gti, rebuild_metadata(table.meta, "gti"))
    np.testing.assert_array_equal(restored.pi, table["pi"])
    np.testing.assert_array_equal(restored.energy, table["energy"])
    np.testing.assert_array_equal(restored.signed_offset.mask, table["signed_offset"].mask)
    visible = ~restored.signed_offset.mask
    np.testing.assert_array_equal(
        restored.signed_offset[visible], rebuild_column(table, "signed_offset")[visible]
    )
    assert np.signbit(restored.signed_offset[0])
    for key in ("t_start", "t_stop", "timezero"):
        np.testing.assert_array_equal(getattr(restored, key), rebuild_metadata(table.meta, key))
    assert restored.event_export_history == table.meta["event_export_history"]
    if np.finfo(np.longdouble).nmant + 1 == 64:
        # With the same numerical representation, the capture also matches
        # the independently decoded and rebased photons from the original FITS.
        np.testing.assert_array_equal(restored.time, actual.time)
        np.testing.assert_array_equal(restored.gti, actual.gti)
        np.testing.assert_array_equal(restored.signed_offset.compressed(), actual.signed_offset.compressed())


@pytest.mark.parametrize(
    "damage", [
        "int_main", "float32_residual", "unit", "mask", "missing_column", "orphan",
        "duplicate_path", "missing_path", "wrong_shape", "noncanonical",
        "source_bits", "metadata_unit", "missing_schema",
    ]
)
def test_malformed_measured_split_table_is_refused_without_publication(tmp_path, damage, grant_session):
    if damage == "metadata_unit":
        pytest.importorskip("h5py")
    if not WIDE and damage != "missing_schema":
        pytest.skip("This corruption must be distinguished from the genuine foreign-precision value")
    grant_session.submit(_corrupted_capture, tmp_path, damage).result(timeout=60)


def _corrupted_capture(tmp_path, damage):
    if damage == "metadata_unit":
        path = tmp_path / "nested.hdf5"
        write_precision_export(path, "hdf5")
        table = Table.read(path, format="hdf5", path="stingray_explorer/table")
    else:
        table = captured_table()
    descriptor = table.meta["extended_precision"]
    record = descriptor["columns"]["time"]
    if damage == "int_main":
        table.replace_column("time", Column(table["time"].astype(np.int64), unit=table["time"].unit))
    elif damage == "float32_residual":
        table.replace_column(
            "time_residual1", Column(table["time_residual1"].astype(np.float32), unit=table["time"].unit)
        )
    elif damage == "unit":
        table["time_residual1"].unit = u.ms
    elif damage == "mask":
        # A recorded masked auxiliary column owns the same missing-value mask
        # in every part. Corrupt the mask of a genuinely observed cell.
        table["signed_offset_residual1"].mask[0] = True
    elif damage == "missing_column":
        table.remove_column("time_residual1")
    elif damage == "orphan":
        del descriptor["columns"]["time"]
    elif damage == "duplicate_path":
        descriptor["metadata"].append(deepcopy(descriptor["metadata"][0]))
    elif damage == "missing_path":
        descriptor["metadata"][0]["path"] = ["no_such_clock_field"]
    elif damage == "wrong_shape":
        gti = next(item for item in descriptor["metadata"] if item["path"] == ["gti"])
        gti["residuals"][0] = np.asarray(gti["residuals"][0]).reshape(-1)
    elif damage == "noncanonical":
        table["time_residual1"][0] = table["time"][0]
    elif damage == "source_bits":
        record["source_mantissa_bits"] = 52
    elif damage == "metadata_unit":
        unit = next(item for item in descriptor["metadata"] if "unit" in item)
        unit["unit"] = "s"
    else:
        del table.meta["extended_precision"]
    path = tmp_path / "corrupted.ecsv"
    table.write(path, format="ascii.ecsv")
    state = StateManager()
    state.add_event_data("existing", observed_window())
    before = state.workspace_status()
    result = DataService(state).load_event_list(str(path), "refused", file_grant=grant(path, "read"))
    assert not result["success"], result
    expected = {
        "int_main": "original float64 storage",
        "float32_residual": "original float64 storage",
        "unit": "units or masks differ",
        "mask": "units or masks differ",
        "missing_column": "missing or duplicate residual columns",
        "orphan": "unlisted residual column",
        "duplicate_path": "duplicate metadata residual path",
        "missing_path": "invalid metadata residual path",
        "wrong_shape": "identically shaped float64",
        "noncanonical": "malformed or cannot be represented exactly",
        "source_bits": "unsupported source floating-point representation",
        "metadata_unit": "metadata residual unit differs",
        "missing_schema": "metadata describing the residual columns is missing",
    }
    assert expected[damage] in result["message"], result
    assert state.workspace_status() == before
    assert state.get_event_data("refused") is None
