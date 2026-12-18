"""Detached posterior inputs, publication authority and real worker lifetime."""

import asyncio
import time
from uuid import uuid4

import httpx
import numpy as np
import psutil
import pytest

from main import create_app
from models.posterior import PsdSampleRequest
from services.data_service import DataService
from services.job_manager import JobManager
from services.modeling_service import ModelingService
from services.posterior_service import (
    PosteriorService,
    _validate_sampling_budget,
    compute_psd_posterior,
)
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.backend_auth import TEST_BACKEND_AUTH_HEADERS, TEST_BACKEND_SESSION_SECRET
from tests.conftest import make_event_list


@pytest.fixture
def state():
    current = StateManager()
    current.add_event_data("events", make_event_list(91, 8000, 64))
    response = SpectrumService(current).create_averaged_power_spectrum(
        "events", dt=0.125, segment_size=8, norm="leahy", output_name="spectrum"
    )
    assert response["success"], response
    parent = current.get_spectrum_data("spectrum")
    parent.result_identity["warnings"].append("Inherited source sampling caution")
    fitted = ModelingService(current).fit(
        {
            "name": "spectrum",
            "expected_result_id": parent.result_identity["result_id"],
            "output_name": "fit",
            "model": "constant",
            "parameters": {
                "noise": {"value": 2.0, "lower": 0.01, "upper": 100, "fixed": False}
            },
            "min_freq": 0.25,
            "max_freq": 3.0,
            "background": False,
        }
    )
    assert fitted["success"], fitted
    return current


def body(state, **changes):
    return {
        "fit_name": "fit",
        "expected_fit_id": state.get_analysis_result("fit")["result_id"],
        "output_name": "posterior",
        "priors": {"noise": {"kind": "log_uniform", "lower": 0.1, "upper": 10}},
        "walkers": 8,
        "warmup_steps": 20,
        "sample_steps": 40,
        "seed": 223,
        "predictive_draws": 32,
        "background": False,
        **changes,
    }


def test_capture_retains_exact_inputs_and_detaches_requests_and_arrays(state):
    service = PosteriorService(state)
    original = state.get_analysis_result("fit")
    source = state.get_spectrum_data("spectrum")
    request = body(state)
    captured = service._prepare(request)
    fit = captured["parent_fit"]
    assert fit["result_id"] == original["result_id"]
    assert fit["parent"] == original["parent"]
    assert captured["session_id"] == state.session_id
    np.testing.assert_array_equal(fit["freq"], original["freq"])
    np.testing.assert_array_equal(fit["power"], original["power"])
    indices = fit["input_snapshot"]["frequency_indices"]
    np.testing.assert_array_equal(fit["power"], source.power[indices])
    fit["power"][0] = 1234
    request["priors"]["noise"]["lower"] = 1234
    assert original["power"][0] != 1234
    assert source.power[indices[0]] != 1234
    assert captured["request"]["priors"]["noise"]["lower"] == 0.1


def test_catalog_explains_missing_parent_and_preserves_valid_fit_metadata(state):
    service = PosteriorService(state)
    entry = service.list_fits()["data"][0]
    assert entry["eligible"] and entry["reason"] is None
    assert entry["parameters"][0]["name"] == "noise"
    assert entry["n_bins"] == len(state.get_analysis_result("fit")["freq"])
    assert "Inherited source sampling caution" in entry["warnings"]
    state.remove_spectrum_data("spectrum")
    missing = service.list_fits()["data"][0]
    assert not missing["eligible"]
    assert "no longer available" in missing["reason"]
    assert missing["parameters"] == entry["parameters"]
    assert missing["n_bins"] == entry["n_bins"]


@pytest.mark.parametrize("field", ["total", "retained", "work"])
def test_preallocation_limits_are_checked_by_integer_arithmetic(field):
    request = PsdSampleRequest.model_validate(
        {
            "fit_name": "fit",
            "expected_fit_id": "immutable-fit",
            "output_name": "posterior",
            "priors": {"noise": {"kind": "uniform", "lower": 0.1, "upper": 10}},
            "walkers": 128 if field != "work" else 4,
            "warmup_steps": 20,
            "sample_steps": 2000
            if field == "total"
            else 1563
            if field == "retained"
            else 2500,
            "seed": 1,
        }
    )
    # Only lengths enter admission arithmetic; there is no scientific sampling
    # or large allocation in this independent resource policy test.
    fit = {
        "parameters": [{"name": "noise", "fixed": False, "value": 2.0}],
        "freq": range(100000 if field == "work" else 10),
    }
    with pytest.raises(
        ValueError,
        match={
            "total": "total walker",
            "retained": "retained walker",
            "work": "work limit",
        }[field],
    ):
        _validate_sampling_budget(request, fit)


@pytest.mark.parametrize("change", ["fit", "spectrum", "session"])
def test_publication_rechecks_both_scientific_parents_and_session(state, change):
    service = PosteriorService(state)
    payload = service._prepare(body(state))
    outcome = compute_psd_posterior(payload)
    assert outcome["success"], outcome
    if change == "fit":
        state.remove_analysis_result("fit")
    elif change == "spectrum":
        state.remove_spectrum_data("spectrum")
    else:
        state.session_id = str(uuid4())
    with pytest.raises(ValueError):
        service._publish(payload, outcome)
    assert state.get_analysis_result("posterior") is None


def test_name_race_keeps_the_existing_result_after_actual_sampling(state):
    service = PosteriorService(state)
    payload = service._prepare(body(state))
    outcome = compute_psd_posterior(payload)
    assert outcome["success"], outcome
    existing = {"value": np.array([7.0])}
    state.add_analysis_result("posterior", existing)
    with pytest.raises(ValueError, match="already uses"):
        service._publish(payload, outcome)
    np.testing.assert_array_equal(
        state.get_analysis_result("posterior")["value"], [7.0]
    )


def test_source_data_cannot_change_behind_the_fit_identity(state):
    state.get_spectrum_data("spectrum").power[2] *= 2
    response = PosteriorService(state).sample(body(state))
    assert not response["success"]
    assert "disagree" in response["message"]
    assert state.get_analysis_result("posterior") is None


def test_explicit_prior_support_can_extend_beyond_optimizer_bounds(state):
    request = body(
        state, priors={"noise": {"kind": "uniform", "lower": 0.001, "upper": 1000}}
    )
    captured = PosteriorService(state)._prepare(request)
    assert captured["request"]["priors"]["noise"]["upper"] == 1000
    assert captured["parent_fit"]["parameters"][0]["upper"] == 100


async def wait_job(client, job_id, predicate, timeout=120):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = (await client.get(f"/api/jobs/{job_id}")).json()["data"]
        if predicate(value):
            return value
        await asyncio.sleep(0.05)
    raise AssertionError("The posterior worker did not reach the expected state")


def worker_gone(process):
    try:
        return not process.is_running() or process.status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


@pytest.mark.asyncio
async def test_real_spawned_posterior_matches_direct_and_cancel_releases_every_lease(
    state,
):
    app = create_app(session_secret=TEST_BACKEND_SESSION_SECRET)
    app.state.state_manager = state
    app.state.performance_monitor = None
    manager = JobManager(state, DataService(state), max_workers=1)
    app.state.job_manager = manager
    process = psutil.Process()
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers=TEST_BACKEND_AUTH_HEADERS,
        ) as client:
            direct = (
                await client.post(
                    "/api/modeling/sample", json=body(state, output_name="direct")
                )
            ).json()
            assert direct["success"], direct
            submitted = (
                await client.post(
                    "/api/modeling/sample",
                    json=body(state, output_name="worker", background=True),
                )
            ).json()
            assert submitted["success"], submitted
            completed = await wait_job(
                client,
                submitted["data"]["job_id"],
                lambda job: job["status"] in {"completed", "failed"},
            )
            assert completed["status"] == "completed", completed
            response = (await client.get(f"/api/jobs/{completed['id']}/result")).json()
            assert response["success"], response
            direct_record = state.get_analysis_result("direct")
            worker_record = state.get_analysis_result("worker")
            np.testing.assert_array_equal(
                worker_record["chain"], direct_record["chain"]
            )
            assert worker_record["result_id"] != direct_record["result_id"]
            baseline = {child.pid for child in process.children(recursive=True)}
            submitted = (
                await client.post(
                    "/api/modeling/sample",
                    json=body(
                        state,
                        output_name="cancelled",
                        walkers=32,
                        warmup_steps=500,
                        sample_steps=5000,
                        background=True,
                    ),
                )
            ).json()
            assert submitted["success"], submitted
            job_id = submitted["data"]["job_id"]
            await wait_job(
                client,
                job_id,
                lambda job: job["status"] == "running" and job["progress"] > 0.05,
            )
            children = [
                child
                for child in process.children(recursive=True)
                if child.pid not in baseline
            ]
            assert children, "the actual sampler worker must have started"
            cancellation = (await client.post(f"/api/jobs/{job_id}/cancel")).json()
            assert cancellation["success"], cancellation
            assert (
                await wait_job(client, job_id, lambda job: job["status"] == "cancelled")
            )["status"] == "cancelled"
            assert state.get_analysis_result("cancelled") is None
            np.testing.assert_array_equal(
                state.get_analysis_result("direct")["chain"], direct_record["chain"]
            )
    finally:
        manager.shutdown()
    deadline = time.monotonic() + 30
    while manager.memory_status()["reserved_bytes"] and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert manager.memory_status()["reserved_bytes"] == 0
    assert all(worker_gone(child) for child in children)


@pytest.mark.parametrize("change", ["late_power", "alternate_prior", "recorded_prior"])
def test_posterior_requires_captured_bins_and_prior_at_publication(state, change):
    from copy import deepcopy

    service = PosteriorService(state)
    payload = service._prepare(body(state))
    worker = deepcopy(payload)
    if change == "alternate_prior":
        worker["request"]["priors"]["noise"]["upper"] = 20
    outcome = compute_psd_posterior(worker)
    assert outcome["success"], outcome
    if change == "late_power":
        state.get_spectrum_data("spectrum").power[2] *= 2
    if change == "recorded_prior":
        outcome["record"]["settings"]["effective"]["priors"]["noise"]["upper"] = 15
    with pytest.raises(ValueError):
        service._publish(payload, outcome)
    assert state.get_analysis_result("posterior") is None
