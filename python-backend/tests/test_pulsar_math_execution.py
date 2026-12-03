"""Kernel execution contracts independent of the service/worker lifecycle."""

import warnings

import numpy as np
import pytest

from services import pulsar_math
from services.psd_fit_math import FitCancelled


def _search():
    return {
        "frequency_min": 1.0,
        "frequency_max": 2.0,
        "frequency_count": 17,
        "method": "z2_n",
        "nharm": 2,
        "nbin": 16,
        "reference_time": "0",
    }


@pytest.mark.parametrize("operation", ["fold", "phaseogram", "search"])
def test_cancellation_prevents_native_work_and_a_completed_product(
    monkeypatch, operation
):
    def forbidden(*args, **kwargs):
        raise AssertionError("native folding must not start after cancellation")

    monkeypatch.setattr(pulsar_math, "fold_events", forbidden)
    settings = _search() if operation == "search" else {"frequency": 1.0, "nbin": 16}
    if operation == "phaseogram":
        settings["nt"] = 8
    with pytest.raises(FitCancelled):
        getattr(pulsar_math, f"compute_pulsar_{operation}")(
            [0.1, 0.5, 1.1], [[0.0, 2.0]], settings, cancel_check=lambda: True
        )


def test_search_cancellation_checks_between_trials_before_reporting_completion():
    progress = []
    with pytest.raises(FitCancelled):
        pulsar_math.compute_pulsar_search(
            [0.1, 0.5, 1.1],
            [[0.0, 2.0]],
            _search(),
            cancel_check=lambda: len(progress) >= 3,
            progress_callback=lambda fraction, message: progress.append(fraction),
        )
    assert len(progress) == 3
    assert progress[-1] < 1


@pytest.mark.parametrize("operation", ["fold", "phaseogram", "search"])
def test_progress_is_monotonic_and_finishes_only_after_complete_math(operation):
    settings = _search() if operation == "search" else {"frequency": 1.0, "nbin": 16}
    if operation == "phaseogram":
        settings["nt"] = 8
    progress = []
    result = getattr(pulsar_math, f"compute_pulsar_{operation}")(
        [0.1, 0.5, 1.1],
        [[0.0, 2.0]],
        settings,
        progress_callback=lambda fraction, message: progress.append(fraction),
    )
    assert result["kind"] == operation
    assert progress[-1] == 1
    assert all(0 < item <= 1 for item in progress)
    assert all(first <= second for first, second in zip(progress, progress[1:]))


def test_native_warning_before_an_exception_remains_attached(monkeypatch):
    def warn_then_fail(*args, **kwargs):
        warnings.warn("specific native timing warning", UserWarning)
        raise ValueError("specific native failure")

    monkeypatch.setattr(pulsar_math, "fold_events", warn_then_fail)
    with pytest.raises(ValueError, match="specific native failure") as caught:
        pulsar_math.compute_pulsar_fold(
            [0.1, 0.5], [[0.0, 1.0]], {"frequency": 1.0, "nbin": 8}
        )
    assert caught.value.warnings == ["specific native timing warning"]


def test_pure_profile_verification_does_not_call_native_fold_or_search(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("restoration must not repeat native folding or searches")

    monkeypatch.setattr(pulsar_math, "fold_events", forbidden)
    monkeypatch.setattr(pulsar_math, "z_n_events", forbidden)
    data = pulsar_math.prepare_pulsar_data([0.3, 0.6, 0.7], [[0.0, 1.0]], "0.3")
    counts, exposure, phases = pulsar_math.pulsar_profile(data, 1.0, 10)
    assert counts.sum() == 3
    assert np.all(counts >= 0)
    np.testing.assert_allclose(exposure, 0.1)
    assert len(phases) == 3


@pytest.mark.parametrize(
    "epoch", ["1e999999999999", "1e-999999999999", "1e31", "NaN", "Infinity"]
)
def test_decimal_epoch_extremes_are_refused_before_rational_expansion(
    monkeypatch, epoch
):
    def forbidden(*args, **kwargs):
        raise AssertionError(
            "invalid decimal admission must precede rational expansion"
        )

    monkeypatch.setattr(pulsar_math, "Fraction", forbidden)
    with pytest.raises(ValueError, match="Reference time"):
        pulsar_math.prepare_pulsar_data([0.1], [[0.0, 1.0]], epoch)


def test_preflight_rejects_far_epoch_phase_precision_without_native_work(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("native science must not run during admission")

    monkeypatch.setattr(pulsar_math, "fold_events", forbidden)
    with pytest.raises(ValueError, match="phase precision budget"):
        pulsar_math.validate_pulsar_request(
            "fold",
            [1e12, 1e12 + 1],
            [[1e12, 1e12 + 2]],
            {"frequency": 1000, "nbin": 256, "reference_time": "0"},
        )


def test_preflight_accepts_equivalent_nearby_epoch_without_native_work(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("native science must not run during admission")

    monkeypatch.setattr(pulsar_math, "fold_events", forbidden)
    result = pulsar_math.validate_pulsar_request(
        "fold",
        [1e12, 1e12 + 1],
        [[1e12, 1e12 + 2]],
        {"frequency": 1000, "nbin": 256, "reference_time": "1000000000000.0001"},
    )
    assert result["settings"]["reference_time"] == "1000000000000.0001"
    assert result["input_summary"]["selected_event_count"] == 2
