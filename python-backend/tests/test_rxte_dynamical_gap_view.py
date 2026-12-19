"""Measured M82 time gaps and explicitly unavailable FFT windows in legacy views."""

from contextlib import redirect_stdout
import json
import sys

import numpy as np
from stingray import DynamicalPowerspectrum

from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import SHA256, observed_window


def capture():
    intervals = ((0, 21), (26, 64))
    events = observed_window(intervals)
    state = StateManager()
    state.add_event_data("m82_gap", events)
    request = dict(
        event_list_name="m82_gap", expected_dataset_id=state.get_event_identity("m82_gap"),
        dt=1/128, segment_size=1/16, norm="leahy", output_name="m82_gap_spec",
    )
    result = SpectrumService(state).create_dynamical_power_spectrum(**request)
    assert result["success"], result["message"]
    stored = state.get_spectrum_data("m82_gap_spec")
    direct = DynamicalPowerspectrum(events.to_lc(1/128), segment_size=1/16, norm="leahy")
    blocks = np.vstack([
        np.diff(np.searchsorted(events.time, lo + np.arange(int((hi-lo)*128)+1)/128)).reshape(-1, 8)
        for lo, hi in intervals
    ])
    centres = np.concatenate([
        lo + (np.arange(int((hi-lo)*16))+.5)/16 for lo, hi in intervals
    ])
    keep = blocks.sum(axis=1) > 0
    assert len(keep) == 944 and keep.sum() == 834 and blocks.sum() == 2021
    measured = blocks[keep]
    powers = 2 * abs(np.fft.rfft(measured, axis=1)[:, 1:-1]) ** 2 / measured.sum(axis=1).mean()
    np.testing.assert_array_equal(stored.time, centres[keep])
    np.testing.assert_array_equal(stored.freq, [16., 32., 48.])
    np.testing.assert_allclose(stored.dyn_ps, powers.T, rtol=2e-12, atol=1e-13)
    np.testing.assert_allclose(stored.dyn_ps, direct.dyn_ps, rtol=2e-12, atol=1e-13)
    projection = result["data"]["display_projection"]
    assert projection["time_gap_count"] == 98
    assert len(projection["time_groups_crossing_gaps"]) == 38
    # A legacy, unprojected renderer may represent unavailable columns
    # with explicit nulls. Reconstruct that representation using only
    # actual empty observed windows, with no interpolated power values.
    full = np.full((3, len(keep)), np.nan)
    full[:, keep] = stored.dyn_ps
    assert np.count_nonzero(~np.isfinite(full)) == 330
    legacy = dict(result["data"])
    del legacy["display_projection"]
    legacy.update(time=centres.tolist(), freq=np.asarray(stored.freq, dtype=float).tolist(), shape=[3, len(keep)],
                  dyn_ps=[[float(x) if np.isfinite(x) else None for x in row] for row in full])
    return dict(observation_sha256=SHA256, intervals=intervals, request=request,
                legacy=legacy, warnings=result["warnings"])


def test_rxte_measured_gap_view_capture():
    capture()


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        record = capture()
    print(json.dumps(record, allow_nan=False, indent=2))
