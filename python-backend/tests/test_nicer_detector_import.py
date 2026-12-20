"""Preserve detector IDs and chosen photons from the original NICER FITS file."""

import numpy as np
import pytest
from astropy.io import fits

from models.event_selection import EventSelection
from services.data_service import DataService
from services.state_manager import StateManager
from tests.mission_nicer import OBSERVATION, checked_observation
from tests.mission_session import grant, grant_session as grant_session
from tests.test_fits_snapshot_lifetime import assert_released_snapshot


@pytest.mark.parametrize("selection", ["full", "rows", "time"])
@pytest.mark.parametrize("explicit_column", [False, True])
def test_nicer_detector_column_is_available_to_selection(grant_session, selection, explicit_column):
    grant_session.submit(_load_nicer, selection, explicit_column).result(timeout=60)


def _load_nicer(selection, explicit_column):
    times, channels, detectors, gtis = checked_observation()
    state = StateManager()
    service = DataService(state)
    options = dict(
        file_path=str(OBSERVATION), file_grant=grant(OBSERVATION, "read"),
        name="nicer", additional_columns=["DET_ID"] if explicit_column else None,
    )
    if selection == "full":
        rows = slice(None)
        result = service.load_event_list(**options)
    elif selection == "rows":
        rows = slice(123, 601)
        result = service.load_event_list_by_event_count(
            **options, start_index=123, count=478,
        )
    else:
        lower = float(gtis[0, 0] + 1)
        upper = float(gtis[0, 0] + 20)
        rows = (times >= lower) & (times < upper)
        result = service.load_event_list_by_time_range(
            **options, start_time=lower, end_time=upper, time_origin="absolute",
        )
    assert result["success"], result["message"]
    stored = state.get_event_data("nicer")
    np.testing.assert_array_equal(stored.time, times[rows])
    np.testing.assert_array_equal(stored.pi, channels[rows])
    np.testing.assert_array_equal(stored.detector_id, detectors[rows])
    np.testing.assert_allclose(stored.energy, channels[rows] / 100, rtol=2e-15)
    if explicit_column:
        np.testing.assert_array_equal(stored.det_id, detectors[rows])
    if selection == "full" or selection == "rows":
        np.testing.assert_array_equal(stored.gti, gtis)
    else:
        np.testing.assert_array_equal(stored.gti, [[lower, upper]])

    detector = int(stored.detector_id[0])
    measured = detectors[rows] == detector
    identity = state.get_event_identity("nicer")
    selected, selected_id = state.copy_event_data_with_identity(
        "nicer", EventSelection(detector_ids=[detector]), expected_dataset_id=identity
    )
    assert selected_id == identity
    # Event selection applies the original GTIs as well as detector IDs.
    accepted = np.zeros(len(stored.time), dtype=bool)
    for start, stop in stored.gti:
        accepted |= (stored.time >= start) & (stored.time < stop)
    np.testing.assert_array_equal(selected.time, stored.time[measured & accepted])
    np.testing.assert_array_equal(selected.detector_id, detectors[rows][measured & accepted])


@pytest.mark.parametrize("selection", ["full", "rows"])
def test_nicer_missing_detector_refuses_publication(grant_session, tmp_path, selection):
    grant_session.submit(_missing_detector, tmp_path, selection).result(timeout=60)


def _missing_detector(directory, selection):
    checked_observation()
    path = directory / "missing-detector.evt"
    with fits.open(OBSERVATION) as hdus:
        events = hdus["EVENTS"]
        column = events.columns.names.index("DET_ID") + 1
        events.header[f"TNULL{column}"] = 255
        events.data["DET_ID"][0] = 255
        hdus.writeto(path, checksum=True)
    state = StateManager()
    service = DataService(state)
    options = dict(file_path=str(path), file_grant=grant(path, "read"), name="invalid")
    with assert_released_snapshot():
        if selection == "full":
            result = service.load_event_list(**options)
        else:
            result = service.load_event_list_by_event_count(**options, start_index=0, count=17)
    assert not result["success"]
    assert result["error"] == "invalid_event_table"
    assert "missing detector ID" in result["message"]
    assert state.get_event_data("invalid") is None
