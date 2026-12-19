"""Exercise dead-time memory admission without constructing oversized grids."""

import numpy as np
import pytest

from services.deadtime_service import DeadtimeService, _deadtime_grid_error
from services.job_memory import JobMemoryBudget
from tests.mission_rxte import reference_events
from tests.test_deadtime_inputs import counters


@pytest.mark.parametrize("paired", [False, True])
def test_rxte_clock_resolution_deadtime_grids(paired):
    events = reference_events()
    dt = float(events.dt)
    assert dt == 2**-20
    # A 96 s FFT is 100,663,296 bins even on this small observation.
    # Three-tick windows are small FFTs but need 34 million boundaries.
    # Only probe the estimator. Do not start a large job even on a large host.
    for duration, axis in ((96, "time bins"), (3 * dt, "segment boundaries")):
        budget = JobMemoryBudget(1)
        error = _deadtime_grid_error(
            events.gti,
            duration,
            dt,
            sigma=3 if paired else None,
            budget=budget.worker_cap(min(1024**3, budget.worker_budget_bytes)),
        )
        assert error and "memory budget" in error and axis in error
        assert ("Increase dt" if duration == 96 else "longer segments") in error


def test_crab_fad_smoothing_shares_budget_with_fft():
    state, a, b = counters()
    dt = float(20 * a.dt)
    duration = 24 * dt
    assert np.array_equal(a.gti, b.gti)
    budget = JobMemoryBudget(1).worker_cap(1024**2)
    assert not _deadtime_grid_error(a.gti, duration, dt, sigma=3, budget=budget)
    # The kernel by itself fits in one MiB, but not with both FFTs.
    assert _deadtime_grid_error(a.gti, duration, dt, sigma=4095, budget=budget)
    response = DeadtimeService(state).calculate_fad_correction(
        "left", "right", dt, duration, smoothing_length=3, output_name="pair"
    )
    assert response["success"] and response["data"]["n_segments"] == 34
