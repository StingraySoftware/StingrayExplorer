"""Stable light-curve handles and immutable calculation records."""

from concurrent.futures import ThreadPoolExecutor
import json
import sys

import numpy as np
import pytest

from services.lightcurve_service import LightcurveService
from tests.mission_rxte import observed_window
from tests.test_process_jobs import _client, worker_application


def _measured_curve(n):
    events = observed_window(((0, n),))
    curve = events.to_lc(dt=1)
    np.testing.assert_array_equal(
        curve.counts, np.histogram(events.time, np.arange(n + 1))[0]
    )
    return curve


def _create(service, name="base", **kwargs):
    response = service.create_lightcurve_from_event_list(
        "ev1", dt=0.5, output_name=name, **kwargs
    )
    assert response["success"], response
    return response["data"]


def test_lightcurve_identity_is_stable_across_create_get_and_list(m82_window):
    service = LightcurveService(m82_window)
    created = _create(service, gti=[[2, 10]])
    viewed = service.get_lightcurve_data("base")["data"]
    listed = service.list_lightcurves()["data"][0]

    for payload in (created, viewed, listed):
        json.dumps(payload, allow_nan=False)
        assert payload["result_id"] == m82_window.get_lightcurve_identity("base")
        assert payload["backend_session_id"] == m82_window.session_id
        assert payload["inputs"][0]["name"] == "ev1"
        assert payload["inputs"][0]["dataset_id"] == m82_window.get_event_identity(
            "ev1"
        )
        assert payload["parameters"]["requested_dt"] == 0.5
        assert payload["parameters"]["dt"] == 0.5
        assert payload["parameters"]["gti"] == [[2, 10]]


def test_returned_parameters_and_inputs_do_not_mutate_saved_calculation(m82_window):
    service = LightcurveService(m82_window)
    created = _create(service, gti=[[2, 10]])
    epoch = m82_window.get_event_data("ev1").mjdref
    original_input_id = created["inputs"][0]["dataset_id"]
    created["inputs"][0]["name"] = "edited in response"
    created["inputs"][0]["timing"]["mjdref"] = "99999"
    created["parameters"]["gti"][0][0] = 8
    created["parameters"]["dt"] = 9
    created["provenance"]["original_parameters"]["dt"] = 10

    assert m82_window.remove_event_data("ev1")
    m82_window.add_event_data("ev1", observed_window(((8, 72),)))
    viewed = service.get_lightcurve_data("base")["data"]
    assert viewed["inputs"][0]["name"] == "ev1"
    assert viewed["inputs"][0]["dataset_id"] == original_input_id
    assert viewed["inputs"][0]["dataset_id"] != m82_window.get_event_identity("ev1")
    assert viewed["inputs"][0]["timing"]["mjdref"] == str(epoch)
    assert viewed["parameters"]["dt"] == 0.5
    assert viewed["parameters"]["gti"] == [[2, 10]]
    assert viewed["provenance"]["original_parameters"]["dt"] == 0.5


@pytest.mark.parametrize("operation", ["create", "rebin"])
@pytest.mark.parametrize("explicit", [False, True])
def test_parent_replaced_after_capture_prevents_publication(
    m82_window, operation, explicit
):
    """Coordinate real replacement just after the source lock has been released."""
    state = m82_window
    service = LightcurveService(state)
    if operation == "create":
        parent = state.get_event_identity("ev1")
        snapshot = state.copy_event_data_with_identity
        replacement = observed_window(((2, 10),))

        def replace():
            assert state.remove_event_data("ev1")
            state.add_event_data("ev1", replacement)
            return state.get_event_identity("ev1")

        def calculate():
            return service.create_lightcurve_from_event_list(
                "ev1", 1, "late", expected_dataset_id=parent if explicit else None
            )
    else:
        parent = _create(service)["result_id"]
        snapshot = state.copy_lightcurve_data_with_identity
        replacement = _measured_curve(8)

        def replace():
            assert state.remove_lightcurve_data("base")
            state.add_lightcurve_data("base", replacement)
            return state.get_lightcurve_identity("base")

        def calculate():
            return service.rebin_lightcurve(
                "base", 2, "late", expected_result_id=parent if explicit else None
            )

    replacements = []
    with ThreadPoolExecutor(max_workers=1) as pool:

        def after_snapshot(frame, event, result):
            if (
                event == "return"
                and frame.f_code is snapshot.__code__
                and result is not None
            ):
                replacements.append(pool.submit(replace).result(timeout=10))

        previous = sys.getprofile()
        try:
            sys.setprofile(after_snapshot)
            response = calculate()
        finally:
            sys.setprofile(previous)
    assert len(replacements) == 1 and replacements[0] != parent
    assert not state.has_lightcurve_data("late")
    assert not response["success"] and "deleted or replaced" in response["message"]


def test_rebin_rejects_a_deleted_and_reused_name(m82_window):
    service = LightcurveService(m82_window)
    old = _create(service)
    assert service.delete_lightcurve("base")["success"]
    replacement = _create(service)
    assert replacement["result_id"] != old["result_id"]

    response = service.rebin_lightcurve(
        "base", 2, "stale_rebin", expected_result_id=old["result_id"]
    )
    assert not response["success"], response
    assert "no longer available" in response["error"]
    assert not m82_window.has_lightcurve_data("stale_rebin")


def test_rebin_records_parent_and_preserves_original_creation_parameters(m82_window):
    service = LightcurveService(m82_window)
    created = _create(service, gti=[[2, 10]])
    rebinned = service.rebin_lightcurve(
        "base", 2, "rebinned", expected_result_id=created["result_id"]
    )
    assert rebinned["success"], rebinned
    data = rebinned["data"]
    assert data["result_id"] != created["result_id"]
    assert data["result_id"] == m82_window.get_lightcurve_identity("rebinned")
    assert data["parameters"]["rebin_factor"] == 2
    assert data["parameters"]["dt"] == 1
    assert data["provenance"]["parent_result"]["result_id"] == created["result_id"]
    assert data["provenance"]["original_parameters"] == created["parameters"]
    assert data["inputs"] == created["inputs"]
    data["inputs"][0]["name"] = "response edit"
    viewed = service.get_lightcurve_data("rebinned")["data"]
    assert viewed["inputs"][0]["name"] == "ev1"
    np.testing.assert_array_equal(
        m82_window.get_lightcurve_data("rebinned").gti, [[2, 10]]
    )


def test_rebin_preserves_timing_and_selection_metadata_and_actual_tail_exposure(
    m82_window,
):
    events = m82_window.get_event_data("ev1")
    service = LightcurveService(m82_window)
    created = _create(service, gti=[[2, 10]])
    response = service.rebin_lightcurve(
        "base", 3, "factor_three", expected_result_id=created["result_id"]
    )

    assert response["success"], response
    stored = m82_window.get_lightcurve_data("factor_three")
    assert stored.timesys == events.timesys == "tdb"
    assert stored.timeref == events.timeref == "solarsystem"
    assert stored.ephem == events.ephem == "de430"
    assert stored.mjdref == events.mjdref
    np.testing.assert_array_equal(
        stored.counts, np.diff(np.searchsorted(events.time, 2 + np.arange(6) * 1.5))
    )
    np.testing.assert_array_equal(stored.gti, [[2, 9.5]])
    assert stored.exposure == pytest.approx(5 * 1.5)
    assert stored.gti_selection == m82_window.get_lightcurve_data("base").gti_selection
    assert response["data"]["parameters"]["dt"] == 1.5
    assert (
        response["data"]["provenance"]["original_parameters"] == created["parameters"]
    )


def test_legacy_lightcurve_gets_registry_handle_without_invented_history(state_manager):
    state_manager.add_lightcurve_data("legacy", _measured_curve(3))
    response = LightcurveService(state_manager).get_lightcurve_data("legacy")
    assert response["success"], response
    data = response["data"]
    assert data["result_id"] == state_manager.get_lightcurve_identity("legacy")
    assert data["operation"] == "unrecorded_lightcurve"
    assert data["inputs"] == []
    assert data["parameters"] == {}
    assert data["warnings"]


@pytest.mark.parametrize("operation", ["create", "arrays", "rebin"])
def test_named_lightcurve_products_are_never_silently_replaced(m82_window, operation):
    service = LightcurveService(m82_window)
    original = _create(service)
    if operation == "create":
        response = service.create_lightcurve_from_event_list("ev1", 1, "base")
    elif operation == "arrays":
        curve = _measured_curve(2)
        response = service.create_lightcurve_from_arrays(
            curve.time.tolist(), curve.counts.tolist(), 1, "base"
        )
    else:
        response = service.rebin_lightcurve("base", 2, "base")
    assert not response["success"], response
    viewed = service.get_lightcurve_data("base")["data"]
    assert viewed["result_id"] == original["result_id"]
    assert viewed["dt"] == 0.5


@pytest.mark.parametrize("operation", ["create", "arrays", "rebin"])
def test_empty_lightcurve_destination_cannot_poison_project(m82_window, operation):
    service = LightcurveService(m82_window)
    original = _create(service)
    if operation == "create":
        response = service.create_lightcurve_from_event_list("ev1", 1, "")
    elif operation == "arrays":
        curve = _measured_curve(8)
        response = service.create_lightcurve_from_arrays(
            curve.time.tolist(), curve.counts.tolist(), 1, ""
        )
    else:
        response = service.rebin_lightcurve("base", 2, "")
    assert not response["success"]
    assert "name" in response["message"].lower()
    assert m82_window.list_lightcurve_names() == ["base"]
    assert m82_window.get_lightcurve_identity("base") == original["result_id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["m82/01 + PCA", ".."])
async def test_stored_curve_with_path_like_name_preserves_identity(m82_window, name):
    service = LightcurveService(m82_window)
    original = _create(service, name)
    other = _create(service, "base")
    url = "/api/lightcurve/stored/curve"
    params = dict(name=name, expected_result_id=original["result_id"])
    for app in worker_application(m82_window):
        async with await _client(app) as client:
            response = await client.get(url, params=dict(params, max_points=8))
            assert response.status_code == 200
            viewed = response.json()["data"]
            assert viewed["name"] == name and viewed["result_id"] == original["result_id"]
            assert viewed["time"] == original["time"][::16]
            assert viewed["counts"] == original["counts"][::16]
            stale = dict(params, expected_result_id=other["result_id"])
            assert not (await client.get(url, params=stale)).json()["success"]
            assert not (await client.delete(url, params=stale)).json()["success"]
            assert m82_window.get_lightcurve_identity(name) == original["result_id"]
            assert (await client.delete(url, params=params)).json()["success"]
            assert m82_window.list_lightcurve_names() == ["base"]
            assert m82_window.get_lightcurve_identity("base") == other["result_id"]


def test_array_input_record_is_frozen_and_identifies_actual_numeric_inputs(
    state_manager,
):
    service = LightcurveService(state_manager)
    curve = _measured_curve(4)
    times, counts = curve.time.tolist(), curve.counts.tolist()
    created = service.create_lightcurve_from_arrays(times, counts, 1, "arrays")
    assert created["success"], created
    data = created["data"]
    assert data["result_id"] == state_manager.get_lightcurve_identity("arrays")
    assert data["backend_session_id"] == state_manager.session_id
    assert data["operation"] == "lightcurve_from_arrays"
    assert data["inputs"][0]["n_bins"] == 4
    assert len(data["inputs"][0]["time_sha256"]) == 64
    assert len(data["inputs"][0]["counts_sha256"]) == 64
    times[0] = 99
    counts[0] = 999
    viewed = service.get_lightcurve_data("arrays")["data"]
    assert viewed["inputs"] == data["inputs"]
    assert viewed["time"] == [0.5, 1.5, 2.5, 3.5]
    assert viewed["counts"] == [30, 26, 29, 44]


@pytest.mark.asyncio
async def test_rebin_route_enforces_the_expected_result_identity(m82_window):
    for app in worker_application(m82_window):
        async with await _client(app) as client:
            parameters = {
                "event_list_name": "ev1",
                "dt": 0.5,
                "output_name": "route_base",
            }
            created = (
                await client.post("/api/lightcurve/from-event-list", json=parameters)
            ).json()
            assert created["success"], created
            deleted = (await client.delete("/api/lightcurve/route_base")).json()
            assert deleted["success"], deleted
            replacement = (
                await client.post("/api/lightcurve/from-event-list", json=parameters)
            ).json()
            assert replacement["success"], replacement
            response = await client.post(
                "/api/lightcurve/rebin",
                json={
                    "name": "route_base",
                    "rebin_factor": 2,
                    "output_name": "route_stale",
                    "expected_result_id": created["data"]["result_id"],
                },
            )
            assert response.status_code == 200
            data = response.json()
            assert not data["success"], data
            assert "no longer available" in data["error"]
            assert not m82_window.has_lightcurve_data("route_stale")
