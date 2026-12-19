"""Independent authenticated simulator admission and immutable-parent checks.

All observations, native objects and routes are real. Scientific computation,
publication and input validation are not substituted by test doubles.
"""

from copy import deepcopy
from uuid import uuid4

import httpx
import numpy as np
import pytest

from services.simulator_service import SimulatorService
from tests.mission_rxte import observed_window
from tests.test_io_utility_service import TEST_SECRET, make_grant
from tests.test_modeling_workflow import _assert_exact, _new_app
from tests.test_spectrum_identity_routes import client_for


def _recipe(**changes):
    return {
        "duration": 64.0,
        "dt": 0.125,
        "mean_rate": 64.0,
        "red_rms": 0.1,
        "red_timescale": 2.0,
        "qpo_rms": 0.15,
        "qpo_frequency": 1.5,
        "qpo_fwhm": 0.5,
        "segment_size": 8.0,
        "gti": [[0.0, 24.0], [32.0, 64.0]],
        "generate_events": True,
        **changes,
    }


def _generation_request(**changes):
    return {
        "output_name": "observation",
        "recipe": _recipe(),
        "seed": 2026111607,
        "background": False,
        **changes,
    }


def _parameters():
    return {
        "noise": {"value": 2.0, "lower": 0.05, "upper": 100.0, "fixed": False},
        "continuum_amplitude": {
            "value": 0.0,
            "lower": 0.0,
            "upper": 0.0,
            "fixed": True,
        },
        "continuum_index": {
            "value": 1.0,
            "lower": 1.0,
            "upper": 1.0,
            "fixed": True,
        },
        "lorentzian_amplitude": {
            "value": 0.5,
            "lower": 0.0,
            "upper": 100.0,
            "fixed": False,
        },
        "lorentzian_frequency": {
            "value": 1.5,
            "lower": 0.25,
            "upper": 3.5,
            "fixed": False,
        },
        "lorentzian_fwhm": {
            "value": 0.5,
            "lower": 0.125,
            "upper": 2.0,
            "fixed": False,
        },
    }


def _recovery_request(observation=None, **changes):
    return {
        "observation_name": "observation",
        "expected_observation_id": observation["result_id"]
        if observation is not None
        else "unselected-observation",
        "output_name": "recovery",
        "calibration_trials": 32,
        "null_trials": 32,
        "injection_trials": 32,
        "injection_rms": [0.2],
        "alpha": 0.05,
        "min_freq": 0.25,
        "max_freq": 3.5,
        "parameters": _parameters(),
        "localization_tolerance_hz": 0.5,
        "seed": 2026111617,
        "max_iterations": 500,
        "starts": 3,
        "background": False,
        **changes,
    }


@pytest.mark.asyncio
async def test_every_simulator_endpoint_requires_session_authentication():
    app = _new_app()
    before = app.state.state_manager.workspace_status()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        for path in (
            "/api/simulator/configuration",
            "/api/simulator/observations",
            "/api/simulator/observations/example?expected_result_id=example-id",
            "/api/simulator/recoveries",
            "/api/simulator/recoveries/example?expected_result_id=example-id",
        ):
            assert (await client.get(path)).status_code == 401
        for path in ("/api/simulator/generate", "/api/simulator/recover"):
            assert (await client.post(path, json={})).status_code == 401
    assert app.state.state_manager.workspace_status() == before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"seed": True},
        {"seed": -1},
        {"seed": 2**32},
        {"seed": 3.0},
        {"seed": "3"},
        {"background": "false"},
        {"output_name": ""},
        {"output_name": "../observation"},
        {"output_name": "x" * 61},
        {"output_name": "x" * 58, "recipe": _recipe(generate_events=True)},
        {"recipe": _recipe(duration=True)},
        {"recipe": _recipe(duration=0)},
        {"recipe": _recipe(dt="0.125")},
        {"recipe": _recipe(mean_rate=-1.0)},
        {"recipe": _recipe(red_rms=-0.01)},
        {"recipe": _recipe(red_rms=1.01)},
        {"recipe": _recipe(qpo_rms=1.01)},
        {"recipe": _recipe(red_timescale=0)},
        {"recipe": _recipe(qpo_frequency=0)},
        {"recipe": _recipe(qpo_fwhm=0)},
        {"recipe": _recipe(segment_size=0)},
        {"recipe": _recipe(generate_events=1)},
        {"recipe": _recipe(gti=[])},
        {"recipe": _recipe(gti=[[0.0, 1.0, 2.0]])},
        {"recipe": _recipe(gti=[[0.0, 1.0]] * 1025)},
        {"recipe": _recipe(unexpected=2)},
        {"unexpected": "not accepted"},
    ],
)
async def test_malformed_generation_requests_are_rejected_before_admission(changes):
    app = _new_app()
    before = app.state.state_manager.workspace_status()
    async with client_for(app) as client:
        response = await client.post(
            "/api/simulator/generate", json=_generation_request(**changes)
        )
        assert response.status_code == 422, response.text
    assert app.state.state_manager.workspace_status() == before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"observation_name": ""},
        {"expected_observation_id": ""},
        {"output_name": "../recovery"},
        {"calibration_trials": 31},
        {"calibration_trials": 2049},
        {"calibration_trials": True},
        {"null_trials": 32.0},
        {"injection_trials": "32"},
        {"injection_rms": []},
        {"injection_rms": [0.1] * 9},
        {"injection_rms": [0.0]},
        {"injection_rms": [1.01]},
        {"injection_rms": [True]},
        {"injection_rms": ["0.2"]},
        {"alpha": 0.0},
        {"alpha": 1.0},
        {"alpha": 0.009},
        {"alpha": 0.501},
        {"alpha": "0.05"},
        {"alpha": True},
        {"min_freq": -1.0},
        {"max_freq": 0.0},
        {"min_freq": 3.5, "max_freq": 3.5},
        {"parameters": {}},
        {"parameters": {**_parameters(), "unrequested": _parameters()["noise"]}},
        {"localization_tolerance_hz": 0.0},
        {"localization_tolerance_hz": "0.5"},
        {"seed": True},
        {"seed": -1},
        {"seed": 2**32},
        {"max_iterations": 19},
        {"max_iterations": 3001},
        {"max_iterations": True},
        {"starts": 0},
        {"starts": 6},
        {"starts": 3.0},
        {"background": "false"},
        {"unexpected": "not accepted"},
    ],
)
async def test_malformed_recovery_requests_are_rejected_before_parent_capture(changes):
    app = _new_app()
    before = app.state.state_manager.workspace_status()
    async with client_for(app) as client:
        response = await client.post(
            "/api/simulator/recover", json=_recovery_request(**changes)
        )
        assert response.status_code == 422, response.text
    assert app.state.state_manager.workspace_status() == before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"duration": 64.01},
        {"segment_size": 0.3},
        {"qpo_frequency": 4.0},
        {"gti": [[0.0, 8.0], [4.0, 12.0]]},
        {"gti": [[8.0, 16.0], [0.0, 8.0]]},
        {"gti": [[0.01, 8.0]]},
        {"gti": [[0.0, 65.0]]},
        {"duration": 65536.0, "mean_rate": 1.0},
        {"mean_rate": 40000.0, "generate_events": False},
        {"mean_rate": 2000.0, "generate_events": True},
    ],
)
async def test_invalid_geometry_and_generation_budgets_refuse_before_computation(
    changes,
):
    app = _new_app()
    state = app.state.state_manager
    before = state.workspace_status()
    request = _generation_request(recipe=_recipe(**changes))
    with pytest.raises(ValueError):
        SimulatorService(state)._prepare_generation(request)
    async with client_for(app) as client:
        response = await client.post("/api/simulator/generate", json=request)
        assert response.status_code == 200
        assert not response.json()["success"], response.json()
    assert state.workspace_status() == before
    assert not state.list_analysis_result_names()
    assert not state.list_event_names()
    assert not state.list_lightcurve_names()
    assert not state.list_spectrum_names()


@pytest.fixture
def generated_app():
    app = _new_app()
    generated = SimulatorService(app.state.state_manager).generate(
        _generation_request()
    )
    assert generated["success"], generated
    return app


def test_optional_event_admission_counts_observed_exposure_without_clipping_gaps():
    app = _new_app()
    state = app.state.state_manager
    request = _generation_request(
        output_name="gapped_event_limit",
        recipe=_recipe(
            mean_rate=2000.0,
            red_rms=0.0,
            qpo_rms=0.0,
            gti=[[0.0, 8.0]],
        ),
    )
    response = SimulatorService(state).generate(request)
    assert response["success"], response
    record = state.get_analysis_result("gapped_event_limit")
    assert record["diagnostics"]["expected_full_photons"] == 128000.0
    assert record["diagnostics"]["expected_observed_photons"] == 16000.0
    mask = np.asarray(record["observed_mask"], dtype=bool)
    counts = np.asarray(record["counts"])
    assert counts.sum() > 80000
    assert counts[~mask].sum() > 0
    assert len(record["events"]) == int(counts[mask].sum())
    assert np.all(record["events"] >= 0) and np.all(record["events"] < 8.0)
    native = state.get_event_data("gapped_event_limit_events")
    np.testing.assert_array_equal(native.time, record["events"])


@pytest.mark.asyncio
async def test_configuration_catalogs_and_identity_lookups_are_read_only(generated_app):
    app = generated_app
    state = app.state.state_manager
    record = deepcopy(state.get_analysis_result("observation"))
    before = state.workspace_status()
    async with client_for(app) as client:
        for path in (
            "/api/simulator/configuration",
            "/api/simulator/observations",
            "/api/simulator/recoveries",
        ):
            response = await client.get(path)
            assert response.status_code == 200 and response.json()["success"], (
                response.text
            )
        current = await client.get(
            "/api/simulator/observations/observation",
            params={"expected_result_id": record["result_id"]},
        )
        assert current.status_code == 200 and current.json()["success"], current.text
        assert current.json()["data"]["result_id"] == record["result_id"]
        missing_id = await client.get("/api/simulator/observations/observation")
        assert missing_id.status_code == 422
        stale_id = await client.get(
            "/api/simulator/observations/observation",
            params={"expected_result_id": str(uuid4())},
        )
        assert stale_id.status_code == 200 and not stale_id.json()["success"]
        missing_recovery_id = await client.get("/api/simulator/recoveries/missing")
        assert missing_recovery_id.status_code == 422
        missing_recovery = await client.get(
            "/api/simulator/recoveries/missing",
            params={"expected_result_id": str(uuid4())},
        )
        assert missing_recovery.status_code == 200
        assert not missing_recovery.json()["success"]
    assert state.workspace_status() == before
    _assert_exact(state.get_analysis_result("observation"), record)


@pytest.mark.asyncio
async def test_recovery_cannot_use_an_existing_native_product_name(generated_app):
    app = generated_app
    state = app.state.state_manager
    original = deepcopy(state.get_analysis_result("observation"))
    before = state.workspace_status()
    request = _recovery_request(original, output_name="observation_lc")
    with pytest.raises(ValueError, match="already uses"):
        SimulatorService(state)._prepare_recovery(request)
    async with client_for(app) as client:
        response = await client.post("/api/simulator/recover", json=request)
        assert response.status_code == 200 and not response.json()["success"]
    assert state.workspace_status() == before
    _assert_exact(state.get_analysis_result("observation"), original)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "store,name",
    [
        ("analysis", "observation"),
        ("events", "observation_lc"),
        ("lightcurve", "observation_psd"),
        ("analysis", "observation_events"),
    ],
)
async def test_generation_child_name_collisions_refuse_atomic_bundle_admission(
    store, name
):
    from services.timing_service import TimingService

    app = _new_app()
    state = app.state.state_manager
    observation = observed_window(((0, 24), (32, 64)))
    request = _generation_request(
        recipe=_recipe(
            mean_rate=len(observation.time) / 56,
            gti=observation.gti.astype(float).tolist(),
        )
    )
    if store == "analysis":
        state.add_event_data("m82", observed_window())
        measured = TimingService(state).create_bispectrum(
            "m82", dt=0.125, maxlag=4, output_name=name
        )
        assert measured["success"], measured["message"]
    elif store == "events":
        state.add_event_data(name, observation)
    else:
        state.add_lightcurve_data(name, observation.to_lc(dt=0.125))
    before = state.workspace_status()
    with pytest.raises(ValueError, match="already uses"):
        SimulatorService(state)._prepare_generation(request)
    async with client_for(app) as client:
        response = await client.post("/api/simulator/generate", json=request)
        assert response.status_code == 200 and not response.json()["success"], (
            response.text
        )
    assert state.workspace_status() == before
    assert not state.has_analysis_result("observation") or name == "observation"
    for candidate in ("observation_lc", "observation_psd", "observation_events"):
        if candidate == name:
            continue
        assert not state.has_event_data(candidate)
        assert not state.has_lightcurve_data(candidate)
        assert not state.has_spectrum_data(candidate)
        assert not state.has_analysis_result(candidate)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"calibration_trials": 2048, "null_trials": 2048, "injection_trials": 2048},
        {"calibration_trials": 2048, "null_trials": 1024, "injection_trials": 1024},
        {
            "calibration_trials": 1024,
            "null_trials": 512,
            "injection_trials": 512,
            "max_iterations": 3000,
            "starts": 5,
        },
        {"alpha": 0.01},
        {"starts": 1},
        {"min_freq": 100.0, "max_freq": 101.0},
    ],
)
async def test_recovery_resources_search_and_unattainable_alpha_refuse_before_copy(
    generated_app, changes
):
    app = generated_app
    state = app.state.state_manager
    original = deepcopy(state.get_analysis_result("observation"))
    before = state.workspace_status()
    request = _recovery_request(original, **changes)
    with pytest.raises(ValueError):
        SimulatorService(state)._prepare_recovery(request)
    async with client_for(app) as client:
        response = await client.post("/api/simulator/recover", json=request)
        assert response.status_code == 200 and not response.json()["success"], (
            response.text
        )
    assert state.workspace_status() == before
    assert not state.has_analysis_result("recovery")
    _assert_exact(state.get_analysis_result("observation"), original)


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["counts", "latent_rate", "recipe", "events"])
async def test_recovery_refuses_canonical_parent_changed_behind_unchanged_id(
    generated_app, field
):
    app = generated_app
    state = app.state.state_manager
    record = state.get_analysis_result("observation")
    original_id = record["result_id"]
    request = _recovery_request(record)
    if field == "recipe":
        record["recipe"]["requested"]["mean_rate"] *= 1.01
    elif field == "counts":
        record[field][0] += 1
    elif field == "events":
        # Keep the count histogram identical: the native-object identity
        # binding must protect event positions as well as binned counts.
        edges = (
            np.arange(len(record["counts"]) + 1) * record["recipe"]["effective"]["dt"]
        )
        before_histogram = np.histogram(record[field], bins=edges)[0]
        record[field][0] += 0.0001
        after_histogram = np.histogram(record[field], bins=edges)[0]
        np.testing.assert_array_equal(after_histogram, before_histogram)
    else:
        record[field][0] *= 1.001
    assert record["result_id"] == original_id
    before = state.workspace_status()
    with pytest.raises(ValueError):
        SimulatorService(state)._prepare_recovery(request)
    async with client_for(app) as client:
        response = await client.post("/api/simulator/recover", json=request)
        assert response.status_code == 200 and not response.json()["success"], (
            response.text
        )
    assert state.workspace_status() == before
    assert not state.has_analysis_result("recovery")


@pytest.mark.asyncio
async def test_recovery_identity_and_warning_authority_match_the_selected_parent(
    generated_app,
):
    app = generated_app
    state = app.state.state_manager
    record = state.get_analysis_result("observation")
    assert record["warnings"], (
        "the generated model must retain its scientific qualifications"
    )
    before = state.workspace_status()
    async with client_for(app) as client:
        valid_id = await client.post(
            "/api/simulator/recover", json=_recovery_request(record, alpha=0.01)
        )
        assert valid_id.status_code == 200 and not valid_id.json()["success"]
        assert set(record["warnings"]) <= set(valid_id.json()["warnings"])
        stale_id = await client.post(
            "/api/simulator/recover",
            json=_recovery_request(record, expected_observation_id=str(uuid4())),
        )
        assert stale_id.status_code == 200 and not stale_id.json()["success"]
        assert stale_id.json().get("warnings") == []
        missing_name = await client.post(
            "/api/simulator/recover",
            json=_recovery_request(record, observation_name="missing"),
        )
        assert missing_name.status_code == 200 and not missing_name.json()["success"]
        assert missing_name.json().get("warnings") == []
    assert state.workspace_status() == before
    assert not state.has_analysis_result("recovery")


@pytest.fixture
def recovered_app(generated_app):
    state = generated_app.state.state_manager
    observation = state.get_analysis_result("observation")
    completed = SimulatorService(state).recover(_recovery_request(observation))
    assert completed["success"], completed
    assert state.get_analysis_result("recovery") is not None
    return generated_app


async def _export_entry(client, name):
    response = await client.get("/api/utilities/io/exportable-objects")
    assert response.status_code == 200 and response.json()["success"], response.text
    return next(
        item for item in response.json()["data"]["objects"] if item["name"] == name
    )


async def _export_request(client, entry, destination):
    return await client.post(
        "/api/utilities/io/export",
        json={
            "object_type": entry["object_type"],
            "object_name": entry["name"],
            "expected_result_id": entry["result_id"],
            "format": "json",
            "destination_path": str(destination),
            "destination_grant": make_grant(destination, "write"),
        },
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["counts", "latent_rate"])
async def test_published_recovery_get_copy_and_export_refuse_changed_matching_parent(
    recovered_app, tmp_path, monkeypatch, field
):
    monkeypatch.setenv("STINGRAY_FILE_GRANT_SECRET", TEST_SECRET)
    app = recovered_app
    state = app.state.state_manager
    recovery = deepcopy(state.get_analysis_result("recovery"))
    parent = state.get_analysis_result("observation")
    original_parent_id = parent["result_id"]
    async with client_for(app) as client:
        entry = await _export_entry(client, "recovery")
        assert entry["exportable"]
        if field == "counts":
            parent[field][0] += 1
        else:
            parent[field][0] *= 1.001
        assert parent["result_id"] == original_parent_id
        before = state.workspace_status()
        with pytest.raises(ValueError):
            state.copy_analysis_result(
                "recovery", expected_result_id=recovery["result_id"]
            )
        with pytest.raises(ValueError):
            state.copy_qpo_recovery("recovery", recovery["result_id"])
        response = await client.get(
            "/api/simulator/recoveries/recovery",
            params={"expected_result_id": recovery["result_id"]},
        )
        assert response.status_code == 200 and not response.json()["success"], (
            response.text
        )
        destination = tmp_path / "refused-recovery.json"
        exported = await _export_request(client, entry, destination)
        assert exported.status_code == 200 and not exported.json()["success"], (
            exported.text
        )
        assert not destination.exists()
        assert list(tmp_path.iterdir()) == []
    assert state.workspace_status() == before
    _assert_exact(state.get_analysis_result("recovery"), recovery)


@pytest.mark.asyncio
@pytest.mark.parametrize("parent_state", ["missing", "different_identity"])
async def test_historical_recovery_remains_readable_without_its_matching_parent(
    recovered_app, tmp_path, monkeypatch, parent_state
):
    monkeypatch.setenv("STINGRAY_FILE_GRANT_SECRET", TEST_SECRET)
    app = recovered_app
    state = app.state.state_manager
    recovery = deepcopy(state.get_analysis_result("recovery"))
    old_parent = deepcopy(state.get_analysis_result("observation"))
    assert state.remove_analysis_result("observation")
    if parent_state == "different_identity":
        for role, method in (
            ("lightcurve", state.remove_lightcurve_data),
            ("events", state.remove_event_data),
            ("spectrum", state.remove_spectrum_data),
        ):
            descriptor = old_parent["native_outputs"][role]
            if descriptor is not None:
                assert method(descriptor["name"])
        regenerated = SimulatorService(state).generate(
            _generation_request(seed=2026111608)
        )
        assert regenerated["success"], regenerated
        assert regenerated["data"]["result_id"] != old_parent["result_id"]
    before = state.workspace_status()
    _assert_exact(
        state.copy_analysis_result(
            "recovery", expected_result_id=recovery["result_id"]
        ),
        recovery,
    )
    async with client_for(app) as client:
        response = await client.get(
            "/api/simulator/recoveries/recovery",
            params={"expected_result_id": recovery["result_id"]},
        )
        assert response.status_code == 200 and response.json()["success"], response.text
        assert (
            response.json()["data"]["parent_observation"]["result_id"]
            == old_parent["result_id"]
        )
        entry = await _export_entry(client, "recovery")
        assert entry["exportable"] and entry["result_id"] == recovery["result_id"]
        destination = tmp_path / "historical-recovery.json"
        exported = await _export_request(client, entry, destination)
        assert exported.status_code == 200 and exported.json()["success"], exported.text
        assert exported.json()["data"]["verified"]
        assert destination.is_file()
    assert state.workspace_status() == before
    _assert_exact(state.get_analysis_result("recovery"), recovery)
