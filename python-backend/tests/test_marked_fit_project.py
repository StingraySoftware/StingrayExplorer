"""Native PSD power and its rounded renderer view retain distinct authority."""

from copy import deepcopy
from datetime import datetime, timedelta
import json
import zipfile

import numpy as np
import pytest
from astropy.table import Table
from scipy.stats import gamma

from services.data_service import DataService
from services.fit_products import psd_fit_projection, validate_psd_fit
from services.io_utility_service import IOUtilityService
from services.modeling_service import ModelingService
from services.project_archive import verify
from services.project_service import ProjectService, encode
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.extended_precision import rebuild_column
from tests.mission_rxte import OBSERVATION, reference_events
from tests.mission_session import grant, grant_session as grant_session


MARKER = "power_evaluation_encoding"
WARNING = (
    "The source normalized powers retain their native precision; the fitted model uses "
    "their nearest float64 values after verifying the original normalization."
)
WIDE = np.finfo(np.longdouble).nmant > np.finfo(np.float64).nmant


def _fit_measured_spectrum(*, grouped=False, dt=0.0625, segment=8):
    state = StateManager()
    loaded = DataService(state).load_event_list(
        str(OBSERVATION), "m82", file_grant=grant(OBSERVATION, "read")
    )
    assert loaded["success"], loaded
    result = SpectrumService(state).create_averaged_power_spectrum(
        "m82", dt, segment, norm="frac", output_name="parent",
        expected_dataset_id=state.get_event_identity("m82"),
    )
    assert result["success"], result
    original = state.get_spectrum_data("parent")
    if grouped:
        result = SpectrumService(state).rebin_spectrum(
            "parent", 2, output_name="groups", expected_result_id=original.result_identity["result_id"],
        )
        assert result["success"], result
        spectrum = state.get_spectrum_data("groups")
        name = "groups"
        min_freq, max_freq = 0.2, 7.8
        first = int(np.searchsorted(spectrum.freq, min_freq))
        stop = int(np.searchsorted(spectrum.freq, max_freq, side="right"))
        shape = float(original.m) * 2
    else:
        spectrum = original
        name = "parent"
        min_freq, max_freq = float(spectrum.freq[0]), float(spectrum.freq[4])
        first, stop = 0, 5
        shape = spectrum.m
    selected = spectrum.power[first:stop]
    noise = float(np.mean(selected))
    request = {
        "name": name, "expected_result_id": spectrum.result_identity["result_id"],
        "output_name": "fit", "model": "constant",
        "parameters": {
            "noise": {"value": noise, "lower": noise / 100, "upper": noise * 100, "fixed": False},
        },
        "min_freq": min_freq, "max_freq": max_freq,
        "starts": 1, "background": False,
    }
    if grouped:
        request["grouped_parent_id"] = original.result_identity["result_id"]
    fitted = ModelingService(state).fit(request)
    assert fitted["success"], fitted
    canonical = state.get_analysis_result("fit")
    np.testing.assert_array_equal(canonical["power"], selected)
    np.testing.assert_array_equal(canonical["input_snapshot"]["frequency_indices"], np.arange(first, stop))
    assert canonical["power"].dtype == selected.dtype
    assert fitted["data"] == psd_fit_projection(canonical)
    view = deepcopy(fitted["data"])
    rounded = np.asarray(selected, dtype=np.float64)
    np.testing.assert_array_equal(view["power"], rounded)
    # The likelihood uses the explicit model evaluation representation, while
    # the scientific archive must retain the original measured PSD values.
    expected = gamma.logpdf(rounded, shape, scale=canonical["model_power"] / shape).sum()
    np.testing.assert_allclose(canonical["statistics"]["log_likelihood"], expected, rtol=1e-12, atol=1e-10)
    if np.any(selected != rounded.astype(selected.dtype)):
        assert MARKER in canonical
        assert canonical[MARKER]["source_precision_bits"] == np.finfo(selected.dtype).nmant + 1
        assert WARNING in canonical["warnings"]
    else:
        assert MARKER not in canonical
    renderer = {
        "PSD Fitting": {
            "result": view,
            "resultInputs": deepcopy(view["settings"]["requested"]),
            "resultIdentity": {
                "resultId": view["result_id"],
                "backendSessionId": view["backend_session_id"],
                "backendGeneration": None,
                "completedAt": view["created_at"],
            },
            "warnings": list(view["warnings"]), "stale": False,
        }
    }
    return state, renderer


def test_native_power_fit_project_preserves_exact_source_and_renderer_projection(tmp_path, grant_session):
    grant_session.submit(_round_trip, tmp_path).result(timeout=60)


def _round_trip(tmp_path):
    state, renderer = _fit_measured_spectrum()
    source = state.get_spectrum_data("parent")
    fit = state.get_analysis_result("fit")
    path = tmp_path / "marked.srproj"
    saved = ProjectService(state).save(str(path), grant(path, "write"), renderer)
    assert saved["success"], saved
    original_bytes = path.read_bytes()
    with zipfile.ZipFile(path) as archive:
        manifest = verify(archive, allocating=True)
        fitted = manifest["state"]["$dict"]["analysis_results"]["$dict"]["fit"]["$dict"]
        descriptor = manifest["arrays"][fitted["power"]["$array_file"]]
        if MARKER in fit:
            assert descriptor["numeric_format"]["mantissa"] == np.finfo(np.longdouble).nmant
            assert "portable_file" not in descriptor
    restored = StateManager()
    reopened = ProjectService(restored).reopen(str(path), grant(path, "read"))
    assert reopened["success"], reopened
    assert reopened["data"]["renderer"] == renderer
    native = restored.get_analysis_result("fit")
    restored_source = restored.get_spectrum_data("parent")
    assert native["result_id"] == fit["result_id"]
    assert restored_source.result_identity == source.result_identity
    assert restored.get_event_identity("m82") == state.get_event_identity("m82")
    np.testing.assert_array_equal(restored.get_event_data("m82").time, reference_events().time)
    np.testing.assert_array_equal(restored.get_event_data("m82").gti, reference_events().gti)
    np.testing.assert_array_equal(restored_source.power, source.power)
    assert restored_source.power.dtype == source.power.dtype
    for field in ("freq", "power", "model_power", "ratio"):
        np.testing.assert_array_equal(native[field], fit[field])
        assert native[field].dtype == fit[field].dtype
    for name in fit["components"]:
        np.testing.assert_array_equal(native["components"][name], fit["components"][name])
        assert native["components"][name].dtype == fit["components"][name].dtype
    np.testing.assert_array_equal(native["input_snapshot"]["frequency_indices"], fit["input_snapshot"]["frequency_indices"])
    assert native["settings"] == fit["settings"]
    assert native["provenance"] == fit["provenance"]
    assert native["warnings"] == fit["warnings"]
    assert native.get(MARKER) == fit.get(MARKER)
    assert psd_fit_projection(native) == renderer["PSD Fitting"]["result"]
    output = tmp_path / "reopened-fit.ecsv"
    receipt = IOUtilityService(restored).export_object(
        "analysis_result", "fit", "ecsv", str(output), grant(output, "write"), native["result_id"],
    )
    assert receipt["success"], receipt
    table = Table.read(output, format="ascii.ecsv")
    for field in ("freq", "power", "model_power", "ratio"):
        np.testing.assert_array_equal(rebuild_column(table, field), native[field])
    if MARKER in native:
        assert "power_residual1" in table.colnames
        assert table.meta[MARKER] == native[MARKER]
    assert path.read_bytes() == original_bytes


def test_grouped_fit_project_uses_decoded_original_and_preserves_deleted_parent_history(tmp_path, grant_session):
    marked = grant_session.submit(_grouped_roundtrip, tmp_path).result(timeout=60)
    if marked:
        native_frequencies = tmp_path / "native-frequencies"
        native_frequencies.mkdir()
        grant_session.submit(_grouped_roundtrip, native_frequencies, dt=0.1, segment=6).result(timeout=60)


def _grouped_roundtrip(tmp_path, *, dt=0.0625, segment=8):
    state, renderer = _fit_measured_spectrum(grouped=True, dt=dt, segment=segment)
    original = state.get_spectrum_data("parent")
    groups = state.get_spectrum_data("groups")
    fit = state.get_analysis_result("fit")
    if MARKER in fit:
        assert fit[MARKER]["normalization_proof"] == "grouped_linear_native_exact"
    if dt == 0.1:
        assert fit["frequency_grid_encoding"]["grid"] == "grouped_linear_fourier_centers"
        assert np.any(groups.freq != np.asarray(groups.freq, dtype=np.float64).astype(groups.freq.dtype))
    complete = tmp_path / "complete.srproj"
    result = ProjectService(state).save(str(complete), grant(complete, "write"), renderer)
    assert result["success"], result
    recreated = StateManager()
    result = ProjectService(recreated).reopen(str(complete), grant(complete, "read"))
    assert result["success"], result
    assert result["data"]["renderer"] == renderer
    assert recreated.get_spectrum_data("parent").result_identity == original.result_identity
    np.testing.assert_array_equal(recreated.get_analysis_result("fit")["power"], fit["power"])
    assert recreated.get_analysis_result("fit")["power"].dtype == fit["power"].dtype
    if dt == 0.1:
        # Verify the native group source and fitted arrays survive actual
        # grant-bound archive and export, including extended residuals.
        reopened_groups = recreated.get_spectrum_data("groups")
        assert reopened_groups.result_identity == groups.result_identity
        for field in ("freq", "power", "unnorm_power", "power_err", "unnorm_power_err"):
            np.testing.assert_array_equal(getattr(reopened_groups, field), getattr(groups, field))
        export = tmp_path / "reopened-native-group-fit.ecsv"
        exported = IOUtilityService(recreated).export_object(
            "analysis_result", "fit", "ecsv", str(export), grant(export, "write"), fit["result_id"],
        )
        assert exported["success"], exported
        table = Table.read(export, format="ascii.ecsv")
        for field in ("freq", "power", "model_power", "ratio"):
            np.testing.assert_array_equal(rebuild_column(table, field), fit[field])
        assert table.meta[MARKER] == fit[MARKER]
        assert table.meta["frequency_grid_encoding"] == fit["frequency_grid_encoding"]

    assert state.remove_spectrum_data("parent")
    historical = tmp_path / "historical.srproj"
    result = ProjectService(state).save(str(historical), grant(historical, "write"), renderer)
    assert result["success"], result
    historical_bytes = historical.read_bytes()
    target = StateManager()
    # This is a genuine, unrelated live spectrum with the old original's
    # name. Reopening must consult only its decoded archive for source proof.
    target.add_event_data("other", reference_events())
    generated = SpectrumService(target).create_averaged_power_spectrum(
        "other", 0.0625, 8, norm="leahy", output_name="parent"
    )
    assert generated["success"], generated
    unrelated_id = target.get_spectrum_data("parent").result_identity["result_id"]
    assert unrelated_id != original.result_identity["result_id"]
    result = ProjectService(target).reopen(str(historical), grant(historical, "read"))
    assert result["success"], result
    assert result["data"]["merged"]
    assert result["data"]["renderer"] == renderer
    assert target.get_spectrum_data("parent").result_identity["result_id"] == unrelated_id
    restored = target.get_analysis_result("fit")
    np.testing.assert_array_equal(restored["power"], fit["power"])
    assert restored["power"].dtype == fit["power"].dtype
    assert restored["settings"] == fit["settings"]
    assert restored["result_id"] == fit["result_id"]
    assert target.get_spectrum_data("groups").result_identity == groups.result_identity

    request = deepcopy(restored["settings"]["requested"])
    request["output_name"] = "new-fit"
    result = ModelingService(target).fit(request)
    assert not result["success"], result
    assert target.get_analysis_result("new-fit") is None

    if MARKER in fit:
        # A missing original does not permit a different available grouped
        # scientific measurement under the preserved fit's parent identity.
        index = int(fit["input_snapshot"]["frequency_indices"][0])
        for field in ("power", "freq", "m", "k"):
            before = deepcopy(getattr(groups, field))
            if field in ("power", "freq"):
                values = getattr(groups, field)
                values[index] = np.nextafter(values[index], values.dtype.type(np.inf))
            else:
                setattr(groups, field, before + 1)
            refused = tmp_path / f"changed-groups-{field}.srproj"
            result = ProjectService(state).save(str(refused), grant(refused, "write"), renderer)
            assert not result["success"], (field, result)
            assert "archived grouped spectrum bins" in result["message"], (field, result)
            assert not refused.exists()
            setattr(groups, field, before)
        before = deepcopy(groups.result_identity)
        groups.result_identity["provenance"]["parameters"]["rebin_factor"] += 1
        refused = tmp_path / "changed-groups-lineage.srproj"
        result = ProjectService(state).save(str(refused), grant(refused, "write"), renderer)
        assert not result["success"], result
        assert "archived grouped spectrum bins" in result["message"], result
        assert not refused.exists()
        groups.result_identity = before
    assert historical.read_bytes() == historical_bytes
    return MARKER in fit


@pytest.mark.skipif(not WIDE, reason="Requires native wider-than-float64 measured PSD powers")
def test_marked_renderer_without_canonical_fit_retains_only_display_authority(tmp_path, grant_session):
    _run_marked_case(grant_session, _renderer_only, tmp_path)


def _renderer_only(tmp_path):
    state, renderer = _fit_measured_spectrum()
    view = renderer["PSD Fitting"]["result"]
    if MARKER not in view:
        return False
    validate_psd_fit(view, projection=True)
    with pytest.raises(ValueError):
        state.add_analysis_result("forged", deepcopy(view))
    assert state.remove_analysis_result("fit")
    path = tmp_path / "renderer-only.srproj"
    result = ProjectService(state).save(str(path), grant(path, "write"), renderer)
    assert result["success"], result
    restored = StateManager()
    result = ProjectService(restored).reopen(str(path), grant(path, "read"))
    assert result["success"], result
    assert result["data"]["renderer"] == renderer
    assert restored.get_analysis_result("fit") is None
    export = tmp_path / "unavailable.ecsv"
    result = IOUtilityService(restored).export_object(
        "analysis_result", "fit", "ecsv", str(export), grant(export, "write"), view["result_id"],
    )
    assert not result["success"], result
    assert not export.exists()
    return True


def _remove_power_declaration(record):
    del record[MARKER]
    del record["settings"]["effective"][MARKER]
    del record["provenance"]["parameters"][MARKER]
    record["warnings"].remove(WARNING)


def _alter_view(renderer, damage):
    wrapper = renderer["PSD Fitting"]
    view = wrapper["result"]
    if damage == "missing_marker":
        _remove_power_declaration(view)
        wrapper["warnings"].remove(WARNING)
    elif damage == "rounding_bound":
        marker = view[MARKER]
        marker["max_absolute_rounding_error"] = float(
            np.nextafter(marker["max_absolute_rounding_error"], np.inf)
        )
        view["settings"]["effective"][MARKER] = deepcopy(marker)
        view["provenance"]["parameters"][MARKER] = deepcopy(marker)
    else:
        view["created_at"] = (
            datetime.fromisoformat(view["created_at"]) + timedelta(seconds=1)
        ).isoformat()
        wrapper["resultIdentity"]["completedAt"] = view["created_at"]
    validate_psd_fit(view, projection=True)


def _run_marked_case(grant_session, worker, *args):
    if not grant_session.submit(worker, *args).result(timeout=60):
        pytest.skip("Measured PSD powers are already exactly representable in float64 on this runtime")


@pytest.mark.skipif(not WIDE, reason="Requires native wider-than-float64 measured PSD powers")
@pytest.mark.parametrize("damage", ["missing_marker", "rounding_bound", "completion_time"])
def test_marked_renderer_disagreement_refuses_save_and_checksum_valid_reopen(tmp_path, damage, grant_session):
    _run_marked_case(grant_session, _reject_view, tmp_path, damage)


def _reject_view(tmp_path, damage):
    state, renderer = _fit_measured_spectrum()
    if MARKER not in renderer["PSD Fitting"]["result"]:
        return False
    original = tmp_path / "original.srproj"
    saved = ProjectService(state).save(str(original), grant(original, "write"), renderer)
    assert saved["success"], saved
    original_bytes = original.read_bytes()
    changed = deepcopy(renderer)
    _alter_view(changed, damage)
    before = state.workspace_status()
    refused = tmp_path / "refused.srproj"
    result = ProjectService(state).save(str(refused), grant(refused, "write"), changed)
    assert not result["success"], result
    assert "renderer view differs from its canonical result" in result["message"], result
    assert state.workspace_status() == before
    assert not refused.exists()
    assert list(tmp_path.iterdir()) == [original]

    corrupt = tmp_path / "checksum-valid.srproj"
    with zipfile.ZipFile(original) as source, zipfile.ZipFile(corrupt, "x") as target:
        for name in source.namelist():
            contents = source.read(name)
            if name == "manifest.json":
                manifest = json.loads(contents)
                manifest["renderer"] = encode(changed)
                contents = json.dumps(manifest, allow_nan=False).encode()
            target.writestr(name, contents)
    with zipfile.ZipFile(corrupt) as archive:
        verify(archive, allocating=True)
    restored = StateManager()
    restored.add_event_data("existing", reference_events())
    before = restored.workspace_status()
    result = ProjectService(restored).reopen(str(corrupt), grant(corrupt, "read"))
    assert not result["success"], result
    assert "renderer view differs from its canonical result" in result["message"], result
    assert restored.workspace_status() == before
    assert restored.get_analysis_result("fit") is None
    assert original.read_bytes() == original_bytes
    return True


@pytest.mark.skipif(not WIDE, reason="Requires native wider-than-float64 measured PSD powers")
def test_marked_fit_refuses_changed_native_parent_before_publication(tmp_path, grant_session):
    _run_marked_case(grant_session, _reject_source, tmp_path)


def _reject_source(tmp_path):
    state, renderer = _fit_measured_spectrum()
    if MARKER not in renderer["PSD Fitting"]["result"]:
        return False
    source = state.get_spectrum_data("parent")
    fit = state.get_analysis_result("fit")
    original = np.array(fit["power"], copy=True)
    # Deliberately change a genuine stored native measurement by one native
    # ULP, small enough to leave the model's float64 view exactly unchanged.
    rounded = float(source.power[0])
    source.power[0] = np.nextafter(source.power[0], np.longdouble(np.inf))
    assert source.power[0] != original[0]
    assert float(source.power[0]) == rounded
    before = state.workspace_status()
    path = tmp_path / "changed-source.srproj"
    result = ProjectService(state).save(str(path), grant(path, "write"), renderer)
    assert not result["success"], result
    assert state.workspace_status() == before
    assert not path.exists()
    assert not list(tmp_path.iterdir())
    np.testing.assert_array_equal(fit["power"], original)
    return True


@pytest.mark.skipif(not WIDE, reason="Requires native wider-than-float64 measured PSD powers")
def test_native_fit_missing_power_declaration_refuses_save_and_reopen(tmp_path, grant_session):
    _run_marked_case(grant_session, _reject_undeclared, tmp_path)


def _reject_undeclared(tmp_path):
    state, renderer = _fit_measured_spectrum()
    if MARKER not in renderer["PSD Fitting"]["result"]:
        return False
    original = tmp_path / "original.srproj"
    saved = ProjectService(state).save(str(original), grant(original, "write"), {})
    assert saved["success"], saved
    original_bytes = original.read_bytes()

    canonical = state.get_analysis_result("fit")
    values = np.array(canonical["power"], copy=True)
    _remove_power_declaration(canonical)
    try:
        validate_psd_fit(canonical)
    except ValueError:
        pass
    else:
        raise AssertionError("Native nonportable powers without their declaration were accepted")
    before = state.workspace_status()
    refused = tmp_path / "refused.srproj"
    result = ProjectService(state).save(str(refused), grant(refused, "write"), {})
    assert not result["success"], result
    assert "power" in result["message"].lower()
    assert state.workspace_status() == before
    assert not refused.exists()
    assert list(tmp_path.iterdir()) == [original]
    np.testing.assert_array_equal(canonical["power"], values)

    corrupt = tmp_path / "undeclared.srproj"
    with zipfile.ZipFile(original) as source, zipfile.ZipFile(corrupt, "x") as target:
        for name in source.namelist():
            contents = source.read(name)
            if name == "manifest.json":
                manifest = json.loads(contents)
                fit = manifest["state"]["$dict"]["analysis_results"]["$dict"]["fit"]["$dict"]
                del fit[MARKER]
                del fit["settings"]["$dict"]["effective"]["$dict"][MARKER]
                del fit["provenance"]["$dict"]["parameters"]["$dict"][MARKER]
                fit["warnings"].remove(WARNING)
                contents = json.dumps(manifest, allow_nan=False).encode()
            target.writestr(name, contents)
    with zipfile.ZipFile(corrupt) as archive:
        verify(archive, allocating=True)
    restored = StateManager()
    restored.add_event_data("existing", reference_events())
    before = restored.workspace_status()
    result = ProjectService(restored).reopen(str(corrupt), grant(corrupt, "read"))
    assert not result["success"], result
    assert "power" in result["message"].lower()
    assert restored.workspace_status() == before
    assert restored.get_analysis_result("fit") is None
    assert original.read_bytes() == original_bytes
    return True
