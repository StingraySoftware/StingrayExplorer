"""Known sinusoidal phase, independent Fourier estimates and propagated errors."""

from copy import deepcopy

import numpy as np
import pytest
from stingray import EventList

from services.pulsar_math import compute_pulsar_phaseogram
from services.pulsar_products import validate_pulsar_product, validate_pulsar_view
from services.pulsar_service import PulsarService
from services.state_manager import StateManager


def observation():
    centres = (np.arange(16) + 0.5) / 16
    counts = np.rint(500 + 350 * np.cos(2 * np.pi * (centres - 0.25))).astype(int)
    times = np.repeat(centres, counts)
    return np.r_[times, 8 + times], counts


def test_arrivals_use_recorded_epoch_and_skip_gap():
    times, counts = observation()
    state = StateManager()
    state.add_event_data(
        "source", EventList(time=times + 3e8, gti=[[3e8, 3e8 + 4], [3e8 + 8, 3e8 + 12]])
    )
    result = PulsarService(state).phaseogram(
        dict(
            event_list_name="source",
            expected_event_list_id=state.get_event_identity("source"),
            reference_time="300000000",
            frequency=1.0,
            nt=3,
            nbin=16,
            output_name="arrivals",
            measure_arrivals=True,
        )
    )
    assert result["success"], result["message"]
    view = result["data"]
    rows = view["arrival_times"]
    assert rows[1] == {"status": "no_exposure"}

    def peak(values):
        return (-np.angle(np.fft.rfft(values)[1]) / (2 * np.pi) + 1 / 32) % 1

    derivative = [
        (peak(counts + step) - peak(counts - step)) / 0.02 for step in np.eye(16) * 0.01
    ]
    sigma = np.sqrt(np.dot(counts, np.square(derivative)))
    for i, t in [(0, 2.25), (2, 10.25)]:
        assert rows[i]["time_offset"] == pytest.approx(t, abs=1e-14)
        assert rows[i]["time_error"] == pytest.approx(sigma, rel=1e-8)
        assert rows[i]["phase"] == pytest.approx(0.25)
    record = state.get_analysis_result("arrivals")
    validate_pulsar_view(view, record)
    for product, validate in [
        (record, validate_pulsar_product),
        (view, validate_pulsar_view),
    ]:
        altered = deepcopy(product)
        altered["arrival_times"][0]["time_offset"] += 1
        with pytest.raises(ValueError):
            validate(altered)


def test_arrivals_follow_spin_derivatives_at_the_instantaneous_frequency():
    times, _ = observation()
    # Invert x + x^2/16 for the first four seconds of events.
    simulated = 8 * (np.sqrt(1 + times[times < 4] / 4) - 1)
    product = compute_pulsar_phaseogram(
        simulated,
        [[0, 4]],
        dict(frequency=1, fdot=0.125, nt=1, nbin=16, measure_arrivals=True),
    )
    row = product["arrival_times"][0]
    t = row["time_offset"]
    assert t + t**2 / 16 == pytest.approx(row["cycle"] + row["phase"], abs=1e-13)
    assert row["phase_error"] == pytest.approx(row["time_error"] * (1 + t / 8))


def test_arrivals_withhold_sparse_flat_and_unexposed_phase_bins():
    times = (np.arange(160) + 0.5) / 160
    for photons, window, reason in [
        (times[:5], [[0, 1]], "sparse_profile"),
        (times, [[0, 1]], "weak_fundamental"),
        (times, [[0, 0.5]], "incomplete_phase"),
    ]:
        product = compute_pulsar_phaseogram(
            photons, window, dict(frequency=1, nt=1, nbin=16, measure_arrivals=True)
        )
        assert product["arrival_times"] == [{"status": reason}]
