"""Independent authenticated posterior, project and export acceptance.

The scientific service, sampler, signed grants and archive/export publication
remain real. Expected densities and the constant-model marginal are derived
from SciPy distributions instead of the implementation's posterior evaluator.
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
from scipy.stats import gamma, invgamma
from scipy.integrate import cumulative_trapezoid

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
from tests.test_spectrum_identity_routes import client_for


def _json_plain(value):
    """Independent JSON conversion, refusing unrepresentable scalar rounding."""
    if isinstance(value, dict):
        return {key: _json_plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_plain(item) for item in value]
    if isinstance(value, np.ndarray):
        return _json_plain(value.tolist())
    if isinstance(value, np.floating):
        converted = float(value)
        assert (
            np.isfinite(converted) and np.asarray(converted, dtype=value.dtype) == value
        )
        return converted
    if isinstance(value, np.generic):
        return value.item()
    return value


def _sample_request(fitted, output_name="stored_posterior", **changes):
    request = {
        "fit_name": fitted["name"],
        "expected_fit_id": fitted["result_id"],
        "output_name": output_name,
        "priors": {"noise": {"kind": "log_uniform", "lower": 0.5, "upper": 5.0}},
        "walkers": 12,
        "warmup_steps": 300,
        "sample_steps": 1500,
        "seed": 2026111205,
        "predictive_draws": 64,
        "background": False,
    }
    return {**request, **changes}


async def _source_fit(app, client, tmp_path, model="constant"):
    parent = await _parent_spectrum(app, client, tmp_path)
    fitted = (
        await _success(client, "/api/modeling/fit", _fit_request(parent, model=model))
    )["data"]
    return parent, fitted


def _renderer_snapshot(product, request):
    return {
        "PSD Posterior": {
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


def _assert_sampling_density(product, fitted, request):
    """Independent physical-coordinate likelihood/prior, including constants."""
    chain = np.asarray(product["chain"])
    assert chain.shape == (request["sample_steps"], request["walkers"], 1)
    assert product["parameter_order"] == ["noise"]
    samples = chain[:, :, 0]
    prior = request["priors"]["noise"]
    assert np.all((samples >= prior["lower"]) & (samples <= prior["upper"]))
    frequency = np.asarray(fitted["freq"])
    powers = np.asarray(fitted["power"])
    fixed = np.zeros(frequency.shape)
    if fitted["model"] != "constant":
        fixed += 0.3 / frequency
    if fitted["model"] == "power_law_lorentzian_constant":
        fixed += 0.2 / (1 + 4 * ((frequency - 3.0) / 0.4) ** 2)
    # Check widely separated saved draws, without constructing a potentially
    # large sample-by-frequency matrix merely to verify the density contract.
    indices = np.linspace(0, samples.size - 1, 97, dtype=int)
    checked_samples = samples.ravel()[indices]
    means = checked_samples[:, None] + fixed[None, :]
    expected_likelihood = gamma.logpdf(
        powers[None, :], a=fitted["m"], scale=means / fitted["m"]
    ).sum(axis=1)
    if prior["kind"] == "log_uniform":
        expected_prior = -np.log(checked_samples) - np.log(
            np.log(prior["upper"] / prior["lower"])
        )
    else:
        expected_prior = np.full(len(indices), -np.log(prior["upper"] - prior["lower"]))
    np.testing.assert_allclose(
        np.asarray(product["log_likelihood"]).ravel()[indices],
        expected_likelihood,
        rtol=1e-11,
        atol=1e-8,
    )
    np.testing.assert_allclose(
        np.asarray(product["log_prior"]).ravel()[indices],
        expected_prior,
        rtol=1e-12,
        atol=1e-12,
    )
    np.testing.assert_allclose(
        np.asarray(product["log_posterior"]).ravel()[indices],
        expected_likelihood + expected_prior,
        rtol=1e-11,
        atol=1e-8,
    )
    if fitted["model"] == "constant":
        # Gamma powers give a truncated inverse-Gamma posterior. The prior's
        # density in physical coordinates changes the shape by exactly one;
        # this independently catches both likelihood scaling and lost Jacobians.
        marginal = invgamma(
            a=len(powers) * fitted["m"] - (prior["kind"] == "uniform"),
            scale=fitted["m"] * powers.sum(),
        )
        lower_cdf, upper_cdf = marginal.cdf([prior["lower"], prior["upper"]])
        quantiles = marginal.ppf(
            lower_cdf + np.array([0.1, 0.5, 0.9]) * (upper_cdf - lower_cdf)
        )
    else:
        # For the fixed compound components, integrate a separately evaluated
        # one-dimensional physical posterior rather than reuse the sampler.
        grid = np.linspace(prior["lower"], prior["upper"], 8001)
        values = gamma.logpdf(
            powers[None, :], a=fitted["m"], scale=(grid[:, None] + fixed) / fitted["m"]
        ).sum(axis=1)
        if prior["kind"] == "log_uniform":
            values -= np.log(grid)
        density = np.exp(values - values.max())
        distribution = cumulative_trapezoid(density, grid, initial=0)
        distribution /= distribution[-1]
        quantiles = np.interp([0.1, 0.5, 0.9], distribution, grid)
    for expected_probability, quantile in zip((0.1, 0.5, 0.9), quantiles):
        # Batch means estimate Monte Carlo variation without pretending the
        # ensemble draws are iid, or borrowing production ESS as an oracle.
        indicator = (samples <= quantile).mean(axis=1)
        blocks = indicator[: len(indicator) // 50 * 50].reshape(-1, 50).mean(axis=1)
        monte_carlo_error = blocks.std(ddof=1) / np.sqrt(len(blocks))
        assert (
            abs(indicator.mean() - expected_probability) < 6 * monte_carlo_error + 0.02
        )
    diagnostics = product["diagnostics"]
    assert isinstance(diagnostics["reliable"], bool)
    assert diagnostics["reliable"] == (diagnostics["status"] == "adequate")
    assert diagnostics["rhat"] is None
    if not diagnostics["reliable"]:
        assert product["warnings"]

    levels = np.array([0.025, 0.16, 0.5, 0.84, 0.975])
    np.testing.assert_array_equal(product["predictive"]["levels"], levels)
    selected = np.asarray(product["predictive"]["draw_indices"])
    assert selected.shape == (request["predictive_draws"],)
    assert selected.dtype.kind in "iu"
    assert np.all((selected >= 0) & (selected < samples.size))
    model_draws = samples.ravel()[selected, None] + fixed[None, :]
    expected_model_quantiles = np.quantile(model_draws, levels, axis=0)
    np.testing.assert_allclose(
        product["predictive"]["mean_model_quantiles"],
        expected_model_quantiles,
        rtol=1e-12,
        atol=1e-12,
    )
    predictive = np.asarray(product["predictive"]["observed_power_quantiles"])
    assert predictive.shape == (len(levels), len(frequency))
    assert np.isfinite(predictive).all() and np.all(predictive > 0)
    assert np.all(np.diff(predictive, axis=0) >= 0)
    if fitted["model"] == "constant":
        # The uncertainty of the mean is reduced by all fitted bins, whereas
        # a future observed power still has Gamma scatter from m averages.
        # These are physically different bands, not interchangeable labels.
        assert np.median(predictive[-1] - predictive[0]) > 2 * np.median(
            expected_model_quantiles[-1] - expected_model_quantiles[0]
        )
    summary = next(row for row in product["summaries"] if row["name"] == "noise")
    for field, expected in zip(
        ("q025", "q16", "q50", "q84", "q975"), np.quantile(samples, levels)
    ):
        assert summary[field] == pytest.approx(expected, rel=1e-12)


def _assert_posterior_export(table, metadata, product):
    """Verify every retained draw, density, and non-column scientific field."""
    chain = np.asarray(product["chain"])
    steps, walkers, _ = chain.shape
    np.testing.assert_array_equal(table["step"], np.repeat(np.arange(steps), walkers))
    np.testing.assert_array_equal(table["walker"], np.tile(np.arange(walkers), steps))
    for index, parameter in enumerate(product["parameter_order"]):
        np.testing.assert_array_equal(
            table[f"param_{parameter}"], chain[:, :, index].ravel()
        )
        expected_unit = (
            u.Hz
            if parameter in {"lorentzian_frequency", "lorentzian_fwhm"}
            else u.dimensionless_unscaled
        )
        assert u.Unit(table[f"param_{parameter}"].unit or "") == expected_unit
    for field in ("log_likelihood", "log_prior", "log_posterior"):
        np.testing.assert_array_equal(table[field], np.asarray(product[field]).ravel())
    for name in ("step", "walker", "log_likelihood", "log_prior", "log_posterior"):
        assert u.Unit(table[name].unit or "") == u.dimensionless_unscaled
    assert metadata["result_identity"]["result_id"] == product["result_id"]
    assert metadata["psd_posterior"] == _json_plain(
        {
            key: value
            for key, value in product.items()
            if key not in {"chain", "log_likelihood", "log_prior", "log_posterior"}
        }
    )


@pytest.mark.parametrize(
    ("model", "prior_kind"),
    [
        ("constant", "uniform"),
        ("constant", "log_uniform"),
        ("power_law_constant", "log_uniform"),
        ("power_law_lorentzian_constant", "uniform"),
    ],
)
def test_authenticated_posterior_save_fresh_reopen_and_verified_exports(
    grant_session, tmp_path, model, prior_kind
):
    grant_session.submit(
        run_async,
        _authenticated_posterior_save_fresh_reopen_and_verified_exports,
        tmp_path,
        model,
        prior_kind,
    ).result()


async def _authenticated_posterior_save_fresh_reopen_and_verified_exports(
    tmp_path, model, prior_kind
):
    app, restored_app = _new_app(), _new_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as unauthenticated:
        assert (
            await unauthenticated.get("/api/modeling/posterior/fits")
        ).status_code == 401
        assert (
            await unauthenticated.post("/api/modeling/sample", json={})
        ).status_code == 401

    async with client_for(app) as client:
        parent, fitted = await _source_fit(app, client, tmp_path, model)
        state = app.state.state_manager
        original_fit = deepcopy(state.get_analysis_result(fitted["name"]))
        original_source = state.copy_spectrum_for_analysis(parent["name"])
        catalog = (await client.get("/api/modeling/posterior/fits")).json()
        assert catalog["success"], catalog
        entry = next(item for item in catalog["data"] if item["name"] == fitted["name"])
        assert entry["eligible"] and entry["result_id"] == fitted["result_id"]
        request = _sample_request(fitted)
        request["priors"]["noise"]["kind"] = prior_kind
        product = (await _success(client, "/api/modeling/sample", request))["data"]
        assert product["schema"] == "stingray-explorer.psd-posterior-view.v1"
        assert product["product_schema"] == "stingray-explorer.psd-posterior.v1"
        assert "chain" not in product
        assert product["result_id"] not in {parent["result_id"], fitted["result_id"]}
        stored = deepcopy(state.get_analysis_result(request["output_name"]))
        _assert_sampling_density(stored, fitted, request)
        assert stored["parent_fit"]["result_id"] == fitted["result_id"]
        assert stored["source_spectrum"]["result_id"] == parent["result_id"]
        assert stored["priors"] == request["priors"]
        assert set(fitted["warnings"]) <= set(product["warnings"])
        assert product["settings"]["requested"]["priors"] == request["priors"]
        _assert_exact(original_fit, state.get_analysis_result(fitted["name"]))
        current_source = state.get_spectrum_data(parent["name"])
        assert current_source.result_identity == original_source.result_identity
        for field in ("freq", "power", "power_err", "unnorm_power", "m"):
            np.testing.assert_array_equal(
                getattr(current_source, field), getattr(original_source, field)
            )
        renderer = _renderer_snapshot(product, request)
        workspace = {
            "version": 1,
            "path": "/modeling/mcmc",
            "fields": {"Modeling/posterior:seed": "unfinished.", "model": model},
            "preferences": {"logPanelOpen": False},
        }
        project = tmp_path / "posterior-workspace.srproj"
        before_save = (await client.get("/api/projects/status")).json()["data"]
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
        assert saved["data"]["state_revision"] == before_save["state_revision"]
    digest = hashlib.sha256(project.read_bytes()).hexdigest()

    async with client_for(restored_app) as client:
        opened = await _success(
            client,
            "/api/projects/open",
            {"file_path": str(project), "file_grant": make_grant(project, "read")},
        )
        assert opened["data"]["was_empty"]
        assert opened["data"]["renderer"] == renderer
        assert opened["data"]["workspace"] == workspace
        assert restored_app.state.state_manager.session_id != state.session_id
        restored = restored_app.state.state_manager.get_analysis_result(
            request["output_name"]
        )
        _assert_exact(stored, restored)
        _assert_exact(
            original_fit,
            restored_app.state.state_manager.get_analysis_result(fitted["name"]),
        )
        catalog = (await client.get("/api/utilities/io/exportable-objects")).json()
        export_entry = next(
            item
            for item in catalog["data"]["objects"]
            if item["name"] == request["output_name"]
        )
        assert export_entry["kind"] == "psd_posterior"
        assert export_entry["exportable"]
        assert export_entry["result_id"] == product["result_id"]
        before_export = (await client.get("/api/projects/status")).json()["data"]
        for format_name in ("ecsv", "json", "fits"):
            output = tmp_path / f"restored-posterior.{format_name}"
            exported = await _success(
                client,
                "/api/utilities/io/export",
                {
                    "object_type": export_entry["object_type"],
                    "object_name": request["output_name"],
                    "expected_result_id": product["result_id"],
                    "format": format_name,
                    "destination_path": str(output),
                    "destination_grant": make_grant(output, "write"),
                },
            )
            assert exported["data"]["verified"]
            assert exported["data"]["verification"]["semantic_round_trip"]
            table, metadata = _read_export(output, format_name)
            _assert_posterior_export(table, metadata, restored)
        assert (await client.get("/api/projects/status")).json()[
            "data"
        ] == before_export
    assert hashlib.sha256(project.read_bytes()).hexdigest() == digest
    # Durable within the test's own scratch directory for exercising the
    # standalone native-harness reader against an actual authenticated result.
    for filename, value in (
        ("baseline-posterior.json", stored),
        ("source-fit.json", fitted),
        ("posterior-view.json", product),
    ):
        (tmp_path / filename).write_text(
            json.dumps(_json_plain(value), allow_nan=False), encoding="utf-8"
        )


def test_real_compound_posterior_exports_preserve_frequency_and_index_units(
    grant_session, tmp_path
):
    grant_session.submit(
        run_async,
        _real_compound_posterior_exports_preserve_frequency_and_index_units,
        tmp_path,
    ).result()


async def _real_compound_posterior_exports_preserve_frequency_and_index_units(tmp_path):
    app = _new_app()
    async with client_for(app) as client:
        parent = await _parent_spectrum(app, client, tmp_path)
        fitting = _fit_request(parent, model="power_law_lorentzian_constant")
        for name in ("continuum_index", "lorentzian_frequency", "lorentzian_fwhm"):
            fitting["parameters"][name]["fixed"] = False
        fitting.update(max_iterations=1000, starts=3)
        fitted = (await _success(client, "/api/modeling/fit", fitting))["data"]
        request = _sample_request(
            fitted,
            warmup_steps=40,
            sample_steps=80,
            predictive_draws=32,
            priors={
                "noise": {"kind": "uniform", "lower": 0.5, "upper": 5.0},
                "continuum_index": {"kind": "uniform", "lower": -1.0, "upper": 6.0},
                "lorentzian_frequency": {
                    "kind": "uniform",
                    "lower": 0.0,
                    "upper": 8.0,
                },
                "lorentzian_fwhm": {"kind": "uniform", "lower": 0.01, "upper": 8.0},
            },
        )
        projection = (await _success(client, "/api/modeling/sample", request))["data"]
        stored = app.state.state_manager.get_analysis_result(request["output_name"])
        order = stored["parameter_order"]
        assert order == [
            "noise",
            "continuum_index",
            "lorentzian_frequency",
            "lorentzian_fwhm",
        ]
        values = np.asarray(stored["chain"]).reshape(-1, len(order))[::100]
        noise, index, centroid, width = values.T
        frequency = np.asarray(fitted["freq"])
        independent_mean = (
            noise[:, None]
            + 0.3 * frequency[None, :] ** (-index[:, None])
            + 0.2
            / (1 + 4 * ((frequency[None, :] - centroid[:, None]) / width[:, None]) ** 2)
        )
        expected_likelihood = gamma.logpdf(
            np.asarray(fitted["power"])[None, :],
            a=fitted["m"],
            scale=independent_mean / fitted["m"],
        ).sum(axis=1)
        np.testing.assert_allclose(
            np.asarray(stored["log_likelihood"]).ravel()[::100],
            expected_likelihood,
            rtol=1e-11,
            atol=1e-8,
        )
        for format_name in ("ecsv", "json", "fits"):
            destination = tmp_path / f"physical-parameter-units.{format_name}"
            response = await _success(
                client,
                "/api/utilities/io/export",
                {
                    "object_type": "analysis_result",
                    "object_name": request["output_name"],
                    "expected_result_id": projection["result_id"],
                    "format": format_name,
                    "destination_path": str(destination),
                    "destination_grant": make_grant(destination, "write"),
                },
            )
            assert response["data"]["verified"]
            table, metadata = _read_export(destination, format_name)
            _assert_posterior_export(table, metadata, stored)


def test_posterior_refusals_preserve_existing_products_and_destinations(
    grant_session, tmp_path
):
    grant_session.submit(
        run_async,
        _posterior_refusals_preserve_existing_products_and_destinations,
        tmp_path,
    ).result()


async def _posterior_refusals_preserve_existing_products_and_destinations(tmp_path):
    app = _new_app()
    async with client_for(app) as client:
        parent, fitted = await _source_fit(app, client, tmp_path)
        request = _sample_request(fitted, warmup_steps=20, sample_steps=20)
        product = (await _success(client, "/api/modeling/sample", request))["data"]
        state = app.state.state_manager
        stored = deepcopy(state.get_analysis_result(request["output_name"]))
        assert stored["diagnostics"]["status"] == "insufficient"
        assert stored["diagnostics"]["reliable"] is False
        assert stored["warnings"]
        fit_before = deepcopy(state.get_analysis_result(fitted["name"]))
        parent_before = state.copy_spectrum_for_analysis(parent["name"])
        before = (await client.get("/api/projects/status")).json()["data"]
        await _refused(
            client,
            "/api/modeling/sample",
            {
                **request,
                "output_name": "stale_posterior",
                "expected_fit_id": str(uuid4()),
            },
        )
        await _refused(client, "/api/modeling/sample", request)
        for priors in (
            {},
            {"noise": {"kind": "log_uniform", "lower": 0, "upper": 5}},
            {"noise": {"kind": "uniform", "lower": 3, "upper": 2}},
            {"noise": {"kind": "uniform", "lower": -1, "upper": 5}},
            {"noise": {"kind": "callable", "lower": 1, "upper": 5}},
        ):
            await _refused(
                client,
                "/api/modeling/sample",
                {**request, "output_name": "invalid_prior", "priors": priors},
            )
        for expected_id in (str(uuid4()), None):
            output = tmp_path / f"refused-{expected_id}.ecsv"
            await _refused(
                client,
                "/api/utilities/io/export",
                {
                    "object_type": "analysis_result",
                    "object_name": product["name"],
                    "expected_result_id": expected_id,
                    "format": "ecsv",
                    "destination_path": str(output),
                    "destination_grant": make_grant(output, "write"),
                },
            )
            assert not output.exists()
        output = tmp_path / "existing-posterior.ecsv"
        export_request = {
            "object_type": "analysis_result",
            "object_name": product["name"],
            "expected_result_id": product["result_id"],
            "format": "ecsv",
            "destination_path": str(output),
            "destination_grant": make_grant(output, "write"),
        }
        await _success(client, "/api/utilities/io/export", export_request)
        original_bytes = output.read_bytes()
        await _refused(client, "/api/utilities/io/export", export_request)
        assert output.read_bytes() == original_bytes
        _assert_exact(stored, state.get_analysis_result(product["name"]))
        _assert_exact(fit_before, state.get_analysis_result(fitted["name"]))
        current = state.get_spectrum_data(parent["name"])
        assert current.result_identity == parent_before.result_identity
        np.testing.assert_array_equal(current.power, parent_before.power)
        assert (await client.get("/api/projects/status")).json()["data"] == before
    assert not list(tmp_path.glob(".stingray-export-*"))


@pytest.mark.parametrize("corruption", ["backend_schema", "renderer_wrapper_identity"])
def test_checksum_valid_malformed_posterior_project_is_rejected_atomically(
    grant_session, tmp_path, corruption
):
    grant_session.submit(
        run_async,
        _checksum_valid_malformed_posterior_project_is_rejected_atomically,
        tmp_path,
        corruption,
    ).result()


async def _checksum_valid_malformed_posterior_project_is_rejected_atomically(
    tmp_path, corruption
):
    app = _new_app()
    async with client_for(app) as client:
        _, fitted = await _source_fit(app, client, tmp_path)
        request = _sample_request(fitted, warmup_steps=40, sample_steps=40)
        product = (await _success(client, "/api/modeling/sample", request))["data"]
        project = tmp_path / "valid-posterior.srproj"
        await _success(
            client,
            "/api/projects/save",
            {
                "destination_path": str(project),
                "destination_grant": make_grant(project, "write"),
                "renderer": _renderer_snapshot(product, request),
            },
        )
    damaged = tmp_path / "malformed-posterior.srproj"
    with zipfile.ZipFile(project) as archive, zipfile.ZipFile(damaged, "w") as output:
        for name in archive.namelist():
            body = archive.read(name)
            if name == "manifest.json":
                value = json.loads(body)
                if corruption == "backend_schema":
                    posterior = value["state"]["$dict"]["analysis_results"]["$dict"][
                        product["name"]
                    ]["$dict"]
                    posterior["schema"] = "stingray-explorer.psd-posterior.future"
                else:
                    wrapper = value["renderer"]["$dict"]["PSD Posterior"]["$dict"][
                        "resultIdentity"
                    ]["$dict"]
                    wrapper["resultId"] = str(uuid4())
                body = json.dumps(value, allow_nan=False).encode()
            output.writestr(name, body)
    with zipfile.ZipFile(damaged) as archive:
        verify(archive)
    target = _new_app()
    target.state.state_manager.add_analysis_result(
        "existing", {"pi": reference_events().pi.tolist()}
    )
    before = target.state.state_manager.workspace_status()
    async with client_for(target) as client:
        await _refused(
            client,
            "/api/projects/open",
            {"file_path": str(damaged), "file_grant": make_grant(damaged, "read")},
        )
    assert target.state.state_manager.workspace_status() == before
    assert target.state.state_manager.get_analysis_result("existing") == {
        "pi": reference_events().pi.tolist()
    }
    assert not target.state.state_manager.has_spectrum_data("parent_psd")
    assert not target.state.state_manager.has_analysis_result(product["name"])
