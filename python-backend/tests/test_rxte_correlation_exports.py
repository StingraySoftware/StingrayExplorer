"""Verify stored RXTE lag and correlation units in native exports."""

import json

import numpy as np
import pytest
from astropy import units as u
from astropy.table import Table

from models.event_selection import EventSelection
from services.correlation_service import CorrelationService
from services.io_utility_service import IOUtilityService
from services.state_manager import StateManager
from tests.mission_rxte import load_observation
from tests.mission_session import grant_session as grant_session
from tests.test_verified_table import export


@pytest.mark.parametrize("kind", ["cross", "auto", "variance"])
def test_correlation_units(grant_session, tmp_path, kind):
    grant_session.submit(_export_selected, tmp_path, kind).result(timeout=60)


def _export_selected(directory, kind):
    state = StateManager()
    load_observation(state)
    svc = CorrelationService(state)
    tool = IOUtilityService(state)
    if kind == "cross":
        result = svc.cross_correlation(
            "m82", "m82", 24, mode="full", selection_1=EventSelection(pi_range=(25, 26)),
            selection_2=EventSelection(pi_range=(26, 27)), output_name=kind,
        )
        assert result["data"]["time_shift"] is None
    else:
        result = svc.auto_correlation(
            "m82", 32, norm="variance" if kind == "variance" else "none",
            selection=EventSelection(pi_range=(0, 64)), output_name=kind,
        )
    assert result["success"], result
    identity = result["stored_result"]["result_id"]
    expected = u.one if kind == "variance" else u.ct**2
    for fmt in ("json", "ecsv", "fits"):
        destination = directory / f"{kind}.{fmt}"
        receipt = export(tool, kind, destination, identity)
        assert receipt["success"], receipt["message"]
        if fmt == "json":
            document = json.loads(destination.read_bytes())
            assert document["column_units"] == {"time_lags": "s", "corr": str(expected)}
            assert document["metadata"]["provenance"]["result_id"] == identity
            assert document["metadata"]["time_shift"] == result["data"]["time_shift"]
            assert document["metadata"]["warnings"] == result["data"]["warnings"]
            columns = document["columns"]
        else:
            columns = Table.read(destination)
            assert columns["time_lags"].unit == u.s
            # A blank dimensionless FITS unit may read as absent.
            unit = columns["corr"].unit
            assert (unit if unit is not None else u.one) == expected
        for key in ("time_lags", "corr"):
            np.testing.assert_array_equal(columns[key], result["data"][key])
