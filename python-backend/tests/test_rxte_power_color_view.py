"""Measured renderer capture for the RXTE M82 Power Colors page."""

from contextlib import redirect_stdout
import json
import sys

from models.event_selection import EventSelection
from services.state_manager import StateManager
from services.timing_service import TimingService
from tests.check_rxte_power_colors import BANDS, DT, DURATION, compare
from tests.mission_rxte import SHA256, load_observation, reference_events


def capture():
    state = StateManager()
    load_observation(state)
    request = dict(
        event_list_name="m82",
        expected_dataset_id=state.get_event_identity("m82"),
        dt=DT,
        segment_size=DURATION,
        freq_ranges=BANDS,
        output_name="M82 colours",
    )
    selection = EventSelection(pi_range=(0, 64))
    result = TimingService(state).calculate_power_colors(**request, selection=selection)
    assert result["success"], result["message"]
    raw = reference_events()
    events = raw.apply_mask((raw.pi >= 0) & (raw.pi < 64), inplace=False)
    compare(result["data"], events)
    request["selection"] = dict(pi_range=[0, 64])
    return dict(observation_sha256=SHA256, request=request, data=result["data"],
                warnings=result["warnings"])


def test_measured_power_color_renderer_capture():
    capture()


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        record = capture()
    print(json.dumps(record, allow_nan=False, indent=2))
