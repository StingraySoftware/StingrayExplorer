"""Capture a genuine multivariate RXTE M82 posterior for plot-kit tests.

From python-backend run `python -B -m tests.capture_corner_plot_samples
/path/to/new/corner-samples.json`. The measured spectrum, fit and sampling
settings match the live multi-parameter MCMC renderer control.
"""

import argparse
import json
from pathlib import Path

import numpy as np
import stingray

from services.posterior_service import PosteriorService
from services.state_manager import StateManager
from tests.mission_rxte import SHA256, load_observation
from tests.serve_modeling_forms import SPECTRUM, create_spectrum, make_fit, parameter


def capture():
    state = StateManager()
    load_observation(state, "m82")
    create_spectrum(state, SPECTRUM)
    fit = make_fit(
        state,
        SPECTRUM,
        "complex-stored-fit",
        model="power_law_lorentzian_constant",
        min_freq=0.5,
        max_freq=12.5,
        parameters={
            "noise": parameter(2, 0.01, 10),
            "continuum_amplitude": parameter(0.2, 0.2, 0.2, True),
            "continuum_index": parameter(1, 0.1, 3),
            "lorentzian_amplitude": parameter(1, 0.01, 40),
            "lorentzian_frequency": parameter(5, 5, 5, True),
            "lorentzian_fwhm": parameter(0.8, 0.05, 2),
        },
    )
    result = PosteriorService(state).sample(
        {
            "fit_name": fit["name"],
            "expected_fit_id": fit["result_id"],
            "output_name": "corner-reference",
            "priors": {
                "noise": {"kind": "log_uniform", "lower": 0.5, "upper": 7},
                "continuum_index": {"kind": "uniform", "lower": -1, "upper": 3},
                "lorentzian_amplitude": {
                    "kind": "log_uniform",
                    "lower": 0.001,
                    "upper": 40,
                },
                "lorentzian_fwhm": {"kind": "uniform", "lower": 0.01, "upper": 3},
            },
            "walkers": 16,
            "warmup_steps": 50,
            "sample_steps": 100,
            "seed": 43,
            "predictive_draws": 64,
            "background": False,
        }
    )
    assert result["success"], result
    view = result["data"]
    all_samples = np.asarray(view["posterior_samples"])
    # Draw a reproducible 50-row subset of the actual retained samples and
    # select the first three of the four sampled parameters. The full chain
    # remains in the canonical posterior and the source array is unmodified.
    rows = np.linspace(0, len(all_samples) - 1, 50, dtype=int)
    assert view["display"]["original_draws"] == 1600
    assert all_samples.shape == (len(view["display"]["sample_indices"]), 4)
    assert len(np.unique(rows)) == 50
    return {
        "observation_sha256": SHA256,
        "stingray": stingray.__version__,
        "result_id": view["result_id"],
        "source": view["source_spectrum"],
        "parent_fit": view["parent_fit"],
        "settings": view["settings"],
        "diagnostics": view["diagnostics"],
        "sample_indices": [view["display"]["sample_indices"][i] for i in rows],
        "labels": view["parameter_order"][:3],
        "samples": all_samples[rows, :3].tolist(),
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
