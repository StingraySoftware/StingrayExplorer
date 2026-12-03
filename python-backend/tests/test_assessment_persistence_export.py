"""Independent PSD-assessment storage, project and full-trial export checks.

The shared parent fixture uses a real Poisson averaged PSD and real seeded
MCMC in the analytical constant-noise limit of the continuum preset. Storage
oracles below calculate likelihoods, tail counts and intervals independently;
neither a bounded renderer preview nor the production validator is an oracle.
"""

from copy import deepcopy
from functools import lru_cache
import json
import zipfile

from astropy import units as u
import numpy as np
import pytest
from scipy.optimize import brentq
from scipy.stats import binom, gamma

from services.io_utility_service import IOUtilityService
from services.modeling_service import ModelingService
from services.posterior_service import PosteriorService
from services.project_archive import verify
from services.project_service import ProjectService, decode, encode
from services.result_registry import kind_of
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.conftest import make_event_list
from tests.test_io_utility_service import TEST_SECRET, make_grant
from tests.test_psd_fit_persistence_export import _read_independently


@pytest.fixture(autouse=True)
def file_grant_secret(monkeypatch):
    # Public synthetic fixture value, not a read of host credentials or env.
    monkeypatch.setenv("STINGRAY_FILE_GRANT_SECRET", TEST_SECRET)


def _plain(value):
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, dict):
        return {name: _plain(child) for name, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(child) for child in value]
    return value


def _assert_exact_tree(actual, expected):
    if isinstance(expected, np.ndarray):
        array = np.asarray(actual)
        assert array.dtype == expected.dtype
        assert array.shape == expected.shape
        assert array.tobytes() == expected.tobytes()
    elif isinstance(expected, dict):
        assert actual.keys() == expected.keys()
        for name, child in expected.items():
            _assert_exact_tree(actual[name], child)
    elif isinstance(expected, (list, tuple)):
        assert len(actual) == len(expected)
        for received, original in zip(actual, expected):
            _assert_exact_tree(received, original)
    else:
        assert actual == expected


def _configured(value, lower, upper, *, fixed=False):
    return {
        "value": float(value),
        "lower": float(lower),
        "upper": float(upper),
        "fixed": fixed,
    }


@lru_cache(maxsize=1)
def _parent_template():
    """Real valid parents created once; every test receives detached copies."""
    state = StateManager()
    state.add_event_data("observation", make_event_list(11))
    created = SpectrumService(state).create_averaged_power_spectrum(
        "observation", 0.0625, 8, norm="leahy", output_name="parent"
    )
    assert created["success"], created
    spectrum = state.get_spectrum_data("parent")
    spectrum.result_identity["warnings"] = ["Recorded observation warning"]
    frequency = np.asarray(spectrum.freq[:17])
    power = np.asarray(spectrum.power[:17])
    noise = float(np.mean(power))
    continuum = {
        "noise": _configured(noise, noise / 2, noise * 2),
        "continuum_amplitude": _configured(0, 0, 0, fixed=True),
        "continuum_index": _configured(0, 0, 0, fixed=True),
    }
    common = {
        "name": "parent",
        "expected_result_id": spectrum.result_identity["result_id"],
        "min_freq": float(frequency[0]),
        "max_freq": float(frequency[-1]),
        "max_iterations": 1000,
        "starts": 1,
        "background": False,
    }
    fitted = ModelingService(state).fit(
        {
            **common,
            "output_name": "null",
            "model": "power_law_constant",
            "parameters": continuum,
        }
    )
    assert fitted["success"], fitted
    null_fit = state.get_analysis_result("null")
    null_fit["warnings"].append("Recorded continuum-fit warning")
    centroid = float(frequency[8])
    width = float(2 * (frequency[1] - frequency[0]))
    alternative = {
        **deepcopy(continuum),
        "lorentzian_amplitude": _configured(noise / 10, 0, noise * 50),
        "lorentzian_frequency": _configured(centroid, centroid, centroid, fixed=True),
        "lorentzian_fwhm": _configured(width, width, width, fixed=True),
    }
    fitted = ModelingService(state).fit(
        {
            **common,
            "output_name": "alternative",
            "model": "power_law_lorentzian_constant",
            "parameters": alternative,
        }
    )
    assert fitted["success"], fitted
    alternative_fit = state.get_analysis_result("alternative")
    alternative_fit["warnings"].append("Recorded alternative-fit warning")
    sampled = PosteriorService(state).sample(
        {
            "fit_name": "null",
            "expected_fit_id": null_fit["result_id"],
            "output_name": "posterior",
            "priors": {
                "noise": {
                    "kind": "log_uniform",
                    "lower": noise / 2,
                    "upper": noise * 2,
                }
            },
            "walkers": 8,
            "warmup_steps": 200,
            "sample_steps": 2000,
            "seed": 123,
            "predictive_draws": 32,
            "background": False,
        }
    )
    assert sampled["success"], sampled
    posterior = state.get_analysis_result("posterior")
    assert posterior["diagnostics"]["status"] == "adequate"
    assert posterior["diagnostics"]["reliable"] is True
    posterior["warnings"].append("Recorded posterior warning")
    return deepcopy(
        {
            "spectrum": spectrum,
            "null_fit": null_fit,
            "alternative_fit": alternative_fit,
            "null_posterior": posterior,
        }
    )


def _state_with_parents():
    template = deepcopy(_parent_template())
    state = StateManager()
    state.add_spectrum_data("parent", template["spectrum"])
    for name, key in (
        ("null", "null_fit"),
        ("alternative", "alternative_fit"),
        ("posterior", "null_posterior"),
    ):
        state.add_analysis_result(name, template[key])
    return state


def _request(state, name="assessment"):
    return {
        "null_fit_name": "null",
        "expected_null_fit_id": state.get_analysis_result("null")["result_id"],
        "alternative_fit_name": "alternative",
        "expected_alternative_fit_id": state.get_analysis_result("alternative")[
            "result_id"
        ],
        "posterior_name": "posterior",
        "expected_posterior_id": state.get_analysis_result("posterior")["result_id"],
        "output_name": name,
        "simulations": 32,
        "seed": 1729,
        "max_iterations": 1000,
        "starts": 1,
    }


@lru_cache(maxsize=1)
def _math_template():
    from services.psd_assessment_math import assess_psd

    parents = _parent_template()
    return assess_psd(
        parents["null_fit"],
        parents["alternative_fit"],
        parents["null_posterior"],
        simulations=32,
        seed=1729,
        max_iterations=1000,
        starts=1,
    )


def _make_assessment(state, *, name="assessment", math_result=None):
    from services.assessment_products import build_psd_assessment_record

    return build_psd_assessment_record(
        name=name,
        backend_session_id=state.session_id,
        null_fit=deepcopy(state.get_analysis_result("null")),
        alternative_fit=deepcopy(state.get_analysis_result("alternative")),
        null_posterior=deepcopy(state.get_analysis_result("posterior")),
        request_dict=_request(state, name),
        math_result=deepcopy(_math_template() if math_result is None else math_result),
    )


def _publish(state, record, *, name=None, session=None):
    return state.publish_psd_assessment_if_parents_current(
        name or record["name"],
        record,
        "null",
        record["null_fit"]["result_id"],
        "alternative",
        record["alternative_fit"]["result_id"],
        "posterior",
        record["null_posterior"]["result_id"],
        "parent",
        record["source_spectrum"]["result_id"],
        session or state.session_id,
    )


@pytest.fixture()
def assessment_state():
    state = _state_with_parents()
    record = _make_assessment(state)
    assert _publish(state, record)
    return state


def _export(state, destination, format_name, *, expected_id=None):
    record = state.get_analysis_result("assessment")
    return IOUtilityService(state).export_object(
        "analysis_result",
        "assessment",
        format_name,
        str(destination),
        make_grant(destination, "write"),
        expected_result_id=record["result_id"] if expected_id is None else expected_id,
    )


def _renderer(record):
    from services.assessment_products import psd_assessment_projection

    view = psd_assessment_projection(record)
    return {
        "PSD Assessment": {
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
def test_full_trial_export_preserves_numeric_rows_and_all_metadata(
    assessment_state, tmp_path, format_name
):
    original = deepcopy(assessment_state.get_analysis_result("assessment"))
    destination = tmp_path / f"assessment.{format_name}"
    result = _export(assessment_state, destination, format_name)
    assert result["success"], result
    assert result["data"]["verified"]
    assert result["data"]["verification"]["semantic_round_trip"]
    table, metadata = _read_independently(destination, format_name)
    assert len(table) == 32
    parameter_groups = (
        ("null_parameters", "null_param", NULL_NAMES),
        ("alternative_parameters", "alternative_param", ALTERNATIVE_NAMES),
        ("simulated_parameters", "simulated_param", NULL_NAMES),
    )
    assert table.colnames == [
        "index",
        "posterior_draw_index",
        "success",
        *STATISTIC_COLUMNS,
        *(
            f"{prefix}_{name}"
            for _, prefix, names in parameter_groups
            for name in names
        ),
    ]
    for name in ("index", "posterior_draw_index", "success", *STATISTIC_COLUMNS):
        np.testing.assert_array_equal(table[name], original["trials"][name])
    for key, prefix, names in parameter_groups:
        for column, name in enumerate(names):
            np.testing.assert_array_equal(
                table[f"{prefix}_{name}"], original["trials"][key][:, column]
            )
    assert metadata["psd_assessment"] == {
        name: _plain(value) for name, value in original.items() if name != "trials"
    }
    assert metadata["result_identity"]["result_id"] == original["result_id"]
    for warning in (
        "Recorded observation warning",
        "Recorded continuum-fit warning",
        "Recorded alternative-fit warning",
        "Recorded posterior warning",
    ):
        assert warning in metadata["psd_assessment"]["warnings"]
    assert table["success"].dtype.kind == "b"
    for name in ("index", "posterior_draw_index"):
        assert table[name].dtype.kind in "iu"
        assert table[name].dtype.itemsize == 8
    assert (table["highest_outlier_frequency"].unit or u.dimensionless_unscaled) == u.Hz
    for name in (
        "lrt",
        "highest_outlier",
        "null_log_likelihood",
        "alternative_log_likelihood",
    ):
        assert table[name].dtype.kind == "f"
        assert table[name].dtype.itemsize == 8
        assert table[name].unit in (None, u.dimensionless_unscaled)
    for name in (
        "alternative_param_lorentzian_frequency",
        "alternative_param_lorentzian_fwhm",
    ):
        assert table[name].unit == u.Hz
    _assert_exact_tree(assessment_state.get_analysis_result("assessment"), original)


@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_project_fresh_reopen_and_export_never_rerun_assessment(
    assessment_state, tmp_path, monkeypatch, format_name
):
    from services import psd_assessment_math

    original = deepcopy(assessment_state.get_analysis_result("assessment"))
    renderer = _renderer(original)
    project = tmp_path / "assessment.srproj"
    saved = ProjectService(assessment_state).save(
        str(project),
        make_grant(project, "write"),
        renderer,
        {
            "version": 1,
            "fields": {"assessment:simulations": "unfinished."},
            "path": "/modeling/assessment",
        },
    )
    assert saved["success"], saved

    def forbidden_computation(*args, **kwargs):
        raise AssertionError("Reopening must never recompute a saved assessment")

    monkeypatch.setattr(psd_assessment_math, "assess_psd", forbidden_computation)
    target = StateManager()
    reopened = ProjectService(target).reopen(str(project), make_grant(project, "read"))
    assert reopened["success"], reopened
    assert reopened["data"]["renderer"] == renderer
    assert (
        reopened["data"]["workspace"]["fields"]["assessment:simulations"]
        == "unfinished."
    )
    _assert_exact_tree(target.get_analysis_result("assessment"), original)
    assert (
        kind_of("analysis_results", target.get_analysis_result("assessment")).key
        == "psd_assessment"
    )
    destination = tmp_path / f"restored.{format_name}"
    exported = _export(target, destination, format_name)
    assert exported["success"], exported
    table, metadata = _read_independently(destination, format_name)
    assert len(table) == 32
    assert metadata["result_identity"]["result_id"] == original["result_id"]


def test_detached_assessment_copy_requires_immutable_identity(assessment_state):
    original = assessment_state.get_analysis_result("assessment")
    copied = assessment_state.copy_psd_assessment("assessment", original["result_id"])
    assert copied is not original
    copied["warnings"].append("Detached change")
    assert "Detached change" not in original["warnings"]
    with pytest.raises(ValueError):
        assessment_state.copy_psd_assessment("assessment", "stale-id")


@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_assessment_export_never_overwrites_an_existing_file(
    assessment_state, tmp_path, format_name
):
    destination = tmp_path / f"original.{format_name}"
    destination.write_bytes(b"Existing scientific file")
    result = _export(assessment_state, destination, format_name)
    assert not result["success"], result
    assert destination.read_bytes() == b"Existing scientific file"
    assert not list(tmp_path.glob(".stingray-export-*"))


def test_stale_or_missing_export_identity_does_not_publish(assessment_state, tmp_path):
    path = tmp_path / "stale.json"
    before = assessment_state.workspace_status()
    result = _export(assessment_state, path, "json", expected_id="stale-id")
    assert not result["success"], result
    missing = IOUtilityService(assessment_state).export_object(
        "analysis_result", "assessment", "json", str(path), make_grant(path, "write")
    )
    assert not missing["success"], missing
    assert not path.exists()
    assert assessment_state.workspace_status() == before


def test_generic_registration_cannot_overwrite_assessment(assessment_state):
    original = deepcopy(assessment_state.get_analysis_result("assessment"))
    before = assessment_state.workspace_status()
    with pytest.raises(ValueError):
        assessment_state.add_analysis_result("assessment", {"answer": [42]})
    _assert_exact_tree(assessment_state.get_analysis_result("assessment"), original)
    assert assessment_state.workspace_status() == before


def test_stale_assessment_identity_cannot_export_generic_replacement(
    assessment_state, tmp_path
):
    result_id = assessment_state.get_analysis_result("assessment")["result_id"]
    assert assessment_state.remove_analysis_result("assessment")
    assessment_state.add_analysis_result("assessment", {"answer": [42]})
    before = assessment_state.workspace_status()
    path = tmp_path / "wrong-kind.json"
    result = _export(assessment_state, path, "json", expected_id=result_id)
    assert not result["success"], result
    assert not path.exists()
    assert assessment_state.workspace_status() == before


@pytest.mark.parametrize(
    "changed_parent", ["null", "alternative", "posterior", "spectrum", "session"]
)
def test_publication_rechecks_all_three_parents_source_and_session(changed_parent):
    state = _state_with_parents()
    record = _make_assessment(state, name="late")
    if changed_parent in {"null", "alternative", "posterior"}:
        assert state.remove_analysis_result(changed_parent)
        state.add_analysis_result(changed_parent, {"answer": [42]})
    elif changed_parent == "spectrum":
        replacement = deepcopy(state.get_spectrum_data("parent"))
        replacement.result_identity["result_id"] = "replacement-source"
        state.add_spectrum_data("parent", replacement)
    before = state.workspace_status()
    with pytest.raises(ValueError):
        _publish(
            state,
            record,
            session="different-session" if changed_parent == "session" else None,
        )
    assert state.workspace_status() == before
    assert not state.has_analysis_result("late")


@pytest.mark.parametrize(
    "change",
    [
        "future_schema",
        "missing_identity",
        "colliding_identity",
        "nonfinite_metadata",
        "executable_metadata",
        "timezone_missing",
        "wrong_operation",
    ],
)
def test_malformed_assessment_claim_cannot_fall_back_to_a_generic_table(
    assessment_state, change
):
    from services.assessment_products import validate_psd_assessment

    record = deepcopy(assessment_state.get_analysis_result("assessment"))
    if change == "future_schema":
        record["schema"] = "stingray-explorer.psd-assessment.v999"
    elif change == "missing_identity":
        record["result_id"] = None
    elif change == "colliding_identity":
        record["result_id"] = record["null_fit"]["result_id"]
    elif change == "nonfinite_metadata":
        record["extra"] = {"hidden": float("nan")}
    elif change == "executable_metadata":
        record["extra"] = {"hidden": lambda: 42}
    elif change == "timezone_missing":
        record["created_at"] = "2026-11-15T12:00:00"
    else:
        record["provenance"]["operation"] = "unrelated_analysis"
    before = assessment_state.workspace_status()
    with pytest.raises((ValueError, TypeError)):
        validate_psd_assessment(record)
    with pytest.raises((ValueError, TypeError)):
        assessment_state.add_analysis_result("invalid", record)
    assert assessment_state.workspace_status() == before
    assert not assessment_state.has_analysis_result("invalid")


def test_bounded_display_view_cannot_be_registered_as_full_product(assessment_state):
    from services.assessment_products import psd_assessment_projection

    record = assessment_state.get_analysis_result("assessment")
    view = psd_assessment_projection(record)
    before = assessment_state.workspace_status()
    with pytest.raises((ValueError, TypeError)):
        assessment_state.add_analysis_result("view-only", view)
    assert assessment_state.workspace_status() == before
    assert not assessment_state.has_analysis_result("view-only")


def _rewrite_renderer(original, destination, renderer):
    with (
        zipfile.ZipFile(original) as source,
        zipfile.ZipFile(destination, "w") as output,
    ):
        for name in source.namelist():
            data = source.read(name)
            if name == "manifest.json":
                manifest = json.loads(data)
                manifest["renderer"] = encode(renderer)
                data = json.dumps(manifest, allow_nan=False).encode()
            output.writestr(name, data)
    with zipfile.ZipFile(destination) as archive:
        verify(archive)


@pytest.mark.parametrize(
    "change", ["wrapper_id", "wrapper_session", "future_view", "warnings"]
)
def test_checksum_valid_renderer_corruption_rejects_project_atomically(
    assessment_state, tmp_path, change
):
    renderer = _renderer(assessment_state.get_analysis_result("assessment"))
    original = tmp_path / "original.srproj"
    saved = ProjectService(assessment_state).save(
        str(original), make_grant(original, "write"), renderer
    )
    assert saved["success"], saved
    wrapper = renderer["PSD Assessment"]
    if change == "wrapper_id":
        wrapper["resultIdentity"]["resultId"] = "different-result"
    elif change == "wrapper_session":
        wrapper["resultIdentity"]["backendSessionId"] = "different-session"
    elif change == "future_view":
        wrapper["result"]["schema"] = "stingray-explorer.psd-assessment-view.v999"
    else:
        wrapper["result"]["warnings"].append("Unrecorded warning")
    corrupt = tmp_path / "corrupt.srproj"
    _rewrite_renderer(original, corrupt, renderer)
    target = StateManager()
    target.add_analysis_result("existing", {"answer": [42]})
    before = target.workspace_status()
    reopened = ProjectService(target).reopen(str(corrupt), make_grant(corrupt, "read"))
    assert not reopened["success"], reopened
    assert target.workspace_status() == before
    assert target.list_analysis_result_names() == ["existing"]
    assert not target.list_spectrum_names()


def test_historical_display_without_full_trials_is_explicitly_unverified(
    assessment_state, tmp_path
):
    renderer = _renderer(assessment_state.get_analysis_result("assessment"))
    view = renderer["PSD Assessment"]["result"]
    assert view["display"]["full_calibration_verified"] is True
    assert view["display"]["export_full_trials_available"] is True
    assert assessment_state.remove_analysis_result("assessment")
    path = tmp_path / "historical.srproj"
    saved = ProjectService(assessment_state).save(
        str(path), make_grant(path, "write"), renderer
    )
    assert saved["success"], saved
    restored = StateManager()
    opened = ProjectService(restored).reopen(str(path), make_grant(path, "read"))
    assert opened["success"], opened
    view = opened["data"]["renderer"]["PSD Assessment"]["result"]
    assert view["display"]["full_calibration_verified"] is False
    assert view["display"]["export_full_trials_available"] is False
    assert restored.get_analysis_result("assessment") is None
    destination = tmp_path / "historical-export.json"
    exported = IOUtilityService(restored).export_object(
        "analysis_result",
        "assessment",
        "json",
        str(destination),
        make_grant(destination, "write"),
        expected_result_id=view["result_id"],
    )
    assert not exported["success"], exported
    assert not destination.exists()


NULL_NAMES = ("noise", "continuum_amplitude", "continuum_index")
ALTERNATIVE_NAMES = (
    *NULL_NAMES,
    "lorentzian_amplitude",
    "lorentzian_frequency",
    "lorentzian_fwhm",
)
STATISTIC_COLUMNS = (
    "null_log_likelihood",
    "alternative_log_likelihood",
    "lrt",
    "highest_outlier",
    "highest_outlier_frequency",
)


def _independent_model(frequency, parameters):
    values = dict(parameters)
    mean = np.full(len(frequency), values["noise"], dtype=float)
    if values["continuum_amplitude"] != 0:
        mean += values["continuum_amplitude"] * frequency ** (
            -values["continuum_index"]
        )
    if "lorentzian_amplitude" in values:
        mean += values["lorentzian_amplitude"] / (
            1
            + 4
            * ((frequency - values["lorentzian_frequency"]) / values["lorentzian_fwhm"])
            ** 2
        )
    return mean


def _assert_independent_tail(summary, observed, values, success):
    """Invert binomial tails, independently of the production beta quantiles."""
    count = len(values)
    successes = int(np.count_nonzero(success))
    failures = count - successes
    exceeded = int(np.count_nonzero(success & (values >= observed)))
    maximum = exceeded + failures
    alpha = 0.025
    low = (
        0.0
        if exceeded == 0
        else brentq(
            lambda p: binom.sf(exceeded - 1, count, p) - alpha, 0.0, 1.0, xtol=5e-15
        )
    )
    high = (
        1.0
        if maximum == count
        else brentq(
            lambda p: binom.cdf(maximum, count, p) - alpha, 0.0, 1.0, xtol=5e-15
        )
    )
    assert summary["observed"] == observed
    assert summary["exceedances"] == exceeded
    assert summary["successful_trials"] == successes
    assert summary["failed_trials"] == failures
    assert summary["total_trials"] == count
    assert summary["estimate"] == (None if failures else exceeded / count)
    assert summary["resolution"] == 1 / count
    assert summary["confidence"] == 0.95
    assert summary["zero_exceedances"] is (exceeded == 0)
    assert summary["status"] == ("incomplete" if failures else "complete")
    np.testing.assert_allclose(summary["interval"], [low, high], rtol=1e-11, atol=2e-13)


def test_saved_trial_vectors_replay_full_physical_gamma_likelihoods_independently(
    assessment_state,
):
    record = assessment_state.get_analysis_result("assessment")
    posterior = assessment_state.get_analysis_result("posterior")
    trials = record["trials"]
    assert bool(np.all(trials["success"]))
    selection_sequence, power_sequence = np.random.SeedSequence(
        record["rng"]["seed"]
    ).spawn(2)
    selector = np.random.Generator(np.random.PCG64(selection_sequence))
    generator = np.random.Generator(np.random.PCG64(power_sequence))
    flat = np.asarray(posterior["chain"]).reshape(-1, 1)
    indices = selector.integers(0, len(flat), size=32, dtype=np.int64)
    np.testing.assert_array_equal(trials["posterior_draw_index"], indices)
    frequency = np.asarray(record["freq"])
    averages = record["m"]
    for index in range(32):
        expected_parameters = [flat[indices[index], 0], 0.0, 0.0]
        np.testing.assert_array_equal(
            trials["simulated_parameters"][index], expected_parameters
        )
        simulated_mean = _independent_model(
            frequency, zip(NULL_NAMES, expected_parameters)
        )
        powers = generator.gamma(
            averages, simulated_mean / averages, size=frequency.shape
        )
        null_mean = _independent_model(
            frequency, zip(NULL_NAMES, trials["null_parameters"][index])
        )
        alternative_mean = _independent_model(
            frequency, zip(ALTERNATIVE_NAMES, trials["alternative_parameters"][index])
        )
        null_likelihood = float(
            np.sum(gamma.logpdf(powers, averages, scale=null_mean / averages))
        )
        alternative_likelihood = float(
            np.sum(gamma.logpdf(powers, averages, scale=alternative_mean / averages))
        )
        np.testing.assert_allclose(
            trials["null_log_likelihood"][index], null_likelihood, rtol=1e-11, atol=1e-9
        )
        np.testing.assert_allclose(
            trials["alternative_log_likelihood"][index],
            alternative_likelihood,
            rtol=1e-11,
            atol=1e-9,
        )
        np.testing.assert_allclose(
            trials["lrt"][index],
            max(0.0, 2 * (alternative_likelihood - null_likelihood)),
            rtol=1e-8,
            atol=1e-8,
        )
        normalized = 2 * averages * powers / null_mean
        peak = int(np.argmax(normalized))
        np.testing.assert_allclose(
            trials["highest_outlier"][index], normalized[peak], rtol=1e-12
        )
        assert trials["highest_outlier_frequency"][index] == frequency[peak]
    assert record["rng"]["selection_final_state"] == selector.bit_generator.state
    assert record["rng"]["power_final_state"] == generator.bit_generator.state
    for key in ("lrt", "highest_outlier"):
        _assert_independent_tail(
            record["tail"][key], record["observed"][key], trials[key], trials["success"]
        )


def _refresh_tails(value):
    # Constructor for modified test fixtures only. Assertions use the independent
    # binomial inversion above, never this production helper as their oracle.
    from services.psd_assessment_math import summarize_tail

    value["tail"] = {
        key: summarize_tail(
            value["observed"][key], value["trials"][key], value["trials"]["success"]
        )
        for key in ("lrt", "highest_outlier")
    }


def _failed_math(indices):
    result = deepcopy(_math_template())
    assert bool(np.all(result["trials"]["success"]))
    for index in indices:
        result["trials"]["success"][index] = False
        for key in (*STATISTIC_COLUMNS, "null_parameters", "alternative_parameters"):
            result["trials"][key][index] = 0
        result["failures"].append(
            {
                "index": index,
                "stage": "alternative_fit",
                "message": "Independent synthetic failed refit",
            }
        )
        result["fit_diagnostics"][index]["alternative"] = {
            "success": False,
            "message": "Independent synthetic failed refit",
        }
    result["warnings"].append("Some simulated refits failed; point estimates withheld")
    _refresh_tails(result)
    return result


@pytest.mark.parametrize("failed_indices", [(0,), (0, 7, 31), tuple(range(32))])
def test_failed_refits_keep_original_denominator_and_conservative_tail_bounds(
    failed_indices,
):
    from services.assessment_products import validate_psd_assessment

    state = _state_with_parents()
    record = _make_assessment(state, math_result=_failed_math(failed_indices))
    assert record["status"] == "incomplete"
    assert validate_psd_assessment(record) is record
    for key in ("lrt", "highest_outlier"):
        summary = record["tail"][key]
        assert summary["estimate"] is None
        assert summary["total_trials"] == 32
        assert summary["failed_trials"] == len(failed_indices)
        _assert_independent_tail(
            summary,
            record["observed"][key],
            record["trials"][key],
            record["trials"]["success"],
        )


@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_failed_trial_export_preserves_mask_parameters_and_zero_placeholder_convention(
    tmp_path, format_name
):
    state = _state_with_parents()
    record = _make_assessment(state, math_result=_failed_math((0, 7, 31)))
    assert _publish(state, record)
    path = tmp_path / f"failed-refits.{format_name}"
    response = _export(state, path, format_name)
    assert response["success"], response
    table, metadata = _read_independently(path, format_name)
    np.testing.assert_array_equal(table["success"], record["trials"]["success"])
    for key in STATISTIC_COLUMNS:
        np.testing.assert_array_equal(table[key], record["trials"][key])
        assert np.all(np.asarray(table[key])[[0, 7, 31]] == 0)
    for key, prefix, names in (
        ("null_parameters", "null_param", NULL_NAMES),
        ("alternative_parameters", "alternative_param", ALTERNATIVE_NAMES),
        ("simulated_parameters", "simulated_param", NULL_NAMES),
    ):
        for column, name in enumerate(names):
            np.testing.assert_array_equal(
                table[f"{prefix}_{name}"], record["trials"][key][:, column]
            )
    assert metadata["psd_assessment"]["status"] == "incomplete"
    assert metadata["psd_assessment"]["failures"] == record["failures"]
    assert metadata["psd_assessment"]["tail"]["lrt"]["estimate"] is None


@pytest.mark.parametrize(
    "change",
    [
        "coherent_lrt",
        "coherent_density_shift",
        "coherent_outliers",
        "generating_parameters",
        "posterior_indices",
        "fit_parameters",
        "success_mask_dtype",
        "tail_count",
        "tail_interval",
        "observed_statistic",
        "coherent_seed_relabel",
        "coherent_lorentzian_erasure",
        "rng_final_state",
        "rng_algorithm",
        "statistic_definition",
        "search_strategy",
        "erased_limitations",
        "erased_warnings",
        "requested_parent_id",
        "requested_output_name",
    ],
)
def test_self_consistent_forged_trial_claims_fail_replayed_equations(
    assessment_state, change
):
    from services.assessment_products import validate_psd_assessment

    record = deepcopy(assessment_state.get_analysis_result("assessment"))
    if change == "coherent_lrt":
        record["trials"]["lrt"] += 10.0
        _refresh_tails(record)
    elif change == "coherent_density_shift":
        record["trials"]["null_log_likelihood"] += 5.0
        record["trials"]["alternative_log_likelihood"] += 5.0
    elif change == "coherent_outliers":
        record["trials"]["highest_outlier"] *= 2.0
        _refresh_tails(record)
    elif change == "generating_parameters":
        record["trials"]["simulated_parameters"][:, 0] *= 1.001
    elif change == "posterior_indices":
        record["trials"]["posterior_draw_index"] = np.roll(
            record["trials"]["posterior_draw_index"], 1
        )
    elif change == "fit_parameters":
        record["trials"]["null_parameters"][:, 0] *= 1.001
    elif change == "success_mask_dtype":
        record["trials"]["success"] = record["trials"]["success"].astype(float)
    elif change == "tail_count":
        record["tail"]["lrt"]["exceedances"] += 1
    elif change == "tail_interval":
        record["tail"]["lrt"]["interval"] = [0.0, 1.0]
    elif change == "observed_statistic":
        record["observed"]["highest_outlier"] *= 1.01
        _refresh_tails(record)
    elif change == "coherent_seed_relabel":
        record["rng"]["seed"] += 1
        record["settings"]["requested"]["seed"] += 1
        record["settings"]["effective"]["seed"] += 1
    elif change == "coherent_lorentzian_erasure":
        assert np.any(record["trials"]["alternative_parameters"][:, 3] > 0)
        # Each fake vector still lies in the nested alternative's parameter
        # domain and produces exactly the rewritten Gamma density. Only an
        # independent fit-quality check can reject the false convergence claim.
        record["trials"]["alternative_parameters"][:, :3] = record["trials"][
            "null_parameters"
        ]
        record["trials"]["alternative_parameters"][:, 3] = 0
        record["trials"]["alternative_log_likelihood"] = record["trials"][
            "null_log_likelihood"
        ].copy()
        record["trials"]["lrt"].fill(0)
        _refresh_tails(record)
    elif change == "rng_algorithm":
        record["rng"]["algorithm"] = "Different unrecorded random generator"
    elif change == "statistic_definition":
        record["protocol"]["statistic_definitions"]["lrt"] = (
            "An uncalibrated chi-square QPO probability"
        )
    elif change == "search_strategy":
        record["protocol"]["search_strategy"] = (
            "Search observed data only, skip replicate refits"
        )
    elif change == "erased_limitations":
        record["limitations"] = ["Unqualified physical detection confidence"]
        record["protocol"]["limitations"] = list(record["limitations"])
    elif change == "erased_warnings":
        record["warnings"] = []
    elif change == "requested_parent_id":
        record["settings"]["requested"]["expected_null_fit_id"] = "unrelated-fit"
    elif change == "requested_output_name":
        record["settings"]["requested"]["output_name"] = "unrelated-result"
    else:
        record["rng"]["power_final_state"]["state"]["state"] += 1
    if change in {"statistic_definition", "search_strategy", "erased_limitations"}:
        # Keep duplicated controls mutually consistent so a simple mismatch
        # between saved copies cannot stand in for the v1 semantic guard.
        record["settings"]["effective"]["protocol"] = deepcopy(record["protocol"])
    with pytest.raises((ValueError, TypeError)):
        validate_psd_assessment(record)


@pytest.mark.parametrize(
    "change",
    ["nonzero_placeholder", "excluded_failure", "missing_failure", "complete_label"],
)
def test_incomplete_trial_claims_cannot_hide_or_relabel_failed_refits(change):
    from services.assessment_products import validate_psd_assessment

    state = _state_with_parents()
    record = _make_assessment(state, math_result=_failed_math((0,)))
    if change == "nonzero_placeholder":
        record["trials"]["lrt"][0] = 1.0
    elif change == "excluded_failure":
        record["tail"]["lrt"]["total_trials"] = 31
        record["tail"]["lrt"]["failed_trials"] = 0
        record["tail"]["lrt"]["estimate"] = record["tail"]["lrt"]["exceedances"] / 31
    elif change == "missing_failure":
        record["failures"] = []
    else:
        record["status"] = "complete"
    with pytest.raises((ValueError, TypeError)):
        validate_psd_assessment(record)


def test_coherent_nonoptimal_refits_cannot_erase_a_positive_calibration_tail():
    """A feasible null point is not proof that the alternative was optimized."""
    from services.assessment_products import validate_psd_assessment
    from services.psd_assessment_math import assess_psd

    state = _state_with_parents()
    null_fit = state.get_analysis_result("null")
    frequency = np.asarray(null_fit["freq"])
    powers = np.asarray(null_fit["power"])
    noise = null_fit["parameters"][0]["value"]
    width = float(2 * (frequency[1] - frequency[0]))
    # Independent first-derivative calculation chooses a weak, positive local
    # template. It makes the observed LRT positive while leaving many genuine
    # simulated alternative improvements in its tail.
    candidates = []
    for centroid in frequency:
        weights = 1 / (1 + 4 * ((frequency - centroid) / width) ** 2)
        improvement_direction = float(np.sum((powers / noise - 1) * weights))
        if improvement_direction > 1e-12:
            candidates.append((improvement_direction, float(centroid)))
    assert candidates
    _, centroid = min(candidates)
    alternative = deepcopy(state.get_analysis_result("alternative"))
    assert state.remove_analysis_result("alternative")
    configured = {
        row["name"]: {key: row[key] for key in ("value", "lower", "upper", "fixed")}
        for row in alternative["parameters"]
    }
    configured["lorentzian_frequency"] = _configured(
        centroid, centroid, centroid, fixed=True
    )
    configured["lorentzian_amplitude"]["value"] = noise / 10
    fitted = ModelingService(state).fit(
        {
            "name": "parent",
            "expected_result_id": null_fit["parent"]["result_id"],
            "output_name": "alternative",
            "model": "power_law_lorentzian_constant",
            "parameters": configured,
            "min_freq": float(frequency[0]),
            "max_freq": float(frequency[-1]),
            "max_iterations": 1000,
            "starts": 1,
            "background": False,
        }
    )
    assert fitted["success"], fitted
    result = assess_psd(
        null_fit,
        state.get_analysis_result("alternative"),
        state.get_analysis_result("posterior"),
        simulations=32,
        seed=1729,
        max_iterations=1000,
        starts=1,
    )
    record = _make_assessment(state, math_result=result)
    assert record["observed"]["lrt"] > 0
    assert 0 < record["tail"]["lrt"]["exceedances"] < 32
    forged = deepcopy(record)
    forged["trials"]["alternative_parameters"][:, :3] = forged["trials"][
        "null_parameters"
    ]
    forged["trials"]["alternative_parameters"][:, 3] = 0
    forged["trials"]["alternative_log_likelihood"] = forged["trials"][
        "null_log_likelihood"
    ].copy()
    forged["trials"]["lrt"].fill(0)
    _refresh_tails(forged)
    assert forged["tail"]["lrt"]["exceedances"] == 0
    with pytest.raises((ValueError, TypeError)):
        validate_psd_assessment(forged)


def test_metadata_budget_is_checked_before_table_allocation(
    assessment_state, monkeypatch
):
    from services import assessment_products

    record = assessment_state.get_analysis_result("assessment")
    monkeypatch.setattr(assessment_products, "MAX_ASSESSMENT_METADATA_BYTES", 256)

    def forbidden_table(*args, **kwargs):
        raise AssertionError("Metadata must be bounded before allocating table rows")

    monkeypatch.setattr(assessment_products, "Table", forbidden_table)
    with pytest.raises(ValueError, match="metadata|limit|budget"):
        assessment_products.assessment_table(record)


def test_bounded_projection_keeps_full_trial_counts_and_never_replaces_export(
    assessment_state, tmp_path, monkeypatch
):
    from services import assessment_products

    original = deepcopy(assessment_state.get_analysis_result("assessment"))
    monkeypatch.setattr(assessment_products, "DISPLAY_FREQUENCIES", 5)
    monkeypatch.setattr(assessment_products, "DISPLAY_TRIALS", 8)
    view = assessment_products.psd_assessment_projection(original)
    assert len(view["freq"]) <= 5
    assert len(view["trials"]["index"]) <= 8
    assert view["display"]["original_bins"] == 17
    assert view["display"]["original_trials"] == 32
    np.testing.assert_array_equal(
        view["freq"], original["freq"][view["display"]["frequency_indices"]]
    )
    np.testing.assert_array_equal(
        view["trials"]["index"],
        original["trials"]["index"][view["display"]["trial_indices"]],
    )
    for name in ("null_fit", "alternative_fit"):
        np.testing.assert_array_equal(
            view["observed"][name]["model_power"],
            original["observed"][name]["model_power"][
                view["display"]["frequency_indices"]
            ],
        )
    assert view["tail"] == original["tail"]
    assert view["tail"]["lrt"]["total_trials"] == 32
    assert set(view["rng"]) == {"seed", "bit_generator", "algorithm"}
    assert "input_snapshot" not in view
    destination = tmp_path / "full-after-preview.json"
    response = _export(assessment_state, destination, "json")
    assert response["success"], response
    table, metadata = _read_independently(destination, "json")
    assert len(table) == 32
    assert len(metadata["psd_assessment"]["freq"]) == 17
    np.testing.assert_array_equal(
        table["posterior_draw_index"], original["trials"]["posterior_draw_index"]
    )
    _assert_exact_tree(assessment_state.get_analysis_result("assessment"), original)


def test_same_id_changed_source_powers_cannot_be_saved_with_assessment(
    assessment_state, tmp_path
):
    record = assessment_state.get_analysis_result("assessment")
    source = assessment_state.get_spectrum_data("parent")
    source_id = source.result_identity["result_id"]
    source.power[0] *= 1.001
    assert source.result_identity["result_id"] == source_id
    path = tmp_path / "changed-source.srproj"
    result = ProjectService(assessment_state).save(
        str(path), make_grant(path, "write"), _renderer(record)
    )
    assert not result["success"], result
    assert not path.exists()


def test_checksum_valid_same_id_source_power_mutation_rejects_reopen_atomically(
    assessment_state, tmp_path
):
    from services.project_archive import ArrayReader

    original = tmp_path / "original-source.srproj"
    saved = ProjectService(assessment_state).save(
        str(original),
        make_grant(original, "write"),
        _renderer(assessment_state.get_analysis_result("assessment")),
    )
    assert saved["success"], saved
    corrupt = tmp_path / "changed-source.srproj"
    positive_control = tmp_path / "unchanged-inline-state.srproj"
    with zipfile.ZipFile(original) as source:
        payload = verify(source)
        decoded = decode(payload["state"], arrays=ArrayReader(source, payload))
        control_payload = deepcopy(payload)
        control_payload["state"] = encode(decoded)
        spectrum = decoded["spectrum_data"]["parent"]
        identity = deepcopy(spectrum.result_identity)
        spectrum.power[0] *= 1.001
        assert spectrum.result_identity == identity
        # Inline numerical arrays are a supported declarative project encoding.
        # Existing array entries and their hashes remain intact; this change
        # therefore passes archive integrity and exercises scientific binding.
        payload["state"] = encode(decoded)
        for destination, manifest in (
            (positive_control, control_payload),
            (corrupt, payload),
        ):
            with zipfile.ZipFile(destination, "w") as output:
                for name in source.namelist():
                    data = (
                        json.dumps(manifest, allow_nan=False).encode()
                        if name == "manifest.json"
                        else source.read(name)
                    )
                    output.writestr(name, data)
    for destination in (positive_control, corrupt):
        with zipfile.ZipFile(destination) as archive:
            verify(archive)
    control_target = StateManager()
    reopened_control = ProjectService(control_target).reopen(
        str(positive_control), make_grant(positive_control, "read")
    )
    assert reopened_control["success"], reopened_control
    assert control_target.get_analysis_result("assessment") is not None
    target = StateManager()
    target.add_analysis_result("existing", {"answer": [42]})
    before = target.workspace_status()
    response = ProjectService(target).reopen(str(corrupt), make_grant(corrupt, "read"))
    assert not response["success"], response
    assert "source" in (response.get("message", "") + response.get("error", "")).lower()
    assert target.workspace_status() == before
    assert target.list_analysis_result_names() == ["existing"]


def test_same_id_coherent_posterior_replacement_rejects_captured_assessment():
    from services.posterior_products import validate_psd_posterior

    state = _state_with_parents()
    captured = _make_assessment(state, name="late")
    original = deepcopy(state.get_analysis_result("posterior"))
    request = deepcopy(original["settings"]["requested"])
    request.update(
        output_name="replacement_posterior",
        seed=124,
        sample_steps=4000,
        background=False,
    )
    sampled = PosteriorService(state).sample(request)
    assert sampled["success"], sampled
    replacement = deepcopy(state.get_analysis_result("replacement_posterior"))
    assert replacement["diagnostics"]["status"] == "adequate"
    for key in ("name", "result_id", "backend_session_id", "created_at"):
        replacement[key] = original[key]
    replacement["settings"]["requested"]["output_name"] = original["name"]
    assert validate_psd_posterior(replacement) is replacement
    assert replacement["rng"]["sampler_seed"] != original["rng"]["sampler_seed"]
    # A mutable object under an unchanged ID is not the scientific input that
    # was captured. Normal public registration already forbids overwriting it;
    # this adversarial mutation specifically tests the publication fence.
    stored = state.get_analysis_result("posterior")
    stored.clear()
    stored.update(replacement)
    before = state.workspace_status()
    with pytest.raises(ValueError):
        _publish(state, captured)
    assert state.workspace_status() == before
    assert not state.has_analysis_result("late")
