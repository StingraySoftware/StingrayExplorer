"""Local frequency and its sampling error compared with an independent jackknife."""

from copy import deepcopy
from decimal import Decimal

import numpy as np
import pytest
from stingray.pulse.pulsar import pulse_phase

from services.pulsar_math import compute_pulsar_search
from services.pulsar_products import validate_pulsar_product, validate_pulsar_view
from services.pulsar_service import PulsarService
from services.state_manager import StateManager
from tests.check_rxte_refinement import compare, sample
from tests.mission_rxte import reference_events


def request():
    return dict(
        reference_time=None,
        frequency_min=1.96,
        frequency_max=2.04,
        frequency_count=21,
        nharm=2,
        method="z2_n",
        nbin=16,
        refine_peak=True,
    )


def test_peak_frequency_and_conditional_error_match_delete_one_refits():
    events, times = sample()
    state = StateManager()
    state.add_event_data("source", events)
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
    record = state.get_analysis_result("refined")
    compare(record, times)
    assert fitted == record["refinement"]
    assert fitted["statistic"] > view["candidates"][0]["statistic"]
    assert view["inference"]["global_p_value"] is None
    validate_pulsar_view(view, record)
    for field in ("frequency", "frequency_error", "statistic"):
        bad = deepcopy(record)
        bad["refinement"][field] += 1e-7
        with pytest.raises(ValueError):
            validate_pulsar_product(bad)


def test_refinement_does_not_extrapolate_or_relabel_sampled_maxima():
    events, _ = sample()
    data, gti = events.time, events.gti
    edge = compute_pulsar_search(data, gti, {**request(), "frequency_max": 2.02})
    assert edge["refinement"]["status"] == "grid_edge"
    assert edge["candidates"][0]["frequency"] == 2.02
    coarse = compute_pulsar_search(
        data, gti,
        {**request(), "frequency_min": 1.984, "frequency_max": 2.064, "frequency_count": 3},
    )
    assert coarse["refinement"]["status"] == "underresolved_grid"
    with pytest.raises(ValueError, match="unbinned"):
        compute_pulsar_search(data, gti, {**request(), "method": "epoch_folding"})


def test_grid_centred_peak_has_no_artificial_precision_or_forced_offset():
    events = reference_events()
    start, stop = events.gti[0]
    # Select arrivals exactly on the same binary clock ticks. This is a
    # numerical boundary check, never evidence of a source periodicity.
    frequency = 2**19
    t = events.time
    data = t[(t >= start) & (t < stop) & (((t % 1) * frequency) % 1 == 0)]
    assert len(data) == 111
    np.testing.assert_array_equal(pulse_phase(data - data[0], frequency), 0)
    settings = dict(
        request(), reference_time=str(Decimal.from_float(float(data[0]))),
        frequency_min=frequency - 1 / 64, frequency_max=frequency + 1 / 64,
        frequency_count=17,
    )
    exact = compute_pulsar_search(data, events.gti, settings)
    assert exact["refinement"]["frequency"] == frequency
    assert exact["refinement"]["statistic"] == 4 * len(data)
    assert exact["refinement"]["frequency_error"] is None
