"""Complete-bin selection on actual RXTE PCA time grids."""

import numpy as np
import pytest

from services.lightcurve_service import LightcurveService
from services.state_manager import StateManager
from tests.mission_rxte import reference_events


@pytest.mark.parametrize("case", ["native", "empty", "exact", "binary"])
def test_complete_bin_exposure(case):
    events = reference_events()
    dt = events.dt
    start = events.time[100]
    events.gti = np.array([[start, start + 0.125]])
    if case == "native":
        # The first photon is outside the selection by four representable
        # timestamp steps. Neither of the two outer bins is fully exposed.
        cut = dt / 4
        requested = [[start + cut, start + 0.125 - cut]]
        first, past = 1, 131071
    elif case == "binary":
        dt = 1 / 128
        cut = 2**-24  # one binary64 step at the M82 epoch
        requested = [[start + cut, start + 0.125 - cut]]
        first, past = 1, 15
    elif case == "empty":
        dt = 1 / 128
        # Multiple short GTIs containing no complete bins precede the
        # first fully observed bin. Its photon must still be retained.
        requested = start + dt * np.array([[0, 0.25], [0.375, 0.5], [0.75, 0.875], [1, 16]])
        first, past = 1, 16
    else:
        requested = events.gti.copy()
        first, past = 0, 131072
    state = StateManager()
    state.add_event_data("m82", events)
    original = events.gti.copy()
    result = LightcurveService(state).create_lightcurve_from_event_list(
        "m82", dt, "selected", gti=np.asarray(requested).tolist()
    )
    assert result["success"], result["message"]
    np.testing.assert_array_equal(events.gti, original)
    selected = state.get_lightcurve_data("selected")
    edges = start + np.arange(first, past + 1) * dt
    np.testing.assert_array_equal(selected.time, edges[:-1] + dt / 2)
    counts = np.diff(np.searchsorted(events.time, edges))
    np.testing.assert_array_equal(selected.counts, counts)
    assert selected.counts.sum() == (6 if case == "exact" else 5)
    np.testing.assert_array_equal(selected.gti, [[edges[0], edges[-1]]])
    assert selected.exposure == len(counts) * dt
    direct = events.to_lc(dt=dt)
    np.testing.assert_array_equal(selected.counts, direct.counts[first:past])
    np.testing.assert_array_equal(selected.time, direct.time[first:past])


@pytest.mark.parametrize("band", [[0, 32], [32, 256]])
def test_excess_variance_keeps_exposed_bins_after_short_intervals(band):
    from stingray.utils import excess_variance
    from services.varenergy_service import _excess_variance_in_gtis

    events = reference_events().filter_energy_range(band, use_pi=True)
    dt = 0.125
    start = events.gti[0, 0]
    curve = events.to_lc(dt=dt)
    kept = curve[1:161]
    curve.gti = start + dt * np.array([[0, 0.25], [0.375, 0.5], [0.75, 0.875], [1, 161]])
    expected = excess_variance(kept, "none")
    counts = np.diff(np.searchsorted(events.time, start + dt * np.arange(1, 162)))
    np.testing.assert_array_equal(kept.counts, counts)
    noise = np.mean(kept.counts_err**2)
    variance = np.mean((counts - np.mean(counts))**2) - noise
    if band[0] == 0:
        assert variance > 0
        error = np.sqrt((2 * noise**2 + 4 * noise * variance) / len(counts))
    else:
        assert variance < 0
        error = np.nan  # Stingray propagates the undefined fractional rms.
    np.testing.assert_allclose(expected, [variance, error], rtol=1e-12)
    actual = _excess_variance_in_gtis(curve, "none")
    np.testing.assert_array_equal(actual, expected)


def test_no_complete_rxte_bin_cannot_publish():
    state = StateManager()
    events = reference_events()
    state.add_event_data("m82", events)
    start = events.gti[0, 0]
    requested = start + 0.125 * np.array([[0, 0.25], [0.375, 0.5], [0.75, 0.875]])
    result = LightcurveService(state).create_lightcurve_from_event_list(
        "m82", 0.125, "missing", gti=requested.tolist()
    )
    assert not result["success"] and "no complete" in result["message"]
    assert state.get_lightcurve_data("missing") is None
