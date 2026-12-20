"""Independent harmonic selection on RXTE PCA M82 and conditional null arithmetic."""

from copy import deepcopy
from decimal import Decimal

import numpy as np
import pytest
from stingray.pulse.pulsar import htest, pulse_phase

from services.pulsar_math import compute_pulsar_search
from services.pulsar_products import validate_pulsar_product, validate_pulsar_view
from services.pulsar_service import PulsarService
from services.state_manager import StateManager
from tests.mission_rxte import local_epoch_events


def independent(times, frequencies, harmonics):
    scores = []
    for f in frequencies:
        powers = [
            2 / len(times) * abs(np.exp(2j * np.pi * k * f * times).sum()) ** 2
            for k in range(1, harmonics + 1)
        ]
        scores.append(np.cumsum(powers) - 4 * np.arange(harmonics))
    return np.max(scores, axis=1), np.argmax(scores, axis=1) + 1


def measured_window(stop):
    parent = local_epoch_events()
    assert parent.gti[0, 0] < 0 and stop < parent.gti[0, 1]
    result = parent.apply_mask((parent.time >= 0) & (parent.time < stop), inplace=False)
    result.gti = np.array([[0.0, stop]])
    assert result.dt == 2**-20
    return result


def test_harmonic_search_and_null_select_order_at_every_trial():
    events = measured_window(50)
    times = events.time
    assert len(times) == 1683
    state = StateManager()
    state.add_event_data("source", events)
    settings = dict(
        frequency_min=1.96,
        frequency_max=2.02,
        frequency_count=7,
        method="h_test",
        nharm=5,
        reference_time="0",
    )
    request = dict(
        event_list_name="source",
        expected_event_list_id=state.get_event_identity("source"),
        output_name="adaptive",
        **settings,
    )
    calibration = dict(
        null_model="conditional_homogeneous_poisson", simulations=99, seed=571
    )
    service = PulsarService(state)
    refused = service.search({**request, "calibration": calibration})
    assert not refused["success"] and "quantized" in refused["message"]
    assert state.get_analysis_result("adaptive") is None
    result = service.search(request)
    assert result["success"], result["message"]
    view = result["data"]
    frequencies = np.linspace(1.96, 2.02, 7)
    values, orders = independent(times, frequencies, 5)
    # Preserve native times for both calculations and convert only the bounded
    # phases supplied to Stingray's compiled binary64 event statistic.
    native = [
        htest(pulse_phase(times, f).astype(np.float64), nmax=5, datatype="events") for f in frequencies
    ]
    np.testing.assert_array_equal(view["arrays"]["frequencies"], frequencies)
    np.testing.assert_array_equal(orders, [row[0] for row in native])
    np.testing.assert_allclose(values, [row[1] for row in native], rtol=0, atol=1e-10)
    assert orders[3] >= 2 and np.ptp(orders) > 0
    np.testing.assert_array_equal(view["arrays"]["selected_harmonics"], orders)
    np.testing.assert_allclose(view["arrays"]["statistics"], values, atol=1e-10)
    assert view["inference"]["global_p_value"] is None
    # Compare only the mathematical kernel's null maxima. The service must
    # never publish a continuous-clock probability for the PCA timestamps.
    kernel = compute_pulsar_search(
        times, events.gti, {**settings, "calibration": calibration}
    )
    np.testing.assert_array_equal(kernel["arrays"]["selected_harmonics"], orders)
    rng = np.random.default_rng(571)
    maxima = [
        max(independent(rng.uniform(0, 50, len(times)), frequencies, 5)[0])
        for _ in range(99)
    ]
    np.testing.assert_allclose(
        kernel["inference"]["calibration"]["maxima"], maxima, rtol=0, atol=1e-10
    )
    assert view["inference"]["local_p_values"] == [None] * 7
    record = state.get_analysis_result("adaptive")
    validate_pulsar_view(view, record)
    for product, validate in [
        (record, validate_pulsar_product),
        (view, validate_pulsar_view),
    ]:
        altered = deepcopy(product)
        altered["arrays"]["selected_harmonics"][3] = 0
        with pytest.raises(ValueError):
            validate(altered)


def test_h_test_one_harmonic_agrees_with_rayleigh_without_chi_square_claim():
    times = measured_window(25).time
    settings = dict(frequency_min=1, frequency_max=3, frequency_count=3, nharm=1)
    h = compute_pulsar_search(times, [[0, 25]], dict(**settings, method="h_test"))
    rayleigh = compute_pulsar_search(times, [[0, 25]], dict(**settings, method="z2_n"))
    np.testing.assert_allclose(
        h["arrays"]["statistics"], rayleigh["arrays"]["statistics"], atol=1e-12
    )
    assert h["inference"]["local_p_values"] == [None] * 3
    assert h["inference"]["global_p_value"] is None


def test_exact_harmonic_ties_prefer_lowest_order_despite_roundoff():
    # Two equal phases contribute four per order, exactly offsetting the penalty.
    state = StateManager()
    events = measured_window(2)
    pair = events.apply_mask(
        np.isin(np.arange(len(events.time)), [28, 32]), inplace=False
    )
    assert np.diff(pair.time).item() * 512 == 67
    epoch = float(pair.time[0]) - (381 / 4096) / 512
    assert (pair.time[0] - epoch) * 512 == 381 / 4096
    state.add_event_data("source", pair)
    result = PulsarService(state).search(
        dict(
            event_list_name="source",
            expected_event_list_id=state.get_event_identity("source"),
            output_name="tied",
            reference_time=str(Decimal.from_float(epoch)),
            frequency_min=512.0,
            frequency_max=1024.0,
            frequency_count=2,
            method="h_test",
            nharm=16,
        )
    )
    assert result["success"], result["message"]
    assert result["data"]["arrays"]["selected_harmonics"] == [1, 1]
