"""Detached posterior inputs, publication authority and real worker lifetime."""

import asyncio
import time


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
from tests.mission_rxte import load_observation
from tests.test_modeling_service import assert_m82_spectrum_reference


@pytest.fixture
def state():
    current = StateManager()
    load_observation(current, "events")
    response = SpectrumService(current).create_averaged_power_spectrum(
        "events", dt=0.125, segment_size=8, norm="leahy", output_name="spectrum"
    )
    assert response["success"], response
    parent = current.get_spectrum_data("spectrum")
    assert_m82_spectrum_reference(parent, dt=0.125)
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
    before = source.power[indices].copy()
    fit["power"][:] = fit["power"][::-1]
    request["priors"]["noise"]["lower"] = 0.2
    assert not np.array_equal(fit["power"], before)
    np.testing.assert_array_equal(original["power"], before)
    np.testing.assert_array_equal(source.power[indices], before)
    assert captured["request"]["priors"]["noise"]["lower"] == 0.1


def test_catalog_explains_missing_parent_and_preserves_valid_fit_metadata(state):
    service = PosteriorService(state)
    entry = service.list_fits()["data"][0]
    assert entry["eligible"] and entry["reason"] is None
    assert entry["parameters"][0]["name"] == "noise"
    assert entry["n_bins"] == len(state.get_analysis_result("fit")["freq"])
    warnings = state.get_spectrum_data("spectrum").result_identity["warnings"]
    assert set(warnings).issubset(entry["warnings"])
    state.remove_spectrum_data("spectrum")
    missing = service.list_fits()["data"][0]
    assert not missing["eligible"]
    assert "no longer available" in missing["reason"]
    assert missing["parameters"] == entry["parameters"]
    assert missing["n_bins"] == entry["n_bins"]


@pytest.mark.parametrize("field", ["total", "retained", "work"])
def test_preallocation_limits_are_checked_by_integer_arithmetic(state, field):
    fit = state.get_analysis_result("fit")
    if field == "work":
        # A wider measured spectrum exercises the work budget without
        # allocating a chain or substituting a made-up frequency vector.
        wide = SpectrumService(state).create_averaged_power_spectrum(
            "events", dt=1 / 512, segment_size=32, norm="leahy", output_name="wide"
        )
        assert wide["success"], wide["message"]
        result = ModelingService(state).fit({
            **fit["settings"]["requested"], "name": "wide", "output_name": "wide_fit",
            "expected_result_id": wide["data"]["result_id"],
            "min_freq": 0.0, "max_freq": 256., "background": False,
        })
        assert result["success"], result["message"]
        fit = state.get_analysis_result("wide_fit")
        assert len(fit["freq"]) == 8191
    request = PsdSampleRequest.model_validate(body(
        state, fit_name=fit["name"], expected_fit_id=fit["result_id"],
        walkers=128, sample_steps={"total": 2000, "retained": 1563, "work": 1500}[field],
    ))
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
        state.session_id = StateManager().session_id
    with pytest.raises(ValueError):
        service._publish(payload, outcome)
    assert state.get_analysis_result("posterior") is None


def test_name_race_keeps_the_existing_result_after_actual_sampling(state):
    service = PosteriorService(state)
    payload = service._prepare(body(state))
    outcome = compute_psd_posterior(payload)
    assert outcome["success"], outcome
    existing = service.sample(body(state, seed=224))
    assert existing["success"], existing["message"]
    saved = state.get_analysis_result("posterior")
    before = saved["chain"].copy()
    with pytest.raises(ValueError, match="already uses"):
        service._publish(payload, outcome)
    assert state.get_analysis_result("posterior") is saved
    assert saved["result_id"] != outcome["record"]["result_id"]
    np.testing.assert_array_equal(before, saved["chain"])


def test_source_data_cannot_change_behind_the_fit_identity(state):
    powers = state.get_spectrum_data("spectrum").power
    powers[[2, 3]] = powers[[3, 2]]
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


async def wait_for_memory_release(manager):
    """Allow the real completion callbacks to drain after nonblocking shutdown."""
    deadline = time.monotonic() + 30
    while manager.memory_status()["reserved_bytes"] and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert manager.memory_status()["reserved_bytes"] == 0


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
    await wait_for_memory_release(manager)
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
        powers = state.get_spectrum_data("spectrum").power
        powers[[2, 3]] = powers[[3, 2]]
    if change == "recorded_prior":
        outcome["record"]["settings"]["effective"]["priors"]["noise"]["upper"] = 15
    with pytest.raises(ValueError):
        service._publish(payload, outcome)
    assert state.get_analysis_result("posterior") is None
