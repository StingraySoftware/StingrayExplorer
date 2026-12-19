"""Large observation validation must keep the original diagnostics and be interruptible."""

import tracemalloc

import numpy as np
import pytest
from stingray import EventList

from services.data_service import DataService
from services.state_manager import StateManager
from tests.mission_rxte import reference_events


# The remaining large-array and photon-block-boundary stress cases need
# a genuine >2-million-row observation. They retain their original
# historical fixtures pending that data and are not part of the measured
# mission qualification.
def _observation(n=3 * 65536 + 3):
    return EventList(
        time=np.arange(n, dtype=float),
        energy=np.ones(n),
        pi=np.ones(n, dtype=np.int32),
        gti=[[0, n]],
        skip_checks=True,
    )


@pytest.mark.parametrize("method", ["_validate_gti", "_validate_data_quality"])
def test_large_validation_bounds_temporary_arrays(method):
    events = _observation(2**21)
    validate = getattr(DataService(StateManager()), method)
    tracing = tracemalloc.is_tracing()
    if not tracing:
        tracemalloc.start()
    try:
        start, peak = tracemalloc.get_traced_memory()
        result = validate(events)
        used = tracemalloc.get_traced_memory()[1] - max(start, peak)
    finally:
        if not tracing:
            tracemalloc.stop()
    assert not result or all(check["status"] == "pass" for check in result)
    assert used < 4 * 1024**2, used


@pytest.mark.parametrize("method", ["_validate_gti", "_validate_data_quality"])
def test_validation_can_stop_between_blocks(method):
    events = reference_events()
    edges = events.gti[0, 0] + np.arange(513) / 8
    assert edges[-1] < events.gti[0, 1]
    events.gti = np.column_stack([edges[:-1], edges[1:]])
    calls = 0

    def cancelled():
        nonlocal calls
        calls += 1
        return calls == 3

    with pytest.raises(InterruptedError, match="cancelled"):
        getattr(DataService(StateManager()), method)(
            events, cancellation_check=cancelled
        )
    assert calls == 3


def test_counts_keep_boundary_inversions_negative_channels_and_nonfinite_values():
    events = _observation()
    events.time[[65536, 131072, 196608]] -= 2
    events.time[0] = np.nan
    events.energy[[1, 65536]] = np.nan
    events.energy[[2, 65535, -1]] = -1
    events.pi[[65536, 65537, -2, -1]] = -1
    service = DataService(StateManager())
    checks = service._validate_data_quality(events)
    assert [(item["type"], item["count"]) for item in checks] == [
        ("nan_time", 1),
        ("time_ordering", 3),
        ("nan_energy", 2),
        ("negative_energy", 3),
        ("negative_pi", 4),
        ("gti_validity", 0),
    ]
    assert checks[1]["total"] == len(events.time) - 1
    assert service._validate_gti(events) == [
        "1 events (0.00%) fall outside GTI boundaries"
    ]


@pytest.mark.parametrize("kind", ["ordered", "overlapping", "unsorted", "invalid"])
def test_gti_validation_preserves_inclusive_membership_with_unsorted_photons(kind):
    events = reference_events()
    ordered = events.time.copy()
    events.time[::7] = events.time[::7][::-1]
    starts = np.arange(0, len(ordered) - 32, 128)
    gtis = np.column_stack([ordered[starts], ordered[starts + 32]])
    if kind == "overlapping":
        gtis[0, 1] = gtis[2, 1] + 1
    if kind == "unsorted":
        gtis = gtis[::-1]
    if kind == "invalid":
        gtis[:9, 1] = gtis[:9, 0]
    events.gti = gtis
    inside = np.zeros(len(events.time), dtype=bool)
    for start, stop in gtis:
        inside |= (events.time >= start) & (events.time <= stop)
    outside = np.count_nonzero(~inside)
    expected = [
        f"{outside} events ({100 * outside / len(inside):.2f}%) fall outside GTI boundaries"
    ]
    if kind == "invalid":
        expected.insert(
            0,
            "Found 9 invalid GTI interval(s) where stop <= start (indices: [0, 1, 2, 3, 4]...)",
        )
    assert DataService(StateManager())._validate_gti(events) == expected


def test_unsigned_time_inversion_is_not_lost_to_integer_wraparound():
    events = reference_events()
    ticks = np.rint(events.time[:3] * 2**21).astype(np.uint64)
    events = events[:3]
    events.time = ticks[[1, 0, 2]]
    events.gti = np.array([[ticks[0] - 1, ticks[-1] + 1]], dtype=np.uint64)
    checks = DataService(StateManager())._validate_data_quality(events)
    assert checks[1]["count"] == 1


def test_inverted_gti_repair_is_atomic_across_blocks_and_keeps_source():
    service = DataService(StateManager())
    events = reference_events()
    # Subdivide a complete 96 s of the measured good-time interval in
    # instrument-aligned windows; no photon times are generated.
    step = 512 * events.dt
    starts = events.gti[0, 0] + np.arange(3 * 65536) * step
    assert starts[-1] + step <= events.gti[0, 1]
    events.gti = np.column_stack([starts, starts + step])
    original = events.gti
    assert not service._fix_inverted_gti(events)
    assert events.gti is original
    original[[65535, 65536, -1]] = original[[65535, 65536, -1], ::-1]
    calls = 0

    def cancelled():
        nonlocal calls
        calls += 1
        return calls == 3

    with pytest.raises(InterruptedError, match="cancelled"):
        service._fix_inverted_gti(events, cancellation_check=cancelled)
    assert events.gti is original
    assert service._fix_inverted_gti(events)
    assert not np.shares_memory(events.gti, original)
    np.testing.assert_array_equal(events.gti, np.column_stack([starts, starts + step]))
    assert np.count_nonzero(original[:, 0] > original[:, 1]) == 3


def test_measured_rxte_nonfinite_coordinates_are_reported_as_data_errors():
    real = reference_events()
    service = DataService(StateManager())
    control = {entry["type"]: entry for entry in service._validate_data_quality(real)}
    assert all(
        control[key]["status"] == "pass"
        for key in ("nan_time", "nan_energy", "negative_pi")
    )
    # Deliberately unavailable cells in copies of the genuine measured
    # arrays. The untouched photons and their clock remain unchanged.
    real.time = real.time.copy()
    real.energy = np.asarray(real.energy, dtype=float).copy()
    real.pi = np.asarray(real.pi, dtype=float).copy()
    real.time[[5, 10, 20]] = [np.nan, np.inf, -np.inf]
    real.energy[[3, 11, 21]] = [np.nan, np.inf, -np.inf]
    real.pi[[4, 12, 22]] = [np.nan, np.inf, -np.inf]
    result = {entry["type"]: entry for entry in service._validate_data_quality(real)}
    for key in ("nan_time", "nan_energy", "nonfinite_pi"):
        assert result[key]["status"] == "fail"
        assert result[key]["severity"] == "error"
        assert result[key]["count"] == 3
        assert "non-finite" in result[key]["message"]
    assert result["negative_energy"]["count"] == 1
    assert result["negative_pi"]["count"] == 1


def test_measured_rxte_masked_photon_time_diagnostics_ignore_hidden_payload():
    events = reference_events()
    times = events.time.copy()
    hidden = 73
    times[hidden] = times[0]
    masked = np.ma.array(times, mask=np.arange(len(times)) == hidden)
    events.time = masked
    checks = {
        entry["type"]: entry
        for entry in DataService(StateManager())._validate_data_quality(events)
    }
    assert checks["nan_time"]["count"] == 1
    assert checks["time_ordering"]["count"] == 0
