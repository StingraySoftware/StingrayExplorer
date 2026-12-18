"""Reproduce the conditional null without any search or pulse kernel."""

from copy import deepcopy

import numpy as np
import pytest
from stingray import EventList

from services.pulsar_math import compute_pulsar_search
from services.pulsar_products import (
    pulsar_table,
    validate_pulsar_product,
    validate_pulsar_view,
)
from services.pulsar_service import PulsarService
from services.state_manager import StateManager


def setup(method="epoch_folding", dt=0.0):
    state = StateManager()
    # Two GTIs with unequal exposures, with one photon in the gap.
    state.add_event_data(
        "source",
        EventList(
            time=[0, 0.5, 0.82, 2.0, 4.1, 4.8, 5.0, 5.2, 6.125],
            gti=[[0.0, 1.0], [4.0, 7.0]],
            dt=dt,
        ),
    )
    request = dict(
        event_list_name="source",
        expected_event_list_id=state.get_event_identity("source"),
        output_name="calibrated",
        frequency_min=0.5,
        frequency_max=1.5,
        frequency_count=5,
        nbin=4,
        reference_time="1",
        method=method,
        nharm=2,
        fdot=0.03125,
        calibration=dict(
            null_model="conditional_homogeneous_poisson", simulations=99, seed=186
        ),
    )
    return state, request


def independent(method):
    rng = np.random.Generator(np.random.PCG64(186))
    maxima = []
    for _ in range(99):
        exposure = 4 * rng.random(8)
        x = np.where(exposure < 1, exposure, exposure + 3) - 1
        stats = []
        for f in [0.5, 0.75, 1.0, 1.25, 1.5]:
            phase = (f * x + x * x / 64) % 1
            if method == "epoch_folding":
                counts = np.histogram(phase, np.arange(5) / 4)[0]
                stats.append(sum((counts - 2) ** 2) / 2)
            else:
                stats.append(
                    sum(abs(np.exp(2j * np.pi * h * phase).sum()) ** 2 for h in (1, 2))
                    / 4
                )
        maxima.append(max(stats))
    return np.array(maxima)


@pytest.mark.parametrize("method", ["epoch_folding", "z2_n"])
def test_conditional_window_maxima_and_probability(method):
    state, request = setup(method)
    response = PulsarService(state).search(request)
    assert response["success"], response["message"]
    view = response["data"]
    inference = view["inference"]
    reference = independent(method)
    trials = inference["calibration"]
    np.testing.assert_allclose(trials["maxima"], reference, rtol=0, atol=1e-12)
    exceedances = np.count_nonzero(reference >= max(view["arrays"]["statistics"]))
    assert trials["exceedances"] == exceedances
    assert inference["global_p_value"] == (1 + exceedances) / 100
    assert inference["independent_trials"] is None
    assert all(value is None for value in inference["local_p_values"])
    record = state.get_analysis_result("calibrated")
    validate_pulsar_view(view, record)
    assert pulsar_table(record).meta["pulsar_product"]["inference"] == inference
    for original, validate in [
        (record, validate_pulsar_product),
        (view, validate_pulsar_view),
    ]:
        for field in ("global_p_value", "maxima", "seed"):
            altered = deepcopy(original)
            if field == "maxima":
                altered["inference"]["calibration"]["maxima"][0] += 0.1
            elif field == "global_p_value":
                altered["inference"][field] = 0.0
            else:
                altered["settings"]["requested"]["calibration"]["seed"] += 1
                altered["settings"]["effective"]["calibration"]["seed"] += 1
            with pytest.raises(ValueError):
                validate(altered)


@pytest.mark.parametrize(
    ("dt", "changes", "message"),
    [
        (0.25, {}, "quantized"),
        (0.0, {"simulations": 1}, "simulations"),
        (0.0, {"null_model": "red_noise"}, "null_model"),
        (0.0, {"seed": True}, "seed"),
    ],
)
def test_refuse_unsupported_null_models(dt, changes, message):
    state, request = setup(dt=dt)
    request["calibration"].update(changes)
    response = PulsarService(state).search(request)
    assert not response["success"] and message in response["message"].lower()
    assert state.get_analysis_result("calibrated") is None


def test_calibration_budget_and_cancellation():
    from services.psd_fit_math import FitCancelled

    _, request = setup()
    settings = {
        k: v
        for k, v in request.items()
        if k not in {"event_list_name", "expected_event_list_id", "output_name"}
    }
    with pytest.raises(ValueError, match="calibration"):
        compute_pulsar_search(
            [0.1], [[0.0, 1.0]], {**settings, "frequency_count": 8192}
        )
    progress = []
    with pytest.raises(FitCancelled):
        compute_pulsar_search(
            [0.1],
            [[0.0, 1.0]],
            settings,
            cancel_check=lambda: len(progress) > 10,
            progress_callback=lambda x, _: progress.append(x),
        )
    assert 0 < max(progress) < 1


def test_no_exceedances_has_finite_resolution_and_preserves_input():
    state, request = setup()
    events = EventList(time=np.arange(128) / 12800, gti=[[0.0, 4.0]], dt=0.0)
    state.add_event_data("source", events)
    request["expected_event_list_id"] = state.get_event_identity("source")
    response = PulsarService(state).search(request)
    assert response["success"], response["message"]
    inference = response["data"]["inference"]
    assert inference["calibration"]["exceedances"] == 0
    assert inference["global_p_value"] == inference["calibration"]["resolution"] == 0.01
    np.testing.assert_array_equal(events.time, np.arange(128) / 12800)
