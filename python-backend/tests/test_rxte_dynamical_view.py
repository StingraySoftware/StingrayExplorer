"""Measured RXTE M82 dynamical renderer input and independent Fourier check."""

from contextlib import redirect_stdout
import json
import sys

import numpy as np
from stingray import DynamicalPowerspectrum

from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import SHA256, load_observation, reference_events


def capture():
    state = StateManager()
    load_observation(state)
    request = dict(
        event_list_name="m82",
        expected_dataset_id=state.get_event_identity("m82"),
        dt=.06250001,
        segment_size=8.01,
        norm="leahy",
        output_name="m82_dynamic",
    )
    result = SpectrumService(state).create_dynamical_power_spectrum(**request)
    assert result["success"], result["message"]
    stored = state.get_spectrum_data(request["output_name"])
    events = reference_events()
    direct = DynamicalPowerspectrum(events.to_lc(1 / 16), segment_size=8, norm="leahy")
    times = events.time - events.gti[0, 0]
    blocks = np.diff(np.searchsorted(times, np.arange(1537) / 16)).reshape(12, 128)
    assert blocks.sum() == 3311
    expected = 2 * abs(np.fft.rfft(blocks, axis=1)[:, 1:-1]) ** 2 / blocks.sum(axis=1).mean()
    np.testing.assert_array_equal(stored.freq, np.arange(1, 64) / 8)
    np.testing.assert_array_equal(stored.time, direct.time)
    np.testing.assert_array_equal(stored.freq, direct.freq)
    np.testing.assert_allclose(stored.dyn_ps, direct.dyn_ps, rtol=2e-12, atol=1e-13)
    np.testing.assert_allclose(stored.dyn_ps, expected.T, rtol=2e-12, atol=1e-13)
    np.testing.assert_array_equal(result["data"]["dyn_ps"], stored.dyn_ps)
    assert sum("time resolution" in w for w in result["warnings"]) == 1
    assert sum("FFT segments use" in w for w in result["warnings"]) == 1
    return dict(observation_sha256=SHA256, request=request, data=result["data"],
                warnings=result["warnings"])


def test_rxte_dynamical_renderer_capture():
    capture()


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        record = capture()
    print(json.dumps(record, allow_nan=False, indent=2))
