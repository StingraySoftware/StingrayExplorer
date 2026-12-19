"""Reproduce the measured-rate simulator form requests used by Electron tests."""

from functools import lru_cache

import numpy as np

from tests.mission_rxte import observed_window

OBSERVATION_NAME = "m82_renderer_observation"
SPARSE_OBSERVATION = "m82_sparse_parent"
SPARSE_ALTERNATE = "m82_sparse_alternate"
SPARSE_RECOVERY = "m82_sparse_recorded"
PROJECTION_OBSERVATION = "m82_sparse_projection"
PROJECTION_RECOVERY = "m82_recovery_projection"


@lru_cache(maxsize=3)
def conditional_measured_rate(start, stop):
    """Use a specified measured time bin as a model intensity condition."""
    measured = observed_window(((start, stop),))
    return len(measured.time) / (stop - start)


@lru_cache(maxsize=1)
def sparse_measured_rate():
    measured = observed_window(pi=(165, 166))
    assert len(measured.time) == 1
    return len(measured.time) / 64


def measured_short_counts():
    events = observed_window(((0, 4),))
    counts = np.histogram(events.time, bins=np.arange(5))[0]
    return {"times": [0.5, 1.5, 2.5, 3.5], "counts": counts.tolist()}


@lru_cache(maxsize=1)
def _measured_observing_rate():
    measured = observed_window(((0, 12), (16, 32)))
    return len(measured.time) / 28


def generation_request():
    return {
        "output_name": OBSERVATION_NAME,
        "recipe": {
            "duration": 32.0, "dt": 1 / 16, "mean_rate": _measured_observing_rate(),
            "red_rms": .1, "red_timescale": 2.0,
            "qpo_rms": .2, "qpo_frequency": 2.0, "qpo_fwhm": .5,
            "segment_size": 8.0, "gti": [[0.0, 12.0], [16.0, 32.0]],
            "generate_events": True,
        },
        "seed": 20261116,
        "background": True,
    }


def recovery_controls():
    return {
        "output_name": "m82_renderer_recovery",
        "calibration_trials": 32, "null_trials": 32, "injection_trials": 32,
        "injection_rms": [.15, .65], "alpha": .05, "localization_tolerance_hz": .5,
        "min_freq": .5, "max_freq": 6.0,
        "parameters": {
            "noise": {"value": 2., "lower": .1, "upper": 100., "fixed": False},
            "continuum_amplitude": {"value": 0., "lower": 0., "upper": 0., "fixed": True},
            "continuum_index": {"value": 1., "lower": 1., "upper": 1., "fixed": True},
            "lorentzian_amplitude": {"value": .5, "lower": 0., "upper": 100., "fixed": False},
            "lorentzian_frequency": {"value": 2., "lower": .5, "upper": 6., "fixed": False},
            "lorentzian_fwhm": {"value": .5, "lower": .25, "upper": 2., "fixed": False},
        },
        "seed": 20261116, "max_iterations": 200, "starts": 3,
        "background": True,
    }


def recovery_request(state):
    observation = state.get_analysis_result(OBSERVATION_NAME)
    if observation is None:
        return None
    return {
        **recovery_controls(),
        "observation_name": observation["name"],
        "expected_observation_id": observation["result_id"],
    }


def fixed_recovery_request(state):
    request = recovery_request(state)
    if request is None:
        return None
    request["output_name"] = "m82_renderer_fixed"
    request["starts"] = 1
    request["parameters"]["lorentzian_frequency"]["fixed"] = True
    return request


def sparse_generation_request(output_name=SPARSE_OBSERVATION, seed=1606):
    # One measured M82 photon in this PI channel, over the complete 64 s
    # window. Use that narrow-channel rate to exercise valid low-count outcomes.
    body = generation_request()
    body.update(output_name=output_name, seed=seed)
    body["recipe"].update(mean_rate=sparse_measured_rate(), red_rms=0.,
                          qpo_rms=0., generate_events=False)
    return body


def sparse_recovery_request(state, output_name=SPARSE_RECOVERY, parent_name=SPARSE_OBSERVATION):
    observation = state.get_analysis_result(parent_name)
    if observation is None:
        return None
    return dict(recovery_controls(), output_name=output_name, injection_rms=[.15],
                observation_name=observation["name"],
                expected_observation_id=observation["result_id"])


def projection_generation_request():
    body = sparse_generation_request(PROJECTION_OBSERVATION)
    # Two short segments at 1/2048 s resolution. Each segment has
    # 1152 bins, enough to exercise bounded rendering of actual axes.
    body["recipe"].update(duration=1.125, dt=1/2048, segment_size=.5625,
                          gti=None, qpo_frequency=4., qpo_fwhm=2.)
    return body


def projection_recovery_request(state):
    body = sparse_recovery_request(state, PROJECTION_RECOVERY, PROJECTION_OBSERVATION)
    if body is None:
        return None
    body.update(null_trials=248, injection_trials=248, min_freq=1., max_freq=1020., starts=1)
    body["parameters"]["lorentzian_frequency"].update(value=4., lower=4., upper=4., fixed=True)
    body["parameters"]["lorentzian_fwhm"].update(value=2., lower=2., upper=8.)
    return body
