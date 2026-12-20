"""Independent export-reader checks with actual mission-conditioned products."""

from copy import deepcopy
import importlib.util
from functools import lru_cache
import json
from pathlib import Path

from astropy import units as u
from astropy.io import fits
from astropy.table import MaskedColumn, Table
import numpy as np
import pytest
from scipy.optimize import brentq
from scipy.stats import binom

from services.modeling_service import ModelingService
from services.simulator_math import simulate_observation
from services.simulator_products import qpo_recovery_table
from tests.mission_rxte import observed_window
from tests.rxte_simulator_cases import generation_request
from tests.test_simulator_persistence_export import (
    _assert_iteration_limited_recovery, _direct_recovery_template,
    _make_generated_state, _plain, _recovery_template,
)


_PATH = Path(__file__).resolve().parents[2] / "e2e/check_simulator_exports.py"
_SPEC = importlib.util.spec_from_file_location("check_simulator_exports", _PATH)
reader = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(reader)


@lru_cache(maxsize=1)
def _reference_template():
    recovery = _direct_recovery_template(iteration_limited=True)
    _assert_iteration_limited_recovery(recovery)
    # Keep one genuinely iteration-limited fit and two successful rows from
    # the same recovery record to exercise structured vector and logical columns.
    successful = np.flatnonzero(recovery["trials"]["success"])
    failed = np.flatnonzero(~recovery["trials"]["success"])
    table = qpo_recovery_table(recovery)[[successful[0], failed[0], successful[-1]]]
    table.meta.clear()
    states = recovery["rng"]["trial_states"]
    rng_integer = max(
        state["initial_states"]["poisson"]["state"]["state"] for state in states
    )
    metadata = {
        "scientific_record": {
            "large_rng_integer": rng_integer,
            "warnings": recovery["warnings"],
            "requested_trials": len(recovery["trials"]["index"]),
            "result_id": recovery["result_id"],
        }
    }
    return table, metadata


def _reference():
    table, metadata = _reference_template()
    return table.copy(copy_data=True), deepcopy(metadata)


def _write(kind, path, table, metadata):
    if kind == "ecsv":
        table = table.copy(copy_data=True)
        table.meta = deepcopy(metadata)
        table.write(path, format="ascii.ecsv")
    elif kind == "fits":
        hdus = fits.HDUList(
            [
                fits.PrimaryHDU(),
                fits.BinTableHDU(table),
                fits.BinTableHDU(
                    Table({"JSON": [json.dumps(metadata)]}), name="METADATA"
                ),
            ]
        )
        hdus.writeto(path)
    else:
        path.write_text(
            json.dumps(
                {
                    "schema": "stingray-explorer.tabular.v1",
                    "row_count": len(table),
                    "columns": {
                        name: np.asarray(table[name]).tolist()
                        for name in table.colnames
                    },
                    "column_units": {
                        name: str(table[name].unit) if table[name].unit else None
                        for name in table.colnames
                    },
                    "metadata": metadata,
                }
            )
        )


@pytest.mark.parametrize("kind", ["ecsv", "json", "fits"])
def test_public_format_reader_preserves_logical_columns_and_large_rng_state(
    tmp_path, kind
):
    table, metadata = _reference()
    path = tmp_path / f"reference.{kind}"
    _write(kind, path, table, metadata)
    actual, actual_metadata = reader.read_export(kind, path)
    reader.assert_exact_export(table, metadata, actual, actual_metadata)
    assert actual["success"].dtype.kind == "b"
    assert actual_metadata["scientific_record"]["large_rng_integer"] > 2**127


def test_vector_mask_cannot_replace_an_explicit_failed_stage_placeholder(tmp_path):
    table, metadata = _reference()
    mask = np.zeros(table["counts"].shape, dtype=bool)
    mask[1, 2] = True
    table.replace_column(
        "counts", MaskedColumn(table["counts"], mask=mask, unit=u.ct)
    )
    path = tmp_path / "masked-vector.ecsv"
    _write("ecsv", path, table, metadata)
    with pytest.raises(AssertionError, match="counts"):
        reader.read_export("ecsv", path)


@pytest.mark.parametrize("mutation", ["numeric", "logical", "unit", "metadata"])
def test_exact_comparison_rejects_scientific_or_provenance_change(mutation):
    reference, metadata = _reference()
    changed, changed_metadata = reference.copy(copy_data=True), deepcopy(metadata)
    if mutation == "numeric":
        changed["counts"][0, 0] += 1
    elif mutation == "logical":
        changed["success"][1] = True
    elif mutation == "unit":
        changed["latent_rate"].unit = u.ct / u.ms
    else:
        changed_metadata["scientific_record"]["large_rng_integer"] += 1
    with pytest.raises(AssertionError):
        reader.assert_exact_export(reference, metadata, changed, changed_metadata)


def _actual_observation(*, zero_components=False):
    """Use the production generator and an independently measured M82 rate."""
    recipe = generation_request()["recipe"]
    recipe.update(duration=8., dt=.125, segment_size=2., gti=[[0., 3.], [4., 8.]],
                  red_rms=0. if zero_components else .1, qpo_rms=0. if zero_components else .25,
                  qpo_frequency=1.25, qpo_fwhm=.5)
    observation = simulate_observation(recipe, seed=901, stream_key=(0,))
    return {
        "recipe": recipe,
        **{key: observation[key] for key in (
            "time", "latent_rate", "counts", "observed_mask", "gti", "rng", "events",
            "latent_initial_state", "latent_final_state",
        )},
    }


@pytest.mark.parametrize("zero_components", [False, True])
def test_replay_recovers_stationary_intensity_poisson_events_and_gap_counts(
    zero_components,
):
    observation = _actual_observation(zero_components=zero_components)
    report = reader.replay_observation(**observation)
    assert report["poisson_bins_checked"] == 64
    assert report["event_times_checked"] == sum(
        observation["counts"][observation["observed_mask"]]
    )
    assert observation["counts"][~observation["observed_mask"]].sum() > 0


@pytest.mark.parametrize("mutation", ["latent_rate", "counts", "events", "namespace"])
def test_replay_rejects_changed_trajectory_or_random_stream(mutation):
    observation = _actual_observation()
    if mutation == "latent_rate":
        observation["latent_rate"][3] *= 1.0001
    elif mutation == "counts":
        observation["counts"][3] += 1
    elif mutation == "events":
        observation["events"][0] += 0.00001
    else:
        observation["rng"]["stream_key"] = [1, 0, 0, 0]
    with pytest.raises(AssertionError):
        reader.replay_observation(**observation)


@pytest.mark.parametrize("segment_bins", [4, 5])
def test_segment_fft_matches_direct_dft_with_common_photon_normalization(segment_bins):
    edges = np.arange(2 * segment_bins + 1) * .25
    events = observed_window(((0, edges[-1]),))
    counts = np.histogram(events.time, bins=edges)[0].astype(np.int64)
    assert np.all(counts.reshape(2, segment_bins).sum(axis=1) > 0)
    recipe = {"dt": 0.25, "segment_size": 0.25 * segment_bins}
    gti = [[0.0, 0.25 * len(counts)]]
    frequency, power, segments = reader.observation_periodogram(
        counts, recipe, np.ones(len(counts), dtype=bool), gti
    )
    positive_modes = np.arange(1, (segment_bins + 1) // 2)
    coordinates = np.arange(segment_bins)
    transform = np.exp(
        -2j * np.pi * np.outer(positive_modes, coordinates) / segment_bins
    )
    dft = counts.reshape(2, segment_bins) @ transform.T
    expected_power = 2 * np.sum(np.abs(dft) ** 2, axis=0) / counts.sum()
    np.testing.assert_allclose(power, expected_power, rtol=1e-13, atol=1e-13)
    np.testing.assert_array_equal(frequency, positive_modes / recipe["segment_size"])
    assert segments == 2


def test_zero_complete_segment_is_not_silently_omitted():
    # Actual [4,6) has no PI=32 arrivals and [6,8) has one.
    selected = observed_window(((4, 8),), pi=(32, 33))
    counts = np.histogram(selected.time, bins=4 + np.arange(17) * .25)[0].astype(np.int64)
    assert not counts[:8].any() and counts[8:].sum() == 1
    with pytest.raises(ValueError, match="zero total counts"):
        reader.observation_periodogram(
            counts, {"dt": 0.25, "segment_size": 2.0},
            np.ones(len(counts), dtype=bool), [[0.0, 4.0]],
        )


def test_threshold_uses_exact_submitted_float_at_integer_rank_boundary():
    # Binary float0.3 is slightly below3/10. Its exact upper rank for39
    # calibration samples is29; rounded float multiplication would yield28.
    # Calibration and held-out null realizations are independent draws of
    # the same declared null recipe. Use 39 successful actual null scores.
    trials = _direct_recovery_template()["trials"]
    scores = np.asarray(trials["lrt"])[(trials["role"] < 2) & trials["success"]][:39]
    assert len(scores) == 39
    expected = float(np.sort(scores)[28])
    assert expected != np.sort(scores)[27]
    threshold = {
        "status": "available",
        "alpha": 0.3,
        "calibration_trials": 39,
        "successful_trials": 39,
        "failed_trials": 0,
        "rank": 29,
        "value": expected,
        "comparison": "strict_greater_than",
        "exchangeability_bound": 11 / 40,
        "method": "finite_upper_rank_v1",
        "reason": None,
    }
    assert (
        reader.verify_threshold(
            threshold, scores, np.ones(39, dtype=bool), 0.3
        )
        == expected
    )


@pytest.mark.parametrize("unknown", [0, 1, 32])
def test_unknown_outcome_interval_matches_direct_binomial_tail_inversion(unknown):
    if unknown == 32:
        recovered = _recovery_template(empty_counts=True)
        mask = recovered["trials"]["role"] == 1
        saved = recovered["metrics"]["heldout_null"]
        trials = recovered["trials"]
    else:
        # A recorded real mission-conditioned fixed-centroid run has a
        # genuinely incomplete held-out cohort and a complete injection cohort.
        capture = json.loads((Path(__file__).parents[2] / "src/test/rxteSimulator.json").read_bytes())["fixed_outcome"]
        trials = capture["trials"]
        role = np.asarray(trials["role"])
        if unknown == 1:
            mask = role == 1
            saved = capture["metrics"]["heldout_null"]
        else:
            mask = (role == 2) & (np.asarray(trials["injection_index"]) == 0)
            saved = capture["metrics"]["injected"][0]
    valid = np.asarray(trials["decision_valid"])[mask]
    detected = np.asarray(trials["detected"])[mask]
    count = len(valid)
    detections = int(np.count_nonzero(detected & valid))
    assert count == 32 and count - np.count_nonzero(valid) == unknown
    lower = (
        0.0
        if detections == 0
        else brentq(lambda p: binom.sf(detections - 1, count, p) - 0.025, 0, 1)
    )
    upper_count = detections + unknown
    upper = (
        1.0
        if upper_count == count
        else brentq(lambda p: binom.cdf(upper_count, count, p) - 0.025, 0, 1)
    )
    metric = {
        "detections": detections,
        "valid_trials": count - unknown,
        "unknown_trials": unknown,
        "total_trials": count,
        "estimate": None if unknown else detections / count,
        "interval": [lower, upper],
        "confidence": 0.95,
        "method": "clopper_pearson_with_unknown_outcomes",
        "status": "incomplete" if unknown else "complete",
    }
    reader.verify_metric(metric, detected, valid)
    reader.verify_metric(saved, detected, valid)


@pytest.mark.parametrize("wrong_parent", [False, True])
def test_constant_fit_has_independent_closed_form_density_and_exact_parent(
    tmp_path, wrong_parent
):
    state = _make_generated_state()
    observation = state.get_analysis_result("observation")
    parent = observation["native_outputs"]["spectrum"]
    psd = state.get_spectrum_data(parent["name"])
    request = {
        "name": parent["name"], "expected_result_id": parent["result_id"],
        "output_name": "constant_fit", "model": "constant",
        "parameters": {"noise": {"value": 2., "lower": .1, "upper": 100., "fixed": False}},
        "min_freq": float(psd.freq[0]), "max_freq": float(psd.freq[-1]),
        "max_iterations": 500, "starts": 1, "background": False,
    }
    response = ModelingService(state).fit(request)
    assert response["success"], response
    fitted = state.get_analysis_result(request["output_name"])
    path = tmp_path / "constant-fit.json"
    path.write_text(json.dumps(_plain(fitted)))
    table = Table({"freq": psd.freq, "power": psd.power})
    if wrong_parent:
        replacement = _make_generated_state().get_analysis_result("observation")
        with pytest.raises(AssertionError):
            reader.verify_fit_related(path, observation, table, replacement["native_outputs"]["spectrum"])
    else:
        report = reader.verify_fit_related(path, observation, table)
        assert report["fit_analytic_constant_mle_checked"] is True
        assert report["fit_gamma_bins_checked"] == len(psd.freq)
