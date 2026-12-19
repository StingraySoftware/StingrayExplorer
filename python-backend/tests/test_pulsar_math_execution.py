"""Kernel execution contracts independent of the service/worker lifecycle."""

from contextlib import contextmanager
import sys

import numpy as np
import pytest

from services import pulsar_math
from services.psd_fit_math import FitCancelled
from tests.mission_rxte import local_epoch_events


@pytest.fixture(scope="module")
def photons():
    events = local_epoch_events()
    times = events.time[(events.time >= 0) & (events.time < 2)]
    assert len(times) == 56
    times.flags.writeable = False
    return times


@contextmanager
def _calls():
    # Observe the actual Python entry points, including a positive check
    # during completed jobs. No wrappers or replacement function bindings.
    watched = {
        pulsar_math.fold_events.__code__: "fold",
        pulsar_math.z_n_events.__code__: "z2",
        pulsar_math.Fraction.__new__.__code__: "fraction",
    }
    calls = set()

    def observe(frame, event, arg):
        if event == "call" and frame.f_code in watched:
            calls.add(watched[frame.f_code])

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        yield calls
    finally:
        sys.setprofile(previous)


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
def test_cancellation_prevents_native_work_and_a_completed_product(photons, operation):
    settings = _search() if operation == "search" else {"frequency": 1.0, "nbin": 16}
    if operation == "phaseogram":
        settings["nt"] = 8
    with _calls() as calls, pytest.raises(FitCancelled):
        getattr(pulsar_math, f"compute_pulsar_{operation}")(
            photons, [[0.0, 2.0]], settings, cancel_check=lambda: True
        )

    assert calls.isdisjoint({"fold", "z2"})


def test_search_cancellation_checks_between_trials_before_reporting_completion(photons):
    progress = []
    with pytest.raises(FitCancelled):
        pulsar_math.compute_pulsar_search(
            photons,
            [[0.0, 2.0]],
            _search(),
            cancel_check=lambda: len(progress) >= 3,
            progress_callback=lambda fraction, message: progress.append(fraction),
        )
    assert len(progress) == 3
    assert progress[-1] < 1


@pytest.mark.parametrize("operation", ["fold", "phaseogram", "search"])
def test_progress_is_monotonic_and_finishes_only_after_complete_math(
    photons, operation
):
    settings = _search() if operation == "search" else {"frequency": 1.0, "nbin": 16}
    if operation == "phaseogram":
        settings["nt"] = 8
    progress = []
    with _calls() as calls:
        result = getattr(pulsar_math, f"compute_pulsar_{operation}")(
            photons,
            [[0.0, 2.0]],
            settings,
            progress_callback=lambda fraction, message: progress.append(fraction),
        )
    assert {"fold", "fraction"} <= calls
    assert ("z2" in calls) == (operation == "search")
    assert result["kind"] == operation
    assert progress[-1] == 1
    assert all(0 < item <= 1 for item in progress)
    assert all(first <= second for first, second in zip(progress, progress[1:]))


def test_native_warning_before_an_exception_remains_attached(photons):
    # The first 1/8 s contains two photons and seven unexposed phase bins.
    # Ask the native routine to correct exposure under strict division rules.
    times = photons[photons < 0.125]
    assert len(times) == 2
    gtis = np.array([[0.0, 0.125]])
    with (
        np.errstate(divide="raise", invalid="raise"),
        pytest.raises(FloatingPointError, match="divide") as caught,
    ):
        pulsar_math._native_call(
            pulsar_math.fold_events, times, 1.0, nbin=8, expocorr=True, gti=gtis
        )
    assert any(
        "uncertainty might be incorrect" in item for item in caught.value.warnings
    )
    # The application folds raw counts and divides only exposed bins.
    normal = pulsar_math.compute_pulsar_fold(times, gtis, {"frequency": 1.0, "nbin": 8})
    np.testing.assert_array_equal(normal["arrays"]["counts"], [2] + [0] * 7)
    np.testing.assert_array_equal(
        normal["arrays"]["valid_exposure"], [True] + [False] * 7
    )


def test_pure_profile_verification_does_not_call_native_fold_or_search(photons):
    data = pulsar_math.prepare_pulsar_data(photons[:3], [[0.0, 1.0]], "0.3")
    with _calls() as calls:
        counts, exposure, phases = pulsar_math.pulsar_profile(data, 1.0, 10)
    assert calls.isdisjoint({"fold", "z2"})
    assert counts.sum() == 3
    assert np.all(counts >= 0)
    np.testing.assert_allclose(exposure, 0.1)
    assert len(phases) == 3


@pytest.mark.parametrize(
    "epoch", ["1e999999999999", "1e-999999999999", "1e31", "NaN", "Infinity"]
)
def test_decimal_epoch_extremes_are_refused_before_rational_expansion(photons, epoch):
    with _calls() as calls, pytest.raises(ValueError, match="Reference time"):
        pulsar_math.prepare_pulsar_data(photons[:1], [[0.0, 1.0]], epoch)
    assert "fraction" not in calls


def test_preflight_rejects_far_epoch_phase_precision_without_native_work(photons):
    times = photons[[0, -1]] + 1e12
    with _calls() as calls, pytest.raises(ValueError, match="phase precision budget"):
        pulsar_math.validate_pulsar_request(
            "fold",
            times,
            [[1e12, 1e12 + 2]],
            {"frequency": 1000, "nbin": 256, "reference_time": "0"},
        )

    assert calls.isdisjoint({"fold", "z2"})


def test_preflight_accepts_equivalent_nearby_epoch_without_native_work(photons):
    times = photons[[0, -1]] + 1e12
    with _calls() as calls:
        result = pulsar_math.validate_pulsar_request(
            "fold",
            times,
            [[1e12, 1e12 + 2]],
            {"frequency": 1000, "nbin": 256, "reference_time": "1000000000000.0001"},
        )
    assert calls.isdisjoint({"fold", "z2"})
    assert result["settings"]["reference_time"] == "1000000000000.0001"
    assert result["input_summary"]["selected_event_count"] == 2
