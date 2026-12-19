"""RXTE PCA GTI endpoints in colour diagrams and hardness-intensity results."""

import numpy as np
import pytest

from models.event_selection import NonSpectralEventSelection
from services.color_service import ColorService
from services.scientific_compatibility import time_segmented_events
from services.state_manager import StateManager
from tests.mission_rxte import load_observation, reference_events


@pytest.mark.parametrize("tail", [0, 3])
def test_colour_exposure_excludes_unobserved_tick(tail):
    state = StateManager()
    load_observation(state)
    events = reference_events()
    t = events.gti[0, 0]
    gtis = t + np.array([[0, 8 - events.dt], [16, 24 + tail]], dtype=np.longdouble)
    observed = np.logical_or.reduce([
        (events.time >= lo) & (events.time < hi) for lo, hi in gtis
    ])
    selected = events.apply_mask(observed)
    selected.gti = gtis
    segmented = time_segmented_events(selected)
    soft, hard, total = [0.5, 6], [6, 80], [0.5, 80]
    start, stop, colour, errors = segmented.get_color_evolution([soft, hard], segment_size=8)
    _, _, rates, noise = segmented.get_intensity_evolution(total, segment_size=8)
    result = ColorService(state).color_evolution(
        "m82", soft, hard, total, segment_size=8, output_name="colours",
        selection=NonSpectralEventSelection(gti=gtis.tolist()),
    )
    assert result["success"], result["message"]
    data = result["data"]
    for field, measured in (
        ("start", start), ("stop", stop), ("color1", colour), ("color1_error", errors),
        ("intensity", rates), ("intensity_error", noise),
    ):
        np.testing.assert_array_equal(data[field], measured)
    assert len(start) == 2
    for i, lo in enumerate(start):
        energy = selected.energy[(selected.time >= lo) & (selected.time < lo + 8)]
        a = np.count_nonzero((energy >= 0.5) & (energy < 6))
        b = np.count_nonzero((energy >= 6) & (energy < 80))
        assert rates[i] == (a + b) / 8
        assert noise[i] == np.sqrt(a + b) / 8
        assert colour[i] == b / a
        assert errors[i] == pytest.approx((b / a) * (1 / np.sqrt(a) + 1 / np.sqrt(b)), rel=2e-15)
    for record in (data, state.get_analysis_result("colours")):
        assert record["exposure_total"] == 16 + tail - events.dt
        assert record["exposure_used"] == 16 - events.dt
        assert any("tolerance" in note and "intensity" in note for note in record["warnings"])
