"""Independent numerical simulator products, projects and export regressions.

The full hypothetical bin trajectory is preserved across observing gaps;
bin-aligned GTIs separately define which bins enter the published observation.
Scientific assertions use independent count, GTI, random-stream and empirical
decision calculations, rather than the production product validator as an
oracle. Saved products must reopen without stochastic generation or fitting.
"""

from copy import deepcopy
from contextlib import contextmanager
from fractions import Fraction
from functools import lru_cache
import json
import sys
import zipfile

from astropy import units as u
import numpy as np
import pytest
from scipy.signal import lfilter
from scipy.optimize import brentq
from scipy.stats import binom, gamma

from services.io_utility_service import IOUtilityService
from services.project_archive import verify
from services.project_service import ProjectService, decode, encode
from services.result_registry import kind_of
from services.state_manager import StateManager
from tests.rxte_simulator_cases import (
    conditional_measured_rate,
    measured_short_counts,
    projection_generation_request,
    projection_recovery_request,
    sparse_measured_rate,
)
from tests.mission_session import grant, grant_session as grant_session
from tests.test_psd_fit_persistence_export import _read_independently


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


@contextmanager
def _observe_calls(*functions):
    """Record real Python call events without substituting scientific code."""
    calls = []
    codes = {function.__code__: function.__name__ for function in functions}
    previous = sys.getprofile()

    def profile(frame, event, argument):
        if event == "call" and frame.f_code in codes:
            calls.append(codes[frame.f_code])
        if callable(previous):
            previous(frame, event, argument)

    sys.setprofile(profile)
    try:
        yield calls
    finally:
        sys.setprofile(previous)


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


def _export(state, name, destination, format_name, *, expected_id=None):
    record = state.get_analysis_result(name)
    return IOUtilityService(state).export_object(
        "analysis_result",
        name,
        format_name,
        str(destination),
        grant(destination, "write"),
        expected_result_id=record["result_id"] if expected_id is None else expected_id,
    )


def _recipe(*, colored=True, events=True):
    # Six RXTE M82 photons in the declared 1/16 s bin. The controlled
    # simulator intensity is conditional on this bin, not a source average.
    rate = conditional_measured_rate(4.125, 4.1875)
    assert rate == 96.0
    return {
        "duration": 8.0,
        "dt": 0.125,
        "mean_rate": rate,
        "red_rms": 0.25 if colored else 0.0,
        "red_timescale": 0.75,
        "qpo_rms": 0.2 if colored else 0.0,
        "qpo_frequency": 1.5,
        "qpo_fwhm": 0.5,
        "segment_size": 2.0,
        "gti": [[0.0, 3.0], [4.0, 8.0]],
        "generate_events": events,
    }


@lru_cache(maxsize=4)
def _generation_template(*, colored=True, events=True):
    from services.simulator_math import simulate_observation

    return simulate_observation(
        _recipe(colored=colored, events=events), seed=2909, stream_key=(0,)
    )


def _independent_observed_mask(time, dt, intervals):
    left = np.asarray(time) - dt / 2
    right = np.asarray(time) + dt / 2
    observed = np.zeros(len(time), dtype=bool)
    for start, stop in np.asarray(intervals):
        observed |= (left >= start) & (right <= stop)
    return observed


def _assert_generator_replay(generated):
    """Replay documented streams with independent linear filters and laws.

    The red process is evaluated by a scalar linear filter and the damped
    rotation by a complex filter, rather than the production state recurrence.
    The Poisson oracle is conditional on the separately checked saved rates,
    avoiding an artificial requirement that different linear-filter evaluation
    orders produce bit-identical floating-point exponentials.
    """
    recipe = generated["recipe"]["effective"]
    duration, dt = recipe["duration"], recipe["dt"]
    bins = round(duration / dt)
    time = (np.arange(bins, dtype=float) + 0.5) * dt
    np.testing.assert_array_equal(generated["time"], time)
    mask = _independent_observed_mask(time, dt, generated["gti"])
    np.testing.assert_array_equal(generated["observed_mask"], mask)
    rng_metadata = generated["rng"]
    assert rng_metadata["stream_order"] == ["red", "qpo", "poisson", "events"]
    sequence = np.random.SeedSequence(
        rng_metadata["seed"], spawn_key=tuple(rng_metadata["stream_key"])
    )
    streams = {
        name: np.random.Generator(np.random.PCG64(child))
        for name, child in zip(rng_metadata["stream_order"], sequence.spawn(4))
    }
    assert rng_metadata["initial_states"] == {
        name: generator.bit_generator.state for name, generator in streams.items()
    }
    red_variance = np.log1p(recipe["red_rms"] ** 2)
    qpo_variance = np.log1p(recipe["qpo_rms"] ** 2)
    phi = np.exp(-dt / recipe["red_timescale"])
    rho = np.exp(-np.pi * recipe["qpo_fwhm"] * dt)
    angle = 2 * np.pi * recipe["qpo_frequency"] * dt
    initial_red = np.sqrt(red_variance) * streams["red"].standard_normal()
    red = np.empty(bins, dtype=float)
    red[0] = initial_red
    red[1:], _ = lfilter(
        [np.sqrt(red_variance * (1 - phi**2))],
        [1, -phi],
        streams["red"].standard_normal(bins - 1),
        zi=[phi * initial_red],
    )
    normal_initial = streams["qpo"].standard_normal(2)
    initial_qpo = np.sqrt(qpo_variance) * complex(*normal_initial)
    innovation = streams["qpo"].standard_normal((bins - 1, 2))
    complex_innovation = innovation[:, 0] + 1j * innovation[:, 1]
    coefficient = rho * (np.cos(angle) + 1j * np.sin(angle))
    qpo = np.empty(bins, dtype=complex)
    qpo[0] = initial_qpo
    qpo[1:], _ = lfilter(
        [np.sqrt(qpo_variance * (1 - rho**2))],
        [1, -coefficient],
        complex_innovation,
        zi=[coefficient * initial_qpo],
    )
    expected_rate = recipe["mean_rate"] * np.exp(
        red + qpo.real - (red_variance + qpo_variance) / 2
    )
    np.testing.assert_allclose(
        generated["latent_rate"], expected_rate, rtol=5e-13, atol=0
    )
    assert np.all(np.asarray(generated["latent_rate"]) > 0)
    if "latent_initial_state" in generated:
        for key, expected in (
            ("red", initial_red),
            ("qpo_x", initial_qpo.real),
            ("qpo_y", initial_qpo.imag),
        ):
            np.testing.assert_allclose(
                generated["latent_initial_state"][key], expected, rtol=1e-13, atol=1e-15
            )
    if "latent_final_state" in generated:
        for key, expected in (
            ("red", red[-1]),
            ("qpo_x", qpo[-1].real),
            ("qpo_y", qpo[-1].imag),
        ):
            np.testing.assert_allclose(
                generated["latent_final_state"][key], expected, rtol=5e-13, atol=1e-15
            )
    rate = np.asarray(generated["latent_rate"])
    expected_counts = streams["poisson"].poisson(rate * dt, size=bins)
    counts = np.asarray(generated["counts"])
    assert counts.dtype == np.dtype("int64")
    np.testing.assert_array_equal(counts, expected_counts)
    if recipe["generate_events"]:
        event_times = []
        for index in np.flatnonzero(mask):
            uniform = streams["events"].random(int(counts[index]))
            event_times.extend(np.sort(index * dt + uniform * dt))
        np.testing.assert_array_equal(
            generated["events"], np.asarray(event_times, dtype=float)
        )
        binned = np.histogram(generated["events"], np.arange(bins + 1) * dt)[0]
        np.testing.assert_array_equal(binned, np.where(mask, counts, 0))
        membership = np.zeros(len(event_times), dtype=bool)
        for start, stop in np.asarray(generated["gti"]):
            membership |= (np.asarray(event_times) >= start) & (
                np.asarray(event_times) < stop
            )
        assert np.all(membership)
    else:
        assert generated["events"] is None
    assert rng_metadata["final_states"] == {
        name: generator.bit_generator.state for name, generator in streams.items()
    }
    if "diagnostics" in generated:
        diagnostics = generated["diagnostics"]
        np.testing.assert_allclose(
            diagnostics["expected_full_photons"],
            recipe["mean_rate"] * duration,
            rtol=1e-12,
        )
        np.testing.assert_allclose(
            diagnostics["expected_observed_photons"],
            recipe["mean_rate"] * np.sum(mask) * dt,
            rtol=1e-12,
        )
        np.testing.assert_allclose(
            diagnostics["conditional_full_photons"], np.sum(rate) * dt, rtol=1e-12
        )
        np.testing.assert_allclose(
            diagnostics["conditional_observed_photons"],
            np.sum(rate[mask]) * dt,
            rtol=1e-12,
        )
        assert diagnostics["realized_full_counts"] == int(np.sum(counts))
        assert diagnostics["realized_observed_counts"] == int(np.sum(counts[mask]))
        assert diagnostics["observed_bins"] == int(np.sum(mask))


def _parameter(value, lower, upper, *, fixed=False):
    return {
        "value": float(value),
        "lower": float(lower),
        "upper": float(upper),
        "fixed": fixed,
    }


def _fit_protocol(*, iteration_limited=False):
    protocol = {
        "min_freq": 0.5,
        "max_freq": 3.5,
        "parameters": {
            "noise": _parameter(2, 0.01, 100),
            "continuum_amplitude": _parameter(0, 0, 0, fixed=True),
            "continuum_index": _parameter(0, 0, 0, fixed=True),
            "lorentzian_amplitude": _parameter(0.1, 0, 100),
            "lorentzian_frequency": _parameter(1.5, 1.5, 1.5, fixed=True),
            "lorentzian_fwhm": _parameter(0.5, 0.5, 0.5, fixed=True),
        },
    }
    if iteration_limited:
        # Explicit measured-rate optimizer stress: the ordinary fixed-centroid
        # fit is unchanged. Free the resolved peak search and use the minimum
        # public iteration allowance to exercise real nonconvergence.
        protocol["parameters"].update(
            lorentzian_frequency=_parameter(1.5, 0.5, 3.5),
            lorentzian_fwhm=_parameter(0.5, 0.5, 2.0),
        )
    return protocol


@lru_cache(maxsize=5)
def _recovery_template(*, empty_counts=False, bounded=False, iteration_limited=False):
    from services.recovery_math import recover_qpo

    recipe = _recipe(colored=False, events=False)
    if empty_counts:
        # Strongly attenuate the measured single-channel rate for the
        # intentionally empty numerical-control experiment.
        recipe["mean_rate"] = sparse_measured_rate() * 64e-6
    return recover_qpo(
        recipe,
        _fit_protocol(iteration_limited=iteration_limited),
        injection_rms=[0.2, 0.4],
        calibration_trials=32,
        null_trials=256 if bounded else 32,
        injection_trials=128 if bounded else 32,
        alpha=0.1,
        seed=2909,
        max_iterations=20 if iteration_limited else 500,
        starts=2 if iteration_limited else 1,
    )


def _independent_psd(time, counts, observed, gti, dt, segment_size):
    """Direct DFT of complete observed segments; no production FFT/PSD helper."""
    segment_bins = round(segment_size / dt)
    positive_indices = np.arange(1, (segment_bins + 1) // 2)
    transform = np.exp(
        -2j * np.pi * np.outer(positive_indices, np.arange(segment_bins)) / segment_bins
    )
    powers = []
    photons = []
    for start, stop in np.asarray(gti):
        for segment in range(int(np.floor((stop - start) / segment_size))):
            left = start + segment * segment_size
            chosen = observed & (time >= left) & (time < left + segment_size)
            values = np.asarray(counts)[chosen]
            assert len(values) == segment_bins
            if np.sum(values) == 0:
                raise ValueError(
                    "A complete zero-count segment invalidates the PSD experiment"
                )
            powers.append(np.abs(transform @ values) ** 2)
            photons.append(np.sum(values))
    if not powers:
        raise ValueError("No complete positive-count segment")
    power = 2 * np.mean(powers, axis=0) / np.mean(photons)
    frequency = positive_indices / segment_size
    return frequency, power, len(powers)


def _assert_independent_metric(metric, detected, valid):
    total = len(detected)
    known = int(np.count_nonzero(valid))
    unknown = total - known
    detections = int(np.count_nonzero(valid & detected))
    maximum = detections + unknown
    low = (
        0.0
        if detections == 0
        else brentq(
            lambda p: binom.sf(detections - 1, total, p) - 0.025,
            0.0,
            1.0,
            xtol=5e-15,
        )
    )
    high = (
        1.0
        if maximum == total
        else brentq(
            lambda p: binom.cdf(maximum, total, p) - 0.025,
            0.0,
            1.0,
            xtol=5e-15,
        )
    )
    assert metric["detections"] == detections
    assert metric["valid_trials"] == known
    assert metric["unknown_trials"] == unknown
    assert metric["total_trials"] == total
    assert metric["estimate"] == (None if unknown else detections / total)
    assert metric["status"] == ("incomplete" if unknown else "complete")
    assert metric["confidence"] == 0.95
    assert metric["method"] == "clopper_pearson_with_unknown_outcomes"
    np.testing.assert_allclose(metric["interval"], [low, high], rtol=1e-11, atol=2e-13)


def _independent_model(frequency, values):
    names = (
        "noise",
        "continuum_amplitude",
        "continuum_index",
        "lorentzian_amplitude",
        "lorentzian_frequency",
        "lorentzian_fwhm",
    )
    parameters = dict(zip(names, values))
    mean = np.full(len(frequency), parameters["noise"], dtype=float)
    if parameters["continuum_amplitude"] != 0:
        mean += parameters["continuum_amplitude"] * frequency ** (
            -parameters["continuum_index"]
        )
    if len(values) == 6:
        mean += parameters["lorentzian_amplitude"] / (
            1
            + 4
            * (
                (frequency - parameters["lorentzian_frequency"])
                / parameters["lorentzian_fwhm"]
            )
            ** 2
        )
    return mean


def _assert_recovery_replay(recovered):
    """Independent full-trajectory, DFT, density and finite-rank experiment oracle."""
    trials = recovered["trials"]
    axes = recovered["axes"]
    recipe = recovered["recipe"]["effective"]
    injection_grid = recovered["effective_injection_rms"]
    row_count = 64 + 32 * len(injection_grid)
    np.testing.assert_array_equal(trials["index"], np.arange(row_count))
    roles = np.r_[
        np.zeros(32, dtype=int),
        np.ones(32, dtype=int),
        np.full(32 * len(injection_grid), 2),
    ]
    injection_indices = np.r_[
        np.full(64, -1), np.repeat(np.arange(len(injection_grid)), 32)
    ]
    within_role = np.r_[
        np.arange(32), np.arange(32), np.tile(np.arange(32), len(injection_grid))
    ]
    rms = np.r_[np.zeros(64), np.repeat(injection_grid, 32)]
    for name, expected in (
        ("role", roles),
        ("injection_index", injection_indices),
        ("trial_index", within_role),
        ("qpo_rms", rms),
    ):
        np.testing.assert_array_equal(trials[name], expected)
    namespaces = set()
    assert len(recovered["rng"]["trial_states"]) == row_count
    for index in range(row_count):
        metadata = recovered["rng"]["trial_states"][index]
        expected_namespace = (
            1,
            int(roles[index]),
            int(injection_indices[index]) + 1,
            int(within_role[index]),
        )
        assert tuple(metadata["stream_key"]) == expected_namespace
        assert tuple(metadata["stream_key"]) not in namespaces
        assert tuple(metadata["stream_key"]) != (0,)
        namespaces.add(tuple(metadata["stream_key"]))
        assert metadata["seed"] == recovered["rng"]["seed"] == 2909
        if not trials["generation_success"][index]:
            assert np.all(trials["counts"][index] == 0)
            assert np.all(trials["latent_rate"][index] == 0)
            continue
        simulated_recipe = {
            **recipe,
            "qpo_rms": float(rms[index]),
            "generate_events": False,
        }
        _assert_generator_replay(
            {
                **recovered["generation_diagnostics"][index],
                "recipe": {"effective": simulated_recipe},
                "time": axes["time"],
                "latent_rate": trials["latent_rate"][index],
                "counts": trials["counts"][index],
                "observed_mask": axes["observed_mask"],
                "gti": axes["gti"],
                "events": None,
                "rng": metadata,
            }
        )
        starts = np.asarray(axes["segment_start_indices"])
        segment_bins = round(recipe["segment_size"] / recipe["dt"])
        expected_totals = [
            int(np.sum(trials["counts"][index, start : start + segment_bins]))
            for start in starts
        ]
        np.testing.assert_array_equal(trials["segment_totals"][index], expected_totals)
        if not trials["psd_success"][index]:
            assert np.all(trials["psd_power"][index] == 0)
            assert trials["m"][index] == 0
            assert np.any(np.asarray(expected_totals) == 0)
            continue
        frequency, powers, averages = _independent_psd(
            axes["time"],
            trials["counts"][index],
            axes["observed_mask"],
            axes["gti"],
            recipe["dt"],
            recipe["segment_size"],
        )
        np.testing.assert_array_equal(axes["freq"], frequency)
        np.testing.assert_allclose(
            trials["psd_power"][index], powers, rtol=5e-12, atol=1e-11
        )
        assert trials["m"][index] == averages
        if not trials["success"][index]:
            for key in (
                "null_parameters",
                "alternative_parameters",
                "null_log_likelihood",
                "alternative_log_likelihood",
                "lrt",
                "fitted_centroid_offset_hz",
            ):
                assert np.all(trials[key][index] == 0)
            continue
        null_mean = _independent_model(frequency, trials["null_parameters"][index])
        alternative_mean = _independent_model(
            frequency, trials["alternative_parameters"][index]
        )
        null_likelihood = float(
            np.sum(gamma.logpdf(powers, averages, scale=null_mean / averages))
        )
        alternative_likelihood = float(
            np.sum(gamma.logpdf(powers, averages, scale=alternative_mean / averages))
        )
        np.testing.assert_allclose(
            trials["null_log_likelihood"][index], null_likelihood, rtol=1e-10, atol=1e-8
        )
        np.testing.assert_allclose(
            trials["alternative_log_likelihood"][index],
            alternative_likelihood,
            rtol=1e-10,
            atol=1e-8,
        )
        np.testing.assert_allclose(
            trials["lrt"][index],
            max(0.0, 2 * (alternative_likelihood - null_likelihood)),
            rtol=1e-8,
            atol=1e-8,
        )
        np.testing.assert_allclose(
            trials["fitted_centroid_offset_hz"][index],
            trials["alternative_parameters"][index, 4] - recipe["qpo_frequency"],
            rtol=0,
            atol=1e-14,
        )
    threshold = recovered["threshold"]
    calibration = roles == 0
    valid_calibration = np.asarray(trials["success"])[calibration]
    assert threshold["calibration_trials"] == 32
    assert threshold["successful_trials"] == int(np.count_nonzero(valid_calibration))
    assert threshold["failed_trials"] == int(np.count_nonzero(~valid_calibration))
    evaluation = roles != 0
    if np.all(valid_calibration):
        alpha = Fraction(0.1)
        rank = next(k for k in range(1, 33) if Fraction(33 - k, 33) <= alpha)
        assert threshold["status"] == "available"
        assert threshold["rank"] == rank
        assert threshold["value"] == np.sort(trials["lrt"][calibration])[rank - 1]
        assert threshold["comparison"] == "strict_greater_than"
        np.testing.assert_allclose(
            threshold["exchangeability_bound"],
            float(Fraction(33 - rank, 33)),
            rtol=0,
            atol=1e-16,
        )
        np.testing.assert_array_equal(
            np.asarray(trials["decision_valid"])[evaluation],
            np.asarray(trials["success"])[evaluation],
        )
        expected_detection = np.asarray(trials["success"])[evaluation] & (
            np.asarray(trials["lrt"])[evaluation] > threshold["value"]
        )
        np.testing.assert_array_equal(
            np.asarray(trials["detected"])[evaluation], expected_detection
        )
    else:
        assert threshold["status"] == "unavailable"
        assert threshold["value"] is None
        assert not np.any(np.asarray(trials["decision_valid"])[evaluation])
        assert not np.any(np.asarray(trials["detected"])[evaluation])
    _assert_independent_metric(
        recovered["metrics"]["heldout_null"],
        np.asarray(trials["detected"])[roles == 1],
        np.asarray(trials["decision_valid"])[roles == 1],
    )
    assert len(recovered["metrics"]["injected"]) == len(injection_grid)
    for index, injected_rms in enumerate(injection_grid):
        selected = (roles == 2) & (injection_indices == index)
        metric = recovered["metrics"]["injected"][index]
        assert metric["injection_index"] == index
        assert metric["qpo_rms"] == injected_rms
        _assert_independent_metric(
            metric,
            np.asarray(trials["detected"])[selected],
            np.asarray(trials["decision_valid"])[selected],
        )
        offsets = (
            np.asarray(trials["alternative_parameters"])[selected, 4]
            - recipe["qpo_frequency"]
        )
        valid = np.asarray(trials["decision_valid"])[selected]
        tolerance = recovered["protocol"]["localization_tolerance_hz"]
        expected_localized = np.asarray(trials["detected"])[selected] & (
            np.abs(offsets) <= tolerance
        )
        np.testing.assert_array_equal(
            np.asarray(trials["localized"])[selected], expected_localized
        )
        _assert_independent_metric(
            metric["localized_recovery"], expected_localized, valid
        )


def _generation_request(
    *, name="observation", colored=True, events=True, empty_counts=False
):
    recipe = _recipe(colored=colored, events=events)
    if empty_counts:
        recipe["mean_rate"] = sparse_measured_rate() * 64e-6
    return {"output_name": name, "recipe": recipe, "seed": 2909}


@lru_cache(maxsize=4)
def _direct_observation_template(*, colored=True, events=False):
    from services.simulator_math import compute_observation_psd
    from services.simulator_products import build_simulated_observation_record

    generated = deepcopy(_generation_template(colored=colored, events=events))
    snapshot = compute_observation_psd(generated)
    return build_simulated_observation_record(
        name="observation",
        backend_session_id=StateManager().session_id,
        request_dict=_generation_request(colored=colored, events=events),
        math_result=generated,
        psd_result={
            "status": "available",
            "data": snapshot,
            "reason": None,
            "diagnostics": {},
        },
    )


def _make_generated_state(*, colored=True, events=True, empty_counts=False):
    from services.simulator_service import SimulatorService

    state = StateManager()
    request = _generation_request(
        colored=colored, events=events, empty_counts=empty_counts
    )
    result = SimulatorService(state).generate({**request, "background": False})
    assert result["success"], result
    return state


def _recovery_request_for_parent(parent, *, name="recovery", iteration_limited=False):
    return {
        "observation_name": "observation",
        "expected_observation_id": parent["result_id"],
        "output_name": name,
        "calibration_trials": 32,
        "null_trials": 32,
        "injection_trials": 32,
        "injection_rms": [0.2, 0.4],
        "alpha": 0.1,
        **_fit_protocol(iteration_limited=iteration_limited),
        "localization_tolerance_hz": 0.5,
        "seed": 2909,
        "max_iterations": 20 if iteration_limited else 500,
        "starts": 2 if iteration_limited else 1,
    }


def _recovery_request(state, *, name="recovery", iteration_limited=False):
    return _recovery_request_for_parent(
        state.get_analysis_result("observation"), name=name,
        iteration_limited=iteration_limited,
    )


@lru_cache(maxsize=3)
def _direct_recovery_template(*, bounded=False, iteration_limited=False):
    from services.simulator_products import build_qpo_recovery_record

    parent = deepcopy(_direct_observation_template(colored=False, events=False))
    request = _recovery_request_for_parent(parent, iteration_limited=iteration_limited)
    if bounded:
        request.update(null_trials=256, injection_trials=128)
    return build_qpo_recovery_record(
        name="recovery",
        backend_session_id=StateManager().session_id,
        parent_observation=parent,
        request_dict=request,
        math_result=deepcopy(_recovery_template(
            empty_counts=False, bounded=bounded, iteration_limited=iteration_limited,
        )),
    )


def _make_recovery_record(state, *, name="recovery", empty_counts=False, iteration_limited=False):
    from services.simulator_products import build_qpo_recovery_record

    return build_qpo_recovery_record(
        name=name,
        backend_session_id=state.session_id,
        parent_observation=deepcopy(state.get_analysis_result("observation")),
        request_dict=_recovery_request(state, name=name, iteration_limited=iteration_limited),
        math_result=deepcopy(_recovery_template(
            empty_counts=empty_counts, bounded=False, iteration_limited=iteration_limited,
        )),
    )


def _publish_recovery(state, record, *, session=None):
    return state.publish_qpo_recovery_if_parent_current(
        record["name"],
        record,
        "observation",
        record["parent_observation"]["result_id"],
        session or state.session_id,
    )


def _make_recovery_state(*, empty_counts=False, iteration_limited=False):
    state = _make_generated_state(
        colored=False, events=False, empty_counts=empty_counts
    )
    record = _make_recovery_record(
        state, empty_counts=empty_counts, iteration_limited=iteration_limited,
    )
    assert _publish_recovery(state, record)
    return state


def _product_state(kind):
    if kind == "observation":
        return _make_generated_state(), "observation"
    return _make_recovery_state(), "recovery"


@pytest.fixture(params=["observation", "recovery"])
def product_state(request):
    return _product_state(request.param)


@pytest.fixture(params=["observation", "recovery"])
def product_kind(request):
    return request.param


def _renderer(state, names):
    from services.simulator_products import (
        qpo_recovery_projection,
        simulated_observation_projection,
    )

    wrappers = {}
    for name in names:
        record = state.get_analysis_result(name)
        projection = (
            simulated_observation_projection
            if record["schema"] == "stingray-explorer.simulated-observation.v1"
            else qpo_recovery_projection
        )
        view = projection(record)
        wrappers[name] = {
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
    return wrappers


def _assert_native_observation(state, record):
    outputs = record["native_outputs"]
    mask = np.asarray(record["observed_mask"])
    lightcurve, identity = state.copy_lightcurve_data_with_identity(
        outputs["lightcurve"]["name"]
    )
    assert identity == outputs["lightcurve"]["result_id"]
    np.testing.assert_array_equal(lightcurve.time, record["time"][mask])
    np.testing.assert_array_equal(lightcurve.counts, record["counts"][mask])
    np.testing.assert_array_equal(lightcurve.gti, record["gti"])
    assert lightcurve.dt == record["recipe"]["effective"]["dt"]
    assert lightcurve.err_dist == "poisson"
    if record["events"] is not None:
        events = state.get_event_data(outputs["events"]["name"])
        assert (
            state.get_event_identity(outputs["events"]["name"])
            == outputs["events"]["result_id"]
        )
        actual_times = (
            np.empty(0, dtype=float)
            if events.time is None and len(record["events"]) == 0
            else events.time
        )
        np.testing.assert_array_equal(actual_times, record["events"])
        np.testing.assert_array_equal(events.gti, record["gti"])
    else:
        assert outputs["events"] is None
    if record["psd"]["status"] == "available":
        spectrum = state.get_spectrum_data(outputs["spectrum"]["name"])
        assert spectrum.result_identity["result_id"] == outputs["spectrum"]["result_id"]
        np.testing.assert_array_equal(spectrum.freq, record["psd"]["data"]["freq"])
        np.testing.assert_array_equal(spectrum.power, record["psd"]["data"]["power"])
    else:
        assert outputs["spectrum"] is None


@pytest.mark.parametrize("colored", [False, True])
@pytest.mark.parametrize("events", [False, True])
@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_observation_export_has_complete_bins_events_and_independent_physics(
    grant_session, tmp_path, colored, events, format_name
):
    grant_session.submit(
        _observation_export_has_complete_bins_events_and_independent_physics,
        tmp_path,
        colored,
        events,
        format_name,
    ).result()


def _observation_export_has_complete_bins_events_and_independent_physics(
    tmp_path, colored, events, format_name
):
    state = _make_generated_state(colored=colored, events=events)
    original = deepcopy(state.get_analysis_result("observation"))
    _assert_generator_replay(original)
    _assert_native_observation(state, original)
    assert np.any(original["counts"][~original["observed_mask"]] > 0)
    destination = tmp_path / f"observation.{format_name}"
    result = _export(state, "observation", destination, format_name)
    assert result["success"], result
    assert result["data"]["verified"]
    assert result["data"]["verification"]["semantic_round_trip"]
    table, metadata = _read_independently(destination, format_name)
    assert table.colnames == [
        "index",
        "time",
        "latent_rate",
        "expected_counts",
        "counts",
        "observed_mask",
    ]
    assert len(table) == 64
    np.testing.assert_array_equal(table["index"], np.arange(64))
    for name in table.colnames[1:]:
        np.testing.assert_array_equal(table[name], original[name])
    assert table["counts"].dtype.kind in "iu"
    assert table["counts"].dtype.itemsize == 8
    assert table["observed_mask"].dtype.kind == "b"
    assert table["time"].unit == u.s
    assert table["latent_rate"].unit == u.ct / u.s
    assert table["counts"].unit == table["expected_counts"].unit == u.ct
    np.testing.assert_array_equal(
        table["expected_counts"],
        np.asarray(table["latent_rate"]) * original["recipe"]["effective"]["dt"],
    )
    expected_metadata = {
        name: _plain(value)
        for name, value in original.items()
        if name
        not in {"time", "latent_rate", "expected_counts", "counts", "observed_mask"}
    }
    assert metadata["simulated_observation"] == expected_metadata
    assert metadata["result_identity"]["result_id"] == original["result_id"]
    assert metadata["simulated_observation"]["events"] == _plain(original["events"])
    assert "hypothetical" in metadata["bin_column_convention"]
    _assert_exact_tree(state.get_analysis_result("observation"), original)


def test_optional_events_do_not_change_the_latent_or_count_realization():
    for colored in (False, True):
        with_events = _generation_template(colored=colored, events=True)
        without_events = _generation_template(colored=colored, events=False)
        for name in ("time", "latent_rate", "counts", "observed_mask", "gti"):
            np.testing.assert_array_equal(with_events[name], without_events[name])
        for name in ("red", "qpo", "poisson"):
            assert (
                with_events["rng"]["final_states"][name]
                == without_events["rng"]["final_states"][name]
            )
        assert (
            without_events["rng"]["initial_states"]["events"]
            == without_events["rng"]["final_states"]["events"]
        )


def _assert_iteration_limited_recovery(record):
    """Require genuine successful and iteration-limited fits in one product."""
    trials = record["trials"]
    assert len(trials["index"]) == 128
    assert record["protocol"]["max_iterations"] == 20
    assert record["protocol"]["starts"] == 2
    assert np.all(trials["generation_success"])
    assert np.all(trials["psd_success"])
    assert np.count_nonzero(trials["success"]) >= 2
    failed = np.flatnonzero(~trials["success"])
    assert len(failed) > 0
    assert record["status"] == "incomplete"
    assert {item["index"] for item in record["failures"]} == set(failed)
    exhausted = False
    for failure in record["failures"]:
        assert failure["stage"] in {"null_fit", "alternative_fit"}
        stage = failure["stage"].removesuffix("_fit")
        diagnostic = record["fit_diagnostics"][failure["index"]][stage]
        assert diagnostic["success"] is False
        assert diagnostic["message"] == failure["message"]
        exhausted |= diagnostic["iterations"] == record["protocol"]["max_iterations"]
    assert exhausted, "An actual optimizer must exhaust the declared iteration budget"


@pytest.mark.parametrize(
    "empty_counts,iteration_limited",
    [pytest.param(False, False, id="False"), pytest.param(True, False, id="True"),
     pytest.param(False, True, id="iteration-limited")],
)
@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_recovery_exports_every_full_trajectory_psd_fit_and_failed_stage(
    grant_session, tmp_path, empty_counts, iteration_limited, format_name
):
    grant_session.submit(
        _recovery_exports_every_full_trajectory_psd_fit_and_failed_stage,
        tmp_path,
        empty_counts,
        iteration_limited,
        format_name,
    ).result()


def _recovery_exports_every_full_trajectory_psd_fit_and_failed_stage(
    tmp_path, empty_counts, iteration_limited, format_name
):
    state = _make_recovery_state(
        empty_counts=empty_counts, iteration_limited=iteration_limited,
    )
    original = deepcopy(state.get_analysis_result("recovery"))
    _assert_recovery_replay(original)
    destination = tmp_path / f"recovery.{format_name}"
    result = _export(state, "recovery", destination, format_name)
    assert result["success"], result
    assert result["data"]["verified"]
    assert result["data"]["verification"]["semantic_round_trip"]
    table, metadata = _read_independently(destination, format_name)
    assert len(table) == 128
    assert table.colnames == [
        "index",
        "role",
        "injection_index",
        "trial_index",
        "m",
        "generation_success",
        "psd_success",
        "success",
        "detected",
        "decision_valid",
        "localized",
        "qpo_rms",
        "null_log_likelihood",
        "alternative_log_likelihood",
        "lrt",
        "fitted_centroid_offset_hz",
        "counts",
        "latent_rate",
        "psd_power",
        "segment_totals",
        "null_parameters",
        "alternative_parameters",
    ]
    for name in table.colnames:
        np.testing.assert_array_equal(table[name], original["trials"][name])
    for name, width in (
        ("counts", 64),
        ("latent_rate", 64),
        ("psd_power", 7),
        ("segment_totals", 3),
        ("null_parameters", 3),
        ("alternative_parameters", 6),
    ):
        assert np.shape(table[name]) == (128, width)
    assert table["counts"].dtype.kind in "iu"
    assert table["counts"].dtype.itemsize == 8
    for name in (
        "generation_success",
        "psd_success",
        "success",
        "detected",
        "decision_valid",
        "localized",
    ):
        assert table[name].dtype.kind == "b"
    assert table["counts"].unit == table["segment_totals"].unit == u.ct
    assert table["latent_rate"].unit == u.ct / u.s
    assert table["fitted_centroid_offset_hz"].unit == u.Hz
    assert table["alternative_parameters"].unit is None
    assert metadata["parameter_columns"]["alternative_parameters"] == [
        {
            "name": name,
            "unit": "Hz" if name in {"lorentzian_frequency", "lorentzian_fwhm"} else "",
        }
        for name in (
            "noise",
            "continuum_amplitude",
            "continuum_index",
            "lorentzian_amplitude",
            "lorentzian_frequency",
            "lorentzian_fwhm",
        )
    ]
    assert metadata["qpo_recovery"] == {
        name: _plain(value) for name, value in original.items() if name != "trials"
    }
    assert metadata["result_identity"]["result_id"] == original["result_id"]
    assert "every original role" in metadata["trial_column_convention"]
    if empty_counts:
        assert np.all(original["trials"]["generation_success"])
        assert not np.any(original["trials"]["psd_success"])
        assert np.all(original["trials"]["counts"] == 0)
        assert np.all(original["trials"]["latent_rate"] > 0)
        assert len(original["failures"]) == 128
        assert original["threshold"]["status"] == "unavailable"
        assert original["metrics"]["heldout_null"]["estimate"] is None
        assert original["metrics"]["heldout_null"]["interval"] == [0.0, 1.0]
    else:
        fit_failures = (
            ~original["trials"]["success"] & original["trials"]["psd_success"]
        )
        assert np.any(original["trials"]["success"])
        if iteration_limited:
            _assert_iteration_limited_recovery(original)
        else:
            # The ordinary experiment must retain its available threshold,
            # irrespective of incidental optimizer convergence differences.
            assert original["threshold"]["status"] == "available"
        assert np.all(original["trials"]["counts"][fit_failures].sum(axis=1) > 0)
        assert np.all(original["trials"]["latent_rate"][fit_failures] > 0)
        assert np.all(original["trials"]["psd_power"][fit_failures] >= 0)
        assert np.all(original["trials"]["null_parameters"][fit_failures] == 0)
    _assert_exact_tree(state.get_analysis_result("recovery"), original)


@pytest.mark.parametrize(
    "change",
    [
        "warnings_erased",
        "native_provenance_id",
        "masked_counts",
        "masked_rate",
        "masked_observed_mask",
        "psd_common_mean",
        "psd_mean_segment_counts",
        "psd_segments_available",
        "psd_used_bins",
        "psd_discarded_bins",
        "psd_discarded_ranges",
        "psd_gap_bins",
        "psd_missing_segment_starts",
        "psd_missing_segment_totals",
    ],
)
def test_observation_metadata_cannot_erase_window_accounting_or_hidden_masks(change):
    from services.simulator_products import validate_simulated_observation

    record = deepcopy(_direct_observation_template())
    assert len(record["warnings"]) >= 2
    if change == "warnings_erased":
        record["warnings"] = []
    elif change == "native_provenance_id":
        record["provenance"]["native_outputs"]["lightcurve"]["result_id"] = (
            "forged-native-id"
        )
    elif change.startswith("masked_"):
        key = {
            "masked_counts": "counts",
            "masked_rate": "latent_rate",
            "masked_observed_mask": "observed_mask",
        }[change]
        hidden = np.zeros(len(record[key]), dtype=bool)
        hidden[1] = True
        record[key] = np.ma.array(record[key], mask=hidden)
    else:
        snapshot = record["psd"]["data"]
        if change == "psd_common_mean":
            snapshot["use_common_mean"] = False
        elif change == "psd_mean_segment_counts":
            snapshot["mean_segment_counts"] *= 2
        elif change == "psd_segments_available":
            snapshot["segments_available"] -= 1
        elif change == "psd_used_bins":
            snapshot["used_bins"] -= 1
        elif change == "psd_discarded_bins":
            snapshot["discarded_observed_bins"] += 1
        elif change == "psd_discarded_ranges":
            snapshot["discarded_tail_ranges"] = []
        elif change == "psd_gap_bins":
            snapshot["gap_bins"] += 1
        elif change == "psd_missing_segment_starts":
            del snapshot["segment_start_indices"]
        elif change == "psd_missing_segment_totals":
            del snapshot["segment_totals"]
    with pytest.raises((ValueError, TypeError)):
        validate_simulated_observation(record)


@pytest.mark.parametrize(
    "change",
    [
        "warnings_erased",
        "generation_sample_mean",
        "generation_conditional_photons",
        "snapshot_effective_recipe",
        "snapshot_identity_recipe",
        "snapshot_identity_stripped",
        "masked_counts",
        "masked_rates",
        "masked_psd",
        "masked_success",
        "cohort_rng_collision",
        "threshold_value",
        "heldout_metric",
        "localized_metric",
        "fitted_offset",
    ],
)
def test_recovery_product_cannot_forge_diagnostics_snapshots_or_role_consistency(
    change,
):
    from services.simulator_products import validate_qpo_recovery

    record = deepcopy(_direct_recovery_template())
    if change == "warnings_erased":
        record["warnings"] = []
    elif change == "generation_sample_mean":
        record["generation_diagnostics"][0]["diagnostics"]["sample_rate_mean"] = (
            123456.0
        )
    elif change == "generation_conditional_photons":
        record["generation_diagnostics"][0]["diagnostics"][
            "conditional_full_photons"
        ] = 123456.0
    elif change == "snapshot_effective_recipe":
        record["input_snapshot"]["observation_recipe"]["effective"]["mean_rate"] = (
            123456.0
        )
    elif change == "snapshot_identity_recipe":
        record["input_snapshot"]["observation_identity"]["settings"]["effective"][
            "recipe"
        ]["mean_rate"] = 123456.0
    elif change == "snapshot_identity_stripped":
        original = record["input_snapshot"]["observation_identity"]
        record["input_snapshot"]["observation_identity"] = {
            key: original[key] for key in ("schema", "result_id", "backend_session_id")
        }
    elif change.startswith("masked_"):
        key = {
            "masked_counts": "counts",
            "masked_rates": "latent_rate",
            "masked_psd": "psd_power",
            "masked_success": "success",
        }[change]
        hidden = np.zeros(np.shape(record["trials"][key]), dtype=bool)
        hidden.flat[1] = True
        record["trials"][key] = np.ma.array(record["trials"][key], mask=hidden)
    elif change == "cohort_rng_collision":
        record["rng"]["trial_states"][32] = deepcopy(record["rng"]["trial_states"][0])
    elif change == "threshold_value":
        assert record["threshold"]["status"] == "available"
        record["threshold"]["value"] += 1.0
    elif change == "heldout_metric":
        record["metrics"]["heldout_null"]["estimate"] = 0.999
    elif change == "localized_metric":
        record["metrics"]["injected"][0]["localized_recovery"]["estimate"] = 0.999
    else:
        index = int(np.flatnonzero(record["trials"]["success"])[0])
        record["trials"]["fitted_centroid_offset_hz"][index] += 1.0
    with pytest.raises((ValueError, TypeError)):
        validate_qpo_recovery(record)


def _refresh_recovery_decisions(record):
    """Construct internally consistent mutation fixtures; never an assertion oracle."""
    from services.recovery_math import classify_recovery, summarize_recovery

    trials = record["trials"]
    decisions = classify_recovery(
        trials["lrt"],
        trials["success"],
        trials["role"],
        trials["fitted_centroid_offset_hz"],
        record["threshold"],
        record["protocol"]["localization_tolerance_hz"],
    )
    trials.update(decisions)
    heldout = trials["role"] == 1
    record["metrics"] = {
        "heldout_null": summarize_recovery(
            trials["detected"][heldout], trials["decision_valid"][heldout]
        ),
        "injected": [],
    }
    for index, rms in enumerate(record["effective_injection_rms"]):
        selected = (trials["role"] == 2) & (trials["injection_index"] == index)
        record["metrics"]["injected"].append(
            {
                "injection_index": index,
                "qpo_rms": rms,
                **summarize_recovery(
                    trials["detected"][selected], trials["decision_valid"][selected]
                ),
                "localized_recovery": summarize_recovery(
                    trials["localized"][selected], trials["decision_valid"][selected]
                ),
            }
        )
    record["status"] = (
        "complete"
        if bool(np.all(trials["success"]))
        and record["threshold"]["status"] == "available"
        else "incomplete"
    )


@pytest.mark.parametrize("stage", ["null_fit", "psd"])
def test_coherent_failed_stage_claim_requires_matching_actual_stage_diagnostics(stage):
    from services.simulator_products import validate_qpo_recovery

    record = deepcopy(_direct_recovery_template())
    trials = record["trials"]
    index = int(np.flatnonzero((trials["role"] == 1) & trials["success"])[0])
    assert record["fit_diagnostics"][index]["null"]["success"] is True
    assert record["fit_diagnostics"][index]["alternative"]["success"] is True
    trials["success"][index] = False
    for name in (
        "null_parameters",
        "alternative_parameters",
        "null_log_likelihood",
        "alternative_log_likelihood",
        "lrt",
        "fitted_centroid_offset_hz",
    ):
        trials[name][index] = 0
    if stage == "psd":
        assert np.all(trials["segment_totals"][index] > 0)
        assert "psd_unavailable" not in record["generation_diagnostics"][index]
        trials["psd_success"][index] = False
        trials["psd_power"][index] = 0
        trials["m"][index] = 0
        record["fit_diagnostics"][index] = {
            "index": index,
            "null": None,
            "alternative": None,
        }
    record["failures"].append(
        {"index": index, "stage": stage, "message": "Forged stage failure"}
    )
    record["failures"].sort(key=lambda item: item["index"])
    _refresh_recovery_decisions(record)
    assert record["metrics"]["heldout_null"]["estimate"] is None
    with pytest.raises((ValueError, TypeError)):
        validate_qpo_recovery(record)


@pytest.mark.parametrize(
    "change",
    ["negative_counts", "negative_psd", "wrong_fourier_grid", "erased_limitations"],
)
def test_historical_observation_view_still_requires_physical_and_semantic_consistency(
    change,
):
    from services.simulator_products import (
        simulated_observation_projection,
        validate_simulated_observation_view,
    )

    view = simulated_observation_projection(_direct_observation_template())
    if change == "negative_counts":
        original = view["counts"][1]
        view["counts"][1] = -1
        view["diagnostics"]["realized_full_counts"] += -1 - original
        view["diagnostics"]["realized_observed_counts"] += -1 - original
    elif change == "negative_psd":
        view["psd"]["data"]["power"][1] = -1.0
    elif change == "wrong_fourier_grid":
        view["psd"]["data"]["freq"] = [
            value + 999.0 for value in view["psd"]["data"]["freq"]
        ]
    else:
        view["limitations"] = ["No scientific qualifications"]
    with pytest.raises((ValueError, TypeError)):
        validate_simulated_observation_view(view)


@pytest.mark.parametrize(
    "change",
    [
        "false_detection",
        "calibration_localized",
        "nonmonotonic_stages",
        "failed_count",
        "completion_label",
    ],
)
def test_historical_recovery_view_rejects_impossible_sampled_decisions_and_qualification(
    change,
):
    from services.simulator_products import (
        qpo_recovery_projection,
        validate_qpo_recovery_view,
    )

    record = _direct_recovery_template(iteration_limited=change == "completion_label")
    if change == "completion_label":
        _assert_iteration_limited_recovery(record)
    view = qpo_recovery_projection(record)
    trials = view["trials"]
    if change == "false_detection":
        index = next(
            i
            for i, valid in enumerate(trials["decision_valid"])
            if valid and trials["lrt"][i] <= view["threshold"]["value"]
        )
        trials["detected"][index] = True
    elif change == "calibration_localized":
        assert trials["role"][0] == 0
        trials["localized"][0] = True
    elif change == "nonmonotonic_stages":
        index = next(i for i, valid in enumerate(trials["success"]) if valid)
        trials["generation_success"][index] = False
    elif change == "failed_count":
        assert len(trials["index"]) == view["display"]["original_trials"]
        view["display"]["original_failed_trials"] += 1
    else:
        assert view["display"]["original_failed_trials"] > 0
        view["status"] = "complete"
    with pytest.raises((ValueError, TypeError)):
        validate_qpo_recovery_view(view)


@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_save_fresh_reopen_and_export_preserve_full_products_without_stochastic_work(
    grant_session, product_kind, tmp_path, format_name
):
    grant_session.submit(
        _save_fresh_reopen_and_export_preserve_full_products_without_stochastic_work,
        product_kind,
        tmp_path,
        format_name,
    ).result()


def _save_fresh_reopen_and_export_preserve_full_products_without_stochastic_work(
    product_kind, tmp_path, format_name
):
    product_state = _product_state(product_kind)
    from services import (
        psd_assessment_math,
        psd_fit_math,
        recovery_math,
        simulator_math,
    )

    state, name = product_state
    originals = {key: deepcopy(value) for key, value in state.get_analysis_result()}
    renderer = _renderer(state, originals)
    workspace = {
        "version": 1,
        "fields": {"simulator:recipe": "unfinished.", "simulator:trials": "96."},
        "path": "/simulator",
    }
    path = tmp_path / "simulator.srproj"
    saved = ProjectService(state).save(
        str(path), grant(path, "write"), renderer, workspace
    )
    assert saved["success"], saved

    restored = StateManager()
    with _observe_calls(
        simulator_math.simulate_observation,
        recovery_math.recover_qpo,
        psd_fit_math.fit_psd,
        psd_assessment_math.fit_psd,
    ) as calls:
        opened = ProjectService(restored).reopen(str(path), grant(path, "read"))
    assert calls == []
    assert opened["success"], opened
    assert opened["data"]["renderer"] == renderer
    assert opened["data"]["workspace"] == workspace
    for key, original in originals.items():
        _assert_exact_tree(restored.get_analysis_result(key), original)
        assert kind_of("analysis_results", restored.get_analysis_result(key)).key == (
            "simulated_observation" if key == "observation" else "qpo_recovery"
        )
    _assert_native_observation(restored, originals["observation"])
    destination = tmp_path / f"reopened.{format_name}"
    with _observe_calls(
        simulator_math.simulate_observation,
        recovery_math.recover_qpo,
        psd_fit_math.fit_psd,
        psd_assessment_math.fit_psd,
    ) as calls:
        exported = _export(restored, name, destination, format_name)
    assert calls == []
    assert exported["success"], exported
    table, metadata = _read_independently(destination, format_name)
    assert len(table) == (64 if name == "observation" else 128)
    assert metadata["result_identity"]["result_id"] == originals[name]["result_id"]
    if name == "observation":
        np.testing.assert_array_equal(table["counts"], originals[name]["counts"])
        assert metadata["simulated_observation"]["events"] == _plain(
            originals[name]["events"]
        )
    else:
        for key in originals[name]["trials"]:
            np.testing.assert_array_equal(table[key], originals[name]["trials"][key])
        assert metadata["qpo_recovery"]["rng"] == _plain(originals[name]["rng"])


def test_full_product_copy_is_detached_and_requires_immutable_identity(product_state):
    state, name = product_state
    original = state.get_analysis_result(name)
    copy_method = (
        state.copy_simulated_observation
        if name == "observation"
        else state.copy_qpo_recovery
    )
    copied = copy_method(name, original["result_id"])
    copied["warnings"].append("Detached mutation")
    if name == "observation":
        copied["counts"][0] += 1
        assert copied["counts"][0] != original["counts"][0]
    else:
        copied["trials"]["counts"][0, 0] += 1
        assert copied["trials"]["counts"][0, 0] != original["trials"]["counts"][0, 0]
    assert "Detached mutation" not in original["warnings"]
    with pytest.raises(ValueError):
        copy_method(name, "stale-id")


@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_simulator_export_never_overwrites_existing_scientific_file(
    grant_session, product_kind, tmp_path, format_name
):
    grant_session.submit(
        _simulator_export_never_overwrites_existing_scientific_file,
        product_kind,
        tmp_path,
        format_name,
    ).result()


def _simulator_export_never_overwrites_existing_scientific_file(
    product_kind, tmp_path, format_name
):
    product_state = _product_state(product_kind)
    state, name = product_state
    destination = tmp_path / f"existing.{format_name}"
    from tests.mission_rxte import OBSERVATION, checked_observation

    checked_observation()
    protected = OBSERVATION.read_bytes()
    destination.write_bytes(protected)
    result = _export(state, name, destination, format_name)
    assert not result["success"], result
    assert destination.read_bytes() == protected
    assert not list(tmp_path.glob(".stingray-export-*"))


def test_missing_or_stale_export_identity_cannot_publish(
    grant_session, product_kind, tmp_path
):
    grant_session.submit(
        _missing_or_stale_export_identity_cannot_publish, product_kind, tmp_path
    ).result()


def _missing_or_stale_export_identity_cannot_publish(product_kind, tmp_path):
    product_state = _product_state(product_kind)
    state, name = product_state
    path = tmp_path / "wrong-id.json"
    before = state.workspace_status()
    other_identity = state.get_analysis_result("observation")["native_outputs"][
        "lightcurve"
    ]["result_id"]
    stale = _export(state, name, path, "json", expected_id=other_identity)
    assert not stale["success"], stale
    missing = IOUtilityService(state).export_object(
        "analysis_result", name, "json", str(path), grant(path, "write")
    )
    assert not missing["success"], missing
    assert not path.exists()
    assert state.workspace_status() == before


def test_generic_registration_cannot_overwrite_simulator_product(product_state):
    state, name = product_state
    original = deepcopy(state.get_analysis_result(name))
    before = state.workspace_status()
    with pytest.raises(ValueError):
        state.add_analysis_result(name, measured_short_counts())
    assert state.workspace_status() == before
    _assert_exact_tree(state.get_analysis_result(name), original)


def test_old_product_identity_cannot_export_a_generic_name_replacement(
    grant_session, product_kind, tmp_path
):
    grant_session.submit(
        _old_product_identity_cannot_export_a_generic_name_replacement,
        product_kind,
        tmp_path,
    ).result()


def _old_product_identity_cannot_export_a_generic_name_replacement(
    product_kind, tmp_path
):
    product_state = _product_state(product_kind)
    state, name = product_state
    identity = state.get_analysis_result(name)["result_id"]
    assert state.remove_analysis_result(name)
    state.add_analysis_result(name, measured_short_counts())
    before = state.workspace_status()
    path = tmp_path / "replacement.json"
    result = _export(state, name, path, "json", expected_id=identity)
    assert not result["success"], result
    assert not path.exists()
    assert state.workspace_status() == before


def test_metadata_budget_precedes_export_table_allocation(product_state):
    from services import simulator_products

    state, name = product_state
    record = deepcopy(state.get_analysis_result(name))
    # Corrupt only metadata of the genuine product. The real conservative
    # JSON budget accounts for up to six encoded bytes per input character.
    record["warnings"].append(
        "\u2605" * (simulator_products.MAX_METADATA_BYTES // 6 + 1)
    )
    with _observe_calls(simulator_products.Table.__init__) as calls:
        with pytest.raises(ValueError, match="32 MiB metadata budget"):
            simulator_products.simulator_table(record)
    assert calls == []


def _changed_hypothetical_count(parent):
    altered = deepcopy(parent)
    gap_index = int(np.flatnonzero(~np.asarray(altered["observed_mask"]))[0])
    altered["counts"][gap_index] += 1
    altered["diagnostics"]["realized_full_counts"] += 1
    return altered


def test_recovery_source_digest_covers_unobserved_hypothetical_count_values():
    from services.simulator_products import (
        validate_recovery_parent_input,
        validate_simulated_observation,
    )

    parent = deepcopy(_direct_observation_template(colored=False, events=False))
    recovery = deepcopy(_direct_recovery_template())
    altered = _changed_hypothetical_count(parent)
    assert altered["result_id"] == parent["result_id"]
    assert altered["recipe"] == parent["recipe"]
    np.testing.assert_array_equal(
        altered["counts"][altered["observed_mask"]],
        parent["counts"][parent["observed_mask"]],
    )
    np.testing.assert_array_equal(
        altered["psd"]["data"]["power"], parent["psd"]["data"]["power"]
    )
    assert validate_simulated_observation(altered) is altered
    with pytest.raises(ValueError, match="source|snapshot"):
        validate_recovery_parent_input(recovery, altered)


@pytest.mark.parametrize("kind", ["observation", "recovery"])
@pytest.mark.parametrize(
    "change",
    [
        "future_schema",
        "missing_id",
        "naive_time",
        "nonfinite_metadata",
        "executable_metadata",
        "wrong_operation",
    ],
)
def test_malformed_full_simulator_claims_never_become_generic_tables(kind, change):
    from services.simulator_products import (
        validate_qpo_recovery,
        validate_simulated_observation,
    )

    record = deepcopy(
        _direct_observation_template()
        if kind == "observation"
        else _direct_recovery_template()
    )
    if change == "future_schema":
        record["schema"] = record["schema"].replace(".v1", ".v999")
    elif change == "missing_id":
        record["result_id"] = None
    elif change == "naive_time":
        record["created_at"] = "2026-11-16T12:00:00"
    elif change == "nonfinite_metadata":
        record["extra"] = {"hidden": float("nan")}
    elif change == "executable_metadata":
        record["extra"] = {"hidden": lambda: 42}
    else:
        record["provenance"]["operation"] = "unrelated_analysis"
    validator = (
        validate_simulated_observation
        if kind == "observation"
        else validate_qpo_recovery
    )
    with pytest.raises((ValueError, TypeError)):
        validator(record)
    state = StateManager()
    before = state.workspace_status()
    with pytest.raises((ValueError, TypeError)):
        state.add_analysis_result("invalid", record)
    assert state.workspace_status() == before
    assert not state.has_analysis_result("invalid")


@pytest.mark.parametrize("empty_counts", [False, True])
@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_native_event_export_preserves_full_scientific_lineage_and_explicit_empty_events(
    grant_session, tmp_path, empty_counts, format_name
):
    grant_session.submit(
        _native_event_export_preserves_full_scientific_lineage_and_explicit_empty_events,
        tmp_path,
        empty_counts,
        format_name,
    ).result()


def _native_event_export_preserves_full_scientific_lineage_and_explicit_empty_events(
    tmp_path, empty_counts, format_name
):
    state = _make_generated_state(colored=False, events=True, empty_counts=empty_counts)
    record = state.get_analysis_result("observation")
    descriptor = record["native_outputs"]["events"]
    native = state.get_event_data(descriptor["name"])
    assert state.get_event_identity(descriptor["name"]) == descriptor["result_id"]
    path = tmp_path / f"native-events.{format_name}"
    result = IOUtilityService(state).export_object(
        "event_list",
        descriptor["name"],
        format_name,
        str(path),
        grant(path, "write"),
    )
    assert result["success"], result
    table, metadata = _read_independently(path, format_name)
    assert "time" in table.colnames
    np.testing.assert_array_equal(table["time"], record["events"])
    assert table["time"].unit == u.s
    np.testing.assert_array_equal(metadata["gti"], record["gti"])
    assert metadata["event_lineage"] == _plain(native.event_lineage)
    assert metadata["event_lineage"]["dataset_identity"] == descriptor
    assert (
        metadata["event_lineage"]["source_observation"]["result_id"]
        == record["result_id"]
    )
    assert (
        metadata["event_lineage"]["intensity_bin_dt"]
        == record["recipe"]["effective"]["dt"]
    )
    if empty_counts:
        assert len(table) == len(record["events"]) == 0
        assert record["events"] is not None
        assert record["psd"]["status"] == "unavailable"


def _groups(state):
    return {
        "analysis_results": dict(state.get_analysis_result()),
        "lightcurve_data": dict(state.get_lightcurve_data()),
        "event_data": dict(state.get_event_data()),
        "spectrum_data": dict(state.get_spectrum_data()),
    }


def _mutate_gap_count_in_groups(groups, renderer=None):
    from services.simulator_products import (
        attach_native_observation_identities,
        simulated_observation_projection,
        validate_simulated_observation,
    )

    record = groups["analysis_results"]["observation"]
    changed = _changed_hypothetical_count(record)
    record.clear()
    record.update(changed)
    outputs = record["native_outputs"]
    lightcurve = groups["lightcurve_data"][outputs["lightcurve"]["name"]]
    events = (
        None
        if outputs["events"] is None
        else groups["event_data"][outputs["events"]["name"]]
    )
    spectrum = (
        None
        if outputs["spectrum"] is None
        else groups["spectrum_data"][outputs["spectrum"]["name"]]
    )
    assert validate_simulated_observation(record) is record
    attach_native_observation_identities(record, lightcurve, events, spectrum)
    if renderer is not None:
        renderer["observation"]["result"] = simulated_observation_projection(record)


def _rewrite_project_state_with_positive_control(original, directory, mutate):
    """Keep original array checksums; change only declarative state/renderer JSON."""
    from services.project_archive import ArrayReader

    control_path = directory / "unchanged-inline.srproj"
    corrupt_path = directory / "changed-inline.srproj"
    with zipfile.ZipFile(original) as source:
        payload = verify(source)
        reader = ArrayReader(source, payload)
        original_state = decode(payload["state"], arrays=reader)
        original_renderer = decode(payload["renderer"], arrays=reader)
        for destination, changed in ((control_path, False), (corrupt_path, True)):
            state = deepcopy(original_state)
            renderer = deepcopy(original_renderer)
            if changed:
                mutate(state, renderer)
            manifest = deepcopy(payload)
            manifest["state"] = encode(state)
            manifest["renderer"] = encode(renderer)
            with zipfile.ZipFile(destination, "w") as output:
                for name in source.namelist():
                    data = (
                        json.dumps(manifest, allow_nan=False).encode()
                        if name == "manifest.json"
                        else source.read(name)
                    )
                    output.writestr(name, data)
    for destination in (control_path, corrupt_path):
        with zipfile.ZipFile(destination) as archive:
            verify(archive)
    control = ProjectService(StateManager()).reopen(
        str(control_path), grant(control_path, "read")
    )
    assert control["success"], control
    return corrupt_path


def _assert_atomic_reopen_failure(path):
    target = StateManager()
    existing = measured_short_counts()
    target.add_analysis_result("existing", existing)
    before = target.workspace_status()
    response = ProjectService(target).reopen(str(path), grant(path, "read"))
    assert not response["success"], response
    assert target.workspace_status() == before
    assert target.list_analysis_result_names() == ["existing"]
    assert target.get_analysis_result("existing") == existing
    assert not target.list_lightcurve_names()
    assert not target.list_event_names()
    assert not target.list_spectrum_names()
    return response


def test_coherent_same_id_gap_count_change_rejects_captured_recovery_publication():
    state = _make_generated_state(colored=False, events=False)
    captured = _make_recovery_record(state, name="late")
    _mutate_gap_count_in_groups(_groups(state))
    before = state.workspace_status()
    with pytest.raises(ValueError, match="source|snapshot"):
        _publish_recovery(state, captured)
    assert state.workspace_status() == before
    assert not state.has_analysis_result("late")


def test_coherent_same_id_gap_count_change_rejects_project_save(
    grant_session, tmp_path
):
    grant_session.submit(
        _coherent_same_id_gap_count_change_rejects_project_save, tmp_path
    ).result()


def _coherent_same_id_gap_count_change_rejects_project_save(tmp_path):
    recovery_state = _make_recovery_state()
    _mutate_gap_count_in_groups(_groups(recovery_state))
    path = tmp_path / "changed-source.srproj"
    response = ProjectService(recovery_state).save(
        str(path),
        grant(path, "write"),
        _renderer(recovery_state, ["observation", "recovery"]),
    )
    assert not response["success"], response
    assert "source" in (response.get("message", "") + response.get("error", "")).lower()
    assert not path.exists()


def test_checksum_valid_coherent_gap_count_change_rejects_reopen(
    grant_session, tmp_path
):
    grant_session.submit(
        _checksum_valid_coherent_gap_count_change_rejects_reopen, tmp_path
    ).result()


def _checksum_valid_coherent_gap_count_change_rejects_reopen(tmp_path):
    recovery_state = _make_recovery_state()
    path = tmp_path / "original.srproj"
    saved = ProjectService(recovery_state).save(
        str(path),
        grant(path, "write"),
        _renderer(recovery_state, ["observation", "recovery"]),
    )
    assert saved["success"], saved
    corrupt = _rewrite_project_state_with_positive_control(
        path, tmp_path, _mutate_gap_count_in_groups
    )
    response = _assert_atomic_reopen_failure(corrupt)
    assert "source" in (response.get("message", "") + response.get("error", "")).lower()


def _mutate_native(groups, role):
    record = groups["analysis_results"]["observation"]
    descriptor = record["native_outputs"][role]
    if role == "lightcurve":
        native = groups["lightcurve_data"][descriptor["name"]]
        native.counts[1] += 1
    elif role == "events":
        native = groups["event_data"][descriptor["name"]]
        times = np.asarray(native.time)
        dt = record["recipe"]["effective"]["dt"]
        margin = (np.floor(times / dt) + 1) * dt - times
        shift = min(float(np.min(margin)) / 4, dt / 10000)
        native.time = times + shift
        assert np.all(np.diff(native.time) >= 0)
        edges = np.arange(len(record["time"]) + 1) * dt
        np.testing.assert_array_equal(
            np.histogram(native.time, edges)[0],
            np.where(record["observed_mask"], record["counts"], 0),
        )
    else:
        native = groups["spectrum_data"][descriptor["name"]]
        native.power[0] *= 1.001
        native.unnorm_power[0] *= 1.001
        if native.power_err is not None:
            native.power_err[0] *= 1.001


@pytest.mark.parametrize("role", ["lightcurve", "events", "spectrum"])
@pytest.mark.parametrize("mode", ["save", "reopen"])
def test_same_id_native_output_changes_cannot_disagree_with_full_observation(
    grant_session, tmp_path, role, mode
):
    grant_session.submit(
        _same_id_native_output_changes_cannot_disagree_with_full_observation,
        tmp_path,
        role,
        mode,
    ).result()


def _same_id_native_output_changes_cannot_disagree_with_full_observation(
    tmp_path, role, mode
):
    observation_state = _make_generated_state()
    original = tmp_path / "original.srproj"
    renderer = _renderer(observation_state, ["observation"])
    if mode == "save":
        _mutate_native(_groups(observation_state), role)
        response = ProjectService(observation_state).save(
            str(original), grant(original, "write"), renderer
        )
        assert not response["success"], response
        assert not original.exists()
    else:
        saved = ProjectService(observation_state).save(
            str(original), grant(original, "write"), renderer
        )
        assert saved["success"], saved

        def mutation(groups, rendered):
            _mutate_native(groups, role)

        corrupt = _rewrite_project_state_with_positive_control(
            original, tmp_path, mutation
        )
        _assert_atomic_reopen_failure(corrupt)


@pytest.mark.parametrize("kind", ["observation", "recovery"])
def test_bounded_previews_preserve_full_export_authority_and_original_rows(
    grant_session, kind, tmp_path
):
    grant_session.submit(
        _bounded_previews_preserve_full_export_authority_and_original_rows,
        kind,
        tmp_path,
    ).result()


def _bounded_previews_preserve_full_export_authority_and_original_rows(kind, tmp_path):
    from services.simulator_service import SimulatorService

    state = StateManager()
    service = SimulatorService(state)
    request = projection_generation_request()
    if kind == "observation":
        # A measured bright conditional rate gives the large actual PSD and
        # optional event product; the sparse model supplies recovery below.
        request["recipe"].update(
            mean_rate=conditional_measured_rate(4.125, 4.1875),
            red_rms=0.1,
            qpo_rms=0.2,
            generate_events=True,
        )
    generated = service.generate(dict(request, background=False))
    assert generated["success"], generated
    name = request["output_name"]
    if kind == "recovery":
        request = projection_recovery_request(state)
        recovered = service.recover(dict(request, background=False))
        assert recovered["success"], recovered
        name = request["output_name"]
    record = state.get_analysis_result(name)
    view = _renderer(state, [name])[name]["result"]
    display = view["display"]
    assert display["export_full_product_available"] is True
    assert display["full_record_verified"] is True
    assert display["original_bins"] == 2304
    assert len(display["time_indices"]) == 1024
    path = tmp_path / "complete.json"
    response = _export(state, name, path, "json")
    assert response["success"], response
    table, metadata = _read_independently(path, "json")
    if kind == "observation":
        np.testing.assert_array_equal(
            view["time"], record["time"][display["time_indices"]]
        )
        assert "events" not in view
        assert set(view["rng"]) == {"algorithm", "seed", "stream_key", "stream_order"}
        assert len(view["psd"]["data"]["freq"]) == 512
        np.testing.assert_array_equal(
            view["psd"]["data"]["power"],
            record["psd"]["data"]["power"][display["psd_frequency_indices"]],
        )
        assert len(table) == len(record["counts"]) == 2304
        np.testing.assert_array_equal(table["counts"], record["counts"])
        assert metadata["simulated_observation"]["events"] == _plain(record["events"])
        assert len(metadata["simulated_observation"]["psd"]["data"]["freq"]) == 575
    else:
        assert len(view["axes"]["time"]) == 1024
        assert len(view["axes"]["freq"]) == 512
        assert len(view["trials"]["index"]) == 512
        assert display["original_trials"] == 528
        assert display["trajectory_matrices_included"] is False
        assert (
            not {
                "counts",
                "latent_rate",
                "psd_power",
                "segment_totals",
                "null_parameters",
                "alternative_parameters",
            }
            & view["trials"].keys()
        )
        for column, values in view["trials"].items():
            np.testing.assert_array_equal(
                values, record["trials"][column][display["trial_indices"]]
            )
        assert view["metrics"] == _plain(record["metrics"])
        assert view["threshold"] == _plain(record["threshold"])
        assert len(table) == 528
        for column, values in record["trials"].items():
            np.testing.assert_array_equal(table[column], values)
        assert np.asarray(table["counts"]).shape == (528, 2304)
        assert metadata["qpo_recovery"]["axes"] == _plain(record["axes"])


def test_historical_preview_without_full_product_cannot_authorize_export(
    grant_session, product_kind, tmp_path
):
    grant_session.submit(
        _historical_preview_without_full_product_cannot_authorize_export,
        product_kind,
        tmp_path,
    ).result()


def _historical_preview_without_full_product_cannot_authorize_export(
    product_kind, tmp_path
):
    product_state = _product_state(product_kind)
    state, name = product_state
    record = deepcopy(state.get_analysis_result(name))
    renderer = _renderer(state, [name])
    assert state.remove_analysis_result(name)
    project = tmp_path / "history.srproj"
    response = ProjectService(state).save(
        str(project), grant(project, "write"), renderer
    )
    assert response["success"], response
    restored = StateManager()
    opened = ProjectService(restored).reopen(str(project), grant(project, "read"))
    assert opened["success"], opened
    assert not restored.has_analysis_result(name)
    historical = opened["data"]["renderer"][name]["result"]
    assert historical["result_id"] == record["result_id"]
    assert historical["display"]["export_full_product_available"] is False
    assert historical["display"]["full_record_verified"] is False
    destination = tmp_path / "unavailable.json"
    exported = IOUtilityService(restored).export_object(
        "analysis_result",
        name,
        "json",
        str(destination),
        grant(destination, "write"),
        expected_result_id=record["result_id"],
    )
    assert not exported["success"], exported
    assert not destination.exists()


@pytest.mark.parametrize(
    "change",
    [
        "localized_exceeds_any",
        "localization_validity_denominator",
        "sampled_heldout_contradiction",
    ],
)
def test_partial_historical_recovery_summaries_respect_sampled_outcomes_and_subsets(
    change,
):
    from services import simulator_products
    from services.recovery_math import summarize_recovery

    # This helper only constructs internally coherent counterfeit CP summaries;
    # the independent assertions concern observed rows and set relationships.
    def summary(detections, valid, total):
        detected = np.arange(total) < detections
        known = np.arange(total) < valid
        return summarize_recovery(detected, known)

    # Actual larger recovery runs trigger the production preview limit; no
    # global display cap or scientific routine is patched for the test.
    view = simulator_products.qpo_recovery_projection(
        _direct_recovery_template(bounded=True)
    )
    assert len(view["trials"]["index"]) < view["display"]["original_trials"]
    if change == "sampled_heldout_contradiction":
        trials = view["trials"]
        sampled_detections = sum(
            role == 1 and valid and detected
            for role, valid, detected in zip(
                trials["role"], trials["decision_valid"], trials["detected"]
            )
        )
        assert sampled_detections > 0
        original = view["metrics"]["heldout_null"]
        view["metrics"]["heldout_null"] = summary(
            0, original["valid_trials"], original["total_trials"]
        )
    else:
        original = view["metrics"]["injected"][0]
        if change == "localized_exceeds_any":
            assert original["detections"] < original["valid_trials"]
            replacement = summary(
                original["detections"] + 1,
                original["valid_trials"],
                original["total_trials"],
            )
        else:
            replacement = summary(
                min(original["detections"], original["valid_trials"] - 1),
                original["valid_trials"] - 1,
                original["total_trials"],
            )
        original["localized_recovery"] = replacement
    # No canonical numerical product is supplied: historical previews must still
    # reject contradictions proven by their own rows or population definitions.
    with pytest.raises((ValueError, TypeError)):
        simulator_products.validate_qpo_recovery_view(view)
