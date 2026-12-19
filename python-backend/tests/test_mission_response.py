"""Real NuSTAR FPMA response and unrelated RXTE observation safety checks."""

from hashlib import sha256
from importlib.metadata import distribution
from pathlib import Path

from astropy.io import fits
import numpy as np
import pytest
from stingray.io import pi_to_energy, read_rmf

from services.data_service import DataService
from services.io_utility_service import IOUtilityService
from services.state_manager import StateManager
from tests.mission_rxte import OBSERVATION, reference_events
from tests.mission_session import grant, grant_session as grant_session


RESPONSE = Path(distribution("stingray").locate_file("stingray/tests/data/test.rmf"))
DIGEST = "76856fbd8687d1e467fda8c4786ba879b68a1429ffa5bbe8a3bb6054f00c9088"


def checked_bounds():
    assert sha256(RESPONSE.read_bytes()).hexdigest() == DIGEST
    with fits.open(RESPONSE) as hdus:
        for hdu in hdus:
            assert hdu.verify_checksum() == hdu.verify_datasum() == 1
        bounds = hdus["EBOUNDS"]
        assert bounds.header["TELESCOP"] == "NuSTAR"
        assert bounds.header["INSTRUME"] == "FPMA"
        assert bounds.header["DETNAM"] == "DET3"
        assert bounds.header["FILENAME"] == "nuAdet3_20100101v002.rmf"
        assert bounds.header["CHANTYPE"] == "PI"
        assert bounds.columns["E_MIN"].unit == bounds.columns["E_MAX"].unit == "keV"
        return tuple(bounds.data[key].copy() for key in ("CHANNEL", "E_MIN", "E_MAX"))


def _check_response():
    channels, lower, upper = checked_bounds()
    for actual, expected in zip(
        read_rmf(str(RESPONSE)), (channels, lower, upper), strict=True
    ):
        np.testing.assert_array_equal(actual, expected)
    service = IOUtilityService(StateManager())
    inspection = service.inspect_rmf(str(RESPONSE), grant(RESPONSE, "read"), channel=64)
    assert inspection["success"], inspection["message"]
    data = inspection["data"]
    assert data["channel_count"] == 4096 and data["match_count"] == 1
    assert data["energy_unit"] == "keV"
    result = service.convert_pi_values(
        channels.tolist(), str(RESPONSE), grant(RESPONSE, "read")
    )
    assert result["success"], result["message"]
    rows = result["data"]["rows"]
    np.testing.assert_array_equal([row["pi"] for row in rows], channels)
    energy = np.asarray([row["energy"] for row in rows])
    independent = (lower.astype(np.float64) + upper.astype(np.float64)) / 2
    np.testing.assert_array_equal(energy, independent)
    assert (
        data["preview_rows"][0]["energy_midpoint"] == independent[channels == 64].item()
    )
    # Stingray adds the two float32 bounds before division. Allow one
    # float32 rounding step, while checking the float64 midpoint exactly.
    direct = pi_to_energy(channels, str(RESPONSE))
    np.testing.assert_allclose(
        energy, direct, rtol=np.finfo(np.float32).eps / 2, atol=0
    )
    assert data["response_identity"] == {
        "mission": "NuSTAR",
        "instrument": "FPMA",
        "detector": "DET3",
        "channel_type": "PI",
    }
    assert (
        result["data"]["provenance"]["parameters"]["response_identity"]
        == data["response_identity"]
    )


def test_nustar_channel_lookup_and_independent_midpoints(grant_session):
    grant_session.submit(_check_response).result()


def _reject_mission_mismatch(route, root):
    checked_bounds()
    raw = reference_events()
    state = StateManager()
    data = DataService(state)
    io = IOUtilityService(state)
    state.add_event_data("m82", raw)
    original_energy = raw.energy.copy()
    before = state.event_catalog()[1]
    if route == "utility":
        result = io.convert_event_list(
            "m82",
            str(RESPONSE),
            grant(RESPONSE, "read"),
            "invalid",
            state.get_event_identity("m82"),
        )
    else:
        source = OBSERVATION
        if route in ("ecsv", "hdf5"):
            source = root / ("m82." + route)
            exported = io.export_object(
                "event_list",
                "m82",
                route,
                str(source),
                grant(source, "write"),
                expected_result_id=state.get_event_identity("m82"),
            )
            assert exported["success"], exported["message"]
        result = data.load_event_list(
            str(source),
            "invalid",
            file_grant=grant(source, "read"),
            rmf_file=str(RESPONSE),
            rmf_grant=grant(RESPONSE, "read"),
        )
    assert not result["success"], result["message"]
    assert "mission" in result["message"].lower(), result["message"]
    assert str(RESPONSE) not in str(result)
    assert state.event_catalog()[1] == before
    np.testing.assert_array_equal(state.get_event_data("m82").energy, original_energy)


@pytest.mark.parametrize("route", ["utility", "fits", "ecsv", "hdf5"])
def test_nustar_response_cannot_calibrate_rxte(tmp_path, grant_session, route):
    if route == "hdf5":
        pytest.importorskip("h5py")
    grant_session.submit(_reject_mission_mismatch, route, tmp_path).result()
