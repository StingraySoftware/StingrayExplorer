"""Measured columns must not replace the Stingray event clock."""

from astropy.io import fits
import numpy as np

from services.data_service import DataService
from services.state_manager import StateManager
from tests.mission_rxte import OBSERVATION, reference_events
from tests.mission_session import grant, grant_session as grant_session


def _check_full_columns():
    raw = reference_events()
    columns = ["TIME", "ANODEID"]
    state = StateManager()
    result = DataService(state).load_event_list(
        str(OBSERVATION), "m82", additional_columns=columns,
        file_grant=grant(OBSERVATION, "read"),
    )
    assert result["success"], result["message"]
    observed = state.get_event_data("m82")
    direct = reference_events(additional_columns=["ANODEID"])
    with fits.open(OBSERVATION) as hdus:
        hdu = hdus["XTE_SE"]
        centered = hdu.data["TIME"] + (0.5 - hdu.header["TIMEPIXR"]) * hdu.header["TIMEDEL"]
        np.testing.assert_array_equal(observed.time, centered)
        np.testing.assert_array_equal(observed.anodeid, hdu.data["ANODEID"])
    np.testing.assert_array_equal(observed.gti, raw.gti)
    for field in ("time", "pi", "energy", "anodeid", "detector_id"):
        np.testing.assert_array_equal(getattr(observed, field), getattr(direct, field))
    assert columns == ["TIME", "ANODEID"]
    assert observed.anodeid.flags.owndata
    preview = DataService(state).get_event_list_full_preview("m82")
    assert preview["success"], preview["message"]
    assert preview["data"]["additional_columns"] == ["anodeid"]


def test_rxte_additional_time_keeps_centered_photons(grant_session):
    grant_session.submit(_check_full_columns).result()
