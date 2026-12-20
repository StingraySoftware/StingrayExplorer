"""Measured RXTE count/GTI Fourier references for the Simulator's native PSD path.

Expected segment membership is enumerated from integer bin geometry, not from
Stingray's segment iterator. Fourier powers and all normalization factors are
calculated directly with NumPy so an upstream selection error cannot validate
itself. These fixtures deliberately contain gaps and discarded observed tails.
"""

from functools import lru_cache
import os
import sys
import warnings

import numpy as np
import pytest
from stingray import AveragedPowerspectrum, Lightcurve
from stingray.gti import bin_intervals_from_gtis
from tests.mission_rxte import observed_window, empty_pi_band


DT = 0.125
SEGMENT_BINS = 16
SEGMENT_SECONDS = DT * SEGMENT_BINS
NORMALIZATIONS = ("leahy", "frac", "abs", "none")
CASES = (
    "contiguous",
    "gapped_with_partial_tail",
    "unused_bins_have_measured_counts",
    "short_gti_with_partial_tail",
    "individual_zero_bins",
    "touching_gtis_with_partial_tails",
    "shifted_aligned_gti",
)


@lru_cache(maxsize=1)
def _measured_window():
    return observed_window(((0, 12),))


def _geometry(case, *, dt=DT, segment_bins=SEGMENT_BINS, pi=None):
    observation = _measured_window()
    size = 80
    gtis = [(0, 80)]
    if case in {"gapped_with_partial_tail", "unused_bins_have_measured_counts"}:
        gtis = [(0, 40), (48, 80)]
    elif case == "short_gti_with_partial_tail":
        gtis = [(0, 12), (16, 36)]
    elif case == "individual_zero_bins":
        size = 64
        gtis = [(0, 64)]
        pi = (0, 10)
    elif case == "touching_gtis_with_partial_tails":
        # Touching intervals preserve two separate segment origins. Their
        # union must not silently become one uninterrupted FFT schedule.
        gtis = [(0, 24), (24, 64)]
    elif case == "shifted_aligned_gti":
        gtis = [(1, 33)]
    photons = observation.time
    if pi is not None:
        photons = photons[(observation.pi >= pi[0]) & (observation.pi < pi[1])]
    counts = np.histogram(photons, bins=np.arange(size + 1) * dt)[0]
    if case == "individual_zero_bins":
        assert np.count_nonzero(counts == 0) > 0
    times = (np.arange(len(counts), dtype=np.float64) + 0.5) * dt
    observed = np.zeros(len(counts), dtype=bool)
    starts = []
    for lower, upper in gtis:
        observed[lower:upper] = True
        starts.extend(range(lower, upper - segment_bins + 1, segment_bins))
    members = np.asarray(
        [np.arange(start, start + segment_bins, dtype=np.int64) for start in starts]
    )
    if case == "unused_bins_have_measured_counts":
        # The observed tail [4, 5) and the observing gap [5, 6) are distinct,
        # but neither belongs to a complete Fourier segment.
        used = np.zeros(len(counts), dtype=bool)
        used[members] = True
        assert np.sum(counts[~used]) > 0
    return times, counts, np.asarray(gtis, dtype=np.float64) * dt, observed, members


def _independent_fourier(counts, members, norm, *, dt=DT, segment_bins=SEGMENT_BINS):
    segments = counts[members]
    positive = np.fft.fftfreq(segment_bins, dt) > 0
    raw = np.mean(np.abs(np.fft.fft(segments, axis=1)[:, positive]) ** 2, axis=0)
    mean_counts = segments.mean()
    factors = {
        "leahy": 2.0 / (segment_bins * mean_counts),
        "frac": 2.0 * dt / (segment_bins * mean_counts**2),
        "abs": 2.0 / (segment_bins * dt),
        "none": 1.0,
    }
    return raw, raw * factors[norm]


WINDOWS_COUNT_FLOAT_WARNING = (
    "On Windows, the size of an integer is 32 bits. "
    "To avoid integer overflow, I'm converting the input array to float"
)


def measured_count_lightcurve(times, counts, gtis, *, dt):
    """Direct Stingray construction with an exact measured-count storage check."""
    assert counts.dtype == np.dtype(np.int64)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        curve = Lightcurve(
            times, counts, dt=dt, gti=gtis, input_counts=True,
            err_dist="poisson", skip_checks=False,
        )
    advisory = [
        str(item.message) for item in caught
        if str(item.message) == WINDOWS_COUNT_FLOAT_WARNING
    ]
    if advisory:
        # Stingray's Windows constructor deliberately converts integer
        # counts to binary64. These measured counts are exactly representable;
        # retain both the integer source and the actual upstream advisory.
        assert os.name == "nt" and advisory == [WINDOWS_COUNT_FLOAT_WARNING]
        assert curve.counts.dtype == np.dtype(np.float64)
        assert np.all((counts >= 0) & (counts <= 2**53))
        np.testing.assert_array_equal(curve.counts.astype(counts.dtype), counts)
    else:
        assert curve.counts.dtype == np.dtype(np.int64)
    np.testing.assert_array_equal(curve.counts, counts)
    return curve, advisory


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("compact_observation", [False, True])
@pytest.mark.parametrize("norm", NORMALIZATIONS)
def test_actual_count_psd_matches_independent_complete_segment_fft(
    case, compact_observation, norm
):
    times, counts, gtis, observed, members = _geometry(case)
    selected = observed if compact_observation else np.ones(len(counts), dtype=bool)
    original_counts = counts.copy()
    lightcurve, _ = measured_count_lightcurve(
        times[selected], counts[selected], gtis, dt=DT
    )
    spectrum = AveragedPowerspectrum.from_lightcurve(
        lightcurve,
        segment_size=SEGMENT_SECONDS,
        norm=norm,
        use_common_mean=True,
        silent=True,
    )
    raw, normalized = _independent_fourier(counts, members, norm)
    np.testing.assert_array_equal(counts, original_counts)
    np.testing.assert_array_equal(lightcurve.counts, counts[selected])
    np.testing.assert_array_equal(lightcurve.gti, gtis)
    assert lightcurve.err_dist == "poisson"
    assert np.ndim(spectrum.m) == 0
    assert spectrum.m == len(members)
    assert spectrum.n == SEGMENT_BINS
    assert spectrum.dt == DT
    assert spectrum.df == 1.0 / SEGMENT_SECONDS
    assert spectrum.norm == norm
    assert spectrum.nphots == counts[members].sum(axis=1).mean()
    np.testing.assert_array_equal(
        spectrum.freq, np.arange(1, SEGMENT_BINS // 2) / SEGMENT_SECONDS
    )
    np.testing.assert_allclose(spectrum.unnorm_power, raw, rtol=1e-12, atol=1e-12)
    np.testing.assert_allclose(spectrum.power, normalized, rtol=1e-12, atol=1e-12)


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("compact_observation", [False, True])
def test_actual_segment_indices_match_integer_gti_membership(case, compact_observation):
    times, counts, gtis, observed, expected = _geometry(case)
    selected = observed if compact_observation else np.ones(len(counts), dtype=bool)
    full_indices = np.flatnonzero(selected)
    starts, stops = bin_intervals_from_gtis(
        gtis, SEGMENT_SECONDS, times[selected], dt=DT
    )
    actual = np.asarray(
        [full_indices[start:stop] for start, stop in zip(starts, stops)]
    )
    np.testing.assert_array_equal(actual, expected)
    np.testing.assert_array_equal(stops - starts, SEGMENT_BINS)
    assert np.all(observed[actual])
    assert np.all(counts[actual].sum(axis=1) > 0)
    # An exclusive stop at the final bin corresponds to the physical grid
    # edge, regardless of an upstream iterator's reported endpoint timestamp.
    physical_edges = np.column_stack((actual[:, 0], actual[:, -1] + 1)) * DT
    np.testing.assert_array_equal(physical_edges[:, 1] - physical_edges[:, 0], 2.0)


def test_empty_complete_segment_remains_in_the_declared_gti_schedule():
    times, counts, gtis, observed, members = _geometry("contiguous", pi=(32, 33))
    starts, stops = bin_intervals_from_gtis(gtis, SEGMENT_SECONDS, times, dt=DT)
    actual = np.asarray([np.arange(start, stop) for start, stop in zip(starts, stops)])
    np.testing.assert_array_equal(actual, members)
    assert len(actual) == 5
    assert counts[actual].sum(axis=1)[1] == 0
    assert np.all(observed[actual])


@pytest.mark.parametrize("dt,segment_bins", [(0.1, 16), (0.125, 15), (0.1, 15)])
@pytest.mark.parametrize("compact_observation", [False, True])
@pytest.mark.parametrize("norm", NORMALIZATIONS)
def test_decimal_or_odd_grid_psd_matches_full_positive_fft(
    dt, segment_bins, compact_observation, norm
):
    times, counts, gtis, observed, members = _geometry(
        "unused_bins_have_measured_counts", dt=dt, segment_bins=segment_bins
    )
    selected = observed if compact_observation else np.ones(len(counts), dtype=bool)
    lightcurve = Lightcurve(
        times[selected],
        counts[selected],
        dt=dt,
        gti=gtis,
        input_counts=True,
        err_dist="poisson",
        skip_checks=False,
    )
    spectrum = AveragedPowerspectrum.from_lightcurve(
        lightcurve,
        segment_size=segment_bins * dt,
        norm=norm,
        use_common_mean=True,
        silent=True,
    )
    raw, normalized = _independent_fourier(
        counts, members, norm, dt=dt, segment_bins=segment_bins
    )
    full_frequency = np.fft.fftfreq(segment_bins, dt)
    expected_frequency = full_frequency[full_frequency > 0]
    assert spectrum.m == len(members)
    assert spectrum.n == segment_bins
    assert spectrum.dt == dt
    assert spectrum.nphots == counts[members].sum(axis=1).mean()
    np.testing.assert_array_equal(spectrum.freq, expected_frequency)
    np.testing.assert_allclose(spectrum.unnorm_power, raw, rtol=1e-12, atol=1e-12)
    np.testing.assert_allclose(spectrum.power, normalized, rtol=1e-12, atol=1e-12)
    if segment_bins % 2:
        assert len(spectrum.freq) == segment_bins // 2
        assert spectrum.freq[-1] < 0.5 / dt


@pytest.mark.parametrize("dt,segment_bins", [(0.1, 16), (0.125, 15), (0.1, 15)])
@pytest.mark.parametrize("compact_observation", [False, True])
def test_decimal_or_odd_grid_segment_indices_match_exact_bin_geometry(
    dt, segment_bins, compact_observation
):
    times, counts, gtis, observed, expected = _geometry(
        "gapped_with_partial_tail", dt=dt, segment_bins=segment_bins
    )
    selected = observed if compact_observation else np.ones(len(counts), dtype=bool)
    full_indices = np.flatnonzero(selected)
    starts, stops = bin_intervals_from_gtis(
        gtis, segment_bins * dt, times[selected], dt=dt
    )
    actual = np.asarray(
        [full_indices[start:stop] for start, stop in zip(starts, stops)]
    )
    np.testing.assert_array_equal(actual, expected)
    assert np.all(stops - starts == segment_bins)
    assert np.all(observed[actual])
    assert np.all(counts[actual].sum(axis=1) > 0)


def _observation_input(case, *, dt=DT, segment_bins=SEGMENT_BINS, pi=None):
    """A declared count observation isolating PSD calculation from generation."""
    time, counts, gti, observed, members = _geometry(
        case, dt=dt, segment_bins=segment_bins, pi=pi
    )
    recipe = {
        "duration": len(counts) * dt,
        "dt": dt,
        "mean_rate": max(1.0, float(counts[observed].sum()) / (np.sum(observed) * dt)),
        "red_rms": 0.0,
        "red_timescale": 1.0,
        "qpo_rms": 0.0,
        "qpo_frequency": 1.0,
        "qpo_fwhm": 0.5,
        "segment_size": segment_bins * dt,
        "gti": gti.tolist(),
        "generate_events": False,
    }
    return {
        "recipe": {"requested": recipe},
        "time": time,
        "counts": counts,
        "observed_mask": observed,
        "gti": gti,
    }, members


@pytest.mark.parametrize(
    "case,dt,segment_bins",
    [
        ("contiguous", 0.125, 16),
        ("gapped_with_partial_tail", 0.125, 16),
        ("touching_gtis_with_partial_tails", 0.125, 16),
        ("shifted_aligned_gti", 0.125, 16),
        ("short_gti_with_partial_tail", 0.125, 16),
        ("individual_zero_bins", 0.125, 16),
        ("gapped_with_partial_tail", 0.1, 16),
        ("touching_gtis_with_partial_tails", 0.125, 15),
        ("shifted_aligned_gti", 0.1, 15),
    ],
)
def test_generated_observation_psd_retains_exact_declared_membership_and_fft(
    case, dt, segment_bins
):
    from services.simulator_math import compute_observation_psd

    observation, members = _observation_input(case, dt=dt, segment_bins=segment_bins)
    original_counts = observation["counts"].copy()
    snapshot = compute_observation_psd(observation)
    _, reference = _independent_fourier(
        original_counts, members, "leahy", dt=dt, segment_bins=segment_bins
    )
    np.testing.assert_array_equal(observation["counts"], original_counts)
    np.testing.assert_array_equal(snapshot["segment_start_indices"], members[:, 0])
    np.testing.assert_array_equal(
        snapshot["segment_totals"], original_counts[members].sum(axis=1)
    )
    assert snapshot["m"] == snapshot["segments_used"] == len(members)
    assert snapshot["segments_available"] == len(members)
    assert snapshot["n"] == snapshot["segment_bins"] == segment_bins
    assert snapshot["used_bins"] == members.size
    assert snapshot["discarded_observed_bins"] == (
        np.count_nonzero(observation["observed_mask"]) - members.size
    )
    assert snapshot["gap_bins"] == np.count_nonzero(~observation["observed_mask"])
    assert (
        snapshot["mean_segment_counts"] == original_counts[members].sum(axis=1).mean()
    )
    frequency = np.fft.fftfreq(segment_bins, dt)
    np.testing.assert_array_equal(snapshot["freq"], frequency[frequency > 0])
    np.testing.assert_allclose(snapshot["power"], reference, rtol=1e-12, atol=1e-12)


@pytest.mark.parametrize("norm", NORMALIZATIONS)
def test_generated_observation_psd_forwards_the_declared_normalization(norm):
    from services.simulator_math import compute_observation_psd

    observation, members = _observation_input("gapped_with_partial_tail")
    snapshot = compute_observation_psd(observation, norm=norm)
    _, reference = _independent_fourier(observation["counts"], members, norm)
    assert snapshot["norm"] == norm
    assert snapshot["m"] == len(members)
    np.testing.assert_allclose(snapshot["power"], reference, rtol=1e-12, atol=1e-12)


@pytest.mark.parametrize("all_counts_zero", [False, True])
def test_complete_zero_segment_is_refused_before_upstream_can_drop_it(all_counts_zero):
    from services.simulator_math import PSDUnavailable, compute_observation_psd

    observation, members = _observation_input(
        "contiguous", pi=(4, 5) if all_counts_zero else (32, 33)
    )
    original = observation["counts"].copy()
    attempted = []

    def observe(frame, event, result):
        if event == "call" and frame.f_code is AveragedPowerspectrum.from_lightcurve.__code__:
            attempted.append(True)

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        with pytest.raises(PSDUnavailable, match="zero total counts") as caught:
            compute_observation_psd(observation)
    finally:
        sys.setprofile(previous)
    assert not attempted
    assert caught.value.stage == "psd"
    diagnostics = caught.value.diagnostics
    assert diagnostics["segments_available"] == len(members)
    np.testing.assert_array_equal(diagnostics["segment_start_indices"], members[:, 0])
    np.testing.assert_array_equal(
        diagnostics["segment_totals"], original[members].sum(axis=1)
    )
    np.testing.assert_array_equal(observation["counts"], original)


def test_zero_counts_in_unused_tails_do_not_invalidate_nonempty_complete_segments():
    from services.simulator_math import compute_observation_psd

    observation, _ = _observation_input("contiguous", pi=(6, 7))
    # The only measured photon in this channel is in [4, 6) s.
    observation["gti"] = np.asarray([[0, 1.5], [4, 6.5]])
    observation["recipe"]["requested"]["gti"] = observation["gti"].tolist()
    observation["observed_mask"][:] = False
    observation["observed_mask"][:12] = True
    observation["observed_mask"][32:52] = True
    members = np.arange(32, 48)[None, :]
    assert observation["counts"].sum() == observation["counts"][members].sum() == 1
    original = observation["counts"].copy()
    snapshot = compute_observation_psd(observation)
    assert snapshot["m"] == 1
    _, reference = _independent_fourier(original, members, "leahy")
    np.testing.assert_allclose(snapshot["power"], reference, rtol=1e-12, atol=1e-12)
    np.testing.assert_array_equal(observation["counts"], original)


def test_no_complete_gti_segment_exposes_explicit_unavailable_diagnostics():
    from services.simulator_math import PSDUnavailable, compute_observation_psd

    observation, _ = _observation_input("contiguous")
    observation["recipe"]["requested"]["gti"] = [[0.0, 1.0], [3.0, 4.0]]
    observation["gti"] = np.asarray([[0.0, 1.0], [3.0, 4.0]])
    mask = np.zeros(len(observation["counts"]), dtype=bool)
    mask[:8] = True
    mask[24:32] = True
    observation["observed_mask"] = mask
    original = observation["counts"].copy()
    with pytest.raises(PSDUnavailable, match="No declared GTI") as caught:
        compute_observation_psd(observation)
    assert caught.value.diagnostics["segments_available"] == 0
    assert caught.value.diagnostics["segment_start_indices"].size == 0
    assert caught.value.diagnostics["segment_totals"].size == 0
    np.testing.assert_array_equal(observation["counts"], original)


def test_zero_photon_native_eventlist_remains_addressable_with_its_gtis():
    from services.state_manager import StateManager

    gti = np.asarray([[0.0, 8.0]])
    event_list = empty_pi_band(((0.0, 8.0),))
    state = StateManager()
    state.add_event_data("valid_zero_photon_observation", event_list)
    copied = state.copy_event_data("valid_zero_photon_observation")
    assert state.has_event_data("valid_zero_photon_observation")
    # Supported releases use None as their native empty-time representation.
    # It still means zero photons, not that optional event generation was
    # unrequested. The canonical numerical product retains its separate [].
    actual_times = np.empty(0) if copied.time is None else np.asarray(copied.time)
    assert actual_times.size == 0
    np.testing.assert_array_equal(copied.gti, gti)
    assert copied.dt == event_list.dt
