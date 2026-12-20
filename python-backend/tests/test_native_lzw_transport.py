"""Portable actual measured RXTE/PCA LZW transport regression."""

import hashlib
from pathlib import Path
import shutil

import numpy as np

from services.data_service import DataService
from services.io_utility_service import IOUtilityService
from services.state_manager import StateManager
from tests.mission_rxte import OBSERVATION, SHA256, reference_events
from tests.mission_session import grant, grant_session as grant_session
from tests.test_mission_response import checked_bounds


COMPRESSED = Path(__file__).with_name("fixtures") / "rxte-m82-measured.evt.Z"
COMPRESSED_SHA256 = "f1cc3c6a0989b67cc1af0b1d3e4833a3904cad1029ccc8963d953fdad3d28d4a"


def test_actual_rxte_lzw_transport_has_native_full_and_partial_parity(tmp_path, grant_session):
    """Use a genuine lossless M82 transport even on hosts without UNIX compress."""
    grant_session.submit(_actual_rxte_lzw_transport, tmp_path).result(timeout=90)


def _actual_rxte_lzw_transport(tmp_path):
    assert hashlib.sha256(OBSERVATION.read_bytes()).hexdigest() == SHA256
    assert hashlib.sha256(COMPRESSED.read_bytes()).hexdigest() == COMPRESSED_SHA256
    source = tmp_path / "measured.evt.Z"
    disguised = tmp_path / "disguised.evt"
    shutil.copyfile(COMPRESSED, source)
    shutil.copyfile(COMPRESSED, disguised)
    reference = reference_events()
    state = StateManager()
    service = DataService(state)
    for path, name in ((source, "full"), (disguised, "disguised")):
        result = service.load_event_list(
            file_path=str(path), file_grant=grant(path, "read"), name=name, fmt="ogip"
        )
        assert result["success"], result.get("message")
        actual = state.get_event_data(name)
        np.testing.assert_array_equal(actual.time, reference.time)
        np.testing.assert_array_equal(actual.pi, reference.pi)
        np.testing.assert_array_equal(actual.gti, reference.gti)
    result = service.load_event_list_by_event_count(
        file_path=str(source), file_grant=grant(source, "read"),
        name="partial", start_index=123, count=478,
    )
    assert result["success"], result.get("message")
    partial = state.get_event_data("partial")
    np.testing.assert_array_equal(partial.time, reference.time[123:601])
    np.testing.assert_array_equal(partial.pi, reference.pi[123:601])
    np.testing.assert_array_equal(partial.gti, reference.gti)


MEASURED_RMF = Path(__file__).with_name("fixtures") / "nustar-fpma-det3-measured-ebounds.rmf.Z"
MEASURED_RMF_SHA256 = "6322ed9afde714c0762592e8657238be95d3d6b0dcffa8d54adcf2d9c117ff5c"


def test_actual_nustar_lzw_response_calibration_parity(tmp_path, grant_session):
    """Use all measured NuSTAR EBOUNDS rows without requiring a local encoder."""
    grant_session.submit(_actual_nustar_lzw_response, tmp_path).result(timeout=90)


def _actual_nustar_lzw_response(tmp_path):
    assert hashlib.sha256(MEASURED_RMF.read_bytes()).hexdigest() == MEASURED_RMF_SHA256
    path = tmp_path / "actual-nustar-response.rmf.Z"
    shutil.copyfile(MEASURED_RMF, path)
    channels, lower, upper = checked_bounds()
    service = IOUtilityService(StateManager())
    file_result = service.inspect_file(str(path), grant(path, "read"))
    assert file_result["success"], file_result.get("message")
    assert file_result["data"]["provenance"]["parameters"]["compressed_input"]
    response = service.inspect_rmf(str(path), grant(path, "read"), channel=64)
    assert response["success"], response.get("message")
    assert response["data"]["channel_count"] == len(channels) == 4096
    assert response["data"]["match_count"] == 1 and response["data"]["energy_unit"] == "keV"
    converted = service.convert_pi_values(channels.tolist(), str(path), grant(path, "read"))
    assert converted["success"], converted.get("message")
    rows = converted["data"]["rows"]
    np.testing.assert_array_equal([row["pi"] for row in rows], channels)
    expected = (lower.astype(np.float64) + upper.astype(np.float64)) / 2
    np.testing.assert_array_equal([row["energy"] for row in rows], expected)
