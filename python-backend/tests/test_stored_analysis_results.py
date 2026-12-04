"""Var-energy, correlation and dead-time results stored under an output name.

Each analysis returns the same response with or without ``output_name``; with
one, a record is published to ``analysis_results`` that the registry
identifies by its operation, that a project saves and reopens with identical
values and provenance, and that General I/O exports as verified tables.
"""

import json
import math

import numpy as np
import pytest
from astropy.io import fits
from astropy.table import Table
from stingray import EventList

from services.correlation_service import CorrelationService
from services.deadtime_service import DeadtimeService
from services.io_utility_service import IOUtilityService
from services.project_service import ProjectService
from services.result_registry import kind_of
from services.state_manager import StateManager
from services.stored_results import STORED_OPERATIONS
from services.varenergy_service import VarEnergyService
from tests.test_io_utility_service import TEST_SECRET, make_grant
from tests.test_varenergy_service import modulated_event_list

ESPEC = dict(energy_min=0.5, energy_max=10.0, n_bands=4)
FREQ = dict(freq_min=0.1, freq_max=1.0)
VARENERGY = dict(bin_time=0.0625, **ESPEC)


@pytest.fixture(autouse=True)
def file_grant_secret(monkeypatch):
    monkeypatch.setenv("STINGRAY_FILE_GRANT_SECRET", TEST_SECRET)


@pytest.fixture(scope="module")
def inputs():
    """Event lists shared (read-only) by every case."""
    rng = np.random.default_rng(42)
    dead = EventList(
        time=np.sort(rng.uniform(0.0, 200.0, 60000)), gti=[[0.0, 200.0]]
    ).apply_deadtime(0.0025)
    detectors = {}
    for name, seed in (("det_a", 11), ("det_b", 12)):
        times = np.sort(np.random.default_rng(seed).uniform(0.0, 64.0, 20000))
        detectors[name] = EventList(time=times, gti=[[0.0, 64.0]]).apply_deadtime(
            0.0025
        )
    return {
        "mod": modulated_event_list(n_events=40000),
        "mod2": modulated_event_list(seed=23, n_events=40000),
        "dead": dead,
        **detectors,
    }


def _state(inputs):
    state = StateManager()
    for name, events in inputs.items():
        state.add_event_data(name, events)
    return state


# operation -> (call(state, **kw), columns that must be stored unchanged)
CASES = {
    "varenergy_rms_spectrum": (
        lambda s, **kw: VarEnergyService(s).rms_spectrum(
            "mod", segment_size=8.0, **FREQ, **VARENERGY, **kw
        ),
        ("energy", "spectrum", "spectrum_error"),
    ),
    "varenergy_lag_spectrum": (
        lambda s, **kw: VarEnergyService(s).lag_spectrum(
            "mod", segment_size=8.0, ref_min=0.5, ref_max=3.0, **FREQ, **VARENERGY, **kw
        ),
        ("energy", "spectrum", "spectrum_error"),
    ),
    "varenergy_excess_variance_spectrum": (
        lambda s, **kw: VarEnergyService(s).excess_variance_spectrum(
            "mod", **VARENERGY, **kw
        ),
        ("energy", "spectrum", "spectrum_error"),
    ),
    "varenergy_variable_energy_spectrum": (
        lambda s, **kw: VarEnergyService(s).variable_energy_spectrum(
            "mod", segment_size=8.0, **FREQ, **VARENERGY, **kw
        ),
        ("energy",),
    ),
    "varenergy_covariance_spectrum": (
        lambda s, **kw: VarEnergyService(s).covariance_spectrum(
            "mod", **FREQ, **VARENERGY, **kw
        ),
        ("energy", "spectrum", "spectrum_error"),
    ),
    "varenergy_averaged_covariance_spectrum": (
        lambda s, **kw: VarEnergyService(s).avg_covariance_spectrum(
            "mod", segment_size=8.0, **FREQ, **VARENERGY, **kw
        ),
        ("energy", "spectrum", "spectrum_error"),
    ),
    "correlation_auto": (
        lambda s, **kw: CorrelationService(s).auto_correlation(
            "mod", dt=0.25, norm="variance", **kw
        ),
        ("time_lags", "corr"),
    ),
    "correlation_cross": (
        lambda s, **kw: CorrelationService(s).cross_correlation(
            "mod", "mod2", dt=0.25, **kw
        ),
        ("time_lags", "corr"),
    ),
    "deadtime_pds_correction": (
        lambda s, **kw: DeadtimeService(s).calculate_pds_correction(
            "dead", dt=0.001, segment_size=20.0, dead_time=0.0025, **kw
        ),
        ("freq", "power_uncorrected", "power_corrected"),
    ),
    "deadtime_fad_correction": (
        lambda s, **kw: DeadtimeService(s).calculate_fad_correction(
            "det_a", "det_b", dt=1.0 / 512, segment_size=2.0, **kw
        ),
        ("freq", "pds1", "pds2", "ptot", "cs", "cs_real"),
    ),
}


def test_every_stored_operation_has_a_case():
    assert set(CASES) == set(STORED_OPERATIONS)


@pytest.fixture(scope="module")
def stored(inputs):
    """One state holding every result, plus each plain and stored response."""
    state = _state(inputs)
    plain, named = {}, {}
    for operation, (call, _) in CASES.items():
        plain[operation] = call(state)
        assert plain[operation]["success"], (operation, plain[operation])
        named[operation] = call(state, output_name=f"stored {operation}")
        assert named[operation]["success"], (operation, named[operation])
    return state, plain, named


@pytest.mark.parametrize("operation", sorted(CASES))
def test_storing_keeps_the_response_and_publishes_an_identified_record(
    stored, operation
):
    state, plain, named = stored
    # The response payload is unchanged by storing.
    assert named[operation]["data"] == plain[operation]["data"]
    assert "name" not in plain[operation]["data"]
    assert "provenance" not in plain[operation]["data"]

    record = state.get_analysis_result(f"stored {operation}")
    key, label, plot = STORED_OPERATIONS[operation]
    kind = kind_of("analysis_results", record)
    assert (kind.key, kind.label, kind.default_plot) == (key, label, plot)
    assert kind.identity == "provenance"
    assert record["name"] == f"stored {operation}"

    data = named[operation]["data"]
    for column in CASES[operation][1]:
        assert record[column] == data[column], column
    assert record["warnings"] == data["warnings"]

    provenance = record["provenance"]
    assert provenance["operation"] == operation
    assert provenance["parameters"]["output_name"] == f"stored {operation}"
    assert provenance["backend_session_id"] == state.session_id
    assert provenance["stingray_version"]
    assert provenance["created_at"]
    # Detached: mutating the response cannot change the stored record.
    data["warnings"].append("mutated")
    assert "mutated" not in record["warnings"]
    data["warnings"].pop()


def test_variable_energy_record_flattens_each_spectrum_into_columns(stored):
    state, _, named = stored
    data = named["varenergy_variable_energy_spectrum"]["data"]
    record = state.get_analysis_result("stored varenergy_variable_energy_spectrum")
    for part in ("counts", "rms", "lag"):
        assert record[part] == data[part]["spectrum"]
        assert record[f"{part}_error"] == data[part]["error"]
    assert record["metadata"]["units"]["lag"] == "s"
    assert record["metadata"]["non_column_fields"] == ["freq_range", "ref_band"]


def test_provenance_records_inputs_and_effective_settings(stored):
    state, _, _ = stored
    lag = state.get_analysis_result("stored varenergy_lag_spectrum")["provenance"]
    assert lag["input_source"] == {
        "kind": "event_list",
        "name": "mod",
        "selection": None,
    }
    assert lag["parameters"]["ref_band"] == [0.5, 3.0]
    assert lag["parameters"]["segment_size"] == 8.0
    cross = state.get_analysis_result("stored correlation_cross")["provenance"]
    assert cross["input_source"]["names"] == ["mod", "mod2"]
    assert cross["parameters"]["mode"] == "same"
    pds = state.get_analysis_result("stored deadtime_pds_correction")["provenance"]
    assert pds["parameters"]["dead_time"] == 0.0025
    assert pds["parameters"]["requested_dt"] == 0.001
    cov = state.get_analysis_result("stored varenergy_covariance_spectrum")
    assert cov["provenance"]["parameters"]["segment_derived_from_longest_gti"] is True


def test_results_without_an_output_name_are_not_stored(inputs):
    state = _state(inputs)
    for call, _ in CASES.values():
        assert call(state)["success"]
    assert state.get_analysis_result() == []


@pytest.mark.parametrize("operation", sorted(CASES))
def test_invalid_or_taken_names_fail_before_anything_is_stored(inputs, operation):
    state = _state(inputs)
    call = CASES[operation][0]
    rejected = call(state, output_name=" padded ")
    assert not rejected["success"]
    assert "whitespace" in rejected["message"]
    assert state.get_analysis_result() == []

    state.add_analysis_result("taken", {"value": [1.0]})
    duplicate = call(state, output_name="taken")
    assert not duplicate["success"]
    assert "already exists" in duplicate["message"]
    assert state.get_analysis_result("taken") == {"value": [1.0]}


def test_stored_results_are_listed_with_their_kind_and_formats(stored):
    state, _, _ = stored
    listed = IOUtilityService(state).list_exportable_objects()
    assert listed["success"], listed
    by_name = {item["name"]: item for item in listed["data"]["objects"]}
    for operation, (key, _, plot) in STORED_OPERATIONS.items():
        entry = by_name[f"stored {operation}"]
        assert entry["object_type"] == "analysis_result"
        assert entry["kind"] == key
        assert entry["default_plot"] == plot
        assert entry["exportable"] is True, entry
        assert {"csv", "ecsv", "json", "fits"} <= set(entry["formats"])


def test_save_and_reopen_restore_identical_values_and_provenance(stored, tmp_path):
    state, _, _ = stored
    path = tmp_path / "stored.srproj"
    saved = ProjectService(state_manager=state).save(
        str(path), make_grant(path, "write"), {}, None
    )
    assert saved["success"], saved

    reopened_state = StateManager()
    opened = ProjectService(state_manager=reopened_state).reopen(
        str(path), make_grant(path, "read")
    )
    assert opened["success"], opened
    for operation in CASES:
        name = f"stored {operation}"
        original = state.get_analysis_result(name)
        restored = reopened_state.get_analysis_result(name)
        assert restored == original, operation
        assert json.dumps(restored, sort_keys=True) == json.dumps(
            original, sort_keys=True
        )
        assert (
            kind_of("analysis_results", restored).key == STORED_OPERATIONS[operation][0]
        )


def _same(actual, expected):
    assert len(actual) == len(expected)
    for got, want in zip(actual, expected):
        if want is None:
            assert got is None or (isinstance(got, float) and math.isnan(got))
        else:
            assert got == pytest.approx(want, rel=0, abs=0)


@pytest.mark.parametrize("operation", sorted(CASES))
@pytest.mark.parametrize("export_format", ["json", "ecsv", "fits", "csv"])
def test_stored_results_export_their_columns_and_provenance(
    stored, operation, export_format, tmp_path
):
    state, _, _ = stored
    name = f"stored {operation}"
    record = state.get_analysis_result(name)
    path = tmp_path / f"export.{export_format}"
    result = IOUtilityService(state).export_object(
        "analysis_result", name, export_format, str(path), make_grant(path, "write")
    )
    assert result["success"], result
    assert result["data"]["verified"] is True
    assert result["data"]["row_count"] == len(record[CASES[operation][1][0]])
    columns = CASES[operation][1]
    if export_format == "json":
        payload = json.loads(path.read_text(encoding="utf-8"))
        for column in columns:
            assert payload["columns"][column] == record[column]
        units = record["metadata"]["units"]
        for column, unit in units.items():
            assert payload["column_units"][column] == unit
        assert payload["metadata"]["provenance"] == record["provenance"]
        assert payload["metadata"]["name"] == name
    elif export_format == "ecsv":
        table = Table.read(path, format="ascii.ecsv")
        for column in columns:
            _same(
                np.ma.filled(table[column].astype(float), np.nan).tolist(),
                record[column],
            )
        assert table.meta["provenance"]["operation"] == operation
    elif export_format == "fits":
        with fits.open(path, checksum=True) as hdul:
            for column in columns:
                _same(hdul["DATA"].data[column].tolist(), record[column])
    else:
        table = Table.read(path, format="ascii.csv")
        for column in columns:
            _same(
                np.ma.filled(table[column].astype(float), np.nan).tolist(),
                record[column],
            )


ROUTES = {
    "varenergy_rms_spectrum": (
        "/api/varenergy/rms-spectrum",
        {"event_list_name": "mod", "segment_size": 8.0, **FREQ, **VARENERGY},
    ),
    "varenergy_lag_spectrum": (
        "/api/varenergy/lag-spectrum",
        {"event_list_name": "mod", "segment_size": 8.0, **FREQ, **VARENERGY},
    ),
    "varenergy_excess_variance_spectrum": (
        "/api/varenergy/excess-variance",
        {"event_list_name": "mod", **VARENERGY},
    ),
    "varenergy_variable_energy_spectrum": (
        "/api/varenergy/variable-energy-spectrum",
        {"event_list_name": "mod", "segment_size": 8.0, **FREQ, **VARENERGY},
    ),
    "varenergy_covariance_spectrum": (
        "/api/varenergy/covariance-spectrum",
        {"event_list_name": "mod", **FREQ, **VARENERGY},
    ),
    "varenergy_averaged_covariance_spectrum": (
        "/api/varenergy/avg-covariance-spectrum",
        {"event_list_name": "mod", "segment_size": 8.0, **FREQ, **VARENERGY},
    ),
    "correlation_auto": (
        "/api/correlation/auto-correlation",
        {"event_list_name": "mod", "dt": 0.25},
    ),
    "correlation_cross": (
        "/api/correlation/cross-correlation",
        {"event_list_1_name": "mod", "event_list_2_name": "mod2", "dt": 0.25},
    ),
    "deadtime_pds_correction": (
        "/api/deadtime/pds-correction",
        {
            "event_list_name": "dead",
            "dt": 0.001,
            "segment_size": 20.0,
            "dead_time": 0.0025,
        },
    ),
    "deadtime_fad_correction": (
        "/api/deadtime/fad-correction",
        {
            "event_list_1_name": "det_a",
            "event_list_2_name": "det_b",
            "dt": 1.0 / 512,
            "segment_size": 2.0,
        },
    ),
}


@pytest.mark.asyncio
async def test_every_route_accepts_an_optional_output_name(inputs):
    import httpx

    from main import create_app
    from tests.backend_auth import (
        TEST_BACKEND_AUTH_HEADERS,
        TEST_BACKEND_SESSION_SECRET,
    )
    from utils.performance_monitor import PerformanceMonitor

    assert set(ROUTES) == set(STORED_OPERATIONS)
    app = create_app(session_secret=TEST_BACKEND_SESSION_SECRET)
    app.state.state_manager = _state(inputs)
    app.state.performance_monitor = PerformanceMonitor()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers=TEST_BACKEND_AUTH_HEADERS,
    ) as client:
        for operation, (path, body) in ROUTES.items():
            plain = (await client.post(path, json=body)).json()
            named = (
                await client.post(path, json={**body, "output_name": operation})
            ).json()
            assert plain["success"] and named["success"], (operation, named)
            assert named["data"] == plain["data"]
            record = app.state.state_manager.get_analysis_result(operation)
            assert record["provenance"]["operation"] == operation
    assert len(app.state.state_manager.get_analysis_result()) == len(ROUTES)
