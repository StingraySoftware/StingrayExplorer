"""Posterior densities and predictions on verified real RXTE Fourier groups."""

from copy import deepcopy

import numpy as np
import pytest
import httpx
from scipy.stats import gamma, invgamma
from stingray import AveragedPowerspectrum

from services.modeling_service import ModelingService
from main import create_app
from services.data_service import DataService
from services.job_manager import JobManager
from services.assessment_service import AssessmentService
from services.io_utility_service import IOUtilityService
from services.posterior_products import (
    validate_psd_posterior,
    validate_psd_posterior_view,
)
from services.posterior_service import PosteriorService, compute_psd_posterior
from services.psd_assessment_math import validate_assessment_inputs
from services.project_service import ProjectService
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import load_observation, reference_events
from tests.mission_session import grant, grant_session as grant_session
from tests.mission_grouped_psd import fit_grouped as _fit_grouped, posterior_request as _request, rebinned
from tests.test_psd_fit_persistence_export import _read_independently, fit_power_for_scipy
from tests.test_posterior_persistence_export import _renderer, reconstruct_export_metadata
from tests.test_posterior_service import wait_for_memory_release, wait_job
from tests.backend_auth import TEST_BACKEND_AUTH_HEADERS, TEST_BACKEND_SESSION_SECRET


@pytest.mark.parametrize("factor,log", [(2, False), (0.2, True)])
def test_grouped_posterior_matches_per_bin_gamma_and_truncated_inverse_gamma(
    factor, log
):
    state, fit, shapes = _fit_grouped(factor, log)
    service = PosteriorService(state)
    (entry,) = service.list_fits()["data"]
    assert entry["eligible"], entry
    assert entry["group_range"] == [int(min(shapes) // 12), int(max(shapes) // 12)]
    response = service.sample(_request(fit))
    assert response["success"], response
    record = state.get_analysis_result("posterior")
    assert record["m"] == 12 and record["grouping"] == fit["grouping"]
    validate_psd_posterior(record)
    values = record["chain"][:, :, 0]
    expected = gamma.logpdf(
        fit["power"], shapes, scale=values[:, :, None] / shapes
    ).sum(axis=-1)
    prior = -np.log(values) - np.log(np.log(100))
    for field, density in (
        ("log_likelihood", expected),
        ("log_prior", prior),
        ("log_posterior", expected + prior),
    ):
        np.testing.assert_allclose(record[field], density, rtol=2e-13, atol=2e-11)
    law = invgamma(a=shapes.sum(), scale=np.dot(shapes, fit["power"]))
    ordered = np.sort(values.ravel())
    cdf = (law.cdf(ordered) - law.cdf(0.1)) / (law.cdf(10) - law.cdf(0.1))
    empirical = np.arange(1, len(ordered) + 1) / len(ordered)
    assert np.max(abs(empirical - cdf)) < 0.1
    rng = np.random.default_rng(record["predictive"]["seed"])
    indices = rng.integers(0, values.size, size=32, dtype=np.int64)
    np.testing.assert_array_equal(record["predictive"]["draw_indices"], indices)
    centers = np.broadcast_to(values.ravel()[indices, None], (32, len(shapes)))
    power = centers * rng.gamma(shapes, 1.0 / shapes, size=centers.shape)
    for field, data in (
        ("mean_model_quantiles", centers),
        ("observed_power_quantiles", power),
    ):
        np.testing.assert_allclose(
            record["predictive"][field],
            np.quantile(data, record["predictive"]["levels"], axis=0),
            rtol=2e-13,
        )
    assert validate_psd_posterior_view(response["data"], canonical=record)
    with pytest.raises(ValueError, match="ungrouped"):
        validate_assessment_inputs(fit, fit, record)


def test_grouped_posterior_refuses_removed_original_and_corrupt_counts():
    state, fit, _ = _fit_grouped(0.2, True)
    service = PosteriorService(state)
    payload = service._prepare(_request(fit, steps=20))
    outcome = compute_psd_posterior(payload)
    assert outcome["success"], outcome
    damaged = deepcopy(outcome["record"])
    damaged["grouping"]["bin_counts"][0] += 1
    with pytest.raises(ValueError):
        validate_psd_posterior(damaged)
    damaged = deepcopy(outcome["record"])
    damaged["input_snapshot"]["fit_identity"]["settings"]["requested"][
        "grouped_parent_id"
    ] = damaged["source_spectrum"]["result_id"]
    with pytest.raises(ValueError, match="grouped effective settings"):
        validate_psd_posterior(damaged)
    assert state.remove_spectrum_data("parent")
    with pytest.raises(ValueError, match="original spectrum"):
        service._publish(payload, outcome)
    assert state.get_analysis_result("posterior") is None
    (entry,) = service.list_fits()["data"]
    assert not entry["eligible"]


def test_grouped_continuum_is_never_an_eligible_calibrated_assessment_parent():
    state = StateManager()
    load_observation(state, "ev1")
    request = rebinned(state, 2, False)
    request["model"] = "power_law_constant"
    request["parameters"].update(
        continuum_amplitude=dict(value=0, lower=0, upper=0, fixed=True),
        continuum_index=dict(value=1, lower=1, upper=1, fixed=True),
    )
    fit_response = ModelingService(state).fit(request)
    assert fit_response["success"], fit_response
    fit = state.get_analysis_result("fit")
    sampled = PosteriorService(state).sample(_request(fit, steps=20))
    assert sampled["success"], sampled
    catalog = AssessmentService(state).list_inputs()["data"]
    for kind in ("fits", "posteriors"):
        (entry,) = catalog[kind]
        assert not entry["eligible"] and "ungrouped" in entry["reason"]


@pytest.mark.parametrize(
    "factor,log,fmt", [(2, False, "json"), (0.2, True, "ecsv"), (0.13, True, "fits")]
)
def test_grouped_posterior_project_and_full_export_preserve_bin_geometry(
    grant_session,
    tmp_path,
    factor,
    log,
    fmt,
):
    grant_session.submit(_project_roundtrip, tmp_path, factor, log, fmt).result(
        timeout=60
    )


def _project_roundtrip(directory, factor, log, fmt):
    state, fit, shapes = _fit_grouped(factor, log)
    sampled = PosteriorService(state).sample(_request(fit, steps=20))
    assert sampled["success"], sampled
    original = state.get_analysis_result("posterior")
    renderer = _renderer(original)
    project = directory / "grouped-posterior.srproj"
    saved = ProjectService(state).save(str(project), grant(project, "write"), renderer)
    assert saved["success"], saved
    restored = StateManager()
    opened = ProjectService(restored).reopen(str(project), grant(project, "read"))
    assert opened["success"], opened
    record = restored.get_analysis_result("posterior")
    assert record["grouping"] == original["grouping"]
    assert record["result_id"] == original["result_id"]
    assert opened["data"]["renderer"] == renderer
    np.testing.assert_array_equal(record["chain"], original["chain"])
    np.testing.assert_array_equal(record["log_likelihood"], original["log_likelihood"])
    path = directory / ("posterior." + fmt)
    result = IOUtilityService(restored).export_object(
        "analysis_result",
        "posterior",
        fmt,
        str(path),
        grant(path, "write"),
        expected_result_id=record["result_id"],
    )
    assert result["success"], result
    table, metadata = _read_independently(path, fmt)
    assert metadata["psd_posterior"]["grouping"] == original["grouping"]
    assert metadata["psd_posterior"]["m"] == original["m"]
    np.testing.assert_array_equal(
        table["param_noise"], original["chain"][:, :, 0].ravel()
    )
    np.testing.assert_array_equal(
        table["log_likelihood"], original["log_likelihood"].ravel()
    )
    expected = gamma.logpdf(
        original["power"],
        shapes,
        scale=np.asarray(table["param_noise"])[:, None] / shapes,
    ).sum(axis=-1)
    np.testing.assert_allclose(
        table["log_likelihood"], expected, rtol=2e-13, atol=2e-11
    )


@pytest.mark.parametrize("factor,log,fmt", [(2, False, "json"), (0.2, True, "ecsv")])
def test_fractional_native_grouped_posterior_preserves_power_and_membership(
    grant_session, tmp_path, factor, log, fmt
):
    grant_session.submit(_fractional_grouped_roundtrip, tmp_path, factor, log, fmt).result(timeout=60)


def _fractional_grouped_roundtrip(directory, factor, log, fmt):
    state = StateManager()
    load_observation(state, "ev1")
    service = SpectrumService(state)
    created = service.create_averaged_power_spectrum(
        "ev1", 0.0625, 8, norm="frac", output_name="parent"
    )
    assert created["success"], created
    parent = state.get_spectrum_data("parent")
    rebinned_result = service.rebin_spectrum("parent", factor, log, "groups")
    assert rebinned_result["success"], rebinned_result
    child = state.get_spectrum_data("groups")

    direct_parent = AveragedPowerspectrum.from_lightcurve(
        reference_events().to_lc(dt=0.0625), segment_size=8, norm="frac", silent=True,
    )
    np.testing.assert_array_equal(parent.power, direct_parent.power)
    direct = direct_parent.rebin_log(factor) if log else direct_parent.rebin(f=factor)
    np.testing.assert_array_equal(child.freq, direct.freq)
    np.testing.assert_array_equal(child.power, direct.power)
    mean = float(np.mean(child.power))
    result = ModelingService(state).fit({
        "name": "groups",
        "expected_result_id": child.result_identity["result_id"],
        "grouped_parent_id": parent.result_identity["result_id"],
        "output_name": "fit",
        "model": "constant",
        "parameters": {"noise": {
            "value": mean, "fixed": False, "lower": mean / 10, "upper": mean * 10,
        }},
        "min_freq": 0.2,
        "max_freq": 7.8,
        "background": False,
    })
    assert result["success"], result
    fit = state.get_analysis_result("fit")
    indices = fit["input_snapshot"]["frequency_indices"]
    np.testing.assert_array_equal(fit["power"], child.power[indices])
    selected = np.asarray(child.power)[indices]
    encoding = fit.get("power_evaluation_encoding")
    if np.array_equal(selected.astype(np.float64).astype(selected.dtype), selected):
        assert encoding is None
    else:
        assert encoding["normalization_proof"] == "grouped_linear_native_exact"
        assert encoding["normalization"] == "frac"
    shapes = np.asarray(fit["grouping"]["bin_counts"]) * fit["m"]
    request = _request(fit, steps=100)
    request["priors"] = {"noise": {"kind": "log_uniform", "lower": mean / 2, "upper": mean * 2}}
    sampled = PosteriorService(state).sample(request)
    assert sampled["success"], sampled
    original = state.get_analysis_result("posterior")
    assert original["settings"]["effective"].get("power_evaluation_encoding") == encoding
    np.testing.assert_array_equal(original["power"], fit["power"])
    expected = gamma.logpdf(
        fit_power_for_scipy(fit), shapes, scale=original["chain"] / shapes,
    ).sum(axis=-1)
    np.testing.assert_allclose(original["log_likelihood"], expected, rtol=2e-13, atol=2e-11)

    renderer = _renderer(original)
    project = directory / "fractional-grouped.srproj"
    saved = ProjectService(state).save(str(project), grant(project, "write"), renderer)
    assert saved["success"], saved
    restored = StateManager()
    opened = ProjectService(restored).reopen(str(project), grant(project, "read"))
    assert opened["success"], opened
    assert opened["data"]["renderer"] == renderer
    record = restored.get_analysis_result("posterior")
    np.testing.assert_array_equal(record["power"], original["power"])
    np.testing.assert_array_equal(record["chain"], original["chain"])
    assert record["grouping"] == original["grouping"]
    path = directory / ("fractional-grouped." + fmt)
    result = IOUtilityService(restored).export_object(
        "analysis_result", "posterior", fmt, str(path), grant(path, "write"),
        expected_result_id=record["result_id"],
    )
    assert result["success"], result
    table, metadata = _read_independently(path, fmt)
    payload = reconstruct_export_metadata(metadata)["psd_posterior"]
    np.testing.assert_array_equal(np.asarray(payload["power"], dtype=original["power"].dtype), original["power"])
    assert payload["grouping"] == original["grouping"]
    assert payload["settings"]["effective"].get("power_evaluation_encoding") == encoding
    np.testing.assert_array_equal(table["log_likelihood"], original["log_likelihood"].ravel())


def test_grouped_posterior_projection_keeps_groups_aligned_with_sampled_frequencies():
    state = StateManager()
    load_observation(state, "ev1")
    service = SpectrumService(state)
    assert service.create_averaged_power_spectrum(
        "ev1", 1 / 1024, 8, norm="leahy", output_name="parent"
    )["success"]
    parent = state.get_spectrum_data("parent")
    result = service.rebin_spectrum("parent", 2, False, "groups")
    assert result["success"], result
    response = ModelingService(state).fit(
        {
            "name": "groups",
            "expected_result_id": result["data"]["result_id"],
            "grouped_parent_id": parent.result_identity["result_id"],
            "output_name": "fit",
            "model": "constant",
            "parameters": {
                "noise": {"value": 2.0, "fixed": False, "lower": 0.01, "upper": 10.0}
            },
            "min_freq": 0.25,
            "max_freq": 160.0,
            "background": False,
        }
    )
    assert response["success"], response
    fit = state.get_analysis_result("fit")
    request = _request(fit, steps=20)
    request.update(walkers=4, warmup_steps=20)
    sampled = PosteriorService(state).sample(request)
    assert sampled["success"], sampled
    record = state.get_analysis_result("posterior")
    view = sampled["data"]
    indices = view["display"]["frequency_indices"]
    assert len(indices) == 512 < len(record["freq"])
    np.testing.assert_array_equal(view["freq"], record["freq"][indices])
    np.testing.assert_array_equal(
        view["grouping"]["bin_counts"],
        np.asarray(record["grouping"]["bin_counts"])[indices],
    )
    assert validate_psd_posterior_view(view, canonical=record)
    damaged = deepcopy(view)
    damaged["grouping"]["bin_counts"][0] += 1
    with pytest.raises(ValueError):
        validate_psd_posterior_view(damaged)


@pytest.mark.asyncio
async def test_grouped_posterior_real_worker_matches_direct_and_releases_memory():
    state, fit, _ = _fit_grouped(0.2, True)
    app = create_app(session_secret=TEST_BACKEND_SESSION_SECRET)
    app.state.state_manager = state
    app.state.performance_monitor = None
    manager = JobManager(state, DataService(state), max_workers=1)
    app.state.job_manager = manager
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers=TEST_BACKEND_AUTH_HEADERS,
        ) as client:
            request = _request(fit, steps=20)
            direct = (await client.post("/api/modeling/sample", json=request)).json()
            assert direct["success"], direct
            worker = (
                await client.post(
                    "/api/modeling/sample",
                    json={
                        **request,
                        "output_name": "worker",
                        "background": True,
                    },
                )
            ).json()
            assert worker["success"], worker
            completed = await wait_job(
                client,
                worker["data"]["job_id"],
                lambda job: job["status"] in {"completed", "failed"},
            )
            assert completed["status"] == "completed", completed
            response = (await client.get(f"/api/jobs/{completed['id']}/result")).json()
            assert response["success"], response
            synchronous = state.get_analysis_result("posterior")
            asynchronous = state.get_analysis_result("worker")
            assert synchronous["grouping"] == asynchronous["grouping"]
            assert synchronous["result_id"] != asynchronous["result_id"]
            for field in ("chain", "log_likelihood", "log_prior", "log_posterior"):
                np.testing.assert_array_equal(synchronous[field], asynchronous[field])
            assert response["data"]["grouping"] == asynchronous["grouping"]
    finally:
        manager.shutdown()
    await wait_for_memory_release(manager)
