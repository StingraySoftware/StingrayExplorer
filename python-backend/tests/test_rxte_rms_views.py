"""Check RMS spectra and all-null advice against the measured RXTE observation."""

import numpy as np
import pytest

from services.state_manager import StateManager
from services.varenergy_service import VarEnergyService
from tests.mission_rxte import load_observation


@pytest.mark.parametrize("kind", ["rms", "lag", "covariance", "avg_covariance"])
def test_empty_energy_range_explains_the_selected_measurement(kind):
    state = StateManager()
    events = load_observation(state)
    top = float(np.ceil(events.energy.max()))
    assert not (events.energy >= top).any()
    settings = dict(
        bin_time=0.1,
        freq_min=0.1,
        freq_max=1,
        energy_min=top,
        energy_max=top + 10,
        n_bands=5,
    )
    if kind != "covariance":
        settings["segment_size"] = 8
    response = getattr(VarEnergyService(state), kind + "_spectrum")("m82", **settings)
    assert response["success"], response["message"]
    data = response["data"]
    assert data["spectrum"] == data["spectrum_error"] == [None] * 5
    (warning,) = [line for line in data["warnings"] if "could not be computed" in line]
    assert "photon" in warning.lower()
    if kind == "rms":
        assert "reference band" not in warning
    if kind == "covariance":
        assert "segment_size" not in warning
    if kind == "lag":
        assert "Poisson noise floor" not in warning
