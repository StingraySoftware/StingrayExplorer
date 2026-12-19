"""Reference bands with measured photons but no usable Fourier segment."""

import numpy as np
import pytest

from services.state_manager import StateManager
from services.varenergy_service import VarEnergyService
from tests.mission_rxte import load_observation


@pytest.mark.parametrize(
    "kind", ["lag", "variable_energy", "avg_covariance", "covariance"]
)
def test_reference_needs_a_pair_within_one_complete_segment(kind):
    state = StateManager()
    events = load_observation(state)
    single = kind == "covariance"
    lower = 112.8 if single else 106
    upper = 113 if single else 106.2
    times = events.time[(events.energy >= lower) & (events.energy < upper)]
    offset = times - events.gti[0, 0]
    inside = offset[(offset >= 0) & (times < events.gti[0, 1])]
    np.testing.assert_array_equal(np.floor(inside / 8), [9] if single else [1, 3, 4])
    params = dict(
        bin_time=0.1,
        freq_min=0.1,
        freq_max=1,
        ref_min=lower,
        ref_max=upper,
        energy_min=0.5,
        energy_max=10,
        n_bands=5,
        output_name="reference test",
    )
    if not single:
        params["segment_size"] = 8
    measure = getattr(VarEnergyService(state), kind + "_spectrum")
    result = measure("m82", **params)
    assert not result["success"]
    assert (
        "reference band" in result["message"] and "two photons" in result["message"]
    ), result["message"]
    assert not state.get_analysis_result()

    # With longer complete segments the same three photons include a pair.
    # For single-segment covariance widen the measured energy interval.
    if single:
        params["ref_min"] = 106
    else:
        params["segment_size"] = 24
    retry = measure("m82", **params)
    assert retry["success"], retry["message"]
    assert retry["stored_result"]["name"] == "reference test"


def test_full_reference_ignores_a_pair_in_the_incomplete_tail():
    state = StateManager()
    events = load_observation(state)
    start, stop = events.gti[0]
    offset = events.time - start
    use = (offset >= 96) & (events.time < stop)
    tail = events.apply_mask(use)
    tail.gti = events.gti.copy()
    assert len(tail.time) == 104
    state.add_event_data("tail", tail)
    settings = dict(
        bin_time=0.1, freq_min=0.1, freq_max=1, energy_min=0.5, energy_max=10, n_bands=5
    )
    svc = VarEnergyService(state)
    lag = svc.lag_spectrum("tail", segment_size=8, **settings)
    assert not lag["success"]
    assert "two photons" in lag["message"]
    # A 99 s segment includes the measured tail. No explicit reference band.
    longer = svc.lag_spectrum("tail", segment_size=99, **settings)
    assert longer["success"], longer["message"]
    assert any(value is not None for value in longer["data"]["spectrum"])
