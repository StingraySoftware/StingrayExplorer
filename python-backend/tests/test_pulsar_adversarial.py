"""Independent adversarial Pulsar phase, GTI and admission regressions.

The oracles use native finite binary ratios, explicit decimal reference epochs,
and rational interval intersections. Production phase/exposure/validators do
not supply expected values. All time samples originate in the M82 PCA file.
"""

from bisect import bisect_right
from copy import deepcopy
from decimal import Decimal, localcontext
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
from tests.mission_rxte import local_epoch_events


@pytest.fixture(scope="module")
def arrivals():
    times = local_epoch_events().time
    times.flags.writeable = False
    return times


def _epoch_for_offset(time, offset):
    """Choose an exact reference so a measured photon lands on the target edge."""
    with localcontext() as context:
        context.prec = 100
        return str(Decimal.from_float(float(time)) - Decimal.from_float(float(offset)))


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
def test_negative_and_gapped_gtis_use_exact_native_boundaries(
    arrivals, frequency, epoch
):
    # Three disjoint selections, each beginning and ending exactly on a
    # measured photon. The middle interval straddles the rebased clock zero.
    times = arrivals[236:287]
    gtis = arrivals[[[237, 239], [264, 267], [283, 285]]]
    assert gtis[0, 1] < gtis[1, 0] < 0 < gtis[1, 1] < gtis[2, 0]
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
def test_phaseogram_outer_edges_cover_extended_precision_observing_window(
    arrivals, side
):
    if np.finfo(np.longdouble).nmant <= np.finfo(float).nmant:
        pytest.skip("This platform has no extended native timing precision")
    one = np.longdouble(1)
    step = np.ldexp(one, -60)
    # Re-express a real photon near a non-binary64 boundary by moving
    # the local origin. Demand that the translation be exactly reversible.
    measured = arrivals[np.searchsorted(arrivals, 0.5)]
    shift = measured - one + (-step / 2 if side == "stop" else step / 2)
    times = np.array([measured - shift], dtype=np.longdouble)
    assert _binary(times[0]) + _binary(shift) == _binary(measured)
    assert _binary(times[0]) != _binary(float(times[0]))
    if side == "stop":
        gtis = np.asarray([[np.longdouble(0), one + step]], dtype=np.longdouble)
    else:
        gtis = np.asarray([[one - step, np.longdouble(2)]], dtype=np.longdouble)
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
    "side,epoch",
    [("stop", "-1000000"), ("start", "-1000000.3")],
)
def test_phaseogram_outer_edges_do_not_drop_binary64_photons_after_epoch_shift(
    arrivals, side, epoch
):
    photon = float(arrivals[np.searchsorted(arrivals, 0)])
    times = np.asarray([photon])
    if side == "stop":
        edge = np.nextafter(photon, np.inf)
        gtis = np.asarray([[0, edge]])
    else:
        edge = np.nextafter(photon, -np.inf)
        gtis = np.asarray([[edge, 1]])
    exact = _binary(edge) - Fraction(epoch)
    rounded = _binary(float(exact))
    assert rounded < exact if side == "stop" else rounded > exact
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


def test_epoch_change_rotates_counts_and_exposure_consistently(arrivals):
    gtis = np.asarray([[0, 0.8], [1, 1.7]])
    times = arrivals[(arrivals >= 0) & (arrivals < 1.7)]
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


def test_phaseogram_uses_actual_stored_internal_edges_after_large_epoch_shift(arrivals):
    # This needs only binary64 native times. Adding the distant exact epoch
    # rounds the photon onto a stored edge, whose placement itself differs
    # from the ideal one-third partition. Its exact row is still recoverable.
    stored_edge = np.linspace(1e8, 1e8 + 1, 4)[1]
    measured = float(arrivals[np.searchsorted(arrivals, 0.3)])
    offset = np.nextafter(stored_edge - 1e8, -np.inf)
    shift = measured - offset
    photon = measured - shift
    assert _binary(photon) + _binary(shift) == _binary(measured)
    assert photon == offset and photon + 1e8 == stored_edge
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
@pytest.mark.parametrize("edge", [0.3, 0.6, 0.7, 1 / 3])
def test_non_power_of_two_phase_bins_preserve_singleton_exact_membership(
    arrivals, nbin, edge
):
    photon = float(arrivals[np.searchsorted(arrivals, edge)])
    times, gtis = np.asarray([photon]), np.asarray([[0.0, 1.0]])
    epoch = _epoch_for_offset(photon, edge)
    assert _phase(photon, 1.0, epoch) == _binary(edge)
    result = compute_pulsar_fold(
        times, gtis, {"frequency": 1.0, "reference_time": epoch, "nbin": nbin}
    )
    np.testing.assert_array_equal(
        result["arrays"]["counts"], _counts(times, gtis, 1.0, epoch, nbin)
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


@pytest.mark.parametrize("tick", [1, 32])
def test_strong_coherence_preserves_finite_asymptotic_log_tail(arrivals, tick):
    # Check 1 and 2 Hz on both a one-second clock and a single coarse tick.
    # This is an alias, not a significance claim. The service withholds
    # probabilities for quantized clocks (see test_pulsar_service).
    selected = arrivals[(arrivals >= 0) & (arrivals < 32)][:1000]
    assert len(np.unique(selected)) == 1000
    ticks = np.floor(selected / tick) * tick
    if tick == 32:
        assert (ticks == 0).all()
    else:
        assert len(np.unique(ticks)) > 1
    result = compute_pulsar_search(
        ticks,
        np.asarray([[0.0, 32.0]]),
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


def test_nonuniform_phase_window_withholds_asymptotic_z2_probability(arrivals):
    gtis = np.asarray([[0.0, 3.0], [32.0, 35.0]])
    times = np.asarray(_selected(arrivals, gtis))
    assert len(times) == 182
    result = compute_pulsar_search(
        times,
        gtis,
        {
            "frequency_min": 1 / 32,
            "frequency_max": 1.01 / 32,
            "frequency_count": 3,
            "method": "z2_n",
            "nharm": 2,
            "reference_time": "0",
            "nbin": 8,
        },
    )
    assert result["inference"]["local_p_values"] == [None] * 3
    assert (
        result["inference"]["local_probability_status"]
        == ["unavailable_nonuniform_phase_exposure"] * 3
    )
    assert result["inference"]["global_p_value"] is None
    assert result["inference"]["independent_trials"] is None


def test_source_digest_binds_nested_scientific_digest_metadata():
    from services.pulsar_products import capture_pulsar_source_snapshot
    from tests.test_pulsar_service import event_state

    state = event_state()
    events = state.get_event_data("photons")
    identity = {
        "name": "photons",
        "result_id": state.get_event_identity("photons"),
        "backend_session_id": state.session_id,
    }
    # Bind two independently captured selections into existing lineage.
    whole = capture_pulsar_source_snapshot(events, identity)
    narrower = capture_pulsar_source_snapshot(
        events.filter_energy_range([2, 8]), identity
    )
    assert narrower["source_digest"] != whole["source_digest"]
    parent = events.event_lineage["parents"][0]
    parent["source_digest"] = whole["source_digest"]
    original = capture_pulsar_source_snapshot(events, identity)
    parent["source_digest"] = narrower["source_digest"]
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
