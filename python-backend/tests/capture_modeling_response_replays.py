"""Capture real measured RXTE M82 fit and posterior response defenses.

Run from python-backend with `python -B -m tests.capture_modeling_response_replays
/path/to/new/modeling-responses.json`. The legacy failed fit uses the same
one-iteration optimizer-exhaustion protocol as test_psd_fit_scientific.py;
current services correctly refuse to publish a failed result.
"""

import argparse
import json
from pathlib import Path

import numpy as np
import stingray

from models.event_selection import EventSelection
from services.fit_products import build_psd_fit_record, psd_fit_projection
from services.modeling_service import ModelingService, eligible_psd
from services.posterior_service import PosteriorService
from services.psd_fit_math import fit_psd
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import SHA256, load_observation, observed_window
from tests.serve_modeling_forms import (
    PEER,
    SPECTRUM,
    create_spectrum,
    make_fit,
    parameter,
)


def failed_fit(state):
    # The independent optimizer-exhaustion control uses measured M82 [0,64)
    # s, eight 8 s segments and 1/128 s bins, retaining all 511 positive bins.
    events = observed_window()
    state.add_event_data("failed-input", events)
    source_name = "failed-spectrum"
    created = SpectrumService(state).create_averaged_power_spectrum(
        "failed-input",
        dt=1 / 128,
        segment_size=8,
        norm="leahy",
        output_name=source_name,
    )
    assert created["success"], created
    source = state.get_spectrum_data(source_name)
    identity, freq, power, averages = eligible_psd(source)
    counts = np.diff(np.searchsorted(events.time, np.arange(8193) / 128)).reshape(
        8, 1024
    )
    assert counts.sum() == len(events.time)
    independently = (
        2 * np.sum(abs(np.fft.rfft(counts)) ** 2, axis=0)[1:-1] / counts.sum()
    )
    np.testing.assert_array_equal(freq, np.fft.rfftfreq(1024, 1 / 128)[1:-1])
    np.testing.assert_allclose(power, independently, rtol=2e-13, atol=1e-12)
    assert averages == 8 and len(freq) == 511
    parameters = {
        "noise": parameter(8.0, 0.05, 10.0),
        "continuum_amplitude": parameter(20.0, 0.05, 30.0),
        "continuum_index": parameter(2.8, 0.0, 3.0),
        "lorentzian_amplitude": parameter(6.0, 0.01, 30.0),
        "lorentzian_frequency": parameter(6.5, 3.0, 7.0),
        "lorentzian_fwhm": parameter(0.8, 0.05, 2.0),
    }
    model = "power_law_lorentzian_constant"
    outcome = fit_psd(
        freq, power, averages, model, parameters, max_iterations=1, starts=1
    )
    assert outcome["convergence"]["success"] is False
    assert outcome["uncertainty"]["status"] == "unavailable"
    assert all(row["standard_error"] is None for row in outcome["parameters"])
    assert outcome["warnings"]
    request = {
        "name": source_name,
        "expected_result_id": identity["result_id"],
        "output_name": "historical-failed-optimizer",
        "model": model,
        "parameters": parameters,
        "min_freq": float(freq[0]),
        "max_freq": float(freq[-1]),
        "max_iterations": 1,
        "starts": 1,
    }
    # Stamp the detached actual result using the historical fit-product
    # format. It is intentionally not published to state or returned by a
    # current successful route. The renderer test corrupts only its envelope
    # status to exercise old clients that might have claimed success.
    record = build_psd_fit_record(
        name=request["output_name"],
        backend_session_id=state.session_id,
        parent_name=source_name,
        parent_identity=identity,
        request_dict=request,
        math_result=outcome,
        freq=freq,
        power=power,
        m=averages,
        frequency_indices=np.arange(len(freq), dtype=np.int64),
        norm="leahy",
    )
    return psd_fit_projection(record)


def capture():
    state = StateManager()
    load_observation(state, "m82")
    create_spectrum(state, SPECTRUM)
    create_spectrum(state, PEER, EventSelection(pi_range=(0, 64)))
    first = make_fit(state, SPECTRUM, "stored-fit-a")
    peer = make_fit(state, PEER, "stored-fit-b")
    modeling = ModelingService(state)
    response = modeling.get_fit(first["name"], first["result_id"])
    other = modeling.get_fit(peer["name"], peer["result_id"])
    assert response["success"] and other["success"]
    assert (
        response["data"]["parent"]["result_id"] != other["data"]["parent"]["result_id"]
    )
    posterior = PosteriorService(state).sample(
        {
            "fit_name": first["name"],
            "expected_fit_id": first["result_id"],
            "output_name": "captured-posterior",
            "priors": {"noise": {"kind": "log_uniform", "lower": 0.1, "upper": 10.0}},
            "walkers": 4,
            "warmup_steps": 20,
            "sample_steps": 40,
            "seed": 1932,
            "predictive_draws": 32,
            "background": False,
        }
    )
    assert posterior["success"], posterior
    return {
        "observation_sha256": SHA256,
        "stingray": stingray.__version__,
        "fit": response,
        "peer_fit": other,
        "posterior": posterior,
        "failed_optimizer": failed_fit(state),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    options = parser.parse_args()
    result = capture()
    with options.destination.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, allow_nan=False, separators=(",", ":"))
        stream.write("\n")


if __name__ == "__main__":
    main()
