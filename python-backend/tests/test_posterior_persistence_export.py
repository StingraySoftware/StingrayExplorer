"""Project and export checks on real RXTE PCA M82 posterior samples."""

from cProfile import Profile

from copy import deepcopy
from functools import lru_cache
import json
import warnings
import zipfile

import numpy as np
import pytest
from astropy import units as u
from scipy.stats import gamma
from stingray import AveragedPowerspectrum

from services import posterior_products
from services.io_utility_service import IOUtilityService
from services.posterior_products import (
    posterior_table,
    psd_posterior_projection,
    validate_psd_posterior,
)
from services.project_archive import verify
from services.project_service import ProjectService, encode
from services.result_registry import kind_of
from services.state_manager import StateManager
from tests.mission_rxte import reference_events
from tests.mission_session import grant as make_grant, grant_session as grant_session
from tests.test_psd_fit_persistence_export import (
    _assert_numeric_array_equal,
    _make_fitted_state,
    _observation,
    _read_independently,
    fit_power_for_scipy,
    loaded_state as loaded_state,
)
from tests.test_posterior_service import body as sample_request
from services.posterior_service import PosteriorService, compute_psd_posterior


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
        _assert_numeric_array_equal(actual, expected)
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


def reconstruct_export_metadata(metadata):
    """Independently sum declared binary64 metadata residuals in native precision."""
    restored = deepcopy(metadata)
    for entry in metadata.get("extended_precision", {}).get("metadata", []):
        *parents, field = entry["path"]
        target = restored
        for key in parents:
            target = target[key]
        value = np.asarray(target[field], dtype=np.longdouble)
        for residual in entry["residuals"]:
            value = value + np.asarray(residual, dtype=np.longdouble)
        target[field] = value.tolist() if value.ndim else value[()]
    return restored


@lru_cache(maxsize=4)
def _direct_export_parent(norm):
    """The aligned measured M82 spectrum and actual upstream warning list."""
    events = reference_events()
    with warnings.catch_warnings(record=True) as captured:
        warnings.simplefilter("always")
        curve = events.to_lc(dt=0.0625)
        direct = AveragedPowerspectrum.from_lightcurve(
            curve, segment_size=8, norm=norm, silent=True
        )
    return direct, list(dict.fromkeys(str(item.message) for item in captured))


def _make_posterior_state(
    loaded_state, *, norm="leahy", prior_upper_scale=2.0, fortran_order=False
):
    state = _make_fitted_state(
        loaded_state,
        norm=norm,
        fit_upper_scale=1.1 if prior_upper_scale > 100 else 100.0,
    )
    fit = state.get_analysis_result("fit")
    noise = fit["parameters"][0]["value"]
    lower, upper = noise / 2, noise * prior_upper_scale
    prior = dict(kind="log_uniform", lower=lower, upper=upper)
    request = sample_request(
        state,
        priors={"noise": prior},
        walkers=4,
        sample_steps=300,
        warmup_steps=20,
        predictive_draws=32,
        seed=123,
    )
    result = PosteriorService(state).sample(request)
    assert result["success"], result["message"]
    record = state.get_analysis_result("posterior")
    if fortran_order:
        record["chain"] = np.asfortranarray(record["chain"])
    values = record["chain"][:, :, 0]
    assert values.shape == (300, 4)
    averages = fit["m"]
    ll = gamma.logpdf(
        fit_power_for_scipy(fit)[None, None, :], averages, scale=values[:, :, None] / averages
    ).sum(axis=-1)
    lp = -np.log(values) - np.log(np.log(upper / lower))
    for key, expected in (
        ("log_likelihood", ll),
        ("log_prior", lp),
        ("log_posterior", ll + lp),
    ):
        np.testing.assert_allclose(record[key], expected, atol=1e-12, rtol=1e-12)
    summary = record["summaries"][0]
    np.testing.assert_allclose(
        [summary[k] for k in ("q025", "q16", "q50", "q84", "q975")],
        np.quantile(values, [0.025, 0.16, 0.5, 0.84, 0.975]),
        rtol=1e-13,
    )
    # Replay the product's conditional draws from the real chain. These
    # are derived posterior predictions, never observational inputs.
    predictive = record["predictive"]
    rng = np.random.default_rng(predictive["seed"])
    indices = rng.integers(0, values.size, size=32, dtype=np.int64)
    np.testing.assert_array_equal(predictive["draw_indices"], indices)
    centers = np.repeat(values.ravel()[indices, None], len(fit["freq"]), axis=1)
    draws = rng.gamma(averages, centers / averages)
    for field, curve in (
        ("mean_model_quantiles", centers),
        ("observed_power_quantiles", draws),
    ):
        np.testing.assert_allclose(
            predictive[field],
            np.quantile(curve, predictive["levels"], axis=0),
            rtol=1e-12,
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
    grant_session, tmp_path, format_name, norm, expected_unit
):
    grant_session.submit(
        _full_posterior_samples_export_exact_values_and_metadata,
        tmp_path,
        format_name,
        norm,
        expected_unit,
    ).result()


def _full_posterior_samples_export_exact_values_and_metadata(
    tmp_path, format_name, norm, expected_unit
):
    loaded_state = _observation()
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
    payload = reconstruct_export_metadata(metadata)["psd_posterior"]
    expected = {
        key: _plain(value)
        for key, value in original.items()
        if key not in {"chain", "log_likelihood", "log_prior", "log_posterior"}
    }
    assert payload == expected
    assert metadata["result_identity"]["result_id"] == original["result_id"]
    assert payload["parent_fit"]["result_id"] != payload["source_spectrum"]["result_id"]
    fit = state.get_analysis_result("fit")
    if fit.get("power_evaluation_encoding") is not None:
        assert any(
            row["path"] == ["psd_posterior", "power"]
            for row in metadata["extended_precision"]["metadata"]
        )
        np.testing.assert_array_equal(np.asarray(payload["power"], dtype=np.longdouble), original["power"])
    parent = state.get_spectrum_data("parent")
    direct, expected_warnings = _direct_export_parent(norm)
    assert parent.m == direct.m == 12
    assert parent.norm == direct.norm == norm
    for field in ("freq", "power", "power_err", "gti"):
        np.testing.assert_array_equal(getattr(parent, field), getattr(direct, field))
    assert parent.result_identity["warnings"] == expected_warnings
    assert fit["input_snapshot"]["parent_identity"]["warnings"] == expected_warnings
    assert set(expected_warnings) <= set(fit["warnings"])
    assert payload["input_snapshot"]["fit_identity"]["warnings"] == fit["warnings"]
    assert set(fit["warnings"]).issubset(payload["warnings"])
    assert any("conditional" in msg for msg in payload["warnings"])
    # Independent physical-density oracle also catches wrong column ordering.
    expected_likelihood = np.sum(
        gamma.logpdf(
            fit_power_for_scipy(fit)[None, :],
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
    grant_session, tmp_path, format_name
):
    grant_session.submit(
        _read_only_project_reopen_preserves_full_chain_and_bounded_view,
        tmp_path,
        format_name,
    ).result()


def test_fractional_native_posterior_preserves_power_and_exact_export_metadata(grant_session, tmp_path):
    grant_session.submit(_fractional_native_posterior_preserves_power_and_exact_export_metadata, tmp_path).result()


def _fractional_native_posterior_preserves_power_and_exact_export_metadata(tmp_path):
    from services.posterior_products import validate_posterior_fit_input

    state = _make_posterior_state(_observation(), norm="frac")
    fit = state.get_analysis_result("fit")
    parent = state.get_spectrum_data("parent")
    original = state.get_analysis_result("posterior")
    indices = fit["input_snapshot"]["frequency_indices"]
    _assert_numeric_array_equal(fit["power"], parent.power[indices])
    _assert_numeric_array_equal(original["power"], fit["power"])
    encoding = fit.get("power_evaluation_encoding")
    assert original["settings"]["effective"].get("power_evaluation_encoding") == encoding
    renderer = _renderer(original)
    project = tmp_path / "fractional-posterior.srproj"
    saved = ProjectService(state).save(str(project), make_grant(project, "write"), renderer)
    assert saved["success"], saved
    target = StateManager()
    reopened = ProjectService(target).reopen(str(project), make_grant(project, "read"))
    assert reopened["success"], reopened
    assert reopened["data"]["renderer"] == renderer
    restored = target.get_analysis_result("posterior")
    _assert_exact_tree(restored, original)
    validate_posterior_fit_input(restored, target.get_analysis_result("fit"))
    path = tmp_path / "fractional-posterior.ecsv"
    receipt = _export(target, path, "ecsv")
    assert receipt["success"], receipt
    table, metadata = _read_independently(path, "ecsv")
    assert len(table) == original["chain"].shape[0] * original["chain"].shape[1]
    payload = reconstruct_export_metadata(metadata)["psd_posterior"]
    np.testing.assert_array_equal(np.asarray(payload["power"], dtype=original["power"].dtype), original["power"])
    if encoding is not None:
        assert any(entry["path"] == ["psd_posterior", "power"] for entry in metadata["extended_precision"]["metadata"])
        assert payload["settings"]["effective"]["power_evaluation_encoding"] == encoding
        damaged = deepcopy(restored)
        damaged["power"][0] = np.nextafter(damaged["power"][0], np.longdouble(np.inf))
        with pytest.raises(ValueError):
            validate_posterior_fit_input(damaged, target.get_analysis_result("fit"))


def _read_only_project_reopen_preserves_full_chain_and_bounded_view(
    tmp_path, format_name
):
    posterior_state = _make_posterior_state(_observation())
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

    restored = StateManager()
    with Profile() as profile:
        reopened = ProjectService(restored).reopen(
            str(project), make_grant(project, "read")
        )
    calls = {stat.code for stat in profile.getstats()}
    assert psd_posterior_math.sample_psd_posterior.__code__ not in calls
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
    grant_session, tmp_path, format_name
):
    grant_session.submit(
        _export_row_order_uses_scientific_axes_for_fortran_storage,
        tmp_path,
        format_name,
    ).result()


def _export_row_order_uses_scientific_axes_for_fortran_storage(tmp_path, format_name):
    loaded_state = _observation()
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
    other = original["chain"][-1, -1, 0]
    copied["chain"][0, 0, 0] = other
    copied["priors"]["noise"]["lower"] = other
    assert original["chain"][0, 0, 0] != other
    assert original["priors"]["noise"]["lower"] != other
    with pytest.raises(ValueError):
        posterior_state.copy_psd_posterior(
            "posterior", original["parent_fit"]["result_id"]
        )


def test_missing_or_stale_posterior_export_ids_never_publish(grant_session, tmp_path):
    grant_session.submit(
        _missing_or_stale_posterior_export_ids_never_publish, tmp_path
    ).result()


def _missing_or_stale_posterior_export_ids_never_publish(tmp_path):
    posterior_state = _make_posterior_state(_observation())
    destination = tmp_path / "stale.json"
    response = _export(
        posterior_state,
        destination,
        "json",
        expected_id=posterior_state.get_analysis_result("fit")["result_id"],
    )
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
    grant_session, tmp_path
):
    grant_session.submit(
        _posterior_export_never_overwrites_existing_scientific_file, tmp_path
    ).result()


def _posterior_export_never_overwrites_existing_scientific_file(tmp_path):
    posterior_state = _make_posterior_state(_observation())
    destination = tmp_path / "existing.fits"
    first = _export(posterior_state, destination, "fits")
    assert first["success"], first["message"]
    original = destination.read_bytes()
    response = _export(posterior_state, destination, "fits")
    assert not response["success"], response
    assert destination.read_bytes() == original
    assert not list(tmp_path.glob(".stingray-export-*"))


def test_generic_registration_cannot_overwrite_posterior(posterior_state):
    original = deepcopy(posterior_state.get_analysis_result("posterior"))
    before = posterior_state.workspace_status()
    with pytest.raises(ValueError):
        posterior_state.add_analysis_result(
            "posterior", {"power": original["power"].tolist()}
        )
    assert posterior_state.workspace_status() == before
    _assert_exact_tree(posterior_state.get_analysis_result("posterior"), original)


def test_stale_posterior_selection_cannot_export_generic_replacement(
    grant_session, tmp_path
):
    grant_session.submit(
        _stale_posterior_selection_cannot_export_generic_replacement, tmp_path
    ).result()


def _stale_posterior_selection_cannot_export_generic_replacement(tmp_path):
    posterior_state = _make_posterior_state(_observation())
    identity = posterior_state.get_analysis_result("posterior")["result_id"]
    assert posterior_state.remove_analysis_result("posterior")
    posterior_state.add_analysis_result(
        "posterior",
        {"power": posterior_state.get_analysis_result("fit")["power"].tolist()},
    )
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
    request = sample_request(posterior_state, output_name="late")
    payload = PosteriorService(posterior_state)._prepare(request)
    outcome = compute_psd_posterior(payload)
    assert outcome["success"], outcome["message"]
    record = outcome["record"]
    fit_id = fit["result_id"]
    spectrum_id = fit["parent"]["result_id"]
    session = posterior_state.session_id
    if parent_change == "fit":
        posterior_state.remove_analysis_result("fit")
        posterior_state.add_analysis_result("fit", {"power": fit["power"].tolist()})
    elif parent_change == "spectrum":
        from services.spectrum_service import SpectrumService

        assert posterior_state.remove_spectrum_data("parent")
        replacement = SpectrumService(posterior_state).create_averaged_power_spectrum(
            "ev1", 0.0625, 8, norm="leahy", output_name="parent"
        )
        assert (
            replacement["success"] and replacement["data"]["result_id"] != spectrum_id
        )
    else:
        session = StateManager().session_id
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
        value = float(record["chain"][0, 0, 0])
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
        # Mutually consistent forged fields must still be checked against the chain.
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
        record["extra"] = {"hidden": np.mean}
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
    grant_session, tmp_path, change
):
    grant_session.submit(
        _checksum_valid_renderer_only_corruption_rejects_atomically, tmp_path, change
    ).result()


def _checksum_valid_renderer_only_corruption_rejects_atomically(tmp_path, change):
    posterior_state = _make_posterior_state(_observation())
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
        wrapper["resultIdentity"]["resultId"] = record["parent_fit"]["result_id"]
    elif change == "wrapper_session":
        wrapper["resultIdentity"]["backendSessionId"] = StateManager().session_id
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
    target.add_analysis_result("existing", {"power": record["power"].tolist()})
    before = target.workspace_status()
    response = ProjectService(target).reopen(str(corrupt), make_grant(corrupt, "read"))
    assert not response["success"], response
    assert target.workspace_status() == before
    assert target.list_analysis_result_names() == ["existing"]
    assert not target.list_spectrum_names()


def test_posterior_metadata_budget_precedes_table_allocation(posterior_state):
    from tests.mission_rxte import reference_events

    record = deepcopy(posterior_state.get_analysis_result("posterior"))
    # Attach the actual high-resolution parent light curve as extra metadata
    # to cross the real pre-copy budget. Never modify production limits.
    curve = reference_events().to_lc(dt=1 / 16384)
    assert curve.counts.sum() == 3415
    record["extra"] = {"counts": curve.counts}
    with Profile() as profile:
        with pytest.raises(ValueError, match="32 MiB export limit"):
            posterior_table(record)
    assert posterior_products.Table.__init__.__code__ not in {
        s.code for s in profile.getstats()
    }


def test_bounded_renderer_view_is_not_a_full_scientific_product(posterior_state):
    view = psd_posterior_projection(posterior_state.get_analysis_result("posterior"))
    before = posterior_state.workspace_status()
    with pytest.raises((ValueError, TypeError)):
        posterior_state.add_analysis_result("view-only", view)
    assert posterior_state.workspace_status() == before
    assert not posterior_state.has_analysis_result("view-only")


def test_historical_view_keeps_reported_diagnostics_but_marks_them_unverified(
    grant_session, tmp_path
):
    grant_session.submit(
        _historical_view_keeps_reported_diagnostics_but_marks_them_unverified, tmp_path
    ).result()


def _historical_view_keeps_reported_diagnostics_but_marks_them_unverified(tmp_path):
    posterior_state = _make_posterior_state(_observation())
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
    grant_session, tmp_path, change
):
    grant_session.submit(
        _historic_view_without_full_product_still_rejects_malformed_metadata,
        tmp_path,
        change,
    ).result()


def _historic_view_without_full_product_still_rejects_malformed_metadata(
    tmp_path, change
):
    posterior_state = _make_posterior_state(_observation())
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
    target.add_analysis_result(
        "existing",
        {"power": posterior_state.get_analysis_result("fit")["power"].tolist()},
    )
    before = target.workspace_status()
    result = ProjectService(target).reopen(str(corrupt), make_grant(corrupt, "read"))
    assert not result["success"], result
    assert target.workspace_status() == before
    assert target.list_analysis_result_names() == ["existing"]


def test_component_sampling_seven_free_parameters_and_export(grant_session, tmp_path):
    grant_session.submit(
        _component_sampling_seven_free_parameters_and_export, tmp_path
    ).result()


def _component_sampling_seven_free_parameters_and_export(tmp_path):
    loaded_state = _observation()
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
    fitted = loaded_state.get_analysis_result("fit")
    parent = loaded_state.get_spectrum_data("parent")
    indices = fitted["input_snapshot"]["frequency_indices"]
    _assert_numeric_array_equal(fitted["power"], parent.power[indices])
    _assert_numeric_array_equal(record["power"], fitted["power"])
    encoding = fitted.get("power_evaluation_encoding")
    assert record["settings"]["effective"].get("power_evaluation_encoding") == encoding
    evaluated_power = fit_power_for_scipy(fitted)
    project = tmp_path / "posterior.srproj"
    saved = ProjectService(loaded_state).save(
        str(project), make_grant(project, "write"), {}
    )
    assert saved["success"], saved
    restored = StateManager()
    opened = ProjectService(restored).reopen(str(project), make_grant(project, "read"))
    assert opened["success"], opened
    restored_record = restored.get_analysis_result("posterior")
    np.testing.assert_array_equal(restored_record["chain"], record["chain"])
    _assert_numeric_array_equal(restored_record["power"], record["power"])
    path = tmp_path / "chain.ecsv"
    exported = _export(restored, path, "ecsv")
    assert exported["success"], exported
    table, metadata = _read_independently(path, "ecsv")
    assert metadata["psd_posterior"]["model"] == model
    payload = reconstruct_export_metadata(metadata)["psd_posterior"]
    np.testing.assert_array_equal(np.asarray(payload["power"], dtype=record["power"].dtype), record["power"])
    assert payload["settings"]["effective"].get("power_evaluation_encoding") == encoding
    if encoding is not None:
        assert any(entry["path"] == ["psd_posterior", "power"]
                   for entry in metadata["extended_precision"]["metadata"])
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
            evaluated_power, record["m"], scale=mean / record["m"]
        ).sum()
        assert row["log_likelihood"] == pytest.approx(loglike, rel=2e-13)
        assert row["log_prior"] == pytest.approx(-7 * np.log(9.99))


@pytest.mark.parametrize(
    "kind,fmt", [("truncated_normal", "fits"), ("truncated_cauchy", "json")]
)
def test_location_scale_project_chain_and_export(grant_session, tmp_path, kind, fmt):
    grant_session.submit(
        _location_scale_project_chain_and_export, tmp_path, kind, fmt
    ).result()


def _location_scale_project_chain_and_export(tmp_path, kind, fmt):
    loaded_state = _observation()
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
