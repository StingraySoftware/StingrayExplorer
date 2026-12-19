"""Independent authenticated PSD-assessment, project and export acceptance.

The input observation, fit optimizer, ensemble sampler, predictive simulation,
file grants and archive/export publication remain real. Scientific assertions
use SciPy distributions and explicit physical model equations, not the
assessment implementation's likelihood or tail-summary helpers.
"""

from copy import deepcopy
import hashlib
import json
from uuid import uuid4
import zipfile

from astropy import units as u
import httpx
import numpy as np
import pytest
from scipy.stats import beta, gamma, invgamma

from services.project_archive import verify
from tests.mission_rxte import reference_events
from tests.mission_session import (
    grant as make_grant,
    grant_session as grant_session,
    run_async,
)
from tests.test_modeling_workflow import (
    _assert_exact,
    _new_app,
    _parent_spectrum,
    _read_export,
    _refused,
    _request as _fit_request,
    _success,
)
from tests.test_posterior_workflow import _json_plain
from tests.test_spectrum_identity_routes import client_for


def _assessment_request(null_fit, alternative_fit, posterior, **changes):
    request = {
        "null_fit_name": null_fit["name"],
        "expected_null_fit_id": null_fit["result_id"],
        "alternative_fit_name": alternative_fit["name"],
        "expected_alternative_fit_id": alternative_fit["result_id"],
        "posterior_name": posterior["name"],
        "expected_posterior_id": posterior["result_id"],
        "output_name": "continuum_assessment",
        "simulations": 32,
        "seed": 2026111506,
        "max_iterations": 500,
        "starts": 3,
        "background": False,
    }
    return {**request, **changes}


def _renderer_snapshot(product, request):
    return {
        "PSD Assessment": {
            "result": deepcopy(product),
            "resultInputs": deepcopy(request),
            "resultIdentity": {
                "resultId": product["result_id"],
                "backendGeneration": 1,
                "backendSessionId": product["backend_session_id"],
                "completedAt": product["created_at"],
            },
            "warnings": list(product["warnings"]),
            "stale": False,
        }
    }


def _alternative_request(null_request, null_fit, **changes):
    """Derive the candidate search from actual retained Fourier-bin centers.

    Supported Stingray releases can use slightly different effective time
    binning, so a requested endpoint need not be an actual selected frequency.
    The test must declare a valid search on those stored bins rather than
    weakening the assessment protocol's endpoint/resolution requirements.
    """
    request = {
        **deepcopy(null_request),
        "output_name": "candidate_fit",
        "model": "power_law_lorentzian_constant",
        **changes,
    }
    frequency = np.asarray(null_fit["freq"])
    selected = frequency[
        (frequency >= request["min_freq"]) & (frequency <= request["max_freq"])
    ]
    assert len(selected) >= 3
    lower_frequency, upper_frequency = float(selected[0]), float(selected[-1])
    resolution = float(np.median(np.diff(selected)))
    request["parameters"].update(
        lorentzian_amplitude={
            "value": 0.2,
            "lower": 0.0,
            "upper": 5.0,
            "fixed": False,
        },
        lorentzian_frequency={
            "value": float(np.clip(3.0, lower_frequency, upper_frequency)),
            "lower": lower_frequency,
            "upper": upper_frequency,
            "fixed": False,
        },
        lorentzian_fwhm={
            "value": max(0.5, resolution),
            "lower": resolution,
            "upper": max(2.0, 2 * resolution),
            "fixed": False,
        },
    )
    return request


@pytest.mark.parametrize(
    (
        "duration_bin",
        "segment_bins",
        "expected_bins",
        "expected_first",
        "expected_last",
    ),
    [
        (0.06, 133, 52, 0.5012531328320803, 6.892230576441104),
        (0.0625, 128, 53, 0.5, 7.0),
    ],
)
def test_candidate_search_uses_actual_version_specific_frequency_grid(
    duration_bin, segment_bins, expected_bins, expected_first, expected_last
):
    from stingray import Lightcurve
    from services.modeling_service import ModelingService
    from services.spectrum_service import SpectrumService
    from services.state_manager import StateManager

    # Exercise both historical segment grids using explicit bin edges on
    # actual RXTE photons. No change to the original instrument TIMEDEL.
    raw = reference_events()
    edges = raw.gti[0, 0] + np.arange(12 * segment_bins + 1) * np.longdouble(
        duration_bin
    )
    assert edges[-1] <= raw.gti[0, 1]
    counts = np.diff(np.searchsorted(raw.time, edges))
    curve = Lightcurve(
        edges[:-1] + duration_bin / 2,
        counts,
        dt=duration_bin,
        gti=[[edges[0], edges[-1]]],
        mjdref=raw.mjdref,
    )
    state = StateManager()
    state.add_lightcurve_data("m82", curve)
    parent = SpectrumService(state).create_averaged_power_spectrum(
        lightcurve_name="m82",
        segment_size=duration_bin * segment_bins,
        norm="leahy",
        output_name="parent",
    )
    assert parent["success"], parent
    null_request = _fit_request(
        parent["data"],
        output_name="continuum_fit",
        model="power_law_constant",
    )
    fitted = ModelingService(state).fit(null_request)
    assert fitted["success"], fitted
    frequency = np.asarray(fitted["data"]["freq"])
    expected = np.fft.rfftfreq(segment_bins, d=duration_bin)
    selected = (expected >= 0.5) & (expected <= 7.0)
    np.testing.assert_allclose(frequency, expected[selected], rtol=1e-14)
    fft = np.fft.rfft(counts.reshape(12, segment_bins))
    power = 2 * np.sum(abs(fft) ** 2, axis=0) / counts.sum()
    np.testing.assert_allclose(
        fitted["data"]["power"], power[selected], atol=1e-12, rtol=0
    )
    assert len(frequency) == expected_bins
    assert frequency[0] == pytest.approx(expected_first, rel=1e-14)
    assert frequency[-1] == pytest.approx(expected_last, rel=1e-14)
    original_request = deepcopy(null_request)
    original_frequency = frequency.copy()
    alternative = _alternative_request(null_request, fitted["data"])
    centroid = alternative["parameters"]["lorentzian_frequency"]
    width = alternative["parameters"]["lorentzian_fwhm"]
    assert centroid["lower"] == frequency[0]
    assert centroid["upper"] == frequency[-1]
    assert centroid["lower"] <= centroid["value"] <= centroid["upper"]
    assert width["lower"] == float(np.median(np.diff(frequency)))
    assert width["lower"] == pytest.approx(1 / (segment_bins * duration_bin), rel=1e-14)
    assert width["lower"] <= width["value"] <= width["upper"]
    assert alternative["min_freq"] == null_request["min_freq"]
    assert alternative["max_freq"] == null_request["max_freq"]
    for name, parameter in null_request["parameters"].items():
        assert alternative["parameters"][name] == parameter
    assert null_request == original_request
    np.testing.assert_array_equal(frequency, original_frequency)


async def _create_real_inputs(app, client, directory):
    parent = await _parent_spectrum(app, client, directory)
    null_request = _fit_request(
        parent, output_name="continuum_fit", model="power_law_constant"
    )
    null_request["parameters"]["continuum_amplitude"] = {
        "value": 0.0,
        "lower": 0.0,
        "upper": 0.0,
        "fixed": True,
    }
    null_request["parameters"]["continuum_index"] = {
        "value": 1.0,
        "lower": 1.0,
        "upper": 1.0,
        "fixed": True,
    }
    null_request.update(max_iterations=500, starts=3)
    null_fit = (await _success(client, "/api/modeling/fit", null_request))["data"]
    alternative_request = _alternative_request(null_request, null_fit)
    alternative_fit = (
        await _success(client, "/api/modeling/fit", alternative_request)
    )["data"]
    posterior_request = {
        "fit_name": null_fit["name"],
        "expected_fit_id": null_fit["result_id"],
        "output_name": "continuum_posterior",
        "priors": {"noise": {"kind": "log_uniform", "lower": 0.5, "upper": 5.0}},
        "walkers": 8,
        "warmup_steps": 500,
        "sample_steps": 5000,
        "seed": 2026111506,
        "predictive_draws": 32,
        "background": False,
    }
    posterior = (await _success(client, "/api/modeling/sample", posterior_request))[
        "data"
    ]
    assert posterior["diagnostics"]["status"] == "adequate"
    assert posterior["diagnostics"]["reliable"]
    assert posterior["display"]["full_chain_diagnostics_verified"]
    # The fixed zero continuum makes this real one-parameter posterior an
    # independently tractable truncated inverse-Gamma positive control.
    full_posterior = app.state.state_manager.get_analysis_result(posterior["name"])
    marginal = invgamma(
        a=len(null_fit["power"]) * null_fit["m"],
        scale=null_fit["m"] * np.sum(null_fit["power"]),
    )
    low, high = marginal.cdf([0.5, 5.0])
    quantiles = marginal.ppf(low + np.array([0.1, 0.5, 0.9]) * (high - low))
    samples = np.asarray(full_posterior["chain"])[:, :, 0]
    for probability, quantile in zip([0.1, 0.5, 0.9], quantiles):
        indicators = (samples <= quantile).mean(axis=1)
        batches = indicators.reshape(-1, 50).mean(axis=1)
        error = batches.std(ddof=1) / np.sqrt(len(batches))
        assert abs(indicators.mean() - probability) < 6 * error + 0.02
    return {
        "parent": parent,
        "null_fit": null_fit,
        "alternative_fit": alternative_fit,
        "posterior": posterior,
        "posterior_request": posterior_request,
        "null_request": null_request,
        "alternative_request": alternative_request,
    }


async def _build_workspace(directory):
    app = _new_app()
    async with client_for(app) as client:
        inputs = await _create_real_inputs(app, client, directory)
        state = app.state.state_manager
        originals = {
            name: deepcopy(state.get_analysis_result(inputs[name]["name"]))
            for name in ("null_fit", "alternative_fit", "posterior")
        }
        # Preserve the genuinely generated prerequisites independently of
        # assessment publication. These data-only files also let the
        # standalone native export reader verify selected parent draws.
        for name, value in {
            "continuum-fit": originals["null_fit"],
            "candidate-fit": originals["alternative_fit"],
            "continuum-posterior": originals["posterior"],
        }.items():
            (directory / f"{name}.json").write_text(
                json.dumps(_json_plain(value), allow_nan=False), encoding="utf-8"
            )
        posterior_export = directory / "continuum-posterior-samples.json"
        await _success(
            client,
            "/api/utilities/io/export",
            {
                "object_type": "analysis_result",
                "object_name": inputs["posterior"]["name"],
                "expected_result_id": inputs["posterior"]["result_id"],
                "format": "json",
                "destination_path": str(posterior_export),
                "destination_grant": make_grant(posterior_export, "write"),
            },
        )
        inputs_project = directory / "assessment-inputs.srproj"
        await _success(
            client,
            "/api/projects/save",
            {
                "destination_path": str(inputs_project),
                "destination_grant": make_grant(inputs_project, "write"),
                "renderer": {},
            },
        )
        request = _assessment_request(
            inputs["null_fit"], inputs["alternative_fit"], inputs["posterior"]
        )
        projection = (await _success(client, "/api/modeling/assess", request))["data"]
        full = deepcopy(state.get_analysis_result(request["output_name"]))
        assert full is not None
        for name, original in originals.items():
            _assert_exact(original, state.get_analysis_result(inputs[name]["name"]))
        baseline_export = directory / "assessment-baseline.json"
        await _success(
            client,
            "/api/utilities/io/export",
            {
                "object_type": "analysis_result",
                "object_name": projection["name"],
                "expected_result_id": projection["result_id"],
                "format": "json",
                "destination_path": str(baseline_export),
                "destination_grant": make_grant(baseline_export, "write"),
            },
        )
        renderer = _renderer_snapshot(projection, request)
        workspace = {
            "version": 1,
            "path": "/modeling/comparison",
            "fields": {
                "Modeling/assessment:seed": "unfinished.",
                "Modeling/assessment:simulations": "128",
            },
            "preferences": {"logPanelOpen": False},
        }
        project = directory / "assessment-workspace.srproj"
        before = (await client.get("/api/projects/status")).json()["data"]
        saved = await _success(
            client,
            "/api/projects/save",
            {
                "destination_path": str(project),
                "destination_grant": make_grant(project, "write"),
                "renderer": renderer,
                "workspace": workspace,
            },
        )
        assert saved["data"]["state_revision"] == before["state_revision"]
        for name, value in {
            "assessment-view": projection,
            "assessment-product": full,
        }.items():
            (directory / f"{name}.json").write_text(
                json.dumps(_json_plain(value), allow_nan=False), encoding="utf-8"
            )
        return {
            **inputs,
            "directory": directory,
            "project": project,
            "project_sha256": hashlib.sha256(project.read_bytes()).hexdigest(),
            "request": request,
            "projection": projection,
            "full": full,
            "originals": originals,
            "renderer": renderer,
            "workspace": workspace,
            "original_session": state.session_id,
            "inputs_project": inputs_project,
            "posterior_export": posterior_export,
            "baseline_export": baseline_export,
        }


@pytest.fixture(scope="module")
def scientific_workspace(tmp_path_factory, grant_session):
    directory = tmp_path_factory.mktemp("assessment-http")
    return grant_session.submit(run_async, _build_workspace, directory).result()


async def _reopen(client, fixture):
    return await _success(
        client,
        "/api/projects/open",
        {
            "file_path": str(fixture["project"]),
            "file_grant": make_grant(fixture["project"], "read"),
        },
    )


NULL_ORDER = ("noise", "continuum_amplitude", "continuum_index")
ALTERNATIVE_ORDER = (
    *NULL_ORDER,
    "lorentzian_amplitude",
    "lorentzian_frequency",
    "lorentzian_fwhm",
)
TRIAL_VALUES = (
    "null_log_likelihood",
    "alternative_log_likelihood",
    "lrt",
    "highest_outlier",
    "highest_outlier_frequency",
)


def _physical_mean(frequencies, values):
    """Physical preset equation, independently written for the acceptance oracle."""
    values = np.asarray(values)
    mean = np.full(np.shape(frequencies), values[0], dtype=float)
    if values[1] != 0:
        mean += values[1] * np.asarray(frequencies) ** (-values[2])
    if len(values) == 6:
        mean += values[3] / (
            1 + 4 * ((np.asarray(frequencies) - values[4]) / values[5]) ** 2
        )
    return mean


def _assert_independent_trial_science(product, fixture):
    """Replay every saved Gamma draw and check each successful physical fit."""
    trials = product["trials"]
    count = fixture["request"]["simulations"]
    np.testing.assert_array_equal(trials["index"], np.arange(count))
    successes = np.asarray(trials["success"])
    assert successes.dtype.kind == "b" and successes.shape == (count,)
    assert np.any(successes), (
        "The real integration fixture must assess at least one spectrum"
    )
    full_posterior = fixture["originals"]["posterior"]
    chain = np.asarray(full_posterior["chain"]).reshape(-1, 1)
    chosen = np.asarray(trials["posterior_draw_index"])
    assert chosen.dtype.kind in "iu" and chosen.shape == (count,)
    assert np.all((chosen >= 0) & (chosen < len(chain)))
    simulated_parameters = np.asarray(trials["simulated_parameters"])
    np.testing.assert_array_equal(simulated_parameters[:, 0], chain[chosen, 0])
    np.testing.assert_array_equal(simulated_parameters[:, 1], 0.0)
    np.testing.assert_array_equal(simulated_parameters[:, 2], 1.0)
    frequency = np.asarray(fixture["null_fit"]["freq"])
    averages = fixture["null_fit"]["m"]
    original_power = np.asarray(fixture["null_fit"]["power"])
    observed_means = {}
    observed_likelihoods = {}
    for key, order in (
        ("null_fit", NULL_ORDER),
        ("alternative_fit", ALTERNATIVE_ORDER),
    ):
        fitted = product["observed"][key]
        rows = {row["name"]: row["value"] for row in fitted["parameters"]}
        mean = _physical_mean(frequency, [rows[name] for name in order])
        assert fitted["convergence"]["success"]
        np.testing.assert_allclose(fitted["model_power"], mean, rtol=1e-12, atol=1e-12)
        expected = gamma.logpdf(original_power, a=averages, scale=mean / averages).sum()
        assert fitted["statistics"]["log_likelihood"] == pytest.approx(
            expected, rel=1e-11, abs=1e-8
        )
        observed_means[key] = mean
        observed_likelihoods[key] = expected
    assert product["observed"]["lrt"] == pytest.approx(
        max(
            0.0,
            2
            * (
                observed_likelihoods["alternative_fit"]
                - observed_likelihoods["null_fit"]
            ),
        ),
        rel=1e-10,
        abs=1e-8,
    )
    observed_outliers = 2 * averages * original_power / observed_means["null_fit"]
    observed_peak = int(np.argmax(observed_outliers))
    assert product["observed"]["highest_outlier"] == pytest.approx(
        observed_outliers[observed_peak], rel=1e-12
    )
    assert product["observed"]["highest_outlier_frequency"] == frequency[observed_peak]
    generator = np.random.Generator(np.random.PCG64())
    generator.bit_generator.state = deepcopy(product["rng"]["power_initial_state"])
    for index in range(count):
        underlying = _physical_mean(frequency, simulated_parameters[index])
        powers = generator.gamma(
            shape=averages, scale=underlying / averages, size=frequency.shape
        )
        if not successes[index]:
            for field in TRIAL_VALUES:
                assert trials[field][index] == 0
            np.testing.assert_array_equal(trials["null_parameters"][index], 0.0)
            np.testing.assert_array_equal(trials["alternative_parameters"][index], 0.0)
            continue
        null_mean = _physical_mean(frequency, trials["null_parameters"][index])
        alternative_mean = _physical_mean(
            frequency, trials["alternative_parameters"][index]
        )
        null_ll = gamma.logpdf(powers, a=averages, scale=null_mean / averages).sum()
        alternative_ll = gamma.logpdf(
            powers, a=averages, scale=alternative_mean / averages
        ).sum()
        assert trials["null_log_likelihood"][index] == pytest.approx(
            null_ll, rel=1e-11, abs=1e-8
        )
        assert trials["alternative_log_likelihood"][index] == pytest.approx(
            alternative_ll, rel=1e-11, abs=1e-8
        )
        assert trials["lrt"][index] == pytest.approx(
            max(0.0, 2 * (alternative_ll - null_ll)), rel=1e-10, abs=1e-8
        )
        outlier = 2 * averages * powers / null_mean
        highest = int(np.argmax(outlier))
        assert trials["highest_outlier"][index] == pytest.approx(
            outlier[highest], rel=1e-12
        )
        assert trials["highest_outlier_frequency"][index] == frequency[highest]
    assert generator.bit_generator.state == product["rng"]["power_final_state"]

    for statistic in ("lrt", "highest_outlier"):
        tail = product["tail"][statistic]
        observed = product["observed"][statistic]
        values = np.asarray(trials[statistic])
        exceedances = int(np.count_nonzero(values[successes] >= observed))
        failures = count - int(successes.sum())
        assert tail["observed"] == observed
        assert tail["exceedances"] == exceedances
        assert tail["successful_trials"] == int(successes.sum())
        assert tail["failed_trials"] == failures
        assert tail["total_trials"] == count
        assert tail["confidence"] == 0.95
        assert tail["resolution"] == 1 / count
        assert tail["method"] == "clopper_pearson_with_unknown_failures"
        expected_low = (
            0.0
            if exceedances == 0
            else beta.ppf(0.025, exceedances, count - exceedances + 1)
        )
        high_count = exceedances + failures
        expected_high = (
            1.0
            if high_count == count
            else beta.ppf(0.975, high_count + 1, count - high_count)
        )
        np.testing.assert_allclose(
            tail["interval"], [expected_low, expected_high], rtol=1e-12, atol=1e-15
        )
        if failures:
            assert tail["estimate"] is None and tail["status"] == "incomplete"
        else:
            assert tail["estimate"] == exceedances / count
            assert tail["status"] == "complete"
        if exceedances == 0:
            assert tail["interval"][1] > 0


def _assert_complete_export(table, metadata, product):
    """Verify every scalar trial, fitted/simulated parameter and metadata field."""
    trials = product["trials"]
    expected_columns = ["index", "posterior_draw_index", "success", *TRIAL_VALUES]
    for field in expected_columns:
        np.testing.assert_array_equal(table[field], trials[field])
    for array_name, prefix, order in (
        ("null_parameters", "null_param", NULL_ORDER),
        ("alternative_parameters", "alternative_param", ALTERNATIVE_ORDER),
        ("simulated_parameters", "simulated_param", NULL_ORDER),
    ):
        values = np.asarray(trials[array_name])
        for index, parameter in enumerate(order):
            column = f"{prefix}_{parameter}"
            expected_columns.append(column)
            np.testing.assert_array_equal(table[column], values[:, index])
    assert table.colnames == expected_columns
    for name in table.colnames:
        if name in {"index", "posterior_draw_index"}:
            assert table[name].dtype.kind in "iu" and table[name].dtype.itemsize == 8
        elif name == "success":
            assert table[name].dtype.kind == "b"
        else:
            assert table[name].dtype.kind == "f" and table[name].dtype.itemsize == 8
        physical_frequency = name == "highest_outlier_frequency" or name.endswith(
            ("_lorentzian_frequency", "_lorentzian_fwhm")
        )
        assert u.Unit(table[name].unit or "") == (
            u.Hz if physical_frequency else u.dimensionless_unscaled
        )
    assert metadata["result_identity"]["result_id"] == product["result_id"]
    assert metadata["psd_assessment"] == _json_plain(
        {key: value for key, value in product.items() if key != "trials"}
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "endpoint"),
    [
        ("GET", "/api/modeling/assessment/inputs"),
        ("GET", "/api/modeling/assessments"),
        ("GET", "/api/modeling/assessments/missing?expected_result_id=missing"),
        ("POST", "/api/modeling/assess"),
    ],
)
async def test_assessment_routes_require_the_actual_authenticated_session(
    method, endpoint
):
    app = _new_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.request(
            method, endpoint, json={} if method == "POST" else None
        )
        assert response.status_code == 401
    assert not app.state.state_manager.get_analysis_result()


@pytest.mark.parametrize(
    "changes",
    [
        {"simulations": 31},
        {"simulations": 2049},
        {"simulations": True},
        {"seed": True},
        {"seed": 2**32},
        {"max_iterations": 19},
        {"starts": 0},
        {"expected_posterior_id": ""},
        {"output_name": "../escape"},
    ],
)
def test_malformed_assessment_admission_does_not_publish_or_dirty(
    grant_session, scientific_workspace, changes
):
    grant_session.submit(
        run_async,
        _malformed_assessment_admission_does_not_publish_or_dirty,
        scientific_workspace,
        changes,
    ).result()


async def _malformed_assessment_admission_does_not_publish_or_dirty(
    scientific_workspace, changes
):
    app = _new_app()
    request = _assessment_request(
        scientific_workspace["null_fit"],
        scientific_workspace["alternative_fit"],
        scientific_workspace["posterior"],
        **changes,
    )
    before = app.state.state_manager.workspace_status()
    async with client_for(app) as client:
        response = await client.post("/api/modeling/assess", json=request)
        assert response.status_code == 422, response.text
    assert app.state.state_manager.workspace_status() == before
    assert not app.state.state_manager.get_analysis_result()


def test_authenticated_assessment_save_fresh_reopen_and_verified_exports(
    grant_session, scientific_workspace, tmp_path
):
    grant_session.submit(
        run_async,
        _authenticated_assessment_save_fresh_reopen_and_verified_exports,
        scientific_workspace,
        tmp_path,
    ).result()


async def _authenticated_assessment_save_fresh_reopen_and_verified_exports(
    scientific_workspace, tmp_path
):
    fixture = scientific_workspace
    product = fixture["full"]
    projection = fixture["projection"]
    assert product["schema"] == "stingray-explorer.psd-assessment.v1"
    assert projection["schema"] == "stingray-explorer.psd-assessment-view.v1"
    assert projection["product_schema"] == product["schema"]
    assert product["result_id"] not in {
        fixture[key]["result_id"]
        for key in ("parent", "null_fit", "alternative_fit", "posterior")
    }
    _assert_independent_trial_science(product, fixture)
    assert set(fixture["null_fit"]["warnings"]) <= set(product["warnings"])
    assert set(fixture["alternative_fit"]["warnings"]) <= set(product["warnings"])
    assert product["settings"]["requested"] == {
        key: value for key, value in fixture["request"].items() if key != "background"
    }
    app = _new_app()
    async with client_for(app) as client:
        opened = await _reopen(client, fixture)
        assert opened["data"]["was_empty"]
        assert opened["data"]["renderer"] == fixture["renderer"]
        assert opened["data"]["workspace"] == fixture["workspace"]
        state = app.state.state_manager
        assert state.session_id != fixture["original_session"]
        restored = state.get_analysis_result(product["name"])
        _assert_exact(product, restored)
        for key, original in fixture["originals"].items():
            _assert_exact(original, state.get_analysis_result(fixture[key]["name"]))
        before = (await client.get("/api/projects/status")).json()["data"]
        result = await client.get(
            f"/api/modeling/assessments/{product['name']}",
            params={"expected_result_id": product["result_id"]},
        )
        assert result.status_code == 200 and result.json()["success"]
        assert result.json()["data"] == projection
        catalog = (await client.get("/api/utilities/io/exportable-objects")).json()
        entry = next(
            item
            for item in catalog["data"]["objects"]
            if item["name"] == product["name"]
        )
        assert entry["kind"] == "psd_assessment" and entry["exportable"]
        assert entry["result_id"] == product["result_id"]
        for format_name in ("ecsv", "json", "fits"):
            destination = tmp_path / f"assessment-trials.{format_name}"
            request = {
                "object_type": entry["object_type"],
                "object_name": product["name"],
                "expected_result_id": product["result_id"],
                "format": format_name,
                "destination_path": str(destination),
                "destination_grant": make_grant(destination, "write"),
            }
            exported = await _success(client, "/api/utilities/io/export", request)
            assert exported["data"]["verified"]
            assert exported["data"]["verification"]["semantic_round_trip"]
            table, metadata = _read_export(destination, format_name)
            _assert_complete_export(table, metadata, restored)
            if format_name == "json":
                assert (
                    destination.read_bytes() == fixture["baseline_export"].read_bytes()
                )
            original_bytes = destination.read_bytes()
            await _refused(client, "/api/utilities/io/export", request)
            assert destination.read_bytes() == original_bytes
        assert (await client.get("/api/projects/status")).json()["data"] == before
    assert (
        hashlib.sha256(fixture["project"].read_bytes()).hexdigest()
        == fixture["project_sha256"]
    )
    assert not list(tmp_path.glob(".stingray-export-*"))


def test_reopened_assessment_inputs_and_result_catalogs_keep_parent_identities(
    grant_session, scientific_workspace
):
    grant_session.submit(
        run_async,
        _reopened_assessment_inputs_and_result_catalogs_keep_parent_identities,
        scientific_workspace,
    ).result()


async def _reopened_assessment_inputs_and_result_catalogs_keep_parent_identities(
    scientific_workspace,
):
    fixture = scientific_workspace
    app = _new_app()
    async with client_for(app) as client:
        await _reopen(client, fixture)
        before = (await client.get("/api/projects/status")).json()["data"]
        response = await client.get("/api/modeling/assessment/inputs")
        assert response.status_code == 200 and response.json()["success"]
        catalog = response.json()["data"]
        for key in ("null_fit", "alternative_fit"):
            entry = next(
                row for row in catalog["fits"] if row["name"] == fixture[key]["name"]
            )
            assert entry["result_id"] == fixture[key]["result_id"]
            assert entry["eligible"] and entry["reason"] is None
        posterior = next(
            row
            for row in catalog["posteriors"]
            if row["name"] == fixture["posterior"]["name"]
        )
        assert posterior["eligible"] and posterior["reason"] is None
        assert posterior["result_id"] == fixture["posterior"]["result_id"]
        response = await client.get("/api/modeling/assessments")
        assert response.status_code == 200 and response.json()["success"]
        stored = next(
            row
            for row in response.json()["data"]
            if row["name"] == fixture["projection"]["name"]
        )
        assert stored["result_id"] == fixture["projection"]["result_id"]
        invalid = await client.get(
            f"/api/modeling/assessments/{stored['name']}",
            params={"expected_result_id": str(uuid4())},
        )
        assert invalid.status_code in (200, 409)
        if invalid.status_code == 200:
            assert not invalid.json()["success"]
        missing_identity = await client.get(
            f"/api/modeling/assessments/{stored['name']}"
        )
        assert missing_identity.status_code == 422
        assert (await client.get("/api/projects/status")).json()["data"] == before


@pytest.mark.parametrize(
    "identity_field",
    ["expected_null_fit_id", "expected_alternative_fit_id", "expected_posterior_id"],
)
def test_stale_assessment_parent_identity_cannot_publish_or_replace(
    grant_session, scientific_workspace, identity_field
):
    grant_session.submit(
        run_async,
        _stale_assessment_parent_identity_cannot_publish_or_replace,
        scientific_workspace,
        identity_field,
    ).result()


async def _stale_assessment_parent_identity_cannot_publish_or_replace(
    scientific_workspace, identity_field
):
    fixture = scientific_workspace
    app = _new_app()
    async with client_for(app) as client:
        await _reopen(client, fixture)
        state = app.state.state_manager
        before = state.workspace_status()
        request = {
            **fixture["request"],
            "output_name": "rejected_assessment",
            identity_field: str(uuid4()),
        }
        await _refused(client, "/api/modeling/assess", request)
        assert state.get_analysis_result("rejected_assessment") is None
        _assert_exact(
            fixture["full"], state.get_analysis_result(fixture["full"]["name"])
        )
        assert state.workspace_status() == before


def test_short_posterior_cannot_authorize_assessment(
    grant_session, scientific_workspace
):
    grant_session.submit(
        run_async, _short_posterior_cannot_authorize_assessment, scientific_workspace
    ).result()


async def _short_posterior_cannot_authorize_assessment(scientific_workspace):
    fixture = scientific_workspace
    app = _new_app()
    async with client_for(app) as client:
        await _reopen(client, fixture)
        short_request = {
            **fixture["posterior_request"],
            "output_name": "short_continuum_posterior",
            "warmup_steps": 20,
            "sample_steps": 20,
        }
        short = (await _success(client, "/api/modeling/sample", short_request))["data"]
        assert short["diagnostics"]["status"] == "insufficient"
        assert short["diagnostics"]["reliable"] is False
        state = app.state.state_manager
        before = state.workspace_status()
        await _refused(
            client,
            "/api/modeling/assess",
            {
                **fixture["request"],
                "posterior_name": short["name"],
                "expected_posterior_id": short["result_id"],
                "output_name": "short_assessment",
            },
        )
        assert state.get_analysis_result("short_assessment") is None
        assert state.workspace_status() == before
        _assert_exact(
            fixture["full"], state.get_analysis_result(fixture["full"]["name"])
        )


def test_same_source_with_different_actual_fit_bins_cannot_be_compared(
    grant_session, scientific_workspace
):
    grant_session.submit(
        run_async,
        _same_source_with_different_actual_fit_bins_cannot_be_compared,
        scientific_workspace,
    ).result()


async def _same_source_with_different_actual_fit_bins_cannot_be_compared(
    scientific_workspace,
):
    fixture = scientific_workspace
    app = _new_app()
    async with client_for(app) as client:
        await _reopen(client, fixture)
        alternate_request = _alternative_request(
            fixture["null_request"],
            fixture["null_fit"],
            output_name="different_band_candidate",
            min_freq=0.75,
        )
        alternate = (await _success(client, "/api/modeling/fit", alternate_request))[
            "data"
        ]
        assert alternate["parent"]["result_id"] == fixture["parent"]["result_id"]
        assert len(alternate["freq"]) < len(fixture["null_fit"]["freq"])
        state = app.state.state_manager
        before = state.workspace_status()
        await _refused(
            client,
            "/api/modeling/assess",
            {
                **fixture["request"],
                "alternative_fit_name": alternate["name"],
                "expected_alternative_fit_id": alternate["result_id"],
                "output_name": "different_band_assessment",
            },
        )
        assert state.get_analysis_result("different_band_assessment") is None
        assert state.workspace_status() == before


@pytest.mark.parametrize(
    "corruption",
    ["backend_schema", "renderer_wrapper_identity", "coherent_tail_forgery"],
)
def test_checksum_valid_malformed_assessment_project_is_rejected_atomically(
    grant_session, scientific_workspace, tmp_path, corruption
):
    grant_session.submit(
        run_async,
        _checksum_valid_malformed_assessment_project_is_rejected_atomically,
        scientific_workspace,
        tmp_path,
        corruption,
    ).result()


async def _checksum_valid_malformed_assessment_project_is_rejected_atomically(
    scientific_workspace, tmp_path, corruption
):
    fixture = scientific_workspace
    damaged = tmp_path / f"malformed-{corruption}.srproj"
    with (
        zipfile.ZipFile(fixture["project"]) as source,
        zipfile.ZipFile(damaged, "w") as target,
    ):
        for name in source.namelist():
            body = source.read(name)
            if name == "manifest.json":
                manifest = json.loads(body)
                if corruption in {"backend_schema", "coherent_tail_forgery"}:
                    assessment = manifest["state"]["$dict"]["analysis_results"][
                        "$dict"
                    ][fixture["full"]["name"]]["$dict"]
                    if corruption == "backend_schema":
                        assessment["schema"] = "stingray-explorer.psd-assessment.future"
                    else:
                        # Preserve mutually consistent tail counts, estimate,
                        # interval and qualification while contradicting the
                        # actual retained trial statistics. Reopen must derive
                        # the scientific claim from those numerical trials.
                        tail = assessment["tail"]["$dict"]["lrt"]["$dict"]
                        valid = tail["successful_trials"]
                        assert valid > 0
                        old_count = tail["exceedances"]
                        count = old_count + 1 if old_count < valid else old_count - 1
                        total = tail["total_trials"]
                        maximum = count + tail["failed_trials"]
                        tail["exceedances"] = count
                        tail["estimate"] = (
                            None if tail["failed_trials"] else count / total
                        )
                        tail["zero_exceedances"] = count == 0
                        tail["interval"] = [
                            0.0
                            if count == 0
                            else float(beta.ppf(0.025, count, total - count + 1)),
                            1.0
                            if maximum == total
                            else float(beta.ppf(0.975, maximum + 1, total - maximum)),
                        ]
                        view = manifest["renderer"]["$dict"]["PSD Assessment"]["$dict"][
                            "result"
                        ]["$dict"]
                        view["tail"]["$dict"]["lrt"] = deepcopy(
                            assessment["tail"]["$dict"]["lrt"]
                        )
                else:
                    wrapper = manifest["renderer"]["$dict"]["PSD Assessment"]["$dict"][
                        "resultIdentity"
                    ]["$dict"]
                    wrapper["resultId"] = str(uuid4())
                body = json.dumps(manifest, allow_nan=False).encode()
            target.writestr(name, body)
    with zipfile.ZipFile(damaged) as archive:
        verify(archive)
    app = _new_app()
    state = app.state.state_manager
    state.add_analysis_result("existing", {"pi": reference_events().pi.tolist()})
    before = state.workspace_status()
    async with client_for(app) as client:
        await _refused(
            client,
            "/api/projects/open",
            {"file_path": str(damaged), "file_grant": make_grant(damaged, "read")},
        )
    assert state.workspace_status() == before
    assert state.get_analysis_result("existing") == {
        "pi": reference_events().pi.tolist()
    }
    assert not state.has_spectrum_data(fixture["parent"]["name"])
    assert not state.has_analysis_result(fixture["full"]["name"])
