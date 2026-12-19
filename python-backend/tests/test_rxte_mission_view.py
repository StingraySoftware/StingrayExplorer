"""Verify the mission conversion renderer reference against measured PCA channels."""

import json
from pathlib import Path

import numpy as np
from astropy.io import fits
from stingray.mission_support import get_rough_conversion_function

from services.mission_io_service import MissionIOService
from services.state_manager import StateManager
from tests.mission_rxte import OBSERVATION, load_observation, reference_events


def test_mission_renderer_reference_is_the_measured_rxte_conversion():
    capture = json.loads(
        (Path(__file__).parents[2] / "src/test/rxteMissionIO.json").read_bytes()
    )
    raw = reference_events()
    with fits.open(OBSERVATION) as hdus:
        header = hdus["XTE_SE"].header
        start = header["TSTART"] + header["TIMEZERO"] + (
            0.5 - header["TIMEPIXR"]
        ) * header["TIMEDEL"]
        epoch = header["MJDREFI"] + header["MJDREFF"] + start / 86400
    expected = get_rough_conversion_function("XTE", "PCA", epoch)(
        raw.pi, detector_id=raw.detector_id
    )
    assert capture["epoch"] == epoch
    assert capture["count"] == len(raw.time) == 3518
    assert capture["detector"] == 2
    np.testing.assert_array_equal(raw.pi[:500], capture["pi"])
    np.testing.assert_array_equal(expected[:500], capture["energy"])

    state = StateManager()
    original = load_observation(state)
    identity = state.get_event_identity("m82")
    response = MissionIOService(state).convert_pi_to_energy(
        event_list_name="m82", expected_dataset_id=identity, save_as="m82-rough",
    )
    assert response["success"], response["message"]
    data = response["data"]
    assert data["count"] == len(raw.time) and data["preview_truncated"]
    assert data["dependencies"]["epoch_mjd"]["value"] == epoch
    for key, values in (("pi", raw.pi), ("energy_kev", expected)):
        np.testing.assert_array_equal([row[key] for row in data["rows"]], values[:500])
    derived = state.get_event_data("m82-rough")
    np.testing.assert_array_equal(derived.energy, expected)
    np.testing.assert_array_equal(derived.time, original.time)
    np.testing.assert_array_equal(derived.gti, original.gti)
    assert derived.event_lineage["parents"][0]["dataset_id"] == identity
