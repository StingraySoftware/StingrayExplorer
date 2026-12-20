"""Tests for the Utilities GTI service and its asynchronous route boundary."""

from __future__ import annotations

import inspect
import json
import threading
import sys
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor

import httpx
import numpy as np
import pytest
import services.gti_service as gti_module
import stingray
from fastapi import FastAPI
from routes import gti_routes
from services.gti_service import GTIService
from services.state_manager import StateManager
from stingray import EventList
from tests.mission_rxte import observed_window, empty_pi_band
from stingray.gti import (
    append_gtis,
    create_gti_mask,
    cross_two_gtis,
    get_btis,
    merge_gtis,
    split_gtis_by_exposure,
    time_intervals_from_gtis,
)


def _result_gtis(result: dict, key: str = "intervals") -> np.ndarray:
    rows = result["data"][key]
    if not rows:
        return np.empty((0, 2))
    return np.asarray([[row["start"], row["stop"]] for row in rows])


def _state_with_events() -> tuple[StateManager, EventList]:
    """Two genuine, explicitly selected windows inside the RXTE M82 exposure."""
    state = StateManager()
    events = observed_window(((0.0, 4.0), (6.0, 10.0)))
    state.add_event_data("source", events)
    return state, events


def _requested_windows(count, *, lo=0.0, hi=64.0):
    """Disjoint user-defined GTI selections inside actual M82 exposure."""
    observed_window(((lo, hi),))  # Verify that the entire requested interval is observed.
    edges = np.linspace(lo, hi, 2 * count + 1)
    return np.column_stack((edges[1::2] - (edges[1] - edges[0]) / 2, edges[1::2]))


@contextmanager
def _observe_calls(*functions):
    """Observe real Python function entry without replacing its behavior."""
    calls = []
    code = {function.__code__: function.__name__ for function in functions}

    def observer(frame, event, _arg):
        if event == "call" and frame.f_code in code:
            calls.append(code[frame.f_code])

    previous = sys.getprofile()
    try:
        sys.setprofile(observer)
        yield calls
    finally:
        sys.setprofile(previous)


def test_inspect_reports_all_intervals_and_scientific_summary():
    state, events = _state_with_events()
    native_epoch = np.longdouble(events.mjdref)

    result = GTIService(state).inspect("source")

    assert result["success"] is True
    assert result["data"]["gti_status"] == "available"
    assert result["data"]["interval_count"] == 2
    assert result["data"]["lengths_s"] == [4.0, 4.0]
    assert result["data"]["separations_s"] == [2.0]
    assert result["data"]["total_exposure_s"] == 8.0
    assert result["data"]["overall_time_span_s"] == 10.0
    assert result["data"]["duty_cycle"] == pytest.approx(0.8)
    # The inspection result's numeric MJDREF is a JSON float64 projection.
    # The stored EventList must retain the exact native reference epoch.
    assert result["data"]["mjdref"] == float(native_epoch)
    assert state.get_event_data("source").mjdref == events.mjdref == native_epoch
    assert result["data"]["provenance"]["stingray_version"] == stingray.__version__


def test_inspect_handles_missing_and_empty_gtis_without_mutating_source():
    state = StateManager()
    missing = empty_pi_band(((0.0, 2.0),))
    missing._gti = None
    empty = observed_window(((0.0, 2.0),))
    empty.gti = np.empty((0, 2))
    inferred = observed_window(((0.0, 2.0),))
    inferred._gti = None
    state.add_event_data("missing", missing)
    state.add_event_data("empty", empty)
    state.add_event_data("inferred", inferred)

    missing_result = GTIService(state).inspect("missing")
    empty_result = GTIService(state).inspect("empty")
    inferred_result = GTIService(state).inspect("inferred")

    assert missing_result["data"]["gti_status"] == "missing"
    assert empty_result["data"]["gti_status"] == "empty"
    assert empty_result["data"]["total_exposure_s"] == 0.0
    assert inferred_result["data"]["gti_status"] == "missing"
    assert inferred_result["data"]["intervals"] == []
    assert any(
        "no effective GTI" in warning for warning in inferred_result["data"]["warnings"]
    )
    # EventList.gti would synthesize [time[0], time[-1]] in Stingray 2.2.10.
    # Inspection deliberately avoids that property so missing metadata remains
    # explicit and consistent with the renderer's no-synthesis explanation.
    assert inferred._gti is None


def test_inspect_rejects_missing_name():
    result = GTIService(StateManager()).inspect("unknown")

    assert result["success"] is False
    assert "not found" in result["message"]


@pytest.mark.parametrize(
    ("gtis", "message_fragment"),
    [
        ([[0.0]], "exactly [start, stop]"),
        ([[0.0, np.nan]], "interval 1 stop must be finite"),
        ([[0.0, "1"]], "interval 1 stop must be a finite number"),
        ([[False, 1.0]], "interval 1 start must be a finite number"),
        ([[1.0, 1.0]], "interval 1 must have positive length"),
        ([[2.0, 3.0], [0.0, 1.0]], "interval 2 starts"),
        ([[0.0, 2.0], [1.0, 3.0]], "interval 2 starts at 1.0 and overlaps"),
    ],
)
def test_validate_rejects_malformed_nonfinite_zero_unsorted_and_overlap(
    gtis, message_fragment
):
    result = GTIService(StateManager()).validate(gtis)

    assert result["success"] is False
    assert message_fragment in result["message"]


def test_validate_caps_gti_and_row_generators_before_unbounded_materialization():
    consumed_rows: list[int] = []

    def oversized_gtis():
        for index in range(100):
            consumed_rows.append(index)
            yield [float(index * 2), float(index * 2 + 1)]

    array, error = gti_module._validate_gti_array(oversized_gtis(), max_rows=2)

    assert array is None
    assert error == "GTIs contain at least 3 rows; the cap is 2"
    assert consumed_rows == [0, 1, 2]

    consumed_values: list[int] = []

    def oversized_row():
        for value in range(100):
            consumed_values.append(value)
            yield float(value)

    array, error = gti_module._validate_gti_array([oversized_row()])

    assert array is None
    assert error == (
        "GTIs interval 1 has at least 3 value(s); exactly [start, stop] is required"
    )
    assert consumed_values == [0, 1, 2]


@pytest.mark.parametrize("gtis", ["0,1", {0: [0.0, 1.0]}, True])
def test_validate_rejects_non_array_gti_containers(gtis):
    result = GTIService(StateManager()).validate(gtis)

    assert result["success"] is False
    assert "array of [start, stop] rows" in result["message"]


@pytest.mark.parametrize(
    ("operation", "upstream"),
    [
        ("intersection", lambda left, right: cross_two_gtis(left, right)),
        ("union", lambda left, right: merge_gtis([left, right], "union")),
        ("append", lambda left, right: append_gtis(left, right)),
    ],
)
def test_set_operations_match_direct_stingray(operation, upstream):
    if operation == "append":
        left = observed_window(((0.0, 1.0), (4.0, 5.0))).gti
        right = observed_window(((2.0, 3.0), (6.0, 7.0))).gti
    else:
        left = observed_window(((0.0, 3.0), (5.0, 8.0))).gti
        right = observed_window(((2.0, 6.0), (7.0, 9.0))).gti

    result = GTIService(StateManager()).set_operation(left, right, operation)

    assert result["success"] is True
    np.testing.assert_allclose(_result_gtis(result), upstream(left, right))
    expected = {
        "intersection": [[2, 3], [5, 6], [7, 8]],
        "union": [[0, 9]],
        "append": [[0, 1], [2, 3], [4, 5], [6, 7]],
    }[operation]
    np.testing.assert_array_equal(_result_gtis(result), expected)


def test_intersection_guards_stingray_empty_shape_and_append_checks_precondition():
    service = GTIService(StateManager())

    empty = service.set_operation([[0.0, 1.0]], [[2.0, 3.0]], "intersection")
    invalid_append = service.set_operation([[0.0, 2.0]], [[1.0, 3.0]], "append")

    assert empty["success"] is True
    assert _result_gtis(empty).shape == (0, 2)
    assert "no shared" in empty["data"]["warnings"][0]
    assert invalid_append["success"] is False
    assert "mutually exclusive" in invalid_append["message"]


def test_union_cap_is_checked_before_stingray_allocation():
    rows = _requested_windows(gti_module.MAX_GTI_ROWS + 1)
    with _observe_calls(merge_gtis) as calls:
        result = GTIService(StateManager()).set_operation(rows[:-1], rows[-1:], "union")
    assert result["success"] is False
    assert "cap" in result["message"]
    assert not calls


def test_bad_time_intervals_match_direct_stingray_and_allow_empty_gti():
    service = GTIService(StateManager())
    gtis = observed_window(((1.0, 2.0), (4.0, 5.0))).gti

    result = service.bad_time_intervals(gtis, 0.0, 6.0)
    empty = service.bad_time_intervals([], 0.0, 6.0)

    assert result["success"] is True
    np.testing.assert_allclose(
        _result_gtis(result), get_btis(gtis, start_time=0.0, stop_time=6.0)
    )
    np.testing.assert_allclose(_result_gtis(empty), [[0.0, 6.0]])
    np.testing.assert_array_equal(_result_gtis(result), [[0, 1], [2, 4], [5, 6]])


def test_bad_time_intervals_omit_stingray_zero_duration_touch_boundary():
    result = GTIService(StateManager()).bad_time_intervals(
        [[0.0, 1.0], [1.0, 2.0]], 0.0, 2.0
    )

    assert result["success"] is True
    assert result["data"]["intervals"] == []
    assert "zero-duration" in result["data"]["warnings"][0]


def test_bad_time_interval_cap_is_checked_before_stingray():
    rows = _requested_windows(gti_module.MAX_GTI_ROWS)
    with _observe_calls(get_btis) as calls:
        result = GTIService(StateManager()).bad_time_intervals(rows, 0.0, 64.0)
    assert result["success"] is False
    assert "cap" in result["message"]
    assert not calls


@pytest.mark.parametrize(
    ("start", "stop", "fragment"),
    [
        (1.0, 1.0, "greater than"),
        (np.nan, 3.0, "start_time must be finite"),
        (1.0, np.inf, "stop_time must be finite"),
    ],
)
def test_bad_time_intervals_reject_invalid_range(start, stop, fragment):
    result = GTIService(StateManager()).bad_time_intervals([], start, stop)

    assert result["success"] is False
    assert fragment in result["message"]


def test_mask_preview_matches_stingray_and_intersects_source_exposure():
    state, source = _state_with_events()
    requested = np.asarray([[1.0, 3.0], [7.0, 12.0]])
    effective = cross_two_gtis(source.gti, requested)
    expected_mask = create_gti_mask(source.time, effective, dt=source.dt)

    result = GTIService(state).mask_preview("source", requested)

    assert result["success"] is True
    assert result["data"]["retained_event_count"] == int(
        np.count_nonzero(expected_mask)
    )
    assert result["data"]["rejected_event_count"] == int(
        len(source.time) - np.count_nonzero(expected_mask)
    )
    assert result["data"]["retained_exposure_s"] == pytest.approx(5.0)
    assert result["data"]["time_unit"] == "s"
    assert result["data"]["time_reference"] == "absolute_mission_time"
    applied_rows = result["data"]["applied_gtis"]["intervals"]
    applied = np.asarray([[row["start"], row["stop"]] for row in applied_rows])
    np.testing.assert_allclose(applied, effective)
    independent = ((source.time >= 1) & (source.time < 3)) | ((source.time >= 7) & (source.time < 10))
    np.testing.assert_array_equal(result["data"]["mask_preview"]["retained"], independent)
    assert any("clipped" in warning for warning in result["data"]["warnings"])


def _tutorial_source(count):
    from tests.test_io_utility_service import NICER_TUTORIAL, tutorial_rows
    if not NICER_TUTORIAL.is_file():
        pytest.skip("Optional verified NICER spectral timing tutorial observation unavailable")
    return tutorial_rows(count)


def test_mask_preview_is_bounded_and_json_safe():
    state = StateManager()
    events = _tutorial_source(gti_module.MAX_EXACT_OUTPUT + 1)
    state.add_event_data("large", events)
    result = GTIService(state).mask_preview("large", events.gti[:1])
    assert result["success"], result
    assert result["data"]["mask_preview"]["shown"] == gti_module.MAX_EXACT_OUTPUT
    assert result["data"]["mask_preview"]["truncated"] is True
    assert len(result["data"]["plot"]["time"]) <= 5000
    np.testing.assert_array_equal(result["data"]["mask_preview"]["time"], events.time[:gti_module.MAX_EXACT_OUTPUT].astype(float))
    json.dumps(result, allow_nan=False)


def test_mask_event_cap_prevents_mask_allocation():
    state = StateManager()
    events = _tutorial_source(gti_module.MAX_MASK_EVENTS + 1)
    state.add_event_data("source", events)
    with _observe_calls(create_gti_mask) as calls:
        result = GTIService(state).mask_preview("source", events.gti[:1])
    assert result["success"] is False
    assert "cap" in result["message"]
    assert not calls


def test_mask_rejects_event_list_without_explicit_gti_instead_of_synthesizing():
    state = StateManager()
    source = observed_window(((0.0, 4.0),))
    source._gti = None
    state.add_event_data("missing-gti", source)

    preview = GTIService(state).mask_preview("missing-gti", [[1.0, 2.0]])
    saved = GTIService(state).save_masked("missing-gti", [[1.0, 2.0]], "must-not-exist")

    assert preview["success"] is False
    assert saved["success"] is False
    assert "no effective GTI" in preview["message"]
    assert "no effective GTI" in saved["message"]
    assert source._gti is None
    assert not state.has_event_data("must-not-exist")


def test_save_masked_preserves_source_and_owns_all_arrays():
    state, source = _state_with_events()
    source_time = source.time.copy()
    source_energy = source.energy.copy()
    source_pi = source.pi.copy()
    source_gti = source.gti.copy()

    service = GTIService(state)
    requested = [[1.0, 3.0], [7.0, 9.0]]
    preview = service.mask_preview("source", requested)
    result = service.save_masked("source", requested, "derived")
    derived = state.get_event_data("derived")

    assert result["success"] is True
    np.testing.assert_array_equal(source.time, source_time)
    np.testing.assert_array_equal(source.energy, source_energy)
    np.testing.assert_array_equal(source.pi, source_pi)
    np.testing.assert_array_equal(source.gti, source_gti)
    np.testing.assert_allclose(derived.gti, [[1.0, 3.0], [7.0, 9.0]])
    preview_time = np.asarray(preview["data"]["mask_preview"]["time"])
    preview_mask = np.asarray(preview["data"]["mask_preview"]["retained"])
    np.testing.assert_allclose(derived.time, preview_time[preview_mask])
    assert not np.shares_memory(source.time, derived.time)
    assert not np.shares_memory(source.energy, derived.energy)
    assert not np.shares_memory(source.pi, derived.pi)
    assert not np.shares_memory(source.gti, derived.gti)


def test_save_masked_guards_empty_gti_case():
    state, _ = _state_with_events()

    result = GTIService(state).save_masked("source", [[20.0, 30.0]], "empty")
    derived = state.get_event_data("empty")

    assert result["success"] is True
    assert len(derived.time) == 0
    assert derived.gti.shape == (0, 2)
    assert result["data"]["retained_exposure_s"] == 0.0


def test_save_masked_rejects_duplicate_and_invalid_destination():
    state, _ = _state_with_events()
    state.add_event_data("duplicate", observed_window(((0.0, 2.0),)))
    service = GTIService(state)

    duplicate = service.save_masked("source", [[0.0, 1.0]], "duplicate")
    invalid = service.save_masked("source", [[0.0, 1.0]], " bad")

    assert duplicate["success"] is False
    assert "already exists" in duplicate["message"]
    assert invalid["success"] is False
    assert "whitespace" in invalid["message"]


def test_concurrent_save_is_atomic():
    state, _ = _state_with_events()
    start_barrier = threading.Barrier(2)

    def observe_admission(frame, event, result):
        if (event == "return" and frame.f_code is StateManager.has_event_data.__code__
                and frame.f_locals["name"] == "race" and result is False):
            start_barrier.wait(timeout=20)

    services = [GTIService(state), GTIService(state)]
    previous = threading.getprofile()
    try:
        threading.setprofile(observe_admission)
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(service.save_masked, "source", [[1.0, 3.0]], "race") for service in services]
            results = [future.result() for future in futures]
    finally:
        threading.setprofile(previous)
    assert sorted(result["success"] for result in results) == [False, True]
    assert state.list_event_names().count("race") == 1
    assert any("concurrently" in result["message"] for result in results if not result["success"])


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0.0, "0x0.0000000000001p-1022"),
        (-0.0, "0x0.0000000000001p-1022"),
        (float.fromhex("0x0.0000000000001p-1022"), "0x0.0000000000001p-1022"),
        (float.fromhex("0x0.fffffffffffffp-1022"), "0x0.0000000000001p-1022"),
        (float.fromhex("0x1.0000000000000p-1022"), "0x0.0000000000001p-1022"),
        (-1.0, "0x1.0000000000000p-52"),
        (float.fromhex("0x1.fffffffffffffp+1023"), "0x1.0000000000000p+971"),
    ],
)
def test_float64_ulp_is_exact_at_representational_boundaries(value, expected):
    # These are binary64 numerical representation controls.
    expected_ulp = float.fromhex(expected)
    with np.errstate(under="raise", over="raise"):
        spacing = gti_module._float64_ulp_tolerance(value, factor=1.0)
        assert isinstance(spacing, np.float64)
        assert spacing == expected_ulp
        assert gti_module._float64_ulp_tolerance(value) == 4 * expected_ulp
        if expected_ulp * 0.5 == 0:
            # The scaled tolerance is genuinely unrepresentable here.
            with pytest.raises(
                FloatingPointError, match="underflow encountered in .*multiply"
            ):
                gti_module._float64_ulp_tolerance(value, factor=0.5)
        else:
            assert gti_module._float64_ulp_tolerance(value, factor=0.5) == expected_ulp * 0.5


def test_measured_gti_zero_boundary_has_no_spurious_float_exception():
    events = observed_window(((0, 5), (7, 12)))
    gtis = events.gti
    direct_starts, direct_stops = time_intervals_from_gtis(gtis, 2.0)
    direct_split = split_gtis_by_exposure(gtis, 5.0)
    service = GTIService(StateManager())
    with np.errstate(under="raise", over="raise"):
        fixed = service.fixed_segments(gtis, 2.0)
        split = service.split_by_exposure(gtis, 5.0)
        assert np.geterr()["under"] == np.geterr()["over"] == "raise"
    assert fixed["success"] is True, fixed
    assert split["success"] is True, split
    np.testing.assert_array_equal(
        _result_gtis(fixed), np.column_stack((direct_starts, direct_stops))
    )
    np.testing.assert_array_equal(_result_gtis(fixed), [[0, 2], [2, 4], [7, 9], [9, 11]])
    assert split["data"]["chunk_count"] == len(direct_split)
    for chunk, expected in zip(split["data"]["chunks"], direct_split, strict=True):
        np.testing.assert_array_equal(
            [[row["start"], row["stop"]] for row in chunk["intervals"]], expected
        )
    assert split["data"]["output_exposure_s"] == 10


def test_fixed_segments_match_direct_stingray():
    gtis = observed_window(((0.0, 5.0), (7.0, 12.0))).gti
    starts, stops = time_intervals_from_gtis(gtis, 2.0)

    result = GTIService(StateManager()).fixed_segments(gtis, 2.0)

    assert result["success"] is True
    np.testing.assert_allclose(_result_gtis(result), np.column_stack((starts, stops)))
    np.testing.assert_array_equal(_result_gtis(result), [[0, 2], [2, 4], [7, 9], [9, 11]])
    assert result["data"]["unused_exposure_s"] == pytest.approx(2.0)


@pytest.mark.parametrize(
    ("gtis", "segment_size", "expected_count"),
    [
        ([[0.0, 37.0]], 3.7, 10),
        ([[50_000.0, 50_001.8]], 0.3, 6),
        ([[0.0, 30.0]], 0.3, 100),
        ([[50_000.0, 50_000.1]], 0.1, 1),
        ([[50_000.0, 50_000.2]], 0.1, 2),
        ([[100_000_000.0, 100_000_000.3]], 0.3, 1),
        ([[1_000_000_000_000.0, 1_000_000_000_000.1]], 0.1, 1),
    ],
)
def test_fixed_segments_normalize_only_ulp_scale_endpoint_drift(
    gtis, segment_size, expected_count
):
    result = GTIService(StateManager()).fixed_segments(gtis, segment_size)

    assert result["success"] is True, result
    assert result["data"]["interval_count"] == expected_count
    intervals = _result_gtis(result)
    assert intervals[0, 0] == gtis[0][0]
    assert intervals[-1, 1] == gtis[0][1]
    assert np.all(intervals[1:, 0] == intervals[:-1, 1])
    assert result["data"]["segmented_exposure_s"] == pytest.approx(
        result["data"]["source_exposure_s"]
    )
    assert result["data"]["unused_exposure_s"] == pytest.approx(0.0)


@pytest.mark.parametrize("segment_size", [0.0, -1.0, np.nan, np.inf])
def test_fixed_segments_reject_invalid_size(segment_size):
    result = GTIService(StateManager()).fixed_segments([[0.0, 5.0]], segment_size)

    assert result["success"] is False


def test_fixed_segments_rejects_no_fit_and_allocation_cap():
    service = GTIService(StateManager())
    gtis = observed_window(((0.0, 1.0),)).gti
    no_fit = service.fixed_segments(gtis, 2.0)
    with _observe_calls(time_intervals_from_gtis) as calls:
        over_cap = service.fixed_segments(gtis, 1 / (gti_module.MAX_GTI_ROWS + 2))
    assert no_fit["success"] is False
    assert "No GTI" in no_fit["message"]
    assert over_cap["success"] is False
    assert "cap" in over_cap["message"]
    assert not calls


@pytest.mark.parametrize("segment_size", [1.000001, 1.000005])
def test_fixed_segments_reject_upstream_epsilon_escape(segment_size):
    result = GTIService(StateManager()).fixed_segments([[0.0, 1.0]], segment_size)

    assert result["success"] is False
    assert "fully contains" in result["message"]


def test_fixed_segments_omit_partial_remainder_that_upstream_extends_past_gti():
    result = GTIService(StateManager()).fixed_segments([[0.0, 1.0]], 0.333334)

    assert result["success"] is True
    intervals = _result_gtis(result)
    np.testing.assert_allclose(intervals, [[0.0, 0.333334], [0.333334, 0.666668]])
    assert np.all(intervals[:, 0] >= 0.0)
    assert np.all(intervals[:, 1] <= 1.0)
    assert result["data"]["segmented_exposure_s"] <= result["data"]["source_exposure_s"]
    assert result["data"]["unused_exposure_s"] == pytest.approx(0.333332)
    assert any(
        "exceeded a source GTI boundary" in warning
        for warning in result["data"]["warnings"]
    )


@pytest.mark.parametrize(
    ("gtis", "segment_size"),
    [
        ([[1_000_000_000_000_000.0, 1_000_000_000_000_001.0]], 0.1),
        ([[100_000_000_000_000.0, 100_000_000_000_001.0]], 0.01),
    ],
)
def test_fixed_segments_reject_unrepresentable_absolute_timestamp_step(
    gtis, segment_size
):
    result = GTIService(StateManager()).fixed_segments(gtis, segment_size)

    assert result["success"] is False
    assert result["error"] is None
    assert "binary64 timestamp resolution" in result["message"]
    assert "relative-second GTIs" in result["message"]


def test_pathologically_small_segment_requests_fail_before_upstream():
    service = GTIService(StateManager())
    gtis = observed_window(((0.0, 1.0),)).gti
    with _observe_calls(time_intervals_from_gtis, split_gtis_by_exposure) as calls:
        fixed = service.fixed_segments(gtis, np.nextafter(0.0, 1.0))
        split = service.split_by_exposure(gtis, np.nextafter(0.0, 1.0))
    assert fixed["success"] is False
    assert "cap" in fixed["message"]
    assert split["success"] is False
    assert "cap" in split["message"]
    assert not calls


def test_split_by_exposure_matches_direct_stingray_and_preserves_exposure():
    gtis = observed_window(((0.0, 10.0), (15.0, 25.0), (30.0, 40.0), (45.0, 55.0))).gti
    expected = split_gtis_by_exposure(gtis, 20.0)

    result = GTIService(StateManager()).split_by_exposure(gtis, 20.0)

    assert result["success"] is True
    assert result["data"]["chunk_count"] == len(expected)
    for result_chunk, expected_chunk in zip(result["data"]["chunks"], expected):
        rows = np.asarray(
            [[row["start"], row["stop"]] for row in result_chunk["intervals"]]
        )
        np.testing.assert_allclose(rows, expected_chunk)
    assert result["data"]["source_exposure_s"] == pytest.approx(
        result["data"]["output_exposure_s"]
    )
    assert "approximate" in result["data"]["warnings"][0]


@pytest.mark.parametrize(
    ("gtis", "threshold"),
    [
        ([[0.0, 15.0]], 0.5),
        ([[0.0, 15.0]], 10.0),
        ([[0.0, 5.0], [6.0, 10.0]], 2.0),
        ([[0.0, 5.0], [6.0, 10.0]], 10.0),
    ],
)
def test_split_by_exposure_treats_threshold_without_qualifying_gap_as_noop(
    gtis, threshold
):
    ordinary = GTIService(StateManager()).split_by_exposure(gtis, 1.0)

    result = GTIService(StateManager()).split_by_exposure(
        gtis,
        1.0,
        new_interval_if_gti_sep=threshold,
    )

    assert ordinary["success"] is True, ordinary
    assert result["success"] is True, result
    assert result["data"]["chunk_count"] == ordinary["data"]["chunk_count"]
    assert result["data"]["chunks"] == ordinary["data"]["chunks"]


def test_split_by_exposure_preserves_qualifying_gap_threshold_behavior():
    gtis = observed_window(((0.0, 5.0), (6.0, 10.0))).gti
    expected = split_gtis_by_exposure(
        gtis,
        1.0,
        new_interval_if_gti_sep=0.5,
    )

    result = GTIService(StateManager()).split_by_exposure(
        gtis,
        1.0,
        new_interval_if_gti_sep=0.5,
    )

    assert result["success"] is True, result
    assert result["data"]["chunk_count"] == len(expected)
    for result_chunk, expected_chunk in zip(result["data"]["chunks"], expected):
        rows = np.asarray(
            [[row["start"], row["stop"]] for row in result_chunk["intervals"]]
        )
        np.testing.assert_allclose(rows, expected_chunk)


@pytest.mark.parametrize(
    ("gtis", "exposure", "expected_chunks", "expected_rows"),
    [
        ([[50_000.0, 50_003.0], [50_003.6, 50_004.5]], 0.3, 13, 13),
        (
            [
                [100_000_000.0, 100_000_000.0 + 3 * 3.7],
                [100_000_000.0 + 5 * 3.7, 100_000_000.0 + 11 * 3.7],
            ],
            3.7,
            8,
            9,
        ),
    ],
)
def test_split_by_exposure_avoids_tiny_roundoff_rows_across_multiple_gtis(
    gtis, exposure, expected_chunks, expected_rows
):
    result = GTIService(StateManager()).split_by_exposure(gtis, exposure)

    assert result["success"] is True, result
    assert result["data"]["chunk_count"] == expected_chunks
    rows = [row for chunk in result["data"]["chunks"] for row in chunk["intervals"]]
    assert len(rows) == expected_rows
    assert all(row["stop"] > row["start"] for row in rows)
    assert result["data"]["source_exposure_s"] == pytest.approx(
        result["data"]["output_exposure_s"]
    )


@pytest.mark.parametrize(
    ("gtis", "exposure"),
    [
        ([[0.0, 0.3]], 0.1),
        ([[0.0, 0.6]], 0.1),
        ([[0.0, 11.1]], 3.7),
    ],
)
def test_split_by_exposure_preserves_direct_small_origin_grouping(gtis, exposure):
    expected = split_gtis_by_exposure(np.asarray(gtis), exposure)

    result = GTIService(StateManager()).split_by_exposure(gtis, exposure)

    assert result["success"] is True, result
    assert result["data"]["chunk_count"] == len(expected)
    for result_chunk, expected_chunk in zip(result["data"]["chunks"], expected):
        rows = np.asarray(
            [[row["start"], row["stop"]] for row in result_chunk["intervals"]]
        )
        np.testing.assert_allclose(rows, expected_chunk, rtol=0, atol=0)


@pytest.mark.parametrize(
    ("gtis", "exposure", "expected_chunks"),
    [
        ([[50_000.0, 50_001.8]], 0.3, 6),
        ([[100_000_000.0, 100_000_030.0]], 0.3, 100),
        ([[50_000.0, 50_000.3]], 0.1, 3),
        ([[1_000_000_000_000.0, 1_000_000_000_000.0 + 0.3]], 0.1, 3),
        ([[100_000_000.0, 100_000_000.0 + 22.2]], 3.7, 6),
    ],
)
def test_split_by_exposure_is_stable_at_large_absolute_epochs(
    gtis, exposure, expected_chunks
):
    result = GTIService(StateManager()).split_by_exposure(gtis, exposure)

    assert result["success"] is True, result
    assert result["data"]["chunk_count"] == expected_chunks
    assert result["data"]["source_exposure_s"] == pytest.approx(
        result["data"]["output_exposure_s"], rel=1e-12, abs=1e-12
    )
    intervals = np.asarray(
        [
            [row["start"], row["stop"]]
            for chunk in result["data"]["chunks"]
            for row in chunk["intervals"]
        ]
    )
    assert intervals[0, 0] == gtis[0][0]
    assert intervals[-1, 1] == gtis[0][1]
    assert np.all(intervals[:, 1] > intervals[:, 0])


@pytest.mark.parametrize("exposure", [0.01, 0.001])
def test_split_by_exposure_rejects_collapsing_absolute_timestamp_step(exposure):
    result = GTIService(StateManager()).split_by_exposure(
        [[1_000_000_000_000_000.0, 1_000_000_000_000_001.0]],
        exposure,
    )

    assert result["success"] is False
    assert result["error"] is None
    assert "binary64 timestamp resolution" in result["message"]
    assert "relative-second GTIs" in result["message"]


@pytest.mark.parametrize(
    "gtis",
    [
        [[100_000_000.0, 100_000_000.0 + 1.0000000149011612]],
        [[1_000_000_000_000.0, 1_000_000_000_000.0 + 1.0001220703125]],
        [[-1_000_000_000_000.0, -1_000_000_000_000.0 + 1.0001220703125]],
    ],
)
def test_split_by_exposure_preserves_representable_one_ulp_remainder(gtis):
    result = GTIService(StateManager()).split_by_exposure(gtis, 0.1)

    assert result["success"] is True, result
    assert result["data"]["chunk_count"] == 10
    assert result["data"]["interval_count"] == 11
    assert result["data"]["output_exposure_s"] == result["data"]["source_exposure_s"]
    final_row = result["data"]["chunks"][-1]["intervals"][-1]
    assert final_row["stop"] > final_row["start"]


@pytest.mark.parametrize(
    ("gtis", "exposure", "separation"),
    [([], 1.0, None), ([[0.0, 1.0]], 0.0, None), ([[0.0, 1.0]], 1.0, 0.0)],
)
def test_split_by_exposure_rejects_empty_and_invalid_parameters(
    gtis, exposure, separation
):
    result = GTIService(StateManager()).split_by_exposure(
        gtis, exposure, new_interval_if_gti_sep=separation
    )

    assert result["success"] is False


@pytest.mark.parametrize(
    ("gtis", "message_fragment"),
    [
        ([[-1e308, 1e308]], "interval 1"),
        ([[-1e308, -1e307], [1e307, 1e308]], "Total GTI exposure"),
    ],
)
def test_split_by_exposure_rejects_unrepresentable_finite_exposure_before_upstream(
    gtis, message_fragment
):
    with _observe_calls(split_gtis_by_exposure) as calls:
        result = GTIService(StateManager()).split_by_exposure(gtis, 1e308)
    assert not calls

    assert result["success"] is False
    assert result["error"] is None
    assert message_fragment in result["message"]
    assert "finite seconds" in result["message"]


def test_validation_rejects_unrepresentable_finite_interval_arithmetic():
    result = GTIService(StateManager()).validate([[-1e308, 1e308]])

    assert result["success"] is False
    assert result["error"] is None
    assert "interval 1" in result["message"]
    assert "finite seconds" in result["message"]


@pytest.mark.parametrize("count", [1, 2, 3])
def test_mask_without_dt_treats_events_as_point_timestamps(state_manager, count):
    measured = observed_window(((0.0, 10.0),))
    source = measured.apply_mask(np.arange(len(measured.time)) < count, inplace=False)
    source.gti = measured.gti.copy()
    times = source.time
    source.dt = None
    state_manager.add_event_data("point-events", source)

    result = GTIService(state_manager).mask_preview("point-events", [[0.0, 10.0]])

    assert result["success"], result
    assert result["data"]["retained_event_count"] == len(times)
    assert result["data"]["rejected_event_count"] == 0
    assert any("point timestamps" in warning for warning in result["data"]["warnings"])


def _route_app() -> FastAPI:
    app = FastAPI()
    app.include_router(gti_routes.router, prefix="/api/utilities/gti")
    app.state.state_manager = StateManager()
    app.state.performance_monitor = None
    return app


@pytest.mark.asyncio
async def test_routes_return_strict_json_and_reject_nonfinite_payload():
    app = _route_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/utilities/gti/validate",
            json={"gtis": [[0.0, 1.0]], "time_reference": "relative_seconds"},
        )
        nonfinite = await client.post(
            "/api/utilities/gti/validate",
            json={"gtis": [[0.0, "NaN"]]},
        )

    assert response.status_code == 200
    assert response.json()["success"] is True
    json.dumps(response.json(), allow_nan=False)
    assert nonfinite.status_code == 422


@pytest.mark.asyncio
async def test_inspect_route_offloads_blocking_service():
    app = _route_app()
    app.state.state_manager, events = _state_with_events()
    event_loop_thread = threading.get_ident()
    service_threads = []

    def observe_inspect(frame, event, _arg):
        if event == "call" and frame.f_code is GTIService.inspect.__code__:
            service_threads.append(threading.get_ident())

    previous = threading.getprofile()
    try:
        threading.setprofile(observe_inspect)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post("/api/utilities/gti/inspect", json={"event_list_name": "source"})
    finally:
        threading.setprofile(previous)
    assert response.status_code == 200 and response.json()["success"]
    assert response.json()["data"]["event_count"] == len(events.time)
    assert len(service_threads) == 1 and service_threads[0] != event_loop_thread


def test_every_route_uses_asyncio_to_thread():
    route_functions = [
        gti_routes.inspect,
        gti_routes.validate,
        gti_routes.set_operation,
        gti_routes.bad_time_intervals,
        gti_routes.mask_preview,
        gti_routes.mask_save,
        gti_routes.fixed_segments,
        gti_routes.exposure_segments,
    ]

    assert all(
        "asyncio.to_thread" in inspect.getsource(route) for route in route_functions
    )


@pytest.mark.asyncio
async def test_gti_source_identity_through_mask_routes():
    app = _route_app()
    state, _ = _state_with_events()
    app.state.state_manager = state
    original = state.get_event_identity("source")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        for route in ["inspect", "mask/preview", "mask/save"]:
            params = {"event_list_name": "source", "expected_dataset_id": original}
            if route != "inspect":
                params["gtis"] = [[2, 8]]
            if route == "mask/save":
                params["destination_name"] = "filtered"
            response = await client.post(f"/api/utilities/gti/{route}", json=params)
            assert response.status_code == 200, response.text
            data = response.json()["data"]
            assert data["source_dataset_id"] == original
            assert data["provenance"]["input_source"]["dataset_id"] == original
        assert data["destination_dataset_id"] == state.get_event_identity("filtered")
        state.add_event_data("source", observed_window(((4.0, 5.0),)))
        params["destination_name"] = "stale"
        for route in ["mask/save", "mask/preview", "inspect"]:
            result = (await client.post(f"/api/utilities/gti/{route}", json=params)).json()
            assert not result["success"] and "replaced" in result["message"], result
            params.pop("destination_name" if route == "mask/save" else "gtis", None)
        assert not state.has_event_data("stale")


def test_gti_replacement_during_mask_cannot_publish():
    import sys

    state, _ = _state_with_events()
    original = state.get_event_identity("source")

    def replace_after_mask(frame, event, arg):
        if event == "return" and frame.f_code is GTIService._prepare_mask.__code__:
            state.add_event_data("source", observed_window(((4.0, 5.0),)))

    previous = sys.getprofile()
    try:
        sys.setprofile(replace_after_mask)
        result = GTIService(state).save_masked("source", [[2, 8]], "filtered")
    finally:
        sys.setprofile(previous)
    assert state.get_event_identity("source") != original
    assert not result["success"] and "replaced" in result["message"], result
    assert not state.has_event_data("filtered")


def test_gti_mask_records_parent_and_preserves_history():
    state, events = _state_with_events()
    events.event_lineage = {"operation": "earlier"}
    events.gti_selection = {"extension": "GTI"}
    result = GTIService(state).save_masked("source", [[2, 8]], "filtered")
    assert result["success"], result
    derived = state.get_event_data("filtered")
    selected = ((events.time >= 2) & (events.time < 4)) | ((events.time >= 6) & (events.time < 8))
    np.testing.assert_array_equal(derived.time, events.time[selected])
    np.testing.assert_array_equal(derived.gti, [[2, 4], [6, 8]])
    assert derived.gti_selection == events.gti_selection
    assert derived.event_lineage["operation"] == "gti.save_masked"
    assert derived.event_lineage["parents"] == [{
        "name": "source", "dataset_id": state.get_event_identity("source"),
        "n_events": len(events.time), "lineage": {"operation": "earlier"},
    }]
    assert derived.event_lineage["parameters"]["requested_gtis"] == [[2, 8]]
    assert events.event_lineage == {"operation": "earlier"}


@pytest.mark.parametrize("dt", [0.0, 0.125])
def test_mask_after_multiple_unoccupied_intervals(dt):
    state = StateManager()
    source = observed_window(((0.0, 8.0),))
    first = np.flatnonzero((source.time >= 0.125) & (source.time < 0.875))[:1]
    later = np.flatnonzero((source.time >= 6.125) & (source.time < 6.875))[:2]
    assert len(first) == 1 and len(later) == 2
    events = source.apply_mask(np.isin(np.arange(len(source.time)), np.concatenate((first, later))), inplace=False)
    events.gti = source.gti.copy()
    # Deliberately test the unknown and coarser declared bin widths on the same measured arrivals.
    events.dt = dt
    state.add_event_data("sparse", events)
    requested = [[0, 1], [2, 3], [4, 5], [6, 7]]
    service = GTIService(state)
    preview = service.mask_preview("sparse", requested)
    assert preview["success"], preview
    assert preview["data"]["mask_preview"]["retained"] == [True, True, True]
    saved = service.save_masked("sparse", requested, "selected")
    assert saved["success"], saved
    np.testing.assert_array_equal(state.get_event_data("selected").time, events.time)
    np.testing.assert_array_equal(state.get_event_data("selected").gti, requested)


def test_mask_keeps_observed_exposure_even_with_no_photons():
    state = StateManager()
    measured = observed_window(((0.0, 4.0), (6.0, 10.0)))
    requested = ((0.1, 0.3), (6.8, 7.1))
    selected = ((measured.time >= 0.1) & (measured.time < 0.3)) | ((measured.time >= 6.8) & (measured.time < 7.1))
    quiet_channels = np.setdiff1d(measured.pi[~selected], measured.pi[selected])
    assert len(quiet_channels) > 0
    source = measured.apply_mask(measured.pi == quiet_channels[0], inplace=False)
    source.gti = measured.gti.copy()
    assert len(source.time) > 0
    state.add_event_data("source", source)
    service = GTIService(state)
    saved = service.save_masked("source", requested, "quiet")
    assert saved["success"], saved
    assert saved["data"]["retained_event_count"] == 0
    assert saved["data"]["retained_exposure_s"] == pytest.approx(0.5)
    np.testing.assert_array_equal(state.get_event_data("quiet").gti, [[0.1, 0.3], [6.8, 7.1]])
