"""Independent readers reconstruct complete dynamical grids from real exports."""

import copy
import json

import numpy as np
import pytest
from astropy import units as u
from astropy.io import fits
from astropy.table import Table

from services import io_utility_service as io_module
from services.io_utility_service import IOUtilityService
from services.project_service import ProjectService
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.extended_precision import rebuild_column
from tests.test_io_utility_service import TEST_SECRET, make_grant


class _AllocationGuard(np.ndarray):
    """A real numeric source whose full export allocation is observable."""

    def ravel(self, *args, **kwargs):
        raise AssertionError("The complete grid was flattened before admission")

    def __deepcopy__(self, memo):
        raise AssertionError("The complete grid was copied before admission")


@pytest.fixture(autouse=True)
def file_grant_secret(monkeypatch):
    monkeypatch.setenv("STINGRAY_FILE_GRANT_SECRET", TEST_SECRET)


@pytest.fixture()
def dynamical_state(loaded_state):
    # Instrument rounding produces actual scientific warnings; the export must
    # retain them instead of inventing an empty wrapper warning list.
    loaded_state.get_event_data("ev1").dt = 0.01
    result = SpectrumService(loaded_state).create_dynamical_power_spectrum(
        "ev1", 0.0625, 8, norm="frac", output_name="dynamic"
    )
    assert result["success"], result
    assert loaded_state.get_spectrum_data("dynamic").result_identity["warnings"]
    # A browser projection is a disposable display value. Its replacement must
    # never become the source of a scientific export.
    result["data"]["dyn_ps"] = [[-12345.0]]
    return loaded_state


def _export(state, destination, format_name, *, expected_id=None):
    spectrum = state.get_spectrum_data("dynamic")
    if expected_id is None:
        expected_id = spectrum.result_identity["result_id"]
    return IOUtilityService(state).export_object(
        "spectrum",
        "dynamic",
        format_name,
        str(destination),
        make_grant(destination, "write"),
        expected_result_id=expected_id,
    )


def _read_independently(path, format_name):
    """Use format libraries, never the application's projection or verifier."""
    if format_name in {"csv", "ecsv"}:
        table = Table.read(path, format=f"ascii.{format_name}")
        metadata = table.meta if format_name == "ecsv" else None
    elif format_name == "fits":
        with fits.open(path, checksum=True, memmap=False) as hdul:
            assert all(hdu.verify_checksum() == 1 for hdu in hdul)
            table = Table(hdul[1].data)
            for column in hdul[1].columns:
                if column.unit:
                    table[column.name].unit = u.Unit(column.unit)
            metadata = json.loads(hdul["METADATA"].data["JSON"][0])
    elif format_name == "hdf5":
        table = Table.read(path, format="hdf5", path="stingray_explorer/table")
        metadata = table.meta
    else:
        payload = json.loads(path.read_text())
        assert payload["schema"] == "stingray-explorer.tabular.v1"
        assert payload["row_count"] == len(payload["columns"]["power"])
        table = Table(payload["columns"])
        for name, unit in payload["column_units"].items():
            if unit is not None:
                table[name].unit = u.Unit(unit)
        metadata = payload["metadata"]
    return table, metadata


@pytest.mark.parametrize(
    "cap,limit,reason",
    [
        ("MAX_EXPORT_COLUMNS", 2, "projected columns"),
        ("MAX_EXPORT_CELLS", 10, "projected cells"),
        ("MAX_EXPORT_ESTIMATED_BYTES", 10, "projection exceeds"),
    ],
)
def test_long_form_projection_caps_apply_before_scientific_copy(
    dynamical_state, tmp_path, monkeypatch, cap, limit, reason
):
    def forbidden_copy(*args, **kwargs):
        raise AssertionError("A refused projection must not copy the scientific grid")

    monkeypatch.setattr(io_module, cap, limit)
    monkeypatch.setattr(dynamical_state, "copy_spectrum_data", forbidden_copy)
    destination = tmp_path / "bounded-grid.ecsv"
    exported = _export(dynamical_state, destination, "ecsv")
    assert not exported["success"], exported
    assert reason in exported["error"], exported
    assert not destination.exists()


@pytest.mark.parametrize("format_name", ["csv", "ecsv", "json", "fits", "hdf5"])
def test_every_original_dynamical_cell_and_coordinate_survives_export(
    dynamical_state, tmp_path, format_name
):
    if format_name == "hdf5" and io_module._optional_hdf5_runtime()[0] is None:
        pytest.skip("Optional h5py runtime is unavailable")
    spectrum = dynamical_state.get_spectrum_data("dynamic")
    matrix = spectrum.dyn_ps.copy()
    frequencies = spectrum.freq.copy()
    times = spectrum.time.copy()
    identity = copy.deepcopy(spectrum.result_identity)
    # Exported provenance describes the input used for this calculation, even
    # if the currently loaded observation later acquires different metadata.
    dynamical_state.get_event_data("ev1").mission = "changed-after-calculation"
    destination = tmp_path / f"complete-grid.{format_name}"
    exported = _export(dynamical_state, destination, format_name)
    assert exported["success"], exported
    assert exported["data"]["verified"] is True
    assert exported["data"]["row_count"] == matrix.size
    assert exported["data"]["result_id"] == identity["result_id"]

    table, metadata = _read_independently(destination, format_name)
    assert len(table) == matrix.size
    assert set(table.colnames) >= {
        "frequency_index",
        "time_index",
        "freq",
        "time",
        "power",
    }
    # Reconstruct by the coordinates actually written, rather than trusting
    # row ordering or calling the implementation's flattening helper.
    frequency_indices = np.asarray(table["frequency_index"], dtype=int)
    time_indices = np.asarray(table["time_index"], dtype=int)
    assert len(set(zip(frequency_indices, time_indices, strict=True))) == matrix.size
    grid_frequency, grid_time = np.meshgrid(
        np.arange(len(frequencies)), np.arange(len(times)), indexing="ij"
    )
    assert set(zip(frequency_indices, time_indices, strict=True)) == set(
        zip(grid_frequency.flat, grid_time.flat, strict=True)
    )
    reconstructed = np.empty_like(matrix)
    reconstructed[frequency_indices, time_indices] = table["power"]
    np.testing.assert_array_equal(reconstructed, matrix)
    np.testing.assert_array_equal(
        rebuild_column(table, "freq"), frequencies[frequency_indices]
    )
    np.testing.assert_array_equal(rebuild_column(table, "time"), times[time_indices])
    np.testing.assert_array_equal(spectrum.dyn_ps, matrix)
    assert spectrum.result_identity == identity
    if format_name == "csv":
        assert any("metadata" in warning for warning in exported["data"]["warnings"])
    else:
        assert table["freq"].unit == u.Hz
        assert table["time"].unit == u.s
        assert table["power"].unit == u.Hz**-1
        assert metadata["result_identity"] == identity
        assert metadata["warnings"] == identity["warnings"]
        assert "changed-after-calculation" not in json.dumps(metadata)
        layout = metadata["dynamical_layout"]
        assert layout["full_shape"] == list(matrix.shape)
        assert layout["axis_order"] == ["frequency", "time"]
        assert layout["flattening"] == "C"


@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_fresh_session_project_reopen_keeps_full_grid_available_to_export(
    dynamical_state, tmp_path, format_name
):
    spectrum = dynamical_state.get_spectrum_data("dynamic")
    matrix = spectrum.dyn_ps.copy()
    identity = copy.deepcopy(spectrum.result_identity)
    project = tmp_path / "complete-grid.srproj"
    saved = ProjectService(dynamical_state).save(
        str(project), make_grant(project, "write"), {}
    )
    assert saved["success"], saved
    restored = StateManager()
    opened = ProjectService(restored).reopen(str(project), make_grant(project, "read"))
    assert opened["success"], opened
    spectrum = restored.get_spectrum_data("dynamic")
    np.testing.assert_array_equal(spectrum.dyn_ps, matrix)
    assert spectrum.result_identity == identity
    destination = tmp_path / f"reopened-grid.{format_name}"
    exported = _export(restored, destination, format_name)
    assert exported["success"], exported
    table, metadata = _read_independently(destination, format_name)
    reconstructed = np.empty_like(matrix)
    reconstructed[
        np.asarray(table["frequency_index"], dtype=int),
        np.asarray(table["time_index"], dtype=int),
    ] = table["power"]
    np.testing.assert_array_equal(reconstructed, matrix)
    assert metadata["result_identity"] == identity


def test_dynamical_export_refuses_overwrite_and_stale_identity(
    dynamical_state, tmp_path
):
    path = tmp_path / "existing.ecsv"
    path.write_bytes(b"existing scientific result")
    overwrite = _export(dynamical_state, path, "ecsv")
    assert not overwrite["success"], overwrite
    assert path.read_bytes() == b"existing scientific result"
    stale_path = tmp_path / "stale.ecsv"
    stale = _export(dynamical_state, stale_path, "ecsv", expected_id="old-result-id")
    assert not stale["success"], stale
    assert not stale_path.exists()
    assert list(tmp_path.glob(".stingray-export-*")) == []


def test_dynamical_flattened_row_cap_is_checked_before_projection(
    dynamical_state, tmp_path, monkeypatch
):
    spectrum = dynamical_state.get_spectrum_data("dynamic")
    spectrum.dyn_ps = spectrum.dyn_ps.view(_AllocationGuard)
    monkeypatch.setattr(io_module, "MAX_EXPORT_ROWS", spectrum.dyn_ps.size - 1)
    path = tmp_path / "over-cap.ecsv"
    exported = _export(dynamical_state, path, "ecsv")
    assert not exported["success"], exported
    assert "cap" in exported["message"].lower()
    assert not path.exists()
    assert list(tmp_path.glob(".stingray-export-*")) == []


def test_catalog_validates_dynamical_formats_without_expanding_the_grid(
    dynamical_state,
):
    spectrum = dynamical_state.get_spectrum_data("dynamic")
    spectrum.dyn_ps = spectrum.dyn_ps.view(_AllocationGuard)
    result = IOUtilityService(dynamical_state).list_exportable_objects()
    assert result["success"], result
    entry = next(
        item for item in result["data"]["objects"] if item["name"] == "dynamic"
    )
    assert entry["exportable"] is True, entry
    assert set(entry["formats"]) >= {"ecsv", "json", "fits"}
    assert entry["row_count"] == spectrum.dyn_ps.size


def test_malformed_dynamical_axes_are_not_partially_exported(dynamical_state, tmp_path):
    spectrum = dynamical_state.get_spectrum_data("dynamic")
    spectrum.time = spectrum.time[:-1]
    path = tmp_path / "invalid-grid.fits"
    exported = _export(dynamical_state, path, "fits")
    assert not exported["success"], exported
    assert not path.exists()
    assert list(tmp_path.glob(".stingray-export-*")) == []
