"""Actual simulator publication, immutable recovery capture and worker lifetime."""

import asyncio
from copy import deepcopy
from functools import lru_cache
import time
from uuid import uuid4

import httpx
import numpy as np
import psutil
import pytest
from astropy.table import Table
from astropy.stats import poisson_conf_interval

from main import create_app
from services.data_service import DataService
from services.job_manager import JobManager
from services.io_utility_service import IOUtilityService
from services.project_service import ProjectService
from services.simulator_service import (
    SimulatorService,
    compute_qpo_recovery,
    compute_simulated_observation,
)
from services.state_manager import StateManager
from tests.backend_auth import TEST_BACKEND_AUTH_HEADERS, TEST_BACKEND_SESSION_SECRET
from tests.test_modeling_workflow import _assert_exact
from tests.mission_rxte import observed_window
from tests.rxte_simulator_cases import sparse_measured_rate
from tests.mission_session import grant, grant_session as grant_session


@lru_cache(maxsize=1)
def _measured_conditions():
    """RXTE PCA M82 photons with the exact windows used in the model recipe."""
    events = observed_window(((0, 12), (16, 32)))
    exposure = float(np.diff(events.gti, axis=1).sum())
    return float(len(events.time) / exposure)


def _measured_collision():
    events = observed_window(((0, 8),))
    # A real count product reserved by a previous analysis, independent of
    # the simulator. The collision must preserve every measured value.
    counts = np.histogram(events.time, bins=np.arange(65) / 8)[0]
    return {"time": (np.arange(64) + .5) / 8, "counts": counts}


def generation_body(output_name="reference", **recipe_changes):
    return {
        "output_name": output_name,
        "recipe": {
            "duration": 32.0,
            "dt": 0.0625,
            "mean_rate": _measured_conditions(),
            "red_rms": 0.1,
            "red_timescale": 2.0,
            "qpo_rms": 0.2,
            "qpo_frequency": 2.0,
            "qpo_fwhm": 0.5,
            "segment_size": 8.0,
            "gti": [[0.0, 12.0], [16.0, 32.0]],
            "generate_events": True,
            **recipe_changes,
        },
        "seed": 20261116,
        "background": False,
    }


def recovery_body(state, **changes):
    return {
        "observation_name": "reference",
        "expected_observation_id": state.get_analysis_result("reference")["result_id"],
        "output_name": "recovery",
        "calibration_trials": 32,
        "null_trials": 32,
        "injection_trials": 32,
        "injection_rms": [0.15],
        "alpha": 0.05,
        "min_freq": 0.5,
        "max_freq": 6.0,
        "parameters": {
            "noise": {"value": 2.0, "lower": 0.1, "upper": 100.0, "fixed": False},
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
                "value": 2.0,
                "lower": 0.5,
                "upper": 6.0,
                "fixed": False,
            },
            "lorentzian_fwhm": {
                "value": 0.5,
                "lower": 0.25,
                "upper": 2.0,
                "fixed": False,
            },
        },
        "localization_tolerance_hz": None,
        "seed": 20261116,
        "max_iterations": 200,
        "starts": 3,
        "background": False,
        **changes,
    }


@pytest.fixture(scope="module")
def generated():
    state = StateManager()
    payload = SimulatorService(state)._prepare_generation(generation_body())
    outcome = compute_simulated_observation(payload)
    assert outcome["success"], outcome
    return payload, outcome


def state_from_generated(generated):
    payload, outcome = deepcopy(generated)
    state = StateManager()
    state.session_id = payload["session_id"]
    response = SimulatorService(state)._publish_generation(payload, outcome)
    assert response["success"], response
    return state


@pytest.fixture
def state(generated):
    return state_from_generated(generated)


@pytest.fixture(scope="module")
def computed_recovery(generated):
    state = state_from_generated(generated)
    payload = SimulatorService(state)._prepare_recovery(recovery_body(state))
    outcome = compute_qpo_recovery(payload)
    assert outcome["success"], outcome
    return payload, outcome


def test_atomic_observation_contains_actual_native_products_and_exact_observed_counts(
    state,
):
    record = state.get_analysis_result("reference")
    output = record["native_outputs"]
    lightcurve, lightcurve_id = state.copy_lightcurve_data_with_identity(
        output["lightcurve"]["name"]
    )
    events, dataset_id = state.copy_event_data_with_identity(output["events"]["name"])
    spectrum = state.get_spectrum_data(output["spectrum"]["name"])
    assert lightcurve_id == output["lightcurve"]["result_id"]
    assert dataset_id == output["events"]["result_id"]
    assert spectrum.result_identity["result_id"] == output["spectrum"]["result_id"]
    mask = record["observed_mask"]
    np.testing.assert_array_equal(lightcurve.counts, record["counts"][mask])
    np.testing.assert_array_equal(lightcurve.time, record["time"][mask])
    np.testing.assert_array_equal(events.time, record["events"])
    np.testing.assert_array_equal(spectrum.power, record["psd"]["data"]["power"])
    assert spectrum.m == 3
    assert lightcurve.err_dist == "poisson"
    assert (
        len({record["result_id"], *(value["result_id"] for value in output.values())})
        == 4
    )


def test_generation_session_change_prevents_every_output(generated):
    payload, outcome = deepcopy(generated)
    state = StateManager()
    state.session_id = str(uuid4())
    with pytest.raises(ValueError):
        SimulatorService(state)._publish_generation(payload, outcome)
    assert not state.list_analysis_result_names()
    assert not state.list_lightcurve_names()
    assert not state.list_event_names()
    assert not state.list_spectrum_names()


@pytest.mark.parametrize("suffix", ["", "_lc", "_events", "_psd"])
def test_late_cross_kind_name_collision_publishes_no_partial_bundle(generated, suffix):
    payload, outcome = deepcopy(generated)
    state = StateManager()
    state.session_id = payload["session_id"]
    name = "reference" + suffix
    measured = _measured_collision()
    state.add_analysis_result(name, measured)
    before = state.workspace_status()
    with pytest.raises(ValueError):
        SimulatorService(state)._publish_generation(payload, outcome)
    assert state.workspace_status() == before
    assert state.list_analysis_result_names() == [name]
    assert not state.list_lightcurve_names()
    assert not state.list_event_names()
    assert not state.list_spectrum_names()
    _assert_exact(state.get_analysis_result(name), measured)


@pytest.mark.parametrize("native", ["lightcurve", "events", "spectrum"])
def test_native_array_mutation_cannot_disagree_with_canonical_bundle(generated, native):
    payload, outcome = deepcopy(generated)
    if native == "lightcurve":
        outcome[native].counts[0] += 1
    elif native == "events":
        outcome[native].time[0] += 0.01
    else:
        outcome[native].power[0] *= 1.01
    state = StateManager()
    state.session_id = payload["session_id"]
    with pytest.raises(ValueError):
        SimulatorService(state)._publish_generation(payload, outcome)
    assert not state.list_analysis_result_names()
    assert not state.list_lightcurve_names()
    assert not state.list_event_names()
    assert not state.list_spectrum_names()


@pytest.mark.parametrize(
    "field", [
        "power_err", "unnorm_power", "unnorm_power_err", "dt", "df", "n", "nphots",
        "gti", "segment_size", "mean", "masked_power_err",
    ]
)
def test_native_psd_uncertainties_and_grid_must_match_canonical_bundle(generated, field):
    payload, outcome = deepcopy(generated)
    spectrum = outcome["spectrum"]
    if field == "masked_power_err":
        spectrum.power_err = np.ma.array(spectrum.power_err, mask=False)
        spectrum.power_err.mask[0] = True
    else:
        value = getattr(spectrum, field)
        if isinstance(value, np.ndarray):
            value.flat[0] += 1
        else:
            setattr(spectrum, field, value + 1)
    state = StateManager()
    state.session_id = payload["session_id"]
    with pytest.raises(ValueError):
        SimulatorService(state)._publish_generation(payload, outcome)
    assert not state.list_analysis_result_names()
    assert not state.list_lightcurve_names()
    assert not state.list_event_names()
    assert not state.list_spectrum_names()


def test_native_psd_all_false_error_mask_remains_compatible(generated):
    payload, outcome = deepcopy(generated)
    spectrum = outcome["spectrum"]
    expected = spectrum.power_err.copy()
    spectrum.power_err = np.ma.array(expected, mask=False)
    state = StateManager()
    state.session_id = payload["session_id"]
    published = SimulatorService(state)._publish_generation(payload, outcome)
    assert published["success"], published
    actual = state.get_spectrum_data("reference_psd").power_err
    assert not np.ma.is_masked(actual)
    np.testing.assert_array_equal(actual, expected)


@pytest.mark.parametrize(
    "role,field,value",
    [
        ("events", "dt", .1),
        ("events", "mjdref", 55183.0),
        ("events", "timesys", "TDB"),
        ("events", "timeref", "SOLARSYSTEM"),
        ("lightcurve", "mjdref", 55183.0),
        ("lightcurve", "counts_err", None),
        ("lightcurve", "countrate_err", None),
        ("spectrum", "mjdref", 55183.0),
    ],
)
def test_native_simulation_clock_and_poisson_errors_cannot_change(generated, role, field, value):
    payload, outcome = deepcopy(generated)
    target = outcome[role]
    if value is None:
        setattr(target, field, getattr(target, field) + 1)
    else:
        setattr(target, field, value)
    state = StateManager()
    state.session_id = payload["session_id"]
    with pytest.raises(ValueError):
        SimulatorService(state)._publish_generation(payload, outcome)
    assert not state.workspace_status()["has_data"]


def _native_psd_project_roundtrip(directory):
    source = StateManager()
    generated = SimulatorService(source).generate(generation_body())
    assert generated["success"], generated
    spectrum = source.get_spectrum_data("reference_psd")
    curve = source.get_lightcurve_data("reference_lc")
    lower, upper = poisson_conf_interval(
        curve.counts, interval="frequentist-confidence", sigma=1
    )
    expected_errors = (upper - lower) / 2
    np.testing.assert_allclose(curve.counts_err, expected_errors, rtol=1e-14)
    # Older archives can carry a mask without withheld cells. The measured
    # uncertainties must remain usable through that representation.
    spectrum.power_err = np.ma.array(spectrum.power_err, mask=False)
    destination = directory / "original.srproj"
    response = ProjectService(source).save(
        str(destination), grant(destination, "write"), {},
    )
    assert response["success"], response
    restored = StateManager()
    response = ProjectService(restored).reopen(
        str(destination), grant(destination, "read"),
    )
    assert response["success"], response
    reopened = restored.get_spectrum_data("reference_psd")
    for field in ("freq", "power", "power_err", "unnorm_power", "unnorm_power_err", "gti"):
        np.testing.assert_array_equal(getattr(reopened, field), getattr(spectrum, field))
    for field in ("dt", "df", "n", "m", "nphots", "mean"):
        assert getattr(reopened, field) == getattr(spectrum, field)
    assert reopened.result_identity == spectrum.result_identity
    assert not np.ma.is_masked(reopened.power_err)
    restored_curve = restored.get_lightcurve_data("reference_lc")
    np.testing.assert_allclose(restored_curve.counts_err, expected_errors, rtol=1e-14)
    restored_events = restored.get_event_data("reference_events")
    assert restored_curve.mjdref == restored_events.mjdref == 0
    assert restored_events.dt == 0
    exported = directory / "original-psd.ecsv"
    response = IOUtilityService(restored).export_object(
        "spectrum", "reference_psd", "ecsv", str(exported),
        grant(exported, "write"), expected_result_id=spectrum.result_identity["result_id"],
    )
    assert response["success"], response
    table = Table.read(exported, format="ascii.ecsv")
    for field in ("freq", "power", "power_err"):
        np.testing.assert_array_equal(table[field], getattr(spectrum, field))
    assert table.meta["result_identity"] == spectrum.result_identity
    # A mutated native uncertainty cannot be written into a valid bundle.
    # A previous archive remains unchanged, and the fresh destination is
    # absent rather than publishing an internally inconsistent project.
    original_bytes = destination.read_bytes()
    reopened.power_err[0] += 1
    invalid = directory / "corrupted.srproj"
    response = ProjectService(restored).save(str(invalid), grant(invalid, "write"), {})
    assert not response["success"], response
    assert "normalized errors" in response["message"]
    assert not invalid.exists()
    assert destination.read_bytes() == original_bytes


def test_native_psd_project_roundtrip_and_uncertainty_guard(tmp_path, grant_session):
    grant_session.submit(_native_psd_project_roundtrip, tmp_path).result(timeout=60)


def test_recovery_capture_detaches_parent_and_resolves_declared_default_tolerance(
    state,
):
    request = recovery_body(state)
    payload = SimulatorService(state)._prepare_recovery(request)
    assert payload["localization_tolerance_hz"] == 0.5
    assert payload["request"]["localization_tolerance_hz"] is None
    _assert_exact(payload["parent_observation"], state.get_analysis_result("reference"))
    payload["parent_observation"]["counts"][0] += 1
    assert (
        payload["parent_observation"]["counts"][0]
        != state.get_analysis_result("reference")["counts"][0]
    )
    request["parameters"]["noise"]["upper"] = 999
    assert payload["fit_protocol"]["parameters"]["noise"]["upper"] == 100


@pytest.mark.parametrize(
    "change", ["parent", "recipe", "counts", "rate", "session", "name"]
)
def test_recovery_publication_rechecks_current_parent_content_session_and_name(
    state, computed_recovery, change
):
    payload, outcome = deepcopy(computed_recovery)
    if change == "parent":
        state.remove_analysis_result("reference")
    elif change == "session":
        state.session_id = str(uuid4())
    elif change == "name":
        measured = _measured_collision()
        state.add_analysis_result("recovery", measured)
    else:
        record = state.get_analysis_result("reference")
        if change == "recipe":
            record["recipe"]["requested"]["mean_rate"] *= 1.01
        elif change == "counts":
            record["counts"][0] += 1
        else:
            record["latent_rate"][0] *= 1.01
    with pytest.raises(ValueError):
        SimulatorService(state)._publish_recovery(payload, outcome)
    if change == "name":
        _assert_exact(state.get_analysis_result("recovery"), measured)
    else:
        assert state.get_analysis_result("recovery") is None


def test_optional_events_do_not_change_genuine_registered_lightcurve(state):
    response = SimulatorService(state).generate(
        generation_body("without_events", generate_events=False)
    )
    assert response["success"], response
    left = state.get_analysis_result("reference")
    right = state.get_analysis_result("without_events")
    for field in ("time", "counts", "latent_rate", "observed_mask", "gti"):
        np.testing.assert_array_equal(left[field], right[field])
    for stream in ("red", "qpo", "poisson"):
        assert (
            left["rng"]["initial_states"][stream]
            == right["rng"]["initial_states"][stream]
        )
        assert (
            left["rng"]["final_states"][stream] == right["rng"]["final_states"][stream]
        )
    assert right["events"] is None and right["native_outputs"]["events"] is None


@pytest.mark.parametrize("generate_events", [False, True])
def test_zero_count_observation_and_failed_recovery_remain_honest_products(
    generate_events,
):
    state = StateManager()
    body = generation_body(
        mean_rate=sparse_measured_rate() * 64e-6, red_rms=0, qpo_rms=0,
        generate_events=generate_events, gti=None
    )
    body["seed"] = 1606
    response = SimulatorService(state).generate(body)
    assert response["success"], response
    record = state.get_analysis_result("reference")
    assert not np.any(record["counts"])
    assert record["psd"]["status"] == "unavailable"
    assert record["native_outputs"]["spectrum"] is None
    assert state.has_lightcurve_data("reference_lc")
    assert not state.has_spectrum_data("reference_psd")
    assert state.has_event_data("reference_events") is generate_events
    if generate_events:
        assert record["events"] is not None and len(record["events"]) == 0
        assert state.get_event_data("reference_events").time is None
    response = SimulatorService(state).recover(recovery_body(state, seed=1612))
    assert response["success"], response
    result = state.get_analysis_result("recovery")
    assert len(result["trials"]["index"]) == 96
    assert not np.any(result["trials"]["success"])
    assert result["threshold"]["status"] == "unavailable"
    assert result["metrics"]["heldout_null"]["estimate"] is None


async def _wait_job(client, job_id, predicate, timeout=180):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = (await client.get(f"/api/jobs/{job_id}")).json()["data"]
        if predicate(value):
            return value
        await asyncio.sleep(0.02)
    raise AssertionError("The real simulator worker did not reach its expected state")


def _gone(process):
    try:
        return not process.is_running() or process.status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


@pytest.mark.asyncio
async def test_actual_spawned_generation_recovery_match_direct_and_cancel_releases_resources(
    state, generated, computed_recovery
):
    app = create_app(session_secret=TEST_BACKEND_SESSION_SECRET)
    app.state.state_manager = state
    app.state.performance_monitor = None
    manager = JobManager(state, DataService(state), max_workers=1)
    app.state.job_manager = manager
    root = psutil.Process()
    children = []
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers=TEST_BACKEND_AUTH_HEADERS,
        ) as client:
            generation = generation_body("worker_observation")
            generation["background"] = True
            submitted = (
                await client.post("/api/simulator/generate", json=generation)
            ).json()
            assert submitted["success"], submitted
            job = await _wait_job(
                client,
                submitted["data"]["job_id"],
                lambda value: value["status"] in {"completed", "failed"},
            )
            assert job["status"] == "completed", job
            worker = state.get_analysis_result("worker_observation")
            for field in (
                "time",
                "counts",
                "latent_rate",
                "observed_mask",
                "gti",
                "events",
                "rng",
            ):
                _assert_exact(worker[field], generated[1]["record"][field])
            submitted = (
                await client.post(
                    "/api/simulator/recover",
                    json=recovery_body(
                        state, output_name="worker_recovery", background=True
                    ),
                )
            ).json()
            assert submitted["success"], submitted
            job = await _wait_job(
                client,
                submitted["data"]["job_id"],
                lambda value: value["status"] in {"completed", "failed"},
            )
            assert job["status"] == "completed", job
            saved = deepcopy(state.get_analysis_result("worker_recovery"))
            for field in ("axes", "trials", "rng", "protocol", "threshold", "metrics"):
                _assert_exact(saved[field], computed_recovery[1]["record"][field])
            for kind in ("generation", "recovery"):
                baseline = {child.pid for child in root.children(recursive=True)}
                if kind == "generation":
                    body = generation_body(
                        "cancelled_observation",
                        duration=4096,
                        dt=1 / 64,
                        mean_rate=100,
                        qpo_frequency=8,
                        generate_events=False,
                        gti=None,
                    )
                    body["background"] = True
                    endpoint = "/api/simulator/generate"
                else:
                    body = recovery_body(
                        state,
                        output_name="cancelled_recovery",
                        calibration_trials=512,
                        null_trials=512,
                        injection_trials=512,
                        background=True,
                    )
                    endpoint = "/api/simulator/recover"
                submitted = (await client.post(endpoint, json=body)).json()
                assert submitted["success"], submitted
                job_id = submitted["data"]["job_id"]
                await _wait_job(
                    client,
                    job_id,
                    lambda value: (
                        value["status"] == "running" and value["progress"] >= 0.05
                    ),
                )
                current = [
                    child
                    for child in root.children(recursive=True)
                    if child.pid not in baseline
                ]
                assert current, "a real scientific process must have started"
                children.extend(current)
                cancelled = (await client.post(f"/api/jobs/{job_id}/cancel")).json()
                assert cancelled["success"], cancelled
                await _wait_job(
                    client, job_id, lambda value: value["status"] == "cancelled"
                )
                assert state.get_analysis_result(body["output_name"]) is None
                _assert_exact(state.get_analysis_result("worker_recovery"), saved)
    finally:
        manager.shutdown()
    deadline = time.monotonic() + 30
    while manager.memory_status()["reserved_bytes"] and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert manager.memory_status()["reserved_bytes"] == 0
    assert all(_gone(child) for child in children)
