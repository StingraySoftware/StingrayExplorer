"""Independent delay-fit view for the measured M82 two-band cross spectrum."""

import argparse
import json
from pathlib import Path

import numpy as np
from scipy.optimize import minimize_scalar

from models.event_selection import EventSelection
from services.cross_delay import DelayRequest, DelayService
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import load_observation, reference_events

CAPTURE = Path(__file__).parents[2] / "src/test/rxteCrossDelayView.json"


def reference():
    state = StateManager()
    load_observation(state)
    source_id = state.get_event_identity("m82")
    response = SpectrumService(state).create_cross_spectrum(
        "m82", "m82", 0.125, norm="frac", output_name="m82_cross_single",
        selection_1=EventSelection(pi_range=(0, 64)), selection_2=EventSelection(pi_range=(64, 256)),
        expected_dataset_ids=(source_id, source_id),
    )
    assert response["success"], response
    parent = response["data"]["result_id"]
    params = dict(minimum_frequency=0.5, maximum_frequency=1.5, maximum_delay=0.5)
    request = DelayRequest(name="m82_cross_single", expected_result_id=parent, output_name="m82_delay_single", **params)
    result = DelayService(state).run(request)
    assert result["success"], result
    recorded = result["data"]

    # Independent half-open bins over the measured complete 99 s GTI interval.
    events = reference_events()
    edges = events.gti[0, 0] + np.arange(793) / 8
    counts = [np.diff(np.searchsorted(events.time[(events.pi >= lo) & (events.pi < hi)], edges))
              for lo, hi in ((0, 64), (64, 256))]
    assert [row.sum() for row in counts] == [1781, 1634]
    f = np.fft.rfftfreq(792, 0.125)[1:-1]
    p = [np.fft.rfft(row)[1:-1] for row in counts]
    z = p[0].conj() * p[1] * (2 * 99 / (1781 * 1634))
    keep = (f >= params["minimum_frequency"]) & (f <= params["maximum_frequency"])
    f, z = f[keep], z[keep]
    assert f.size == 99
    # Positive amplitude at each trial is the analytic linear least-squares
    # coefficient; grid-search the whole band of delays, then minimize the
    # residual norm in the best bracket using a scalar optimizer independent
    # of the implementation's projection-derivative zero finder.
    def model(delay):
        angle = 2*np.pi*f*delay
        amplitude = max(0, np.mean(z.real*np.cos(angle) + z.imag*np.sin(angle)))
        return amplitude, amplitude*(np.cos(angle) + 1j*np.sin(angle))

    def residual_power(delay):
        _, predicted = model(delay)
        residual = z - predicted
        return float(np.vdot(residual, residual).real / np.vdot(z, z).real)

    grid = np.linspace(-0.5, 0.5, 4001)
    index = np.argmin([residual_power(delay) for delay in grid])
    assert 0 < index < len(grid) - 1
    # At the best coarse bracket, independently solve the analytic stationary
    # condition using Newton updates to improve the shallow objective's precision.
    optimum = minimize_scalar(residual_power, bounds=(grid[index-1], grid[index+1]), method="bounded")
    assert optimum.success, optimum
    delay = optimum.x
    for _ in range(5):
        angle = 2*np.pi*f*delay
        slope = np.sum(f*(-z.real*np.sin(angle) + z.imag*np.cos(angle)))
        curvature = -2*np.pi*np.sum(f*f*(z.real*np.cos(angle) + z.imag*np.sin(angle)))
        assert curvature < 0
        delay -= slope/curvature
    amplitude, predicted = model(delay)
    residual = z - predicted
    expected = dict(freq=f.tolist(), cross_real=z.real.tolist(), cross_imag=z.imag.tolist(),
                    model_real=predicted.real.tolist(), model_imag=predicted.imag.tolist(),
                    residual_real=residual.real.tolist(), residual_imag=residual.imag.tolist(),
                    delay=delay, amplitude=amplitude, relative_residual_power=residual_power(delay))
    for field, values in expected.items():
        np.testing.assert_allclose(recorded[field], values, rtol=2e-12, atol=1e-12)
    assert recorded["parent_result_id"] == parent
    stored = state.get_analysis_result("m82_delay_single")
    unit = stored["metadata"]["units"]["cross_real"]
    assert unit == "1 / Hz"
    assert recorded["metadata"]["units"] == stored["metadata"]["units"]
    assert all(stored["metadata"]["units"][field] == unit for field in expected if field.endswith(("_real", "_imag")))
    assert stored["provenance"]["input_source"]["result_id"] == parent
    assert not DelayService(state).run(request)["success"]
    return dict(params=params, unit=unit, **expected)


def test_rxte_cross_delay_view():
    captured = json.loads(CAPTURE.read_bytes())
    for field, expected in reference().items():
        if field in ("params", "unit"):
            assert captured[field] == expected
        else:
            np.testing.assert_allclose(captured[field], expected, rtol=2e-12, atol=1e-12)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-capture", action="store_true")
    if parser.parse_args().write_capture:
        CAPTURE.write_text(json.dumps(reference(), separators=(",", ":"), allow_nan=False) + "\n")
    else:
        test_rxte_cross_delay_view()
