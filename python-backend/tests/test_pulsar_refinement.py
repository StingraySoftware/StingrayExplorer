"""Local frequency and its sampling error compared with an independent jackknife."""

from copy import deepcopy

import numpy as np
import pytest
from scipy.optimize import minimize_scalar
from stingray import EventList

from services.pulsar_math import compute_pulsar_search
from services.pulsar_products import validate_pulsar_product, validate_pulsar_view
from services.pulsar_service import PulsarService
from services.state_manager import StateManager


def sample():
    rng = np.random.default_rng(108)
    # Independent jittered arrivals, with one large observing gap.
    turns = np.repeat(np.r_[0:18, 30:50], 6)
    return np.sort((turns + rng.uniform(0.03, 0.4, len(turns))) / 2.0037)


def request():
    return dict(
        reference_time="0",
        frequency_min=1.96,
        frequency_max=2.04,
        frequency_count=21,
        nharm=2,
        method="z2_n",
        nbin=16,
        refine_peak=True,
    )


def fit(times):
    def objective(delta):
        return (
            -2
            / len(times)
            * sum(
                abs(np.exp(2j * np.pi * h * times * (2.004 + delta)).sum()) ** 2
                for h in (1, 2)
            )
        )

    peak = minimize_scalar(
        objective, bounds=(-0.004, 0.004), method="bounded", options={"xatol": 1e-14}
    )
    return 2.004 + peak.x, -peak.fun


def test_peak_frequency_and_conditional_error_match_delete_one_refits():
    times = sample()
    state = StateManager()
    state.add_event_data("source", EventList(time=times, gti=[[0, 9], [14, 25]]))
    result = PulsarService(state).search(
        dict(
            **request(),
            event_list_name="source",
            expected_event_list_id=state.get_event_identity("source"),
            output_name="refined",
        )
    )
    assert result["success"], result["message"]
    view = result["data"]
    fitted = view["refinement"]
    peak, value = fit(times)
    samples = [fit(np.delete(times, i))[0] for i in range(len(times))]
    assert fitted["frequency"] == pytest.approx(peak, abs=1e-9, rel=0)
    assert fitted["statistic"] == pytest.approx(value, rel=1e-12)
    assert fitted["frequency_error"] == pytest.approx(
        np.std(samples) * np.sqrt(len(times) - 1), rel=0.015
    )
    assert fitted["statistic"] > view["candidates"][0]["statistic"]
    assert view["inference"]["global_p_value"] is None
    record = state.get_analysis_result("refined")
    validate_pulsar_view(view, record)
    for field in ("frequency", "frequency_error", "statistic"):
        bad = deepcopy(record)
        bad["refinement"][field] += 1e-7
        with pytest.raises(ValueError):
            validate_pulsar_product(bad)


def test_refinement_does_not_extrapolate_or_relabel_sampled_maxima():
    data = sample()
    edge = compute_pulsar_search(data, [[0, 25]], {**request(), "frequency_max": 2.0})
    assert edge["refinement"]["status"] == "grid_edge"
    assert edge["candidates"][0]["frequency"] == 2.0
    coarse = compute_pulsar_search(data, [[0, 25]], {**request(), "frequency_count": 3})
    assert coarse["refinement"]["status"] == "underresolved_grid"
    with pytest.raises(ValueError, match="unbinned"):
        compute_pulsar_search(data, [[0, 25]], {**request(), "method": "epoch_folding"})


def test_grid_centred_peak_has_no_artificial_precision_or_forced_offset():
    data = np.arange(120) / 2
    exact = compute_pulsar_search(data, [[0, 60]], request())
    assert exact["refinement"]["frequency"] == 2.
    assert exact["refinement"]["frequency_error"] is None
