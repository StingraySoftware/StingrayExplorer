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

from services.io_utility_service import IOUtilityService
from services.fit_products import validate_power_evaluation_encoding
from services.project_archive import verify
from services.project_service import ProjectService, encode
from services.result_registry import kind_of
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from services.modeling_service import ModelingService
from tests.mission_rxte import load_observation
from tests.mission_session import grant as make_grant, grant_session as grant_session
from tests.test_modeling_service import assert_m82_spectrum_reference, body


def _observation():
    state = StateManager()
    load_observation(state, "ev1")
    return state


@pytest.fixture
def loaded_state():
    return _observation()


def fit_power_for_scipy(record):
    """Independent SciPy Gamma inputs, retaining the exact stored power array."""
    native = np.asarray(record["power"])
    evaluated = native.astype(np.float64)
    encoding = record.get("power_evaluation_encoding")
    if encoding is None:
        np.testing.assert_array_equal(evaluated.astype(native.dtype), native)
    else:
        validate_power_evaluation_encoding(native, encoding, record["warnings"])
    return evaluated


def _make_fitted_state(
    loaded_state, norm="leahy", uncertainty_mode="available", *, fit_upper_scale=100.0
):
    created = SpectrumService(loaded_state).create_averaged_power_spectrum(
        "ev1", 0.0625, 8, norm=norm, output_name="parent"
    )
    assert created["success"], created
    parent = loaded_state.get_spectrum_data("parent")
    frequency, power = parent.freq[:3], parent.power[:3]
    noise = float(power.mean())
    fixed = uncertainty_mode == "fixed"
    assert uncertainty_mode in (
        "available",
        "fixed",
        "unavailable_at_bound",
        "unavailable_covariance",
    )
    row = dict(
        value=noise, lower=noise / 100, upper=noise * fit_upper_scale, fixed=fixed
    )
    if fixed:
        row.update(lower=noise, upper=noise)
    elif uncertainty_mode == "unavailable_at_bound":
        row.update(value=noise * 1.1, lower=noise * 1.1)
    response = ModelingService(loaded_state).fit(
        body(
            loaded_state,
            parameters={"noise": row},
            starts=1,
            min_freq=float(frequency[0]),
            max_freq=float(frequency[-1]),
        )
    )
    assert response["success"], response["message"]
    record = loaded_state.get_analysis_result("fit")
    np.testing.assert_array_equal(record["freq"], frequency)
    np.testing.assert_array_equal(record["power"], power)
    expected = max(noise, row["lower"])
    np.testing.assert_allclose(record["model_power"], expected, rtol=2e-13)
    model_power_input = fit_power_for_scipy(record)
    ll = gamma.logpdf(model_power_input, parent.m, scale=expected / parent.m).sum()
    saturated = gamma.logpdf(model_power_input, parent.m, scale=model_power_input / parent.m).sum()
    assert record["statistics"]["log_likelihood"] == pytest.approx(ll, abs=1e-12, rel=0)
    assert record["statistics"]["saturated_deviance"] == pytest.approx(
        2 * (saturated - ll), abs=1e-12, rel=0
    )
    if uncertainty_mode in ("available", "unavailable_covariance"):
        variance = noise**2 / (len(power) * parent.m)
        np.testing.assert_allclose(
            record["uncertainty"]["covariance"], [[variance]], rtol=1e-12
        )
        np.testing.assert_allclose(
            record["parameters"][0]["standard_error"], np.sqrt(variance)
        )
    if uncertainty_mode == "unavailable_covariance":
        # A legacy archive can omit the covariance even though the optimizer
        # passed its local precision check. Withhold only those optional fields.
        record = deepcopy(record)
        record["parameters"][0]["standard_error"] = None
        record["uncertainty"].update(
            status="unavailable",
            covariance=None,
            correlation=None,
            condition_number=None,
            limitations=["Local covariance was not reported"],
        )
        record["warnings"].append("Local covariance was not reported")
        assert loaded_state.remove_analysis_result("fit")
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


def _assert_numeric_array_equal(actual, expected):
    received, original = np.asarray(actual), np.asarray(expected)
    assert received.dtype == original.dtype
    assert received.shape == original.shape
    np.testing.assert_array_equal(received, original)
    if (
        original.dtype.kind == "f"
        and original.dtype.itemsize > 8
        and np.finfo(original.dtype).nmant == 63
    ):
        # Native x87 stores an 80-bit payload in a larger storage slot. The
        # project archive intentionally zeroes unused bytes, not numerical bits.
        width = original.dtype.itemsize
        meaningful = (
            slice(0, 10) if original.dtype.str[0] == "<" else slice(width - 10, width)
        )
        np.testing.assert_array_equal(
            np.ascontiguousarray(received).view(np.uint8).reshape(-1, width)[:, meaningful],
            np.ascontiguousarray(original).view(np.uint8).reshape(-1, width)[:, meaningful],
        )
    else:
        assert received.tobytes() == original.tobytes()


def _assert_numeric_record_equal(actual, expected):
    for key in ("freq", "power", "model_power", "ratio"):
        _assert_numeric_array_equal(actual[key], expected[key])
    assert actual["components"].keys() == expected["components"].keys()
    for name in expected["components"]:
        _assert_numeric_array_equal(
            actual["components"][name], expected["components"][name]
        )
    _assert_numeric_array_equal(
        actual["input_snapshot"]["frequency_indices"],
        expected["input_snapshot"]["frequency_indices"],
    )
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
    grant_session, tmp_path, format_name
):
    grant_session.submit(
        _fit_export_preserves_original_curves_and_parameter_metadata,
        tmp_path,
        format_name,
    ).result()


def _fit_export_preserves_original_curves_and_parameter_metadata(tmp_path, format_name):
    fitted_state = _make_fitted_state(_observation())
    original = deepcopy(fitted_state.get_analysis_result("fit"))
    parent = fitted_state.get_spectrum_data("parent")
    assert_m82_spectrum_reference(parent, dt=0.0625)
    warnings = parent.result_identity["warnings"].copy()
    parent.result_identity["warnings"].clear()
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
    assert metadata["warnings"] == original["warnings"]
    assert set(warnings).issubset(metadata["warnings"])


@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_measured_fractional_fit_export_preserves_original_native_power(
    grant_session, tmp_path, format_name
):
    grant_session.submit(
        _measured_fractional_fit_export, tmp_path, format_name
    ).result()


def _assert_fit_export_observed_power_exact(table, metadata, original):
    """Verify native measured ordinates, including lossless float64 residual parts."""
    encoding = original.get("power_evaluation_encoding")
    assert metadata.get("power_evaluation_encoding") == encoding
    assert metadata["psd_fit"].get("power_evaluation_encoding") == encoding
    assert metadata["warnings"] == original["warnings"]
    np.testing.assert_array_equal(table["power"], fit_power_for_scipy(original))
    if encoding:
        native = original["power"]
        residual = metadata["extended_precision"]["columns"]["power"]
        assert residual["source_mantissa_bits"] == encoding["source_precision_bits"]
        assert residual["parts"][:2] == ["power", "power_residual1"]
        rebuilt = sum(
            np.asarray(table[part], dtype=native.dtype) for part in residual["parts"]
        )
        np.testing.assert_array_equal(rebuilt, native)
        assert all(
            table[part].unit == table["power"].unit for part in residual["parts"]
        )
    else:
        assert "power_residual1" not in table.colnames
        np.testing.assert_array_equal(table["power"], original["power"])


def _measured_fractional_fit_export(tmp_path, format_name):
    state = _make_fitted_state(_observation(), norm="frac")
    record = state.get_analysis_result("fit")
    original = deepcopy(record)
    path = tmp_path / f"fractional-fit.{format_name}"
    response = _export(state, path, format_name)
    assert response["success"], response
    assert response["data"]["verified"]
    assert response["data"]["verification"]["semantic_round_trip"]
    assert response["data"]["result_id"] == original["result_id"]
    table, metadata = _read_independently(path, format_name)
    _assert_fit_export_observed_power_exact(table, metadata, original)
    for key in ("freq", "model_power", "ratio"):
        np.testing.assert_array_equal(table[key], original[key])
    assert metadata["result_identity"]["result_id"] == original["result_id"]
    _assert_numeric_record_equal(record, original)


@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_project_reopen_keeps_exact_fit_record_available_for_export(
    grant_session, tmp_path, format_name
):
    grant_session.submit(
        _project_reopen_keeps_exact_fit_record_available_for_export,
        tmp_path,
        format_name,
    ).result()


def _project_reopen_keeps_exact_fit_record_available_for_export(tmp_path, format_name):
    fitted_state = _make_fitted_state(_observation())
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
    grant_session, tmp_path, uncertainty_mode, format_name
):
    grant_session.submit(
        _fit_uncertainty_modes_survive_project_and_export,
        tmp_path,
        uncertainty_mode,
        format_name,
    ).result()


def _fit_uncertainty_modes_survive_project_and_export(
    tmp_path, uncertainty_mode, format_name
):
    loaded_state = _observation()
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
        assert any("bound" in msg for msg in original["warnings"])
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
    grant_session, tmp_path
):
    grant_session.submit(
        _fit_identity_required_for_export_and_checked_before_copy, tmp_path
    ).result()


def _fit_identity_required_for_export_and_checked_before_copy(tmp_path):
    fitted_state = _make_fitted_state(_observation())
    destination = tmp_path / "stale.ecsv"
    rejected = _export(
        fitted_state,
        destination,
        "ecsv",
        expected_id=fitted_state.get_spectrum_data("parent").result_identity[
            "result_id"
        ],
    )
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


def test_fit_export_never_overwrites_existing_file(grant_session, tmp_path):
    grant_session.submit(_fit_export_never_overwrites_existing_file, tmp_path).result()


def _fit_export_never_overwrites_existing_file(tmp_path):
    fitted_state = _make_fitted_state(_observation())
    destination = tmp_path / "existing.ecsv"
    first = _export(fitted_state, destination, "ecsv")
    assert first["success"], first["message"]
    original = destination.read_bytes()
    exported = _export(fitted_state, destination, "ecsv")
    assert not exported["success"], exported
    assert destination.read_bytes() == original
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
    grant_session, tmp_path, format_name, norm, expected_unit
):
    grant_session.submit(
        _psd_fit_export_keeps_original_normalization_units,
        tmp_path,
        format_name,
        norm,
        expected_unit,
    ).result()


def _psd_fit_export_keeps_original_normalization_units(
    tmp_path, format_name, norm, expected_unit
):
    loaded_state = _observation()
    state = _make_fitted_state(loaded_state, norm=norm)
    original = deepcopy(state.get_analysis_result("fit"))
    destination = tmp_path / f"{norm}-fit.{format_name}"
    exported = _export(state, destination, format_name)
    assert exported["success"], exported
    assert exported["data"]["verified"]
    assert exported["data"]["verification"]["semantic_round_trip"]
    assert exported["data"]["result_id"] == original["result_id"]
    table, metadata = _read_independently(destination, format_name)
    assert metadata["norm"] == norm
    assert table["freq"].unit == u.Hz
    _assert_fit_export_observed_power_exact(table, metadata, original)
    assert metadata["result_identity"]["result_id"] == original["result_id"]
    assert (table["power"].unit or u.dimensionless_unscaled) == expected_unit
    for column, values in (
        ("model_power", original["model_power"]),
        ("component_noise", original["components"]["noise"]),
    ):
        assert (table[column].unit or u.dimensionless_unscaled) == expected_unit
        np.testing.assert_array_equal(table[column], values)
    for column in ("ratio", "m"):
        assert table[column].unit in (None, u.dimensionless_unscaled)


def test_fit_copy_is_detached_and_rejects_replaced_result(fitted_state):
    record = fitted_state.get_analysis_result("fit")
    copied = fitted_state.copy_psd_fit("fit", record["result_id"])
    measured = record["power"][0]
    assert measured != record["model_power"][0]
    copied["model_power"][0] = measured
    copied["parameters"][0]["value"] = measured
    assert record["model_power"][0] != measured
    assert record["parameters"][0]["value"] != measured
    with pytest.raises(ValueError):
        fitted_state.copy_psd_fit("fit", record["parent"]["result_id"])


def test_old_fit_selection_rejects_generic_replacement_after_removal(
    grant_session, tmp_path
):
    grant_session.submit(
        _old_fit_selection_rejects_generic_replacement_after_removal, tmp_path
    ).result()


def _old_fit_selection_rejects_generic_replacement_after_removal(tmp_path):
    fitted_state = _make_fitted_state(_observation())
    old_id = fitted_state.get_analysis_result("fit")["result_id"]
    assert fitted_state.remove_analysis_result("fit")
    measured = {"power": fitted_state.get_spectrum_data("parent").power.tolist()}
    fitted_state.add_analysis_result("fit", measured)
    before = fitted_state.workspace_status()
    destination = tmp_path / "stale-selection.json"
    rejected = _export(fitted_state, destination, "json", expected_id=old_id)
    assert not rejected["success"], rejected
    assert not destination.exists()
    assert fitted_state.workspace_status() == before
    assert fitted_state.get_analysis_result("fit") == measured
    with pytest.raises(ValueError):
        fitted_state.copy_analysis_result("fit", expected_result_id=old_id)


def test_generic_registration_cannot_overwrite_published_fit(fitted_state):
    original = deepcopy(fitted_state.get_analysis_result("fit"))
    before = fitted_state.workspace_status()
    with pytest.raises(ValueError):
        fitted_state.add_analysis_result("fit", {"power": original["power"].tolist()})
    assert fitted_state.workspace_status() == before
    _assert_numeric_record_equal(fitted_state.get_analysis_result("fit"), original)


def test_fit_publication_is_atomic_against_parent_replacement_and_session(fitted_state):
    record = deepcopy(fitted_state.get_analysis_result("fit"))
    original_status = fitted_state.workspace_status()
    original_id = fitted_state.get_spectrum_data("parent").result_identity["result_id"]
    with pytest.raises(ValueError):
        fitted_state.publish_psd_fit_if_parent_current(
            "late", record, "parent", original_id, StateManager().session_id
        )
    assert fitted_state.workspace_status() == original_status
    assert fitted_state.remove_spectrum_data("parent")
    replacement = SpectrumService(fitted_state).create_averaged_power_spectrum(
        "ev1", 0.0625, 8, norm="leahy", output_name="parent"
    )
    assert replacement["success"] and replacement["data"]["result_id"] != original_id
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
        record["model_power"] = record["model_power"][:1]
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
    from services.fit_products import psd_fit_projection

    view_record = psd_fit_projection(original)
    json.dumps(view_record, allow_nan=False)
    for field in ("freq", "power", "model_power", "ratio"):
        np.testing.assert_array_equal(
            view_record[field], np.asarray(original[field], dtype=float)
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
    grant_session, tmp_path, include_wrapper_identity
):
    grant_session.submit(
        _valid_renderer_fit_roundtrip_preserves_original_snapshot,
        tmp_path,
        include_wrapper_identity,
    ).result()


def _valid_renderer_fit_roundtrip_preserves_original_snapshot(
    tmp_path, include_wrapper_identity
):
    fitted_state = _make_fitted_state(_observation())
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
    grant_session, tmp_path, change
):
    grant_session.submit(
        _checksum_valid_corrupt_renderer_fit_rejects_before_any_publication,
        tmp_path,
        change,
    ).result()


def _checksum_valid_corrupt_renderer_fit_rejects_before_any_publication(
    tmp_path, change
):
    loaded_state = _observation()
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
        renderer["PSD Fitting"]["resultIdentity"]["resultId"] = (
            fitted_state.get_spectrum_data("parent").result_identity["result_id"]
        )
    elif change == "wrapper_session":
        renderer["PSD Fitting"]["resultIdentity"]["backendSessionId"] = (
            StateManager().session_id
        )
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
    target.add_analysis_result(
        "existing", {"power": fitted_state.get_spectrum_data("parent").power.tolist()}
    )
    before = target.workspace_status()
    rejected = ProjectService(target).reopen(str(corrupt), make_grant(corrupt, "read"))
    assert not rejected["success"], rejected
    assert target.workspace_status() == before
    assert target.list_analysis_result_names() == ["existing"]
    assert target.list_spectrum_names() == []
    assert target.list_event_names() == []


@pytest.mark.parametrize(
    "field,value", [("schema", "future-fit"), ("warnings", [None])]
)
def test_checksum_valid_corrupt_fit_project_rejects_before_any_publication(
    grant_session, tmp_path, field, value
):
    grant_session.submit(
        _checksum_valid_corrupt_fit_project_rejects_before_any_publication,
        tmp_path,
        field,
        value,
    ).result()


def _checksum_valid_corrupt_fit_project_rejects_before_any_publication(
    tmp_path, field, value
):
    fitted_state = _make_fitted_state(_observation())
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
    target.add_analysis_result(
        "existing", {"power": fitted_state.get_spectrum_data("parent").power.tolist()}
    )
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
    grant_session, tmp_path, model, format_name
):
    grant_session.submit(
        _builder_fit_preserves_each_curve_and_request, tmp_path, model, format_name
    ).result()


def _builder_fit_preserves_each_curve_and_request(tmp_path, model, format_name):
    loaded_state = _observation()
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
    grant_session, tmp_path, factor, log, fmt
):
    grant_session.submit(
        _grouped_fit_reopens_and_exports_true_bin_shapes, tmp_path, factor, log, fmt
    ).result()


def _grouped_fit_reopens_and_exports_true_bin_shapes(tmp_path, factor, log, fmt):
    loaded_state = _observation()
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
