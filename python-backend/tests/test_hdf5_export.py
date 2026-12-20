"""Verified optional HDF5 export coverage for General I/O."""

from __future__ import annotations

from tests.extended_precision import rebuild_column, rebuild_metadata
from tests.mission_rxte import observed_window, reference_events, load_observation
from tests.mission_session import grant, grant_session as grant_session

import io
import os
import warnings
from collections import UserDict
from contextlib import contextmanager
from pathlib import Path
import sys
from typing import Any

import numpy as np
import pytest
from astropy import units as u
from astropy.table import Column, MaskedColumn, Table
from astropy.utils.masked import Masked
from pydantic import ValidationError
from routes.io_utility_routes import ExportObjectRequest
from services import io_utility_service as io_module
from services.io_utility_service import (
    HDF5_MANIFEST_PATH,
    HDF5_SCHEMA,
    HDF5_TABLE_PATH,
    HDF5_UNAVAILABLE_REASON,
    HDF5_VERIFICATION_CHECKS,
    IOUtilityService,
)
from services.state_manager import StateManager
from services.mission_io_service import MissionIOService
from stingray import AveragedCrossspectrum, EventList, Lightcurve

CORE_FORMATS = ["csv", "ecsv", "json", "fits"]


def installed_h5py() -> Any:
    module, reason = io_module._optional_hdf5_runtime()
    if module is None:
        pytest.skip(reason)
    return module


def read_export(path: Path, object_type: str, object_name: str) -> Table:
    h5py_module = installed_h5py()
    with path.open("rb") as stream:
        table, _manifest = io_module._read_hdf5_table(
            stream,
            h5py_module,
            object_type=object_type,
            object_name=object_name,
        )
    return table


def assert_private_failure(path: Path, result: dict[str, Any]) -> None:
    assert result["success"] is False, result
    assert not path.exists()
    assert list(path.parent.glob(".stingray-export-*")) == []


@contextmanager
def damage_staged_hdf5(damage):
    """Damage the real private HDF5 output between writing and verification."""
    write = io_module._write_hdf5_table.__code__
    observed = False

    def profile(frame, event, result):
        nonlocal observed
        if not observed and event == "return" and frame.f_code is write:
            observed = True
            damage(frame.f_locals["stream"])

    previous = sys.getprofile()
    try:
        sys.setprofile(profile)
        yield
    finally:
        sys.setprofile(previous)
    assert observed, "The real HDF5 writer must have reached its verification boundary."


def measured_lag_table() -> Table:
    """Signed lags of genuine disjoint PCA PI bands, with explicit missing data."""
    soft, hard = (
        observed_window(pi=band) for band in ((0, 64), (64, 256))
    )
    cross = AveragedCrossspectrum.from_events(
        soft, hard, dt=0.125, segment_size=8, silent=True
    )
    lags, _ = cross.time_lag()
    # Verify the two band's Fourier phase convention separately.
    edges = np.arange(513) / 8
    a, b = [np.diff(np.searchsorted(stream.time, edges)) for stream in (soft, hard)]
    x, y = (np.fft.rfft(row.reshape(8, 64), axis=1)[:, 1:-1] for row in (a, b))
    expected = np.angle(np.mean(x.conj() * y, axis=0)) / (2 * np.pi * cross.freq)
    np.testing.assert_allclose(lags, expected, rtol=2e-13, atol=2e-13)
    lags = lags[:3].astype(">f8")
    # The second value is deliberately flagged unavailable as an unmasked NaN;
    # the first is withheld with a mask and the third is retained verbatim.
    lags[1] = np.nan
    table = Table()
    table["nullable"] = MaskedColumn(
        lags, mask=[True, False, False], fill_value=-7.25, unit=u.s,
        description="A masked lag and an unmasked NaN", meta={"role": "lag"},
    )
    table["nullable"].format = ".3f"
    table["label"] = Column([f"{value:g} Hz" for value in cross.freq[:3]])
    table["channel"] = Column(np.asarray(8 * cross.freq[:3], dtype=">u2"))
    table.meta = {
        "metadata": {"method": "cross-spectrum", "non_column_fields": ["band"]},
        "band": (float(cross.freq[0]), float(cross.freq[2])),
        "gti": soft.gti,
        "provenance": {
            "operation": "timing_time_lags",
            "source": "RXTE PCA M82 GoodXenon observation",
            "pi_ranges": [[0, 64], [64, 256]],
            "dt": 0.125,
            "segment_size": 8,
        },
    }
    return table


def measured_times(count=3):
    """Finite relative arrival times, represented at the test's float precision."""
    return np.asarray(observed_window().time[:count], dtype=np.float64)


def measured_state() -> StateManager:
    """Actual M82 mission conversion, measured partial-exposure bins and lags."""
    from tests.test_curve_transforms import install, sampled_bands

    state = StateManager()
    original = load_observation(state)
    response = MissionIOService(state).convert_pi_to_energy(
        event_list_name="m82",
        expected_dataset_id=state.get_event_identity("m82"),
        save_as="events complete",
    )
    assert response["success"], response["message"]
    derived = state.get_event_data("events complete")
    np.testing.assert_array_equal(derived.time, original.time)
    np.testing.assert_array_equal(derived.pi, original.pi)
    state.remove_event_data("m82")
    install(state, "curve complete")
    curve = state.get_lightcurve_data("curve complete")
    assert curve is not None
    observed, edges, live, source, control = sampled_bands(
        np.minimum(np.arange(10, 22), 16) / 16
    )
    np.testing.assert_array_equal(curve.counts, source)
    np.testing.assert_array_equal(curve.bg_counts, control)
    np.testing.assert_array_equal(curve.frac_exp, live)
    _ = curve.bin_lo, curve.bin_hi
    curve.header = observed.header
    # A measured detector-energy sum per selected live time, in erg/s.
    # This is an observed channel-energy rate, not a source luminosity.
    soft = observed.pi < 64
    first = np.searchsorted(observed.time[soft], edges[:-1])
    last = np.searchsorted(observed.time[soft], edges[:-1] + live * 0.5)
    energy = observed.energy[soft]
    curve.custom_flux = (np.asarray([
        energy[a:b].sum() for a, b in zip(first, last)
    ]) * u.keV / (live * 0.5 * u.s)).to(u.erg / u.s)
    excluded = (curve.time >= edges[5]) & (curve.time < edges[8])
    curve.custom_quality = np.ma.array(live, mask=excluded, fill_value=-19.0)
    curve.custom_masked_quantity = Masked(
        np.asarray(curve.time) * u.s, mask=excluded,
    )
    curve.lightcurve_provenance = {
        "operation": "time_and_pi_selection",
        "source": "RXTE PCA M82 GoodXenon observation",
    }
    state.add_analysis_result("analysis complete", measured_lag_table())
    return state


def test_hdf5_capability_and_request_contract(grant_session):
    installed_h5py()
    grant_session.submit(_hdf5_capability_and_request_contract).result(timeout=60)


def _hdf5_capability_and_request_contract():
    representative_state = measured_state()
    h5py_module = installed_h5py()
    service = IOUtilityService(representative_state)

    result = service.list_exportable_objects()

    assert result["success"], result
    data = result["data"]
    assert data["format_allowlist"] == [*CORE_FORMATS, "hdf5"]
    assert "hdf5" not in data["excluded_formats"]
    for object_type, formats in data["capability_matrix"].items():
        capability = formats["hdf5"]
        assert capability == {
            "supported": True,
            "notes": (
                "Versioned Stingray Explorer HDF5 table with a complete semantic "
                "reopen comparison before publication."
            ),
            "reason": None,
            "extensions": [".hdf5"],
            "dependency": {
                "name": "h5py",
                "available": True,
                "version": h5py_module.__version__,
            },
        }, object_type
    assert all(
        item["formats"] == [*CORE_FORMATS, "hdf5"] and item["format_reasons"] == {}
        for item in data["objects"]
    )
    request = ExportObjectRequest(
        object_type="event_list",
        object_name="events complete",
        format="hdf5",
        destination_path="/selected/events.hdf5",
        destination_grant="grant",
    )
    assert request.format == "hdf5"
    with pytest.raises(ValidationError):
        ExportObjectRequest(
            object_type="event_list",
            object_name="events complete",
            format="h5",
            destination_path="/selected/events.h5",
            destination_grant="grant",
        )


@pytest.mark.parametrize(
    ("object_type", "required_metadata"),
    [
        (
            "event_list",
            {"header", "mjdref", "mission", "instr", "t_start", "t_stop"},
        ),
        (
            "lightcurve",
            {
                "header",
                "mjdref",
                "high_precision",
                "input_counts",
                "low_memory",
                "tstart",
                "tseg",
            },
        ),
    ],
)
def test_repository_representative_scientific_file_round_trip(
    object_type: str,
    required_metadata: set[str],
) -> None:
    h5py_module = installed_h5py()
    if object_type == "event_list":
        source = reference_events()
        expected = {"time": source.time, "pi": source.pi, "energy": source.energy}
    else:
        events = observed_window()
        source = events.to_lc(dt=0.5)
        # Preserve the original observation header; early Stingray versions
        # omit it from the detached/rebased EventList.
        source.header = reference_events().header
        edges = np.arange(129) / 2
        counts = np.histogram(events.time, edges)[0]
        expected = {"time": edges[:-1] + 0.25, "counts": counts}
        assert counts.sum() == len(events.time) == 2198
    assert np.all(np.isfinite(source.time))
    assert np.all(np.diff(source.time) >= 0)
    if object_type == "lightcurve":
        assert source.time.shape == source.counts.shape
    # Linux extended-precision times are written as exact float64 parts.
    table = io_module._export_table_for_object(
        source,
        object_type,
        preserve_timing_precision=True,
    )
    table, manifest = io_module._prepare_hdf5_table(table)
    stream = io.BytesIO()

    io_module._write_hdf5_table(
        stream,
        h5py_module,
        table,
        manifest,
        object_type=object_type,
        object_name="representative",
    )
    stream.seek(0)
    reopened, reopened_manifest = io_module._read_hdf5_table(
        stream,
        h5py_module,
        object_type=object_type,
        object_name="representative",
    )

    assert required_metadata <= set(reopened.meta)
    assert reopened_manifest == manifest
    assert io_module._verify_hdf5_table(table, reopened) == HDF5_VERIFICATION_CHECKS
    for name, values in expected.items():
        np.testing.assert_array_equal(rebuild_column(reopened, name), values)
    np.testing.assert_array_equal(rebuild_metadata(reopened.meta, "gti"), source.gti)
    assert rebuild_metadata(reopened.meta, "mjdref") == source.mjdref


def test_hdf5_event_list_round_trip_preserves_all_fields_and_provenance(tmp_path, grant_session):
    installed_h5py()
    grant_session.submit(_hdf5_event_list_round_trip_preserves_all_fields_and_provenance, tmp_path).result(timeout=60)


def _hdf5_event_list_round_trip_preserves_all_fields_and_provenance(tmp_path):
    representative_state = measured_state()
    installed_h5py()
    service = IOUtilityService(representative_state)
    path = tmp_path / "events.hdf5"

    result = service.export_object(
        "event_list",
        "events complete",
        "hdf5",
        str(path),
        grant(path, "write"),
    )

    assert result["success"], result
    assert result["data"]["verification"] == {
        "schema": HDF5_SCHEMA,
        "table_path": HDF5_TABLE_PATH,
        "semantic_round_trip": True,
        "checks": HDF5_VERIFICATION_CHECKS,
        "h5py_version": installed_h5py().__version__,
    }
    assert result["data"]["bytes"] == path.stat().st_size > 0
    with installed_h5py().File(path, "r") as handle:
        assert HDF5_TABLE_PATH in handle
        assert HDF5_MANIFEST_PATH in handle
    table = read_export(path, "event_list", "events complete")
    expected = io_module._export_table_for_object(
        representative_state.copy_event_data("events complete"),
        "event_list",
        preserve_timing_precision=True,
    )
    expected, _ = io_module._prepare_hdf5_table(expected)
    assert table.colnames == expected.colnames
    assert set(table.colnames) >= {"time", "pi", "energy", "detector_id"}
    source = representative_state.get_event_data("events complete")
    for field in ("pi", "energy", "detector_id"):
        assert table[field].dtype == np.asarray(getattr(source, field)).dtype.newbyteorder("=")
        np.testing.assert_array_equal(table[field], getattr(source, field))
    np.testing.assert_array_equal(rebuild_column(table, "time"), source.time)
    assert table["energy"].unit == u.keV
    assert table["time"].unit == u.s
    assert table.meta["gti_status"] == "present"
    np.testing.assert_array_equal(rebuild_metadata(table.meta, "gti"), source.gti)
    assert rebuild_metadata(table.meta, "mjdref") == source.mjdref
    assert table.meta["mission"] == source.mission
    assert table.meta["instr"] == source.instr
    assert table.meta["header"] == source.header
    assert table.meta["mission_io_conversion_type"] == "rough_approximate"
    assert table.meta["mission_io_provenance_json"] == source.mission_io_provenance_json
    assert table.meta["event_lineage"] == source.event_lineage


NUSTAR_FPMA = Path(
    "/Volumes/data/StingrayExplorer/mission-observations/nustar/30001023002/"
    "nu30001023002A01_cl.evt.gz"
)


def test_hdf5_nustar_detector_response_provenance(tmp_path, grant_session):
    installed_h5py()
    if not NUSTAR_FPMA.is_file():
        pytest.skip("Optional verified HEASARC NuSTAR 30001023002 FPMA observation unavailable")
    grant_session.submit(_nustar_detector_response, tmp_path).result(timeout=60)


def _nustar_detector_response(tmp_path):
    from hashlib import sha256

    from astropy.io import fits
    from stingray.io import pi_to_energy
    from services.data_service import DataService
    from tests.test_mission_response import RESPONSE, checked_bounds

    # Explicitly selected, historical detector-matched CALDB response (2010
    # v002). This tests PI-to-EBOUNDS conversion and export, not an
    # observation-specific spectral response or a revised NuSTAR calibration.
    assert sha256(NUSTAR_FPMA.read_bytes()).hexdigest() == (
        "16bb367ef24254782b87a1995da1d217be49ad0726f29d54d411467f9948c80a"
    )
    with fits.open(NUSTAR_FPMA) as opened:
        events = opened["EVENTS"]
        assert events.header["OBS_ID"] == "30001023002"
        assert events.header["INSTRUME"] == "FPMA"
        select = events.data["DET_ID"] == 3
        assert select.sum() == 7282
        pi = events.data["PI"][select].copy()
    channels, lower, upper = checked_bounds()
    indices = np.searchsorted(channels, pi)
    np.testing.assert_array_equal(channels[indices], pi)
    midpoint = (lower.astype(np.float64) + upper.astype(np.float64)) / 2
    expected = midpoint[indices]
    np.testing.assert_allclose(
        expected, pi_to_energy(pi, str(RESPONSE)), rtol=np.finfo(np.float32).eps / 2, atol=0,
    )

    state = StateManager()
    loaded = DataService(state).load_event_list(
        str(NUSTAR_FPMA), "nustar", file_grant=grant(NUSTAR_FPMA, "read"),
    )
    assert loaded["success"], loaded["message"]
    original = state.get_event_data("nustar")
    detector_column = original.detector_id
    detector = original.apply_mask(detector_column == 3)
    np.testing.assert_array_equal(detector.detector_id, np.full(7282, 3))
    np.testing.assert_array_equal(detector.pi, pi)
    state.add_event_data("detector3", detector)
    service = IOUtilityService(state)
    response = service.convert_event_list(
        "detector3", str(RESPONSE), grant(RESPONSE, "read"), "calibrated",
        expected_dataset_id=state.get_event_identity("detector3"),
    )
    assert response["success"], response["message"]
    calibrated = state.get_event_data("calibrated")
    np.testing.assert_array_equal(calibrated.energy, expected)
    path = tmp_path / "response.hdf5"
    result = service.export_object(
        "event_list", "calibrated", "hdf5", str(path), grant(path, "write")
    )
    assert result["success"], result["message"]
    table = read_export(path, "event_list", "calibrated")
    for field in ("time", "pi", "energy", "detector_id"):
        np.testing.assert_array_equal(rebuild_column(table, field), getattr(calibrated, field))
    np.testing.assert_array_equal(table["energy"], expected)
    np.testing.assert_array_equal(rebuild_metadata(table.meta, "gti"), calibrated.gti)
    assert table["energy"].unit == u.keV
    assert table.meta["rmf_conversion_provenance"] == calibrated.rmf_conversion_provenance
    assert table.meta["rmf_conversion_provenance"]["operation"] == "rmf_event_list_pi_to_energy"
    assert table.meta["rmf_conversion_provenance"]["calibrated"] is True
    assert table.meta["event_lineage"] == calibrated.event_lineage


def test_hdf5_distinguishes_missing_gti_from_explicit_empty(tmp_path, grant_session):
    installed_h5py()
    grant_session.submit(_hdf5_distinguishes_missing_gti_from_explicit_empty, tmp_path).result(timeout=60)


def _hdf5_distinguishes_missing_gti_from_explicit_empty(tmp_path):
    representative_state = measured_state()
    installed_h5py()
    no_gti = reference_events()
    empty_gti = reference_events()
    no_gti._gti = None
    empty_gti._gti = np.empty((0, 2), dtype=np.float64)
    assert no_gti._gti is None
    representative_state.add_event_data("events missing gti", no_gti)
    representative_state.add_event_data("events empty gti", empty_gti)
    service = IOUtilityService(representative_state)
    missing_path = tmp_path / "missing.hdf5"
    empty_path = tmp_path / "empty.hdf5"

    missing_result = service.export_object(
        "event_list",
        "events missing gti",
        "hdf5",
        str(missing_path),
        grant(missing_path, "write"),
    )
    empty_result = service.export_object(
        "event_list",
        "events empty gti",
        "hdf5",
        str(empty_path),
        grant(empty_path, "write"),
    )

    assert missing_result["success"], missing_result
    assert empty_result["success"], empty_result
    assert any("no explicit GTI" in warning for warning in missing_result["warnings"])
    missing = read_export(missing_path, "event_list", "events missing gti")
    empty = read_export(empty_path, "event_list", "events empty gti")
    assert missing.meta["gti_status"] == "missing"
    assert "gti" not in missing.meta
    assert empty.meta["gti_status"] == "present"
    assert empty.meta["gti"].shape == (0, 2)
    assert (
        empty.meta["gti"].dtype
        == empty_gti._gti.dtype
    )
    assert representative_state.get_event_data("events missing gti")._gti is None
    for exported in (empty, missing):
        np.testing.assert_array_equal(rebuild_column(exported, "time"), no_gti.time)
        np.testing.assert_array_equal(exported["pi"], no_gti.pi)


def test_hdf5_lightcurve_round_trip_keeps_scientific_arrays(tmp_path, grant_session):
    installed_h5py()
    grant_session.submit(_hdf5_lightcurve_round_trip_keeps_scientific_arrays, tmp_path).result(timeout=60)


def _hdf5_lightcurve_round_trip_keeps_scientific_arrays(tmp_path):
    representative_state = measured_state()
    installed_h5py()
    service = IOUtilityService(representative_state)
    path = tmp_path / "curve.hdf5"

    result = service.export_object(
        "lightcurve",
        "curve complete",
        "hdf5",
        str(path),
        grant(path, "write"),
    )

    assert result["success"], result
    table = read_export(path, "lightcurve", "curve complete")
    for name in (
        "time",
        "counts",
        "bg_counts",
        "bg_ratio",
        "frac_exp",
        "bin_lo",
        "bin_hi",
        "custom_flux",
        "custom_quality",
        "custom_masked_quantity",
    ):
        assert name in table.colnames
    source = representative_state.get_lightcurve_data("curve complete")
    for field in ("time", "counts", "bg_counts", "bg_ratio", "frac_exp", "bin_lo", "bin_hi"):
        np.testing.assert_array_equal(rebuild_column(table, field), getattr(source, field))
    np.testing.assert_array_equal(rebuild_column(table, "custom_flux"), source.custom_flux.value)
    assert table["custom_flux"].unit == u.erg / u.s
    np.testing.assert_array_equal(table["custom_quality"].mask, source.custom_quality.mask)
    np.testing.assert_array_equal(table["custom_quality"].compressed(), source.custom_quality.compressed())
    assert table["custom_quality"].fill_value == pytest.approx(-19.0)
    np.testing.assert_array_equal(table["custom_masked_quantity"].mask, source.custom_masked_quantity.mask)
    assert table["custom_masked_quantity"].unit == u.s
    assert table["time"].unit == u.s
    assert table["counts"].unit == u.ct
    assert table["bg_counts"].unit == u.ct
    assert table["bin_lo"].unit == u.s
    assert table["bin_hi"].unit == u.s
    assert table.meta["gti_status"] == "present"
    np.testing.assert_array_equal(rebuild_metadata(table.meta, "gti"), source.gti)
    assert table.meta["mission"] == source.mission
    assert table.meta["header"] == source.header
    assert table.meta["dt"] == pytest.approx(0.5)
    assert table.meta["dt_unit"] == "s"
    assert table.meta["high_precision"] is False
    assert table.meta["input_counts"] is True
    assert table.meta["low_memory"] is False
    assert table.meta["notes"] == ""
    assert rebuild_metadata(table.meta, "tstart") == source.tstart
    assert rebuild_metadata(table.meta, "tseg") == source.tseg
    assert table.meta["lightcurve_provenance"] == source.lightcurve_provenance


def test_hdf5_lightcurve_preserves_per_bin_widths(tmp_path, grant_session):
    installed_h5py()
    grant_session.submit(_hdf5_lightcurve_preserves_per_bin_widths, tmp_path).result(timeout=60)


def _hdf5_lightcurve_preserves_per_bin_widths(tmp_path):
    installed_h5py()
    state = StateManager()
    events = observed_window(((0, 6),))
    edges = np.array([0, 1, 3, 6])
    counts = np.histogram(events.time, edges)[0]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        curve = Lightcurve(
            time=(edges[:-1] + edges[1:]) / 2,
            counts=counts,
            dt=np.diff(edges).astype(float),
            gti=events.gti,
            mjdref=events.mjdref,
        )
    state.add_lightcurve_data("variable bins", curve)
    service = IOUtilityService(state)
    path = tmp_path / "variable-bins.hdf5"

    result = service.export_object(
        "lightcurve",
        "variable bins",
        "hdf5",
        str(path),
        grant(path, "write"),
    )

    assert result["success"], result
    table = read_export(path, "lightcurve", "variable bins")
    np.testing.assert_allclose(table["dt"], [1.0, 2.0, 3.0])
    assert table["dt"].unit == u.s
    np.testing.assert_array_equal(rebuild_column(table, "counts"), counts)
    np.testing.assert_array_equal(rebuild_column(table, "time"), curve.time)
    assert counts.sum() == len(events.time)


def test_hdf5_analysis_round_trip_preserves_masks_nan_units_order_and_fill(tmp_path, grant_session):
    installed_h5py()
    grant_session.submit(_hdf5_analysis_round_trip_preserves_masks_nan_units_order_and_fill, tmp_path).result(timeout=60)


def _hdf5_analysis_round_trip_preserves_masks_nan_units_order_and_fill(tmp_path):
    representative_state = measured_state()
    h5py_module = installed_h5py()
    service = IOUtilityService(representative_state)
    path = tmp_path / "analysis.hdf5"

    result = service.export_object(
        "analysis_result",
        "analysis complete",
        "hdf5",
        str(path),
        grant(path, "write"),
    )

    assert result["success"], result
    with h5py_module.File(path, "r") as handle:
        manifest_dataset = handle[HDF5_MANIFEST_PATH]
        assert manifest_dataset.shape == ()
        assert manifest_dataset.dtype.kind == "S"
        assert not manifest_dataset.dtype.hasobject
    table = read_export(path, "analysis_result", "analysis complete")
    assert table.colnames == ["nullable", "label", "channel"]
    assert table["nullable"].dtype == np.dtype("float64")
    assert table["channel"].dtype == np.dtype("uint16")
    assert table["label"].dtype.kind == "U"
    source = representative_state.get_analysis_result("analysis complete")
    np.testing.assert_array_equal(table["nullable"].mask, source["nullable"].mask)
    assert np.isnan(table["nullable"].data.data[1])
    assert table["nullable"][2] == source["nullable"][2]
    np.testing.assert_array_equal(table["channel"], source["channel"])
    np.testing.assert_array_equal(table["label"], source["label"])
    assert table["nullable"].fill_value == pytest.approx(-7.25)
    assert table["nullable"].unit == u.s
    assert table["nullable"].description == "A masked lag and an unmasked NaN"
    assert table["nullable"].format == ".3f"
    assert table["nullable"].meta == {"role": "lag"}
    assert table.meta["metadata"]["method"] == "cross-spectrum"
    assert table.meta["band"] == source.meta["band"]
    np.testing.assert_array_equal(rebuild_metadata(table.meta, "gti"), source.meta["gti"])
    assert table.meta["provenance"]["operation"] == "timing_time_lags"


def test_nullable_python_none_becomes_mask_but_nan_remains_unmasked(tmp_path, grant_session):
    installed_h5py()
    grant_session.submit(_nullable_python_none_becomes_mask_but_nan_remains_unmasked, tmp_path).result(timeout=60)


def _nullable_python_none_becomes_mask_but_nan_remains_unmasked(tmp_path):
    installed_h5py()
    state = StateManager()
    state.add_analysis_result(
        "nullable",
        {
            "value": [None, float("nan"), measured_times()[2]],
            "metadata": {"units": {"value": "s"}},
        },
    )
    service = IOUtilityService(state)
    path = tmp_path / "nullable.hdf5"

    result = service.export_object(
        "analysis_result",
        "nullable",
        "hdf5",
        str(path),
        grant(path, "write"),
    )

    assert result["success"], result
    table = read_export(path, "analysis_result", "nullable")
    assert isinstance(table["value"], MaskedColumn)
    assert table["value"].mask.tolist() == [True, False, False]
    assert np.isnan(table["value"].data.data[1])
    assert table["value"][2] == measured_times()[2]
    assert table["value"].unit == u.s


def test_analysis_scalar_quantity_remains_unit_bearing_metadata(tmp_path, grant_session):
    installed_h5py()
    grant_session.submit(_analysis_scalar_quantity_remains_unit_bearing_metadata, tmp_path).result(timeout=60)


def _analysis_scalar_quantity_remains_unit_bearing_metadata(tmp_path):
    installed_h5py()
    state = StateManager()
    state.add_analysis_result(
        "scalar quantity",
        {
            "value": measured_times(2),
            "exposure": float(np.diff(observed_window().gti)[0, 0]) * u.s,
        },
    )
    service = IOUtilityService(state)
    path = tmp_path / "scalar-quantity.hdf5"

    result = service.export_object(
        "analysis_result",
        "scalar quantity",
        "hdf5",
        str(path),
        grant(path, "write"),
    )

    assert result["success"], result
    table = read_export(path, "analysis_result", "scalar quantity")
    assert table.meta["exposure"] == 64 * u.s
    np.testing.assert_array_equal(table["value"], measured_times(2))


@pytest.mark.parametrize(
    "kind", ["scalar", "vector"],
)
def test_integer_quantity_metadata_is_honestly_unsupported(
    kind: str,
) -> None:
    installed_h5py()
    state = StateManager()
    table = Table({"value": measured_times(2)})
    source = reference_events()
    if kind == "scalar":
        from fractions import Fraction

        # A real barycentric photon timestamp represented as unsigned
        # integer nanoseconds, beyond the exact float64 integer range.
        n, d = source.time[0].as_integer_ratio()
        ns = round(Fraction(n * 10**9, d))
        assert ns > 2**53
        quantity = u.Quantity(np.uint64(ns), u.ns, dtype=np.uint64)
    else:
        quantity = u.Quantity(source.pi[:2], u.ct, dtype=np.int16)
    table.meta["quantity"] = quantity
    state.add_analysis_result("integer quantity", table)

    listed = IOUtilityService(state).list_exportable_objects()

    assert listed["success"], listed
    entry = listed["data"]["objects"][0]
    assert entry["formats"] == CORE_FORMATS
    assert "integer or boolean Quantity" in entry["format_reasons"]["hdf5"]


def test_quantity_subclass_metadata_is_honestly_unsupported() -> None:
    installed_h5py()
    state = StateManager()
    table = Table({"value": measured_times(1)})
    # Angle carries additional type semantics beyond a base Quantity.
    from astropy.coordinates import Angle

    from astropy.io import fits
    from tests.mission_rxte import OBSERVATION
    with fits.open(OBSERVATION) as hdus:
        table.meta["angle"] = Angle(hdus["XTE_SE"].header["RA_OBJ"], u.deg)
    state.add_analysis_result("quantity subclass", table)

    listed = IOUtilityService(state).list_exportable_objects()

    entry = listed["data"]["objects"][0]
    assert entry["formats"] == CORE_FORMATS
    assert "Quantity subclass 'Angle'" in entry["format_reasons"]["hdf5"]


@pytest.mark.parametrize(
    "empty", [False, True],
)
def test_all_false_and_empty_masked_columns_round_trip(tmp_path, empty, grant_session):
    installed_h5py()
    grant_session.submit(_all_false_and_empty_masked_columns_round_trip, tmp_path, empty).result(timeout=60)


def _all_false_and_empty_masked_columns_round_trip(tmp_path, empty):
    installed_h5py()
    # Retain an empty selection as a typed view of genuine arrivals.
    values = measured_times(0 if empty else 2)
    mask = np.zeros(values.shape, dtype=bool)
    state = StateManager()
    table = Table()
    table["value"] = MaskedColumn(
        values,
        mask=mask,
        fill_value=-19.5,
        unit=u.s,
    )
    state.add_analysis_result("all false mask", table)
    service = IOUtilityService(state)
    path = tmp_path / f"all-false-{len(values)}.hdf5"

    listed = service.list_exportable_objects()
    result = service.export_object(
        "analysis_result",
        "all false mask",
        "hdf5",
        str(path),
        grant(path, "write"),
    )

    assert "hdf5" in listed["data"]["objects"][0]["formats"]
    assert result["success"], result
    reopened = read_export(path, "analysis_result", "all false mask")
    assert isinstance(reopened["value"], MaskedColumn)
    assert reopened["value"].mask.tolist() == mask.tolist()
    assert reopened["value"].fill_value == pytest.approx(-19.5)
    assert reopened["value"].unit == u.s
    np.testing.assert_array_equal(reopened["value"], values)


@pytest.mark.filterwarnings("ignore:overflow encountered in cast:RuntimeWarning")
@pytest.mark.parametrize("byteorder", ["<", ">"])
@pytest.mark.parametrize(
    ("dtype_code", "fill_value"),
    [
        ("i1", -7),
        ("i2", -257),
        ("i4", -65_537),
        ("i8", -(2**40)),
        ("u1", 7),
        ("u2", 257),
        ("u4", 65_537),
        ("u8", 2**40),
        ("f2", np.nan),
        ("f4", np.inf),
        ("f8", -np.inf),
    ],
)
def test_hdf5_numeric_dtype_endian_and_fill_matrix(
    byteorder: str,
    dtype_code: str,
    fill_value: Any,
) -> None:
    h5py_module = installed_h5py()
    dtype = np.dtype(dtype_code).newbyteorder(byteorder)
    if dtype.kind == "i":
        info = np.iinfo(dtype)
        values = np.asarray([info.min, 0, info.max], dtype=dtype)
        mask = [False, True, False]
    elif dtype.kind == "u":
        info = np.iinfo(dtype)
        values = np.asarray([0, 1, info.max], dtype=dtype)
        mask = [False, True, False]
    else:
        values = np.asarray([np.nan, np.inf, -np.inf, -0.0, measured_times(1)[0]], dtype=dtype)
        mask = [False, False, False, True, False]
    source = Table()
    # Native measured arrival values accompany the explicitly non-scientific
    # dtype boundary controls. The latter test format limits and missing
    # representations, and are not represented as a mission observation.
    source["time"] = measured_times(len(values))
    source["time"].unit = u.s
    with warnings.catch_warnings():
        # Astropy briefly probes its large default floating fill before
        # applying our explicit float16 fill, which can emit an irrelevant
        # cast-overflow warning.
        warnings.simplefilter("ignore", RuntimeWarning)
        source["value"] = MaskedColumn(
            values,
            mask=mask,
            fill_value=fill_value,
        )
    canonical, manifest = io_module._prepare_hdf5_table(source)
    stream = io.BytesIO()

    io_module._write_hdf5_table(
        stream,
        h5py_module,
        canonical,
        manifest,
        object_type="analysis_result",
        object_name="dtype matrix",
    )
    stream.seek(0)
    reopened, _ = io_module._read_hdf5_table(
        stream,
        h5py_module,
        object_type="analysis_result",
        object_name="dtype matrix",
    )

    assert reopened["value"].dtype.kind == dtype.kind
    assert reopened["value"].dtype.itemsize == dtype.itemsize
    np.testing.assert_array_equal(reopened["time"], source["time"])
    assert io_module._verify_hdf5_table(canonical, reopened) == HDF5_VERIFICATION_CHECKS


@pytest.mark.parametrize(
    ("kind", "fill_value"),
    [("boolean", True), ("initials", "?"), ("labels", "missing")],
)
def test_hdf5_bool_and_unicode_width_fill_matrix(
    kind: str,
    fill_value: Any,
) -> None:
    h5py_module = installed_h5py()
    events = reference_events()
    if kind == "boolean":
        inside = (events.time >= events.gti[0, 0]) & (events.time < events.gti[0, 1])
        indices = [np.flatnonzero(~inside)[0], np.flatnonzero(inside)[0], np.flatnonzero(~inside)[-1]]
        values = inside[indices]
    elif kind == "initials":
        values = np.asarray(["", events.mission[0], events.instr[0]], dtype="U1")
    else:
        values = np.asarray(["", events.mission, events.instr], dtype="U8")
    source = Table()
    source["value"] = MaskedColumn(
        values,
        mask=[False, True, False],
        fill_value=fill_value,
    )
    canonical, manifest = io_module._prepare_hdf5_table(source)
    stream = io.BytesIO()

    io_module._write_hdf5_table(
        stream,
        h5py_module,
        canonical,
        manifest,
        object_type="analysis_result",
        object_name="dtype matrix",
    )
    stream.seek(0)
    reopened, _ = io_module._read_hdf5_table(
        stream,
        h5py_module,
        object_type="analysis_result",
        object_name="dtype matrix",
    )

    assert reopened["value"].dtype == values.dtype
    assert io_module._verify_hdf5_table(canonical, reopened) == HDF5_VERIFICATION_CHECKS


def test_longdouble_timing_is_preserved_exactly_on_every_platform(tmp_path, grant_session):
    installed_h5py()
    grant_session.submit(_longdouble_timing_is_preserved_exactly_on_every_platform, tmp_path).result(timeout=60)


def _longdouble_timing_is_preserved_exactly_on_every_platform(tmp_path):
    installed_h5py()
    state = StateManager()
    events = reference_events()
    events.mjdref = np.longdouble(events.mjdref)
    events._gti = np.asarray(events.gti, dtype=np.longdouble)
    state.add_event_data("high precision timing", events)
    service = IOUtilityService(state)
    path = tmp_path / "high-precision.hdf5"

    listed = service.list_exportable_objects()

    assert listed["success"], listed
    entry = listed["data"]["objects"][0]
    assert "hdf5" in entry["formats"]
    result = service.export_object(
        "event_list",
        "high precision timing",
        "hdf5",
        str(path),
        grant(path, "write"),
    )
    assert result["success"], result
    table = read_export(path, "event_list", "high precision timing")
    # Wider-than-float64 values are stored as exact float64 parts.
    assert table.meta["gti"].dtype.itemsize == 8
    assert rebuild_metadata(table.meta, "mjdref") == events.mjdref
    np.testing.assert_array_equal(rebuild_metadata(table.meta, "gti"), events._gti)
    np.testing.assert_array_equal(rebuild_column(table, "time"), events.time)
    wide = np.dtype(np.longdouble).itemsize > 8
    assert ("extended_precision" in table.meta) == wide


def test_table_backed_nullable_and_premasked_objects_keep_mask_and_fill(tmp_path, grant_session):
    installed_h5py()
    grant_session.submit(_table_backed_nullable_and_premasked_objects_keep_mask_and_fill, tmp_path).result(timeout=60)


def _table_backed_nullable_and_premasked_objects_keep_mask_and_fill(tmp_path):
    installed_h5py()
    state = StateManager()
    source = Table()
    source["nullable"] = Column(
        np.asarray([None, float("nan"), measured_times()[2]], dtype=object),
        unit=u.s,
    )
    source["hidden"] = MaskedColumn(
        np.asarray(["not-a-number", *reference_events().energy[1:3]], dtype=object),
        mask=[True, False, False],
        fill_value=-12.5,
        unit=u.keV,
        description="masked storage is not scientific data",
        meta={"role": "energy"},
    )
    source["already_masked"] = MaskedColumn(
        measured_times(),
        mask=[False, True, False],
        fill_value=-44.0,
    )
    state.add_analysis_result("table nullable", source)
    service = IOUtilityService(state)
    path = tmp_path / "table-nullable.hdf5"

    result = service.export_object(
        "analysis_result",
        "table nullable",
        "hdf5",
        str(path),
        grant(path, "write"),
    )

    assert result["success"], result
    table = read_export(path, "analysis_result", "table nullable")
    assert table["nullable"].mask.tolist() == [True, False, False]
    assert np.isnan(table["nullable"].data.data[1])
    assert table["hidden"].mask.tolist() == [True, False, False]
    assert table["hidden"].fill_value == pytest.approx(-12.5)
    assert table["hidden"].unit == u.keV
    assert table["hidden"].description == "masked storage is not scientific data"
    assert table["hidden"].meta == {"role": "energy"}
    assert table["already_masked"].mask.tolist() == [False, True, False]
    assert table["already_masked"].fill_value == pytest.approx(-44.0)
    np.testing.assert_array_equal(table["hidden"].compressed(), reference_events().energy[1:3])
    assert table["nullable"][2] == measured_times()[2]


def test_masked_payload_storage_is_not_compared_as_scientific_data() -> None:
    expected = Table()
    expected["value"] = MaskedColumn(measured_times(2), mask=[True, False], fill_value=-9.0)
    actual = expected.copy(copy_data=True)
    actual["value"].data.data[0] = 999.0

    checks = io_module._verify_hdf5_table(expected, actual)

    assert checks == HDF5_VERIFICATION_CHECKS


def test_noncoercible_source_fill_is_hdf5_specific_incompatibility(tmp_path, grant_session):
    installed_h5py()
    grant_session.submit(_noncoercible_source_fill_is_hdf5_specific_incompatibility, tmp_path).result(timeout=60)


def _noncoercible_source_fill_is_hdf5_specific_incompatibility(tmp_path):
    installed_h5py()
    state = StateManager()
    source = Table()
    source["value"] = MaskedColumn(
        np.asarray(["hidden", reference_events().energy[1]], dtype=object),
        mask=[True, False],
        fill_value="missing",
    )
    state.add_analysis_result("noncoercible fill", source)
    service = IOUtilityService(state)

    listed = service.list_exportable_objects()

    assert listed["success"], listed
    entry = listed["data"]["objects"][0]
    assert entry["exportable"] is True
    assert entry["formats"] == CORE_FORMATS
    assert "cannot preserve" in entry["format_reasons"]["hdf5"]
    path = tmp_path / "noncoercible-fill.hdf5"
    result = service.export_object(
        "analysis_result",
        "noncoercible fill",
        "hdf5",
        str(path),
        grant(path, "write"),
    )
    assert_private_failure(path, result)
    assert "custom fill value" in result["message"]


def test_callable_column_format_is_not_advertised_for_hdf5() -> None:
    installed_h5py()
    state = StateManager()
    source = Table({"value": measured_times(2)})
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", FutureWarning)
        source["value"].format = lambda value: f"{value:.2f}"
    state.add_analysis_result("callable format", source)

    listed = IOUtilityService(state).list_exportable_objects()

    assert listed["success"], listed
    entry = listed["data"]["objects"][0]
    assert entry["formats"] == CORE_FORMATS
    assert "callable or non-text format" in entry["format_reasons"]["hdf5"]


def test_numpy_scalar_metadata_is_canonicalized_without_rounding(tmp_path, grant_session):
    installed_h5py()
    grant_session.submit(_numpy_scalar_metadata_is_canonicalized_without_rounding, tmp_path).result(timeout=60)


def _numpy_scalar_metadata_is_canonicalized_without_rounding(tmp_path):
    installed_h5py()
    state = StateManager()
    source = Table({"value": measured_times(2)})
    source.meta["threshold"] = np.float32(measured_times(2)[1])
    source["value"].meta["floor"] = np.float32(measured_times(1)[0])
    state.add_analysis_result("numpy scalars", source)
    service = IOUtilityService(state)
    path = tmp_path / "numpy-scalars.hdf5"

    result = service.export_object(
        "analysis_result",
        "numpy scalars",
        "hdf5",
        str(path),
        grant(path, "write"),
    )

    assert result["success"], result
    reopened = read_export(path, "analysis_result", "numpy scalars")
    assert reopened.meta["threshold"] == float(source.meta["threshold"])
    assert reopened["value"].meta["floor"] == float(source["value"].meta["floor"])


def test_unstable_hdf5_metadata_and_names_keep_core_formats() -> None:
    installed_h5py()
    state = StateManager()

    class ArraySubclass(np.ndarray):
        pass

    values = measured_times(2)
    mapping = Table({"value": values[:1]})
    mapping.meta["mapping"] = UserDict({"arrival": values[0]})
    state.add_analysis_result("mapping subclass", mapping)

    masked = Table({"value": values[:1]})
    masked.meta["quality"] = Masked(
        values * u.s,
        mask=[True, False],
    )
    state.add_analysis_result("masked metadata", masked)

    array_subclass = Table({"value": values[:1]})
    array_subclass.meta["matrix"] = values.reshape(1, -1).view(ArraySubclass)
    state.add_analysis_result("ndarray subclass", array_subclass)

    custom_unit = Table({"value": values[:1]})
    custom_unit["value"].unit = u.def_unit("hdf5_unregistered_custom_unit")
    state.add_analysis_result("custom unit", custom_unit)

    control_name = Table({"a\0b": values[:1]})
    state.add_analysis_result("control name", control_name)

    listed = IOUtilityService(state).list_exportable_objects()

    assert listed["success"], listed
    entries = {entry["name"]: entry for entry in listed["data"]["objects"]}
    expected_reasons = {
        "mapping subclass": "mapping subclass 'UserDict'",
        "masked metadata": "masked metadata",
        "ndarray subclass": "ndarray subclass 'ArraySubclass'",
        "custom unit": "external custom-unit definition",
        "control name": "control characters in column name",
    }
    for name, reason in expected_reasons.items():
        assert entries[name]["formats"] == CORE_FORMATS
        assert reason in entries[name]["format_reasons"]["hdf5"]


def test_non_text_analysis_keys_are_rejected_before_collision_and_publication(tmp_path, grant_session):
    installed_h5py()
    grant_session.submit(_non_text_analysis_keys_are_rejected_before_collision_and_publication, tmp_path).result(timeout=60)


def _non_text_analysis_keys_are_rejected_before_collision_and_publication(tmp_path):
    installed_h5py()
    state = StateManager()
    state.add_analysis_result(
        "colliding keys",
        {1: measured_times(4)[:2], "1": measured_times(4)[2:]},
    )
    service = IOUtilityService(state)
    path = tmp_path / "colliding-keys.hdf5"

    listed = service.list_exportable_objects()
    result = service.export_object(
        "analysis_result",
        "colliding keys",
        "hdf5",
        str(path),
        grant(path, "write"),
    )

    entry = listed["data"]["objects"][0]
    assert entry["exportable"] is False
    assert entry["formats"] == []
    assert "field names must be text" in entry["reason"]
    assert_private_failure(path, result)
    assert "field names must be text" in result["message"]


def test_nul_object_name_is_hdf5_specific_and_never_publishes(tmp_path, grant_session):
    installed_h5py()
    grant_session.submit(_nul_object_name_is_hdf5_specific_and_never_publishes, tmp_path).result(timeout=60)


def _nul_object_name_is_hdf5_specific_and_never_publishes(tmp_path):
    installed_h5py()
    state = StateManager()
    name = "analysis\0hidden"
    state.add_analysis_result(name, Table({"value": measured_times(1)}))
    service = IOUtilityService(state)
    path = tmp_path / "nul-object-name.hdf5"

    listed = service.list_exportable_objects()
    result = service.export_object(
        "analysis_result",
        name,
        "hdf5",
        str(path),
        grant(path, "write"),
    )

    entry = listed["data"]["objects"][0]
    assert entry["exportable"] is True
    assert entry["formats"] == CORE_FORMATS
    assert "NUL characters in object names" in entry["format_reasons"]["hdf5"]
    assert_private_failure(path, result)
    assert "NUL characters in object names" in result["message"]


def test_non_utf8_object_name_is_hdf5_specific_and_never_publishes(tmp_path, grant_session):
    installed_h5py()
    grant_session.submit(_non_utf8_object_name_is_hdf5_specific_and_never_publishes, tmp_path).result(timeout=60)


def _non_utf8_object_name_is_hdf5_specific_and_never_publishes(tmp_path):
    installed_h5py()
    state = StateManager()
    name = "analysis\ud800"
    state.add_analysis_result(name, Table({"value": measured_times(1)}))
    service = IOUtilityService(state)
    path = tmp_path / "non-utf8-object-name.hdf5"

    listed = service.list_exportable_objects()
    result = service.export_object(
        "analysis_result",
        name,
        "hdf5",
        str(path),
        grant(path, "write"),
    )

    entry = listed["data"]["objects"][0]
    assert entry["formats"] == CORE_FORMATS
    assert "valid UTF-8 text" in entry["format_reasons"]["hdf5"]
    assert_private_failure(path, result)
    assert "valid UTF-8 text" in result["message"]


def test_reserved_astropy_metadata_key_is_hdf5_specific_and_never_publishes(tmp_path, grant_session):
    installed_h5py()
    grant_session.submit(_reserved_astropy_metadata_key_is_hdf5_specific_and_never_publishes, tmp_path).result(timeout=60)


def _reserved_astropy_metadata_key_is_hdf5_specific_and_never_publishes(tmp_path):
    installed_h5py()
    state = StateManager()
    table = Table({"value": measured_times(1)})
    table.meta["__serialized_columns__"] = "collision"
    state.add_analysis_result("reserved metadata", table)
    service = IOUtilityService(state)
    path = tmp_path / "reserved-metadata.hdf5"

    listed = service.list_exportable_objects()
    result = service.export_object(
        "analysis_result",
        "reserved metadata",
        "hdf5",
        str(path),
        grant(path, "write"),
    )

    entry = listed["data"]["objects"][0]
    assert entry["exportable"] is True
    assert entry["formats"] == CORE_FORMATS
    assert "reserved top-level metadata key" in entry["format_reasons"]["hdf5"]
    assert_private_failure(path, result)
    assert "reserved top-level metadata key" in result["message"]


def test_missing_h5py_is_honest_and_does_not_disable_other_formats(
    tmp_path, grant_session,
):
    if io_module._optional_hdf5_runtime()[0] is not None:
        pytest.skip("Run in a qualification environment without optional h5py")
    grant_session.submit(_missing_h5py, tmp_path).result(timeout=60)


def _missing_h5py(tmp_path):
    representative_state = measured_state()
    assert io_module._optional_hdf5_runtime()[0] is None
    service = IOUtilityService(representative_state)

    listed = service.list_exportable_objects()

    assert listed["success"], listed
    data = listed["data"]
    assert data["format_allowlist"] == CORE_FORMATS
    assert data["excluded_formats"]["hdf5"] == HDF5_UNAVAILABLE_REASON
    for matrix in data["capability_matrix"].values():
        assert matrix["hdf5"] == {
            "supported": False,
            "notes": "Optional HDF5 runtime dependency is unavailable.",
            "reason": HDF5_UNAVAILABLE_REASON,
            "extensions": [".hdf5"],
            "dependency": {
                "name": "h5py",
                "available": False,
                "version": None,
            },
        }
    assert all(
        item["formats"] == CORE_FORMATS
        and item["format_reasons"] == {"hdf5": HDF5_UNAVAILABLE_REASON}
        for item in data["objects"]
    )

    path = tmp_path / "unavailable.hdf5"
    result = service.export_object(
        "event_list",
        "events complete",
        "hdf5",
        str(path),
        grant(path, "write"),
    )
    assert_private_failure(path, result)
    assert HDF5_UNAVAILABLE_REASON in result["message"]

    json_path = tmp_path / "still-available.json"
    json_result = service.export_object(
        "event_list",
        "events complete",
        "json",
        str(json_path),
        grant(json_path, "write"),
    )
    assert json_result["success"], json_result
    assert json_path.exists()


def test_object_specific_hdf5_incompatibility_keeps_core_formats(tmp_path, grant_session):
    installed_h5py()
    grant_session.submit(_object_specific_hdf5_incompatibility_keeps_core_formats, tmp_path).result(timeout=60)


def _object_specific_hdf5_incompatibility_keeps_core_formats(tmp_path):
    installed_h5py()
    state = StateManager()
    table = Table({"value": measured_times(2)})
    # The pre-existing core formats can serialize or deliberately stringify a
    # set.  The versioned HDF5 schema rejects it because its exact semantic
    # type is outside the explicitly verified metadata subset.
    table.meta["selection"] = {"soft", "hard"}
    state.add_analysis_result(
        "set metadata",
        table,
    )
    service = IOUtilityService(state)

    listed = service.list_exportable_objects()

    assert listed["success"], listed
    entry = listed["data"]["objects"][0]
    assert entry["exportable"] is True
    assert entry["formats"] == CORE_FORMATS
    assert "type set" in entry["format_reasons"]["hdf5"]
    path = tmp_path / "set-metadata.hdf5"
    exported = service.export_object(
        "analysis_result",
        "set metadata",
        "hdf5",
        str(path),
        grant(path, "write"),
    )
    assert_private_failure(path, exported)
    assert "type set" in exported["message"]


def test_hdf5_requires_exact_extension_and_refuses_existing_destination(tmp_path, grant_session):
    installed_h5py()
    grant_session.submit(_hdf5_requires_exact_extension_and_refuses_existing_destination, tmp_path).result(timeout=60)


def _hdf5_requires_exact_extension_and_refuses_existing_destination(tmp_path):
    representative_state = measured_state()
    installed_h5py()
    service = IOUtilityService(representative_state)
    wrong_extension = tmp_path / "events.h5"

    wrong = service.export_object(
        "event_list",
        "events complete",
        "hdf5",
        str(wrong_extension),
        grant(wrong_extension, "write"),
    )

    assert_private_failure(wrong_extension, wrong)
    assert "exact '.hdf5'" in wrong["message"]

    existing = tmp_path / "existing.hdf5"
    existing_grant = grant(existing, "write")
    existing.write_bytes(b"sentinel")
    existing_result = service.export_object(
        "event_list",
        "events complete",
        "hdf5",
        str(existing),
        existing_grant,
    )
    assert existing_result["success"] is False
    assert existing.read_bytes() == b"sentinel"


NICER_TUTORIAL = Path(
    "/Volumes/data/StingrayExplorer/mission-observations/nicer/1200120106-zenodo-v1/"
    "ni1200120106_0mpu7_cl_bary.evt"
)


def test_hdf5_caps_run_before_copy_and_table_construction(tmp_path, grant_session):
    installed_h5py()
    if not NICER_TUTORIAL.is_file():
        pytest.skip("Optional verified NICER spectral timing tutorial observation unavailable")
    grant_session.submit(_event_row_cap, tmp_path).result(timeout=60)


def _event_row_cap(tmp_path):
    import copy
    import json
    from astropy.io import fits

    record = json.loads(NICER_TUTORIAL.with_name("provenance.json").read_text())
    # The acquisition workflow verified the complete 4.36 GB FITS, SHA256
    # and every HDU checksum. Read just the necessary genuine row slice
    # here, avoiding a duplicate multi-GB scan or spooled import.
    assert record["decoded_sha256"] == "7d4f165bf6ba07339952ccfc8ef7cb25076a018ee83f51350a50648b437aed50"
    assert NICER_TUTORIAL.stat().st_size == record["decoded_bytes"] == 4364369280
    limit = io_module.MAX_EXPORT_ROWS
    with fits.open(NICER_TUTORIAL, memmap=True) as hdus:
        event_hdu = hdus["EVENTS"]
        header = event_hdu.header
        assert header["CHECKSUM"] == "5hUIAhRI6hRIAhRI"
        assert header["OBS_ID"] == "1200120106" and header["NAXIS2"] == 111901188
        assert header["TIMEZERO"] == 0 and header["TIMEPIXR"] == 0
        assert hdus["GTI"].header["CHECKSUM"] == "GVcFGSZDGSbDGSZD"
        rows = event_hdu.data[:limit + 1]
        times = np.asarray(rows["TIME"], dtype=np.longdouble) + np.longdouble(header["TIMEDEL"]) / 2
        events = EventList(
            time=times, pi=rows["PI"].copy(), detector_id=rows["DET_ID"].copy(),
            gti=np.column_stack([hdus["GTI"].data[field] for field in ("START", "STOP")]),
            mjdref=header["MJDREFI"] + header["MJDREFF"], dt=header["TIMEDEL"],
            mission=header["TELESCOP"], instr=header["INSTRUME"],
            timesys=header["TIMESYS"], timeref=header["TIMEREF"],
        )
    assert len(events.time) == limit + 1
    state = StateManager()
    state.add_event_data("nicer row selection", events)
    service = IOUtilityService(state)
    path = tmp_path / "too-large.hdf5"

    seen = []
    def observe(frame, event, result):
        if event != "call":
            return
        if frame.f_code is copy.deepcopy.__code__ and frame.f_locals.get("x") is events:
            seen.append("snapshot")
        if frame.f_code is io_module._table_for_object.__code__:
            seen.append("table construction")
    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        result = service.export_object(
            "event_list", "nicer row selection", "hdf5", str(path), grant(path, "write"),
        )
    finally:
        sys.setprofile(previous)

    assert_private_failure(path, result)
    assert not seen
    assert f"operation cap is {limit:,}" in result["message"]


def test_hdf5_column_metadata_cap_runs_before_copy_and_publication(
    tmp_path, grant_session,
):
    installed_h5py()
    grant_session.submit(_column_metadata_cap, tmp_path).result(timeout=60)


def _column_metadata_cap(tmp_path):
    state = StateManager()
    table = measured_lag_table()
    source_header = np.asarray(reference_events().header)
    repeat = io_module.MAX_EXPORT_ESTIMATED_BYTES // source_header.nbytes + 1
    # Deliberately oversized serialization of genuine mission metadata,
    # with a broadcast view rather than hundreds of MiB of test allocation.
    headers = np.broadcast_to(source_header, (repeat,))
    assert np.shares_memory(headers, source_header)
    assert headers.nbytes > io_module.MAX_EXPORT_ESTIMATED_BYTES
    assert repeat < io_module.MAX_EXPORT_ROWS
    table["nullable"].meta["header_references"] = headers
    state.add_analysis_result("oversized column metadata", table)
    service = IOUtilityService(state)
    path = tmp_path / "oversized-column-metadata.hdf5"

    copied = []
    def observe(frame, event, result):
        if event == "call" and frame.f_code is Table.copy.__code__ and frame.f_locals.get("self") is table:
            copied.append(True)
    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        listed = service.list_exportable_objects()
        result = service.export_object(
            "analysis_result", "oversized column metadata", "hdf5",
            str(path), grant(path, "write"),
        )
    finally:
        sys.setprofile(previous)

    entry = listed["data"]["objects"][0]
    assert not copied
    assert entry["exportable"] is False
    assert "operation size cap" in entry["reason"]
    assert_private_failure(path, result)
    assert "operation size cap" in result["message"]


@pytest.mark.parametrize(
    "corruption",
    [
        "corrupt_superblock",
        "truncated",
        "schema_mismatch",
        "missing_table",
        "softlink_table",
        "enum_field",
        "padded_compound_layout",
        "opposite_endian_member",
    ],
)
def test_corrupt_or_incomplete_hdf5_never_publishes(tmp_path, corruption, grant_session):
    installed_h5py()
    grant_session.submit(_corrupt_or_incomplete_hdf5_never_publishes, tmp_path, corruption).result(timeout=60)


def _corrupt_or_incomplete_hdf5_never_publishes(tmp_path, corruption):
    representative_state = measured_state()
    h5py_module = installed_h5py()

    def corrupt_after_write(stream: Any) -> None:
        if corruption == "corrupt_superblock":
            stream.seek(0)
            stream.write(b"NOTHDF5!")
        elif corruption == "truncated":
            stream.seek(0, os.SEEK_END)
            stream.truncate(max(1, stream.tell() // 2))
        else:
            stream.seek(0)
            with h5py_module.File(stream, "r+") as handle:
                if corruption == "schema_mismatch":
                    handle[io_module.HDF5_GROUP_PATH].attrs["schema"] = "wrong.v1"
                elif corruption == "missing_table":
                    del handle[HDF5_TABLE_PATH]
                elif corruption == "softlink_table":
                    alternate_path = f"{io_module.HDF5_GROUP_PATH}/alternate_table"
                    handle.copy(HDF5_TABLE_PATH, alternate_path)
                    del handle[HDF5_TABLE_PATH]
                    handle[HDF5_TABLE_PATH] = h5py_module.SoftLink(f"/{alternate_path}")
                else:
                    original = handle[HDF5_TABLE_PATH][()]
                    old_dtype = original.dtype
                    if corruption == "enum_field":
                        enum_dtype = h5py_module.enum_dtype(
                            {"one": 1, "two": 2},
                            basetype=np.dtype("u2"),
                        )
                        replacement_dtype = np.dtype(
                            [
                                (
                                    name,
                                    enum_dtype
                                    if name == "channel"
                                    else old_dtype.fields[name][0],
                                )
                                for name in old_dtype.names
                            ]
                        )
                    elif corruption == "padded_compound_layout":
                        formats = [
                            old_dtype.fields[name][0] for name in old_dtype.names
                        ]
                        offsets: list[int] = []
                        cursor = 8
                        for field_dtype in formats:
                            offsets.append(cursor)
                            cursor += field_dtype.itemsize + 3
                        replacement_dtype = np.dtype(
                            {
                                "names": list(old_dtype.names),
                                "formats": formats,
                                "offsets": offsets,
                                "itemsize": cursor + 8,
                            }
                        )
                    else:
                        opposite = ">" if np.little_endian else "<"
                        replacement_dtype = np.dtype(
                            [
                                (
                                    name,
                                    (
                                        old_dtype.fields[name][0].newbyteorder(opposite)
                                        if old_dtype.fields[name][0].kind
                                        in {"i", "u", "f"}
                                        else old_dtype.fields[name][0]
                                    ),
                                )
                                for name in old_dtype.names
                            ]
                        )
                    replacement = np.empty(original.shape, dtype=replacement_dtype)
                    for name in old_dtype.names:
                        replacement[name] = original[name]
                    del handle[HDF5_TABLE_PATH]
                    handle.create_dataset(HDF5_TABLE_PATH, data=replacement)
                handle.flush()

    service = IOUtilityService(representative_state)
    path = tmp_path / f"{corruption}.hdf5"

    with damage_staged_hdf5(corrupt_after_write):
        result = service.export_object(
            "analysis_result",
            "analysis complete",
            "hdf5",
            str(path),
            grant(path, "write"),
        )

    assert_private_failure(path, result)


def test_reduced_hdf5_integer_precision_never_publishes(tmp_path, grant_session):
    installed_h5py()
    grant_session.submit(_reduced_hdf5_integer_precision_never_publishes, tmp_path).result(timeout=60)


def _reduced_hdf5_integer_precision_never_publishes(tmp_path):
    h5py_module = installed_h5py()
    state = StateManager()
    pi = reference_events().pi
    measured = pi[pi < 128]
    assert measured.size > 2
    state.add_analysis_result(
        "signed integer precision", Table({"value": measured[:3].astype(np.int16)}),
    )

    def reduce_precision_after_write(stream: Any) -> None:
        stream.seek(0)
        with h5py_module.File(stream, "r+") as handle:
            original = handle[HDF5_TABLE_PATH][()]
            old_dtype = original.dtype
            del handle[HDF5_TABLE_PATH]
            dataspace = h5py_module.h5s.create_simple(original.shape)
            compound_type = h5py_module.h5t.create(
                h5py_module.h5t.COMPOUND,
                old_dtype.itemsize,
            )
            member_types: list[Any] = []
            dataset_id = None
            try:
                for name in old_dtype.names:
                    member_type = h5py_module.h5t.py_create(
                        old_dtype.fields[name][0],
                        logical=True,
                    )
                    if name == "value":
                        member_type.set_precision(8)
                    compound_type.insert(
                        name.encode("utf-8"),
                        old_dtype.fields[name][1],
                        member_type,
                    )
                    member_types.append(member_type)
                dataset_id = h5py_module.h5d.create(
                    handle[io_module.HDF5_GROUP_PATH].id,
                    b"table",
                    compound_type,
                    dataspace,
                )
                dataset_id.write(
                    h5py_module.h5s.ALL,
                    h5py_module.h5s.ALL,
                    original,
                )
            finally:
                if dataset_id is not None:
                    dataset_id.close()
                for member_type in member_types:
                    member_type.close()
                compound_type.close()
                dataspace.close()
            handle.flush()

    service = IOUtilityService(state)
    path = tmp_path / "reduced-integer-precision.hdf5"

    with damage_staged_hdf5(reduce_precision_after_write):
        result = service.export_object(
            "analysis_result",
            "signed integer precision",
            "hdf5",
            str(path),
            grant(path, "write"),
        )

    assert_private_failure(path, result)
    assert "noncanonical compound layout or member type" in result["message"]


@pytest.mark.parametrize(
    "corruption",
    ["oversized_manifest", "oversized_table_shape", "oversized_astropy_metadata"],
)
def test_oversized_hdf5_storage_is_rejected_before_publication(tmp_path, corruption, grant_session):
    installed_h5py()
    grant_session.submit(_oversized_hdf5_storage_is_rejected_before_publication, tmp_path, corruption).result(timeout=60)


def _oversized_hdf5_storage_is_rejected_before_publication(tmp_path, corruption):
    representative_state = measured_state()
    h5py_module = installed_h5py()

    def corrupt_after_write(stream: Any) -> None:
        stream.seek(0)
        with h5py_module.File(stream, "r+") as handle:
            if corruption == "oversized_manifest":
                del handle[HDF5_MANIFEST_PATH]
                handle.create_dataset(
                    HDF5_MANIFEST_PATH,
                    shape=(),
                    dtype=f"S{io_module.HDF5_MANIFEST_MAX_BYTES + 1}",
                    data=np.bytes_(b"[]"),
                )
            elif corruption == "oversized_table_shape":
                table_dtype = handle[HDF5_TABLE_PATH].dtype
                del handle[HDF5_TABLE_PATH]
                handle.create_dataset(
                    HDF5_TABLE_PATH,
                    shape=(io_module.MAX_EXPORT_ROWS + 1,),
                    dtype=table_dtype,
                    chunks=(1,),
                )
            else:
                del handle[io_module.HDF5_ASTROPY_METADATA_PATH]
                handle.create_dataset(
                    io_module.HDF5_ASTROPY_METADATA_PATH,
                    shape=(io_module.MAX_EXPORT_ESTIMATED_BYTES + 1,),
                    dtype="S1",
                    chunks=(1_024,),
                )
            handle.flush()

    service = IOUtilityService(representative_state)
    path = tmp_path / f"{corruption}.hdf5"

    with damage_staged_hdf5(corrupt_after_write):
        result = service.export_object(
            "analysis_result",
            "analysis complete",
            "hdf5",
            str(path),
            grant(path, "write"),
        )

    assert_private_failure(path, result)


@pytest.mark.parametrize(
    "mismatch",
    [
        "row_count",
        "column_order",
        "dtype",
        "mask",
        "value",
        "unit",
        "column_metadata",
        "fill_value",
        "table_metadata",
        "gti",
        "provenance",
    ],
)
def test_each_semantic_reopen_mismatch_fails_before_publication(
    tmp_path, mismatch, grant_session,
):
    installed_h5py()
    grant_session.submit(_semantic_reopen_mismatch, tmp_path, mismatch).result(timeout=60)


def _semantic_reopen_mismatch(tmp_path, mismatch):
    h5py_module = installed_h5py()
    state = StateManager()
    table = measured_lag_table()
    table.rename_column("nullable", "value")
    table.rename_column("channel", "index")
    table.meta["gti_status"] = "present"
    state.add_analysis_result("semantic", table)

    def damage(stream):
        stream.seek(0)
        expected, _ = io_module._read_hdf5_table(
            stream, h5py_module, object_type="analysis_result", object_name="semantic",
        )
        reopened = expected.copy(copy_data=True)
        if mismatch == "row_count":
            reopened = reopened[:-1]
        elif mismatch == "column_order":
            reopened = reopened[list(reversed(reopened.colnames))]
        elif mismatch == "dtype":
            replacement = MaskedColumn(
                np.asarray(reopened["value"].data.data, dtype=np.float32),
                mask=reopened["value"].mask,
                fill_value=reopened["value"].fill_value,
                unit=reopened["value"].unit,
                meta=reopened["value"].meta,
                description=reopened["value"].description,
                format=reopened["value"].format,
            )
            reopened.replace_column("value", replacement)
        elif mismatch == "mask":
            reopened["value"].mask[0] = False
        elif mismatch == "value":
            reopened["value"].data.data[1] = reopened["value"].data.data[2]
        elif mismatch == "unit":
            reopened["value"].unit = u.ms
        elif mismatch == "column_metadata":
            reopened["value"].meta["role"] = "changed"
        elif mismatch == "fill_value":
            reopened["value"].fill_value = -1.0
        elif mismatch == "table_metadata":
            reopened.meta["metadata"]["method"] = "changed"
        elif mismatch == "gti":
            reopened.meta["gti"][0, 1] = 99.0
        elif mismatch == "provenance":
            reopened.meta["provenance"]["operation"] = "changed"
        # Exercise the actual semantic comparator before encoding the valid
        # but altered dataset. The service must reject the reopened bytes
        # independently, including mismatches covered by the manifest.
        with pytest.raises(ValueError, match="semantic verification"):
            io_module._verify_hdf5_table(expected, reopened)
        altered, manifest = io_module._prepare_hdf5_table(reopened)
        stream.seek(0)
        stream.truncate()
        io_module._write_hdf5_table(
            stream, h5py_module, altered, manifest,
            object_type="analysis_result", object_name="semantic",
        )

    service = IOUtilityService(state)
    path = tmp_path / f"mismatch-{mismatch}.hdf5"

    with damage_staged_hdf5(damage):
        result = service.export_object(
            "analysis_result", "semantic", "hdf5", str(path), grant(path, "write")
        )

    assert_private_failure(path, result)
