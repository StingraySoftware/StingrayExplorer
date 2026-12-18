"""Granted ECSV imports preserve units, exposure, clocks and masks."""

import numpy as np
import pytest
from astropy.table import MaskedColumn, Table

from services.data_service import DataService
from services.state_manager import StateManager
from tests.test_io_utility_service import (
    file_grant_secret as file_grant_secret,
    make_grant,
)


def events():
    table = Table(
        {"TIME": [100, 200, 300], "ENERGY": [500, 1000, 2500], "PI": [10, 20, 30]}
    )
    table["TIME"].unit = "ms"
    table["ENERGY"].unit = "eV"
    table.meta.update(
        {
            "gti": [[0.0, 400000.0]],
            "gti_time_unit": "us",
            "dt": 0.5,
            "dt_unit": "ms",
            "mjdref": 58000.125,
            "timesys": "TT",
        }
    )
    return table


def load(table, tmp_path):
    path = tmp_path / "input.ecsv"
    table.write(path, format="ascii.ecsv")
    state = StateManager()
    result = DataService(state).load_event_list(
        str(path), "loaded", file_grant=make_grant(path, "read")
    )
    return result, state.get_event_data("loaded")


def test_ecsv_uses_column_and_independent_gti_units(tmp_path):
    result, event = load(events(), tmp_path)
    assert result["success"], result
    np.testing.assert_array_equal(event.time, [0.1, 0.2, 0.3])
    np.testing.assert_array_equal(event.energy, [0.5, 1.0, 2.5])
    np.testing.assert_array_equal(event.pi, [10, 20, 30])
    np.testing.assert_array_equal(event.gti, [[0.0, 0.4]])
    assert event.mjdref == 58000.125 and event.dt == 0.0005
    assert event.timesys == "TT"
    assert event.gti_time_unit == event.dt_unit == event.time_unit == "s"
    assert event.energy_unit == "keV"


@pytest.mark.parametrize(
    "problem", ["mask", "conflict", "unknown", "missing", "not_events"]
)
def test_ecsv_refuses_ambiguous_measurements_without_publication(tmp_path, problem):
    table = events()
    if problem == "mask":
        table.replace_column(
            "TIME", MaskedColumn(table["TIME"], mask=[False, True, False])
        )
    if problem == "conflict":
        table.meta["time_unit"] = "s"
    if problem == "unknown":
        table["ENERGY"].unit = "Hz"
    if problem == "missing":
        table.remove_column("TIME")
    if problem == "not_events":
        table["counts"] = [1, 2, 3]
        table.meta["err_dist"] = "poisson"
    result, event = load(table, tmp_path)
    assert not result["success"] and event is None


def test_ecsv_without_gti_keeps_unknown_exposure(tmp_path):
    from services.scientific_compatibility import stored_gti

    table = events()
    del table.meta["gti"]
    del table.meta["gti_time_unit"]
    table.meta["gti_status"] = "missing"
    result, event = load(table, tmp_path)
    assert result["success"], result
    assert stored_gti(event) is None
    assert result["data"]["gti_count"] == 0 and result["data"]["gti_warnings"]


def test_optional_hendrics_ecsv_readers(tmp_path):
    io = pytest.importorskip("hendrics.io")
    from services.io_utility_service import IOUtilityService
    from stingray import EventList, Lightcurve

    state = StateManager()
    photons = EventList(
        time=[0.1, 0.3, 0.9, 1.5], pi=[2, 4, 8, 4], gti=[[0, 2]], mjdref=58000.0
    )
    state.add_event_data("input", photons)
    curve = Lightcurve(
        [0.25, 0.75, 1.25, 1.75], [2, 1, 0, 1], dt=0.5, gti=[[0, 2]], mjdref=58000.0
    )
    state.add_lightcurve_data("bins", curve)
    service = IOUtilityService(state)
    for name, kind, expected, key, read in [
        ("input", "event_list", photons, "pi", io.load_events),
        ("bins", "lightcurve", curve, "counts", io.load_lcurve),
    ]:
        path = tmp_path / (name + ".ecsv")
        receipt = service.export_object(
            kind, name, "ecsv", str(path), make_grant(path, "write")
        )
        assert receipt["success"], receipt
        product = read(str(path))
        np.testing.assert_array_equal(product.time, expected.time)
        np.testing.assert_array_equal(product.gti, expected.gti)
        np.testing.assert_array_equal(getattr(product, key), getattr(expected, key))
        assert product.mjdref == expected.mjdref
