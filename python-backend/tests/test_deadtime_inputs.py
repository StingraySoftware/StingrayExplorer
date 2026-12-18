"""Preserve clock alignment, effective FFT windows and physical model parameters."""

import numpy as np
import pytest
from pydantic import ValidationError
from scipy.ndimage import gaussian_filter1d
from stingray import EventList

from routes.deadtime_routes import FadCorrectionRequest, PdsCorrectionRequest
from services.deadtime_service import DeadtimeService
from services.state_manager import StateManager


def counters():
    state = StateManager()
    rng = np.random.default_rng(855)
    values = []
    for name in ("left", "right"):
        times = np.sort(rng.uniform(0, 64, 8000))
        state.add_event_data(name, EventList(time=times, gti=[[0, 64]]))
        values.append(times)
    return state, values


def test_fad_segments_match_histogram_grid():
    state, events = counters()
    response = DeadtimeService(state).calculate_fad_correction(
        "left", "right", dt=0.125, segment_size=2.04, norm="none", output_name="aligned"
    )
    assert response["success"], response
    data = response["data"]
    assert data["n_segments"] == 32
    assert data["segment_size"] == 2 and data["requested_segment_size"] == 2.04
    assert any("rounded" in message for message in data["warnings"])
    provenance = state.get_analysis_result("aligned")["provenance"]["parameters"]
    assert (
        provenance["requested_segment_size"] == 2.04 and provenance["segment_size"] == 2
    )
    np.testing.assert_array_equal(data["freq"], np.arange(1, 8) / 2)
    a, b = [
        np.histogram(times, np.arange(513) / 8)[0].reshape(-1, 16) for times in events
    ]
    f, g = [np.fft.rfft(counts, axis=1)[:, 1:-1] for counts in (a, b)]
    diff = f * np.sqrt(2 / a.sum(axis=1, keepdims=True)) - g * np.sqrt(
        2 / b.sum(axis=1, keepdims=True)
    )
    weight = 2 / gaussian_filter1d(diff.real**2, 6, axis=1)
    np.testing.assert_allclose(
        data["pds1"], np.mean(weight * abs(f) ** 2, axis=0), rtol=1e-12
    )
    np.testing.assert_allclose(
        data["cs_real"],
        np.mean(weight * (f.conj() * g).real, axis=0),
        rtol=1e-12,
        atol=1e-12,
    )


def test_fad_incompatible_second_clock():
    state, _ = counters()
    state.get_event_data("right").dt = 0.1
    response = DeadtimeService(state).calculate_fad_correction(
        "left", "right", dt=0.125, segment_size=2
    )
    assert not response["success"] and "multiple" in response["message"]


@pytest.mark.parametrize("option", [dict(limit_k=0), dict(background_rate=-1)])
def test_invalid_model_parameters(option):
    state, _ = counters()
    result = DeadtimeService(state).calculate_pds_correction(
        "left",
        dt=0.001,
        segment_size=1,
        dead_time=0.0025,
        limit_k=option.get("limit_k", 5),
        background_rate=option.get("background_rate", 0),
        output_name="invalid",
    )
    assert not result["success"]
    assert state.get_analysis_result("invalid") is None


@pytest.mark.parametrize(
    "option",
    [
        dict(limit_k=False),
        dict(background_rate=-1),
        dict(limit_k=-1),
        dict(background="false"),
    ],
)
def test_bad_model_request(option):
    with pytest.raises(ValidationError):
        PdsCorrectionRequest(
            event_list_name="left", dt=0.001, segment_size=2, dead_time=0.002, **option
        )


@pytest.mark.parametrize(
    "option",
    [dict(norm="cos"), dict(smoothing_length=-1), dict(smoothing_length=float("inf"))],
)
def test_bad_fad_request(option):
    with pytest.raises(ValidationError):
        FadCorrectionRequest(
            event_list_1_name="left",
            event_list_2_name="right",
            dt=0.01,
            segment_size=2,
            **option,
        )
