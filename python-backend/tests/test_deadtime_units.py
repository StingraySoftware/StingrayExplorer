"""Dead-time spectral units on the measured Crab counter selections."""

import json

from astropy import units as u
from astropy.table import Table
import numpy as np
import pytest

from services.deadtime_service import DeadtimeService
from services.io_utility_service import IOUtilityService
from services.state_manager import StateManager
from tests.mission_astrosat import detector_pair
from tests.mission_session import grant_session as grant_session
from tests.test_verified_table import export


@pytest.mark.parametrize("kind", ["model", "frac", "abs", "none", "leahy"])
def test_deadtime_units_survive_export(grant_session, tmp_path, kind):
    grant_session.submit(_export_deadtime, tmp_path, kind).result(timeout=60)


def _export_deadtime(directory, kind):
    state = StateManager()
    a, b = detector_pair()
    state.add_event_data("one", a)
    state.add_event_data("two", b)
    service = DeadtimeService(state)
    dt = float(20 * a.dt)
    if kind == "model":
        result = service.calculate_pds_correction(
            "two", dt, 24 * dt, float(4 * a.dt), limit_k=12, output_name=kind
        )
        fields = (
            "power_model", "power_uncorrected", "power_corrected",
            "power_uncorrected_err", "power_corrected_err",
        )
        unit = u.one
    else:
        result = service.calculate_fad_correction(
            "one", "two", dt, 24 * dt, smoothing_length=3, norm=kind, output_name=kind
        )
        fields = ("pds1", "pds2", "ptot", "cs", "cs_real")
        unit = {"frac": 1 / u.Hz, "abs": (u.ct / u.s) ** 2 / u.Hz,
                "none": u.ct**2, "leahy": u.one}[kind]
    assert result["success"], result["message"]
    expected = {"freq": u.Hz, **dict.fromkeys(fields, u.Unit(unit))}
    identity = result["stored_result"]["result_id"]
    tool = IOUtilityService(state)
    for fmt in ("json", "ecsv", "fits"):
        destination = directory / f"{kind}.{fmt}"
        receipt = export(tool, kind, destination, identity)
        assert receipt["success"], receipt["message"]
        if fmt == "json":
            document = json.loads(destination.read_bytes())
            assert document["metadata"]["provenance"]["result_id"] == identity
            assert document["column_units"] == {k: str(v) for k, v in expected.items()}
            columns = document["columns"]
        else:
            columns = Table.read(destination)
            for field, required in expected.items():
                actual = columns[field].unit
                assert (u.one if actual is None else actual) == required
        for field in expected:
            np.testing.assert_array_equal(columns[field], result["data"][field])
    assert state.get_analysis_result(kind)["metadata"]["units"] == {
        k: str(v) for k, v in expected.items()
    }
