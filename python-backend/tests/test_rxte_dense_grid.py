"""Dense light-curve admission on the measured RXTE/PCA clock."""

import numpy as np
import pytest

from services.job_memory import JobMemoryBudget, MIB
from services.scientific_compatibility import compatible_event_lightcurve
from tests.mission_rxte import observed_window


@pytest.mark.parametrize("gapped", [False, True])
def test_dense_grid_spans_the_whole_observation(gapped):
    # Both cases really span 64 s, even though the second contains only
    # two seconds of exposure. 262144 bins for a 256 tick request.
    events = observed_window(((0, 1), (63, 64)) if gapped else ((0, 64),))
    original = events.gti.copy()
    cap = JobMemoryBudget(1).worker_cap(4 * MIB)
    width = 256 * events.dt
    with pytest.raises(ValueError, match="memory budget.*Increase dt"):
        compatible_event_lightcurve(events, width, budget=cap)
    np.testing.assert_array_equal(events.gti, original)

    curve = compatible_event_lightcurve(events, 1 / 128, budget=cap)
    direct = events.to_lc(dt=1 / 128)
    for field in ("time", "counts", "gti", "counts_err"):
        np.testing.assert_array_equal(getattr(curve, field), getattr(direct, field))
    edges = np.arange(8193) / 128
    np.testing.assert_array_equal(
        curve.counts, np.diff(np.searchsorted(events.time, edges))
    )
    np.testing.assert_array_equal(events.gti, original)


def test_native_clock_rounding_precedes_memory_estimate():
    events = observed_window(((0, 0.125),))
    # A sub-tick request must be budgeted at one actual detector tick.
    cap = JobMemoryBudget(1).worker_cap(24 * MIB)
    curve = compatible_event_lightcurve(events, events.dt / 4, budget=cap)
    assert curve.dt == events.dt and len(curve.time) == 131072
    np.testing.assert_array_equal(
        curve.counts,
        np.diff(np.searchsorted(events.time, np.arange(131073) * events.dt)),
    )
