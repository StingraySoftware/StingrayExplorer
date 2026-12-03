"""Independent adversarial Pulsar phase, GTI and admission regressions.

The oracles use native finite binary ratios, explicit decimal reference epochs,
and rational interval intersections. Production phase/exposure/validators do
not supply expected values. This file is owned by the adversarial reviewer.
"""

from bisect import bisect_right
from copy import deepcopy
from decimal import Decimal
from fractions import Fraction
import math

import numpy as np
import pytest

from services.pulsar_math import (
    compute_pulsar_fold,
    compute_pulsar_phaseogram,
    compute_pulsar_search,
    validate_pulsar_settings,
)


def _binary(value):
    if isinstance(value, (int, np.integer)):
        return Fraction(int(value))
    return Fraction(*value.as_integer_ratio())


def _phase(time, frequency, epoch):
    return ((_binary(time) - Fraction(Decimal(epoch))) * _binary(frequency)) % 1


def _selected(times, gtis):
    return [time for time in times if any(a <= time < b for a, b in gtis)]


def _counts(times, gtis, frequency, epoch, nbin):
    expected = np.zeros(nbin, dtype=np.int64)
    for time in _selected(times, gtis):
        expected[int(_phase(time, frequency, epoch) * nbin)] += 1
    return expected


def _exposure(gtis, frequency, epoch, nbin):
    """Enumerate cycle/bin intersections for these deliberately small cases."""
    f, reference = _binary(frequency), Fraction(Decimal(epoch))
    result = [Fraction(0) for _ in range(nbin)]
    for start, stop in gtis:
        start, stop = _binary(start), _binary(stop)
        first = math.floor((start - reference) * f) - 1
        last = math.ceil((stop - reference) * f) + 1
        for cycle in range(first, last + 1):
            for index in range(nbin):
                left = reference + (cycle + Fraction(index, nbin)) / f
                right = reference + (cycle + Fraction(index + 1, nbin)) / f
                width = min(stop, right) - max(start, left)
                if width > 0:
                    result[index] += width
    return np.asarray([float(value) for value in result])


@pytest.mark.parametrize("epoch", ["1e-1000000000", "-1e-1000000000", "1e1000000000"])
def test_reference_exponent_is_refused_before_exact_integer_scaling(epoch):
    # Only admission is invoked: the intentionally huge denominator is never
    # constructed by this test or its oracle.
    with pytest.raises(ValueError):
        validate_pulsar_settings(
            "fold", {"frequency": 1.0, "reference_time": epoch, "nbin": 8}
        )


@pytest.mark.parametrize("frequency", [0.5, 0.1, 1.125])
@pytest.mark.parametrize("epoch", ["0", "0.100000000000000000001", "-0.125"])
def test_negative_and_gapped_gtis_use_exact_native_boundaries(frequency, epoch):
    gtis = np.asarray([[-1.125, -0.875], [-0.25, 0.375], [0.5, 1.0]])
    times = np.asarray([-2, -1.125, -1, -0.875, -0.25, 0, 0.1, 0.375, 0.5, 0.75, 1])
    result = compute_pulsar_fold(
        times, gtis, {"frequency": frequency, "reference_time": epoch, "nbin": 8}
    )
    expected = _counts(times, gtis, frequency, epoch, 8)
    np.testing.assert_array_equal(result["arrays"]["counts"], expected)
    np.testing.assert_allclose(
        result["arrays"]["exposure"],
        _exposure(gtis, frequency, epoch, 8),
        rtol=2e-14,
        atol=1e-16,
    )
    assert int(expected.sum()) == 7
    assert result["input_summary"]["selected_event_count"] == 7


@pytest.mark.parametrize("side", ["start", "stop"])
def test_phaseogram_outer_edges_cover_extended_precision_observing_window(side):
    if np.finfo(np.longdouble).nmant <= np.finfo(float).nmant:
        pytest.skip("This platform has no extended native timing precision")
    one = np.longdouble(1)
    step = np.ldexp(one, -60)
    if side == "stop":
        gtis = np.asarray([[np.longdouble(0), one + step]], dtype=np.longdouble)
        times = np.asarray([one + step / 2], dtype=np.longdouble)
    else:
        gtis = np.asarray([[one - step, np.longdouble(2)]], dtype=np.longdouble)
        times = np.asarray([one - step / 2], dtype=np.longdouble)
    result = compute_pulsar_phaseogram(
        times,
        gtis,
        {"frequency": 1.0, "reference_time": "0", "nbin": 8, "nt": 4},
    )
    arrays = result["arrays"]
    assert arrays["counts_matrix"].sum() == len(times)
    np.testing.assert_array_equal(arrays["counts"], _counts(times, gtis, 1.0, "0", 8))
    edges = [_binary(value) for value in arrays["time_edges"]]
    reference = Fraction(0)
    assert edges[0] <= _binary(gtis[0, 0]) - reference
    assert edges[-1] >= _binary(gtis[-1, 1]) - reference
    expected_matrix = np.zeros_like(arrays["counts_matrix"])
    for time in times:
        row = bisect_right(edges, _binary(time) - reference) - 1
        expected_matrix[row, int(_phase(time, 1.0, "0") * 8)] += 1
    np.testing.assert_array_equal(arrays["counts_matrix"], expected_matrix)


@pytest.mark.parametrize(
    "gtis,times,epoch",
    [
        ([[0.0, 0.1]], [np.nextafter(0.1, 0.0)], "-1000000"),
        ([[0.1, 1.0]], [np.nextafter(0.1, 1.0)], "-1000000.3"),
    ],
)
def test_phaseogram_outer_edges_do_not_drop_binary64_photons_after_epoch_shift(
    gtis, times, epoch
):
    gtis, times = np.asarray(gtis), np.asarray(times)
    result = compute_pulsar_phaseogram(
        times,
        gtis,
        {"frequency": 1e-6, "reference_time": epoch, "nbin": 8, "nt": 4},
    )
    arrays = result["arrays"]
    reference = Fraction(Decimal(epoch))
    assert arrays["counts_matrix"].sum() == 1
    assert _binary(arrays["time_edges"][0]) <= _binary(gtis[0, 0]) - reference
    assert _binary(arrays["time_edges"][-1]) >= _binary(gtis[-1, 1]) - reference
    np.testing.assert_array_equal(
        arrays["counts"], _counts(times, gtis, 1e-6, epoch, 8)
    )


def test_epoch_change_rotates_counts_and_exposure_consistently():
    times = np.asarray([0, 0.125, 0.25, 0.75, 1.0, 1.125, 1.5])
    gtis = np.asarray([[0, 0.8], [1, 1.7]])
    results = [
        compute_pulsar_fold(
            times, gtis, {"frequency": 2.0, "reference_time": epoch, "nbin": 16}
        )
        for epoch in ("0", "0.125")
    ]
    for key in ("counts", "exposure", "valid_exposure", "rate", "rate_error"):
        np.testing.assert_allclose(
            results[1]["arrays"][key],
            np.roll(results[0]["arrays"][key], -4),
            rtol=1e-14,
            atol=1e-15,
        )


def test_phaseogram_uses_actual_stored_internal_edges_after_large_epoch_shift():
    # This needs only binary64 native times. Adding the distant exact epoch
    # rounds the photon onto a stored edge, whose placement itself differs
    # from the ideal one-third partition. Its exact row is still recoverable.
    stored_edge = np.linspace(1e8, 1e8 + 1, 4)[1]
    photon = np.nextafter(stored_edge - 1e8, -np.inf)
    times = np.asarray([photon])
    result = compute_pulsar_phaseogram(
        times,
        np.asarray([[0.0, 1.0]]),
        {"frequency": 1.0, "reference_time": "-100000000", "nbin": 4, "nt": 3},
    )
    arrays = result["arrays"]
    edges = [_binary(value) for value in arrays["time_edges"]]
    exact_relative = _binary(photon) + 100000000
    expected_row = bisect_right(edges, exact_relative) - 1
    expected_phase = int(_phase(photon, 1.0, "-100000000") * 4)
    assert expected_row == 0
    expected = np.zeros((3, 4), dtype=np.int64)
    expected[expected_row, expected_phase] = 1
    np.testing.assert_array_equal(arrays["counts_matrix"], expected)


@pytest.mark.parametrize("nbin", [10, 12, 15, 24])
@pytest.mark.parametrize("photon", [0.3, 0.6, 0.7, 1 / 3])
def test_non_power_of_two_phase_bins_preserve_singleton_exact_membership(nbin, photon):
    times, gtis = np.asarray([photon]), np.asarray([[0.0, 1.0]])
    result = compute_pulsar_fold(
        times, gtis, {"frequency": 1.0, "reference_time": "0", "nbin": nbin}
    )
    np.testing.assert_array_equal(
        result["arrays"]["counts"], _counts(times, gtis, 1.0, "0", nbin)
    )
    assert result["arrays"]["counts"].sum() == 1
    assert np.all(result["arrays"]["counts"] >= 0)


@pytest.mark.parametrize("budget", ["grid", "events", "exposure"])
def test_admission_rejects_duplicate_grid_or_expensive_work_before_data_copy(budget):
    if budget == "grid":
        kind = "search"
        settings = {
            "frequency_min": 1.0,
            "frequency_max": np.nextafter(1.0, 2.0),
            "frequency_count": 3,
        }
        events, gtis = 1, 1
    elif budget == "events":
        kind = "search"
        settings = {
            "frequency_min": 1.0,
            "frequency_max": 2.0,
            "frequency_count": 8192,
            "method": "z2_n",
            "nharm": 16,
        }
        events, gtis = 1024, 1
    else:
        kind = "phaseogram"
        settings = {"frequency": 1.0, "nbin": 256, "nt": 512}
        events, gtis = 1, 1024
    with pytest.raises(ValueError):
        validate_pulsar_settings(kind, settings, events, gtis)


def test_strong_coherence_preserves_finite_asymptotic_log_tail():
    result = compute_pulsar_search(
        np.zeros(1000),
        np.asarray([[0.0, 1.0]]),
        {
            "frequency_min": 1.0,
            "frequency_max": 2.0,
            "frequency_count": 2,
            "method": "z2_n",
            "nharm": 2,
            "nbin": 8,
            "reference_time": "0",
        },
    )
    np.testing.assert_allclose(result["arrays"]["statistics"], [4000, 4000])
    # Chi-square4 survival is exp(-T/2)*(1+T/2), evaluated on the log scale.
    expected = -2000 + math.log1p(2000)
    np.testing.assert_allclose(
        result["inference"]["local_log_p_values"],
        [expected, expected],
        rtol=0,
        atol=1e-10,
    )
    assert result["inference"]["global_p_value"] is None


def test_nonuniform_phase_window_withholds_asymptotic_z2_probability():
    gtis = np.asarray([[0.0, 0.01], [1.0, 1.01]])
    times = np.concatenate([np.linspace(a, b, 80, endpoint=False) for a, b in gtis])
    result = compute_pulsar_search(
        times,
        gtis,
        {
            "frequency_min": 1.0,
            "frequency_max": 1.01,
            "frequency_count": 3,
            "method": "z2_n",
            "nharm": 2,
            "reference_time": "0",
            "nbin": 8,
        },
    )
    assert result["inference"]["local_p_values"] == [None] * 3
    assert result["inference"]["global_p_value"] is None
    assert result["inference"]["independent_trials"] is None


def test_source_digest_binds_nested_scientific_digest_metadata():
    from stingray import EventList

    from services.pulsar_products import capture_pulsar_source_snapshot

    events = EventList(time=np.asarray([0.1, 0.2]), gti=np.asarray([[0.0, 1.0]]))
    events.event_lineage = {
        "operation": "synthetic_parent",
        "parents": [{"source_digest": "a" * 64}],
    }
    identity = {
        "name": "events",
        "result_id": "independent-source-id",
        "backend_session_id": "independent-session",
    }
    original = capture_pulsar_source_snapshot(events, identity)
    events.event_lineage["parents"][0]["source_digest"] = "b" * 64
    altered = capture_pulsar_source_snapshot(events, identity)
    assert original["metadata"] != altered["metadata"]
    assert original["source_digest"] != altered["source_digest"]


@pytest.mark.parametrize("kind", ["fold", "search", "phaseogram"])
@pytest.mark.parametrize("historical_view", [False, True])
def test_saved_api_provenance_cannot_claim_an_unsupported_native_kernel(
    kind, historical_view
):
    from services.pulsar_products import (
        build_pulsar_view,
        validate_pulsar_product,
        validate_pulsar_view,
    )
    from tests.test_pulsar_independent_persistence import _make_product_state

    state, name = _make_product_state(kind)
    original = state.get_analysis_result(name)
    product = build_pulsar_view(original) if historical_view else deepcopy(original)
    product["public_api_calls"] = ["stingray.pulse.pulsar.this_api_does_not_exist"]
    validator = validate_pulsar_view if historical_view else validate_pulsar_product
    with pytest.raises(ValueError):
        validator(product)
