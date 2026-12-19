"""Use real NuSTAR detector coordinates instead of a generic detector default."""

import numpy as np
import pytest
from astropy.io import fits

from services.data_service import DataService
from services.state_manager import StateManager
from tests.mission_nustar import observation_path, reference_events
from tests.mission_session import grant, grant_session as grant_session


@pytest.mark.parametrize("selection", ["full", "rows", "time"])
def test_nustar_detector_ids_follow_selected_photons(grant_session, selection):
    path = observation_path("A")
    grant_session.submit(_load_nustar, path, selection).result(timeout=60)


def _load_nustar(path, selection):
    raw = reference_events("A")
    with fits.open(path) as hdus:
        detectors = hdus["EVENTS"].data["DET_ID"].copy()
    np.testing.assert_array_equal(np.bincount(detectors), [26376, 7073, 6679, 7282])
    state = StateManager()
    service = DataService(state)
    options = dict(file_path=str(path), file_grant=grant(path, "read"), name="magnetar")
    if selection == "full":
        rows = slice(None)
        result = service.load_event_list(**options)
    elif selection == "rows":
        rows = slice(123, 601)
        result = service.load_event_list_by_event_count(
            **options, start_index=123, count=478, additional_columns=["DET_ID"],
        )
    else:
        lower = float(raw.gti[0, 0] + 1)
        upper = float(raw.gti[0, 0] + 20)
        rows = (raw.time >= lower) & (raw.time < upper)
        result = service.load_event_list_by_time_range(
            **options, start_time=lower, end_time=upper, time_origin="absolute",
        )
    assert result["success"], result["message"]
    stored = state.get_event_data("magnetar")
    for key in ("time", "pi", "energy"):
        np.testing.assert_array_equal(getattr(stored, key), getattr(raw, key)[rows])
    np.testing.assert_array_equal(stored.detector_id, detectors[rows])
    if selection == "rows":
        np.testing.assert_array_equal(stored.det_id, detectors[rows])
    if selection in ("full", "rows"):
        np.testing.assert_array_equal(stored.gti, raw.gti)
    else:
        np.testing.assert_array_equal(stored.gti, [[lower, upper]])
