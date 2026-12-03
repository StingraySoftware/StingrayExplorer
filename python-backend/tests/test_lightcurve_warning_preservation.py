"""Scientific light-curve advisories remain attached to their actual product."""

from copy import deepcopy
import warnings

from astropy.table import Table
import numpy as np
import pytest
from stingray import EventList

from services.io_utility_service import IOUtilityService
from services.lightcurve_service import LightcurveService
from services.project_service import ProjectService
from services.state_manager import StateManager
from tests.test_io_utility_service import TEST_SECRET, make_grant


def _instrument_events(state):
    """Twenty photons on a 0.3 s clock, with ten complete 0.6 s bins."""
    events = EventList(time=np.arange(0.15, 6, 0.3), dt=0.3, gti=[[0, 6]])
    state.add_event_data("instrument", events)
    return events


def _rounded_lightcurve(state):
    result = LightcurveService(state).create_lightcurve_from_event_list(
        "instrument", dt=0.5, output_name="rounded"
    )
    assert result["success"], result
    assert result["data"]["dt"] == pytest.approx(0.6)
    assert result["data"]["parameters"]["requested_dt"] == 0.5
    assert result["data"]["parameters"]["dt"] == pytest.approx(0.6)
    return result


def test_instrument_rounding_warnings_are_captured_and_frozen(state_manager):
    events = _instrument_events(state_manager)
    original_times, original_gtis = events.time.copy(), events.gti.copy()
    with warnings.catch_warnings(record=True) as leaked:
        warnings.simplefilter("always")
        result = _rounded_lightcurve(state_manager)

    assert not leaked, [str(item.message) for item in leaked]
    captured = deepcopy(result["data"]["warnings"])
    assert any("time resolution of 0.3" in message for message in captured)
    assert any("dt (0.6)" in message for message in captured)
    assert captured == list(dict.fromkeys(captured))
    assert result["warnings"] == captured
    stored = state_manager.get_lightcurve_data("rounded")
    assert stored.result_identity["warnings"] == captured
    np.testing.assert_array_equal(stored.counts, np.full(10, 2.0))
    np.testing.assert_array_equal(events.time, original_times)
    np.testing.assert_array_equal(events.gti, original_gtis)
    assert events.dt == 0.3

    # API response edits must not relabel the stored scientific record or its
    # independently returned warning list.
    result["data"]["warnings"].append("response edit")
    assert result["warnings"] == captured
    result["warnings"].append("top-level edit")
    service = LightcurveService(state_manager)
    viewed = service.get_lightcurve_data("rounded")
    listed = service.list_lightcurves()["data"][0]
    assert viewed["warnings"] == captured
    assert viewed["data"]["warnings"] == captured
    assert listed["warnings"] == captured
    assert stored.result_identity["warnings"] == captured


def test_rebin_preserves_original_advisories_without_mutating_parent(state_manager):
    _instrument_events(state_manager)
    parent = _rounded_lightcurve(state_manager)
    original_identity = deepcopy(
        state_manager.get_lightcurve_data("rounded").result_identity
    )
    rebinned = LightcurveService(state_manager).rebin_lightcurve(
        "rounded", 2, "coarser", expected_result_id=parent["data"]["result_id"]
    )

    assert rebinned["success"], rebinned
    assert rebinned["data"]["dt"] == pytest.approx(1.2)
    assert rebinned["warnings"] == rebinned["data"]["warnings"]
    assert set(parent["warnings"]).issubset(rebinned["warnings"])
    assert rebinned["data"]["result_id"] != parent["data"]["result_id"]
    assert (
        rebinned["data"]["provenance"]["parent_result"]["result_id"]
        == (parent["data"]["result_id"])
    )
    assert (
        state_manager.get_lightcurve_data("rounded").result_identity
        == original_identity
    )
    assert (
        state_manager.get_lightcurve_data("coarser").result_identity["warnings"]
        == rebinned["warnings"]
    )


def test_rounding_advisories_survive_a_failed_empty_bin_selection(state_manager):
    _instrument_events(state_manager)
    result = LightcurveService(state_manager).create_lightcurve_from_event_list(
        "instrument", dt=0.5, output_name="empty", gti=[[0.1, 0.2]]
    )

    assert not result["success"], result
    assert "no complete light-curve bins" in result["message"]
    assert any("time resolution of 0.3" in message for message in result["warnings"])
    assert not state_manager.has_lightcurve_data("empty")


def test_project_and_ecsv_export_preserve_scientific_warnings(
    state_manager, tmp_path, monkeypatch
):
    monkeypatch.setenv("STINGRAY_FILE_GRANT_SECRET", TEST_SECRET)
    _instrument_events(state_manager)
    created = _rounded_lightcurve(state_manager)
    rebinned = LightcurveService(state_manager).rebin_lightcurve(
        "rounded", 2, "coarser"
    )
    assert rebinned["success"], rebinned
    identities = {
        name: deepcopy(state_manager.get_lightcurve_data(name).result_identity)
        for name in ("rounded", "coarser")
    }
    path = tmp_path / "with-warnings.srproj"
    saved = ProjectService(state_manager).save(str(path), make_grant(path, "write"), {})
    assert saved["success"], saved

    restored = StateManager()
    opened = ProjectService(restored).reopen(str(path), make_grant(path, "read"))
    assert opened["success"], opened
    for name, identity in identities.items():
        viewed = LightcurveService(restored).get_lightcurve_data(name)
        assert viewed["success"], viewed
        assert viewed["data"]["result_id"] == identity["result_id"]
        assert viewed["data"]["warnings"] == identity["warnings"]
        assert viewed["warnings"] == identity["warnings"]
        assert restored.get_lightcurve_data(name).result_identity == identity
        np.testing.assert_array_equal(
            restored.get_lightcurve_data(name).counts,
            state_manager.get_lightcurve_data(name).counts,
        )
        destination = tmp_path / f"{name}.ecsv"
        exported = IOUtilityService(restored).export_object(
            "lightcurve",
            name,
            "ecsv",
            str(destination),
            make_grant(destination, "write"),
            expected_result_id=identity["result_id"],
        )
        assert exported["success"], exported
        assert exported["data"]["verified"]
        table = Table.read(destination, format="ascii.ecsv")
        assert table.meta["result_identity"] == identity
        assert set(created["warnings"]).issubset(
            table.meta["result_identity"]["warnings"]
        )
