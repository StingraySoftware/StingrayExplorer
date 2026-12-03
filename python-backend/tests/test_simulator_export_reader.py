"""Independent acceptance-reader checks using hand-written public file formats."""

from copy import deepcopy
import importlib.util
import json
import math
from pathlib import Path

from astropy import units as u
from astropy.io import fits
from astropy.table import MaskedColumn, Table
import numpy as np
import pytest
from scipy.optimize import brentq
from scipy.stats import binom


_PATH = Path(__file__).resolve().parents[2] / "e2e/check_simulator_exports.py"
_SPEC = importlib.util.spec_from_file_location("check_simulator_exports", _PATH)
reader = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(reader)


def _reference():
    table = Table(
        {
            "index": np.arange(3, dtype=np.int64),
            "success": np.array([True, False, True], dtype=bool),
            "counts": np.array([2, 0, 4], dtype=np.int64),
            "time": np.array([0.125, 0.375, 0.625], dtype=np.float64),
            "trial_counts": np.array(
                [[2, 1, 0, 3], [0, 0, 2, 5], [4, 1, 2, 0]], dtype=np.int64
            ),
            "trial_rate": np.array(
                [[1.0, 2.0, 3.0, 4.0], [4.0, 3.0, 2.0, 1.0], [2.5] * 4],
                dtype=np.float64,
            ),
        }
    )
    table["counts"].unit = u.ct
    table["time"].unit = u.s
    table["trial_counts"].unit = u.ct
    table["trial_rate"].unit = u.ct / u.s
    metadata = {
        "scientific_record": {
            "large_rng_integer": 190372382013472343374930206483583483792,
            "warnings": ["Retain every requested trial."],
            "requested_trials": 3,
        }
    }
    return table, metadata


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
    mask = np.zeros(table["trial_counts"].shape, dtype=bool)
    mask[1, 2] = True
    table.replace_column(
        "trial_counts", MaskedColumn(table["trial_counts"], mask=mask, unit=u.ct)
    )
    path = tmp_path / "masked-vector.ecsv"
    _write("ecsv", path, table, metadata)
    with pytest.raises(AssertionError, match="trial_counts"):
        reader.read_export("ecsv", path)


@pytest.mark.parametrize("mutation", ["numeric", "logical", "unit", "metadata"])
def test_exact_comparison_rejects_scientific_or_provenance_change(mutation):
    reference, metadata = _reference()
    changed, changed_metadata = reference.copy(copy_data=True), deepcopy(metadata)
    if mutation == "numeric":
        changed["counts"][0] += 1
    elif mutation == "logical":
        changed["success"][1] = True
    elif mutation == "unit":
        changed["time"].unit = u.ms
    else:
        changed_metadata["scientific_record"]["large_rng_integer"] += 1
    with pytest.raises(AssertionError):
        reader.assert_exact_export(reference, metadata, changed, changed_metadata)


def _hand_observation(*, zero_components=False):
    """Real-coordinate loops supply a separate reference for filter replay."""
    recipe = {
        "duration": 8.0,
        "dt": 0.125,
        "mean_rate": 40.0,
        "red_rms": 0.0 if zero_components else 0.1,
        "red_timescale": 2.0,
        "qpo_rms": 0.0 if zero_components else 0.25,
        "qpo_frequency": 1.25,
        "qpo_fwhm": 0.5,
        "segment_size": 2.0,
        "generate_events": True,
    }
    size = 64
    names = ["red", "qpo", "poisson", "events"]
    streams = dict(
        zip(
            names,
            [
                np.random.Generator(np.random.PCG64(child))
                for child in np.random.SeedSequence(901, spawn_key=(0,)).spawn(4)
            ],
            strict=True,
        )
    )
    rng = {
        "algorithm": "stationary_cox_test_reference",
        "seed": 901,
        "stream_key": [0],
        "stream_order": names,
        "initial_states": {
            name: deepcopy(stream.bit_generator.state)
            for name, stream in streams.items()
        },
    }
    vr, vq = np.log1p(recipe["red_rms"] ** 2), np.log1p(recipe["qpo_rms"] ** 2)
    phi = np.exp(-recipe["dt"] / recipe["red_timescale"])
    rho = np.exp(-np.pi * recipe["qpo_fwhm"] * recipe["dt"])
    angle = 2 * np.pi * recipe["qpo_frequency"] * recipe["dt"]
    rotation = rho * np.array(
        [[np.cos(angle), -np.sin(angle)], [np.sin(angle), np.cos(angle)]]
    )
    red = np.empty(size)
    red[0] = np.sqrt(vr) * streams["red"].standard_normal()
    red_noise = streams["red"].standard_normal(size - 1)
    for index in range(1, size):
        red[index] = (
            phi * red[index - 1] + np.sqrt(vr * (1 - phi**2)) * red_noise[index - 1]
        )
    qpo = np.empty((size, 2))
    qpo[0] = np.sqrt(vq) * streams["qpo"].standard_normal(2)
    qpo_noise = streams["qpo"].standard_normal((size - 1, 2))
    for index in range(1, size):
        qpo[index] = (
            rotation @ qpo[index - 1]
            + np.sqrt(vq * (1 - rho**2)) * qpo_noise[index - 1]
        )
    rate = recipe["mean_rate"] * np.exp(red + qpo[:, 0] - (vr + vq) / 2)
    counts = streams["poisson"].poisson(rate * recipe["dt"], size=size)
    gti = np.array([[0.0, 3.0], [4.0, 8.0]])
    mask = np.ones(size, dtype=bool)
    mask[24:32] = False
    events = []
    for index in np.flatnonzero(mask):
        offsets = streams["events"].random(int(counts[index]))
        events.extend(sorted(index * recipe["dt"] + offsets * recipe["dt"]))
    rng["final_states"] = {
        name: deepcopy(stream.bit_generator.state) for name, stream in streams.items()
    }
    return {
        "recipe": recipe,
        "time": (np.arange(size) + 0.5) * recipe["dt"],
        "latent_rate": rate,
        "counts": counts,
        "observed_mask": mask,
        "gti": gti,
        "rng": rng,
        "events": np.asarray(events),
        "latent_initial_state": {"red": red[0], "qpo_x": qpo[0, 0], "qpo_y": qpo[0, 1]},
        "latent_final_state": {
            "red": red[-1],
            "qpo_x": qpo[-1, 0],
            "qpo_y": qpo[-1, 1],
        },
    }


@pytest.mark.parametrize("zero_components", [False, True])
def test_replay_recovers_stationary_intensity_poisson_events_and_gap_counts(
    zero_components,
):
    observation = _hand_observation(zero_components=zero_components)
    report = reader.replay_observation(**observation)
    assert report["poisson_bins_checked"] == 64
    assert report["event_times_checked"] == sum(
        observation["counts"][observation["observed_mask"]]
    )
    assert observation["counts"][~observation["observed_mask"]].sum() > 0


@pytest.mark.parametrize("mutation", ["latent_rate", "counts", "events", "namespace"])
def test_replay_rejects_changed_trajectory_or_random_stream(mutation):
    observation = _hand_observation()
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
    counts = np.arange(1, 2 * segment_bins + 1, dtype=np.int64)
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
    with pytest.raises(ValueError, match="zero total counts"):
        reader.observation_periodogram(
            np.array([0, 0, 0, 0, 1, 2, 3, 4], dtype=np.int64),
            {"dt": 0.25, "segment_size": 1.0},
            np.ones(8, dtype=bool),
            [[0.0, 2.0]],
        )


def test_threshold_uses_exact_submitted_float_at_integer_rank_boundary():
    # Binary float0.3 is slightly below3/10. Its exact upper rank for39
    # calibration samples is29; rounded float multiplication would yield28.
    threshold = {
        "status": "available",
        "alpha": 0.3,
        "calibration_trials": 39,
        "successful_trials": 39,
        "failed_trials": 0,
        "rank": 29,
        "value": 28.0,
        "comparison": "strict_greater_than",
        "exchangeability_bound": 11 / 40,
        "method": "finite_upper_rank_v1",
        "reason": None,
    }
    assert (
        reader.verify_threshold(
            threshold, np.arange(39, dtype=float), np.ones(39, dtype=bool), 0.3
        )
        == 28
    )


@pytest.mark.parametrize("unknown", [0, 1, 32])
def test_unknown_outcome_interval_matches_direct_binomial_tail_inversion(unknown):
    count = 32
    detections = 3 if unknown == 0 else 0
    valid = np.arange(count) < count - unknown
    detected = np.arange(count) < detections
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


@pytest.mark.parametrize("wrong_parent", [False, True])
def test_constant_fit_has_independent_closed_form_density_and_exact_parent(
    tmp_path, wrong_parent
):
    parent = {
        "name": "observed_psd",
        "result_id": "psd-id",
        "backend_session_id": "session",
    }
    likelihood = sum(
        4 * math.log(2) - math.log(6) + 3 * math.log(power) - 2 * power
        for power in (1, 2, 3)
    )
    fitted = {
        "model": "constant",
        "result_id": "fit-id",
        "parent": parent,
        "norm": "leahy",
        "m": 4,
        "freq": [1.0, 2.0, 3.0],
        "power": [1.0, 2.0, 3.0],
        "model_power": [2.0] * 3,
        "ratio": [0.5, 1.0, 1.5],
        "parameters": [
            {
                "name": "noise",
                "value": 2.0,
                "lower": 0.1,
                "upper": 100.0,
                "fixed": False,
            }
        ],
        "statistics": {"log_likelihood": likelihood},
        "convergence": {"success": True},
    }
    path = tmp_path / "constant-fit.json"
    path.write_text(json.dumps(fitted))
    observation = {"native_outputs": {"spectrum": parent}, "psd": {"data": {"m": 4}}}
    table = Table({"freq": fitted["freq"], "power": fitted["power"]})
    if wrong_parent:
        with pytest.raises(AssertionError):
            reader.verify_fit_related(
                path, observation, table, {**parent, "result_id": "other-psd-id"}
            )
    else:
        report = reader.verify_fit_related(path, observation, table)
        assert report["fit_analytic_constant_mle_checked"] is True
        assert report["fit_gamma_bins_checked"] == 3
