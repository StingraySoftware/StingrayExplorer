"""Independent renderer references for a real gapped M82 light-curve pair."""

import argparse
import json
from pathlib import Path

import numpy as np

from services.cross_products import CrossNormalization, CrossProductService
from services.curve_pairs import CurvePairRequest, CurvePairService
from services.state_manager import StateManager
from tests.mission_rxte import checked_observation
from tests.test_cross_products import source

CAPTURE = Path(__file__).parents[2] / "src/test/rxteStoredCurveProducts.json"


def reference():
    state = StateManager()
    args, powers = source(state)
    pair = state.get_spectrum_data("pair")
    base = {"freq": np.asarray(pair.freq, dtype=float).tolist(), "power": abs(powers["leahy"]).tolist(),
            "phase": np.angle(powers["leahy"]).tolist()}
    np.testing.assert_allclose(pair.power, powers["leahy"], rtol=2e-13, atol=1e-12)
    converted = CrossProductService(state).renormalize_cross(
        CrossNormalization(**args, norm="frac", output_name="converted")
    )
    assert converted["success"], converted
    data = converted["data"]
    assert data["provenance"]["parent_result"]["result_id"] == args["expected_result_id"]
    stored = state.get_spectrum_data("converted")
    np.testing.assert_allclose(stored.power, powers["frac"], rtol=2e-13, atol=1e-12)
    conversion = {"power": abs(powers["frac"]).tolist(), "phase": np.angle(powers["frac"]).tolist(),
                  "metadata": data["metadata"]}
    np.testing.assert_allclose(data["power"], conversion["power"], rtol=2e-13, atol=1e-12)

    names = ("soft", "hard")
    settings = dict(lightcurve_names=names, expected_lightcurve_ids=tuple(state.get_lightcurve_identity(name) for name in names),
                    segment_size=2, norm="leahy", operation="dynamical_cross_spectrum", output_name="curve-map")
    response = CurvePairService(state).run(CurvePairRequest(**settings))
    assert response["success"], response
    dynamic = response["data"]
    measured = [state.get_lightcurve_data(name).counts for name in names]
    a = measured[0][np.r_[8:56, 96:160]].reshape(7, 16)
    b = measured[1][np.r_[0:48, 88:152]].reshape(7, 16)
    photons = np.sqrt(a.sum(axis=1).mean()*b.sum(axis=1).mean())
    x, y = [np.fft.rfft(row, axis=1)[:, 1:-1] for row in (a, b)]
    expected = 2*x.conj()*y / photons
    actual = np.asarray(dynamic["power_real"]) + 1j*np.asarray(dynamic["power_imag"])
    np.testing.assert_allclose(actual, expected.ravel(), rtol=2e-13, atol=1e-12)
    np.testing.assert_allclose(expected.mean(axis=0), pair.power, rtol=2e-13, atol=1e-12)
    np.testing.assert_array_equal(dynamic["time"], checked_observation()[0, 0] + np.repeat([2, 4, 6, 13, 15, 17, 19], 7))
    np.testing.assert_array_equal(dynamic["freq"], np.tile(np.arange(1, 8)/2, 7))
    base["time_lags"] = (np.angle(powers["leahy"]) / (2 * np.pi * pair.freq)).tolist()
    px, py = 2*np.mean(abs(x)**2, axis=0)/a.sum(axis=1).mean(), 2*np.mean(abs(y)**2, axis=0)/b.sum(axis=1).mean()
    base["coherence"] = (np.maximum(abs(powers["leahy"])**2 - (2*px + 2*py - 4)/7, 0) / (px*py)).tolist()
    dynamic = {key: dynamic[key] for key in ("freq", "time", "power_real", "power_imag", "phase", "n_segments", "n_freq", "dt", "segment_size", "norm")}
    return {"base": base, "conversion": conversion, "dynamic": dynamic}


def test_rxte_stored_curve_products_view():
    captured = json.loads(CAPTURE.read_bytes())
    for key, data in reference().items():
        numeric = {"freq", "power", "power_real", "power_imag", "phase", "time", "time_lags", "coherence"}
        for field in numeric:
            if field in data:
                np.testing.assert_allclose(captured[key][field], data[field], rtol=2e-13, atol=1e-12)
        for field in set(data) - numeric:
            assert captured[key][field] == data[field]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-capture", action="store_true")
    if parser.parse_args().write_capture:
        CAPTURE.write_text(json.dumps(reference(), separators=(",", ":"), allow_nan=False) + "\n")
    else:
        test_rxte_stored_curve_products_view()
