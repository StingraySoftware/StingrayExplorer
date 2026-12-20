"""Independent acceptance-reader tests with measured mission data and public formats."""

import ast
from copy import deepcopy
from decimal import Decimal
from functools import lru_cache
import hashlib
import importlib.util
import json
from pathlib import Path

from astropy import units as u
from astropy.io import fits
from astropy.table import MaskedColumn, Table
import numpy as np
import pytest
from stingray.pulse.pulsar import ef_profile_stat, pulse_phase
from tests.mission_nicer import checked_observation as checked_nicer
from tests.mission_nustar import magnetar_events, observation_path
from tests.mission_rxte import reference_events as rxte_events
from tests.mission_session import grant, grant_session as grant_session
from tests.test_nustar_pulsar_workflow import independent_exposure


_PATH = Path(__file__).resolve().parents[2] / "e2e/verify_pulsar_exports.py"
_SPEC = importlib.util.spec_from_file_location("verify_pulsar_exports", _PATH)
reader = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(reader)


@lru_cache(maxsize=1)
def _nicer_sample():
    """Three measured NICER photons in an explicitly selected 2 s interval.

    Rebase by whole days in the observed native clock precision. Select three
    separated, recorded row indices to exercise sparse profiles and preserve
    the independent native time values as well as their portable wire view.
    """
    times, _, _, gtis = checked_nicer()
    offset = np.floor(gtis[0, 0] / 86400) * 86400
    start = np.ceil(gtis[0, 0])
    assert start + 2 < gtis[0, 1]
    chosen = times[(times >= start) & (times < start + 2)][[0, 5, 8]] - offset
    gti = np.array([[start - offset, start - offset + 2]], dtype=chosen.dtype)
    mjdref = str(Decimal("56658.000777592592592593") + int(offset / 86400))
    return chosen, gti, mjdref


def _gapped_nicer():
    times, _, _, gtis = checked_nicer()
    start = np.ceil(gtis[0, 0])
    intervals = np.array([[start, start + .5], [start + 1, start + 1.5]])
    assert intervals[-1, 1] < gtis[0, 1]
    keep = np.any((times[:, None] >= intervals[:, 0]) & (times[:, None] < intervals[:, 1]), axis=1)
    return np.asarray(times[keep] - start, dtype=float), np.asarray(intervals - start, dtype=float)


def _phaseogram_exposure(gtis, edges, frequency, nbin):
    rows = []
    for lo, hi in zip(edges[:-1], edges[1:], strict=True):
        live = gtis[(gtis[:, 1] > lo) & (gtis[:, 0] < hi)]
        clipped = np.column_stack((np.maximum(lo, live[:, 0]), np.minimum(hi, live[:, 1])))
        rows.append(independent_exposure(clipped, frequency, nbin))
    return np.asarray(rows)


def _reference():
    events, gtis = _gapped_nicer()
    phase_edges = np.linspace(0, 1, 5)
    time_edges = np.linspace(0, 1.5, 4)
    counts = np.histogram2d(events, pulse_phase(events, 1), bins=(time_edges, phase_edges))[0].astype(np.int64)
    exposure = _phaseogram_exposure(gtis, time_edges, 1, 4)
    table = Table(
        {
            "index": np.arange(3, dtype=np.int64),
            "count": counts,
            "exposure": exposure,
        }
    )
    table["count"].unit = u.ct
    table["exposure"].unit = u.s
    mask = exposure == 0
    table["rate"] = MaskedColumn(
        np.divide(counts, exposure, out=np.zeros_like(exposure), where=~mask),
        mask=mask, unit=u.ct / u.s,
    )
    metadata = {
        "pulsar": {"reference_time": "0", "warnings": ["Keep gap"]},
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
        row, column = np.argwhere(changed["rate"].mask)[0]
        changed["rate"].mask[row, column] = False
    elif mutation == "unit":
        changed["exposure"].unit = u.ms
    else:
        changed_metadata["pulsar"]["reference_time"] = "0.000000001"
    with pytest.raises(AssertionError):
        reader.assert_exact_export(reference, metadata, changed, changed_metadata)


def test_direct_exposure_matches_hand_integrated_partial_cycles_with_a_gap():
    # Relative phases: [0,.375] then [.625,1.25], at2cycles/s.
    start = float(rxte_events().gti[0, 0])
    epoch = str(Decimal.from_float(start))
    actual = reader.direct_exposure([[start, start + .1875], [start + .3125, start + .625]], 2, epoch, [0, .25, .5, .75, 1])
    np.testing.assert_array_equal(actual, [.25, .0625, .0625, .125])


def test_direct_exposure_handles_negative_cycles_and_empty_intersections():
    start = float(rxte_events().gti[0, 0])
    epoch = str(Decimal.from_float(start + .25))
    actual = reader.direct_exposure([[start, start + .5]], 1, epoch, [0, .25, .5, .75, 1])
    np.testing.assert_array_equal(actual, [.25, 0, 0, .25])
    np.testing.assert_array_equal(reader.direct_exposure([], 1, 0, [0, .5, 1]), [0, 0])


def test_direct_exposure_conserves_measured_nustar_late_phaseogram_window():
    # Actual 153-GTI FPMA observation and strongest candidate from the prior
    # package's 1041-grid measured search. A late clipped phaseogram bin
    # exposed cancellation in the independent cumulative phase primitive.
    observed = magnetar_events()
    intervals = np.asarray(observed.gti - np.longdouble(133623621), dtype=float)
    time_edges = np.linspace(intervals[0, 0], intervals[-1, 1], 513)
    lower, upper = time_edges[358:360]
    clipped = np.column_stack((np.maximum(intervals[:, 0], lower), np.minimum(intervals[:, 1], upper)))
    clipped = clipped[clipped[:, 1] > clipped[:, 0]]
    assert len(clipped) == 1
    frequency = 0.11507925733207715
    expected = independent_exposure(clipped, frequency, 64)
    actual = reader.direct_exposure(clipped, frequency, "0", np.arange(65)/64)
    np.testing.assert_allclose(actual, expected, rtol=2e-12, atol=2e-11)
    np.testing.assert_allclose(actual.sum(), np.diff(clipped).sum(), rtol=1e-13, atol=1e-12)


def test_phase_histogram_and_time_phase_matrix_preserve_boundaries_and_zero_exposure():
    events, gtis = _gapped_nicer()
    edges, times = [0, .25, .5, .75, 1], [0, .5, 1, 1.5]
    counts = reader.direct_counts(events, 1, 0, edges)
    phases = pulse_phase(events, 1)
    np.testing.assert_array_equal(counts, np.histogram(phases, edges)[0])
    matrix, exposure = reader.direct_phaseogram(events, gtis, 1, 0, edges, times)
    np.testing.assert_array_equal(matrix, np.histogram2d(events, phases, bins=(times, edges))[0])
    np.testing.assert_array_equal(matrix[1], 0)
    np.testing.assert_array_equal(exposure, [[.25, .25, 0, 0], [0, 0, 0, 0], [.25, .25, 0, 0]])
    # Move a display edge onto an unchanged measured photon. The boundary
    # belongs to the later row, while the observing windows stay unchanged.
    boundary = events[events >= 1][0]
    moved = [0, .5, boundary, 1.5]
    matrix, _ = reader.direct_phaseogram(events, gtis, 1, 0, edges, moved)
    np.testing.assert_array_equal(matrix, np.histogram2d(events, phases, bins=(moved, edges))[0])
    assert matrix[1].sum() == 0 and matrix[2].sum() == np.count_nonzero(events >= boundary)


def test_phase_subtraction_at_large_epoch_matches_decimal_oracle():
    events = np.asarray(rxte_events().time[:3], dtype=float)
    epoch = str(Decimal.from_float(events[0]) - Decimal("0.00123456789"))
    actual = reader.phase_coordinates(events, 3.125, epoch)
    expected = reader.decimal_phase_coordinates(events, 3.125, epoch)
    np.testing.assert_allclose(actual, expected, rtol=0, atol=3e-11)


def test_independent_z2_event_sum_has_known_coherent_and_uniform_values():
    events = np.asarray(rxte_events().time, dtype=float)
    events -= events[0]
    fine_phases = pulse_phase(events, 2**20)
    coherent = events[fine_phases == 0][:4]
    assert len(coherent) == 4
    assert reader.direct_z2(coherent, 2**20, 0, 2) == pytest.approx(16)
    quarter_phases = pulse_phase(events, 2**18)
    uniform = [events[quarter_phases == phase][0] for phase in (0, .25, .5, .75)]
    assert reader.direct_z2(uniform, 2**18, 0, 1) == pytest.approx(0, abs=1e-28)
    profile = reader.direct_counts(coherent, 2**20, 0, np.linspace(0, 1, 5))
    assert reader.direct_binned_z2(profile, [.125, .375, .625, .875], 2) == pytest.approx(16)


def test_independent_epoch_folding_statistic_has_hand_calculated_value():
    events = np.asarray(rxte_events().time, dtype=float)
    phases = pulse_phase(events - events[0], 2**18)
    uniform = np.histogram([phases[phases == phase][0] for phase in (0, .25, .5, .75)], np.linspace(0, 1, 5))[0]
    aliased = np.histogram(phases[phases == 0][:4], np.linspace(0, 1, 5))[0]
    assert reader.direct_ef(uniform) == 0
    assert reader.direct_ef(aliased) == 12


@pytest.mark.parametrize("statistic", [2000.0, 10000.0, 1000000.0])
@pytest.mark.parametrize("degrees", [2, 4])
def test_scaled_tail_quadrature_retains_log_probabilities_after_linear_underflow(statistic, degrees):
    expected = -statistic / 2 if degrees == 2 else np.log1p(statistic / 2) - statistic / 2
    assert reader.chi_square_log_tail(statistic, degrees) == pytest.approx(expected, rel=1e-13, abs=1e-11)


def test_measured_scaled_tail_quadrature_is_stable_under_strict_underflow_policy(tmp_path):
    from stingray.pulse.pulsar import z_n_events

    spec = importlib.util.spec_from_file_location(
        "fixture_creator", _PATH.with_name("create_pulsar_fixture.py")
    )
    creator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(creator)
    measured = creator.create_fixture(
        tmp_path / "measured-stress.evt",
        source=observation_path(),
        probability_stress=True,
    )
    assert measured["photons"] == 790
    assert len(measured["gti"]) == 45
    frequency = measured["frequency"]
    epoch = measured["reference_time"]
    statistic = reader.direct_z2(measured["event_times"], frequency, epoch, 2)
    relative = np.asarray(measured["event_times"], dtype=float) - float(epoch)
    direct = z_n_events(pulse_phase(relative, frequency), 2)
    np.testing.assert_allclose(statistic, direct, rtol=2e-12)
    expected = np.log1p(statistic / 2) - statistic / 2
    assert expected < -1000
    with np.errstate(under="raise"):
        policy = np.geterr()
        actual = reader.chi_square_log_tail(statistic, 4)
        assert np.geterr() == policy
    assert actual == pytest.approx(expected, rel=3e-15, abs=2e-10)


def test_reader_does_not_import_any_application_scientific_or_format_module():
    tree = ast.parse(_PATH.read_text())
    independent_modules = {
        "argparse", "astropy", "decimal", "fractions", "hashlib", "json",
        "numpy", "pathlib", "re", "scipy",
    }
    stingray_comparisons = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "The reader must not import relative application modules"
            if node.module == "stingray.pulse.pulsar":
                stingray_comparisons.append(node)
                assert {alias.name for alias in node.names} == {
                    "ef_profile_stat", "phase_exposure", "pulse_phase", "z_n_events",
                }
                continue
            modules = [node.module]
        else:
            continue
        for module in modules:
            assert module.split(".", 1)[0] in independent_modules, module

    # Public Stingray comparisons are scoped to measured-product verification.
    # The independent histogram, exposure and statistic functions cannot
    # import them or application scientific/format modules.
    verifier = next(node for node in tree.body
                    if isinstance(node, ast.FunctionDef) and node.name == "verify_product")
    measured_branch = next(node for node in verifier.body
                           if isinstance(node, ast.If) and isinstance(node.test, ast.Name)
                           and node.test.id == "measured")
    assert len(stingray_comparisons) == 1
    assert stingray_comparisons[0] in measured_branch.body


def _source_snapshot():
    events, gti, mjdref = _nicer_sample()
    def encode(array):
        return {"encoding": "exact-decimal-numeric-array.v1", "dtype": array.dtype.str,
                "shape": list(array.shape), "decimal": [str(value) for value in array.flat]}
    metadata = {"mjdref": mjdref, "timesys": "TT", "timeref": "LOCAL",
                "dt": 4e-8, "ephem": None, "barycentric_correction_applied": False}
    fixture = {"event_times": events.astype(np.float64).tolist(),
               "gti": gti.astype(np.float64).tolist(),
               "native_clock": {"significand_bits": np.finfo(events.dtype).nmant + 1,
                                "time": encode(events), "gti": encode(gti)},
               "timing_metadata": metadata,
               "event_times_float64_le_sha256": hashlib.sha256(events.astype("<f8").tobytes()).hexdigest()}
    snapshot = {"identity": {"name": "coherent", "result_id": "id", "backend_session_id": "session"},
                "time": encode(events), "gti": encode(gti),
                "metadata": metadata.copy(), "source_digest": fixture["event_times_float64_le_sha256"]}
    return snapshot, fixture


def test_exact_decimal_snapshot_binds_every_fixture_photon_and_timing_metadata():
    snapshot, fixture = _source_snapshot()
    report = reader.verify_source_snapshot(snapshot, fixture)
    assert report["event_times_checked"] == 3
    assert report["gti_intervals_checked"] == 1


def test_native_clock_snapshot_rejects_a_native_tick_change():
    snapshot, fixture = _source_snapshot()
    observed, _ = _nicer_sample()[:2]
    value = observed[1]
    changed = np.nextafter(value, observed.dtype.type(np.inf))
    if np.float64(changed) != np.float64(value):
        changed = np.nextafter(value, observed.dtype.type(-np.inf))
    snapshot["time"]["decimal"][1] = str(changed)
    if np.finfo(observed.dtype).nmant > np.finfo(np.float64).nmant:
        assert np.float64(changed) == np.float64(value)
    with pytest.raises(AssertionError):
        reader.verify_source_snapshot(snapshot, fixture)


def test_native_clock_fixture_rejects_an_incompatible_significand():
    snapshot, fixture = _source_snapshot()
    fixture["native_clock"]["significand_bits"] += 1
    with pytest.raises(AssertionError):
        reader.verify_source_snapshot(snapshot, fixture)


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


def test_real_dataservice_fits_ingestion_and_native_json_export_match_observation(tmp_path, grant_session):
    grant_session.submit(_real_source_export, tmp_path).result()


def _real_source_export(tmp_path):
    # Actual FPMA source selection with original TT LOCAL mission time,
    # real file-grant ingress and independent native JSON readback.
    from services.data_service import DataService
    from services.io_utility_service import IOUtilityService
    from services.project_service import ProjectService
    from services.pulsar_products import capture_pulsar_source_snapshot, _export_snapshot
    from services.state_manager import StateManager
    expected = magnetar_events()
    original = observation_path()
    selected = tmp_path / "coherent.evt"
    with fits.open(original) as hdus:
        header = hdus["EVENTS"].header
        mjdref_components = {key: header[key] for key in ("MJDREFI", "MJDREFF")}
        rows = hdus["EVENTS"].data
        radius = 60 / (abs(hdus["EVENTS"].header["TCDLT38"]) * 3600)
        region = (rows["X"] - 500.5)**2 + (rows["Y"] - 500.5)**2 <= radius**2
        energy = 1.62 + 0.04 * rows["PI"]
        gti = hdus["GTI"].data
        live = np.zeros(len(rows), dtype=bool)
        for start, stop in zip(gti["START"], gti["STOP"], strict=True):
            live |= (rows["TIME"] >= start) & (rows["TIME"] < stop)
        keep = region & (energy >= 3) & (energy < 79) & live
        np.testing.assert_array_equal(rows["TIME"][keep], expected.time)
        np.testing.assert_array_equal(rows["PI"][keep], expected.pi)
        hdus["EVENTS"].data = rows[keep]
        hdus.writeto(selected, checksum=True)
    fixture = {
        "schema": reader.MEASURED_SCHEMA,
        "event_times": np.asarray(expected.time, dtype=float).tolist(),
        "event_pi": np.asarray(expected.pi).tolist(),
        "gti": np.asarray(expected.gti, dtype=float).tolist(),
        "timing_metadata": {
            "mjdref": mjdref_components["MJDREFI"] + mjdref_components["MJDREFF"],
            "mjdref_components": mjdref_components, "timesys": "TT", "timeref": "LOCAL",
            "ephem": None, "barycentric_correction_applied": False, "clockapp": False,
        },
        "event_times_float64_le_sha256": hashlib.sha256(
            np.asarray(expected.time, dtype="<f8").tobytes()
        ).hexdigest(),
        "photons": len(expected.time),
    }
    state = StateManager()
    loaded = DataService(state).load_event_list(str(selected), "coherent", fmt="ogip", high_precision=True, file_grant=grant(selected, "read"))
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
    exported = IOUtilityService(state).export_object("event_list", "coherent", "json", str(destination), grant(destination, "write"), identity["result_id"])
    assert exported["success"] is True, exported
    native_report = reader.verify_source_export(destination, fixture, identity)
    assert native_report["native_event_times_checked"] == fixture["photons"]
    # A fresh project session retains the source identity and scientific data,
    # while the next file export records its own exporting backend session.
    project = tmp_path / "source.srproj"
    assert ProjectService(state).save(str(project), grant(project, "write"), {})["success"]
    restored = StateManager()
    assert ProjectService(restored).reopen(str(project), grant(project, "read"))["success"]
    assert restored.get_event_identity("coherent") == identity["result_id"]
    after_path = tmp_path / "restored-native-source.json"
    after = IOUtilityService(restored).export_object("event_list", "coherent", "json", str(after_path), grant(after_path, "write"), identity["result_id"])
    assert after["success"], after
    restored_report = reader.verify_source_export(after_path, fixture, identity)
    assert restored_report["native_export_session_id"] == restored.session_id
    continuity = reader.assert_source_export_continuity(destination, after_path, identity)
    assert continuity["source_values_exact"]
    assert continuity["original_export_session_id"] == state.session_id
    assert continuity["restored_export_session_id"] == restored.session_id != state.session_id
    corrupted = json.loads(after_path.read_bytes())
    corrupted["metadata"]["gti"][0][0] += 1
    modified = tmp_path / "corrupted-source.json"
    modified.write_text(json.dumps(corrupted))
    with pytest.raises(AssertionError, match="metadata changed"):
        reader.assert_source_export_continuity(destination, modified, identity)


@pytest.mark.parametrize("mutation", ["event", "gti", "epoch", "system", "correction"])
def test_source_snapshot_reader_rejects_coherent_source_or_timebase_changes(mutation):
    snapshot, fixture = _source_snapshot()
    if mutation == "event":
        snapshot["time"]["decimal"][1] = str(Decimal(snapshot["time"]["decimal"][1]) + Decimal("0.001"))
    elif mutation == "gti":
        snapshot["gti"]["decimal"][1] = str(Decimal(snapshot["gti"]["decimal"][1]) + 1)
    elif mutation == "epoch":
        snapshot["metadata"]["mjdref"] = str(Decimal(snapshot["metadata"]["mjdref"]) + Decimal(".001"))
    elif mutation == "system":
        snapshot["metadata"]["timesys"] = "TDB"
    else:
        snapshot["metadata"]["timeref"] = "SOLARSYSTEM"
    with pytest.raises(AssertionError):
        reader.verify_source_snapshot(snapshot, fixture)


def _hand_product(kind):
    """Three measured NICER photons over two selected cycles, independent writer."""
    snapshot, fixture = _source_snapshot()
    fixture.update(schema="stingray-explorer.independent-pulsar-fixture.v1", photons=3, frequency=1.0)
    epoch = str(int(fixture["gti"][0][0]))
    native_times, native_gtis = reader.fixture_clock_arrays(fixture)
    times = native_times - int(epoch)
    intervals = native_gtis.astype(np.float64) - int(epoch)
    edges = np.linspace(0, 1, 5)
    effective = {"reference_time": epoch, "nbin": 4}
    inference = {
        "local_p_values": [None], "local_log_p_values": [None],
        "local_probability_status": ["unavailable_quantized_event_times"],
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
        frequencies = np.array([.5, 1, 1.5])
        counts = np.array([np.histogram(pulse_phase(times, f), edges)[0] for f in frequencies])
        statistics = np.array([ef_profile_stat(profile) for profile in counts])
        windows = np.array([independent_exposure(intervals, f, 4) for f in frequencies])
        assert int(np.argmax(statistics)) == 1
        for key in ("local_p_values", "local_log_p_values", "local_probability_status"):
            inference[key] = inference[key] * 3
        record["candidates"] = [{"rank": 1, "index": 1, "frequency": 1.0,
                                 "statistic": float(statistics[1]), "local_p_value": None,
                                 "local_probability_status": "unavailable_quantized_event_times"}]
        table = Table({"index": np.arange(3), "frequencies": [.5, 1.0, 1.5], "statistics": statistics,
                       "count_profiles": counts, "exposure_profiles": windows,
                       "phase_exposure_uniform": np.ones(3, dtype=np.uint8)})
        for name in ("local_p_values", "local_log_p_values"):
            table[name] = MaskedColumn(np.zeros(3), mask=np.ones(3, dtype=bool))
        auxiliary = {"harmonic_cos_sums": [[], [], []], "harmonic_sin_sums": [[], [], []]}
    else:
        phase = pulse_phase(times, 1)
        counts = np.histogram(phase, edges)[0]
        exposure = independent_exposure(intervals, 1, 4)
        rate, error = counts / exposure, np.sqrt(counts) / exposure
        record["statistic"] = float(ef_profile_stat(counts))
        profile = {"phase_edges": [0, .25, .5, .75, 1], "phase_centers": [.125, .375, .625, .875],
                   "counts": counts.tolist(), "exposure": exposure.tolist(),
                   "rate": rate.tolist(), "rate_error": error.tolist(), "valid_exposure": [True] * 4}
        if kind == "fold":
            table = Table({"index": np.arange(4), "phase_centers": profile["phase_centers"], "counts": counts,
                           "exposure": exposure, "rate": rate, "rate_error": error,
                           "valid_exposure": np.ones(4, dtype=np.uint8)})
            auxiliary = {"phase_edges": profile["phase_edges"]}
        else:
            time_edges = np.linspace(0, 2, 5)
            matrix = np.histogram2d(times, phase, bins=(time_edges, edges))[0].astype(np.int64)
            window = _phaseogram_exposure(intervals, time_edges, 1, 4)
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
        snapshot_times = metadata["pulsar_product"]["input_snapshot"]["time"]["decimal"]
        snapshot_times[1] = str(Decimal(snapshot_times[1]) + Decimal(".001"))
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
