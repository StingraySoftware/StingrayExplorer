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
        event_list_name="m82",
        expected_dataset_id=state.get_event_identity("m82"),
        energy_min=1.0,
        energy_max=27.0,
        n_bands=2,
        bin_time=0.125,
        normalization=normalization,
        output_name="m82_xs",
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


@pytest.mark.parametrize("normalization", ["none", "fvar"])
@pytest.mark.parametrize("duration", [60.0, 100.0, "gap"])
def test_insufficient_exposed_samples_do_not_publish(duration, normalization):
    events = reference_events()
    state = StateManager()
    state.add_event_data("m82", events)
    start = events.gti[0, 0]
    selection = None
    if duration == "gap":
        # One complete 1 s bin and two partial bins on the same clock.
        selection = NonSpectralEventSelection(
            gti=[[start, start + 1.25], [start + 2.25, start + 3.0]]
        )
        duration = 1.0
    response = VarEnergyService(state).excess_variance_spectrum(
        "m82",
        bin_time=duration,
        energy_min=0.5,
        energy_max=10,
        n_bands=5,
        normalization=normalization,
        selection=selection,
        output_name="short",
    )
    assert not response["success"]
    assert "two" in response["message"] and "bins" in response["message"]
    assert state.get_analysis_result("short") is None


def test_two_complete_m82_bins_still_measure_signed_variance():
    import numpy as np
    from stingray.utils import excess_variance

    events = reference_events()
    state = StateManager()
    state.add_event_data("m82", events)
    result = VarEnergyService(state).excess_variance_spectrum(
        "m82",
        bin_time=49.5,
        energy_min=0.5,
        energy_max=10,
        n_bands=5,
        normalization="none",
    )
    assert result["success"], result["message"]
    bands = np.linspace(0.5, 10, 6)
    edges = events.gti[0, 0] + np.array([0, 49.5, 99])
    for i, (low, high) in enumerate(zip(bands[:-1], bands[1:], strict=True)):
        band = events.filter_energy_range([low, high])
        curve = band.to_lc(dt=49.5)
        counts = np.diff(np.searchsorted(band.time, edges))
        np.testing.assert_array_equal(curve.counts, counts)
        expected = excess_variance(curve, "none")[0]
        independent = ((counts[1] - counts[0]) / 2) ** 2 - np.mean(curve.counts_err**2)
        assert result["data"]["spectrum"][i] == pytest.approx(expected, rel=1e-13)
        assert expected == pytest.approx(independent, rel=1e-13)
