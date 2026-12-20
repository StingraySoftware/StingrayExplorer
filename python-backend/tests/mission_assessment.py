"""Measured M82 fit parents shared by native and live assessment regressions."""

import warnings

import numpy as np
from stingray import AveragedPowerspectrum

from services.modeling_service import ModelingService
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import load_observation, reference_events


def assessment_fits():
    state = StateManager()
    load_observation(state, "events")
    created = SpectrumService(state).create_averaged_power_spectrum(
        "events", dt=0.125, segment_size=8, norm="leahy", output_name="spectrum"
    )
    assert created["success"], created
    source = state.get_spectrum_data("spectrum")
    # The detector-aligned dt is exact. Older Stingray versions may emit no
    # resolution advisory; use the installed version's actual direct result.
    raw = reference_events()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        curve = raw.to_lc(dt=0.125)
        direct = AveragedPowerspectrum.from_lightcurve(
            curve, segment_size=8, norm="leahy", silent=True
        )
    expected_warnings = list(dict.fromkeys(str(item.message) for item in caught))
    assert (
        created["warnings"] == source.result_identity["warnings"] == expected_warnings
    )
    for key in ("freq", "power", "power_err", "gti"):
        np.testing.assert_array_equal(getattr(source, key), getattr(direct, key))
    assert source.m == direct.m == 12
    common = {
        "noise": {"value": 2.0, "lower": 0.01, "upper": 100.0, "fixed": False},
        "continuum_amplitude": {
            "value": 0.0,
            "lower": 0.0,
            "upper": 0.0,
            "fixed": True,
        },
        "continuum_index": {
            "value": 1.0,
            "lower": 1.0,
            "upper": 1.0,
            "fixed": True,
        },
    }
    request = {
        "name": "spectrum",
        "expected_result_id": source.result_identity["result_id"],
        "output_name": "null_fit",
        "model": "power_law_constant",
        "parameters": common,
        "min_freq": 0.25,
        "max_freq": 3.0,
        "max_iterations": 1000,
        "starts": 3,
        "background": False,
    }
    fitted = ModelingService(state).fit(request)
    assert fitted["success"], fitted
    alternative = ModelingService(state).fit(
        {
            **request,
            "output_name": "alternative_fit",
            "model": "power_law_lorentzian_constant",
            "parameters": {
                **common,
                "lorentzian_amplitude": {
                    "value": 0.5,
                    "lower": 0.0,
                    "upper": 10.0,
                    "fixed": False,
                },
                "lorentzian_frequency": {
                    "value": 1.5,
                    "lower": 0.5,
                    "upper": 2.75,
                    "fixed": False,
                },
                "lorentzian_fwhm": {
                    "value": 0.5,
                    "lower": 0.25,
                    "upper": 2.0,
                    "fixed": False,
                },
            },
        }
    )
    assert alternative["success"], alternative
    for name in ("null_fit", "alternative_fit"):
        record = state.get_analysis_result(name)
        assert (
            record["input_snapshot"]["parent_identity"]["warnings"] == expected_warnings
        )
        assert set(expected_warnings) <= set(record["warnings"])
    return state
