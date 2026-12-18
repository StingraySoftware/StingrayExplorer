"""Independent posterior sample readers and transactional project regressions.

The deterministic fixture is deliberately labelled insufficient.  It gives
exact, independently computed densities, quantiles and predictive values for
storage checks without treating another MCMC run as the correctness oracle.
"""

from copy import deepcopy
import json
import zipfile

import numpy as np
import pytest
from astropy import units as u
from scipy.stats import gamma

from services import posterior_products
from services.io_utility_service import IOUtilityService
from services.posterior_products import (
    build_psd_posterior_record,
    posterior_table,
    psd_posterior_projection,
    validate_psd_posterior,
)
from services.project_archive import verify
from services.project_service import ProjectService, encode
from services.result_registry import kind_of
from services.state_manager import StateManager
from tests.test_io_utility_service import TEST_SECRET, make_grant
from tests.test_psd_fit_persistence_export import (
    _make_fitted_state,
    _read_independently,
)


@pytest.fixture(autouse=True)
def file_grant_secret(monkeypatch):
    monkeypatch.setenv("STINGRAY_FILE_GRANT_SECRET", TEST_SECRET)


def _plain(value):
    """Independent JSON normalization for exported metadata comparisons."""
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, dict):
        return {name: _plain(item) for name, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def _assert_exact_tree(actual, expected):
    if isinstance(expected, np.ndarray):
        received = np.asarray(actual)
        assert received.dtype == expected.dtype
        assert received.shape == expected.shape
        assert received.tobytes() == expected.tobytes()
    elif isinstance(expected, dict):
        assert actual.keys() == expected.keys()
        for key, item in expected.items():
            _assert_exact_tree(actual[key], item)
    elif isinstance(expected, (list, tuple)):
        assert len(actual) == len(expected)
        for received, original in zip(actual, expected):
            _assert_exact_tree(received, original)
    else:
        assert actual == expected


def _rng_state(generator):
    algorithm, keys, position, has_gauss, cached = generator.get_state()
    return {
        "algorithm": algorithm,
        "keys": keys.tolist(),
        "position": position,
        "has_gauss": has_gauss,
        "cached_gaussian": cached,
    }


def _independent_math(parent_fit, *, prior_upper_scale=2.0):
    steps, walkers = 300, 4
    frequency = np.asarray(parent_fit["freq"])
    powers = np.asarray(parent_fit["power"])
    averages = float(parent_fit["m"])
    noise = parent_fit["parameters"][0]["value"]
    lower, upper = noise / 2, noise * prior_upper_scale
    maximum_sample_scale = min(1.6, prior_upper_scale * 0.8)
    if prior_upper_scale > 100:
        maximum_sample_scale = prior_upper_scale / 2
    chain = (
        noise
        * np.exp(
            np.linspace(np.log(0.6), np.log(maximum_sample_scale), steps * walkers)
        )
    ).reshape(steps, walkers, 1)
    values = chain[:, :, 0]
    likelihood = np.sum(
        gamma.logpdf(
            powers[None, None, :],
            averages,
            scale=values[:, :, None] / averages,
        ),
        axis=-1,
    )
    prior = -np.log(values) - np.log(np.log(upper / lower))
    quantiles = np.quantile(values, [0.025, 0.16, 0.5, 0.84, 0.975])
    predictive_seed = 321
    predictive_rng = np.random.default_rng(predictive_seed)
    indices = predictive_rng.integers(0, values.size, size=32, dtype=np.int64)
    model_draws = np.repeat(values.ravel()[indices, None], len(frequency), axis=1)
    observed_draws = predictive_rng.gamma(averages, model_draws / averages)
    sampler_rng = np.random.RandomState(123)
    initial_state = _rng_state(sampler_rng)
    sampler_rng.normal(size=10)
    parameter = {
        "name": "noise",
        "autocorrelation_time": None,
        "effective_sample_size": None,
        "mcse_mean": None,
        "steps_per_tau": None,
        "boundary_fraction": 0.0,
        "stuck_walker_fraction": 0.0,
        "autocorrelation_stable": False,
    }
    math_result = {
        "model": "constant",
        "parameter_order": ["noise"],
        "parameters": deepcopy(parent_fit["parameters"]),
        "priors": {"noise": {"kind": "log_uniform", "lower": lower, "upper": upper}},
        "chain": chain,
        "log_likelihood": likelihood,
        "log_prior": prior,
        "log_posterior": likelihood + prior,
        "summaries": [
            {
                "name": "noise",
                "mean": float(np.mean(values)),
                "sd": float(np.std(values, ddof=1)),
                "mcse_mean": None,
                **dict(
                    zip(("q025", "q16", "q50", "q84", "q975"), map(float, quantiles))
                ),
            }
        ],
        "diagnostics": {
            "status": "insufficient",
            "reliable": False,
            "method": "integrated_autocorrelation_time",
            "per_parameter": [parameter],
            "acceptance_fraction": [0.5] * walkers,
            "limitations": [
                "Independent deterministic test chain; not calibrated inference"
            ],
            "warnings": ["Sampling diagnostics are insufficient"],
            "rhat": None,
        },
        "predictive": {
            "levels": [0.025, 0.16, 0.5, 0.84, 0.975],
            "mean_model_quantiles": np.quantile(
                model_draws, [0.025, 0.16, 0.5, 0.84, 0.975], axis=0
            ),
            "observed_power_quantiles": np.quantile(
                observed_draws, [0.025, 0.16, 0.5, 0.84, 0.975], axis=0
            ),
            "draw_indices": indices,
            "draws": len(indices),
            "seed": predictive_seed,
        },
        "rng": {
            "sampler_algorithm": "MT19937",
            "sampler_seed": 123,
            "initial_state": initial_state,
            "final_state": _rng_state(sampler_rng),
            "initialization": {"algorithm": "PCG64", "seed": 222},
            "predictive": {"algorithm": "PCG64", "seed": predictive_seed},
        },
        "density_convention": {
            "sampler_target": "Full normalized Gamma log likelihood in unit-prior CDF coordinates",
            "physical_prior": "Normalized independent physical-coordinate prior density",
            "physical_log_posterior": "Log likelihood plus log prior; unnormalized posterior density, with evidence not computed",
            "coordinate_jacobian": "The inverse-prior-CDF Jacobian cancels the normalized physical prior in the unit-cube target",
        },
        "sampling": {
            "algorithm": "emcee.StretchMove",
            "sampler_version": "3.1.6",
            "coordinates": "unit_prior_cdf",
            "warmup_steps": 20,
            "sample_steps": steps,
            "walkers": walkers,
            "thin_by": 1,
            "retained_draws": steps * walkers,
            "total_draws": (20 + steps) * walkers,
            "free_parameters": 1,
            "frequency_bins": len(frequency),
            "stored_parameter_cells": steps * walkers * 4,
            "total_parameter_cells": (20 + steps) * walkers * 4,
            "likelihood_bin_work": (20 + steps) * walkers * len(frequency),
            "warmup_stored": False,
        },
        "warnings": ["Recorded posterior warning"],
    }
    request = {
        "fit_name": parent_fit["name"],
        "expected_fit_id": parent_fit["result_id"],
        "output_name": "posterior",
        "priors": deepcopy(math_result["priors"]),
        "walkers": walkers,
        "warmup_steps": 20,
        "sample_steps": steps,
        "seed": 123,
        "predictive_draws": 32,
    }
    return math_result, request


def _make_posterior_state(
    loaded_state, *, norm="leahy", prior_upper_scale=2.0, fortran_order=False
):
    state = _make_fitted_state(loaded_state, norm=norm)
    fit = state.get_analysis_result("fit")
    math_result, request = _independent_math(fit, prior_upper_scale=prior_upper_scale)
    if fortran_order:
        math_result["chain"] = np.asfortranarray(math_result["chain"])
    record = build_psd_posterior_record(
        name="posterior",
        backend_session_id=state.session_id,
        parent_fit=deepcopy(fit),
        request_dict=request,
        math_result=math_result,
    )
    assert state.publish_psd_posterior_if_parents_current(
        "posterior",
        record,
        "fit",
        fit["result_id"],
        "parent",
        fit["parent"]["result_id"],
        state.session_id,
    )
    return state


@pytest.fixture()
def posterior_state(loaded_state):
    return _make_posterior_state(loaded_state)


def _export(state, destination, format_name, expected_id=None):
    record = state.get_analysis_result("posterior")
    return IOUtilityService(state).export_object(
        "analysis_result",
        "posterior",
        format_name,
        str(destination),
        make_grant(destination, "write"),
        expected_result_id=record["result_id"] if expected_id is None else expected_id,
    )


def _renderer(record):
    view = psd_posterior_projection(record)
    assert "chain" not in view
    assert view["schema"] == "stingray-explorer.psd-posterior-view.v1"
    return {
        "PSD Posterior": {
            "result": view,
            "resultInputs": deepcopy(view["settings"]["requested"]),
            "resultIdentity": {
                "resultId": view["result_id"],
                "backendSessionId": view["backend_session_id"],
                "backendGeneration": None,
                "completedAt": view["created_at"],
            },
            "warnings": list(view["warnings"]),
            "stale": False,
        }
    }


@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
@pytest.mark.parametrize(
    "norm,expected_unit",
    [
        ("leahy", u.dimensionless_unscaled),
        ("none", u.ct**2),
        ("frac", u.Hz**-1),
        ("abs", (u.ct / u.s) ** 2 / u.Hz),
    ],
)
def test_full_posterior_samples_export_exact_values_and_metadata(
    loaded_state, tmp_path, format_name, norm, expected_unit
):
    state = _make_posterior_state(loaded_state, norm=norm)
    original = deepcopy(state.get_analysis_result("posterior"))
    destination = tmp_path / f"posterior-{norm}.{format_name}"
    exported = _export(state, destination, format_name)
    assert exported["success"], exported
    assert exported["data"]["verified"]
    assert exported["data"]["verification"]["semantic_round_trip"]
    assert exported["data"]["result_id"] == original["result_id"]
    table, metadata = _read_independently(destination, format_name)
    steps, walkers, _ = original["chain"].shape
    assert table.colnames == [
        "step",
        "walker",
        "param_noise",
        "log_likelihood",
        "log_prior",
        "log_posterior",
    ]
    np.testing.assert_array_equal(table["step"], np.repeat(np.arange(steps), walkers))
    np.testing.assert_array_equal(table["walker"], np.tile(np.arange(walkers), steps))
    np.testing.assert_array_equal(
        table["param_noise"], original["chain"][:, :, 0].ravel()
    )
    assert (table["param_noise"].unit or u.dimensionless_unscaled) == expected_unit
    for name in ("log_likelihood", "log_prior", "log_posterior"):
        np.testing.assert_array_equal(table[name], original[name].ravel())
        assert table[name].unit in (None, u.dimensionless_unscaled)
    payload = metadata["psd_posterior"]
    expected = {
        key: _plain(value)
        for key, value in original.items()
        if key not in {"chain", "log_likelihood", "log_prior", "log_posterior"}
    }
    assert payload == expected
    assert metadata["result_identity"]["result_id"] == original["result_id"]
    assert payload["parent_fit"]["result_id"] != payload["source_spectrum"]["result_id"]
    assert "Recorded parent warning" in payload["warnings"]
    assert "Recorded fit warning" in payload["warnings"]
    assert "Recorded posterior warning" in payload["warnings"]
    # Independent physical-density oracle also catches wrong column ordering.
    expected_likelihood = np.sum(
        gamma.logpdf(
            original["power"][None, :],
            original["m"],
            scale=np.asarray(table["param_noise"])[:, None] / original["m"],
        ),
        axis=-1,
    )
    np.testing.assert_allclose(
        table["log_likelihood"], expected_likelihood, rtol=1e-12, atol=1e-12
    )
    _assert_exact_tree(state.get_analysis_result("posterior"), original)


@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_read_only_project_reopen_preserves_full_chain_and_bounded_view(
    posterior_state, tmp_path, monkeypatch, format_name
):
    original = deepcopy(posterior_state.get_analysis_result("posterior"))
    renderer = _renderer(original)
    view = renderer["PSD Posterior"]["result"]
    assert (
        len(view["posterior_samples"])
        < original["chain"].shape[0] * original["chain"].shape[1]
    )
    assert len(view["traces"]["steps"]) < original["chain"].shape[0]
    project = tmp_path / "posterior.srproj"
    saved = ProjectService(posterior_state).save(
        str(project),
        make_grant(project, "write"),
        renderer,
        {
            "version": 1,
            "fields": {"posterior:prior": "unfinished."},
            "path": "/modeling/mcmc",
        },
    )
    assert saved["success"], saved
    # Reopening must deserialize numerical products, never repeat sampling.
    from services import psd_posterior_math

    def forbidden_sampling(*args, **kwargs):
        raise AssertionError("A saved posterior must not be sampled on reopen")

    monkeypatch.setattr(psd_posterior_math, "sample_psd_posterior", forbidden_sampling)
    restored = StateManager()
    reopened = ProjectService(restored).reopen(
        str(project), make_grant(project, "read")
    )
    assert reopened["success"], reopened
    assert reopened["data"]["renderer"] == renderer
    assert reopened["data"]["workspace"]["fields"]["posterior:prior"] == "unfinished."
    _assert_exact_tree(restored.get_analysis_result("posterior"), original)
    assert (
        kind_of("analysis_results", restored.get_analysis_result("posterior")).key
        == "psd_posterior"
    )
    destination = tmp_path / f"restored.{format_name}"
    exported = _export(restored, destination, format_name)
    assert exported["success"], exported
    table, metadata = _read_independently(destination, format_name)
    np.testing.assert_array_equal(
        table["param_noise"], original["chain"][:, :, 0].ravel()
    )
    assert metadata["psd_posterior"]["diagnostics"]["status"] == "insufficient"
    assert metadata["psd_posterior"]["diagnostics"]["reliable"] is False


def test_explicit_prior_can_extend_original_optimizer_bounds(loaded_state):
    state = _make_posterior_state(loaded_state, prior_upper_scale=500)
    record = state.get_analysis_result("posterior")
    assert np.max(record["chain"][:, :, 0]) > record["parameters"][0]["upper"]
    assert validate_psd_posterior(record) is record


@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_export_row_order_uses_scientific_axes_for_fortran_storage(
    loaded_state, tmp_path, format_name
):
    state = _make_posterior_state(loaded_state, fortran_order=True)
    record = state.get_analysis_result("posterior")
    assert record["chain"].flags.f_contiguous
    assert not record["chain"].flags.c_contiguous
    destination = tmp_path / f"fortran.{format_name}"
    exported = _export(state, destination, format_name)
    assert exported["success"], exported
    table, _ = _read_independently(destination, format_name)
    expected = [
        record["chain"][step, walker, 0]
        for step in range(record["chain"].shape[0])
        for walker in range(record["chain"].shape[1])
    ]
    np.testing.assert_array_equal(table["param_noise"], expected)
    np.testing.assert_array_equal(
        table["log_likelihood"], record["log_likelihood"].ravel()
    )


def test_posterior_copy_is_detached_and_requires_immutable_identity(posterior_state):
    original = posterior_state.get_analysis_result("posterior")
    copied = posterior_state.copy_psd_posterior("posterior", original["result_id"])
    copied["chain"][0, 0, 0] = -999
    copied["priors"]["noise"]["lower"] = -999
    assert original["chain"][0, 0, 0] > 0
    assert original["priors"]["noise"]["lower"] > 0
    with pytest.raises(ValueError):
        posterior_state.copy_psd_posterior("posterior", "obsolete-id")


def test_missing_or_stale_posterior_export_ids_never_publish(posterior_state, tmp_path):
    destination = tmp_path / "stale.json"
    response = _export(posterior_state, destination, "json", expected_id="obsolete-id")
    assert not response["success"], response
    assert not destination.exists()
    missing = IOUtilityService(posterior_state).export_object(
        "analysis_result",
        "posterior",
        "json",
        str(destination),
        make_grant(destination, "write"),
    )
    assert not missing["success"], missing
    assert not destination.exists()


def test_posterior_export_never_overwrites_existing_scientific_file(
    posterior_state, tmp_path
):
    destination = tmp_path / "existing.fits"
    destination.write_bytes(b"Original observation")
    response = _export(posterior_state, destination, "fits")
    assert not response["success"], response
    assert destination.read_bytes() == b"Original observation"
    assert not list(tmp_path.glob(".stingray-export-*"))


def test_generic_registration_cannot_overwrite_posterior(posterior_state):
    original = deepcopy(posterior_state.get_analysis_result("posterior"))
    before = posterior_state.workspace_status()
    with pytest.raises(ValueError):
        posterior_state.add_analysis_result("posterior", {"answer": [42]})
    assert posterior_state.workspace_status() == before
    _assert_exact_tree(posterior_state.get_analysis_result("posterior"), original)


def test_stale_posterior_selection_cannot_export_generic_replacement(
    posterior_state, tmp_path
):
    identity = posterior_state.get_analysis_result("posterior")["result_id"]
    assert posterior_state.remove_analysis_result("posterior")
    posterior_state.add_analysis_result("posterior", {"answer": [42]})
    before = posterior_state.workspace_status()
    destination = tmp_path / "wrong-kind.ecsv"
    response = _export(posterior_state, destination, "ecsv", expected_id=identity)
    assert not response["success"], response
    assert not destination.exists()
    assert posterior_state.workspace_status() == before


@pytest.mark.parametrize("parent_change", ["fit", "spectrum", "session"])
def test_posterior_publication_rechecks_both_parents_and_session(
    posterior_state, parent_change
):
    fit = posterior_state.get_analysis_result("fit")
    math_result, request = _independent_math(fit)
    request["output_name"] = "late"
    record = build_psd_posterior_record(
        name="late",
        backend_session_id=posterior_state.session_id,
        parent_fit=deepcopy(fit),
        request_dict=request,
        math_result=math_result,
    )
    fit_id = fit["result_id"]
    spectrum_id = fit["parent"]["result_id"]
    session = posterior_state.session_id
    if parent_change == "fit":
        posterior_state.remove_analysis_result("fit")
        posterior_state.add_analysis_result("fit", {"answer": [42]})
    elif parent_change == "spectrum":
        replacement = deepcopy(posterior_state.get_spectrum_data("parent"))
        replacement.result_identity["result_id"] = "replacement-parent"
        posterior_state.add_spectrum_data("parent", replacement)
    else:
        session = "other-current-session"
    before = posterior_state.workspace_status()
    with pytest.raises(ValueError):
        posterior_state.publish_psd_posterior_if_parents_current(
            "late", record, "fit", fit_id, "parent", spectrum_id, session
        )
    assert posterior_state.workspace_status() == before
    assert not posterior_state.has_analysis_result("late")


CORRUPTIONS = (
    "future_schema",
    "missing_identity",
    "chain_shape",
    "density",
    "posterior_sum",
    "prior_support",
    "summary",
    "reliable_qualified",
    "reliable_constant_chain",
    "reliable_zero_acceptance",
    "reliable_stuck_walkers",
    "reliable_unstable_autocorrelation",
    "coherent_fabricated_autocorrelation",
    "predictive_order",
    "coherently_forged_predictive_bands",
    "predictive_seed",
    "nonfinite_metadata",
    "callable_metadata",
)


def _claim_adequate(record):
    steps, walkers, _ = record["chain"].shape
    record["diagnostics"].update(status="adequate", reliable=True)
    error = record["summaries"][0]["sd"] / np.sqrt(steps * walkers)
    record["summaries"][0]["mcse_mean"] = error
    record["diagnostics"]["per_parameter"][0].update(
        autocorrelation_time=1.0,
        effective_sample_size=steps * walkers,
        mcse_mean=error,
        steps_per_tau=float(steps),
        autocorrelation_stable=True,
        stuck_walker_fraction=0.0,
    )


def _corrupt(record, change):
    if change == "future_schema":
        record["schema"] = "stingray-explorer.psd-posterior.v999"
    elif change == "missing_identity":
        record["result_id"] = None
    elif change == "chain_shape":
        record["chain"] = record["chain"][:, :, :0]
    elif change == "density":
        record["log_likelihood"][0, 0] += 1
        record["log_posterior"][0, 0] += 1
    elif change == "posterior_sum":
        record["log_posterior"][0, 0] += 1
    elif change == "prior_support":
        record["priors"]["noise"]["lower"] = float(np.max(record["chain"]))
    elif change == "summary":
        record["summaries"][0]["q50"] += 1
    elif change == "reliable_qualified":
        record["diagnostics"]["reliable"] = True
    elif change == "reliable_constant_chain":
        value = record["parameters"][0]["value"]
        record["chain"].fill(value)
        observed = np.asarray(record["power"])
        likelihood = float(
            np.sum(gamma.logpdf(observed, record["m"], scale=value / record["m"]))
        )
        prior = record["priors"]["noise"]
        log_prior = -np.log(value) - np.log(np.log(prior["upper"] / prior["lower"]))
        record["log_likelihood"].fill(likelihood)
        record["log_prior"].fill(log_prior)
        record["log_posterior"].fill(likelihood + log_prior)
        record["summaries"][0].update(
            {
                "mean": value,
                "sd": 0.0,
                "mcse_mean": 0.0,
                **{name: value for name in ("q025", "q16", "q50", "q84", "q975")},
            }
        )
        _claim_adequate(record)
        record["predictive"]["mean_model_quantiles"].fill(value)
    elif change in {
        "reliable_zero_acceptance",
        "reliable_stuck_walkers",
        "reliable_unstable_autocorrelation",
    }:
        _claim_adequate(record)
        if change == "reliable_zero_acceptance":
            record["diagnostics"]["acceptance_fraction"] = [0.0] * record[
                "chain"
            ].shape[1]
        elif change == "reliable_stuck_walkers":
            record["diagnostics"]["per_parameter"][0]["stuck_walker_fraction"] = 1.0
        else:
            record["diagnostics"]["per_parameter"][0]["autocorrelation_stable"] = False
    elif change == "coherent_fabricated_autocorrelation":
        _claim_adequate(record)
        # Every walker is strongly serially correlated in this deterministic
        # fixture. The forged fields obey all mutual arithmetic relationships,
        # so an "adequate" claim must be checked against the actual chain.
        steps, walkers, _ = record["chain"].shape
        tau = 0.1
        effective = steps * walkers / tau
        error = record["summaries"][0]["sd"] / np.sqrt(effective)
        record["summaries"][0]["mcse_mean"] = error
        record["diagnostics"]["per_parameter"][0].update(
            autocorrelation_time=tau,
            effective_sample_size=effective,
            mcse_mean=error,
            steps_per_tau=steps / tau,
            autocorrelation_stable=True,
            stuck_walker_fraction=0.0,
        )
    elif change == "predictive_order":
        record["predictive"]["mean_model_quantiles"][0, 0] = (
            record["predictive"]["mean_model_quantiles"][-1, 0] * 2
        )
    elif change == "predictive_seed":
        record["predictive"]["seed"] += 1
    elif change == "coherently_forged_predictive_bands":
        for key in ("mean_model_quantiles", "observed_power_quantiles"):
            record["predictive"][key] *= 2
    elif change == "nonfinite_metadata":
        record["extra"] = {"hidden": float("nan")}
    elif change == "callable_metadata":
        record["extra"] = {"hidden": lambda: 42}
    else:
        raise AssertionError(change)


@pytest.mark.parametrize("change", CORRUPTIONS)
def test_inconsistent_posterior_cannot_fall_back_to_generic_table(
    posterior_state, change
):
    record = deepcopy(posterior_state.get_analysis_result("posterior"))
    _corrupt(record, change)
    before = posterior_state.workspace_status()
    with pytest.raises((ValueError, TypeError)):
        validate_psd_posterior(record)
    with pytest.raises((ValueError, TypeError)):
        posterior_state.add_analysis_result("invalid", record)
    assert posterior_state.workspace_status() == before
    assert not posterior_state.has_analysis_result("invalid")


@pytest.mark.parametrize(
    "change",
    [
        "wrapper_id",
        "wrapper_session",
        "future_view",
        "preview_sample",
        "summary",
        "diagnostics",
    ],
)
def test_checksum_valid_renderer_only_corruption_rejects_atomically(
    posterior_state, tmp_path, change
):
    record = posterior_state.get_analysis_result("posterior")
    renderer = _renderer(record)
    project = tmp_path / "original.srproj"
    saved = ProjectService(posterior_state).save(
        str(project), make_grant(project, "write"), renderer
    )
    assert saved["success"], saved
    wrapper = renderer["PSD Posterior"]
    view = wrapper["result"]
    if change == "wrapper_id":
        wrapper["resultIdentity"]["resultId"] = "different-result"
    elif change == "wrapper_session":
        wrapper["resultIdentity"]["backendSessionId"] = "different-session"
    elif change == "future_view":
        view["schema"] = "stingray-explorer.psd-posterior-view.v999"
    elif change == "preview_sample":
        # Still positive and in bounds: source/projection comparison must catch it.
        view["posterior_samples"][0][0] *= 1.001
    elif change == "summary":
        view["summaries"][0]["mean"] += 0.001
    else:
        view["diagnostics"]["reliable"] = True
    corrupt = tmp_path / "corrupt.srproj"
    with zipfile.ZipFile(project) as archive, zipfile.ZipFile(corrupt, "w") as output:
        for name in archive.namelist():
            data = archive.read(name)
            if name == "manifest.json":
                manifest = json.loads(data)
                manifest["renderer"] = encode(renderer)
                data = json.dumps(manifest, allow_nan=False).encode()
            output.writestr(name, data)
    with zipfile.ZipFile(corrupt) as archive:
        verify(archive)
    target = StateManager()
    target.add_analysis_result("existing", {"answer": [42]})
    before = target.workspace_status()
    response = ProjectService(target).reopen(str(corrupt), make_grant(corrupt, "read"))
    assert not response["success"], response
    assert target.workspace_status() == before
    assert target.list_analysis_result_names() == ["existing"]
    assert not target.list_spectrum_names()


def test_posterior_metadata_budget_precedes_table_allocation(
    posterior_state, monkeypatch
):
    record = deepcopy(posterior_state.get_analysis_result("posterior"))
    monkeypatch.setattr(posterior_products, "MAX_POSTERIOR_METADATA_BYTES", 256)

    def forbidden_table(*args, **kwargs):
        raise AssertionError("Metadata must be checked before allocating a table")

    monkeypatch.setattr(posterior_products, "Table", forbidden_table)
    with pytest.raises(ValueError, match="metadata|limit|budget"):
        posterior_table(record)


def test_bounded_renderer_view_is_not_a_full_scientific_product(posterior_state):
    view = psd_posterior_projection(posterior_state.get_analysis_result("posterior"))
    before = posterior_state.workspace_status()
    with pytest.raises((ValueError, TypeError)):
        posterior_state.add_analysis_result("view-only", view)
    assert posterior_state.workspace_status() == before
    assert not posterior_state.has_analysis_result("view-only")


def test_historical_view_keeps_reported_diagnostics_but_marks_them_unverified(
    posterior_state, tmp_path
):
    renderer = _renderer(posterior_state.get_analysis_result("posterior"))
    assert (
        renderer["PSD Posterior"]["result"]["display"][
            "full_chain_diagnostics_verified"
        ]
        is True
    )
    original_diagnostics = deepcopy(renderer["PSD Posterior"]["result"]["diagnostics"])
    assert posterior_state.remove_analysis_result("posterior")
    project = tmp_path / "historical-valid.srproj"
    saved = ProjectService(posterior_state).save(
        str(project), make_grant(project, "write"), renderer
    )
    assert saved["success"], saved
    restored = StateManager()
    opened = ProjectService(restored).reopen(str(project), make_grant(project, "read"))
    assert opened["success"], opened
    view = opened["data"]["renderer"]["PSD Posterior"]["result"]
    assert view["display"]["full_chain_diagnostics_verified"] is False
    assert view["diagnostics"] == original_diagnostics
    assert restored.get_analysis_result("posterior") is None


@pytest.mark.parametrize(
    "change", ["summaries_none", "diagnostic_rows_none", "trace_outside_prior"]
)
def test_historic_view_without_full_product_still_rejects_malformed_metadata(
    posterior_state, tmp_path, change
):
    renderer = _renderer(posterior_state.get_analysis_result("posterior"))
    assert posterior_state.remove_analysis_result("posterior")
    original = tmp_path / "historical.srproj"
    saved = ProjectService(posterior_state).save(
        str(original), make_grant(original, "write"), renderer
    )
    assert saved["success"], saved
    view = renderer["PSD Posterior"]["result"]
    if change == "summaries_none":
        view["summaries"] = None
    elif change == "diagnostic_rows_none":
        view["diagnostics"]["per_parameter"] = None
    else:
        view["traces"]["values"][0][0][0] = view["priors"]["noise"]["upper"] * 2
    corrupt = tmp_path / "corrupt-historical.srproj"
    with zipfile.ZipFile(original) as archive, zipfile.ZipFile(corrupt, "w") as output:
        for name in archive.namelist():
            data = archive.read(name)
            if name == "manifest.json":
                manifest = json.loads(data)
                manifest["renderer"] = encode(renderer)
                data = json.dumps(manifest, allow_nan=False).encode()
            output.writestr(name, data)
    with zipfile.ZipFile(corrupt) as archive:
        verify(archive)
    target = StateManager()
    target.add_analysis_result("existing", {"answer": [42]})
    before = target.workspace_status()
    result = ProjectService(target).reopen(str(corrupt), make_grant(corrupt, "read"))
    assert not result["success"], result
    assert target.workspace_status() == before
    assert target.list_analysis_result_names() == ["existing"]


def test_component_sampling_seven_free_parameters_and_export(loaded_state, tmp_path):
    from services.modeling_service import ModelingService
    from services.posterior_service import PosteriorService
    from services.spectrum_service import SpectrumService
    from tests.test_modeling_service import body as fit_request
    from tests.test_posterior_service import body as sample_request
    from tests.test_psd_components import parameters, oracle, truth

    response = SpectrumService(loaded_state).create_averaged_power_spectrum(
        "ev1", 0.0625, 8, norm="frac", output_name="parent"
    )
    assert response["success"], response
    model = "components_bend_2"
    params = parameters(model)
    free = {
        "noise",
        "bend_frequency",
        "steepening",
        "lorentzian_frequency",
        "lorentzian_fwhm",
        "lorentzian_2_frequency",
        "lorentzian_2_fwhm",
    }
    for key, row in params.items():
        row["fixed"] = key not in free
    fit = ModelingService(loaded_state).fit(
        fit_request(loaded_state, model=model, parameters=params, max_freq=8.0)
    )
    assert fit["success"], fit
    priors = {key: dict(kind="uniform", lower=0.01, upper=10.0) for key in sorted(free)}
    sampler = PosteriorService(loaded_state)
    request = sample_request(loaded_state, walkers=16, priors=priors)
    sampled = sampler.sample(request)
    assert sampled["success"], sampled
    record = loaded_state.get_analysis_result("posterior")
    project = tmp_path / "posterior.srproj"
    saved = ProjectService(loaded_state).save(
        str(project), make_grant(project, "write"), {}
    )
    assert saved["success"], saved
    restored = StateManager()
    opened = ProjectService(restored).reopen(str(project), make_grant(project, "read"))
    assert opened["success"], opened
    np.testing.assert_array_equal(
        restored.get_analysis_result("posterior")["chain"], record["chain"]
    )
    path = tmp_path / "chain.ecsv"
    exported = _export(restored, path, "ecsv")
    assert exported["success"], exported
    table, metadata = _read_independently(path, "ecsv")
    assert metadata["psd_posterior"]["model"] == model
    assert len(table) == 640
    for i, key in enumerate(record["parameter_order"]):
        col = table["param_" + key]
        np.testing.assert_array_equal(col, record["chain"][:, :, i].ravel())
        if key == "steepening":
            assert col.unit is None or col.unit == u.dimensionless_unscaled
        else:
            assert col.unit == (u.Hz**-1 if key == "noise" else u.Hz)
    for row in table:
        values = {**truth(model), **{key: row["param_" + key] for key in free}}
        mean = oracle(record["freq"], model, values)
        loglike = gamma.logpdf(
            record["power"], record["m"], scale=mean / record["m"]
        ).sum()
        assert row["log_likelihood"] == pytest.approx(loglike, rel=2e-13)
        assert row["log_prior"] == pytest.approx(-7 * np.log(9.99))


@pytest.mark.parametrize(
    "kind,fmt", [("truncated_normal", "fits"), ("truncated_cauchy", "json")]
)
def test_location_scale_project_chain_and_export(loaded_state, tmp_path, kind, fmt):
    from scipy.stats import norm, cauchy
    from services.posterior_service import PosteriorService
    from tests.test_posterior_service import body

    state = _make_fitted_state(loaded_state)
    center = state.get_analysis_result("fit")["parameters"][0]["value"]
    prior = dict(
        kind=kind, location=center, scale=center / 3, lower=center / 2, upper=3 * center
    )
    sampled = PosteriorService(state).sample(body(state, priors={"noise": prior}))
    assert sampled["success"], sampled
    project = tmp_path / "prior.srproj"
    saved = ProjectService(state).save(str(project), make_grant(project, "write"), {})
    assert saved["success"], saved
    restored = StateManager()
    opened = ProjectService(restored).reopen(str(project), make_grant(project, "read"))
    assert opened["success"], opened
    path = tmp_path / ("draws." + fmt)
    exported = _export(restored, path, fmt)
    assert exported["success"], exported
    table, metadata = _read_independently(path, fmt)
    assert metadata["psd_posterior"]["priors"]["noise"] == prior
    law = (norm if kind == "truncated_normal" else cauchy)(loc=center, scale=center / 3)
    expected = law.logpdf(table["param_noise"]) - np.log(
        law.cdf(3 * center) - law.cdf(center / 2)
    )
    np.testing.assert_allclose(table["log_prior"], expected, atol=2e-14)
    record = deepcopy(restored.get_analysis_result("posterior"))
    record["priors"]["noise"]["scale"] *= 1.1
    with pytest.raises(ValueError):
        validate_psd_posterior(record)
