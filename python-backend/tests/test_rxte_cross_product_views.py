"""Measured cospectral probabilities and signed covariance views for the renderer."""

import argparse
import json
from pathlib import Path

import numpy as np

from models.event_selection import EventSelection
from services.cospectral_significance import CospectralRequest, CospectralService
from services.cross_products import CovarianceRequest, CrossProductService
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import observed_window
from tests.test_cospectral_significance import numeric_tail
from tests.test_cross_products import source

CAPTURE = Path(__file__).parents[2] / "src/test/rxteCrossProductViews.json"


def probabilities(state, args, expected, m):
    response = CospectralService(state).run(CospectralRequest(
        **args, alpha=0.05, independent_noise=True, output_name="probabilities",
    ))
    assert response["success"], response
    data = response["data"]
    assert data["parent_result_id"] == args["expected_result_id"]
    assert data["n_segments"] == m
    np.testing.assert_allclose(data["cospectrum"], expected, rtol=2e-13, atol=1e-12)
    p = np.array([numeric_tail(value, m) for value in expected])
    np.testing.assert_allclose(data["log10_p_local"], np.log10(p), rtol=2e-13, atol=1e-12)
    np.testing.assert_allclose(data["log10_p_bonferroni"], np.log10(np.minimum(1, len(p)*p)), atol=1e-12)
    np.testing.assert_array_equal(data["significant"], len(p)*p <= 0.05)
    return data


def reference():
    state = StateManager()
    args, powers = source(state)
    significant = probabilities(state, args, powers["leahy"].real, 7)
    z = np.asarray(significant["cospectrum"])
    assert np.argmax(abs(z)) != np.argmax(z)
    assert sum(significant["significant"]) == 1
    assert significant["significant"][np.argmax(z)]

    result = CrossProductService(state).complex_covariance(CovarianceRequest(**args, output_name="covariance"))
    assert result["success"], result
    covariance = result["data"]
    assert covariance["parent_result_id"] == args["expected_result_id"]
    reference_counts = state.get_lightcurve_data("hard").counts[np.r_[0:48, 88:152]].reshape(-1, 16)
    subject_counts = state.get_lightcurve_data("soft").counts[np.r_[8:56, 96:160]].reshape(-1, 16)
    reference_power = np.mean(abs(np.fft.rfft(reference_counts, axis=1)[:, 1:-1]) ** 2, axis=0)
    noise = reference_counts.sum(axis=1).mean()
    valid = reference_power > noise
    np.testing.assert_array_equal(covariance["defined"], valid)
    scale = 1 / np.sqrt(2 * (reference_power[valid] - noise))
    expected = powers["abs"][valid] * scale
    spectrum = state.get_spectrum_data("pair")
    # The existing Stingray cross-spectrum error vector is normalized to
    # absolute units using the independently measured counts per segment.
    photons = np.sqrt(reference_counts.sum(axis=1).mean() * subject_counts.sum(axis=1).mean())
    uncertainty = spectrum.power_err[valid] * photons / 2 * scale
    for part in ("real", "imag"):
        for field, measured in ((f"covariance_{part}", getattr(expected, part)),
                                (f"error_{part}", getattr(uncertainty, part))):
            column = np.asarray(covariance[field], dtype=float)
            np.testing.assert_allclose(column[valid], measured, rtol=2e-13, atol=1e-12)
            assert np.isnan(column[~valid]).all()
    assert valid.any() and (~valid).any()

    # On a separate genuine eight-second M82 selection all three corrected
    # probabilities saturate at one, but the distinct local tails remain.
    state = StateManager()
    events = observed_window(((15, 23),))
    state.add_event_data("m82", events)
    bands = ((0, 32), (32, 256))
    parent = SpectrumService(state).create_averaged_cross_spectrum(
        "m82", "m82", 0.125, 1, output_name="pair",
        selection_1=EventSelection(pi_range=bands[0]), selection_2=EventSelection(pi_range=bands[1]),
    )
    assert parent["success"], parent
    args = dict(name="pair", expected_result_id=parent["data"]["result_id"])
    counts = [np.histogram(events.time[(events.pi >= lo) & (events.pi < hi)], 15 + np.arange(65)/8)[0].reshape(8, 8)
              for lo, hi in bands]
    a, b = [np.fft.rfft(row, axis=1)[:, 1:-1] for row in counts]
    expected = 2*np.mean(a.conj()*b, axis=0).real / np.sqrt(counts[0].sum(axis=1).mean()*counts[1].sum(axis=1).mean())
    saturated = probabilities(state, args, expected, 8)
    assert saturated["log10_p_bonferroni"] == [0]*3
    assert len(set(saturated["log10_p_local"])) == 3
    return {"significant": significant, "saturated": saturated, "covariance": covariance}


def test_rxte_cross_product_views():
    recorded = json.loads(CAPTURE.read_bytes())
    for key, data in reference().items():
        # The persisted capture uses the result ID from its generating
        # session; each independent live generation verifies its own ID.
        fields = ({"covariance_real", "covariance_imag", "error_real", "error_imag"} if key == "covariance"
                  else {"cospectrum", "log10_p_local", "log10_p_bonferroni"})
        for field in fields:
            np.testing.assert_allclose(np.asarray(recorded[key][field], dtype=float), np.asarray(data[field], dtype=float),
                                       rtol=2e-13, atol=1e-12, equal_nan=True)
        for field in ({"freq", "defined", "reference_noise"} if key == "covariance"
                      else {"freq", "significant", "n_segments", "n_trials", "alpha"}):
            assert recorded[key][field] == data[field]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-capture", action="store_true")
    if parser.parse_args().write_capture:
        CAPTURE.write_text(json.dumps(reference(), separators=(",", ":"), allow_nan=False) + "\n")
    else:
        test_rxte_cross_product_views()
