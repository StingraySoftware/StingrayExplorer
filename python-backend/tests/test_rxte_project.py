"""A mission reader may attach a FITS processing function to decoded events."""

import json
import numpy as np
import pytest

from services.project_service import encode, decode
from services.state_manager import StateManager
from tests.mission_rxte import load_observation, reference_events


def test_rxte_project_contains_only_decoded_science():
    state = StateManager()
    events = load_observation(state)
    reference = reference_events()
    processing = getattr(events, "_mission_specific_processing", None)
    payload = json.dumps(encode(events), allow_nan=False)
    assert "rxte_pca_event_file_interpretation" not in payload
    restored = decode(json.loads(payload))
    assert getattr(events, "_mission_specific_processing", None) is processing
    for key in (
        "time",
        "gti",
        "pi",
        "energy",
        "detector_id",
        "mjdref",
        "dt",
        "timesys",
        "timeref",
        "ephem",
        "mission",
        "instr",
    ):
        np.testing.assert_array_equal(getattr(restored, key), getattr(reference, key))
    for key in ("header", "energy_origin", "timezero", "mode"):
        assert getattr(restored, key) == getattr(events, key)
    np.testing.assert_array_equal(
        restored.to_lc(dt=0.125).counts, reference.to_lc(dt=0.125).counts
    )


def test_codec_still_rejects_functions_outside_reader_context():
    events = load_observation(StateManager())
    processor = getattr(events, "_mission_specific_processing", None)
    if processor is not None:
        with pytest.raises(ValueError, match="Unsupported project value"):
            encode(processor)
    with pytest.raises(ValueError, match="Unsupported project value"):
        encode(events.to_lc)
