"""Independent held-out ranks, counting uncertainty and recovery decisions.

These tests distinguish marginal exchangeability of a finite calibration rank
from the empirical false-positive rate conditional on one realized threshold.
An above-threshold feature also needs localization before it counts as recovery.
"""

from copy import deepcopy
from fractions import Fraction
from functools import lru_cache

import numpy as np
import pytest
from scipy.stats import beta, gamma

from services.recovery_math import (
    classify_recovery,
    recover_qpo,
    recovery_threshold,
    summarize_recovery,
    validate_recovery_inputs,
)
from services.psd_fit_math import FitCancelled
from services.simulator_math import validate_simulation_recipe
from tests.mission_rxte import observed_window
from tests.rxte_simulator_cases import conditional_measured_rate


@lru_cache(maxsize=1)
def _measured_likelihood_scores():
    """Use actual M82 Fourier powers in an independent one-bin likelihood model.

    The null mean Leahy power is 2. A constrained alternative with mean at
    least 2 gives the exponential likelihood ratio below, including its zero
    atom. These measured frequency bins exercise the rank arithmetic only.
    They do not form independent recovery trials or a calibrated QPO search.
    """
    events = observed_window(((0, 64),))
    counts = np.histogram(events.time, bins=np.arange(8193) / 128)[0]
    assert counts.sum() == len(events.time) == 2198
    power = 2 * np.abs(np.fft.rfft(counts)[1:-1]) ** 2 / counts.sum()
    scores = np.zeros_like(power)
    positive = power > 2.0
    ratio = power[positive] / 2.0
    scores[positive] = 2 * (ratio - 1 - np.log(ratio))
    assert len(scores) >= 2048 and np.count_nonzero(scores == 0) >= 32
    assert np.isfinite(scores).all() and (scores >= 0).all()
    scores.setflags(write=False)
    return scores


def _measured_intensity():
    # Ten observed photons in this 1/8 s M82 bin retain the historical
    # conditional white-rate experiment at exactly 80 counts per second.
    rate = conditional_measured_rate(13.625, 13.75)
    assert rate == 80.0
    return rate


def _recipe(**changes):
    return {
        "duration": 32.0,
        "dt": 0.125,
        "mean_rate": _measured_intensity(),
        "red_rms": 0.0,
        "red_timescale": 0.5,
        "qpo_rms": 0.0,
        "qpo_frequency": 1.0,
        "qpo_fwhm": 0.25,
        "segment_size": 8.0,
        "gti": [[0.0, 12.0], [16.0, 32.0]],
        "generate_events": False,
        **changes,
    }


def _parameter(value, lower, upper, fixed=False):
    return {"value": value, "lower": lower, "upper": upper, "fixed": fixed}


def _fit_protocol():
    return {
        "min_freq": 0.25,
        "max_freq": 2.5,
        "parameters": {
            "noise": _parameter(2.0, 2.0, 2.0, True),
            "continuum_amplitude": _parameter(0.0, 0.0, 0.0, True),
            "continuum_index": _parameter(1.0, 1.0, 1.0, True),
            "lorentzian_amplitude": _parameter(0.0, 0.0, 1000000.0),
            "lorentzian_frequency": _parameter(1.0, 0.25, 2.5, True),
            "lorentzian_fwhm": _parameter(0.25, 0.25, 0.25, True),
        },
    }


def _rank(total, alpha):
    exact = (total + 1) * (1 - Fraction.from_float(float(alpha)))
    return -(-exact.numerator // exact.denominator)


def _interval(count, total, unknown=0, confidence=0.95):
    alpha = 1 - confidence
    lower = 0.0 if count == 0 else beta.ppf(alpha / 2, count, total - count + 1)
    possible = count + unknown
    upper = (
        1.0
        if possible == total
        else beta.ppf(1 - alpha / 2, possible + 1, total - possible)
    )
    return np.array([lower, upper])


@pytest.mark.parametrize(
    "total,alpha", [(32, 0.05), (32, 0.1), (63, 0.05), (199, 0.05), (2048, 0.01)]
)
def test_calibration_threshold_uses_exact_finite_rank_and_strict_comparison(
    total, alpha
):
    statistics = np.random.default_rng(69417).permutation(
        _measured_likelihood_scores()[:total]
    )
    before = statistics.copy()
    result = recovery_threshold(statistics, np.ones(total, dtype=bool), alpha)
    rank = _rank(total, alpha)
    assert result["status"] == "available"
    assert result["rank"] == rank
    assert result["value"] == sorted(statistics)[rank - 1]
    assert result["comparison"] == "strict_greater_than"
    assert result["method"] == "finite_upper_rank_v1"
    assert result["calibration_trials"] == result["successful_trials"] == total
    assert result["failed_trials"] == 0
    assert result["exchangeability_bound"] == float(
        Fraction(total + 1 - rank, total + 1)
    )
    assert Fraction(total + 1 - rank, total + 1) <= Fraction.from_float(float(alpha))
    np.testing.assert_array_equal(statistics, before)


def test_rank_resolution_is_not_rounded_into_an_unattainable_requested_alpha():
    lowest_represented = 1 / 33
    below = np.nextafter(lowest_represented, 0.0)
    exact_minimum = Fraction(1, 33)
    assert Fraction.from_float(float(below)) < exact_minimum
    assert Fraction.from_float(float(lowest_represented)) >= exact_minimum
    statistics = _measured_likelihood_scores()[:32]
    with pytest.raises(ValueError):
        recovery_threshold(statistics, np.ones(32, dtype=bool), below)
    available = recovery_threshold(
        statistics, np.ones(32, dtype=bool), lowest_represented
    )
    assert available["rank"] == 32
    assert available["value"] == max(statistics)


def test_zero_likelihood_ratio_atom_produces_a_zero_cutoff_without_zero_score_detections():
    scores = _measured_likelihood_scores()
    zero_scores = scores[scores == 0][:32]
    assert len(zero_scores) == 32
    threshold = recovery_threshold(zero_scores, np.ones(32, dtype=bool), 0.1)
    assert threshold["value"] == 0.0
    assert threshold["comparison"] == "strict_greater_than"
    # The complete pipeline classification is also checked below.  This is
    # the mathematical reference: equality with a zero cutoff is not evidence.
    assert not np.any(zero_scores > threshold["value"])


@pytest.mark.parametrize("failures", [1, 7, 32])
def test_any_failed_calibration_trial_withholds_the_threshold(failures):
    valid = np.arange(32) >= failures
    statistics = np.where(valid, _measured_likelihood_scores()[:32], 0.0)
    result = recovery_threshold(statistics, valid, 0.1)
    assert result["status"] == "unavailable"
    assert result["value"] is None
    assert result["exchangeability_bound"] is None
    assert result["failed_trials"] == failures
    assert result["successful_trials"] == 32 - failures
    assert result["calibration_trials"] == 32
    assert result["reason"]


@pytest.mark.parametrize("detections", [0, 1, 16, 32])
def test_recovery_counting_intervals_match_an_independent_exact_binomial_oracle(
    detections,
):
    detected = np.arange(32) < detections
    result = summarize_recovery(detected, np.ones(32, dtype=bool))
    assert result["detections"] == detections
    assert result["total_trials"] == result["valid_trials"] == 32
    assert result["unknown_trials"] == 0
    assert result["estimate"] == detections / 32
    assert result["status"] == "complete"
    np.testing.assert_allclose(
        result["interval"], _interval(detections, 32), rtol=3e-14
    )
    if detections == 0:
        assert 0 < result["interval"][1] < 1


@pytest.mark.parametrize("unknown,count", [(1, 0), (7, 3), (31, 1), (32, 0)])
def test_unknown_heldout_outcomes_keep_the_original_denominator(unknown, count):
    valid = np.arange(32) >= unknown
    detected = ~valid  # Invalid flags cannot count as demonstrated detections.
    detected[unknown : unknown + count] = True
    result = summarize_recovery(detected, valid)
    assert result["detections"] == count
    assert result["total_trials"] == 32
    assert result["unknown_trials"] == unknown
    assert result["valid_trials"] == 32 - unknown
    assert result["estimate"] is None
    assert result["status"] == "incomplete"
    np.testing.assert_allclose(
        result["interval"], _interval(count, 32, unknown), rtol=3e-14
    )


@pytest.mark.parametrize("alpha", [0.0, 1.0, -0.1, np.nan, True])
def test_threshold_refuses_undefined_target_probabilities(alpha):
    with pytest.raises(ValueError):
        recovery_threshold(
            _measured_likelihood_scores()[:32], np.ones(32, dtype=bool), alpha
        )


@pytest.mark.parametrize(
    "corruption",
    ["empty", "integer_success", "short_success", "nonfinite_failed", "negative"],
)
def test_threshold_refuses_malformed_or_nonfinite_calibration_records(corruption):
    statistics = _measured_likelihood_scores()[:32].copy()
    success = np.ones(32, dtype=bool)
    if corruption == "empty":
        statistics, success = statistics[:0], success[:0]
    elif corruption == "integer_success":
        success = success.astype(int)
    elif corruption == "short_success":
        success = success[:-1]
    elif corruption == "nonfinite_failed":
        statistics[0], success[0] = np.nan, False
    else:
        statistics[0] = -1.0
    with pytest.raises(ValueError):
        recovery_threshold(statistics, success, 0.1)


@pytest.mark.parametrize(
    "counting", [([True], [1]), ([True], []), ([], []), ([[True]], [[True]])]
)
def test_recovery_summary_requires_aligned_boolean_outcomes(counting):
    with pytest.raises(ValueError):
        summarize_recovery(*counting)


def test_detection_localization_and_boundary_ties_are_distinct_decisions():
    measured = _measured_likelihood_scores()
    threshold = recovery_threshold(measured[:32], np.ones(32, dtype=bool), 0.1)
    cutoff = threshold["value"]
    above = measured[measured > cutoff][0]
    # Reuse an exact measured equality and a strictly greater measured score
    # to isolate ties, localization boundaries, roles and failed outcomes.
    scores = np.array([cutoff, above, above, above, above, above, above, above])
    roles = np.array([2, 2, 2, 2, 2, 1, 0, 2])
    success = np.array([True] * 7 + [False])
    offsets = np.array(
        [0.0, 0.0, 0.25, np.nextafter(0.25, np.inf), -0.25, 0.0, 0.0, 0.0]
    )
    decisions = classify_recovery(scores, success, roles, offsets, threshold, 0.25)
    np.testing.assert_array_equal(decisions["decision_valid"], success)
    np.testing.assert_array_equal(
        decisions["detected"], [False, True, True, True, True, True, True, False]
    )
    np.testing.assert_array_equal(
        decisions["localized"], [False, True, True, False, True, False, False, False]
    )


def test_unavailable_threshold_makes_every_evaluation_decision_unknown():
    measured = _measured_likelihood_scores()
    threshold = recovery_threshold(measured[:32], np.zeros(32, dtype=bool), 0.1)
    decisions = classify_recovery(
        np.sort(measured)[-4:],
        np.ones(4, dtype=bool),
        np.array([0, 1, 2, 2]),
        np.zeros(4),
        threshold,
        0.25,
    )
    for value in decisions.values():
        assert not value.any()


@pytest.fixture(scope="module")
def actual_recovery():
    source = _recipe(qpo_rms=0.3, generate_events=True)
    fit_protocol = _fit_protocol()
    before = deepcopy((source, fit_protocol))
    result = recover_qpo(
        source,
        fit_protocol,
        injection_rms=[0.6],
        calibration_trials=32,
        null_trials=32,
        injection_trials=32,
        alpha=0.1,
        seed=76185,
        max_iterations=200,
        starts=1,
        localization_tolerance_hz=0.25,
    )
    assert (source, fit_protocol) == before
    return result


def test_actual_heldout_experiment_uses_disjoint_roles_and_never_reuses_source_example(
    actual_recovery,
):
    result = actual_recovery
    trials = result["trials"]
    assert trials["counts"].shape == trials["latent_rate"].shape == (96, 256)
    np.testing.assert_array_equal(trials["index"], np.arange(96))
    np.testing.assert_array_equal(trials["role"], np.repeat([0, 1, 2], 32))
    np.testing.assert_array_equal(trials["injection_index"], np.repeat([-1, -1, 0], 32))
    np.testing.assert_array_equal(trials["trial_index"], np.tile(np.arange(32), 3))
    np.testing.assert_array_equal(trials["qpo_rms"], np.repeat([0.0, 0.0, 0.6], 32))
    assert result["recipe"]["requested"]["qpo_rms"] == 0.3
    assert result["recipe"]["requested"]["generate_events"] is True
    namespaces = set()
    for index, state in enumerate(result["rng"]["trial_states"]):
        expected = (
            1,
            int(trials["role"][index]),
            int(trials["injection_index"][index]) + 1,
            int(trials["trial_index"][index]),
        )
        assert tuple(state["stream_key"]) == expected
        assert expected != (0,)
        namespaces.add(expected)
        children = np.random.SeedSequence(76185, spawn_key=expected).spawn(4)
        for name, child in zip(("red", "qpo", "poisson", "events"), children):
            generator = np.random.Generator(np.random.PCG64(child))
            assert state["initial_states"][name] == generator.bit_generator.state
        assert state["initial_states"]["events"] == state["final_states"]["events"]
        poisson = np.random.Generator(np.random.PCG64())
        poisson.bit_generator.state = state["initial_states"]["poisson"]
        expected_counts = poisson.poisson(
            trials["latent_rate"][index] * 0.125, size=256
        )
        np.testing.assert_array_equal(trials["counts"][index], expected_counts)
        assert poisson.bit_generator.state == state["final_states"]["poisson"]
    assert len(namespaces) == 96
    # The source example contains an oscillator.  New null-role observations
    # must nevertheless be true white-rate controls under this declared recipe.
    np.testing.assert_array_equal(trials["latent_rate"][:64], np.full((64, 256), 80.0))
    assert np.ptp(trials["latent_rate"][64:]) > 0
    assert np.all(trials["generation_success"])


def test_actual_gti_segment_membership_fft_and_paired_densities_have_independent_oracles(
    actual_recovery,
):
    result = actual_recovery
    starts = np.array([0, 128, 192])
    np.testing.assert_array_equal(result["axes"]["segment_start_indices"], starts)
    complete_frequency = np.fft.rfftfreq(64, 0.125)[1:-1]
    selected = (complete_frequency >= 0.25) & (complete_frequency <= 2.5)
    frequency = complete_frequency[selected]
    np.testing.assert_array_equal(result["axes"]["freq"], frequency)
    trials = result["trials"]
    for index in range(96):
        segments = np.array(
            [trials["counts"][index, start : start + 64] for start in starts]
        )
        totals = segments.sum(axis=1)
        np.testing.assert_array_equal(trials["segment_totals"][index], totals)
        assert (totals > 0).all()
        expected_power = (
            2
            * np.mean(np.abs(np.fft.rfft(segments, axis=1)[:, 1:-1]) ** 2, axis=0)
            / np.mean(totals)
        )[selected]
        assert trials["psd_success"][index]
        assert trials["m"][index] == 3
        np.testing.assert_allclose(
            trials["psd_power"][index], expected_power, rtol=3e-13, atol=1e-12
        )
        if not trials["success"][index]:
            continue
        simple = np.full(len(frequency), 2.0)
        parameters = trials["alternative_parameters"][index]
        amplitude, centroid, width = parameters[3:]
        complex_ = 2.0 + amplitude / (1 + 4 * ((frequency - centroid) / width) ** 2)
        simple_ll = gamma.logpdf(expected_power, a=3, scale=simple / 3).sum()
        complex_ll = gamma.logpdf(expected_power, a=3, scale=complex_ / 3).sum()
        assert trials["null_log_likelihood"][index] == pytest.approx(
            simple_ll, rel=3e-12, abs=3e-10
        )
        assert trials["alternative_log_likelihood"][index] == pytest.approx(
            complex_ll, rel=3e-12, abs=3e-10
        )
        assert trials["lrt"][index] == pytest.approx(
            2 * (complex_ll - simple_ll), abs=3e-9
        )
        np.testing.assert_array_equal(trials["null_parameters"][index], [2.0, 0.0, 1.0])
        assert centroid == 1.0
        assert width == 0.25


def test_actual_frozen_threshold_and_metrics_use_only_the_declared_populations(
    actual_recovery,
):
    result = actual_recovery
    trials = result["trials"]
    calibration = trials["role"] == 0
    assert trials["success"][calibration].all()
    cutoff = np.sort(trials["lrt"][calibration])[_rank(32, 0.1) - 1]
    assert result["threshold"]["value"] == cutoff
    expected_valid = trials["success"]
    expected_detected = expected_valid & (trials["lrt"] > cutoff)
    expected_localized = (
        expected_detected
        & (trials["role"] == 2)
        & (np.abs(trials["fitted_centroid_offset_hz"]) <= 0.25)
    )
    np.testing.assert_array_equal(trials["decision_valid"], expected_valid)
    np.testing.assert_array_equal(trials["detected"], expected_detected)
    np.testing.assert_array_equal(trials["localized"], expected_localized)
    for group, metric in [
        (trials["role"] == 1, result["metrics"]["heldout_null"]),
        (trials["role"] == 2, result["metrics"]["injected"][0]),
    ]:
        detections = int(np.count_nonzero(expected_detected & group))
        unknown = int(np.count_nonzero(~expected_valid & group))
        assert metric["detections"] == detections
        assert metric["total_trials"] == 32
        assert metric["unknown_trials"] == unknown
        assert metric["estimate"] == (None if unknown else detections / 32)
        np.testing.assert_allclose(
            metric["interval"], _interval(detections, 32, unknown), rtol=3e-14
        )
    injected = result["metrics"]["injected"][0]
    assert injected["detections"] >= 16
    assert injected["localized_recovery"]["detections"] == injected["detections"]
    assert any("conditional" in text.lower() for text in result["limitations"])


def test_adding_injection_levels_does_not_change_calibration_or_heldout_null_data(
    actual_recovery,
):
    expanded = recover_qpo(
        _recipe(qpo_rms=0.3, generate_events=True),
        _fit_protocol(),
        injection_rms=[0.2, 0.6],
        calibration_trials=32,
        null_trials=32,
        injection_trials=32,
        alpha=0.1,
        seed=76185,
        max_iterations=200,
        starts=1,
        localization_tolerance_hz=0.25,
    )
    assert len(expanded["trials"]["index"]) == 128
    for key in actual_recovery["trials"]:
        np.testing.assert_array_equal(
            expanded["trials"][key][:64], actual_recovery["trials"][key][:64]
        )
    assert expanded["threshold"] == actual_recovery["threshold"]
    assert (
        expanded["metrics"]["heldout_null"]
        == actual_recovery["metrics"]["heldout_null"]
    )
    assert (
        expanded["rng"]["trial_states"][:64]
        == actual_recovery["rng"]["trial_states"][:64]
    )


def test_seeded_recovery_repeats_full_records_without_changing_the_global_rng(
    actual_recovery,
):
    before = np.random.get_state()
    repeated = recover_qpo(
        _recipe(qpo_rms=0.3, generate_events=True),
        _fit_protocol(),
        injection_rms=[0.6],
        calibration_trials=32,
        null_trials=32,
        injection_trials=32,
        alpha=0.1,
        seed=76185,
        max_iterations=200,
        starts=1,
        localization_tolerance_hz=0.25,
    )
    after = np.random.get_state()
    assert before[0] == after[0]
    np.testing.assert_array_equal(before[1], after[1])
    assert before[2:] == after[2:]
    for key in actual_recovery["trials"]:
        np.testing.assert_array_equal(
            repeated["trials"][key], actual_recovery["trials"][key]
        )
    assert repeated["threshold"] == actual_recovery["threshold"]
    assert repeated["metrics"] == actual_recovery["metrics"]
    assert repeated["rng"] == actual_recovery["rng"]


def test_red_process_recovery_restarts_the_same_declared_free_parameter_search_for_each_trial():
    fit = _fit_protocol()
    fit["parameters"]["continuum_amplitude"] = _parameter(5.0, 0.0, 1000.0)
    fit["parameters"]["continuum_index"] = _parameter(1.0, 0.0, 4.0)
    fit["parameters"]["lorentzian_frequency"] = _parameter(1.0, 0.25, 2.5)
    fit["parameters"]["lorentzian_fwhm"] = _parameter(0.25, 0.125, 1.0)
    result = recover_qpo(
        _recipe(red_rms=0.3),
        fit,
        injection_rms=[0.4],
        calibration_trials=32,
        null_trials=32,
        injection_trials=32,
        alpha=0.1,
        seed=89137,
        max_iterations=200,
        starts=3,
    )
    trials = result["trials"]
    assert trials["generation_success"].all()
    assert np.ptp(trials["latent_rate"][:64]) > 0
    checked_null, checked_alternative = 0, 0
    for entry in result["fit_diagnostics"]:
        if entry["null"] is not None:
            initial = entry["null"]["attempts"][0]["initial_values"]
            assert initial["noise"] == 2.0
            assert initial["continuum_amplitude"] == 5.0
            assert initial["continuum_index"] == 1.0
            checked_null += 1
        if entry["alternative"] is not None:
            initial = entry["alternative"]["attempts"][0]["initial_values"]
            assert initial["lorentzian_frequency"] == 1.375
            assert initial["lorentzian_fwhm"] == pytest.approx(np.sqrt(0.125))
            checked_alternative += 1
    assert checked_null == 96
    assert checked_alternative > 0
    assert trials["success"].any()
    if np.any(~trials["success"][:32]):
        assert result["threshold"]["status"] == "unavailable"
        assert not trials["decision_valid"].any()
        assert result["metrics"]["heldout_null"]["estimate"] is None


def test_low_count_realizations_retain_complete_psd_failures_without_artificial_photons():
    result = recover_qpo(
        _recipe(mean_rate=0.01),
        _fit_protocol(),
        injection_rms=[0.2],
        calibration_trials=32,
        null_trials=32,
        injection_trials=32,
        alpha=0.1,
        seed=9813,
        max_iterations=200,
        starts=1,
    )
    trials = result["trials"]
    assert len(trials["index"]) == 96
    assert trials["generation_success"].all()
    assert np.all(trials["latent_rate"] > 0)
    assert np.any(trials["counts"].sum(axis=1) == 0)
    assert trials["counts"].sum() > 0
    empty_segment = np.any(trials["segment_totals"] == 0, axis=1)
    assert empty_segment.any()
    np.testing.assert_array_equal(trials["psd_success"], ~empty_segment)
    assert not trials["decision_valid"].any()
    psd_failures = {
        item["index"] for item in result["failures"] if item["stage"] == "psd"
    }
    assert psd_failures == set(np.flatnonzero(empty_segment))
    assert np.all(trials["psd_power"][empty_segment] == 0)
    assert np.all(trials["null_parameters"][~trials["success"]] == 0)
    assert result["threshold"]["status"] == "unavailable"
    for metric in (result["metrics"]["heldout_null"], result["metrics"]["injected"][0]):
        assert metric["estimate"] is None
        assert metric["total_trials"] == metric["unknown_trials"] == 32
        assert metric["interval"] == [0.0, 1.0]


@pytest.mark.parametrize(
    "changes",
    [
        {"injection_rms": [0.0]},
        {"injection_rms": [-0.1]},
        {"injection_rms": [1.1]},
        {"injection_rms": [0.2, 0.2]},
        {"injection_rms": [0.1 * index for index in range(1, 10)]},
        {"calibration_trials": 31},
        {"null_trials": 31},
        {"injection_trials": 31},
        {"calibration_trials": 2048, "null_trials": 2048},
        {"alpha": 0.01},
        {"max_iterations": 19},
        {"starts": 0},
        {"localization_tolerance_hz": 0.0},
        {"localization_tolerance_hz": np.nan},
    ],
)
def test_invalid_unresolved_or_excessive_recovery_controls_are_refused(changes):
    controls = {
        "injection_rms": [0.2],
        "calibration_trials": 32,
        "null_trials": 32,
        "injection_trials": 32,
        "alpha": 0.1,
        "max_iterations": 200,
        "starts": 1,
        **changes,
    }
    with pytest.raises(ValueError):
        validate_recovery_inputs(_recipe(), _fit_protocol(), **controls)


def test_recovery_refuses_trajectory_and_fit_work_before_full_trial_allocation():
    controls = dict(
        injection_rms=[0.2],
        calibration_trials=32,
        null_trials=32,
        injection_trials=32,
        alpha=0.1,
        starts=1,
        max_iterations=200,
    )
    with pytest.raises(ValueError, match="trajector"):
        validate_recovery_inputs(
            _recipe(duration=4096.0, gti=None), _fit_protocol(), **controls
        )
    with pytest.raises(ValueError, match="fit-work"):
        validate_recovery_inputs(
            _recipe(duration=512.0, segment_size=512.0, gti=None),
            _fit_protocol(),
            **{**controls, "starts": 5, "max_iterations": 3000},
        )


def test_recovery_cancellation_is_cooperative_before_and_after_real_observations():
    controls = dict(
        injection_rms=[0.2],
        calibration_trials=32,
        null_trials=32,
        injection_trials=32,
        alpha=0.1,
        seed=91,
        starts=1,
        max_iterations=200,
    )
    with pytest.raises(FitCancelled):
        recover_qpo(_recipe(), _fit_protocol(), **controls, should_cancel=lambda: True)
    cancelled = False
    progress = []

    def emit(kind, value):
        nonlocal cancelled
        if kind == "progress":
            progress.append(value)
            if "Completed 3 of" in value[1]:
                cancelled = True

    with pytest.raises(FitCancelled):
        recover_qpo(
            _recipe(),
            _fit_protocol(),
            **controls,
            emit=emit,
            should_cancel=lambda: cancelled,
        )
    assert any("Completed 3 of" in value[1] for value in progress)
    assert not any("Completed 4 of" in value[1] for value in progress)


def test_valid_zero_fourier_powers_survive_psd_stage_and_refuse_gamma_fit_without_redraw():
    controls = _recipe(
        duration=8.0,
        dt=1.0,
        mean_rate=0.5,
        qpo_frequency=0.25,
        qpo_fwhm=0.125,
        segment_size=8.0,
        gti=None,
    )
    fit = _fit_protocol()
    fit["min_freq"], fit["max_freq"] = 0.125, 0.375
    fit["parameters"]["lorentzian_frequency"] = _parameter(0.25, 0.125, 0.375, True)
    fit["parameters"]["lorentzian_fwhm"] = _parameter(0.125, 0.125, 0.125, True)
    result = recover_qpo(
        controls,
        fit,
        injection_rms=[0.2],
        calibration_trials=32,
        null_trials=32,
        injection_trials=32,
        alpha=0.1,
        seed=9816,
        max_iterations=200,
        starts=1,
    )
    trials = result["trials"]
    fit_input_failures = {
        item["index"] for item in result["failures"] if item["stage"] == "fit_input"
    }
    assert fit_input_failures
    for index in fit_input_failures:
        assert trials["generation_success"][index]
        assert trials["psd_success"][index]
        assert not trials["success"][index]
        assert trials["segment_totals"][index, 0] > 0
        expected = (
            2
            * np.abs(np.fft.rfft(trials["counts"][index])[1:-1]) ** 2
            / trials["counts"][index].sum()
        )
        np.testing.assert_allclose(
            trials["psd_power"][index], expected, rtol=3e-13, atol=1e-14
        )
        assert np.any(expected == 0)
        assert trials["m"][index] == 1
        assert np.all(trials["null_parameters"][index] == 0)
    for item in result["failures"]:
        if item["stage"] == "psd":
            assert not trials["psd_success"][item["index"]]
            assert trials["counts"][item["index"]].sum() == 0


@pytest.mark.parametrize("operation", ["threshold", "summary", "classification"])
def test_masked_outcomes_are_refused_rather_than_materialized_as_valid_scientific_values(
    operation,
):
    scores = _measured_likelihood_scores()[:32]
    masked_scores = np.ma.array(scores, mask=np.arange(32) == 0)
    masked_valid = np.ma.array(np.ones(32, dtype=bool), mask=np.arange(32) == 0)
    threshold = recovery_threshold(scores, np.ones(32, dtype=bool), 0.1)
    with pytest.raises(ValueError):
        if operation == "threshold":
            recovery_threshold(masked_scores, np.ones(32, dtype=bool), 0.1)
        elif operation == "summary":
            summarize_recovery(np.zeros(32, dtype=bool), masked_valid)
        else:
            classify_recovery(
                masked_scores,
                np.ones(32, dtype=bool),
                np.full(32, 2),
                np.zeros(32),
                threshold,
                0.25,
            )


@pytest.mark.parametrize(
    "case", ["tiny_damping_injection", "overflow_injection", "underflow_null"]
)
def test_every_null_and_injected_recipe_is_preflighted_before_a_recovery_cohort(case):
    fit = _fit_protocol()
    if case == "tiny_damping_injection":
        parent = _recipe(qpo_fwhm=1e-308)
        levels = [0.2]
        validate_simulation_recipe(parent)  # The unused zero-rms oscillator is valid.
    else:
        dt = 1e-155 if case == "overflow_injection" else 1e160
        rate = 1e155 if case == "overflow_injection" else 1e-160
        parent = _recipe(
            duration=128 * dt,
            dt=dt,
            mean_rate=rate,
            red_timescale=10 * dt,
            red_rms=0.0 if case == "overflow_injection" else 0.01,
            qpo_rms=0.0 if case == "overflow_injection" else 1.0,
            qpo_frequency=0.125 / dt,
            qpo_fwhm=0.0625 / dt,
            segment_size=32 * dt,
            gti=None,
        )
        fit["min_freq"], fit["max_freq"] = 0.05 / dt, 0.4 / dt
        fit["parameters"]["lorentzian_frequency"] = _parameter(
            0.125 / dt, 0.05 / dt, 0.4 / dt, True
        )
        fit["parameters"]["lorentzian_fwhm"] = _parameter(
            0.0625 / dt, 0.0625 / dt, 0.0625 / dt, True
        )
        validate_simulation_recipe(parent)
        levels = [0.01, 0.2] if case == "overflow_injection" else [0.5]
        # At least one nonnull variant is valid.  Checking only the parent or
        # only the first injection level would miss a deterministic failure.
        validate_simulation_recipe({**parent, "qpo_rms": levels[0]})
    with pytest.raises(ValueError, match="variance|transition|represent|stationary"):
        validate_recovery_inputs(
            parent,
            fit,
            injection_rms=levels,
            calibration_trials=32,
            null_trials=32,
            injection_trials=32,
            alpha=0.1,
            max_iterations=200,
            starts=1,
            localization_tolerance_hz=0.25,
        )
