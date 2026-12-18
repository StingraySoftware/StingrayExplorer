"""Independent harmonic selection for a two-peaked source and the null."""

from copy import deepcopy

import numpy as np
import pytest
from stingray import EventList

from services.pulsar_math import compute_pulsar_search
from services.pulsar_products import validate_pulsar_product, validate_pulsar_view
from services.pulsar_service import PulsarService
from services.state_manager import StateManager


def independent(times, frequencies, harmonics):
    scores = []
    for f in frequencies:
        powers = [
            2 / len(times) * abs(np.exp(2j * np.pi * k * f * times).sum()) ** 2
            for k in range(1, harmonics + 1)
        ]
        scores.append(np.cumsum(powers) - 4 * np.arange(harmonics))
    return np.max(scores, axis=1), np.argmax(scores, axis=1) + 1


def test_harmonic_search_and_null_select_order_at_every_trial():
    rng = np.random.default_rng(591)
    times = np.sort((np.arange(200) + rng.uniform(-0.22, 0.22, 200) + 0.5) / 4)
    state = StateManager()
    state.add_event_data("source", EventList(time=times, gti=[[0.0, 50.0]], dt=0.0))
    request = dict(
        event_list_name="source",
        expected_event_list_id=state.get_event_identity("source"),
        output_name="adaptive",
        frequency_min=1.97,
        frequency_max=2.03,
        frequency_count=7,
        method="h_test",
        nharm=5,
        calibration=dict(
            null_model="conditional_homogeneous_poisson", simulations=99, seed=571
        ),
    )
    result = PulsarService(state).search(request)
    assert result["success"], result["message"]
    view = result["data"]
    frequencies = np.linspace(1.97, 2.03, 7)
    values, orders = independent(times, frequencies, 5)
    assert orders[3] >= 2 and np.ptp(orders) > 0
    np.testing.assert_array_equal(view["arrays"]["selected_harmonics"], orders)
    np.testing.assert_allclose(view["arrays"]["statistics"], values, atol=1e-10)
    rng = np.random.default_rng(571)
    maxima = [
        max(independent(rng.uniform(0, 50, len(times)), frequencies, 5)[0])
        for _ in range(99)
    ]
    np.testing.assert_allclose(
        view["inference"]["calibration"]["maxima"], maxima, rtol=0, atol=1e-10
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
    times = np.arange(100) / 4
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
    x = 381 / 4096
    state.add_event_data("source", EventList(time=[x, x + 1], gti=[[0, 2]]))
    result = PulsarService(state).search(
        dict(
            event_list_name="source",
            expected_event_list_id=state.get_event_identity("source"),
            output_name="tied",
            frequency_min=1.0,
            frequency_max=2.0,
            frequency_count=2,
            method="h_test",
            nharm=16,
        )
    )
    assert result["success"], result["message"]
    assert result["data"]["arrays"]["selected_harmonics"] == [1, 1]
