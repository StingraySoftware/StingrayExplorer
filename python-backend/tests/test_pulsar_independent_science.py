"""Independent coherent-pulse, phase-exposure and search-statistic references.

Expected values below are constructed from rational interval intersections,
explicit event histograms and Fourier sums.  They do not call the production
phase, exposure, selection or search helpers, nor the corresponding Stingray
wrappers. RXTE PCA M82 photons supply all observation inputs. Deliberate
clock aliases exercise extreme statistics without implying a detection.
"""

from decimal import Decimal, localcontext
from fractions import Fraction
import math

import mpmath
import numpy as np
import pytest
from scipy.stats import chi2

from services.pulsar_math import (
    chi_square_log_survival,
    compute_pulsar_fold,
    compute_pulsar_phaseogram,
    compute_pulsar_search,
    validate_pulsar_settings,
)
from tests.mission_rxte import empty_pi_band, local_epoch_events


@pytest.fixture(scope="module")
def arrivals():
    events = local_epoch_events()
    assert events.gti[0, 0] < -1 and events.gti[0, 1] > 64
    events.time.flags.writeable = False
    return events.time


def _selected(times, gtis):
    mask = np.zeros(len(times), dtype=bool)
    for start, stop in gtis:
        mask |= (times >= start) & (times < stop)
    assert mask.any()
    return times[mask]


def _edge_epoch(photon, offset):
    # Keep the measured arrival unchanged. Move the phase reference so its
    # exact separation equals the binary64 representation of the test edge.
    with localcontext() as context:
        context.prec = 100
        epoch = str(
            Decimal.from_float(float(photon)) - Decimal.from_float(float(offset))
        )
    assert _rational(photon) - _rational(epoch) == _rational(offset)
    return epoch


def _rational(value):
    """Native numbers are binary rationals; explicit epoch strings are decimal."""
    if isinstance(value, str):
        return Fraction(value)
    if isinstance(value, (int, np.integer)):
        return Fraction(int(value))
    numerator, denominator = value.as_integer_ratio()
    return Fraction(numerator, denominator)


def _exact_phase(time, frequency, reference_time):
    cycles = (_rational(time) - _rational(reference_time)) * _rational(frequency)
    return cycles - math.floor(cycles)


def _phase_histogram(times, frequency, reference_time, nbin):
    counts = np.zeros(nbin, dtype=np.int64)
    for time in times:
        index = math.floor(_exact_phase(time, frequency, reference_time) * nbin)
        counts[index] += 1
    return counts


def _exposure_reference(gtis, frequency, reference_time, nbin):
    """Integrate phase-bin/GTI intersections exactly in rational arithmetic.

    This deliberately enumerates cycles and phase bins.  Its small-fixture
    workload is independent of the production kernel's O(GTI * phase-bin)
    cumulative-exposure algorithm.
    """
    frequency = _rational(frequency)
    reference_time = _rational(reference_time)
    result = [Fraction(0) for _ in range(nbin)]
    for begin, end in gtis:
        begin, end = _rational(begin), _rational(end)
        first_cycle = math.floor((begin - reference_time) * frequency) - 1
        last_cycle = math.ceil((end - reference_time) * frequency) + 1
        for cycle in range(first_cycle, last_cycle + 1):
            for phase_bin in range(nbin):
                bin_begin = (
                    reference_time
                    + (Fraction(cycle) + Fraction(phase_bin, nbin)) / frequency
                )
                bin_end = bin_begin + 1 / (frequency * nbin)
                overlap = min(end, bin_end) - max(begin, bin_begin)
                if overlap > 0:
                    result[phase_bin] += overlap
    return np.asarray([float(value) for value in result])


def _fourier_statistic(times, frequency, reference_time, harmonics):
    phases = np.asarray(
        [float(_exact_phase(time, frequency, reference_time)) for time in times]
    )
    terms = []
    for harmonic in range(1, harmonics + 1):
        angle = 2 * np.pi * harmonic * phases
        cosine = math.fsum(np.cos(angle))
        sine = math.fsum(np.sin(angle))
        terms.append(cosine * cosine + sine * sine)
    return 2 * math.fsum(terms) / len(times)


def _quarter_second_ticks(arrivals):
    # The 4 Hz alias is known exactly from the imposed time resolution.
    # This tests the kernel only. A coarse clock cannot establish a pulsar.
    measured = _selected(arrivals, [[0.0, 64.0]])
    ticks = np.floor(measured * 4) / 4
    assert len(measured) == 2198 and np.all((measured - ticks) < 0.25)
    return ticks


def _fold_settings(**changes):
    return {"frequency": 2.0, "nbin": 8, "reference_time": "0", **changes}


def _search_settings(**changes):
    return {
        "frequency_min": 1.0,
        "frequency_max": 3.0,
        "frequency_count": 9,
        "method": "z2_n",
        "nbin": 32,
        "nharm": 2,
        "reference_time": "0",
        **changes,
    }


@pytest.mark.parametrize("frequency", [0.125, 0.7, 2.0, 7.125])
@pytest.mark.parametrize("nbin", [4, 8, 17])
def test_fold_counts_and_full_declared_exposure_match_rational_intersections(
    arrivals, frequency, nbin
):
    gtis = np.asarray([[-0.125, 0.375], [0.625, 1.3125]])
    times = _selected(arrivals, gtis)
    reference = "0.0625"
    result = compute_pulsar_fold(
        times,
        gtis,
        _fold_settings(frequency=frequency, nbin=nbin, reference_time=reference),
    )
    arrays = result["arrays"]
    expected_counts = _phase_histogram(times, frequency, reference, nbin)
    expected_exposure = _exposure_reference(gtis, frequency, reference, nbin)
    np.testing.assert_array_equal(arrays["counts"], expected_counts)
    np.testing.assert_allclose(
        arrays["exposure"], expected_exposure, rtol=2e-13, atol=2e-15
    )
    assert np.sum(arrays["counts"]) == len(times)
    assert np.sum(arrays["exposure"]) == pytest.approx(1.1875, abs=2e-14)
    valid = expected_exposure > 0
    np.testing.assert_array_equal(arrays["valid_exposure"], valid)
    np.testing.assert_allclose(
        np.asarray(arrays["rate"])[valid],
        expected_counts[valid] / expected_exposure[valid],
    )
    np.testing.assert_allclose(
        np.asarray(arrays["rate_error"])[valid],
        np.sqrt(expected_counts[valid]) / expected_exposure[valid],
    )


@pytest.mark.parametrize("offset", [0.1, 0.2, 0.3, 0.4, 0.6, 0.7])
def test_exact_binary_boundary_photons_are_not_rounded_into_another_phase_bin(
    arrivals, offset
):
    times = _selected(arrivals, [[0.0, 1.0]])
    photon = times[np.searchsorted(times, offset)]
    reference = _edge_epoch(photon, offset)
    result = compute_pulsar_fold(
        times, [[0.0, 1.0]], _fold_settings(frequency=10.0, reference_time=reference)
    )
    expected = _phase_histogram(times, 10.0, reference, 8)
    if offset == 0.3:
        # Binary64 0.3 is just below 3/10, so this photon precedes phase 1.
        assert _exact_phase(photon, 10.0, reference) > Fraction(7, 8)
    np.testing.assert_array_equal(result["arrays"]["counts"], expected)


def test_explicit_decimal_reference_epoch_does_not_round_through_float64(arrivals):
    origin = 1_000_000_000_000.0
    # A clock this large has a 2^-13 s tick. Compare the same represented
    # photon timestamps under two different interpretations of the epoch.
    times = origin + _selected(arrivals, [[0.0, 1.0]]).astype(np.float64)
    reference = "1000000000000.0001"
    result = compute_pulsar_fold(
        times,
        [[origin, origin + 1]],
        _fold_settings(frequency=1000.0, nbin=16, reference_time=reference),
    )
    expected = _phase_histogram(times, 1000.0, reference, 16)
    np.testing.assert_array_equal(result["arrays"]["counts"], expected)
    assert not np.array_equal(
        expected, _phase_histogram(times, 1000.0, float(reference), 16)
    )


def test_default_reference_epoch_preserves_exact_binary_gti_start(arrivals):
    times = _selected(arrivals, [[0.0, 0.5]])
    gtis = np.asarray([[times[0], times[0] + 0.5]])
    result = compute_pulsar_fold(
        times, gtis, _fold_settings(frequency=10.0, reference_time=None)
    )
    reference = result["settings"]["reference_time"]
    assert Fraction(reference) == _rational(gtis[0, 0])
    np.testing.assert_array_equal(
        result["arrays"]["counts"], _phase_histogram(times, 10.0, gtis[0, 0], 8)
    )


def test_translation_of_clock_origin_and_reference_epoch_preserves_all_products(
    arrivals,
):
    gtis = np.asarray([[0.0, 0.75], [1.0, 2.0]])
    origin = 2.0**40
    # Use the same binary64 resolution on both clocks.
    measured = _selected(arrivals, gtis).astype(np.float64)
    times = (measured + origin) - origin
    assert np.max(np.abs(times - measured)) <= np.spacing(origin) / 2
    low = compute_pulsar_phaseogram(
        times, gtis, {**_fold_settings(reference_time="0.125"), "nt": 4}
    )
    high = compute_pulsar_phaseogram(
        times + origin,
        gtis + origin,
        {**_fold_settings(reference_time=str(int(origin)) + ".125"), "nt": 4},
    )
    for key in (
        "counts",
        "exposure",
        "rate",
        "rate_error",
        "valid_exposure",
        "counts_matrix",
        "exposure_matrix",
        "rate_matrix",
        "rate_error_matrix",
        "valid_exposure_matrix",
    ):
        np.testing.assert_allclose(
            high["arrays"][key], low["arrays"][key], equal_nan=True
        )


def test_half_open_gtis_merge_touching_edges_without_double_count_or_final_event_loss(
    arrivals,
):
    times = _selected(arrivals, [[0.0, 2.0]])
    start, boundary, stop = times[[1, 3, 6]]
    result = compute_pulsar_fold(
        times, [[start, boundary], [boundary, stop]], _fold_settings()
    )
    kept = times[1:6]
    np.testing.assert_array_equal(
        result["arrays"]["counts"], _phase_histogram(kept, 2.0, "0", 8)
    )
    assert sum(result["arrays"]["counts"]) == 5
    assert sum(result["arrays"]["exposure"]) == pytest.approx(stop - start)


@pytest.mark.parametrize("count", [0, 1])
def test_zero_and_singleton_events_preserve_exposure_without_stingray_index_error(
    arrivals,
    count,
):
    times = (
        _selected(arrivals, [[0.0, 1.0]])[:1]
        if count
        else empty_pi_band([[0.0, 1.0]]).time
    )
    # Stingray stores an empty PI selection as time=None.
    assert (0 if times is None else len(times)) == count
    result = compute_pulsar_fold(times, [[0.0, 1.0]], _fold_settings(frequency=1.0))
    assert sum(result["arrays"]["counts"]) == count
    np.testing.assert_allclose(result["arrays"]["exposure"], np.full(8, 0.125))


def test_unobserved_phase_bins_are_masked_and_never_made_zero_flux(arrivals):
    result = compute_pulsar_fold(
        _selected(arrivals, [[0.0, 0.125]]),
        [[0.0, 0.125]],
        _fold_settings(frequency=1.0),
    )
    np.testing.assert_array_equal(
        result["arrays"]["valid_exposure"], [True] + [False] * 7
    )
    np.testing.assert_allclose(result["arrays"]["exposure"], [0.125] + [0.0] * 7)
    assert sum(result["arrays"]["counts"]) == 2


def test_phaseogram_counts_and_exposure_match_independent_two_dimensional_integrals(
    arrivals,
):
    gtis = np.asarray([[0.0, 0.5], [1.0, 2.0]])
    times = _selected(arrivals, gtis)
    frequency, reference, nbin = 1.5, "0.125", 8
    result = compute_pulsar_phaseogram(
        times,
        gtis,
        _fold_settings(frequency=frequency, reference_time=reference, nbin=nbin, nt=4),
    )
    arrays = result["arrays"]
    edges = np.asarray(arrays["time_edges"]) + float(reference)
    assert len(edges) == 5
    expected_counts = []
    expected_exposure = []
    for begin, end in zip(edges[:-1], edges[1:]):
        in_bin = (times >= begin) & (times < end)
        expected_counts.append(
            _phase_histogram(times[in_bin], frequency, reference, nbin)
        )
        intersections = [
            (max(begin, start), min(end, stop))
            for start, stop in gtis
            if min(end, stop) > max(begin, start)
        ]
        expected_exposure.append(
            _exposure_reference(intersections, frequency, reference, nbin)
        )
    np.testing.assert_array_equal(arrays["counts_matrix"], expected_counts)
    np.testing.assert_allclose(arrays["exposure_matrix"], expected_exposure, atol=2e-14)
    np.testing.assert_array_equal(
        np.sum(arrays["counts_matrix"], axis=0), arrays["counts"]
    )
    np.testing.assert_allclose(
        np.sum(arrays["exposure_matrix"], axis=0), arrays["exposure"], atol=2e-14
    )
    assert np.sum(arrays["counts_matrix"]) == len(times)


@pytest.mark.parametrize("harmonics", [1, 2, 4])
def test_z2_search_matches_unbinned_fourier_sum_at_every_frequency(arrivals, harmonics):
    times = _selected(arrivals, [[0.0, 8.0]])
    settings = _search_settings(
        frequency_min=3.5, frequency_max=4.5, frequency_count=9, nharm=harmonics
    )
    result = compute_pulsar_search(times, [[0.0, 8.0]], settings)
    frequencies = np.linspace(3.5, 4.5, 9)
    expected = [
        _fourier_statistic(times, frequency, "0", harmonics)
        for frequency in frequencies
    ]
    np.testing.assert_array_equal(result["arrays"]["frequencies"], frequencies)
    np.testing.assert_allclose(
        result["arrays"]["statistics"], expected, rtol=2e-12, atol=2e-12
    )
    assert frequencies[np.argmax(result["arrays"]["statistics"])] == 3.875
    assert frequencies[np.argmax(expected)] == 3.875


def test_epoch_folding_search_matches_pearson_count_statistic_including_last_photon(
    arrivals,
):
    times = _selected(arrivals, [[0.0, 2.0]])
    settings = _search_settings(method="epoch_folding", nbin=8, frequency_count=5)
    result = compute_pulsar_search(times, [[0.0, 2.0]], settings)
    expected_profiles = np.asarray(
        [
            _phase_histogram(times, frequency, "0", 8)
            for frequency in np.linspace(1, 3, 5)
        ]
    )
    expected = np.sum(
        (expected_profiles - len(times) / 8) ** 2 / (len(times) / 8), axis=1
    )
    np.testing.assert_array_equal(result["arrays"]["count_profiles"], expected_profiles)
    np.testing.assert_allclose(result["arrays"]["statistics"], expected, atol=1e-13)
    np.testing.assert_array_equal(
        np.sum(result["arrays"]["count_profiles"], axis=1), len(times)
    )


def test_known_clock_alias_is_recovered_over_a_resolved_frequency_grid(arrivals):
    times = _quarter_second_ticks(arrivals)
    result = compute_pulsar_search(
        times,
        [[0.0, 64.0]],
        _search_settings(
            frequency_min=3.75, frequency_max=4.25, frequency_count=33, nharm=1
        ),
    )
    arrays = result["arrays"]
    assert arrays["frequencies"][np.argmax(arrays["statistics"])] == 4.0
    expected = [_fourier_statistic(times, f, "0", 1) for f in arrays["frequencies"]]
    np.testing.assert_allclose(arrays["statistics"], expected, rtol=2e-12, atol=2e-12)
    assert max(arrays["statistics"]) == pytest.approx(2 * len(times))
    assert max(arrays["statistics"]) > 1000
    folded = compute_pulsar_fold(
        times, [[0.0, 64.0]], _fold_settings(frequency=4, nbin=16)
    )
    assert sum(folded["arrays"]["counts"]) == len(times)
    np.testing.assert_allclose(folded["arrays"]["exposure"], np.full(16, 4.0))


def test_uneven_phase_exposure_never_receives_naive_chi_square_probability(arrivals):
    gtis = [[0.0, 0.125], [1.0, 1.125], [2.0, 2.125]]
    times = _selected(arrivals, gtis)
    result = compute_pulsar_search(
        times,
        gtis,
        _search_settings(frequency_min=1.0, frequency_max=2.0, frequency_count=3),
    )
    assert not bool(result["arrays"]["phase_exposure_uniform"][0])
    assert result["inference"]["local_p_values"][0] is None
    assert result["inference"]["global_p_value"] is None


def test_search_does_not_invent_global_significance_from_oversampled_grid_length(
    arrivals,
):
    times = _selected(arrivals, [[0.0, 8.0]])
    result = compute_pulsar_search(
        times,
        [[0.0, 8.0]],
        _search_settings(frequency_min=2, frequency_max=2.125, frequency_count=65),
    )
    assert result["inference"]["global_p_value"] is None


@pytest.mark.parametrize("frequency", [0, -1, np.nan, np.inf, -np.inf, True])
def test_nonphysical_fold_frequency_is_rejected_before_scientific_calculation(
    arrivals,
    frequency,
):
    times = _selected(arrivals, [[0.0, 1.0]])
    with pytest.raises(ValueError):
        compute_pulsar_fold(times, [[0.0, 1.0]], _fold_settings(frequency=frequency))


@pytest.mark.parametrize(
    "changes",
    [
        {"frequency_min": 0},
        {"frequency_max": float("inf")},
        {"frequency_min": 4, "frequency_max": 3},
        {"frequency_count": 8193},
        {"frequency_count": True},
        {"nharm": 0},
        {"nharm": 17},
        {"nbin": 3},
        {"nbin": 257},
        {"method": "unspecified"},
    ],
)
def test_search_controls_and_resource_limits_are_strictly_validated(arrivals, changes):
    with pytest.raises(ValueError):
        validate_pulsar_settings(
            "search", _search_settings(**changes), n_events=len(arrivals), n_gtis=1
        )


def test_empty_search_is_explicitly_refused_instead_of_nan_statistic():
    events = empty_pi_band([[0.0, 1.0]])
    with pytest.raises(ValueError, match="at least one photon"):
        compute_pulsar_search(events.time, events.gti, _search_settings())


@pytest.mark.parametrize("method", ["epoch_folding", "z2_n"])
def test_dense_complete_cycle_local_probabilities_match_declared_chi_square_null(
    arrivals,
    method,
):
    times = _selected(arrivals, [[0.0, 16.0]])
    result = compute_pulsar_search(
        times,
        [[0.0, 16.0]],
        _search_settings(
            method=method, frequency_min=1, frequency_max=2, frequency_count=3, nbin=8
        ),
    )
    dof = 7 if method == "epoch_folding" else 4
    np.testing.assert_allclose(
        result["inference"]["local_p_values"],
        chi2.sf(result["arrays"]["statistics"], dof),
        rtol=3e-13,
    )
    np.testing.assert_allclose(
        result["inference"]["local_log_p_values"],
        chi2.logsf(result["arrays"]["statistics"], dof),
        rtol=3e-13,
    )
    assert result["inference"]["global_p_value"] is None


def test_uniform_phase_histogram_exposure_does_not_prove_continuous_phase_uniformity(
    arrivals,
):
    gtis = [[index / 8, index / 8 + 1 / 16] for index in range(8)]
    times = _selected(arrivals, gtis)
    result = compute_pulsar_search(
        times,
        gtis,
        _search_settings(
            frequency_min=1, frequency_max=2, frequency_count=2, nbin=8, nharm=8
        ),
    )
    np.testing.assert_allclose(
        result["arrays"]["exposure_profiles"][0], np.full(8, 1 / 16)
    )
    assert bool(result["arrays"]["phase_exposure_uniform"][0])
    assert result["inference"]["local_p_values"][0] is None


def test_exact_unbinned_z_statistic_is_independent_of_display_phase_bin_count(arrivals):
    times = _selected(arrivals, [[0.0, 8.0]])
    first = compute_pulsar_search(
        times,
        [[0.0, 8.0]],
        _search_settings(nbin=4, nharm=8),
    )
    second = compute_pulsar_search(
        times,
        [[0.0, 8.0]],
        _search_settings(nbin=256, nharm=8),
    )
    np.testing.assert_array_equal(
        first["arrays"]["statistics"], second["arrays"]["statistics"]
    )


@pytest.mark.parametrize(
    "gtis",
    [
        None,
        [],
        [[1.0, 0.0]],
        [[0.0, 0.0]],
        [[0.0, np.inf]],
        [[0.0, 1.0, 2.0]],
        [[0.0, 1.0], [0.5, 1.5]],
    ],
)
def test_invalid_or_ambiguous_observation_windows_are_refused(arrivals, gtis):
    times = _selected(arrivals, [[0.0, 1.0]])
    with pytest.raises(ValueError):
        compute_pulsar_fold(times, gtis, _fold_settings())


@pytest.mark.parametrize("time", [np.nan, np.inf, -np.inf])
def test_nonfinite_photon_times_are_refused_instead_of_disappearing(arrivals, time):
    # Corrupt one value in a detached selection. The published file stays intact.
    damaged = _selected(arrivals, [[0.0, 1.0]])
    damaged[1] = time
    with pytest.raises(ValueError, match="finite"):
        compute_pulsar_fold(damaged, [[0.0, 1.0]], _fold_settings())


def test_search_workload_is_rejected_before_allocating_its_trial_matrices(arrivals):
    assert len(arrivals) * 8192 * 16 > 100_000_000
    with pytest.raises(ValueError, match="event-frequency-harmonic work budget"):
        validate_pulsar_settings(
            "search",
            _search_settings(frequency_count=8192, nharm=16),
            n_events=len(arrivals),
            n_gtis=1,
        )


def test_scientific_calculations_do_not_mutate_input_photons_or_gtis(arrivals):
    times = _selected(arrivals, [[0.0, 2.0]])
    gtis = np.asarray([[0.0, 0.5], [1.0, 2.0]])
    original_times, original_gtis = times.copy(), gtis.copy()
    compute_pulsar_fold(times, gtis, _fold_settings())
    compute_pulsar_phaseogram(times, gtis, _fold_settings(nt=4))
    compute_pulsar_search(times, gtis, _search_settings())
    np.testing.assert_array_equal(times, original_times)
    np.testing.assert_array_equal(gtis, original_gtis)


@pytest.mark.parametrize("origin", [0.0, 1_000_000_000_000.0])
@pytest.mark.parametrize("epoch_fraction", ["0.0003", "0.3", "0.7"])
def test_phaseogram_decimal_epoch_keeps_exact_gti_start_photon(
    arrivals, origin, epoch_fraction
):
    reference = epoch_fraction if origin == 0 else str(int(origin)) + epoch_fraction[1:]
    measured = _selected(arrivals, [[0.0, 1.0]])[[0, -1]].astype(np.float64)
    times = (measured - measured[0]) + origin
    assert times[0] == origin < times[1] < origin + 1
    gtis = np.asarray([[origin, origin + 1]])
    result = compute_pulsar_phaseogram(
        times, gtis, _fold_settings(frequency=1, nbin=8, nt=4, reference_time=reference)
    )
    expected = _phase_histogram(times, 1.0, reference, 8)
    np.testing.assert_array_equal(result["arrays"]["counts"], expected)
    np.testing.assert_array_equal(
        result["arrays"]["counts_matrix"].sum(axis=0), expected
    )
    np.testing.assert_allclose(
        result["arrays"]["exposure_matrix"].sum(axis=0), np.full(8, 0.125)
    )
    assert result["arrays"]["counts_matrix"].sum() == 2


def test_strong_clock_alias_preserves_finite_log_probability_after_linear_underflow(
    arrivals,
):
    times = _quarter_second_ticks(arrivals)
    result = compute_pulsar_search(
        times,
        [[0.0, 64.0]],
        _search_settings(frequency_min=3, frequency_max=4, frequency_count=2, nharm=1),
    )
    statistic = result["arrays"]["statistics"][1]
    assert statistic == pytest.approx(2 * len(times))
    assert statistic > 1600
    assert result["inference"]["local_p_values"][1] == 0.0
    assert result["inference"]["local_log_p_values"][1] == pytest.approx(
        -statistic / 2, abs=1e-10
    )
    assert any("underflow" in warning.lower() for warning in result["warnings"])


def test_disjoint_m82_windows_match_independent_z2_sums_and_scale(arrivals):
    # Empirical diagnostic only. This observation is not known to be an
    # independent homogeneous Poisson process. Test one full cycle in
    # each non-overlapping half-second interval, with no phase scrambling.
    statistics = []
    for index in range(128):
        gtis = [[index / 2, (index + 1) / 2]]
        times = _selected(arrivals, gtis)
        result = compute_pulsar_search(
            times,
            gtis,
            _search_settings(
                frequency_min=2, frequency_max=4, frequency_count=2, nharm=2
            ),
        )
        expected = [_fourier_statistic(times, f, "0", 2) for f in (2, 4)]
        np.testing.assert_allclose(
            result["arrays"]["statistics"], expected, rtol=2e-12, atol=2e-12
        )
        statistics.append(result["arrays"]["statistics"][0])
    # Retain the chi-square(4) scale check as a broad diagnostic.
    expected_mean, expected_variance = 4.0, 8.0
    six_standard_errors = 6 * np.sqrt(expected_variance / len(statistics))
    assert abs(np.mean(statistics) - expected_mean) < six_standard_errors
    assert 0.5 * expected_variance < np.var(statistics, ddof=1) < 2 * expected_variance


@pytest.mark.parametrize("degrees", [2, 3, 7, 32, 255])
@pytest.mark.parametrize("statistic", [1600.0, 1_000_000.0])
def test_extreme_chi_square_log_tails_match_high_precision_incomplete_gamma(
    degrees, statistic
):
    # mpmath is already present in the locked scientific environment. Its
    # arbitrary-precision incomplete-gamma evaluation is independent of the
    # production integer/half-integer recurrence and float64 underflow path.
    with mpmath.workdps(70):
        shape = mpmath.mpf(degrees) / 2
        upper = mpmath.gammainc(shape, mpmath.mpf(statistic) / 2, mpmath.inf)
        expected = float(mpmath.log(upper / mpmath.gamma(shape)))
    actual = chi_square_log_survival(statistic, degrees)
    assert np.isfinite(actual)
    assert actual == pytest.approx(expected, rel=3e-15, abs=2e-10)


@pytest.mark.parametrize("nbin", [5, 6, 7, 10, 11, 17, 31, 63, 100, 255])
@pytest.mark.parametrize("relative_index", [1, 2, 3])
def test_singleton_at_non_dyadic_phase_bin_edge_has_one_nonnegative_count(
    arrivals, nbin, relative_index
):
    index = (1, nbin // 2, nbin - 1)[relative_index - 1]
    times = _selected(arrivals, [[0.0, 1.0]])[:1]
    reference = _edge_epoch(times[0], index / nbin)
    result = compute_pulsar_fold(
        times,
        [[0.0, 1.0]],
        _fold_settings(frequency=1.0, nbin=nbin, reference_time=reference),
    )
    expected = _phase_histogram(times, 1.0, reference, nbin)
    np.testing.assert_array_equal(result["arrays"]["counts"], expected)
    assert np.all(np.asarray(result["arrays"]["counts"]) >= 0)
    assert np.sum(result["arrays"]["counts"]) == 1


@pytest.mark.parametrize("nbin", [5, 6, 7, 10, 11, 17, 31, 63, 100, 255])
def test_non_dyadic_edges_agree_between_raw_fold_and_full_phaseogram(arrivals, nbin):
    times = _selected(arrivals, [[0.0, 1.0]])
    # Sweep the phase origin over both common floating-point representations
    # of each edge, leaving the full measured one-second sample unchanged.
    offsets = np.union1d(
        np.arange(1, nbin) / nbin,
        np.r_[np.linspace(0, 1, nbin + 1)[1:-1], 0.3, 0.6, 0.7],
    )
    for offset in offsets:
        reference = _edge_epoch(times[0], offset)
        _check_fold_edge(times, nbin, reference)


def _check_fold_edge(times, nbin, reference):
    settings = _fold_settings(frequency=1.0, nbin=nbin, reference_time=reference)
    expected = _phase_histogram(times, 1.0, reference, nbin)
    folded = compute_pulsar_fold(times, [[0.0, 1.0]], settings)
    phaseogram = compute_pulsar_phaseogram(times, [[0.0, 1.0]], {**settings, "nt": 3})
    np.testing.assert_array_equal(folded["arrays"]["counts"], expected)
    np.testing.assert_array_equal(phaseogram["arrays"]["counts"], expected)
    np.testing.assert_array_equal(
        phaseogram["arrays"]["counts_matrix"].sum(axis=0), expected
    )
    assert np.all(np.asarray(phaseogram["arrays"]["counts_matrix"]) >= 0)


@pytest.mark.parametrize("nbin", [5, 6, 7, 10, 11, 17, 31, 63, 100, 255])
@pytest.mark.parametrize("method", ["epoch_folding", "z2_n"])
def test_non_dyadic_edges_preserve_exact_profiles_across_frequency_search(
    arrivals, nbin, method
):
    times = _selected(arrivals, [[0.0, 1.0]])
    for offset in np.union1d(np.arange(1, nbin) / nbin, [0.3, 0.6, 0.7]):
        reference = _edge_epoch(times[0], offset)
        _check_search_edge(times, nbin, method, reference)


def _check_search_edge(times, nbin, method, reference):
    result = compute_pulsar_search(
        times,
        [[0.0, 1.0]],
        _search_settings(
            frequency_min=1.0,
            frequency_max=2.0,
            frequency_count=3,
            method=method,
            reference_time=reference,
            nbin=nbin,
        ),
    )
    expected = [
        _phase_histogram(times, frequency, reference, nbin)
        for frequency in result["arrays"]["frequencies"]
    ]
    np.testing.assert_array_equal(result["arrays"]["count_profiles"], expected)
    assert np.all(np.asarray(result["arrays"]["count_profiles"]) >= 0)
    if method == "epoch_folding":
        expected = np.asarray(expected)
        mean = len(times) / nbin
        statistics = np.sum((expected - mean) ** 2 / mean, axis=1)
    else:
        statistics = [
            _fourier_statistic(times, frequency, reference, 2)
            for frequency in result["arrays"]["frequencies"]
        ]
    np.testing.assert_allclose(
        result["arrays"]["statistics"], statistics, rtol=2e-12, atol=2e-12
    )
