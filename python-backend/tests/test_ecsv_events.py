"""Granted ECSV imports preserve units, exposure, clocks and masks."""

import numpy as np
import pytest
from astropy.table import MaskedColumn, Table

from services.data_service import DataService
from services.state_manager import StateManager
from tests.mission_rxte import OBSERVATION, reference_events
from tests.mission_session import grant, grant_session as grant_session


def events():
    data = reference_events()
    table = Table(
        {"TIME": data.time * 1000, "ENERGY": data.energy * 1000, "PI": data.pi}
    )
    table["TIME"].unit = "ms"
    table["ENERGY"].unit = "eV"
    table.meta.update(
        {
            "gti": (data.gti * 1_000_000).tolist(),
            "gti_time_unit": "us",
            "dt": float(data.dt) * 1000,
            "dt_unit": "ms",
            "mjdref": float(data.mjdref),
            "timesys": data.timesys,
            "timeref": data.timeref,
            "ephem": data.ephem,
        }
    )
    return table


def load(table, tmp_path):
    path = tmp_path / "input.ecsv"
    table.write(path, format="ascii.ecsv")
    state = StateManager()
    result = DataService(state).load_event_list(
        str(path), "loaded", file_grant=grant(path, "read")
    )
    return result, state.get_event_data("loaded")


def test_ecsv_uses_column_and_independent_gti_units(tmp_path, grant_session):
    table = events()
    result, event = grant_session.submit(load, table, tmp_path).result()
    assert result["success"], result
    original = reference_events()
    np.testing.assert_array_equal(event.time, np.asarray(table["TIME"]) / 1000)
    # Re-encoding absolute TDB seconds in milliseconds can cost one native
    # ULP. NumPy's assert_array_max_ulp only supports binary16/32/64.
    assert np.all(np.abs(event.time - original.time) <= np.spacing(original.time))
    # Astropy ECSV metadata serializes a list of GTI numbers in its own
    # scalar representation, unlike the explicitly typed photon column.
    # Check the measured original's conversion to that representation and
    # the exact native conversion of the actual persisted microsecond GTIs.
    wire = Table.read(tmp_path / "input.ecsv", format="ascii.ecsv")
    gti_us = np.asarray(wire.meta["gti"])
    np.testing.assert_array_equal(
        gti_us, np.asarray(original.gti * 1_000_000, dtype=gti_us.dtype)
    )
    np.testing.assert_array_equal(
        event.gti, gti_us.astype(np.longdouble) / 1_000_000
    )
    assert event.mjdref == table.meta["mjdref"] == float(original.mjdref)
    for key in ("energy", "pi", "dt", "timesys", "timeref", "ephem"):
        np.testing.assert_array_equal(getattr(event, key), getattr(original, key))
    assert event.gti_time_unit == event.dt_unit == event.time_unit == "s"
    assert event.energy_unit == "keV"


@pytest.mark.parametrize(
    "problem", ["mask", "detector", "vector", "conflict", "unknown", "missing", "not_events"]
)
def test_ecsv_refuses_ambiguous_measurements_without_publication(
    tmp_path, problem, grant_session
):
    table = events()
    if problem == "mask":
        table.replace_column(
            "TIME", MaskedColumn(table["TIME"], mask=np.arange(len(table)) == 1)
        )
    if problem == "detector":
        table["DETECTOR_ID"] = MaskedColumn(
            reference_events().detector_id, mask=table["PI"] >= 64
        )
    if problem == "vector":
        pair = np.column_stack((table["PI"], table["ENERGY"]))
        table["CONTRAST"] = MaskedColumn(pair, mask=pair >= 64)
    if problem == "conflict":
        table.meta["time_unit"] = "s"
    if problem == "unknown":
        table["ENERGY"].unit = "Hz"
    if problem == "missing":
        table.remove_column("TIME")
    if problem == "not_events":
        curve = reference_events().to_lc(dt=0.125)
        table = curve.to_astropy_table()
        table.meta["err_dist"] = curve.err_dist
    result, event = grant_session.submit(load, table, tmp_path).result()
    assert not result["success"] and event is None


def test_ecsv_without_gti_keeps_unknown_exposure(tmp_path, grant_session):
    from services.scientific_compatibility import stored_gti

    table = events()
    del table.meta["gti"]
    del table.meta["gti_time_unit"]
    table.meta["gti_status"] = "missing"
    result, event = grant_session.submit(load, table, tmp_path).result()
    assert result["success"], result
    assert stored_gti(event) is None
    assert result["data"]["gti_count"] == 0 and result["data"]["gti_warnings"]


def export_pair(tmp_path):
    from services.io_utility_service import IOUtilityService
    from services.lightcurve_service import LightcurveService

    state = StateManager()
    original = reference_events()
    service = DataService(state)
    result = service.load_event_list(
        str(OBSERVATION), "m82", file_grant=grant(OBSERVATION, "read")
    )
    assert result["success"], result["message"]
    source = state.get_event_identity("m82")
    binned = LightcurveService(state).create_lightcurve_from_event_list(
        "m82", 0.125, "m82_lc", expected_dataset_id=source
    )
    assert binned["success"], binned["message"]
    identity = state.get_lightcurve_identity("m82_lc")
    io = IOUtilityService(state)
    for name, kind, expected in (
        ("m82", "event_list", source),
        ("m82_lc", "lightcurve", identity),
    ):
        path = tmp_path / (name + ".ecsv")
        receipt = io.export_object(
            kind,
            name,
            "ecsv",
            str(path),
            grant(path, "write"),
            expected_result_id=expected,
        )
        assert receipt["success"], receipt["message"]
        published = path.read_bytes()
        duplicate = io.export_object(
            kind,
            name,
            "ecsv",
            str(path),
            grant(path, "write"),
            expected_result_id=expected,
        )
        assert not duplicate["success"] and path.read_bytes() == published
    event_file = tmp_path / "m82.ecsv"
    curve_file = tmp_path / "m82_lc.ecsv"
    restored = service.load_event_list(
        str(event_file), "reopened", file_grant=grant(event_file, "read")
    )
    assert restored["success"], restored["message"]
    assert state.get_event_identity("reopened") != source
    events = state.get_event_data("reopened")
    for key in (
        "time",
        "energy",
        "pi",
        "detector_id",
        "gti",
        "dt",
        "mjdref",
        "timesys",
        "timeref",
        "ephem",
        "mission",
        "instr",
    ):
        np.testing.assert_array_equal(getattr(events, key), getattr(original, key))
    assert events.event_export_history[-1]["result_id"] == source
    table = Table.read(curve_file, format="ascii.ecsv")
    assert table.meta["result_identity"]["result_id"] == identity
    np.testing.assert_array_equal(table["counts"], original.to_lc(dt=0.125).counts)
    return event_file, curve_file


@pytest.fixture(scope="module")
def exports(tmp_path_factory, grant_session):
    return grant_session.submit(export_pair, tmp_path_factory.mktemp("ecsv")).result()


def test_rxte_granted_ecsv_round_trip(exports):
    assert all(path.is_file() for path in exports)


def test_optional_hendrics_ecsv_readers(exports):
    pytest.importorskip("hendrics.io")
    from tests.check_rxte_hendrics import check

    check(*exports)


def _channel_round_trip(tmp_path, kind, fmt):
    from astropy import units as u
    from astropy.table import Column
    from astropy.utils.masked import Masked

    from models.event_selection import EventSelection
    from services.event_selection import EventSelectionError, apply_event_selection
    from services.io_utility_service import IOUtilityService
    from services.project_service import decode, encode

    raw = reference_events()
    original = raw.energy.copy()
    missing = raw.pi >= 64
    state = StateManager()
    field = "pi" if kind == "pi" else "energy"
    if kind == "quantity":
        raw.energy = original * 1000 * u.eV
    elif kind == "column":
        raw.energy = Column(original * 1000, unit="eV")
    elif kind == "masked_quantity":
        raw.energy = Masked(original * 1000 * u.eV, mask=missing)
    elif kind == "masked_column":
        raw.energy = MaskedColumn(original * 1000, unit="eV", mask=missing)
    else:
        raw.pi = np.ma.array(raw.pi, mask=missing)
    state.add_event_data("m82", raw)
    path = tmp_path / ("channels." + fmt)
    result = IOUtilityService(state).export_object(
        "event_list", "m82", fmt, str(path), grant(path, "write"),
        expected_result_id=state.get_event_identity("m82"),
    )
    assert result["success"], result["message"]
    table = Table.read(path, format="ascii.ecsv" if fmt == "ecsv" else "hdf5")
    unit = "keV" if field == "pi" else "eV"
    assert str(table["energy"].unit) == table.meta["energy_unit"] == unit
    mask = np.ma.getmaskarray(getattr(raw, field))
    np.testing.assert_array_equal(np.ma.getmaskarray(table[field]), mask)
    loaded = DataService(state).load_event_list(str(path), "read", file_grant=grant(path, "read"))
    assert loaded["success"], loaded["message"]
    events = state.get_event_data("read")
    for item in (events, decode(encode(events))):
        assert item.energy_unit == "keV"
        if unit == "eV":
            assert item.energy_input_unit == "eV"
        for key in ("time", "detector_id", "gti", "timesys", "timeref", "mjdref"):
            np.testing.assert_array_equal(getattr(item, key), getattr(raw, key))
        np.testing.assert_array_equal(np.ma.getmaskarray(getattr(item, field)), mask)
        valid = ~mask
        np.testing.assert_array_equal(item.energy[valid], original[valid])
        np.testing.assert_array_equal(item.pi[valid], raw.pi[valid])
        if mask.any():
            selection = (EventSelection(pi_range=[0, 64]) if field == "pi" else
                         EventSelection(energy_range=[2, 5]))
            with pytest.raises(EventSelectionError, match="masked"):
                apply_event_selection(item, selection)
            assert any(issue["type"] == f"masked_{field}" for issue in loaded["data"]["validation_issues"])
        else:
            selected = apply_event_selection(item, EventSelection(energy_range=[2, 5]))
            np.testing.assert_array_equal(selected.time, raw.time[(original >= 2) & (original < 5)])


@pytest.mark.parametrize("kind", ["quantity", "column", "masked_quantity", "masked_column", "pi"])
@pytest.mark.parametrize("fmt", ["ecsv", "hdf5"])
def test_rxte_exported_channels_load_with_units_and_masks(tmp_path, grant_session, kind, fmt):
    if fmt == "hdf5":
        pytest.importorskip("h5py")
    grant_session.submit(_channel_round_trip, tmp_path, kind, fmt).result()


def _weights_round_trip(tmp_path, fmt):
    from services.io_utility_service import IOUtilityService
    from services.project_service import decode, encode
    from services.weighted_events import WeightedRequest, WeightedService

    raw = reference_events()
    rejected = raw.pi >= 64
    raw.pi_contrast = np.ma.array((raw.pi.astype(float) - 32) / 4, mask=rejected)
    state = StateManager()
    state.add_event_data("input", raw)
    path = tmp_path / ("weighted." + fmt)
    result = IOUtilityService(state).export_object(
        "event_list", "input", fmt, str(path), grant(path, "write"),
        expected_result_id=state.get_event_identity("input"),
    )
    assert result["success"], result["message"]
    table = Table.read(path, format="ascii.ecsv" if fmt == "ecsv" else "hdf5")
    np.testing.assert_array_equal(np.ma.getmaskarray(table["pi_contrast"]), rejected)
    result = DataService(state).load_event_list(str(path), "read", file_grant=grant(path, "read"))
    assert result["success"], result["message"]
    loaded = state.get_event_data("read")
    for item in (loaded, decode(encode(loaded))):
        np.testing.assert_array_equal(item.time, raw.time)
        np.testing.assert_array_equal(item.gti, raw.gti)
        np.testing.assert_array_equal(np.ma.getmaskarray(item.pi_contrast), rejected)
        np.testing.assert_array_equal(item.pi_contrast[~rejected], raw.pi_contrast[~rejected])

    args = dict(
        event_list_name="read", expected_dataset_id=state.get_event_identity("read"),
        weight_column="pi_contrast", dt=0.25, output_name="curve",
    )
    failed = WeightedService(state).run(WeightedRequest(**args))
    assert not failed["success"] and "masked" in failed["message"]
    assert not state.get_lightcurve_identity("curve")
    result = WeightedService(state).run(WeightedRequest(**args, selection={"pi_range": [0, 64]}))
    assert result["success"], result["message"]
    curve = state.get_lightcurve_data("curve")
    start = raw.gti[0, 0]
    edges = start + np.arange(397) / 4
    keep = ~rejected & (raw.time >= start) & (raw.time < edges[-1])
    weight = raw.pi_contrast.data[keep]
    counts = np.histogram(raw.time[keep], edges, weights=weight)[0]
    variance = np.histogram(raw.time[keep], edges, weights=weight**2)[0]
    np.testing.assert_array_equal(curve.time, edges[:-1] + 0.125)
    np.testing.assert_array_equal(curve.counts, counts)
    np.testing.assert_allclose(curve.counts_err, np.sqrt(variance), rtol=2e-14)


@pytest.mark.parametrize("fmt", ["ecsv", "hdf5"])
def test_masked_weight_column_round_trip(tmp_path, grant_session, fmt):
    if fmt == "hdf5":
        pytest.importorskip("h5py")
    grant_session.submit(_weights_round_trip, tmp_path, fmt).result(timeout=60)


def _read_stingray_hdf5(tmp_path):
    from stingray import EventList

    original = reference_events()
    path = tmp_path / "m82.hdf5"
    original.write(str(path), fmt="hdf5")
    state = StateManager()
    result = DataService(state).load_event_list(str(path), "loaded", file_grant=grant(path, "read"))
    assert result["success"], result["message"]
    observed = state.get_event_data("loaded")
    for field in ("time", "pi", "energy", "detector_id", "gti", "timesys", "timeref"):
        np.testing.assert_array_equal(getattr(observed, field), getattr(original, field))
    # Stingray's ordinary external writer can round a native x87 scalar epoch
    # to float64 before storing it, without supplying any residual. Verify the
    # actual bytes' recorded numerical representation and the public reader.
    table = Table.read(path, format="hdf5")
    recorded = np.asarray(table.meta["mjdref"])
    assert recorded.dtype.kind == "f"
    np.testing.assert_array_equal(recorded, np.asarray(original.mjdref).astype(recorded.dtype))
    np.testing.assert_array_equal(observed.mjdref, recorded)
    np.testing.assert_array_equal(observed.mjdref, EventList.read(str(path), fmt="hdf5").mjdref)


def test_legacy_stingray_hdf5_rxte(tmp_path, grant_session):
    pytest.importorskip("h5py")
    grant_session.submit(_read_stingray_hdf5, tmp_path).result()
