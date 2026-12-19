"""Independent authenticated conditional observation and recovery acceptance.

The generator, native scientific objects, PSD/fit services, recovery experiment,
project codec and verified exports remain real. Expected random trajectories,
Poisson counts, Fourier powers and finite-sample decisions are independently
derived from NumPy/SciPy and the declared numerical protocol.
"""

from copy import deepcopy
from fractions import Fraction
import hashlib
import json
import zipfile

from astropy import units as u
import httpx
import numpy as np
import pytest
from scipy.stats import beta, gamma

from services.project_archive import verify
from tests.rxte_simulator_cases import (
    conditional_measured_rate,
    measured_short_counts,
    sparse_measured_rate,
)
from tests.mission_session import grant, grant_session as grant_session, run_async
from tests.test_modeling_workflow import (
    _assert_exact,
    _new_app,
    _read_export,
    _refused,
    _success,
)
from tests.test_posterior_workflow import _json_plain
from tests.test_spectrum_identity_routes import client_for


def _recipe(**changes):
    # Eight measured RXTE M82 photons in one 1/16 s bin supply the
    # conditional model intensity, while preserving the original stress case.
    rate = conditional_measured_rate(3.9375, 4.0)
    assert rate == 128.0
    return {
        "duration": 128.0,
        "dt": 0.0625,
        "mean_rate": rate,
        "red_rms": 0.0,
        "red_timescale": 2.0,
        "qpo_rms": 0.15,
        "qpo_frequency": 2.0,
        "qpo_fwhm": 0.5,
        "segment_size": 8.0,
        "gti": None,
        "generate_events": True,
        **changes,
    }


def _generate_request(output_name="m82_conditioned_observation", **changes):
    return {
        "output_name": output_name,
        "recipe": _recipe(),
        "seed": 2026111607,
        "background": False,
        **changes,
    }


def _fit_parameters(frequency):
    selected = np.asarray(frequency)
    selected = selected[(selected >= 0.5) & (selected <= 7.0)]
    assert selected.size > 6
    return {
        "noise": {"value": 2.0, "lower": 0.1, "upper": 100.0, "fixed": False},
        "continuum_amplitude": {
            "value": 0.0,
            "lower": 0.0,
            "upper": 0.0,
            "fixed": True,
        },
        "continuum_index": {
            "value": 0.0,
            "lower": 0.0,
            "upper": 0.0,
            "fixed": True,
        },
        "lorentzian_amplitude": {
            "value": 0.5,
            "lower": 0.0,
            "upper": 100.0,
            "fixed": False,
        },
        "lorentzian_frequency": {
            "value": 2.0,
            "lower": float(selected[0]),
            "upper": float(selected[-1]),
            "fixed": False,
        },
        "lorentzian_fwhm": {
            "value": 0.5,
            "lower": float(np.median(np.diff(selected))),
            "upper": 2.0,
            "fixed": False,
        },
    }


def _recovery_request(observation, frequency, **changes):
    return {
        "observation_name": observation["name"],
        "expected_observation_id": observation["result_id"],
        "output_name": "m82_conditioned_recovery",
        "calibration_trials": 32,
        "null_trials": 32,
        "injection_trials": 32,
        "injection_rms": [0.1, 0.25],
        "alpha": 0.05,
        "localization_tolerance_hz": 0.5,
        "min_freq": 0.5,
        "max_freq": 7.0,
        "parameters": _fit_parameters(frequency),
        # Deliberately reuse the source's integer seed: distinct namespace
        # keys, rather than merely different seed numbers, must separate it
        # from every calibration and evaluation observation.
        "seed": 2026111607,
        "max_iterations": 500,
        "starts": 3,
        "background": False,
        **changes,
    }


def _independent_observation_replay(record):
    """Check the declared Markov intensity and every Poisson/event draw."""
    recipe = record["recipe"]["requested"]
    duration, dt = recipe["duration"], recipe["dt"]
    bins = int(round(duration / dt))
    assert duration / dt == bins
    expected_time = (np.arange(bins) + 0.5) * dt
    np.testing.assert_array_equal(record["time"], expected_time)
    intervals = np.asarray(recipe["gti"] or [[0.0, duration]], dtype=float)
    np.testing.assert_array_equal(record["gti"], intervals)
    edges = np.arange(bins + 1) * dt
    mask = np.zeros(bins, dtype=bool)
    for lower, upper in intervals:
        mask |= (edges[:-1] >= lower) & (edges[1:] <= upper)
    np.testing.assert_array_equal(record["observed_mask"], mask)

    state = record["rng"]
    roles = ["red", "qpo", "poisson", "events"]
    assert state["stream_order"] == roles
    children = np.random.SeedSequence(
        state["seed"], spawn_key=tuple(state["stream_key"])
    ).spawn(4)
    random = {
        role: np.random.Generator(np.random.PCG64(child))
        for role, child in zip(roles, children)
    }
    for role in roles:
        assert random[role].bit_generator.state == state["initial_states"][role]

    red_variance = np.log1p(recipe["red_rms"] ** 2)
    qpo_variance = np.log1p(recipe["qpo_rms"] ** 2)
    phi = np.exp(-dt / recipe["red_timescale"])
    rho = np.exp(-np.pi * recipe["qpo_fwhm"] * dt)
    angle = 2 * np.pi * recipe["qpo_frequency"] * dt
    cosine, sine = np.cos(angle), np.sin(angle)
    red = np.empty(bins)
    qpo = np.empty((bins, 2))
    red[0] = np.sqrt(red_variance) * random["red"].standard_normal()
    qpo[0] = np.sqrt(qpo_variance) * random["qpo"].standard_normal(2)
    red_draws = random["red"].standard_normal(bins - 1)
    qpo_draws = random["qpo"].standard_normal((bins - 1, 2))
    red_scale = np.sqrt(red_variance * (1 - phi**2))
    qpo_scale = np.sqrt(qpo_variance * (1 - rho**2))
    for index in range(1, bins):
        red[index] = phi * red[index - 1] + red_scale * red_draws[index - 1]
        old_x, old_y = qpo[index - 1]
        qpo[index, 0] = (
            rho * (cosine * old_x - sine * old_y) + qpo_scale * qpo_draws[index - 1, 0]
        )
        qpo[index, 1] = (
            rho * (sine * old_x + cosine * old_y) + qpo_scale * qpo_draws[index - 1, 1]
        )
    expected_rate = recipe["mean_rate"] * np.exp(
        red + qpo[:, 0] - (red_variance + qpo_variance) / 2
    )
    np.testing.assert_allclose(record["latent_rate"], expected_rate, rtol=2e-12, atol=0)
    for key, expected in (
        ("red", red),
        ("qpo_x", qpo[:, 0]),
        ("qpo_y", qpo[:, 1]),
    ):
        assert record["latent_initial_state"][key] == pytest.approx(
            expected[0], rel=1e-12, abs=1e-14
        )
        assert record["latent_final_state"][key] == pytest.approx(
            expected[-1], rel=1e-12, abs=1e-14
        )
    # Use the saved physical rate after independently checking its equation.
    # This keeps Poisson replay exact despite harmless last-bit differences
    # between scalar and matrix implementations of the damped rotation.
    expected_counts = random["poisson"].poisson(
        np.asarray(record["latent_rate"]) * dt, size=bins
    )
    np.testing.assert_array_equal(record["counts"], expected_counts)
    counts = np.asarray(record["counts"])
    assert counts.dtype.kind == "i" and counts.dtype.itemsize == 8
    assert counts.shape == (bins,) and np.all(counts >= 0)
    if recipe["generate_events"]:
        event_parts = []
        for index in np.flatnonzero(mask):
            draws = random["events"].random(int(counts[index]))
            event_parts.append(np.sort(index * dt + draws * dt))
        expected_events = np.concatenate(event_parts)
        np.testing.assert_array_equal(record["events"], expected_events)
        histogram = np.histogram(np.asarray(record["events"]), bins=edges)[0]
        np.testing.assert_array_equal(histogram, np.where(mask, counts, 0))
        assert len(expected_events) == int(counts[mask].sum())
    else:
        assert record["events"] is None
    for role in roles:
        assert random[role].bit_generator.state == state["final_states"][role]
    return {
        "time": expected_time,
        "rate": expected_rate,
        "counts": expected_counts,
        "mask": mask,
        "events": record["events"],
    }


def _independent_averaged_psd(counts, recipe):
    """Common-mean Leahy normalization from explicit complete-bin FFTs."""
    dt = recipe["dt"]
    segment_bins = int(round(recipe["segment_size"] / dt))
    assert segment_bins * dt == recipe["segment_size"]
    assert segment_bins % 2 == 0
    intervals = recipe["gti"] or [[0.0, recipe["duration"]]]
    segments = []
    for lower, upper in intervals:
        first, last = int(round(lower / dt)), int(round(upper / dt))
        for start in range(first, last - segment_bins + 1, segment_bins):
            segments.append(np.asarray(counts[start : start + segment_bins]))
    assert segments
    photons = np.asarray([segment.sum() for segment in segments])
    assert np.all(photons > 0), "The bright acceptance fixture has no empty segment"
    fourier = np.fft.rfft(np.asarray(segments, dtype=float), axis=1)
    raw_power = np.abs(fourier[:, 1:-1]) ** 2
    powers = 2 * np.mean(raw_power, axis=0) / np.mean(photons)
    frequency = np.fft.rfftfreq(segment_bins, d=dt)[1:-1]
    return frequency, powers, len(segments)


def _physical_mean(frequency, parameters):
    parameters = np.asarray(parameters)
    mean = np.full(np.shape(frequency), parameters[0], dtype=float)
    if parameters[1] != 0:
        mean += parameters[1] * np.asarray(frequency) ** (-parameters[2])
    if len(parameters) == 6:
        mean += parameters[3] / (
            1 + 4 * ((np.asarray(frequency) - parameters[4]) / parameters[5]) ** 2
        )
    return mean


def _assert_metric(metric, detected, valid):
    detected, valid = np.asarray(detected), np.asarray(valid)
    count = len(valid)
    successes = int(np.count_nonzero(valid))
    unknown = count - successes
    detections = int(np.count_nonzero(detected & valid))
    assert metric["detections"] == detections
    assert metric["valid_trials"] == successes
    assert metric["unknown_trials"] == unknown
    assert metric["total_trials"] == count
    assert metric["estimate"] == (None if unknown else detections / count)
    assert metric["confidence"] == 0.95
    assert metric["method"] == "clopper_pearson_with_unknown_outcomes"
    assert metric["status"] == ("incomplete" if unknown else "complete")
    lower = (
        0.0 if detections == 0 else beta.ppf(0.025, detections, count - detections + 1)
    )
    upper_count = detections + unknown
    upper = (
        1.0
        if upper_count == count
        else beta.ppf(0.975, upper_count + 1, count - upper_count)
    )
    np.testing.assert_allclose(
        metric["interval"], [lower, upper], rtol=1e-12, atol=1e-14
    )


def _assert_recovery_science(record, request):
    """Check disjoint physical observations and calibration-only decisions."""
    trials = record["trials"]
    source_recipe = record["recipe"]["requested"]
    counts = (
        request["calibration_trials"],
        request["null_trials"],
        *[request["injection_trials"] for _ in request["injection_rms"]],
    )
    expected_roles = np.repeat([0, 1, *[2] * len(request["injection_rms"])], counts)
    expected_levels = np.repeat([-1, -1, *range(len(request["injection_rms"]))], counts)
    expected_amplitudes = np.repeat([0.0, 0.0, *request["injection_rms"]], counts)
    expected_trial_index = np.concatenate([np.arange(count) for count in counts])
    total = sum(counts)
    np.testing.assert_array_equal(trials["index"], np.arange(total))
    np.testing.assert_array_equal(trials["role"], expected_roles)
    np.testing.assert_array_equal(trials["injection_index"], expected_levels)
    np.testing.assert_array_equal(trials["qpo_rms"], expected_amplitudes)
    np.testing.assert_array_equal(trials["trial_index"], expected_trial_index)
    assert len(record["rng"]["trial_states"]) == total
    keys = [tuple(state["stream_key"]) for state in record["rng"]["trial_states"]]
    expected_keys = [
        (1, int(role), int(level) + 1, int(index))
        for role, level, index in zip(
            expected_roles, expected_levels, expected_trial_index
        )
    ]
    assert keys == expected_keys and len(set(keys)) == total
    assert (0,) not in keys
    assert record["rng"]["seed"] == request["seed"]
    success = np.asarray(trials["success"])
    generation_success = np.asarray(trials["generation_success"])
    psd_success = np.asarray(trials["psd_success"])
    for mask in (success, generation_success, psd_success):
        assert mask.dtype.kind == "b" and mask.shape == (total,)
    assert np.all(~success | psd_success)
    assert np.all(~psd_success | generation_success)
    assert (
        len(record["generation_diagnostics"]) == len(record["fit_diagnostics"]) == total
    )
    axes = record["axes"]
    frequency = np.asarray(axes["freq"])
    parameters = request["parameters"]
    null_names = ("noise", "continuum_amplitude", "continuum_index")
    alternative_names = (
        *null_names,
        "lorentzian_amplitude",
        "lorentzian_frequency",
        "lorentzian_fwhm",
    )
    for index in range(total):
        assert record["fit_diagnostics"][index]["index"] == index
        if generation_success[index]:
            diagnostic = record["generation_diagnostics"][index]
            generated = {
                "recipe": {
                    "requested": {
                        **source_recipe,
                        "qpo_rms": float(expected_amplitudes[index]),
                        "generate_events": False,
                    }
                },
                "time": axes["time"],
                "gti": axes["gti"],
                "observed_mask": axes["observed_mask"],
                "events": None,
                "counts": trials["counts"][index],
                "latent_rate": trials["latent_rate"][index],
                "rng": record["rng"]["trial_states"][index],
                "latent_initial_state": diagnostic["latent_initial_state"],
                "latent_final_state": diagnostic["latent_final_state"],
            }
            assert generated["rng"]["seed"] == request["seed"]
            _independent_observation_replay(generated)
        else:
            np.testing.assert_array_equal(trials["counts"][index], 0)
            np.testing.assert_array_equal(trials["latent_rate"][index], 0)
        if psd_success[index]:
            whole_frequency, whole_power, averages = _independent_averaged_psd(
                trials["counts"][index], source_recipe
            )
            selected = (whole_frequency >= request["min_freq"]) & (
                whole_frequency <= request["max_freq"]
            )
            np.testing.assert_array_equal(frequency, whole_frequency[selected])
            np.testing.assert_allclose(
                trials["psd_power"][index],
                whole_power[selected],
                rtol=1e-11,
                atol=1e-11,
            )
            assert trials["m"][index] == averages
            starts = np.asarray(axes["segment_start_indices"])
            segment_bins = int(
                round(source_recipe["segment_size"] / source_recipe["dt"])
            )
            expected_totals = [
                np.asarray(trials["counts"][index])[start : start + segment_bins].sum()
                for start in starts
            ]
            np.testing.assert_array_equal(
                trials["segment_totals"][index], expected_totals
            )
        else:
            np.testing.assert_array_equal(trials["psd_power"][index], 0)
            assert trials["m"][index] == 0
        if success[index]:
            powers = np.asarray(trials["psd_power"][index])
            averages = int(trials["m"][index])
            likelihoods = []
            for key, names in (
                ("null", null_names),
                ("alternative", alternative_names),
            ):
                fitted = np.asarray(trials[f"{key}_parameters"][index])
                assert record["fit_diagnostics"][index][key]["success"] is True
                for value, name in zip(fitted, names):
                    row = parameters[name]
                    assert row["lower"] <= value <= row["upper"]
                    if row["fixed"]:
                        assert value == row["value"]
                mean = _physical_mean(frequency, fitted)
                expected_likelihood = gamma.logpdf(
                    powers, a=averages, scale=mean / averages
                ).sum()
                assert trials[f"{key}_log_likelihood"][index] == pytest.approx(
                    expected_likelihood, rel=1e-11, abs=1e-8
                )
                likelihoods.append(expected_likelihood)
            expected_noise = np.clip(
                powers.mean(),
                parameters["noise"]["lower"],
                parameters["noise"]["upper"],
            )
            assert trials["null_parameters"][index][0] == pytest.approx(
                expected_noise, rel=1e-6, abs=1e-8
            )
            assert trials["lrt"][index] == pytest.approx(
                max(0.0, 2 * (likelihoods[1] - likelihoods[0])), rel=1e-9, abs=1e-8
            )
            assert trials["fitted_centroid_offset_hz"][index] == pytest.approx(
                trials["alternative_parameters"][index][4]
                - source_recipe["qpo_frequency"],
                rel=1e-12,
                abs=1e-14,
            )
        else:
            for field in (
                "null_parameters",
                "alternative_parameters",
                "null_log_likelihood",
                "alternative_log_likelihood",
                "lrt",
                "fitted_centroid_offset_hz",
            ):
                np.testing.assert_array_equal(trials[field][index], 0)

    failed = np.flatnonzero(~success).tolist()
    assert sorted(item["index"] for item in record["failures"]) == failed
    threshold = record["threshold"]
    calibration = expected_roles == 0
    alpha = Fraction.from_float(request["alpha"])
    rank_fraction = (request["calibration_trials"] + 1) * (1 - alpha)
    rank = -(-rank_fraction.numerator // rank_fraction.denominator)
    calibration_failures = int(np.count_nonzero(~success[calibration]))
    assert threshold["rank"] == rank
    assert threshold["alpha"] == request["alpha"]
    assert threshold["calibration_trials"] == request["calibration_trials"]
    assert threshold["failed_trials"] == calibration_failures
    assert threshold["comparison"] == "strict_greater_than"
    assert threshold["method"] == "finite_upper_rank_v1"
    if calibration_failures:
        assert threshold["status"] == "unavailable" and threshold["value"] is None
        assert threshold["exchangeability_bound"] is None
        expected_valid = np.zeros(total, dtype=bool)
        expected_detected = expected_valid.copy()
    else:
        assert threshold["status"] == "available"
        cutoff = np.sort(np.asarray(trials["lrt"])[calibration])[rank - 1]
        assert threshold["value"] == cutoff
        assert threshold["exchangeability_bound"] == (
            request["calibration_trials"] + 1 - rank
        ) / (request["calibration_trials"] + 1)
        expected_valid = success
        expected_detected = success & (np.asarray(trials["lrt"]) > cutoff)
    np.testing.assert_array_equal(trials["decision_valid"], expected_valid)
    np.testing.assert_array_equal(trials["detected"], expected_detected)
    expected_localized = (
        (expected_roles == 2)
        & expected_detected
        & (
            np.abs(np.asarray(trials["fitted_centroid_offset_hz"]))
            <= request["localization_tolerance_hz"]
        )
    )
    np.testing.assert_array_equal(trials["localized"], expected_localized)
    heldout = expected_roles == 1
    _assert_metric(
        record["metrics"]["heldout_null"],
        expected_detected[heldout],
        expected_valid[heldout],
    )
    assert len(record["metrics"]["injected"]) == len(request["injection_rms"])
    for index, amplitude in enumerate(request["injection_rms"]):
        group = (expected_roles == 2) & (expected_levels == index)
        metric = record["metrics"]["injected"][index]
        assert metric["injection_index"] == index and metric["qpo_rms"] == amplitude
        _assert_metric(metric, expected_detected[group], expected_valid[group])
        _assert_metric(
            metric["localized_recovery"],
            expected_localized[group],
            expected_valid[group],
        )


def _renderer_snapshot(observation, recovery, generation_request, recovery_request):
    records = {}
    for label, product, request in (
        ("Simulated Observation", observation, generation_request),
        ("Injection Recovery", recovery, recovery_request),
    ):
        records[label] = {
            "result": deepcopy(product),
            "resultInputs": {
                key: deepcopy(value)
                for key, value in request.items()
                if key != "background"
            },
            "resultIdentity": {
                "resultId": product["result_id"],
                "backendGeneration": 1,
                "backendSessionId": product["backend_session_id"],
                "completedAt": product["created_at"],
            },
            "warnings": list(product["warnings"]),
            "stale": False,
        }
    return records


def _assert_native_observation(state, record):
    outputs = record["native_outputs"]
    mask = np.asarray(record["observed_mask"])
    lightcurve = state.get_lightcurve_data(outputs["lightcurve"]["name"])
    assert (
        state.get_lightcurve_identity(outputs["lightcurve"]["name"])
        == outputs["lightcurve"]["result_id"]
    )
    np.testing.assert_array_equal(lightcurve.time, np.asarray(record["time"])[mask])
    np.testing.assert_array_equal(lightcurve.counts, np.asarray(record["counts"])[mask])
    np.testing.assert_array_equal(lightcurve.gti, record["gti"])
    assert lightcurve.dt == record["recipe"]["requested"]["dt"]
    assert lightcurve.err_dist == "poisson"
    if outputs["events"] is None:
        assert record["events"] is None
    else:
        events = state.get_event_data(outputs["events"]["name"])
        assert (
            state.get_event_identity(outputs["events"]["name"])
            == outputs["events"]["result_id"]
        )
        np.testing.assert_array_equal(events.time, record["events"])
        np.testing.assert_array_equal(events.gti, record["gti"])
    if outputs["spectrum"] is not None:
        assert record["psd"]["status"] == "available"
        spectrum = state.get_spectrum_data(outputs["spectrum"]["name"])
        assert spectrum.result_identity["result_id"] == outputs["spectrum"]["result_id"]
        expected_frequency, expected_power, averages = _independent_averaged_psd(
            record["counts"], record["recipe"]["requested"]
        )
        np.testing.assert_array_equal(spectrum.freq, expected_frequency)
        np.testing.assert_allclose(
            spectrum.power, expected_power, rtol=1e-11, atol=1e-11
        )
        np.testing.assert_array_equal(record["psd"]["data"]["freq"], expected_frequency)
        np.testing.assert_allclose(
            record["psd"]["data"]["power"], expected_power, rtol=1e-11, atol=1e-11
        )
        assert spectrum.m == record["psd"]["data"]["m"] == averages
        assert spectrum.norm == record["psd"]["data"]["norm"] == "leahy"


async def _export(client, name, result_id, destination, format_name):
    catalog = (await client.get("/api/utilities/io/exportable-objects")).json()
    assert catalog["success"]
    entry = next(item for item in catalog["data"]["objects"] if item["name"] == name)
    assert entry["exportable"]
    if entry["object_type"] != "event_list":
        assert entry["result_id"] == result_id
    exported = await client.post(
        "/api/utilities/io/export",
        json={
            "object_type": entry["object_type"],
            "object_name": name,
            **(
                {"expected_result_id": result_id}
                if entry["object_type"] != "event_list"
                else {}
            ),
            "format": format_name,
            "destination_path": str(destination),
            "destination_grant": grant(destination, "write"),
        },
    )
    assert exported.status_code == 200, exported.text
    response = exported.json()
    assert response["success"], json.dumps(response, allow_nan=False)
    assert response["data"]["verified"]
    if entry["object_type"] in {"analysis_result", "spectrum"}:
        assert response["data"]["verification"]["semantic_round_trip"]
    return entry


def _workspace_drafts(observation, generation, recovery):
    recipe = generation["recipe"]
    observation_draft = {
        "outputName": "unsent_observation",
        "seed": "unfinished.",
        "generateEvents": recipe["generate_events"],
        "gtiText": "",
    }
    for draft_key, recipe_key in {
        "duration": "duration",
        "dt": "dt",
        "meanRate": "mean_rate",
        "redRms": "red_rms",
        "redTimescale": "red_timescale",
        "qpoRms": "qpo_rms",
        "qpoFrequency": "qpo_frequency",
        "qpoFwhm": "qpo_fwhm",
        "segmentSize": "segment_size",
    }.items():
        observation_draft[draft_key] = str(recipe[recipe_key])
    recovery_draft = {
        "selectedObservation": json.dumps(
            [observation[key] for key in ("name", "result_id", "backend_session_id")],
            separators=(",", ":"),
        ),
        "outputName": "unsent_recovery",
        "calibrationTrials": "64",
        "nullTrials": "32",
        "injectionTrials": "32",
        "injectionRms": "0.1, 0.25",
        "alpha": "0.05",
        "localizationTolerance": "0.5",
        "seed": "2026111627",
        "minFreq": "0.5",
        "maxFreq": "7",
        "maxIterations": "500",
        "starts": "3",
        "parameters": {
            name: {
                key: value if key == "fixed" else str(value)
                for key, value in parameter.items()
            }
            for name, parameter in recovery["parameters"].items()
        },
    }
    return {
        "version": 1,
        "path": "/simulator",
        "fields": {
            "Simulator/Observation:draft": observation_draft,
            "Simulator/Injection Recovery:draft": recovery_draft,
        },
        "preferences": {"logPanelOpen": False},
    }


async def _build_workspace(directory):
    app = _new_app()
    async with client_for(app) as client:
        generation_request = _generate_request()
        observation_view = (
            await _success(client, "/api/simulator/generate", generation_request)
        )["data"]
        state = app.state.state_manager
        observation = deepcopy(
            state.get_analysis_result(generation_request["output_name"])
        )
        _independent_observation_replay(observation)
        _assert_native_observation(state, observation)
        assert observation["psd"]["status"] == "available"
        native_spectrum = observation["native_outputs"]["spectrum"]
        recomputed = (
            await _success(
                client,
                "/api/spectrum/averaged-power-spectrum",
                {
                    "lightcurve_name": observation["native_outputs"]["lightcurve"][
                        "name"
                    ],
                    "segment_size": generation_request["recipe"]["segment_size"],
                    "norm": "leahy",
                    "output_name": "simulator_recomputed_psd",
                },
            )
        )["data"]
        np.testing.assert_array_equal(
            recomputed["freq"], observation["psd"]["data"]["freq"]
        )
        np.testing.assert_allclose(
            recomputed["power"],
            observation["psd"]["data"]["power"],
            rtol=1e-12,
            atol=1e-12,
        )
        fit_request = {
            "name": native_spectrum["name"],
            "expected_result_id": native_spectrum["result_id"],
            "output_name": "simulator_fit",
            "model": "power_law_lorentzian_constant",
            "parameters": _fit_parameters(observation["psd"]["data"]["freq"]),
            "min_freq": 0.5,
            "max_freq": 7.0,
            "max_iterations": 500,
            "starts": 3,
            "background": False,
        }
        fit_view = (await _success(client, "/api/modeling/fit", fit_request))["data"]
        fitted = deepcopy(state.get_analysis_result(fit_request["output_name"]))
        assert fitted["parent"]["result_id"] == native_spectrum["result_id"]
        mean = _physical_mean(
            np.asarray(fitted["freq"]),
            [row["value"] for row in fitted["parameters"]],
        )
        expected_ll = gamma.logpdf(
            fitted["power"], a=fitted["m"], scale=mean / fitted["m"]
        ).sum()
        assert fitted["statistics"]["log_likelihood"] == pytest.approx(
            expected_ll, rel=1e-11, abs=1e-8
        )
        recovery_request = _recovery_request(
            observation_view, observation["psd"]["data"]["freq"]
        )
        recovery_view = (
            await _success(client, "/api/simulator/recover", recovery_request)
        )["data"]
        recovery = deepcopy(state.get_analysis_result(recovery_request["output_name"]))
        _assert_recovery_science(recovery, recovery_request)
        assert recovery["threshold"]["status"] == "available"
        assert np.count_nonzero(recovery["trials"]["success"]) > 0
        assert recovery["metrics"]["injected"][-1]["detections"] > 0
        _assert_exact(observation, state.get_analysis_result(observation["name"]))
        _assert_native_observation(state, observation)
        baseline_exports = {}
        for role, product in (("observation", observation), ("recovery", recovery)):
            destination = directory / f"{role}-baseline.json"
            await _export(
                client, product["name"], product["result_id"], destination, "json"
            )
            baseline_exports[role] = destination
        related_exports = {}
        for role, identity in {
            **observation["native_outputs"],
            "fit": {"name": fitted["name"], "result_id": fitted["result_id"]},
        }.items():
            if identity is not None:
                destination = directory / f"native-{role}-baseline.json"
                await _export(
                    client,
                    identity["name"],
                    identity["result_id"],
                    destination,
                    "json",
                )
                related_exports[role] = destination
        renderer = _renderer_snapshot(
            observation_view, recovery_view, generation_request, recovery_request
        )
        renderer["PSD Fitting"] = {
            "result": deepcopy(fit_view),
            "resultInputs": {
                key: value for key, value in fit_request.items() if key != "background"
            },
            "resultIdentity": {
                "resultId": fit_view["result_id"],
                "backendGeneration": 1,
                "backendSessionId": fit_view["backend_session_id"],
                "completedAt": fit_view["created_at"],
            },
            "warnings": list(fit_view["warnings"]),
            "stale": False,
        }
        workspace = _workspace_drafts(observation, generation_request, recovery_request)
        project = directory / "simulator-workspace.srproj"
        before_save = (await client.get("/api/projects/status")).json()["data"]
        saved = await _success(
            client,
            "/api/projects/save",
            {
                "destination_path": str(project),
                "destination_grant": grant(project, "write"),
                "renderer": renderer,
                "workspace": workspace,
            },
        )
        assert saved["data"]["state_revision"] == before_save["state_revision"]
        for name, value in {
            "observation-product": observation,
            "observation-view": observation_view,
            "recovery-product": recovery,
            "recovery-view": recovery_view,
            "source-fit": fitted,
        }.items():
            (directory / f"{name}.json").write_text(
                json.dumps(_json_plain(value), allow_nan=False), encoding="utf-8"
            )
        return {
            "directory": directory,
            "project": project,
            "project_sha256": hashlib.sha256(project.read_bytes()).hexdigest(),
            "observation": observation,
            "observation_view": observation_view,
            "recovery": recovery,
            "recovery_view": recovery_view,
            "generation_request": generation_request,
            "recovery_request": recovery_request,
            "fitted": fitted,
            "fit_request": fit_request,
            "renderer": renderer,
            "workspace": workspace,
            "baseline_exports": baseline_exports,
            "related_exports": related_exports,
            "original_session": state.session_id,
        }


@pytest.fixture(scope="module")
def scientific_workspace(tmp_path_factory, grant_session):
    return grant_session.submit(
        run_async, _build_workspace, tmp_path_factory.mktemp("simulator-http")
    ).result()


async def _reopen(client, fixture):
    return await _success(
        client,
        "/api/projects/open",
        {
            "file_path": str(fixture["project"]),
            "file_grant": grant(fixture["project"], "read"),
        },
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "endpoint"),
    [
        ("GET", "/api/simulator/configuration"),
        ("GET", "/api/simulator/observations"),
        ("GET", "/api/simulator/observations/missing?expected_result_id=missing"),
        ("GET", "/api/simulator/recoveries"),
        ("GET", "/api/simulator/recoveries/missing?expected_result_id=missing"),
        ("POST", "/api/simulator/generate"),
        ("POST", "/api/simulator/recover"),
    ],
)
async def test_simulator_routes_require_the_authenticated_session(method, endpoint):
    app = _new_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.request(
            method, endpoint, json={} if method == "POST" else None
        )
        assert response.status_code == 401
    assert not app.state.state_manager.get_analysis_result()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"seed": True},
        {"seed": 2**32},
        {"output_name": "../escape"},
        {"output_name": "a" * 60},
        {"recipe": _recipe(dt=0.0)},
        {"recipe": _recipe(duration=128.01)},
        {"recipe": _recipe(segment_size=7.99)},
        {"recipe": _recipe(mean_rate=0.0)},
        {"recipe": _recipe(red_rms=-0.1)},
        {"recipe": _recipe(red_timescale=0.0)},
        {"recipe": _recipe(qpo_rms=1.1)},
        {"recipe": _recipe(qpo_frequency=8.0)},
        {"recipe": _recipe(qpo_fwhm=0.0)},
        {"recipe": _recipe(gti=[[0.0, 48.0], [47.0, 128.0]])},
        {"recipe": _recipe(gti=[[0.01, 128.0]])},
        {"recipe": _recipe(mean_rate=1000.0, generate_events=True)},
        {
            "recipe": _recipe(
                duration=16384.0, dt=0.03125, mean_rate=10.0, generate_events=False
            )
        },
    ],
)
async def test_invalid_or_oversized_generation_refuses_without_partial_publication(
    changes,
):
    app = _new_app()
    before = app.state.state_manager.workspace_status()
    async with client_for(app) as client:
        await _refused(client, "/api/simulator/generate", _generate_request(**changes))
    state = app.state.state_manager
    assert state.workspace_status() == before
    assert not state.get_analysis_result()
    assert not state.get_lightcurve_data()
    assert not state.get_event_data()
    assert not state.get_spectrum_data()


@pytest.mark.asyncio
async def test_constant_intensity_reduces_to_exact_poisson_bins():
    app = _new_app()
    request = _generate_request(
        "white_poisson", recipe=_recipe(red_rms=0.0, qpo_rms=0.0, generate_events=False)
    )
    async with client_for(app) as client:
        response = (await _success(client, "/api/simulator/generate", request))["data"]
        stored = app.state.state_manager.get_analysis_result(response["name"])
        _independent_observation_replay(stored)
        np.testing.assert_array_equal(stored["latent_rate"], 128.0)
        np.testing.assert_array_equal(stored["expected_counts"], 8.0)
        assert stored["events"] is None and stored["native_outputs"]["events"] is None
        assert not app.state.state_manager.has_event_data("white_poisson_events")
        _assert_native_observation(app.state.state_manager, stored)


@pytest.mark.asyncio
async def test_events_and_gaps_do_not_change_the_full_latent_or_poisson_realization():
    app = _new_app()
    common = _recipe(red_rms=0.1, qpo_rms=0.2, generate_events=False)
    requests = [
        _generate_request("trajectory_without_events", recipe=common),
        _generate_request(
            "trajectory_with_events", recipe={**common, "generate_events": True}
        ),
        _generate_request(
            "trajectory_with_gap",
            recipe={
                **common,
                "generate_events": True,
                "gti": [[0.0, 48.0], [64.0, 128.0]],
            },
        ),
    ]
    async with client_for(app) as client:
        products = []
        for request in requests:
            response = (await _success(client, "/api/simulator/generate", request))[
                "data"
            ]
            product = deepcopy(
                app.state.state_manager.get_analysis_result(response["name"])
            )
            _independent_observation_replay(product)
            _assert_native_observation(app.state.state_manager, product)
            products.append(product)
        for product in products[1:]:
            for field in ("time", "latent_rate", "expected_counts", "counts"):
                np.testing.assert_array_equal(product[field], products[0][field])
            for stage in ("initial_states", "final_states"):
                for stream in ("red", "qpo", "poisson"):
                    assert (
                        product["rng"][stage][stream]
                        == products[0]["rng"][stage][stream]
                    )
        gap = products[-1]
        mask = np.asarray(gap["observed_mask"])
        assert np.count_nonzero(mask) == 1792
        assert np.any(np.asarray(gap["counts"])[~mask] > 0)
        assert not np.any(
            (np.asarray(gap["events"]) >= 48.0) & (np.asarray(gap["events"]) < 64.0)
        )
        assert gap["psd"]["data"]["m"] == 14
        assert products[0]["psd"]["data"]["m"] == products[1]["psd"]["data"]["m"] == 16
        assert len({product["result_id"] for product in products}) == 3


def test_sparse_realizations_keep_failed_trials_and_unknown_outcomes(
    grant_session, tmp_path
):
    grant_session.submit(
        run_async,
        _sparse_realizations_keep_failed_trials_and_unknown_outcomes,
        tmp_path,
    ).result()


async def _sparse_realizations_keep_failed_trials_and_unknown_outcomes(tmp_path):
    app = _new_app()
    request = _generate_request(
        "sparse_observation",
        recipe=_recipe(mean_rate=sparse_measured_rate() * 0.064, generate_events=False),
    )
    async with client_for(app) as client:
        observation_view = (await _success(client, "/api/simulator/generate", request))[
            "data"
        ]
        state = app.state.state_manager
        observation = deepcopy(state.get_analysis_result(observation_view["name"]))
        _independent_observation_replay(observation)
        _assert_native_observation(state, observation)
        assert observation["psd"]["status"] == "unavailable"
        assert observation["psd"]["data"] is None and observation["psd"]["reason"]
        assert observation["native_outputs"]["spectrum"] is None
        frequency = np.fft.rfftfreq(128, d=request["recipe"]["dt"])[1:-1]
        recovery_request = _recovery_request(
            observation_view,
            frequency,
            output_name="sparse_recovery",
            injection_rms=[0.1],
        )
        recovery_view = (
            await _success(client, "/api/simulator/recover", recovery_request)
        )["data"]
        recovery = state.get_analysis_result(recovery_view["name"])
        _assert_recovery_science(recovery, recovery_request)
        trials = recovery["trials"]
        assert len(trials["index"]) == 96
        assert np.all(trials["generation_success"])
        assert not np.any(trials["psd_success"])
        assert not np.any(trials["success"])
        assert len(recovery["failures"]) == 96
        assert {item["stage"] for item in recovery["failures"]} == {"psd"}
        assert recovery["threshold"]["status"] == "unavailable"
        assert recovery["threshold"]["value"] is None
        for field in ("decision_valid", "detected", "localized"):
            assert not np.any(trials[field])
        for metric in (
            recovery["metrics"]["heldout_null"],
            recovery["metrics"]["injected"][0],
            recovery["metrics"]["injected"][0]["localized_recovery"],
        ):
            assert metric["estimate"] is None
            assert metric["unknown_trials"] == metric["total_trials"] == 32
            assert metric["interval"] == [0.0, 1.0]
        assert np.count_nonzero(trials["counts"]) > 0
        assert np.all(np.asarray(trials["latent_rate"]) > 0)
        for role, product in (("observation", observation), ("recovery", recovery)):
            for format_name in ("ecsv", "json", "fits"):
                destination = tmp_path / f"sparse-{role}.{format_name}"
                await _export(
                    client,
                    product["name"],
                    product["result_id"],
                    destination,
                    format_name,
                )
                table, metadata = _read_export(destination, format_name)
                _assert_full_product_export(table, metadata, product)
        _assert_exact(observation, state.get_analysis_result(observation["name"]))


def _assert_full_product_export(table, metadata, product):
    assert metadata["result_identity"]["result_id"] == product["result_id"]
    if product["schema"] == "stingray-explorer.simulated-observation.v1":
        fields = ("time", "latent_rate", "expected_counts", "counts", "observed_mask")
        assert table.colnames == ["index", *fields]
        np.testing.assert_array_equal(table["index"], np.arange(len(product["time"])))
        for field in fields:
            np.testing.assert_array_equal(table[field], product[field])
        np.testing.assert_array_equal(
            product["expected_counts"],
            np.asarray(product["latent_rate"]) * product["recipe"]["requested"]["dt"],
        )
        assert metadata["simulated_observation"] == _json_plain(
            {key: value for key, value in product.items() if key not in fields}
        )
        units = {
            "index": "",
            "time": "s",
            "latent_rate": "ct/s",
            "expected_counts": "ct",
            "counts": "ct",
            "observed_mask": "",
        }
        for field, unit in units.items():
            assert u.Unit(table[field].unit or "") == u.Unit(unit)
            expected_kind = (
                "b"
                if field == "observed_mask"
                else "i"
                if field in {"index", "counts"}
                else "f"
            )
            assert table[field].dtype.kind == expected_kind
            if expected_kind != "b":
                assert table[field].dtype.itemsize == 8
        return
    assert product["schema"] == "stingray-explorer.qpo-recovery.v1"
    assert metadata["qpo_recovery"] == _json_plain(
        {key: value for key, value in product.items() if key != "trials"}
    )
    parameter_orders = {
        "null_parameters": (
            "null_param",
            ("noise", "continuum_amplitude", "continuum_index"),
        ),
        "alternative_parameters": (
            "alternative_param",
            (
                "noise",
                "continuum_amplitude",
                "continuum_index",
                "lorentzian_amplitude",
                "lorentzian_frequency",
                "lorentzian_fwhm",
            ),
        ),
    }
    assert metadata["parameter_columns"] == {
        field: [
            {
                "name": name,
                "unit": "Hz"
                if name in {"lorentzian_frequency", "lorentzian_fwhm"}
                else "",
            }
            for name in names
        ]
        for field, (_, names) in parameter_orders.items()
    }
    # This vector mixes power, index and frequency components. Its complete
    # per-component unit map is retained without inventing one shared unit.
    assert table["alternative_parameters"].unit is None
    assert set(table.colnames) == set(product["trials"])
    for field, values in product["trials"].items():
        expected = np.asarray(values)
        np.testing.assert_array_equal(table[field], expected)
        assert table[field].shape == expected.shape
        assert table[field].dtype.kind == expected.dtype.kind
        assert table[field].dtype.itemsize == expected.dtype.itemsize
        unit = (
            "ct"
            if field in {"counts", "segment_totals"}
            else "ct/s"
            if field == "latent_rate"
            else "Hz"
            if field == "fitted_centroid_offset_hz"
            else ""
        )
        assert u.Unit(table[field].unit or "") == u.Unit(unit)
    assert table["counts"].shape == np.asarray(product["trials"]["counts"]).shape
    assert (
        table["latent_rate"].shape == np.asarray(product["trials"]["latent_rate"]).shape
    )
    assert table["psd_power"].shape == np.asarray(product["trials"]["psd_power"]).shape


def test_authenticated_simulator_save_fresh_reopen_and_verified_exports(
    grant_session, scientific_workspace, tmp_path
):
    grant_session.submit(
        run_async,
        _authenticated_simulator_save_fresh_reopen_and_verified_exports,
        scientific_workspace,
        tmp_path,
    ).result()


async def _authenticated_simulator_save_fresh_reopen_and_verified_exports(
    scientific_workspace, tmp_path
):
    fixture = scientific_workspace
    observation, recovery = fixture["observation"], fixture["recovery"]
    assert observation["schema"] == "stingray-explorer.simulated-observation.v1"
    assert recovery["schema"] == "stingray-explorer.qpo-recovery.v1"
    assert recovery["parent_observation"] == {
        key: observation[key] for key in ("name", "result_id", "backend_session_id")
    }
    assert observation["settings"]["requested"] == {
        key: value
        for key, value in fixture["generation_request"].items()
        if key != "background"
    }
    assert recovery["settings"]["requested"] == {
        key: value
        for key, value in fixture["recovery_request"].items()
        if key != "background"
    }
    view = fixture["observation_view"]
    assert view["schema"] == "stingray-explorer.simulated-observation-view.v1"
    assert view["display"]["original_bins"] == 2048 and len(view["time"]) == 1024
    assert (
        view["display"]["full_record_verified"]
        and view["display"]["export_full_product_available"]
    )
    assert "events" not in view
    for field in ("time", "counts", "latent_rate", "observed_mask"):
        np.testing.assert_array_equal(
            view[field], np.asarray(observation[field])[view["display"]["time_indices"]]
        )
    recovery_view = fixture["recovery_view"]
    assert recovery_view["schema"] == "stingray-explorer.qpo-recovery-view.v1"
    assert (
        "counts" not in recovery_view["trials"]
        and "latent_rate" not in recovery_view["trials"]
    )
    app = _new_app()
    async with client_for(app) as client:
        opened = await _reopen(client, fixture)
        assert opened["data"]["was_empty"]
        assert opened["data"]["renderer"] == fixture["renderer"]
        assert opened["data"]["workspace"] == fixture["workspace"]
        state = app.state.state_manager
        assert state.session_id != fixture["original_session"]
        for product in (observation, recovery, fixture["fitted"]):
            _assert_exact(product, state.get_analysis_result(product["name"]))
        _assert_native_observation(state, observation)
        before = (await client.get("/api/projects/status")).json()["data"]
        for role, product in (("observation", observation), ("recovery", recovery)):
            reference, reference_meta = _read_export(
                fixture["baseline_exports"][role], "json"
            )
            _assert_full_product_export(reference, reference_meta, product)
            for format_name in ("ecsv", "json", "fits"):
                destination = tmp_path / f"{role}-reopened.{format_name}"
                await _export(
                    client,
                    product["name"],
                    product["result_id"],
                    destination,
                    format_name,
                )
                table, metadata = _read_export(destination, format_name)
                _assert_full_product_export(table, metadata, product)
                assert (
                    table.colnames == reference.colnames and metadata == reference_meta
                )
                for column in reference.colnames:
                    np.testing.assert_array_equal(table[column], reference[column])
                    assert u.Unit(table[column].unit or "") == u.Unit(
                        reference[column].unit or ""
                    )
                if format_name == "json":
                    assert (
                        destination.read_bytes()
                        == fixture["baseline_exports"][role].read_bytes()
                    )
        related_identities = {
            "lightcurve": observation["native_outputs"]["lightcurve"],
            "spectrum": observation["native_outputs"]["spectrum"],
            "fit": fixture["fitted"],
        }
        for role, identity in related_identities.items():
            reference, reference_meta = _read_export(
                fixture["related_exports"][role], "json"
            )
            assert (
                reference_meta["result_identity"]["result_id"] == identity["result_id"]
            )
            for format_name in ("ecsv", "json", "fits"):
                destination = tmp_path / f"native-{role}-reopened.{format_name}"
                await _export(
                    client,
                    identity["name"],
                    identity["result_id"],
                    destination,
                    format_name,
                )
                table, metadata = _read_export(destination, format_name)
                assert table.colnames == reference.colnames
                assert _json_plain(metadata) == _json_plain(reference_meta)
                for column in reference.colnames:
                    np.testing.assert_array_equal(table[column], reference[column])
                    assert u.Unit(table[column].unit or "") == u.Unit(
                        reference[column].unit or ""
                    )
        event_identity = observation["native_outputs"]["events"]
        for format_name in ("ecsv", "json", "fits"):
            destination = tmp_path / f"native-events-reopened.{format_name}"
            await _export(
                client,
                event_identity["name"],
                event_identity["result_id"],
                destination,
                format_name,
            )
            table, metadata = _read_export(destination, format_name)
            np.testing.assert_array_equal(table["time"], observation["events"])
            assert u.Unit(table["time"].unit or "") == u.s
            assert metadata["event_lineage"]["dataset_identity"] == event_identity
            assert metadata["event_lineage"]["source_observation"] == {
                key: observation[key]
                for key in ("name", "result_id", "backend_session_id")
            }
        assert (await client.get("/api/projects/status")).json()["data"] == before
    assert (
        hashlib.sha256(fixture["project"].read_bytes()).hexdigest()
        == fixture["project_sha256"]
    )
    assert not list(tmp_path.glob(".stingray-export-*"))


def test_reopened_simulator_catalogs_preserve_full_parent_authority(
    grant_session, scientific_workspace
):
    grant_session.submit(
        run_async,
        _reopened_simulator_catalogs_preserve_full_parent_authority,
        scientific_workspace,
    ).result()


async def _reopened_simulator_catalogs_preserve_full_parent_authority(
    scientific_workspace,
):
    fixture = scientific_workspace
    app = _new_app()
    async with client_for(app) as client:
        await _reopen(client, fixture)
        before = app.state.state_manager.workspace_status()
        configuration = await client.get("/api/simulator/configuration")
        assert configuration.status_code == 200 and configuration.json()["success"]
        assert configuration.json()["data"]["family"] == "log_gaussian_cox_v1"
        for plural, key in (
            ("observations", "observation"),
            ("recoveries", "recovery"),
        ):
            record = fixture[key]
            response = await client.get(f"/api/simulator/{plural}")
            assert response.status_code == 200 and response.json()["success"]
            entry = next(
                row for row in response.json()["data"] if row["name"] == record["name"]
            )
            for field in ("name", "result_id", "backend_session_id"):
                assert entry[field] == record[field]
            if key == "observation":
                assert entry["eligible"] and entry["reason"] is None
                assert entry["native_outputs"] == record["native_outputs"]
                assert entry["psd"]["m"] == 16
            else:
                assert entry["parent_observation"] == record["parent_observation"]
            endpoint = f"/api/simulator/{plural}/{record['name']}"
            valid = await client.get(
                endpoint, params={"expected_result_id": record["result_id"]}
            )
            assert valid.status_code == 200 and valid.json()["success"]
            assert valid.json()["data"] == fixture[f"{key}_view"]
            other_key = "recovery" if key == "observation" else "observation"
            stale = await client.get(
                endpoint, params={"expected_result_id": fixture[other_key]["result_id"]}
            )
            assert stale.status_code in (200, 409)
            if stale.status_code == 200:
                assert not stale.json()["success"]
            assert (await client.get(endpoint)).status_code == 422
        assert app.state.state_manager.workspace_status() == before


@pytest.mark.parametrize(
    "invalid_control",
    [
        "stale_parent",
        "missing_parent",
        "occupied_name",
        "boolean_seed",
        "too_few_calibration",
        "empty_injections",
        "zero_injection",
        "duplicate_injections",
        "unresolvable_alpha",
        "free_centroid_one_start",
        "centroid_outside_actual_bins",
        "width_below_resolution",
        "nonpositive_noise_bound",
        "fixed_lorentzian_amplitude",
        "trajectory_budget",
    ],
)
def test_invalid_recovery_cannot_publish_replace_or_dirty(
    grant_session, scientific_workspace, invalid_control
):
    grant_session.submit(
        run_async,
        _invalid_recovery_cannot_publish_replace_or_dirty,
        scientific_workspace,
        invalid_control,
    ).result()


async def _invalid_recovery_cannot_publish_replace_or_dirty(
    scientific_workspace, invalid_control
):
    fixture = scientific_workspace
    request = deepcopy(fixture["recovery_request"])
    request["output_name"] = "refused_recovery"
    if invalid_control == "stale_parent":
        request["expected_observation_id"] = fixture["recovery"]["result_id"]
    elif invalid_control == "missing_parent":
        request["observation_name"] = "missing_observation"
    elif invalid_control == "occupied_name":
        request["output_name"] = fixture["recovery"]["name"]
    elif invalid_control == "boolean_seed":
        request["seed"] = True
    elif invalid_control == "too_few_calibration":
        request["calibration_trials"] = 31
    elif invalid_control == "empty_injections":
        request["injection_rms"] = []
    elif invalid_control == "zero_injection":
        request["injection_rms"] = [0.0]
    elif invalid_control == "duplicate_injections":
        request["injection_rms"] = [0.1, 0.1]
    elif invalid_control == "unresolvable_alpha":
        request["alpha"] = 0.02
    elif invalid_control == "free_centroid_one_start":
        request["starts"] = 1
    elif invalid_control == "centroid_outside_actual_bins":
        request["parameters"]["lorentzian_frequency"]["lower"] = 0.1
    elif invalid_control == "width_below_resolution":
        request["parameters"]["lorentzian_fwhm"]["lower"] = 0.01
    elif invalid_control == "nonpositive_noise_bound":
        request["parameters"]["noise"]["lower"] = 0.0
    elif invalid_control == "fixed_lorentzian_amplitude":
        request["parameters"]["lorentzian_amplitude"]["fixed"] = True
    elif invalid_control == "trajectory_budget":
        request["null_trials"] = 1024
    app = _new_app()
    async with client_for(app) as client:
        await _reopen(client, fixture)
        state = app.state.state_manager
        before = state.workspace_status()
        await _refused(client, "/api/simulator/recover", request)
        assert not state.has_analysis_result("refused_recovery")
        for key in ("observation", "recovery", "fitted"):
            original = fixture[key]
            _assert_exact(original, state.get_analysis_result(original["name"]))
        _assert_native_observation(state, fixture["observation"])
        assert state.workspace_status() == before


@pytest.mark.asyncio
async def test_native_name_collision_prevents_the_entire_generated_bundle():
    app = _new_app()
    async with client_for(app) as client:
        await _success(
            client,
            "/api/lightcurve/from-arrays",
            {
                **measured_short_counts(),
                "dt": 1.0,
                "output_name": "occupied_lc",
            },
        )
        state = app.state.state_manager
        old_curve = deepcopy(state.get_lightcurve_data("occupied_lc"))
        before = state.workspace_status()
        await _refused(client, "/api/simulator/generate", _generate_request("occupied"))
        assert state.workspace_status() == before
        np.testing.assert_array_equal(
            state.get_lightcurve_data("occupied_lc").counts, old_curve.counts
        )
        assert not state.has_analysis_result("occupied")
        assert not state.has_event_data("occupied_events")
        assert not state.has_spectrum_data("occupied_psd")


@pytest.mark.parametrize(
    "corruption",
    [
        "observation_schema",
        "recovery_schema",
        "renderer_wrapper_identity",
        "coherent_threshold_forgery",
    ],
)
def test_checksum_valid_malformed_simulator_project_is_rejected_atomically(
    grant_session, scientific_workspace, tmp_path, corruption
):
    grant_session.submit(
        run_async,
        _checksum_valid_malformed_simulator_project_is_rejected_atomically,
        scientific_workspace,
        tmp_path,
        corruption,
    ).result()


async def _checksum_valid_malformed_simulator_project_is_rejected_atomically(
    scientific_workspace, tmp_path, corruption
):
    fixture = scientific_workspace
    damaged = tmp_path / f"malformed-simulator-{corruption}.srproj"
    with (
        zipfile.ZipFile(fixture["project"]) as source,
        zipfile.ZipFile(damaged, "w") as target,
    ):
        for name in source.namelist():
            body = source.read(name)
            if name == "manifest.json":
                manifest = json.loads(body)
                analyses = manifest["state"]["$dict"]["analysis_results"]["$dict"]
                renderer = manifest["renderer"]["$dict"]
                if corruption in {"observation_schema", "recovery_schema"}:
                    key = corruption.removesuffix("_schema")
                    product = analyses[fixture[key]["name"]]["$dict"]
                    product["schema"] = product["schema"].replace(".v1", ".future")
                elif corruption == "renderer_wrapper_identity":
                    renderer["Injection Recovery"]["$dict"]["resultIdentity"]["$dict"][
                        "resultId"
                    ] = fixture["observation"]["result_id"]
                else:
                    recovery = analyses[fixture["recovery"]["name"]]["$dict"]
                    recovery["threshold"]["$dict"]["value"] += 0.5
                    view = renderer["Injection Recovery"]["$dict"]["result"]["$dict"]
                    view["threshold"] = deepcopy(recovery["threshold"])
                body = json.dumps(manifest, allow_nan=False).encode()
            target.writestr(name, body)
    with zipfile.ZipFile(damaged) as archive:
        verify(archive)
    app = _new_app()
    state = app.state.state_manager
    existing = measured_short_counts()
    state.add_analysis_result("existing", existing)
    before = state.workspace_status()
    async with client_for(app) as client:
        await _refused(
            client,
            "/api/projects/open",
            {"file_path": str(damaged), "file_grant": grant(damaged, "read")},
        )
    assert state.workspace_status() == before
    assert state.get_analysis_result("existing") == existing
    assert not state.has_analysis_result(fixture["observation"]["name"])
    assert not state.has_analysis_result(fixture["recovery"]["name"])
    assert not state.has_lightcurve_data(
        fixture["observation"]["native_outputs"]["lightcurve"]["name"]
    )
