"""Validate FFT memory on both M82 PI bands without allocating unsafe grids."""

import numpy as np
import pytest

from services import analysis_helpers
from services.job_memory import JobMemoryBudget
from tests.mission_rxte import reference_events


@pytest.mark.parametrize("kind", ["single", "large segment", "many segments"])
def test_pair_admission(kind):
    events = reference_events()
    soft, hard = [
        events.filter_energy_range(band, use_pi=True) for band in ((0, 64), (64, 256))
    ]
    dt = float(events.dt)
    assert dt == 2**-20
    size = {"single": None, "large segment": 96, "many segments": 3 * dt}[kind]
    assert not analysis_helpers.pair_binning_error(soft, hard, dt)
    assert not analysis_helpers.overlap_error(soft, hard, size)
    gti = analysis_helpers.common_gtis(soft, hard)
    assert np.diff(gti[0]).item() > 99
    limits = JobMemoryBudget(1)
    budget = limits.worker_cap(min(1024**3, limits.worker_budget_bytes))
    error = analysis_helpers.cross_grid_error(gti, dt, size, budget=budget)
    assert error and "memory" in error
    if kind == "many segments":
        assert "segment boundaries" in error and "longer segments" in error
    else:
        assert "time bins" in error and "Increase dt" in error
    assert not analysis_helpers.cross_grid_error(
        gti, 0.125, size if kind != "many segments" else 8, budget=budget
    )
