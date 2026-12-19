"""Independent readers reconstruct complete dynamical grids from real exports."""

import copy
import json
import sys
from contextlib import contextmanager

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
from tests.mission_rxte import observed_window
from tests.mission_session import grant, grant_session as grant_session
from tests.test_rxte_dynamical_grid import dynamical_state as measured_grid


def _export(state, destination, format_name, *, expected_id=None, service=None):
    spectrum = state.get_spectrum_data("dynamic")
    if expected_id is None:
        expected_id = spectrum.result_identity["result_id"]
    return (service or IOUtilityService(state)).export_object(
        "spectrum",
        "dynamic",
        format_name,
        str(destination),
        grant(destination, "write"),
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


@contextmanager
def observe_allocations(state):
    spectrum = state.get_spectrum_data("dynamic")
    events = []

    def observe(frame, event, arg):
        if event == "call":
            if frame.f_code is state.copy_spectrum_data.__code__:
                events.append("copy")
            if frame.f_code is copy.deepcopy.__code__ and (
                frame.f_locals["x"] is spectrum
                or frame.f_locals["x"] is spectrum.dyn_ps
            ):
                events.append("deepcopy")
            if frame.f_code is io_module.dynamical_spectrum_table.__code__:
                events.append(
                    "schema" if frame.f_locals["schema_only"] else "projection"
                )
        elif (
            event == "c_call"
            and getattr(arg, "__self__", None) is spectrum.dyn_ps
            and getattr(arg, "__name__", None) == "ravel"
        ):
            events.append("flatten")

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        yield events
    finally:
        sys.setprofile(previous)


@pytest.mark.parametrize(
    "cap,limit,reason",
    [
        ("columns", 4, "projected columns"),
        ("cells", 4092 * 5 - 1, "projected cells"),
        ("bytes", 4092 * 40 - 1, "projection exceeds"),
    ],
)
def test_long_form_projection_caps_apply_before_scientific_copy(
    grant_session, tmp_path, cap, limit, reason
):
    grant_session.submit(_projection_limit, tmp_path, cap, limit, reason).result()


def _projection_limit(tmp_path, cap, limit, reason):
    state = measured_grid()
    budget = io_module.DynamicalExportBudget(**{cap: limit})
    service = IOUtilityService(state, dynamical_budget=budget)
    destination = tmp_path / "bounded-grid.ecsv"
    with observe_allocations(state) as observed:
        entry = next(
            item
            for item in service.list_exportable_objects()["data"]["objects"]
            if item["name"] == "dynamic"
        )
        assert not entry["exportable"] and reason in entry["reason"]
        exported = _export(state, destination, "ecsv", service=service)
    assert not exported["success"] and reason in exported["error"], exported
    assert observed == []
    assert not destination.exists()
    assert not list(tmp_path.glob(".stingray-export-*"))


@pytest.mark.parametrize("format_name", ["csv", "ecsv", "json", "fits", "hdf5"])
def test_every_original_dynamical_cell_and_coordinate_survives_export(
    grant_session, tmp_path, format_name
):
    if format_name == "hdf5" and io_module._optional_hdf5_runtime()[0] is None:
        pytest.skip("Optional h5py runtime is unavailable")
    grant_session.submit(_export_cells, tmp_path, format_name).result()


def _export_cells(tmp_path, format_name):
    dynamical_state = measured_grid()
    spectrum = dynamical_state.get_spectrum_data("dynamic")
    matrix = spectrum.dyn_ps.copy()
    frequencies = spectrum.freq.copy()
    times = spectrum.time.copy()
    identity = copy.deepcopy(spectrum.result_identity)
    # Exported provenance describes the input used for this calculation, even
    # if the currently loaded observation later acquires different metadata.
    source_id = dynamical_state.get_event_identity("ev1")
    assert dynamical_state.remove_event_data("ev1")
    dynamical_state.add_event_data("ev1", observed_window(pi=(64, 256)))
    assert source_id != dynamical_state.get_event_identity("ev1")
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
        assert metadata["result_identity"]["inputs"][0]["dataset_id"] == source_id
        assert metadata["result_identity"]["inputs"][0]["n_events"] == 306
        layout = metadata["dynamical_layout"]
        assert layout["full_shape"] == list(matrix.shape)
        assert layout["axis_order"] == ["frequency", "time"]
        assert layout["flattening"] == "C"


@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_fresh_session_project_reopen_keeps_full_grid_available_to_export(
    grant_session, tmp_path, format_name
):
    grant_session.submit(_reopen_full, tmp_path, format_name).result()


def _reopen_full(tmp_path, format_name):
    dynamical_state = measured_grid()
    spectrum = dynamical_state.get_spectrum_data("dynamic")
    matrix = spectrum.dyn_ps.copy()
    identity = copy.deepcopy(spectrum.result_identity)
    project = tmp_path / "complete-grid.srproj"
    saved = ProjectService(dynamical_state).save(
        str(project), grant(project, "write"), {}
    )
    assert saved["success"], saved
    restored = StateManager()
    opened = ProjectService(restored).reopen(str(project), grant(project, "read"))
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


def test_dynamical_export_refuses_overwrite_and_stale_identity(grant_session, tmp_path):
    grant_session.submit(_protect_existing, tmp_path).result()


def _protect_existing(tmp_path):
    dynamical_state = measured_grid()
    path = tmp_path / "existing.ecsv"
    original = _export(dynamical_state, path, "ecsv")
    assert original["success"], original
    before = path.read_bytes()
    overwrite = _export(dynamical_state, path, "ecsv")
    assert not overwrite["success"], overwrite
    assert path.read_bytes() == before
    other = measured_grid().get_spectrum_data("dynamic")
    stale_path = tmp_path / "stale.ecsv"
    stale = _export(
        dynamical_state,
        stale_path,
        "ecsv",
        expected_id=other.result_identity["result_id"],
    )
    assert not stale["success"], stale
    assert not stale_path.exists()
    assert list(tmp_path.glob(".stingray-export-*")) == []


def test_dynamical_flattened_row_cap_is_checked_before_projection(
    grant_session, tmp_path
):
    grant_session.submit(_row_limit, tmp_path).result()


def _row_limit(tmp_path):
    state = StateManager()
    state.add_event_data("ev1", observed_window())
    result = SpectrumService(state).create_dynamical_power_spectrum(
        "ev1", 1 / 65536, 8, norm="frac", output_name="dynamic"
    )
    assert result["success"], result["message"]
    assert (
        state.get_spectrum_data("dynamic").dyn_ps.size
        == 2097144
        > io_module.MAX_EXPORT_ROWS
    )
    path = tmp_path / "over-cap.ecsv"
    with observe_allocations(state) as observed:
        exported = _export(state, path, "ecsv")
    assert not exported["success"] and "cap" in exported["message"].lower()
    assert observed == []
    assert not path.exists()
    assert not list(tmp_path.glob(".stingray-export-*"))


def test_catalog_validates_dynamical_formats_without_expanding_the_grid():
    dynamical_state = measured_grid()
    spectrum = dynamical_state.get_spectrum_data("dynamic")
    with observe_allocations(dynamical_state) as observed:
        result = IOUtilityService(dynamical_state).list_exportable_objects()
    assert observed == ["schema"]
    assert result["success"], result
    entry = next(
        item for item in result["data"]["objects"] if item["name"] == "dynamic"
    )
    assert entry["exportable"] is True, entry
    assert set(entry["formats"]) >= {"ecsv", "json", "fits"}
    assert entry["row_count"] == spectrum.dyn_ps.size


def test_malformed_dynamical_axes_are_not_partially_exported(grant_session, tmp_path):
    grant_session.submit(_truncated_grid, tmp_path).result()


def _truncated_grid(tmp_path):
    dynamical_state = measured_grid()
    spectrum = dynamical_state.get_spectrum_data("dynamic")
    spectrum.time = spectrum.time[:-1]
    path = tmp_path / "invalid-grid.fits"
    exported = _export(dynamical_state, path, "fits")
    assert not exported["success"], exported
    assert not path.exists()
    assert list(tmp_path.glob(".stingray-export-*")) == []
