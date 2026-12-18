"""Independent readers verify immutable fit records and transactional projects."""

from copy import deepcopy
import json
import zipfile

import numpy as np
import pytest
from astropy import units as u
from astropy.io import fits
from astropy.table import Table
from scipy.stats import gamma

from services.fit_products import build_psd_fit_record
from services.io_utility_service import IOUtilityService
from services.project_archive import verify
from services.project_service import ProjectService, encode
from services.result_registry import kind_of
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.test_io_utility_service import TEST_SECRET, make_grant


@pytest.fixture(autouse=True)
def file_grant_secret(monkeypatch):
    monkeypatch.setenv("STINGRAY_FILE_GRANT_SECRET", TEST_SECRET)


def _make_fitted_state(loaded_state, norm="leahy", uncertainty_mode="available"):
    created = SpectrumService(loaded_state).create_averaged_power_spectrum(
        "ev1", 0.0625, 8, norm=norm, output_name="parent"
    )
    assert created["success"], created
    parent = loaded_state.get_spectrum_data("parent")
    parent.result_identity["warnings"] = ["Recorded parent warning"]
    frequency = parent.freq[:3].copy()
    power = parent.power[:3].copy()
    averages = float(parent.m)
    noise = float(np.mean(power))
    # This is the analytical constant-model MLE, not an output of our fitter.
    # Its full likelihood and curvature are checked using an independent PDF.
    log_likelihood = float(
        np.sum(gamma.logpdf(power, averages, scale=noise / averages))
    )
    saturated = float(np.sum(gamma.logpdf(power, averages, scale=power / averages)))
    covariance = noise**2 / (len(power) * averages)
    math_result = {
        "model": "constant",
        "reference_frequency": 1.0,
        "parameter_convention": {
            "frequency_evaluation": "Mean model evaluated at original Fourier-bin centers; no finite-window convolution or frequency-bin integration",
            "power_law": "A * (frequency / 1 Hz) ** (-index)",
            "lorentzian": "peak_height / (1 + 4 * ((frequency - centroid) / FWHM) ** 2)",
            "lorentzian_amplitude": "peak height in parent power units, not integrated rms",
        },
        "freq": frequency.copy(),
        "power": power.copy(),
        "m": averages,
        "model_power": np.full(len(power), noise),
        "ratio": power / noise,
        "components": {"noise": np.full(len(power), noise)},
        "parameters": [
            {
                "name": "noise",
                "value": noise,
                "initial_value": noise,
                "lower": noise / 100,
                "upper": noise * 100,
                "fixed": False,
                "standard_error": float(np.sqrt(covariance)),
                "at_bound": False,
            }
        ],
        "statistics": {
            "log_likelihood": log_likelihood,
            "negative_log_likelihood": -log_likelihood,
            "deviance": -2 * log_likelihood,
            "saturated_deviance": 2 * (saturated - log_likelihood),
            "aic": 2 - 2 * log_likelihood,
            "bic": float(np.log(len(power)) - 2 * log_likelihood),
            "n_bins": len(power),
            "n_free": 1,
        },
        "convergence": {
            "success": True,
            "status": 0,
            "message": "Independent analytical constant solution",
            "iterations": 0,
            "evaluations": 1,
            "selected_start": 0,
            "starts_attempted": 1,
            "starts_converged": 1,
            "gradient_norm": 0.0,
            "precision": {
                "method": "full_gamma_score_observed_hessian",
                "status": "passed",
                "newton_displacement": 0.0,
                "maximum_displacement": 0.1,
            },
        },
        "uncertainty": {
            "method": "observed_hessian",
            "status": "available",
            "parameter_order": ["noise"],
            "covariance": [[covariance]],
            "correlation": [[1.0]],
            "condition_number": 1.0,
            "limitations": ["Local curvature uncertainty"],
        },
        "warnings": ["Recorded fit warning"],
    }
    if uncertainty_mode in {"unavailable_at_bound", "fixed"}:
        parameter = math_result["parameters"][0]
        parameter["lower"] = noise
        parameter["standard_error"] = None
        parameter["at_bound"] = uncertainty_mode == "unavailable_at_bound"
        math_result["uncertainty"].update(
            {
                "status": "unavailable",
                "covariance": None,
                "correlation": None,
                "condition_number": None,
                "limitations": ["Unconstrained errors unavailable at a bound"],
            }
        )
        math_result["convergence"]["precision"].update(
            {"status": "unavailable", "newton_displacement": None}
        )
        if uncertainty_mode == "fixed":
            parameter["upper"] = noise
            parameter["fixed"] = True
            math_result["uncertainty"].update(
                {
                    "status": "fixed",
                    "parameter_order": [],
                    "limitations": ["All parameters fixed; no errors estimated"],
                }
            )
            math_result["statistics"].update(
                {
                    "n_free": 0,
                    "aic": -2 * log_likelihood,
                    "bic": -2 * log_likelihood,
                }
            )
            math_result["convergence"]["message"] = "Independent fixed model evaluation"
            math_result["convergence"]["precision"].update(
                {"status": "fixed", "newton_displacement": 0.0}
            )
        else:
            math_result["warnings"].append(
                "Unconstrained local errors are unavailable for a free parameter at its bound"
            )
    elif uncertainty_mode == "unavailable_covariance":
        math_result["parameters"][0]["standard_error"] = None
        math_result["uncertainty"].update(
            {
                "status": "unavailable",
                "covariance": None,
                "correlation": None,
                "condition_number": None,
                "limitations": ["Local covariance was not reported"],
            }
        )
        math_result["warnings"].append("Local covariance was not reported")
    elif uncertainty_mode != "available":
        raise AssertionError(f"Unknown uncertainty fixture {uncertainty_mode}")
    request = {
        "name": "parent",
        "expected_result_id": parent.result_identity["result_id"],
        "output_name": "fit",
        "model": "constant",
        "parameters": {
            "noise": {
                key: math_result["parameters"][0][key]
                for key in ("value", "lower", "upper", "fixed")
            }
        },
        "min_freq": float(frequency[0]),
        "max_freq": float(frequency[-1]),
        "max_iterations": 1000,
        "starts": 1,
    }
    record = build_psd_fit_record(
        name="fit",
        backend_session_id=loaded_state.session_id,
        parent_name="parent",
        parent_identity=deepcopy(parent.result_identity),
        request_dict=request,
        math_result=math_result,
        freq=frequency,
        power=power,
        m=averages,
        frequency_indices=np.arange(3),
        norm=norm,
    )
    assert loaded_state.publish_psd_fit_if_parent_current(
        "fit",
        record,
        "parent",
        parent.result_identity["result_id"],
        loaded_state.session_id,
    )
    return loaded_state


@pytest.fixture()
def fitted_state(loaded_state):
    return _make_fitted_state(loaded_state)


def _export(state, path, format_name, expected_id=None):
    record = state.get_analysis_result("fit")
    return IOUtilityService(state).export_object(
        "analysis_result",
        "fit",
        format_name,
        str(path),
        make_grant(path, "write"),
        expected_result_id=record["result_id"] if expected_id is None else expected_id,
    )


def _read_independently(path, format_name):
    if format_name == "ecsv":
        table = Table.read(path, format="ascii.ecsv")
        return table, table.meta
    if format_name == "json":
        payload = json.loads(path.read_text())
        assert payload["schema"] == "stingray-explorer.tabular.v1"
        table = Table(payload["columns"])
        for name, unit in payload["column_units"].items():
            if unit:
                table[name].unit = u.Unit(unit)
        return table, payload["metadata"]
    with fits.open(path, memmap=False, checksum=True) as hdul:
        for hdu in hdul:
            assert hdu.verify_checksum() == hdu.verify_datasum() == 1
        table = Table(hdul[1].data)
        for column in hdul[1].columns:
            if column.unit:
                table[column.name].unit = u.Unit(column.unit)
        return table, json.loads(hdul["METADATA"].data["JSON"][0])


def _assert_numeric_record_equal(actual, expected):
    for key in ("freq", "power", "model_power", "ratio"):
        np.testing.assert_array_equal(actual[key], expected[key])
        assert np.asarray(actual[key]).dtype == np.asarray(expected[key]).dtype
        assert np.asarray(actual[key]).tobytes() == np.asarray(expected[key]).tobytes()
    assert actual["components"].keys() == expected["components"].keys()
    for name in expected["components"]:
        received = np.asarray(actual["components"][name])
        original = np.asarray(expected["components"][name])
        assert received.dtype == original.dtype
        assert received.tobytes() == original.tobytes()
    received_indices = np.asarray(actual["input_snapshot"]["frequency_indices"])
    original_indices = np.asarray(expected["input_snapshot"]["frequency_indices"])
    assert received_indices.dtype == original_indices.dtype
    assert received_indices.tobytes() == original_indices.tobytes()
    assert (
        actual["input_snapshot"]["parent_identity"]
        == expected["input_snapshot"]["parent_identity"]
    )
    assert actual["result_id"] == expected["result_id"]
    assert actual["backend_session_id"] == expected["backend_session_id"]
    for key in (
        "parent",
        "parameters",
        "statistics",
        "uncertainty",
        "convergence",
        "settings",
        "warnings",
        "provenance",
    ):
        assert actual[key] == expected[key]


@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_fit_export_preserves_original_curves_and_parameter_metadata(
    fitted_state, tmp_path, format_name
):
    original = deepcopy(fitted_state.get_analysis_result("fit"))
    parent = fitted_state.get_spectrum_data("parent")
    parent.result_identity["warnings"] = ["Parent changed after fitting"]
    path = tmp_path / f"fit.{format_name}"
    exported = _export(fitted_state, path, format_name)
    assert exported["success"], exported
    assert exported["data"]["verified"]
    assert exported["data"]["verification"]["semantic_round_trip"]
    assert exported["data"]["result_id"] == original["result_id"]
    table, metadata = _read_independently(path, format_name)
    assert len(table) == 3
    for key in ("freq", "power", "model_power", "ratio"):
        np.testing.assert_array_equal(table[key], original[key])
    np.testing.assert_array_equal(
        table["component_noise"], original["components"]["noise"]
    )
    np.testing.assert_array_equal(table["m"], np.full(3, original["m"]))
    assert table["freq"].unit == u.Hz
    assert metadata["schema"] == "stingray-explorer.psd-fit.v1"
    assert metadata["result_identity"]["result_id"] == original["result_id"]
    assert (
        metadata["result_identity"]["backend_session_id"]
        == original["backend_session_id"]
    )
    for key in (
        "parent",
        "parameters",
        "statistics",
        "uncertainty",
        "convergence",
        "settings",
        "provenance",
    ):
        assert metadata[key] == original[key]
    assert "Recorded parent warning" in metadata["warnings"]
    assert "Recorded fit warning" in metadata["warnings"]
    assert "Parent changed after fitting" not in json.dumps(metadata)
    _assert_numeric_record_equal(fitted_state.get_analysis_result("fit"), original)


@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_project_reopen_keeps_exact_fit_record_available_for_export(
    fitted_state, tmp_path, format_name
):
    original = deepcopy(fitted_state.get_analysis_result("fit"))
    project = tmp_path / "fit.srproj"
    saved = ProjectService(fitted_state).save(
        str(project),
        make_grant(project, "write"),
        {},
        {"version": 1, "fields": {"fit:noise": "unfinished."}, "path": "/modeling/mle"},
    )
    assert saved["success"], saved
    restored = StateManager()
    opened = ProjectService(restored).reopen(str(project), make_grant(project, "read"))
    assert opened["success"], opened
    assert opened["data"]["workspace"]["fields"]["fit:noise"] == "unfinished."
    _assert_numeric_record_equal(restored.get_analysis_result("fit"), original)
    assert (
        kind_of("analysis_results", restored.get_analysis_result("fit")).key
        == "psd_fit"
    )
    path = tmp_path / f"reopened-fit.{format_name}"
    exported = _export(restored, path, format_name)
    assert exported["success"], exported
    table, metadata = _read_independently(path, format_name)
    np.testing.assert_array_equal(table["model_power"], original["model_power"])
    assert metadata["result_identity"]["result_id"] == original["result_id"]


@pytest.mark.parametrize(
    "uncertainty_mode", ["unavailable_at_bound", "fixed", "unavailable_covariance"]
)
@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_fit_uncertainty_modes_survive_project_and_export(
    loaded_state, tmp_path, uncertainty_mode, format_name
):
    state = _make_fitted_state(loaded_state, uncertainty_mode=uncertainty_mode)
    original = deepcopy(state.get_analysis_result("fit"))
    expected_status = "fixed" if uncertainty_mode == "fixed" else "unavailable"
    assert original["uncertainty"]["status"] == expected_status
    assert original["parameters"][0]["standard_error"] is None
    if uncertainty_mode == "fixed":
        assert original["statistics"]["n_free"] == 0
        assert original["parameters"][0]["fixed"] is True
        assert original["parameters"][0]["lower"] == original["parameters"][0]["upper"]
    elif uncertainty_mode == "unavailable_at_bound":
        assert original["parameters"][0]["fixed"] is False
        assert original["parameters"][0]["at_bound"] is True
    else:
        assert original["parameters"][0]["fixed"] is False
        assert original["parameters"][0]["at_bound"] is False
        assert original["convergence"]["precision"]["status"] == "passed"
    project = tmp_path / "uncertainty.srproj"
    saved = ProjectService(state).save(
        str(project), make_grant(project, "write"), _saved_fit_renderer(state)
    )
    assert saved["success"], saved
    restored = StateManager()
    reopened = ProjectService(restored).reopen(
        str(project), make_grant(project, "read")
    )
    assert reopened["success"], reopened
    _assert_numeric_record_equal(restored.get_analysis_result("fit"), original)
    path = tmp_path / f"uncertainty.{format_name}"
    exported = _export(restored, path, format_name)
    assert exported["success"], exported
    table, metadata = _read_independently(path, format_name)
    np.testing.assert_array_equal(table["model_power"], original["model_power"])
    assert metadata["uncertainty"] == original["uncertainty"]
    assert metadata["parameters"] == original["parameters"]
    assert metadata["statistics"] == original["statistics"]
    assert metadata["convergence"] == original["convergence"]
    assert metadata["warnings"] == original["warnings"]


def test_fit_identity_required_for_export_and_checked_before_copy(
    fitted_state, tmp_path
):
    destination = tmp_path / "stale.ecsv"
    rejected = _export(fitted_state, destination, "ecsv", expected_id="obsolete-fit-id")
    assert not rejected["success"], rejected
    assert not destination.exists()
    missing = IOUtilityService(fitted_state).export_object(
        "analysis_result",
        "fit",
        "ecsv",
        str(destination),
        make_grant(destination, "write"),
    )
    assert not missing["success"], missing
    assert not destination.exists()
    catalog = IOUtilityService(fitted_state).list_exportable_objects()
    assert catalog["success"], catalog
    entry = next(item for item in catalog["data"]["objects"] if item["name"] == "fit")
    assert entry["kind"] == "psd_fit"
    assert entry["result_id"] == fitted_state.get_analysis_result("fit")["result_id"]


def test_fit_export_never_overwrites_existing_file(fitted_state, tmp_path):
    destination = tmp_path / "existing.ecsv"
    destination.write_bytes(b"original scientific result")
    exported = _export(fitted_state, destination, "ecsv")
    assert not exported["success"], exported
    assert destination.read_bytes() == b"original scientific result"
    assert list(tmp_path.glob(".stingray-export-*")) == []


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
def test_psd_fit_export_keeps_original_normalization_units(
    loaded_state, tmp_path, format_name, norm, expected_unit
):
    state = _make_fitted_state(loaded_state, norm=norm)
    original = deepcopy(state.get_analysis_result("fit"))
    destination = tmp_path / f"{norm}-fit.{format_name}"
    exported = _export(state, destination, format_name)
    assert exported["success"], exported
    table, metadata = _read_independently(destination, format_name)
    assert metadata["norm"] == norm
    assert table["freq"].unit == u.Hz
    for column in ("power", "model_power", "component_noise"):
        assert (table[column].unit or u.dimensionless_unscaled) == expected_unit
        values = (
            original["components"]["noise"]
            if column == "component_noise"
            else original[column]
        )
        np.testing.assert_array_equal(table[column], values)
    for column in ("ratio", "m"):
        assert table[column].unit in (None, u.dimensionless_unscaled)


def test_fit_copy_is_detached_and_rejects_replaced_result(fitted_state):
    record = fitted_state.get_analysis_result("fit")
    copied = fitted_state.copy_psd_fit("fit", record["result_id"])
    copied["model_power"][0] = -999
    copied["parameters"][0]["value"] = -999
    assert record["model_power"][0] > 0
    assert record["parameters"][0]["value"] > 0
    with pytest.raises(ValueError):
        fitted_state.copy_psd_fit("fit", "obsolete-id")


def test_old_fit_selection_rejects_generic_replacement_after_removal(
    fitted_state, tmp_path
):
    old_id = fitted_state.get_analysis_result("fit")["result_id"]
    assert fitted_state.remove_analysis_result("fit")
    fitted_state.add_analysis_result("fit", {"answer": [42]})
    before = fitted_state.workspace_status()
    destination = tmp_path / "stale-selection.json"
    rejected = _export(fitted_state, destination, "json", expected_id=old_id)
    assert not rejected["success"], rejected
    assert not destination.exists()
    assert fitted_state.workspace_status() == before
    assert fitted_state.get_analysis_result("fit") == {"answer": [42]}
    with pytest.raises(ValueError):
        fitted_state.copy_analysis_result("fit", expected_result_id=old_id)


def test_generic_registration_cannot_overwrite_published_fit(fitted_state):
    original = deepcopy(fitted_state.get_analysis_result("fit"))
    before = fitted_state.workspace_status()
    with pytest.raises(ValueError):
        fitted_state.add_analysis_result("fit", {"answer": [42]})
    assert fitted_state.workspace_status() == before
    _assert_numeric_record_equal(fitted_state.get_analysis_result("fit"), original)


def test_fit_publication_is_atomic_against_parent_replacement_and_session(fitted_state):
    record = deepcopy(fitted_state.get_analysis_result("fit"))
    original_status = fitted_state.workspace_status()
    original_id = fitted_state.get_spectrum_data("parent").result_identity["result_id"]
    with pytest.raises(ValueError):
        fitted_state.publish_psd_fit_if_parent_current(
            "late", record, "parent", original_id, "different-backend-session"
        )
    assert fitted_state.workspace_status() == original_status
    parent = deepcopy(fitted_state.get_spectrum_data("parent"))
    parent.result_identity["result_id"] = "replacement-parent-id"
    fitted_state.add_spectrum_data("parent", parent)
    before = fitted_state.workspace_status()
    with pytest.raises(ValueError):
        fitted_state.publish_psd_fit_if_parent_current(
            "late", record, "parent", original_id, fitted_state.session_id
        )
    assert not fitted_state.has_analysis_result("late")
    assert fitted_state.workspace_status() == before


@pytest.mark.parametrize("change", ["schema", "warning", "shape", "identity"])
def test_malformed_claimed_fit_cannot_fall_through_generic_table_kind(
    fitted_state, change
):
    record = deepcopy(fitted_state.get_analysis_result("fit"))
    if change == "schema":
        record["schema"] = "stingray-explorer.psd-fit.v999"
    elif change == "warning":
        record["warnings"] = [{}]
    elif change == "shape":
        record["model_power"] = np.array([1.0])
    else:
        record["result_id"] = None
    before = fitted_state.workspace_status()
    with pytest.raises((TypeError, ValueError)):
        fitted_state.add_analysis_result("invalid", record)
    assert fitted_state.workspace_status() == before
    assert not fitted_state.has_analysis_result("invalid")


SEMANTIC_CORRUPTIONS = (
    "negative_covariance",
    "invalid_correlation",
    "standard_error",
    "aic",
    "reference_frequency",
    "component_parameter",
    "parameter_convention",
    "invented_log_likelihood",
    "saturated_deviance",
    "available_error_at_lower_bound",
    "free_equal_bounds",
    "successful_failed_precision",
    "passed_precision_exceeds_threshold",
    "available_error_with_unavailable_precision",
    "fixed_precision_nonzero_displacement",
)


def _corrupt_fit_semantics(record, change):
    if change == "negative_covariance":
        record["uncertainty"]["covariance"][0][0] *= -1
    elif change == "invalid_correlation":
        record["uncertainty"]["correlation"][0][0] = 0.5
    elif change == "standard_error":
        record["parameters"][0]["standard_error"] *= 2
    elif change == "aic":
        record["statistics"]["aic"] += 1
    elif change == "reference_frequency":
        record["reference_frequency"] = 2.0
    elif change == "component_parameter":
        record["parameters"][0]["value"] *= 1.1
    elif change == "parameter_convention":
        record["parameter_convention"]["lorentzian_amplitude"] = "integrated rms"
    elif change == "invented_log_likelihood":
        statistics = record["statistics"]
        invented = statistics["log_likelihood"] + 3.0
        statistics.update(
            {
                "log_likelihood": invented,
                "negative_log_likelihood": -invented,
                "deviance": -2 * invented,
                "aic": 2 * statistics["n_free"] - 2 * invented,
                "bic": np.log(statistics["n_bins"]) * statistics["n_free"]
                - 2 * invented,
            }
        )
    elif change == "saturated_deviance":
        record["statistics"]["saturated_deviance"] += 1
    elif change == "available_error_at_lower_bound":
        record["parameters"][0]["lower"] = record["parameters"][0]["value"]
        assert record["parameters"][0]["at_bound"] is False
    elif change == "free_equal_bounds":
        record["parameters"][0]["lower"] = record["parameters"][0]["value"]
        record["parameters"][0]["upper"] = record["parameters"][0]["value"]
        assert record["parameters"][0]["fixed"] is False
    elif change == "successful_failed_precision":
        record["convergence"]["precision"].update(
            {"status": "failed", "newton_displacement": 0.2}
        )
        assert record["convergence"]["success"] is True
    elif change == "passed_precision_exceeds_threshold":
        record["convergence"]["precision"]["newton_displacement"] = 0.2
        assert record["convergence"]["precision"]["status"] == "passed"
    elif change == "available_error_with_unavailable_precision":
        record["convergence"]["precision"].update(
            {"status": "unavailable", "newton_displacement": None}
        )
        assert record["uncertainty"]["status"] == "available"
    elif change == "fixed_precision_nonzero_displacement":
        record["convergence"]["precision"]["newton_displacement"] = 0.05
        assert record["convergence"]["precision"]["status"] == "fixed"
    else:
        raise AssertionError(f"Unknown semantic corruption {change}")


@pytest.mark.parametrize("change", SEMANTIC_CORRUPTIONS)
def test_scientifically_inconsistent_fit_cannot_be_registered(loaded_state, change):
    uncertainty_mode = (
        "fixed" if change == "fixed_precision_nonzero_displacement" else "available"
    )
    fitted_state = _make_fitted_state(loaded_state, uncertainty_mode=uncertainty_mode)
    record = deepcopy(fitted_state.get_analysis_result("fit"))
    record["name"] = "invalid"
    _corrupt_fit_semantics(record, change)
    before = fitted_state.workspace_status()
    with pytest.raises(ValueError):
        fitted_state.add_analysis_result("invalid", record)
    assert fitted_state.workspace_status() == before
    assert not fitted_state.has_analysis_result("invalid")


def _saved_fit_renderer(fitted_state):
    original = deepcopy(fitted_state.get_analysis_result("fit"))
    # Match a saved renderer/API snapshot using ordinary JSON conversion, not
    # the application's fit projection or restoration validator.
    view_record = json.loads(
        json.dumps(original, default=lambda array: array.tolist(), allow_nan=False)
    )
    return {
        "PSD Fitting": {
            "result": view_record,
            "resultInputs": deepcopy(view_record["settings"]["requested"]),
            "resultIdentity": {
                "resultId": original["result_id"],
                "backendSessionId": original["backend_session_id"],
                "backendGeneration": None,
                "completedAt": original["created_at"],
            },
            "warnings": list(original["warnings"]),
            "stale": False,
        }
    }


@pytest.mark.parametrize("include_wrapper_identity", [True, False])
def test_valid_renderer_fit_roundtrip_preserves_original_snapshot(
    fitted_state, tmp_path, include_wrapper_identity
):
    renderer = _saved_fit_renderer(fitted_state)
    if not include_wrapper_identity:
        del renderer["PSD Fitting"]["resultIdentity"]
    project = tmp_path / "renderer.srproj"
    saved = ProjectService(fitted_state).save(
        str(project), make_grant(project, "write"), renderer
    )
    assert saved["success"], saved
    restored = StateManager()
    reopened = ProjectService(restored).reopen(
        str(project), make_grant(project, "read")
    )
    assert reopened["success"], reopened
    assert reopened["data"]["renderer"] == renderer
    _assert_numeric_record_equal(
        restored.get_analysis_result("fit"), fitted_state.get_analysis_result("fit")
    )


@pytest.mark.parametrize(
    "change", (*SEMANTIC_CORRUPTIONS, "wrapper_result_id", "wrapper_session")
)
def test_checksum_valid_corrupt_renderer_fit_rejects_before_any_publication(
    loaded_state, tmp_path, change
):
    uncertainty_mode = (
        "fixed" if change == "fixed_precision_nonzero_displacement" else "available"
    )
    fitted_state = _make_fitted_state(loaded_state, uncertainty_mode=uncertainty_mode)
    renderer = _saved_fit_renderer(fitted_state)
    saved_path = tmp_path / "original-renderer.srproj"
    saved = ProjectService(fitted_state).save(
        str(saved_path), make_grant(saved_path, "write"), renderer
    )
    assert saved["success"], saved
    if change == "wrapper_result_id":
        renderer["PSD Fitting"]["resultIdentity"]["resultId"] = "different-result"
    elif change == "wrapper_session":
        renderer["PSD Fitting"]["resultIdentity"]["backendSessionId"] = "other-session"
    else:
        _corrupt_fit_semantics(renderer["PSD Fitting"]["result"], change)
    corrupt = tmp_path / "corrupt-renderer.srproj"
    with (
        zipfile.ZipFile(saved_path) as archive,
        zipfile.ZipFile(corrupt, "w") as output,
    ):
        for name in archive.namelist():
            data = archive.read(name)
            if name == "manifest.json":
                manifest = json.loads(data)
                manifest["renderer"] = encode(renderer)
                data = json.dumps(manifest, allow_nan=False).encode()
            output.writestr(name, data)
    with zipfile.ZipFile(corrupt) as archive:
        verify(archive)  # Original numeric array payloads/checksums are intact.
    target = StateManager()
    target.add_analysis_result("existing", {"answer": [42]})
    before = target.workspace_status()
    rejected = ProjectService(target).reopen(str(corrupt), make_grant(corrupt, "read"))
    assert not rejected["success"], rejected
    assert target.workspace_status() == before
    assert target.list_analysis_result_names() == ["existing"]
    assert target.list_spectrum_names() == []
    assert target.list_event_names() == []


@pytest.mark.parametrize("field,value", [("schema", "future-fit"), ("warnings", [42])])
def test_checksum_valid_corrupt_fit_project_rejects_before_any_publication(
    fitted_state, tmp_path, field, value
):
    original = tmp_path / "original.srproj"
    saved = ProjectService(fitted_state).save(
        str(original), make_grant(original, "write"), {}
    )
    assert saved["success"], saved
    corrupt = tmp_path / "corrupt.srproj"
    with zipfile.ZipFile(original) as archive, zipfile.ZipFile(corrupt, "w") as output:
        for name in archive.namelist():
            data = archive.read(name)
            if name == "manifest.json":
                manifest = json.loads(data)
                fit = manifest["state"]["$dict"]["analysis_results"]["$dict"]["fit"][
                    "$dict"
                ]
                fit[field] = value
                data = json.dumps(manifest, allow_nan=False).encode()
            output.writestr(name, data)
    with zipfile.ZipFile(corrupt) as archive:
        verify(archive)  # Every scientific array checksum is still valid.
    target = StateManager()
    target.add_analysis_result("existing", {"answer": [42]})
    before = target.workspace_status()
    rejected = ProjectService(target).reopen(str(corrupt), make_grant(corrupt, "read"))
    assert not rejected["success"], rejected
    assert target.workspace_status() == before
    assert target.list_analysis_result_names() == ["existing"]
    assert target.list_spectrum_names() == []
    assert target.list_event_names() == []


@pytest.mark.parametrize(
    "model,format_name",
    [
        ("components_flat_1", "json"),
        ("components_bend_4", "ecsv"),
        ("components_cutoff_2", "fits"),
        ("components_power_2", "json"),
        ("components_bend_0", "fits"),
    ],
)
def test_builder_fit_preserves_each_curve_and_request(
    loaded_state, tmp_path, model, format_name
):
    from services.fit_products import validate_psd_fit
    from services.modeling_service import ModelingService
    from tests.test_modeling_service import body
    from tests.test_psd_components import oracle, parameters, truth

    response = SpectrumService(loaded_state).create_averaged_power_spectrum(
        "ev1", 0.0625, 8, norm="leahy", output_name="parent"
    )
    assert response["success"], response
    params = parameters(model)
    for row in params.values():
        row["fixed"] = True
    service = ModelingService(loaded_state)
    request = body(loaded_state, model=model, parameters=params, max_freq=8.0)
    result = service.fit(request)
    assert result["success"], result
    record = loaded_state.get_analysis_result("fit")
    assert record["settings"]["requested"]["parameters"] == params
    np.testing.assert_allclose(
        record["model_power"], oracle(record["freq"], model, truth(model)), rtol=2e-14
    )
    project = tmp_path / "components.srproj"
    saved = ProjectService(loaded_state).save(
        str(project), make_grant(project, "write"), {}
    )
    assert saved["success"], saved
    restored = StateManager()
    opened = ProjectService(restored).reopen(str(project), make_grant(project, "read"))
    assert opened["success"], opened
    reopened = restored.get_analysis_result("fit")
    assert reopened["result_id"] == record["result_id"]
    assert reopened["parameters"] == record["parameters"]
    path = tmp_path / f"components.{format_name}"
    exported = _export(restored, path, format_name)
    assert exported["success"], exported
    table, metadata = _read_independently(path, format_name)
    assert metadata["parameter_convention"] == record["parameter_convention"]
    for key, curve in record["components"].items():
        np.testing.assert_array_equal(table["component_" + key], curve)
    for key in ("parameter_convention", "settings", "parameters"):
        broken = deepcopy(reopened)
        if key == "parameter_convention":
            broken[key]["peak_components"] = ["unknown"]
        elif key == "settings":
            broken[key]["requested"]["parameters"]["noise"]["lower"] = 0.11
        else:
            broken[key][-1]["value"] *= 1.1
        with pytest.raises(ValueError):
            validate_psd_fit(broken)


@pytest.mark.parametrize(
    "factor,log,fmt", [(2, False, "json"), (0.2, True, "ecsv"), (0.13, True, "fits")]
)
def test_grouped_fit_reopens_and_exports_true_bin_shapes(
    loaded_state, tmp_path, factor, log, fmt
):
    from services.modeling_service import ModelingService
    from services.fit_products import validate_psd_fit
    from tests.test_grouped_psd import rebinned

    request = rebinned(loaded_state, factor, log)
    original = loaded_state.get_spectrum_data("parent")
    child = loaded_state.get_spectrum_data("groups")
    service = ModelingService(loaded_state)
    entry = next(
        row for row in service.list_spectra()["data"] if row["name"] == "groups"
    )
    assert entry["grouped_parent_id"] == request["grouped_parent_id"]
    result = service.fit(request)
    assert result["success"], result
    fit = loaded_state.get_analysis_result("fit")
    indices = fit["input_snapshot"]["frequency_indices"]
    counts = np.broadcast_to(child.m / original.m, child.freq.shape).astype(int)
    starts = counts.cumsum() - counts
    observed = np.array(
        [original.power[a : a + n].mean() for a, n in zip(starts, counts)]
    )[indices]
    shapes = counts[indices] * original.m
    mean = np.average(observed, weights=shapes)
    expected = gamma.logpdf(observed, shapes, scale=mean / shapes).sum()
    assert fit["statistics"]["log_likelihood"] == pytest.approx(expected, abs=1e-10)
    assert fit["parameters"][0]["value"] == pytest.approx(mean)
    assert fit["grouping"]["first_fourier_bin"] == starts[indices[0]] + 1
    assert fit["grouping"]["bin_counts"] == counts[indices].tolist()
    project = tmp_path / "groups.srproj"
    saved = ProjectService(loaded_state).save(
        str(project), make_grant(project, "write"), {}
    )
    assert saved["success"], saved
    restored = StateManager()
    opened = ProjectService(restored).reopen(str(project), make_grant(project, "read"))
    assert opened["success"], opened
    path = tmp_path / ("groups." + fmt)
    output = _export(restored, path, fmt)
    assert output["success"], output
    table, metadata = _read_independently(path, fmt)
    np.testing.assert_array_equal(table["m"], shapes)
    np.testing.assert_array_equal(table["fourier_bins"], counts[indices])
    np.testing.assert_allclose(table["power"], observed, rtol=2e-13)
    assert (
        metadata["settings"]["requested"]["grouped_parent_id"]
        == request["grouped_parent_id"]
    )
    damaged = deepcopy(fit)
    damaged["grouping"]["bin_counts"][1] += 1
    with pytest.raises(ValueError):
        validate_psd_fit(damaged)
