"""Reproduce the measured-rate simulator form requests used by Electron tests."""

from tests.mission_rxte import observed_window

OBSERVATION_NAME = "m82_renderer_observation"


def generation_request():
    measured = observed_window(((0, 12), (16, 32)))
    return {
        "output_name": OBSERVATION_NAME,
        "recipe": {
            "duration": 32.0, "dt": 1 / 16, "mean_rate": len(measured.time) / 28,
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
