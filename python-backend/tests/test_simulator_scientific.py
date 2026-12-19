"""Independent stationary-process, Cox-count and observing-window references.

The controls describe latent Gaussian processes.  The scientific references
are Gaussian/lognormal moments and Poisson counting laws, not an assumption
that a fitted periodogram Lorentzian equals the generator's oscillator inputs.
"""

from copy import deepcopy
from functools import lru_cache

import numpy as np
import pytest
from scipy.signal import lfilter
from scipy.stats import chi2

from services.simulator_math import (
    SimulationFailure,
    compute_observation_psd,
    simulate_observation,
    validate_simulation_recipe,
)
from services.psd_fit_math import FitCancelled
from tests.mission_rxte import observed_window


@lru_cache(maxsize=1)
def _rxte_count_rate():
    measured = observed_window(((0, 32),))
    return float(len(measured.time) / np.diff(measured.gti, axis=1).sum())


def recipe(**changes):
    return {
        "duration": 32.0,
        "dt": 0.125,
        "mean_rate": _rxte_count_rate(),
        "red_rms": 0.4,
        "red_timescale": 0.5,
        "qpo_rms": 0.3,
        "qpo_frequency": 0.75,
        "qpo_fwhm": 0.4,
        "segment_size": 4.0,
        "gti": None,
        "generate_events": False,
        **changes,
    }


def _latent_covariance(lag, controls):
    seconds = np.asarray(lag) * controls["dt"]
    red_variance = np.log1p(controls["red_rms"] ** 2)
    oscillator_variance = np.log1p(controls["qpo_rms"] ** 2)
    return red_variance * np.exp(-np.abs(seconds) / controls["red_timescale"]) + (
        oscillator_variance
        * np.exp(-np.pi * controls["qpo_fwhm"] * np.abs(seconds))
        * np.cos(2 * np.pi * controls["qpo_frequency"] * seconds)
    )


def _assert_batched_moment(values, expected, *, batches=64):
    """Six temporal-batch MCSEs, fixed independently of production diagnostics."""
    values = np.asarray(values)
    cells = len(values) // batches
    assert cells >= 128
    means = values[: cells * batches].reshape(batches, cells).mean(axis=1)
    error = means.std(ddof=1) / np.sqrt(batches)
    tolerance = 6 * error + 1e-11 * max(1, abs(expected))
    assert abs(means.mean() - expected) < tolerance


def _same_rng_state(first, second):
    assert first[0] == second[0]
    np.testing.assert_array_equal(first[1], second[1])
    assert first[2:] == second[2:]


@pytest.mark.parametrize(
    "changes",
    [{}, {"red_timescale": 2.0**50, "qpo_fwhm": 2.0**-50}],
)
def test_full_generation_replays_independent_linear_filters_and_poisson_once(changes):
    controls = recipe(**changes)
    before = deepcopy(controls)
    old_global_state = np.random.get_state()
    observation = simulate_observation(controls, seed=18751, stream_key=(17, 3))
    _same_rng_state(old_global_state, np.random.get_state())
    assert controls == before
    bins = round(controls["duration"] / controls["dt"])
    expected_time = (np.arange(bins) + 0.5) * controls["dt"]
    np.testing.assert_array_equal(observation["time"], expected_time)
    generators = [
        np.random.Generator(np.random.PCG64(child))
        for child in np.random.SeedSequence(18751, spawn_key=(17, 3)).spawn(4)
    ]
    for name, generator in zip(("red", "qpo", "poisson", "events"), generators):
        assert (
            observation["rng"]["initial_states"][name] == generator.bit_generator.state
        )
        assert isinstance(generator.bit_generator.state["state"]["state"], int)
        assert generator.bit_generator.state["state"]["state"].bit_length() > 53
    red_rng, oscillator_rng, poisson_rng, event_rng = generators
    red_variance = np.log1p(controls["red_rms"] ** 2)
    oscillator_variance = np.log1p(controls["qpo_rms"] ** 2)
    red_initial = np.sqrt(red_variance) * red_rng.standard_normal()
    red_innovations = red_rng.standard_normal(bins - 1) * np.sqrt(
        red_variance * -np.expm1(-2 * controls["dt"] / controls["red_timescale"])
    )
    red_coefficient = np.exp(-controls["dt"] / controls["red_timescale"])
    red_tail, _ = lfilter(
        [1], [1, -red_coefficient], red_innovations, zi=[red_coefficient * red_initial]
    )
    red = np.r_[red_initial, red_tail]
    oscillator_initial = np.sqrt(oscillator_variance) * oscillator_rng.standard_normal(
        2
    )
    oscillator_noise = oscillator_rng.standard_normal((bins - 1, 2))
    complex_initial = complex(*oscillator_initial)
    oscillator_coefficient = np.exp(
        (-np.pi * controls["qpo_fwhm"] + 2j * np.pi * controls["qpo_frequency"])
        * controls["dt"]
    )
    noise_scale = np.sqrt(
        oscillator_variance
        * -np.expm1(-2 * np.pi * controls["qpo_fwhm"] * controls["dt"])
    )
    complex_noise = noise_scale * (oscillator_noise[:, 0] + 1j * oscillator_noise[:, 1])
    oscillator_tail, _ = lfilter(
        [1],
        [1, -oscillator_coefficient],
        complex_noise,
        zi=[oscillator_coefficient * complex_initial],
    )
    oscillator = np.r_[complex_initial, oscillator_tail]
    expected_rate = controls["mean_rate"] * np.exp(
        red + oscillator.real - (red_variance + oscillator_variance) / 2
    )
    np.testing.assert_allclose(
        observation["latent_rate"], expected_rate, rtol=2e-13, atol=1e-13
    )
    expected_counts = poisson_rng.poisson(
        observation["latent_rate"] * controls["dt"], size=bins
    )
    np.testing.assert_array_equal(observation["counts"], expected_counts)
    for name, generator in zip(("red", "qpo", "poisson", "events"), generators):
        assert observation["rng"]["final_states"][name] == generator.bit_generator.state
    assert observation["events"] is None
    assert observation["counts"].dtype == np.dtype("int64")
    assert observation["latent_rate"].dtype == np.dtype("float64")
    assert np.all(observation["latent_rate"] > 0)
    assert np.all(observation["counts"] >= 0)
    for key, expected in {
        "red": red_initial,
        "qpo_x": oscillator_initial[0],
        "qpo_y": oscillator_initial[1],
    }.items():
        assert observation["latent_initial_state"][key] == pytest.approx(
            expected, rel=2e-13, abs=1e-14
        )
    for key, expected in {
        "red": red[-1],
        "qpo_x": oscillator[-1].real,
        "qpo_y": oscillator[-1].imag,
    }.items():
        assert observation["latent_final_state"][key] == pytest.approx(
            expected, rel=2e-13, abs=1e-14
        )
    assert observation["latent_rate"].mean() != pytest.approx(
        controls["mean_rate"], rel=1e-10
    )


@pytest.mark.parametrize("red_rms,qpo_rms", [(0.4, 0.0), (0.0, 0.3), (0.4, 0.3)])
def test_stationary_gaussian_lognormal_and_cox_moments_have_independent_references(
    red_rms, qpo_rms
):
    controls = recipe(duration=4096.0, mean_rate=32.0, red_rms=red_rms, qpo_rms=qpo_rms)
    observation = simulate_observation(controls, seed=749183)
    rate, counts = observation["latent_rate"], observation["counts"]
    variance = _latent_covariance(0, controls)
    log_rate = np.log(rate / controls["mean_rate"]) + variance / 2
    _assert_batched_moment(log_rate, 0.0)
    _assert_batched_moment(log_rate**2, variance)
    _assert_batched_moment(rate, controls["mean_rate"])
    expected_count = controls["mean_rate"] * controls["dt"]
    _assert_batched_moment(counts, expected_count)
    _assert_batched_moment(counts * (counts - 1), expected_count**2 * np.exp(variance))
    _assert_batched_moment(
        (counts - expected_count) ** 2,
        expected_count + expected_count**2 * np.expm1(variance),
    )
    for lag in (1, 2, 5, 8):
        covariance = _latent_covariance(lag, controls)
        _assert_batched_moment(log_rate[:-lag] * log_rate[lag:], covariance)
        _assert_batched_moment(
            (rate[:-lag] - controls["mean_rate"])
            * (rate[lag:] - controls["mean_rate"]),
            controls["mean_rate"] ** 2 * np.expm1(covariance),
        )
        _assert_batched_moment(
            (counts[:-lag] - expected_count) * (counts[lag:] - expected_count),
            expected_count**2 * np.expm1(covariance),
        )


def test_both_initial_oscillator_coordinates_and_red_state_are_stationary():
    controls = recipe(duration=4.0, qpo_frequency=2.0, qpo_fwhm=0.2)
    states = [
        simulate_observation(controls, seed=seed)["latent_initial_state"]
        for seed in range(256)
    ]
    for name, variance in (
        ("red", np.log1p(controls["red_rms"] ** 2)),
        ("qpo_x", np.log1p(controls["qpo_rms"] ** 2)),
        ("qpo_y", np.log1p(controls["qpo_rms"] ** 2)),
    ):
        values = np.array([state[name] for state in states])
        assert abs(values.mean()) < 6 * np.sqrt(variance / len(values))
        statistic = np.sum(values**2) / variance
        assert chi2.ppf(1e-6, len(values)) < statistic < chi2.ppf(1 - 1e-6, len(values))


def test_white_poisson_control_has_no_second_poisson_draw_or_forced_counts():
    controls = recipe(duration=4096.0, mean_rate=32.0, red_rms=0.0, qpo_rms=0.0)
    observation = simulate_observation(controls, seed=39167)
    np.testing.assert_array_equal(observation["latent_rate"], np.full(32768, 32.0))
    counts = observation["counts"]
    _assert_batched_moment(counts, 4.0)
    _assert_batched_moment((counts - 4.0) ** 2, 4.0)
    _assert_batched_moment(counts * (counts - 1), 16.0)
    assert np.any(counts == 0)
    assert np.any(counts > 8)


def test_full_grid_and_components_do_not_reset_or_resample_at_observing_gaps():
    controls = recipe(gti=[[0.0, 4.0], [8.0, 12.0], [20.0, 32.0]])
    observed = simulate_observation(controls, seed=18947)
    complete = simulate_observation(recipe(), seed=18947)
    for key in ("time", "latent_rate", "counts"):
        np.testing.assert_array_equal(observed[key], complete[key])
    assert observed["latent_initial_state"] == complete["latent_initial_state"]
    assert observed["latent_final_state"] == complete["latent_final_state"]
    assert observed["rng"] == complete["rng"]
    expected_mask = np.zeros(256, dtype=bool)
    expected_mask[:32] = True
    expected_mask[64:96] = True
    expected_mask[160:] = True
    np.testing.assert_array_equal(observed["observed_mask"], expected_mask)
    assert np.any(observed["counts"][~expected_mask] > 0)
    assert observed["diagnostics"]["realized_full_counts"] == int(
        observed["counts"].sum()
    )
    assert observed["diagnostics"]["realized_observed_counts"] == int(
        observed["counts"][expected_mask].sum()
    )


def test_optional_events_are_conditional_uniform_counts_with_exact_bin_and_gti_ownership():
    controls = recipe(gti=[[0.0, 4.0], [8.0, 12.0], [20.0, 32.0]])
    plain = simulate_observation(controls, seed=98137, stream_key=(0,))
    events = simulate_observation(
        {**controls, "generate_events": True}, seed=98137, stream_key=(0,)
    )
    for key in ("latent_rate", "counts", "observed_mask", "time"):
        np.testing.assert_array_equal(events[key], plain[key])
    for name in ("red", "qpo", "poisson"):
        assert events["rng"]["final_states"][name] == plain["rng"]["final_states"][name]
    generator = np.random.Generator(np.random.PCG64())
    generator.bit_generator.state = events["rng"]["initial_states"]["events"]
    expected = []
    for index in np.flatnonzero(events["observed_mask"]):
        within_bin = np.sort(generator.random(int(events["counts"][index])))
        expected.extend(index * controls["dt"] + within_bin * controls["dt"])
    np.testing.assert_array_equal(events["events"], np.asarray(expected))
    assert generator.bit_generator.state == events["rng"]["final_states"]["events"]
    histogram, _ = np.histogram(events["events"], bins=np.arange(257) * controls["dt"])
    np.testing.assert_array_equal(
        histogram, np.where(events["observed_mask"], events["counts"], 0)
    )
    assert np.all(np.diff(events["events"]) >= 0)
    membership = np.zeros(len(events["events"]), dtype=bool)
    for start, stop in controls["gti"]:
        membership |= (events["events"] >= start) & (events["events"] < stop)
    assert membership.all()


def test_component_streams_preserve_the_same_red_realization_when_adding_an_oscillator():
    red = simulate_observation(recipe(qpo_rms=0.0), seed=601723)
    oscillator = simulate_observation(recipe(red_rms=0.0), seed=601723)
    combined = simulate_observation(recipe(), seed=601723)
    vr, vq = np.log1p(0.4**2), np.log1p(0.3**2)
    rate = _rxte_count_rate()
    red_z = np.log(red["latent_rate"] / rate) + vr / 2
    oscillator_z = np.log(oscillator["latent_rate"] / rate) + vq / 2
    combined_z = np.log(combined["latent_rate"] / rate) + (vr + vq) / 2
    np.testing.assert_allclose(combined_z, red_z + oscillator_z, rtol=1e-12, atol=1e-14)
    for observation in (red, oscillator):
        for name in ("red", "qpo"):
            assert (
                observation["rng"]["initial_states"][name]
                == combined["rng"]["initial_states"][name]
            )
            assert (
                observation["rng"]["final_states"][name]
                == combined["rng"]["final_states"][name]
            )


def test_combined_fractional_rms_follows_the_product_of_isolated_component_moments():
    controls = recipe(red_rms=1.0, qpo_rms=1.0)
    observation = simulate_observation(controls, seed=8153)
    # Independent lognormal components multiply: E[(R_red*R_qpo)^2]
    # equals the product of their isolated second moments, not their sum.
    fractional_variance = (1 + controls["red_rms"] ** 2) * (
        1 + controls["qpo_rms"] ** 2
    ) - 1
    assert fractional_variance == 3.0
    expected = np.sqrt(fractional_variance)
    assert observation["recipe"]["effective"][
        "combined_rate_fractional_rms"
    ] == pytest.approx(expected, rel=2e-14)
    assert observation["theory"]["combined_rate_fractional_rms"] == pytest.approx(
        expected, rel=2e-14
    )
    assert observation["theory"]["rate_variance"] == pytest.approx(
        controls["mean_rate"] ** 2 * fractional_variance, rel=2e-13
    )


def test_valid_zero_photon_observations_are_not_redrawn_or_given_artificial_counts():
    controls = recipe(mean_rate=1e-10, red_rms=0.0, qpo_rms=0.0, generate_events=True)
    observation = simulate_observation(controls, seed=71)
    assert np.count_nonzero(observation["counts"]) == 0
    assert len(observation["events"]) == 0
    with pytest.raises(Exception) as failure:
        compute_observation_psd(observation)
    assert type(failure.value).__name__ == "PSDUnavailable"


@pytest.mark.parametrize(
    "changes",
    [
        {"duration": 0.0},
        {"duration": np.nan},
        {"duration": True},
        {"duration": 32.0625},
        {"dt": 0.0},
        {"mean_rate": 0.0},
        {"red_rms": -0.1},
        {"red_rms": 1.01},
        {"qpo_rms": -0.1},
        {"qpo_rms": 1.01},
        {"red_timescale": 0.0},
        {"qpo_fwhm": 0.0},
        {"qpo_frequency": 0.0},
        {"qpo_frequency": 4.0},
        {"qpo_frequency": 4.1},
        {"segment_size": 4.0625},
        {"gti": []},
        {"gti": [[0.0, 12.0], [8.0, 32.0]]},
        {"gti": [[16.0, 32.0], [0.0, 8.0]]},
        {"gti": [[0.0, 0.2]]},
        {"gti": [[-0.125, 8.0]]},
        {"gti": [[0.0, 32.125]]},
        {"gti": [[0.0, 0.0]]},
        {"gti": np.ma.array([[0.0, 32.0]], mask=[[True, False]])},
        {"duration": 32768.125},
        {"mean_rate": 1000000.0},
        {"mean_rate": 3000.0, "generate_events": True},
    ],
)
def test_unrepresentable_unsupported_or_excessive_generation_is_refused_before_allocation(
    changes,
):
    with pytest.raises(ValueError):
        validate_simulation_recipe(recipe(**changes))


def test_expected_event_budget_uses_observed_exposure_and_does_not_limit_counts_only():
    validate_simulation_recipe(recipe(mean_rate=3000.0, generate_events=False))
    validate_simulation_recipe(
        recipe(mean_rate=3000.0, generate_events=True, gti=[[0.0, 16.0]])
    )


def test_generation_cancellation_propagates_and_does_not_publish_a_partial_realization():
    with pytest.raises(FitCancelled):
        simulate_observation(recipe(), seed=71, should_cancel=lambda: True)


def _extreme_recipe(mean_rate, dt, bins, **changes):
    return recipe(
        duration=bins * dt,
        dt=dt,
        mean_rate=mean_rate,
        red_rms=0.0,
        qpo_rms=0.0,
        red_timescale=10 * dt,
        qpo_frequency=0.1 / dt,
        qpo_fwhm=0.1 / dt,
        segment_size=4 * dt,
        **changes,
    )


@pytest.mark.parametrize("mean_rate,dt,bins", [(1e155, 1e-155, 8), (1e308, 1e-308, 4)])
def test_representable_extreme_white_poisson_rates_use_zero_aware_and_scaled_diagnostics(
    mean_rate, dt, bins
):
    controls = _extreme_recipe(mean_rate, dt, bins)
    observation = simulate_observation(controls, seed=742)
    np.testing.assert_array_equal(observation["latent_rate"], np.full(bins, mean_rate))
    assert observation["theory"]["rate_variance"] == 0.0
    assert observation["theory"]["count_mean_per_bin"] == pytest.approx(mean_rate * dt)
    assert observation["theory"]["count_variance_per_bin"] == pytest.approx(
        mean_rate * dt
    )
    assert observation["diagnostics"]["sample_rate_mean"] == mean_rate
    assert observation["diagnostics"]["sample_rate_fractional_rms"] == 0.0
    assert np.isfinite(observation["diagnostics"]["sample_rate_mean"])


def test_representable_large_nonzero_variance_and_relative_diagnostics_do_not_square_the_rate_naively():
    controls = _extreme_recipe(1e155, 1e-155, 8)
    controls["red_rms"] = 1e-3
    observation = simulate_observation(controls, seed=742)
    expected_variance = 1e155 * (1e155 * 1e-6)
    assert observation["theory"]["rate_variance"] == pytest.approx(
        expected_variance, rel=5e-13
    )
    normalized = observation["latent_rate"] / observation["latent_rate"][0]
    relative_rms = normalized.std() / normalized.mean()
    assert relative_rms > 0
    assert observation["diagnostics"]["sample_rate_fractional_rms"] == pytest.approx(
        relative_rms, rel=2e-10
    )
    assert np.isfinite(observation["diagnostics"]["sample_rate_mean"])


@pytest.mark.parametrize("field", ["red_rms", "qpo_rms"])
def test_nonzero_component_variance_cannot_silently_underflow_into_a_disabled_component(
    field,
):
    with pytest.raises(ValueError, match="represent|variance|underflow"):
        validate_simulation_recipe(recipe(**{field: 1e-170}))


@pytest.mark.parametrize("mean_rate,dt", [(1e-200, 1e200), (1e155, 1e-155)])
def test_unrepresentable_nonzero_absolute_rate_variance_is_refused_before_rng(
    mean_rate, dt
):
    controls = _extreme_recipe(mean_rate, dt, 8)
    controls.update(red_rms=0.1, qpo_rms=0.2)
    with pytest.raises(ValueError, match="represent|variance|underflow|overflow"):
        validate_simulation_recipe(controls)


def test_positive_photon_mean_cannot_underflow_into_a_silent_zero_count_process():
    with pytest.raises(ValueError, match="represent|underflow|mean"):
        validate_simulation_recipe(_extreme_recipe(1e-300, 1e-100, 4))


@pytest.mark.parametrize(
    "event_output,mean_rate,stage",
    [(False, 62500.0, "count_budget"), (True, 2500.0, "event_budget")],
)
def test_actual_stochastic_count_limits_refuse_without_redraw_truncation_or_event_allocation(
    event_output, mean_rate, stage
):
    controls = recipe(
        mean_rate=mean_rate,
        red_rms=1.0,
        red_timescale=1e6,
        qpo_rms=0.0,
        generate_events=event_output,
    )
    validate_simulation_recipe(controls)  # Ensemble expectation fits the admission cap.
    with pytest.raises(SimulationFailure) as failure:
        simulate_observation(controls, seed=6)
    attempt = failure.value
    assert attempt.stage == stage
    assert attempt.rng["seed"] == 6
    assert (
        attempt.rng["initial_states"]["poisson"]
        != attempt.rng["final_states"]["poisson"]
    )
    assert (
        attempt.rng["initial_states"]["events"] == attempt.rng["final_states"]["events"]
    )
    if event_output:
        assert attempt.diagnostics["realized_observed_counts"] > 100000
        assert attempt.diagnostics["realized_full_counts"] <= 2000000
    else:
        assert attempt.diagnostics["realized_full_counts"] > 2000000
