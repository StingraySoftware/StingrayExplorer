"""Signed variance, missing errors and fractional rms in real PCA bands."""

from io import StringIO
import json

from astropy.table import Table
import pytest

from models.event_selection import NonSpectralEventSelection
from services.ecsv_header import EcsvTextWriter
from services.io_utility_service import _export_table_for_object
from services.project_service import decode, encode
from services.state_manager import StateManager
from services.varenergy_service import VarEnergyService
from tests.check_rxte_variance import compare, selection
from tests.mission_rxte import reference_events


@pytest.mark.parametrize("normalization", ["none", "fvar"])
def test_m82_excess_variance(normalization):
    state = StateManager()
    events = reference_events()
    state.add_event_data("m82", events)
    params = dict(
        event_list_name="m82", expected_dataset_id=state.get_event_identity("m82"),
        energy_min=1., energy_max=27., n_bands=2, bin_time=.125,
        normalization=normalization, output_name="m82_xs",
        selection=NonSpectralEventSelection(gti=selection(events).tolist()),
    )
    service = VarEnergyService(state)
    response = service.excess_variance_spectrum(**params)
    assert response["success"], response["message"]
    saved = state.get_analysis_result("m82_xs")
    assert not service.excess_variance_spectrum(**params)["success"]
    assert state.get_analysis_result("m82_xs") is saved
    restored = decode(json.loads(json.dumps(encode(saved), allow_nan=False)))
    assert restored == saved
    assert response["data"]["warnings"] == saved["warnings"]
    table = _export_table_for_object(restored, "analysis_result")
    stream = StringIO()
    table.write(EcsvTextWriter(stream), format="ascii.ecsv")
    compare(restored, Table.read(stream.getvalue(), format="ascii.ecsv"))
    assert not any("bands are returned as null" in w for w in saved["warnings"])
    if normalization == "none":
        assert any("negative" in w and "uncertainty" in w for w in saved["warnings"])
    else:
        assert saved["spectrum"][1] is None
        assert any("fractional rms" in w for w in saved["warnings"])
