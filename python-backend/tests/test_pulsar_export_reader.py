"""Independent acceptance-reader tests with hand-written public formats."""

from copy import deepcopy
import hashlib
import importlib.util
import json
from pathlib import Path

from astropy import units as u
from astropy.io import fits
from astropy.table import MaskedColumn, Table
import numpy as np
import pytest


_PATH = Path(__file__).resolve().parents[2] / "e2e/verify_pulsar_exports.py"
_SPEC = importlib.util.spec_from_file_location("verify_pulsar_exports", _PATH)
reader = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(reader)


def _reference():
    table = Table(
        {
            "index": np.arange(3, dtype=np.int64),
            "count": np.array([[2, 0, 4, 1], [3, 2, 0, 1], [1, 1, 1, 1]], dtype=np.int64),
            "exposure": np.array([[0.5, 0, 0.5, 0.5], [0.5] * 4, [1.0] * 4]),
        }
    )
    table["count"].unit = u.ct
    table["exposure"].unit = u.s
    mask = np.zeros((3, 4), dtype=bool)
    mask[0, 1] = True
    table["rate"] = MaskedColumn(
        [[4.0, 0, 8.0, 2.0], [6.0, 4.0, 0, 2.0], [1.0] * 4],
        mask=mask, unit=u.ct / u.s,
    )
    metadata = {
        "pulsar": {"reference_time": "300000000.123456789", "warnings": ["Keep gap"]},
        "result_identity": {"result_id": "pulsar-id", "backend_session_id": "session"},
    }
    return table, metadata


def _write(kind, path, table, metadata):
    if kind == "ecsv":
        table = table.copy(copy_data=True)
        table.meta = deepcopy(metadata)
        table.write(path, format="ascii.ecsv")
    elif kind == "fits":
        fits.HDUList([
            fits.PrimaryHDU(), fits.BinTableHDU(table),
            fits.BinTableHDU(Table({"JSON": [json.dumps(metadata)]}), name="METADATA"),
        ]).writeto(path)
    else:
        columns = {}
        for name in table.colnames:
            values = np.asarray(table[name]).astype(object)
            values[np.ma.getmaskarray(table[name])] = None
            columns[name] = values.tolist()
        path.write_text(json.dumps({
            "schema": "stingray-explorer.tabular.v1", "row_count": len(table),
            "columns": columns,
            "column_units": {
                name: str(table[name].unit) if table[name].unit else None
                for name in table.colnames
            },
            "metadata": metadata,
        }))


@pytest.mark.parametrize("kind", reader.FORMATS)
def test_public_formats_preserve_multidimensional_counts_exposure_and_missing_rate(tmp_path, kind):
    table, metadata = _reference()
    path = tmp_path / f"observation.{kind}"
    _write(kind, path, table, metadata)
    actual, actual_metadata = reader.read_export(kind, path)
    reader.assert_exact_export(table, metadata, actual, actual_metadata)


@pytest.mark.parametrize("mutation", ["numeric", "shape", "mask", "unit", "metadata"])
def test_exact_reader_rejects_lost_cells_missing_exposure_or_provenance(mutation):
    reference, metadata = _reference()
    changed, changed_metadata = reference.copy(copy_data=True), deepcopy(metadata)
    if mutation == "numeric":
        changed["count"][0, 2] += 1
    elif mutation == "shape":
        changed.replace_column("count", changed["count"][:, :-1])
    elif mutation == "mask":
        changed["rate"].mask[0, 1] = False
    elif mutation == "unit":
        changed["exposure"].unit = u.ms
    else:
        changed_metadata["pulsar"]["reference_time"] = "300000000.12345678"
    with pytest.raises(AssertionError):
        reader.assert_exact_export(reference, metadata, changed, changed_metadata)


def test_direct_exposure_matches_hand_integrated_partial_cycles_with_a_gap():
    # Relative phases: [0,.375] then [.625,1.25], at2cycles/s.
    actual = reader.direct_exposure([[10, 10.1875], [10.3125, 10.625]], 2, 10, [0, .25, .5, .75, 1])
    np.testing.assert_array_equal(actual, [.25, .0625, .0625, .125])


def test_direct_exposure_handles_negative_cycles_and_empty_intersections():
    actual = reader.direct_exposure([[-.25, .25]], 1, 0, [0, .25, .5, .75, 1])
    np.testing.assert_array_equal(actual, [.25, 0, 0, .25])
    np.testing.assert_array_equal(reader.direct_exposure([], 1, 0, [0, .5, 1]), [0, 0])


def test_phase_histogram_and_time_phase_matrix_preserve_boundaries_and_zero_exposure():
    events = [0, .125, .25, 1, 1.125, 1.25]
    edges, times = [0, .25, .5, .75, 1], [0, .5, 1, 1.5]
    counts = reader.direct_counts(events, 1, 0, edges)
    np.testing.assert_array_equal(counts, [4, 2, 0, 0])
    matrix, exposure = reader.direct_phaseogram(events, [[0, .5], [1, 1.5]], 1, 0, edges, times)
    np.testing.assert_array_equal(matrix, [[2, 1, 0, 0], [0, 0, 0, 0], [2, 1, 0, 0]])
    np.testing.assert_array_equal(exposure, [[.25, .25, 0, 0], [0, 0, 0, 0], [.25, .25, 0, 0]])


def test_phase_subtraction_at_large_epoch_matches_decimal_oracle():
    events = np.array([300000000.125, 300000000.375, 300000000.625])
    actual = reader.phase_coordinates(events, 3.125, "300000000.123456789")
    expected = reader.decimal_phase_coordinates(events, 3.125, "300000000.123456789")
    np.testing.assert_allclose(actual, expected, rtol=0, atol=3e-11)


def test_independent_z2_event_sum_has_known_coherent_and_uniform_values():
    assert reader.direct_z2([0, 1, 2, 3], 1, 0, 2) == pytest.approx(16)
    assert reader.direct_z2([0, .25, .5, .75], 1, 0, 1) == pytest.approx(0, abs=1e-28)
    assert reader.direct_binned_z2([4, 0, 0, 0], [.125, .375, .625, .875], 2) == pytest.approx(16)


def test_independent_epoch_folding_statistic_has_hand_calculated_value():
    assert reader.direct_ef([1, 1, 1, 1]) == 0
    assert reader.direct_ef([4, 0, 0, 0]) == 12


@pytest.mark.parametrize("statistic", [2000.0, 10000.0, 1000000.0])
@pytest.mark.parametrize("degrees", [2, 4])
def test_scaled_tail_quadrature_retains_log_probabilities_after_linear_underflow(statistic, degrees):
    expected = -statistic / 2 if degrees == 2 else np.log1p(statistic / 2) - statistic / 2
    assert reader.chi_square_log_tail(statistic, degrees) == pytest.approx(expected, rel=1e-13, abs=1e-11)


def test_reader_does_not_import_any_application_scientific_or_format_module():
    source = _PATH.read_text()
    assert "from services" not in source
    assert "from stingray" not in source
    assert "import stingray" not in source


def _source_snapshot():
    events = np.array([300000000.125, 300000001.125, 300000001.25])
    gti = np.array([[300000000.0, 300000002.0]])
    def encode(array):
        return {"encoding": "exact-decimal-numeric-array.v1", "dtype": array.dtype.str,
                "shape": list(array.shape), "decimal": [str(value) for value in array.flat]}
    metadata = {"mjdref": 58000.125, "timesys": "TT", "timeref": "LOCAL",
                "ephem": None, "barycentric_correction_applied": False}
    fixture = {"event_times": events.tolist(), "gti": gti.tolist(),
               "timing_metadata": metadata,
               "event_times_float64_le_sha256": hashlib.sha256(events.astype("<f8").tobytes()).hexdigest()}
    snapshot = {"identity": {"name": "coherent", "result_id": "id", "backend_session_id": "session"},
                "time": encode(events), "gti": encode(gti),
                "metadata": {**metadata, "mjdref": "58000.125"}, "source_digest": "a" * 64}
    return snapshot, fixture


def test_exact_decimal_snapshot_binds_every_fixture_photon_and_timing_metadata():
    snapshot, fixture = _source_snapshot()
    report = reader.verify_source_snapshot(snapshot, fixture)
    assert report["event_times_checked"] == 3
    assert report["gti_intervals_checked"] == 1


@pytest.mark.parametrize("timesys,timeref", [("tt", "local"), ("TDT", "LOCAL"), ("TT", "Local")])
def test_fixture_timebase_matching_accepts_native_case_and_recognized_aliases(timesys, timeref):
    snapshot, fixture = _source_snapshot()
    snapshot["metadata"].update(timesys=timesys, timeref=timeref)
    original = deepcopy(snapshot["metadata"])
    reader.verify_source_snapshot(snapshot, fixture)
    assert snapshot["metadata"] == original


def test_native_case_is_still_exactly_preserved_between_export_formats():
    reference, metadata = _reference()
    metadata["pulsar"]["timesys"] = "tt"
    changed_metadata = deepcopy(metadata)
    changed_metadata["pulsar"]["timesys"] = "TT"
    with pytest.raises(AssertionError, match="metadata changed"):
        reader.assert_exact_export(reference, metadata, reference, changed_metadata)


def test_real_dataservice_fits_ingestion_and_native_json_export_match_declared_fixture(tmp_path, monkeypatch):
    # These are real production ingress/export calls under synthetic temporary
    # file-grant credentials.  Expected photons and timing declarations come
    # from the independent fixture, never from an application timing kernel.
    from services.data_service import DataService
    from services.io_utility_service import IOUtilityService
    from services.pulsar_products import capture_pulsar_source_snapshot, _export_snapshot
    from services.state_manager import StateManager
    from services.utility_helpers import issue_file_grant

    fixture_path = _PATH.parent / "create_pulsar_fixture.py"
    spec = importlib.util.spec_from_file_location("independent_pulsar_fixture", fixture_path)
    fixture_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixture_module)
    selected = tmp_path / "coherent.evt"
    fixture = fixture_module.create_fixture(selected)
    monkeypatch.setenv("STINGRAY_FILE_GRANT_SECRET", "synthetic-pulsar-reader-grant-secret-with-more-than-32-characters")
    state = StateManager()
    loaded = DataService(state).load_event_list(str(selected), "coherent", fmt="ogip", high_precision=True, file_grant=issue_file_grant(str(selected), access="read").grant)
    assert loaded["success"] is True, loaded
    events = state.get_event_data("coherent")
    identity = {"name": "coherent", "result_id": state.get_event_identity("coherent"), "backend_session_id": state.session_id}
    snapshot = _export_snapshot(capture_pulsar_source_snapshot(events, identity))
    raw_timesys = snapshot["metadata"]["timesys"]
    assert raw_timesys.lower() == "tt"
    assert snapshot["metadata"]["timeref"].lower() == "local"
    report = reader.verify_source_snapshot(snapshot, fixture)
    assert report["event_times_checked"] == fixture["photons"]
    assert snapshot["metadata"]["timesys"] == raw_timesys
    destination = tmp_path / "native-source.json"
    exported = IOUtilityService(state).export_object("event_list", "coherent", "json", str(destination), issue_file_grant(str(destination), access="write").grant)
    assert exported["success"] is True, exported
    native_report = reader.verify_source_export(destination, fixture, identity)
    assert native_report["native_event_times_checked"] == fixture["photons"]


@pytest.mark.parametrize("mutation", ["event", "gti", "epoch", "system", "correction"])
def test_source_snapshot_reader_rejects_coherent_source_or_timebase_changes(mutation):
    snapshot, fixture = _source_snapshot()
    if mutation == "event":
        snapshot["time"]["decimal"][1] = "300000001.25"
    elif mutation == "gti":
        snapshot["gti"]["decimal"][1] = "300000003"
    elif mutation == "epoch":
        snapshot["metadata"]["mjdref"] = "58000.126"
    elif mutation == "system":
        snapshot["metadata"]["timesys"] = "TDB"
    else:
        snapshot["metadata"]["timeref"] = "SOLARSYSTEM"
    with pytest.raises(AssertionError):
        reader.verify_source_snapshot(snapshot, fixture)


def _hand_product(kind):
    """Three photons over two complete cycles, written without app helpers."""
    snapshot, fixture = _source_snapshot()
    fixture.update(schema="stingray-explorer.independent-pulsar-fixture.v1", photons=3, frequency=1.0)
    epoch = "300000000"
    effective = {"reference_time": epoch, "nbin": 4}
    inference = {
        "local_p_values": [None], "local_log_p_values": [None],
        "local_probability_status": ["unavailable_sparse_asymptotic_reference"],
        "global_p_value": None, "independent_trials": None,
        "global_probability_status": "unavailable_without_search_calibration",
        "null_model": "homogeneous_poisson_with_uniform_phase_exposure",
        "approximation": "asymptotic_chi_square", "interpretation": "Descriptive only",
    }
    if kind == "search":
        effective.update(frequency_min=.5, frequency_max=1.5, frequency_count=3, method="epoch_folding", nharm=1)
    else:
        effective["frequency"] = 1.0
        if kind == "phaseogram":
            effective["nt"] = 4
    request = {"event_list_name": "coherent", "expected_event_list_id": "id", "output_name": kind, **effective}
    record = {
        "schema": f"stingray-explorer.pulsar-{kind}.v1", "kind": f"pulsar_{kind}",
        "name": kind, "result_id": f"{kind}-id", "backend_session_id": "session",
        "created_at": "2026-11-16T12:00:00+00:00", "source_event_list": snapshot["identity"],
        "input_snapshot": snapshot, "settings": {"requested": request, "effective": effective},
        "algorithm": "constant_frequency_explicit_gti_photon_timing_v1",
        "warnings": [], "limitations": ["No barycentric correction is performed."],
        "public_api_calls": ["stingray.pulse.pulsar.fold_events"],
        "provenance": {"operation": f"pulsar_{kind}", "versions": {key: "test" for key in ("python", "stingray", "numpy", "scipy", "astropy")}},
        "input_summary": {"input_event_count": 3, "selected_event_count": 3, "excluded_event_count": 0,
                          "gti_count": 1, "input_gti_count": 1, "reference_time": epoch,
                          "gti_convention": "[start, stop)", "input_sorted": True,
                          "observed_duration": 2.0, "elapsed_duration": 2.0},
        "inference": inference, "candidates": [],
    }
    if kind == "search":
        statistics = np.array([11 / 3, 11 / 3, 1.0])
        counts = np.array([[1, 0, 2, 0], [2, 1, 0, 0], [1, 0, 1, 1]])
        for key in ("local_p_values", "local_log_p_values", "local_probability_status"):
            inference[key] = inference[key] * 3
        record["candidates"] = [{"rank": 1, "index": 1, "frequency": 1.0,
                                 "statistic": 11 / 3, "local_p_value": None,
                                 "local_probability_status": "unavailable_sparse_asymptotic_reference"}]
        table = Table({"index": np.arange(3), "frequencies": [.5, 1.0, 1.5], "statistics": statistics,
                       "count_profiles": counts, "exposure_profiles": np.full((3, 4), .5),
                       "phase_exposure_uniform": np.ones(3, dtype=np.uint8)})
        for name in ("local_p_values", "local_log_p_values"):
            table[name] = MaskedColumn(np.zeros(3), mask=np.ones(3, dtype=bool))
        auxiliary = {"harmonic_cos_sums": [[], [], []], "harmonic_sin_sums": [[], [], []]}
    else:
        counts, exposure = np.array([2, 1, 0, 0]), np.full(4, .5)
        rate, error = counts / exposure, np.sqrt(counts) / exposure
        record["statistic"] = 11 / 3
        profile = {"phase_edges": [0, .25, .5, .75, 1], "phase_centers": [.125, .375, .625, .875],
                   "counts": counts.tolist(), "exposure": exposure.tolist(),
                   "rate": rate.tolist(), "rate_error": error.tolist(), "valid_exposure": [True] * 4}
        if kind == "fold":
            table = Table({"index": np.arange(4), "phase_centers": profile["phase_centers"], "counts": counts,
                           "exposure": exposure, "rate": rate, "rate_error": error,
                           "valid_exposure": np.ones(4, dtype=np.uint8)})
            auxiliary = {"phase_edges": profile["phase_edges"]}
        else:
            matrix = np.array([[1, 0, 0, 0], [0, 0, 0, 0], [1, 1, 0, 0], [0, 0, 0, 0]])
            window = np.array([[.25, .25, 0, 0], [0, 0, .25, .25], [.25, .25, 0, 0], [0, 0, .25, .25]])
            valid = window > 0
            table = Table({"index": np.arange(4), "time_centers": [.25, .75, 1.25, 1.75],
                           "counts_matrix": matrix, "exposure_matrix": window})
            table["rate_matrix"] = MaskedColumn(np.divide(matrix, window, out=np.zeros_like(window), where=valid), mask=~valid)
            table["rate_error_matrix"] = MaskedColumn(np.divide(np.sqrt(matrix), window, out=np.zeros_like(window), where=valid), mask=~valid)
            table["valid_exposure_matrix"] = valid.astype(np.uint8)
            auxiliary = {**profile, "time_edges": [0, .5, 1, 1.5, 2]}
    for name in table.colnames:
        table[name].unit = u.Hz if name == "frequencies" else u.ct if name in {"counts", "counts_matrix", "count_profiles"} else u.s if name in {"time_centers", "exposure", "exposure_matrix", "exposure_profiles"} else u.ct / u.s if name in {"rate", "rate_error", "rate_matrix", "rate_error_matrix"} else u.dimensionless_unscaled
    metadata = {"pulsar_product": {**record, "axes_and_auxiliary_arrays": auxiliary},
                "result_identity": {key: record[key] for key in ("schema", "kind", "result_id", "backend_session_id", "source_event_list", "settings", "warnings", "provenance")}}
    return table, metadata, fixture


@pytest.mark.parametrize("kind", reader.KINDS)
@pytest.mark.parametrize("format_name", reader.FORMATS)
def test_full_hand_written_products_verify_physics_and_nullable_public_files(tmp_path, kind, format_name):
    table, metadata, fixture = _hand_product(kind)
    path = tmp_path / f"{kind}.{format_name}"
    _write(format_name, path, table, metadata)
    actual, actual_metadata = reader.read_export(format_name, path)
    record, report = reader.verify_product(kind, actual, actual_metadata, fixture)
    assert report["event_times_checked"] == 3
    assert record["source_event_list"]["result_id"] == "id"


@pytest.mark.parametrize("mutation", ["counts", "exposure", "probability", "source", "candidate", "unit", "fractional_counts"])
def test_product_oracle_rejects_coherent_but_wrong_physics_or_inference(mutation):
    table, metadata, fixture = _hand_product("search")
    if mutation == "counts":
        table["count_profiles"][1] = [1, 2, 0, 0]
    elif mutation == "exposure":
        table["exposure_profiles"][1] = [.51, .49, .5, .5]
    elif mutation == "probability":
        metadata["pulsar_product"]["inference"]["global_p_value"] = .01
    elif mutation == "source":
        metadata["pulsar_product"]["input_snapshot"]["time"]["decimal"][1] = "300000001.25"
    elif mutation == "candidate":
        metadata["pulsar_product"]["candidates"][0]["frequency"] = .5
    elif mutation == "unit":
        table["exposure_profiles"].unit = u.ms
    else:
        table.replace_column("count_profiles", table["count_profiles"].astype(float))
    with pytest.raises(AssertionError):
        reader.verify_product("search", table, metadata, fixture)


def test_complete_reader_accepts_three_format_roundtrip_without_application_modules(tmp_path):
    baselines, paths = {}, {}
    for kind in reader.KINDS:
        table, metadata, fixture = _hand_product(kind)
        paths[kind] = {}
        for format_name in reader.FORMATS:
            path = tmp_path / f"{kind}.{format_name}"
            _write(format_name, path, table, metadata)
            paths[kind][format_name] = path
        baselines[kind] = paths[kind]["json"]
    fixture_path = tmp_path / "fixture.json"
    fixture_path.write_text(json.dumps(fixture))
    report = reader.validate_exports(fixture_path, baselines, paths)
    assert report["status"] == "passed"
    assert len(report["exports"]) == 9
    assert report["candidate_handoff_frequency"] == 1
