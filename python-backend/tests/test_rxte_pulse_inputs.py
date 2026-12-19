"""Timing input checks on masked and unit-carrying M82 event columns."""

from astropy import units as u
from astropy.table import Column
from astropy.utils.masked import Masked
import numpy as np
import pytest

from services.project_service import decode, encode
from services.pulsar_math import prepare_pulsar_data
from services.pulsar_delays import _clock_digest
from services.pulsed_fraction import BandRequest, BandService
from services.state_manager import StateManager
from tests.mission_rxte import reference_events


@pytest.mark.parametrize("column", ["time", "gti"])
@pytest.mark.parametrize("path", ["capture", "fold", "correction"])
def test_hidden_clock_values(column, path):
    raw = reference_events()
    values = getattr(raw, column)
    setattr(raw, column, Masked(values, mask=values == values.flat[0]))
    assert np.ma.is_masked(getattr(raw, column))
    state = StateManager()
    state.add_event_data("m82", raw)
    with pytest.raises(ValueError, match="mask"):
        if path == "capture":
            state.capture_pulsar_source("m82", state.get_event_identity("m82"))
        elif path == "fold":
            prepare_pulsar_data(raw.time, raw.gti)
        else:
            _clock_digest(raw)


def measure(state, axis="energy"):
    return BandService(state).run(BandRequest(
        event_list_name="m82", expected_event_list_id=state.get_event_identity("m82"),
        frequency=1., nbin=8, axis=axis, output_name="profile",
        edges=[3., 10., 31.] if axis == "energy" else [0., 64., 256.],
    ))


@pytest.mark.parametrize("axis", ["energy", "pi"])
def test_missing_channels_never_enter_a_profile(axis):
    raw = reference_events()
    setattr(raw, axis, Masked(getattr(raw, axis), mask=raw.pi < 64))
    state = StateManager()
    state.add_event_data("m82", raw)
    response = measure(state, axis)
    assert not response["success"], response["data"]["photons"]
    assert "mask" in response["message"].lower()
    assert state.get_analysis_result("profile") is None


@pytest.mark.parametrize("kind", ["quantity", "column"])
def test_band_edges_remain_in_kev_after_project_round_trip(kind):
    raw = reference_events()
    kev = raw.energy.copy()
    measured = (kev * u.keV).to(u.eV)
    raw.energy = measured if kind == "quantity" else Column(measured, name="ENERGY")
    state = StateManager()
    state.add_event_data("m82", decode(encode(raw)))
    response = measure(state)
    assert response["success"], response["message"]
    data = response["data"]
    start, stop = raw.gti[0]
    direct = reference_events()
    for i, (lo, hi) in enumerate([(3, 10), (10, 31)]):
        selected = (kev >= lo) & (kev < hi) & (raw.time >= start) & (raw.time < stop)
        band = direct.filter_energy_range([lo, hi])
        np.testing.assert_array_equal(raw.time[selected], band.time[(band.time >= start) & (band.time < stop)])
        counts = np.bincount(np.floor((raw.time[selected] - start) % 1 * 8).astype(int), minlength=8)
        np.testing.assert_array_equal(data["profiles"][i], counts)
        assert data["photons"][i] == selected.sum()
    parent = state.get_analysis_result("profile")["provenance"]["input_source"]
    assert parent["energy_input_unit"] == "eV" and parent["energy_range_unit"] == "keV"
    np.testing.assert_allclose(parent["energy_range"], [kev.min(), kev.max()], rtol=1e-14)
    original = state.get_event_data("m82").energy
    assert original.unit == u.eV
    np.testing.assert_array_equal(original, measured.value if kind == "column" else measured)
