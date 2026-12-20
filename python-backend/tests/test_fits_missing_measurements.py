"""Exercise OGIP integer masks without changing photon counts or row order."""

import sys

from astropy.io import fits
import numpy as np
import pytest

from services.data_service import DataService
from services.fits_nulls import check_gti_boundaries, missing_codes
from services.state_manager import StateManager
from services.utility_helpers import GrantedReadFile
from tests import mission_rxte as m82
from tests.test_event_time_ranges import _read, _read_rows
from tests.test_fits_snapshot_lifetime import assert_released_snapshot


def _write_observation(
    path, raw, missing, *, unit="keV", field="ENERGY", centered=False
):
    # Re-encode measured PCA energy levels at their tabulated 0.01 keV
    # precision. Declare channel 6 missing only in the field under test.
    with fits.open(m82.OBSERVATION) as hdus:
        original = hdus[1]
        if centered:
            original.data["TIME"] = raw.time
            original.header["TIMEPIXR"] = 0.5
        if missing != "PHA":
            energy = np.rint(raw.energy * 100).astype(np.int32)
            np.testing.assert_allclose(energy / 100, raw.energy, rtol=2e-15)
            columns = fits.ColDefs(
                [
                    fits.Column(name="PI", format="J", array=raw.pi),
                    fits.Column(name=field, format="J", unit=unit, array=energy),
                ]
            )
            hdus[1] = fits.BinTableHDU.from_columns(
                original.columns + columns, header=original.header
            )
            hdus[1].header[f"TSCAL{len(hdus[1].columns)}"] = (
                10 if unit == "eV" else 0.01
            )
        index = 1 + hdus[1].columns.names.index(
            field if missing == "ENERGY" else missing
        )
        null = 6 if missing != "ENERGY" else int(energy[raw.pi == 6][0])
        hdus[1].header[f"TNULL{index}"] = null
        hdus.writeto(path, checksum=True)


@pytest.mark.parametrize("mode", ["preview", "full", "index", "generic"])
def test_missing_m82_gti_boundary_is_not_exposure(tmp_path, mode):
    raw = m82.reference_events()
    path = tmp_path / "m82-null-stop.evt"
    with fits.open(m82.OBSERVATION) as hdus:
        gti = hdus[2]
        ticks = np.ldexp(gti.data["Stop"], 24).astype(np.int64)
        np.testing.assert_array_equal(np.ldexp(ticks.astype(float), -24), raw.gti[:, 1])
        stop = fits.Column(name="Stop", format="K", unit="s", array=ticks)
        hdus[2] = fits.BinTableHDU.from_columns(
            [gti.columns[0], stop], header=gti.header
        )
        hdus[2].header.append(fits.Card.fromstring("TSCAL2  = 5.9604644775390625E-08"))
        hdus[2].header["TNULL2"] = int(ticks[0])
        if mode == "generic":
            del hdus[3]
            hdus[1] = fits.BinTableHDU.from_columns(
                [hdus[1].columns[0], hdus[1].columns[4]], header=hdus[1].header
            )
        hdus.writeto(path, checksum=True)
    state = StateManager()
    service = DataService(state)
    with assert_released_snapshot(), path.open("rb") as stream:
        source = GrantedReadFile(path, stream, path.stat().st_size)
        if mode == "preview":
            result = service.get_file_metadata(str(path), _file_source=source)
        elif mode == "index":
            result = service.load_event_list_by_event_count(
                str(path), "selected", start_index=37, count=91, _file_source=source
            )
        else:
            result = service.load_event_list(
                str(path),
                "selected",
                fmt="fits" if mode == "generic" else "ogip",
                _file_source=source,
            )
    assert not result["success"]
    assert result["error"] == "invalid_event_table"
    assert "GTI" in result["message"] and "STOP" in result["message"]
    assert state.get_event_data("selected") is None


def _missing_coordinate(path, raw, field):
    with fits.open(m82.OBSERVATION) as hdus:
        original = hdus[1]
        if field == "TIME":
            # The binary64 M82 times are exact integer multiples of 2^-24 s.
            ticks = np.ldexp(raw.time, 24).astype(np.int64)
            np.testing.assert_array_equal(np.ldexp(ticks.astype(float), -24), raw.time)
            column = fits.Column(name="TIME", format="K", unit="s", array=ticks)
            hdus[1] = fits.BinTableHDU.from_columns(
                fits.ColDefs([column, *list(original.columns)[1:]]),
                header=original.header,
            )
            hdus[1].header["TIMEPIXR"] = 0.5
            hdus[1].header.append(
                fits.Card.fromstring("TSCAL1  = 5.9604644775390625E-08")
            )
            hdus[1].header["TNULL1"] = int(ticks[50])
        else:
            assert original.columns.names[2] == field
            hdus[1].header["TNULL3"] = int(raw.detector_id[50])
        hdus.writeto(path, checksum=True)


@pytest.mark.parametrize("mode", ["full", "index", "time"])
@pytest.mark.parametrize("field", ["TIME", "PCUID"])
def test_missing_m82_coordinate_is_not_a_photon(tmp_path, field, mode):
    raw = m82.reference_events()
    path = tmp_path / "m82-null.evt"
    _missing_coordinate(path, raw, field)
    state = StateManager()
    service = DataService(state)
    with assert_released_snapshot(), path.open("rb") as stream:
        source = GrantedReadFile(path, stream, path.stat().st_size)
        if mode == "index":
            result = service.load_event_list_by_event_count(
                str(path), "selected", start_index=37, count=91, _file_source=source
            )
        elif mode == "time":
            result = service.load_event_list_by_time_range(
                str(path),
                "selected",
                start_time=raw.time[37],
                end_time=raw.time[128],
                _file_source=source,
            )
        else:
            result = service.load_event_list(str(path), "selected", _file_source=source)
    assert not result["success"]
    assert result["error"] == "invalid_event_table"
    assert ("time" if field == "TIME" else "detector") in result["message"].lower()
    assert state.get_event_data("selected") is None


@pytest.mark.parametrize("validation", ["coordinate", "gti"])
def test_cancel_fits_validation_releases_snapshot(tmp_path, validation):
    raw = m82.reference_events()
    if validation == "coordinate":
        path = tmp_path / "m82-null.evt"
        _missing_coordinate(path, raw, "TIME")
        scan = missing_codes
    else:
        path = m82.OBSERVATION
        scan = check_gti_boundaries

    cancelled = False

    def cancellation_check():
        nonlocal cancelled
        # The real cancellation arrives while the selected validator owns
        # its raw column view, before it can return a measurement.
        if sys._getframe(1).f_code is scan.__code__:
            cancelled = True
        return cancelled

    state = StateManager()
    with assert_released_snapshot(), path.open("rb") as stream:
        source = GrantedReadFile(path, stream, path.stat().st_size)
        result = DataService(state).load_event_list_by_event_count(
            str(path), "selected", start_index=37, count=91,
            _file_source=source, _cancellation_check=cancellation_check,
        )
    assert cancelled
    assert not result["success"], result
    assert state.get_event_data("selected") is None


def test_unselected_missing_m82_time_does_not_change_valid_rows(tmp_path):
    raw = m82.reference_events()
    path = tmp_path / "m82-null.evt"
    _missing_coordinate(path, raw, "TIME")
    result, events = _read(path, *raw.time[[123, 601]])
    assert result["success"], result
    np.testing.assert_array_equal(events.time, raw.time[123:601])
    np.testing.assert_array_equal(events.pi, raw.pi[123:601])


@pytest.mark.parametrize("field", ["Energy", "energy"])
def test_missing_scaled_ev_uses_measured_energy_once(tmp_path, field):
    raw = m82.reference_events()
    path = tmp_path / "m82-ev.evt"
    _write_observation(path, raw, "ENERGY", unit="eV", field=field)
    _, loaded = _read_rows(path, "index")
    keep = raw.pi[37:128] != 6
    np.testing.assert_allclose(
        loaded.energy[keep], raw.energy[37:128][keep], rtol=2e-15
    )
    np.testing.assert_array_equal(np.ma.getmaskarray(loaded.energy), ~keep)
    assert loaded.energy_column == field
    assert loaded.energy_input_unit == "eV"
    np.testing.assert_array_equal(loaded.pi, raw.pi[37:128])


def test_centered_m82_window_retains_nulls(tmp_path):
    raw = m82.reference_events()
    path = tmp_path / "m82-centred.evt"
    _write_observation(path, raw, "ENERGY", unit="eV", centered=True)
    response, loaded = _read(path, *raw.time[[123, 601]])
    assert response["success"], response
    keep = raw.pi[123:601] != 6
    np.testing.assert_array_equal(loaded.time, raw.time[123:601])
    np.testing.assert_array_equal(loaded.pi, raw.pi[123:601])
    np.testing.assert_array_equal(np.ma.getmaskarray(loaded.energy), ~keep)
    np.testing.assert_allclose(
        loaded.energy[keep], raw.energy[123:601][keep], rtol=2e-15
    )


@pytest.mark.parametrize("mode", ["full", "index", "time"])
@pytest.mark.parametrize("missing", ["PHA", "ENERGY", "PI"])
def test_missing_rxte_fields_do_not_become_measurements(tmp_path, mode, missing):
    raw = m82.reference_events()
    path = tmp_path / "m82.evt"
    _write_observation(path, raw, missing)
    rows = slice(None) if mode == "full" else slice(37, 128)
    if mode == "time":
        response, loaded = _read(path, *raw.time[[37, 128]])
        assert response["success"], response
        data = response["data"]
    else:
        data, loaded = _read_rows(path, mode)
    np.testing.assert_array_equal(loaded.time, raw.time[rows])
    np.testing.assert_array_equal(loaded.detector_id, raw.detector_id[rows])
    # A missing raw PHA also invalidates the energy derived from that row.
    # An independently measured ENERGY or PI column stays usable.
    omitted = raw.pi[rows] == 6
    assert omitted.sum() == (55 if mode == "full" else 9)
    for attr in ("pi", "energy"):
        actual = getattr(loaded, attr)
        absent = omitted if missing in ("PHA", attr.upper()) else np.zeros_like(omitted)
        np.testing.assert_array_equal(np.ma.getmaskarray(actual), absent)
        np.testing.assert_allclose(
            actual[~absent], getattr(raw, attr)[rows][~absent], rtol=2e-15
        )
        reports = [
            row["count"]
            for row in data["validation_issues"]
            if row["type"] == f"masked_{attr}"
        ]
        assert reports == ([int(absent.sum())] if absent.any() else [])
    assert loaded.energy_origin == (
        "reader_derived" if missing == "PHA" else "file_energy"
    )


@pytest.mark.parametrize("mode", ["preview", "full", "index", "generic", "time"])
@pytest.mark.parametrize(
    "field,value", [("START", np.nan), ("START", -np.inf), ("STOP", np.inf)]
)
def test_nonfinite_m82_gti_boundary_is_not_exposure(tmp_path, mode, field, value):
    raw = m82.reference_events()
    path = tmp_path / "m82-undefined-gti.evt"
    with fits.open(m82.OBSERVATION) as hdus:
        gti = hdus[2]
        np.testing.assert_array_equal(
            gti.data[field], raw.gti[:, 0 if field == "START" else 1]
        )
        gti.data[field][0] = value
        if mode == "generic":
            del hdus[3]
            hdus[1] = fits.BinTableHDU.from_columns(
                [hdus[1].columns[0], hdus[1].columns[4]], header=hdus[1].header
            )
        hdus.writeto(path, checksum=True)
    state = StateManager()
    service = DataService(state)
    with assert_released_snapshot(), path.open("rb") as stream:
        source = GrantedReadFile(path, stream, path.stat().st_size)
        if mode == "preview":
            result = service.get_file_metadata(str(path), _file_source=source)
        elif mode == "index":
            result = service.load_event_list_by_event_count(
                str(path), "selected", start_index=37, count=91, _file_source=source
            )
        elif mode == "time":
            result = service.load_event_list_by_time_range(
                str(path),
                "selected",
                start_time=raw.time[37],
                end_time=raw.time[128],
                _file_source=source,
            )
        else:
            result = service.load_event_list(
                str(path),
                "selected",
                fmt="fits" if mode == "generic" else "ogip",
                _file_source=source,
            )
    assert not result["success"], result["message"]
    assert result["error"] == "invalid_event_table"
    assert "GTI" in result["message"] and field in result["message"]
    assert state.get_event_data("selected") is None
