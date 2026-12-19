"""Measured M82 fit parents shared by native and live assessment regressions."""

from services.modeling_service import ModelingService
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import load_observation


def assessment_fits():
    state = StateManager()
    load_observation(state, "events")
    created = SpectrumService(state).create_averaged_power_spectrum(
        "events", dt=0.125, segment_size=8, norm="leahy", output_name="spectrum"
    )
    assert created["success"], created
    source = state.get_spectrum_data("spectrum")
    assert any("resolution" in msg for msg in source.result_identity["warnings"])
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
    return state

