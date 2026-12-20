"""Local NuSTAR pulsation, profile and phaseogram with independent references.

The observation uses the original, uncorrected satellite TT clock. These
conditional estimates compare the same measured photons, GTIs and declared
epoch in Explorer and Stingray; they are not barycentric spin measurements.
"""

import json
from fractions import Fraction
from pathlib import Path
import sys

import numpy as np
import pytest
from scipy.optimize import brentq
from stingray.pulse.pulsar import ef_profile_stat, phase_exposure, pulse_phase, z_n_events

from services.data_service import DataService
from services.pulsar_math import _exposure_fraction
from services.pulsar_service import PulsarService
from services.state_manager import StateManager
from services.utility_helpers import GrantedReadFile
from tests.mission_nustar import EPOCH, FREQUENCY, SELECTED, observation_path, reference_events, selected_mask


def independent_exposure(intervals, frequency, nbin):
    """Sum whole cycles and clip the two boundary cycles of each GTI."""
    edges = np.arange(nbin + 1, dtype=np.longdouble) / nbin
    expected = np.zeros(nbin, dtype=np.longdouble)
    for lower, upper in np.asarray(intervals, dtype=np.longdouble) * frequency:
        start, stop = np.floor(lower), np.floor(upper)
        if start == stop:
            parts = [(lower - start, upper - start)]
        else:
            expected += (stop - start - 1) / nbin
            parts = [(lower - start, 1), (0, upper - stop)]
        for lo, hi in parts:
            expected += np.maximum(0, np.minimum(edges[1:], hi) - np.maximum(edges[:-1], lo))
    return np.asarray(expected / frequency, dtype=float)


def _all_bin_fraction_exposure(intervals, frequency, nbin, reference):
    """Independent exact per-bin intersections in the saved result's addition order."""
    result = np.zeros(nbin)
    f = Fraction(*frequency.as_integer_ratio())
    edges = [Fraction(index, nbin) for index in range(nbin + 1)]
    for start, stop in intervals:
        start = Fraction(*start.as_integer_ratio())
        stop = Fraction(*stop.as_integer_ratio())
        first = (start - reference) * f
        length = (stop - start) * f
        whole = length.numerator // length.denominator
        remainder = length - whole
        result += float(Fraction(whole, nbin) / f)
        if remainder:
            phase = first % 1
            end = phase + remainder
            arcs = [(phase, min(end, Fraction(1)))]
            if end > 1:
                arcs.append((Fraction(0), end - 1))
            for left, right in arcs:
                for index in range(nbin):
                    width = min(right, edges[index + 1]) - max(left, edges[index])
                    if width > 0:
                        result[index] += float(width / f)
    return result


def _fraction_comparisons(calculate):
    """Count actual rational comparisons without replacing any math function."""
    count = 0
    comparisons = {Fraction.__lt__.__code__, Fraction.__gt__.__code__}

    def observe(frame, event, arg):
        nonlocal count
        if event == "call" and frame.f_code in comparisons:
            count += 1

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        result = calculate()
    finally:
        sys.setprofile(previous)
    return result, count


def test_exact_phase_exposure_preserves_measured_gtis_and_bounds_fraction_work():
    events = reference_events("A")
    intervals = events.gti
    reference = Fraction(EPOCH)
    assert len(intervals) == 153
    for nbin in (4, 17, 64, 256):
        for frequency in (FREQUENCY, np.nextafter(FREQUENCY, np.inf), 1e-12):
            expected = _all_bin_fraction_exposure(intervals, frequency, nbin, reference)
            actual = _exposure_fraction(intervals, frequency, nbin, reference)
            np.testing.assert_array_equal(actual, expected)
            np.testing.assert_array_equal(np.signbit(actual), np.signbit(expected))

    # Compare real operation counts, rather than brittle CI wall time. The
    # full-bin contribution is constant within each actually intersected arc.
    selected = intervals[:4]
    actual, optimized = _fraction_comparisons(
        lambda: _exposure_fraction(selected, FREQUENCY, 256, reference)
    )
    expected, all_bins = _fraction_comparisons(
        lambda: _all_bin_fraction_exposure(selected, FREQUENCY, 256, reference)
    )
    np.testing.assert_array_equal(actual, expected)
    assert optimized < all_bins / 2


def test_exact_phase_exposure_retains_internal_edge_behavior_on_measured_times():
    events = reference_events("A")
    measured = events.gti[:1]
    reference = Fraction(EPOCH)
    # Deliberately use the real endpoints for empty/reversed/zero-width
    # intervals. Public admission rejects invalid intervals before this helper.
    for intervals in (measured[:0], measured, measured[:, ::-1], measured[:, [0, 0]]):
        for frequency in (FREQUENCY, -FREQUENCY, np.nextafter(0.0, 1.0)):
            try:
                expected = _all_bin_fraction_exposure(intervals, frequency, 17, reference)
            except OverflowError:
                with pytest.raises(OverflowError):
                    _exposure_fraction(intervals, frequency, 17, reference)
            else:
                actual = _exposure_fraction(intervals, frequency, 17, reference)
                np.testing.assert_array_equal(actual, expected)
                np.testing.assert_array_equal(np.signbit(actual), np.signbit(expected))
    np.testing.assert_array_equal(_exposure_fraction(measured[:0], 0.0, 17), np.zeros(17))
    with pytest.raises(ZeroDivisionError):
        _exposure_fraction(measured, 0.0, 17, reference)


def independent_peak(times, low, high, nharm=2):
    """Independent stationary point and linearized delete-one uncertainty.

    Compute the total score from unnormalised complex sums and each exact
    delete-one score at the stationary point, then estimate the local error
    by one Newton step for each deleted arrival.
    """
    offsets = times - np.mean(times)
    n = len(offsets)

    def derivatives(frequency):
        score = 0.0
        curvature = 0.0
        deleted_scores = np.zeros(n)
        for harmonic in range(1, nharm + 1):
            phasors = np.exp(2j * np.pi * harmonic * frequency * offsets)
            velocity = 2j * np.pi * harmonic * offsets
            slope = velocity * phasors
            a, b, c = phasors.sum(), slope.sum(), (velocity * slope).sum()
            score += 2 * np.real(np.conj(a) * b)
            curvature += 2 * np.real(np.conj(b) * b + np.conj(a) * c)
            deleted_scores += 2 * np.real(np.conj(a - phasors) * (b - slope))
        return score, curvature, deleted_scores

    frequency = brentq(lambda f: derivatives(f)[0], low, high, xtol=1e-16)
    _, curvature, scores = derivatives(frequency)
    assert curvature < 0
    steps = scores / curvature
    return frequency, np.std(steps, ddof=1) * np.sqrt(n)


def _request(state, output_name):
    return dict(
        event_list_name="selected",
        expected_event_list_id=state.get_event_identity("selected"),
        output_name=output_name,
        reference_time=EPOCH,
        nbin=32,
    )


@pytest.mark.parametrize(("module", "best_index", "best_value"), [
    ("A", 53, 102.1829642449),
    ("B", 54, 98.2692613495),
])
def test_local_magnetar_search_fold_and_phaseogram(module, best_index, best_value):
    direct = reference_events(module)
    state = StateManager()
    path = observation_path(module)
    with path.open("rb") as stream:
        result = DataService(state).load_event_list(
            str(path), "original",
            additional_columns=["PRIOR", "X", "Y"],
            _file_source=GrantedReadFile(path, stream, path.stat().st_size),
        )
    assert result["success"], result["message"]
    actual = state.get_event_data("original")
    for key in ("time", "pi", "energy", "gti", "prior", "x", "y"):
        np.testing.assert_array_equal(getattr(actual, key), getattr(direct, key))
    assert actual.timesys == "tt" and actual.timeref == "local"
    assert actual.mjdref == direct.mjdref
    selected = actual.apply_mask(selected_mask(actual, actual.gti), inplace=False)
    selected.gti = actual.gti.copy()
    state.add_event_data("selected", selected)
    times = np.asarray(selected.time - np.longdouble(EPOCH), dtype=float)
    gtis = np.asarray(selected.gti - np.longdouble(EPOCH), dtype=float)
    assert len(times) == SELECTED[module]

    service = PulsarService(state)
    low, high = FREQUENCY - 60e-6, FREQUENCY + 60e-6
    result = service.search(dict(
        **_request(state, "search"),
        frequency_min=low, frequency_max=high, frequency_count=121,
        method="z2_n", nharm=2, refine_peak=True,
    ))
    assert result["success"], result["message"]
    search = result["data"]
    search_record = state.get_analysis_result("search")
    frequencies = np.linspace(low, high, 121)
    expected = np.array([z_n_events(pulse_phase(times, f), 2) for f in frequencies])
    np.testing.assert_array_equal(search["arrays"]["frequencies"], frequencies)
    np.testing.assert_allclose(search["arrays"]["statistics"], expected, rtol=2e-12, atol=2e-10)
    profiles = [
        np.histogram(pulse_phase(times, f), np.linspace(0, 1, 33))[0]
        for f in frequencies
    ]
    np.testing.assert_array_equal(search_record["arrays"]["count_profiles"], profiles)
    assert search["candidates"][0]["index"] == best_index == int(np.argmax(expected))
    assert search["candidates"][0]["statistic"] == pytest.approx(best_value, abs=1e-8)
    assert search["inference"]["global_p_value"] is None
    assert all(value is None for value in search["inference"]["local_p_values"])
    assert any("TIMEREF places times at the observer" in warning for warning in search["warnings"])
    assert any("TIMESYS differs from TDB and TCB" in warning for warning in search["warnings"])
    for index in (0, best_index, len(frequencies) - 1):
        np.testing.assert_allclose(
            search_record["arrays"]["exposure_profiles"][index],
            independent_exposure(gtis, frequencies[index], 32),
            rtol=2e-12, atol=2e-8,
        )

    fit = search["refinement"]
    assert fit["status"] == "fitted"
    peak, error = independent_peak(times, frequencies[best_index - 1], frequencies[best_index + 1])
    assert fit["frequency"] == pytest.approx(peak, abs=3e-14)
    assert fit["frequency_error"] == pytest.approx(error, rel=2e-4)
    frequency = fit["frequency"]
    assert fit["statistic"] == pytest.approx(z_n_events(pulse_phase(times, frequency), 2), abs=2e-9)

    folded = service.fold(dict(**_request(state, "fold"), frequency=frequency))
    phased = service.phaseogram(dict(**_request(state, "phaseogram"), frequency=frequency, nt=20))
    assert folded["success"], folded["message"]
    assert phased["success"], phased["message"]
    fold, phaseogram = folded["data"]["arrays"], phased["data"]["arrays"]
    phase_edges = np.linspace(0, 1, 33)
    phase = pulse_phase(times, frequency)
    counts = np.histogram(phase, phase_edges)[0]
    exposure = independent_exposure(gtis, frequency, 32)
    np.testing.assert_array_equal(fold["phase_edges"], phase_edges)
    np.testing.assert_array_equal(fold["counts"], counts)
    np.testing.assert_allclose(fold["exposure"], exposure, atol=2e-8, rtol=2e-12)
    assert np.sum(fold["exposure"]) == pytest.approx(np.diff(gtis).sum(), abs=2e-8)
    native_exposure = phase_exposure(gtis[0, 0], gtis[-1, 1], 1/frequency, nbin=32, gti=gtis)
    native_exposure *= np.diff(gtis).sum() / native_exposure.sum()
    np.testing.assert_allclose(fold["exposure"], native_exposure, atol=2e-8, rtol=2e-12)
    np.testing.assert_allclose(fold["rate"], counts / exposure, rtol=2e-12, atol=1e-12)
    np.testing.assert_allclose(fold["rate_error"], np.sqrt(counts) / exposure, rtol=2e-12, atol=1e-12)
    assert folded["data"]["statistic"] == pytest.approx(ef_profile_stat(counts), abs=2e-10)

    time_edges = np.linspace(gtis[0, 0], gtis[-1, 1], 21)
    np.testing.assert_array_equal(phaseogram["time_edges"], time_edges)
    count_matrix = np.histogram2d(times, phase, bins=(time_edges, phase_edges))[0]
    np.testing.assert_array_equal(phaseogram["counts_matrix"], count_matrix)
    np.testing.assert_array_equal(count_matrix.sum(axis=0), counts)
    for row, (lo, hi) in enumerate(zip(time_edges[:-1], time_edges[1:], strict=True)):
        live = gtis[(gtis[:, 1] > lo) & (gtis[:, 0] < hi)]
        clipped = np.column_stack((np.maximum(lo, live[:, 0]), np.minimum(hi, live[:, 1])))
        expected_window = independent_exposure(clipped, frequency, 32)
        np.testing.assert_allclose(phaseogram["exposure_matrix"][row], expected_window, rtol=2e-12, atol=2e-8)
    np.testing.assert_allclose(np.sum(phaseogram["exposure_matrix"], axis=0), exposure, rtol=2e-12, atol=2e-8)
    record = state.get_analysis_result("phaseogram")
    assert record["source_event_list"]["result_id"] == state.get_event_identity("selected")
    if module == "A":
        # The real renderer capture uses the same measured source and an
        # explicitly retained decimal residual (10^-15 s) at the origin.
        capture = json.loads((Path(__file__).parents[2] / "src/test/nustarPulsar.json").read_bytes())
        assert capture["provenance"]["photons"] == len(times)
        assert capture["request"]["reference_time"] == EPOCH + ".000000000000001"
        np.testing.assert_array_equal(capture["search"]["arrays"]["frequencies"], frequencies)
        np.testing.assert_allclose(capture["search"]["arrays"]["statistics"], expected, rtol=2e-12, atol=2e-10)
        assert capture["search"]["refinement"]["frequency"] == pytest.approx(peak, abs=3e-14)
        assert capture["search"]["refinement"]["frequency_error"] == pytest.approx(error, rel=2e-4)
        np.testing.assert_array_equal(capture["fold"]["arrays"]["phase_edges"], phase_edges)
        np.testing.assert_array_equal(capture["fold"]["arrays"]["counts"], counts)
        np.testing.assert_allclose(capture["fold"]["arrays"]["exposure"], exposure, rtol=2e-12, atol=2e-8)
        np.testing.assert_allclose(capture["phaseogram"]["arrays"]["time_edges"], time_edges, rtol=0, atol=2e-11)
        np.testing.assert_array_equal(capture["phaseogram"]["arrays"]["counts_matrix"], count_matrix)
        np.testing.assert_allclose(capture["phaseogram"]["arrays"]["exposure_matrix"], phaseogram["exposure_matrix"], rtol=2e-12, atol=2e-8)


def test_real_sparse_local_window_has_missing_and_measured_zero_bins():
    from tests.mission_nustar import magnetar_events

    measured = magnetar_events(initial_gtis=8)
    state = StateManager()
    state.add_event_data("selected", measured)
    service = PulsarService(state)
    frequency = 1e-5  # Deliberately cover only part of one cycle in this real interval.
    arrived = np.asarray(measured.time - np.longdouble(EPOCH), dtype=float)
    gtis = np.asarray(measured.gti - np.longdouble(EPOCH), dtype=float)
    fold = service.fold(dict(_request(state, "sparse-fold"), frequency=frequency))
    phaseogram = service.phaseogram(dict(_request(state, "sparse-phaseogram"), frequency=frequency, nt=32))
    assert fold["success"] and phaseogram["success"]
    expected = independent_exposure(gtis, frequency, 32)
    direct_phase = pulse_phase(arrived, frequency)
    edges = np.linspace(0, 1, 33)
    counts = np.histogram(direct_phase, edges)[0]
    for result in (fold, phaseogram):
        arrays = result["data"]["arrays"]
        np.testing.assert_array_equal(arrays["counts"], counts)
        np.testing.assert_allclose(arrays["exposure"], expected, atol=1e-9)
        np.testing.assert_array_equal(arrays["valid_exposure"], expected > 0)
        assert counts[0] == 212 and np.count_nonzero(expected == 0) == 31
    matrix = phaseogram["data"]["arrays"]
    time_edges = np.asarray(matrix["time_edges"])
    expected_counts = np.histogram2d(arrived, direct_phase, bins=(time_edges, edges))[0]
    expected_exposure = []
    for start, stop in zip(time_edges[:-1], time_edges[1:], strict=True):
        clipped = np.column_stack((np.maximum(gtis[:, 0], start), np.minimum(gtis[:, 1], stop)))
        expected_exposure.append(independent_exposure(clipped[clipped[:, 1] > clipped[:, 0]], frequency, 32))
    expected_exposure = np.asarray(expected_exposure)
    np.testing.assert_array_equal(matrix["counts_matrix"], expected_counts)
    np.testing.assert_allclose(matrix["exposure_matrix"], expected_exposure, atol=1e-9)
    np.testing.assert_array_equal(matrix["valid_exposure_matrix"], expected_exposure > 0)
    assert np.count_nonzero(expected_exposure == 0) == 1002
    assert np.count_nonzero((expected_exposure > 0) & (expected_counts == 0)) == 2
