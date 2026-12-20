import copy
import json
import warnings

import httpx
import numpy as np
import pytest

from models.event_selection import EventSelection
from services.deadtime_service import DeadtimeService
from services.scientific_compatibility import correct_pds_deadtime
from tests.mission_astrosat import detector_pair
from tests.mission_rxte import empty_pi_band, observed_window
from tests.backend_auth import (
    TEST_BACKEND_AUTH_HEADERS,
    TEST_BACKEND_SESSION_SECRET,
)
from utils.performance_monitor import PerformanceMonitor


@pytest.fixture()
def deadtime_state(state_manager):
    """Apply a software veto to actual arrivals without inventing lost counts."""
    events = observed_window()
    filtered = events.apply_deadtime(0.0025)
    assert np.isin(filtered.time, events.time).all()
    state_manager.add_event_data("ev1", events)
    state_manager.add_event_data("ev_dead", filtered)
    return state_manager


def test_pds_correction_recovers_leahy_white_noise(deadtime_state):
    from stingray import AveragedPowerspectrum

    events = deadtime_state.get_event_data("ev_dead")
    dt = 1 / 128
    result = DeadtimeService(deadtime_state).calculate_pds_correction(
        "ev_dead", dt=dt, segment_size=8.0, dead_time=0.0025, limit_k=250
    )
    assert result["success"], result
    json.dumps(result, allow_nan=False)
    data = result["data"]
    assert data["n_segments"] == 8 and data["n_events"] == len(events.time) == 2029
    assert data["rate"] == 2029 / 64 and data["norm"] == "leahy"
    assert data["dt"] == dt
    assert data["warnings"] == result["warnings"]

    counts = np.histogram(events.time, np.arange(8193) * dt)[0].reshape(8, 1024)
    fourier = np.fft.rfft(counts, axis=1)[:, 1:-1]
    expected = 2 * np.sum(np.abs(fourier)**2, axis=0) / counts.sum()
    with warnings.catch_warnings(record=True) as captured:
        warnings.simplefilter("always")
        direct = AveragedPowerspectrum.from_events(events, dt=dt, segment_size=8.0, norm="leahy")
        model_input = copy.copy(direct)
        model_input.dt = float(direct.dt)
        corrected = model_input.deadtime_correct(dead_time=0.0025, rate=2029 / 64, limit_k=250)
    # Recent Stingray warns about the clock multiple even when the width
    # is exactly 8192 ticks. On native extended precision it can also warn
    # that the compiled histogram falls back to NumPy. Require the exact
    # deduplicated diagnostics of the same installed direct calculation.
    direct_warnings = list(dict.fromkeys(str(item.message) for item in captured))
    assert all(str(dt) in item for item in direct_warnings if "time resolution" in item)
    assert data["warnings"] == direct_warnings
    np.testing.assert_array_equal(data["freq"], np.arange(1, 512) / 8)
    np.testing.assert_allclose(data["power_uncorrected"], expected, rtol=2e-12, atol=2e-14)
    np.testing.assert_allclose(data["power_corrected"], corrected.power, rtol=2e-12, atol=2e-14)
    np.testing.assert_allclose(
        data["power_corrected"], 2 * expected / data["power_model"], rtol=2e-12, atol=2e-14
    )
    # Empirical checks on this filtered excerpt, not an assertion that
    # M82 is a white source or a calibration of RXTE's detector dead time.
    assert np.mean(data["power_uncorrected"]) < 1.9
    assert abs(np.mean(data["power_corrected"]) - 2.0) < 0.05



def test_zhang_model_preserves_native_measured_fft_clock():
    from stingray import AveragedPowerspectrum
    from stingray.deadtime import non_paralyzable_dead_time_model

    events = observed_window()
    dt, segment = 1 / 16, 4.0
    counts = np.diff(np.searchsorted(events.time, np.arange(1025) * dt)).reshape(16, 64)
    assert counts.sum() == 2198
    raw = np.fft.rfft(counts, axis=1)[:, 1:-1]
    powers = 2 * np.sum(np.abs(raw) ** 2, axis=0) / counts.sum()
    errors = powers / np.sqrt(16)
    pds = AveragedPowerspectrum.from_events(events, dt=dt, segment_size=segment, norm="leahy")
    assert pds.m == 16 and pds.dt == dt
    original_dt, original_freq = pds.dt, pds.freq.copy()
    original_power, original_error = pds.power.copy(), pds.power_err.copy()
    options = dict(dead_time=0.0001, rate=2198 / 64, limit_k=20, background_rate=0.0)

    # The genuine instrument-clock-compatible FFT promotes dt to native
    # longdouble on extended-precision platforms. The upstream model's
    # Numba signature accepts a binary64 bin width, not that scalar type.
    # Compare its public method with precisely that model parameter while
    # keeping the same measured frequency array and unmodified parent FFT.
    model_input = copy.copy(pds)
    model_input.dt = float(pds.dt)
    direct = model_input.deadtime_correct(**options)
    model = non_paralyzable_dead_time_model(pds.freq, bin_time=dt, **options)
    corrected = correct_pds_deadtime(pds, **options)

    assert type(corrected.dt) is type(original_dt) and corrected.dt == original_dt
    assert type(pds.dt) is type(original_dt) and pds.dt == original_dt
    np.testing.assert_array_equal(pds.freq, original_freq)
    np.testing.assert_array_equal(corrected.freq, np.arange(1, 32) / segment)
    np.testing.assert_array_equal(corrected.freq, original_freq)
    assert corrected.freq.dtype == original_freq.dtype
    np.testing.assert_array_equal(pds.power, original_power)
    np.testing.assert_array_equal(pds.power_err, original_error)
    np.testing.assert_allclose(corrected.power, direct.power, rtol=2e-12, atol=2e-14)
    np.testing.assert_allclose(corrected.power_err, direct.power_err, rtol=2e-12, atol=2e-14)
    np.testing.assert_allclose(corrected.power, 2 * powers / model, rtol=2e-12, atol=2e-14)
    np.testing.assert_allclose(corrected.power_err, 2 * errors / model, rtol=2e-12, atol=2e-14)


def test_pds_correction_missing_event_list_soft_fails(deadtime_state):
    svc = DeadtimeService(deadtime_state)
    result = svc.calculate_pds_correction(
        "nope", dt=0.001, segment_size=20.0, dead_time=0.0025
    )
    assert not result["success"]
    assert result["data"] is None
    assert "not found" in result["message"]


def test_pds_correction_rejects_unphysical_rate_times_dead_time(deadtime_state):
    rate = len(deadtime_state.get_event_data("ev1").time) / 64
    assert rate * 0.04 > 1
    svc = DeadtimeService(deadtime_state)
    result = svc.calculate_pds_correction(
        "ev1", dt=1 / 128, segment_size=8.0, dead_time=0.04
    )
    assert not result["success"]
    assert "must be less than 1" in result["message"]
    # The message names the actual numbers so the user can act on it.
    assert f"{rate:.2f}" in result["message"]
    assert "0.04" in result["message"]
    assert f"{rate * 0.04:.2f}" in result["message"]


def test_pds_correction_rejects_tiny_segment_size(deadtime_state):
    svc = DeadtimeService(deadtime_state)
    result = svc.calculate_pds_correction(
        "ev1", dt=0.0625, segment_size=0.125, dead_time=0.0001
    )
    assert not result["success"]
    assert "3x dt" in result["message"]


def test_pds_correction_rejects_segment_longer_than_exposure(deadtime_state):
    svc = DeadtimeService(deadtime_state)
    result = svc.calculate_pds_correction(
        "ev1", dt=0.01, segment_size=100.0, dead_time=0.0001
    )
    assert not result["success"]
    assert "longer than the total good-time exposure" in result["message"]


def test_pds_correction_rejects_non_positive_dead_time(deadtime_state):
    svc = DeadtimeService(deadtime_state)
    result = svc.calculate_pds_correction(
        "ev1", dt=0.01, segment_size=8.0, dead_time=0.0
    )
    assert not result["success"]
    assert "dead_time must be positive" in result["message"]


def test_pds_correction_background_rate_counts_towards_the_physical_limit(
    deadtime_state,
):
    # Use a rate measured in a disjoint window to challenge the limit.
    extra = len(observed_window(((64, 80),)).time) / 16
    rate = len(deadtime_state.get_event_data("ev1").time) / 64
    assert rate * 0.02 < 1 < (rate + extra) * 0.02
    svc = DeadtimeService(deadtime_state)
    ok = svc.calculate_pds_correction("ev1", dt=1 / 128, segment_size=8.0, dead_time=0.02)
    assert ok["success"], ok
    bad = svc.calculate_pds_correction(
        "ev1", dt=1 / 128, segment_size=8.0, dead_time=0.02, background_rate=extra
    )
    assert not bad["success"]
    assert "must be less than 1" in bad["message"]
    assert f"{extra:.2f}" in bad["message"]


def _model_correction(state, name, **options):
    result = DeadtimeService(state).calculate_pds_correction(
        name,
        dt=0.0625,
        segment_size=4.0,
        dead_time=0.0001,
        limit_k=20,
        **options,
    )
    assert result["success"], result
    json.dumps(result, allow_nan=False)
    return result["data"]


def _assert_same_corrected_spectrum(first, second):
    # These inputs contain exactly the same analyzed photons, so no upstream
    # reference calculation or statistical tolerance is needed.
    for key in ("freq", "power_uncorrected", "power_corrected"):
        np.testing.assert_array_equal(first[key], second[key])
    for key in ("rate", "n_events", "exposure", "n_segments"):
        assert first[key] == second[key]


def test_model_rate_and_correction_ignore_out_of_gti_photons(state_manager):
    screened_events = observed_window(((0, 32),))
    original = observed_window(((0, 32), (40, 64)))
    original.gti = screened_events.gti.copy()
    state_manager.add_event_data("screened", screened_events)
    state_manager.add_event_data("with_outside", original)
    original_times = original.time.copy()
    original_gtis = original.gti.copy()

    screened = _model_correction(state_manager, "screened")
    with_outside = _model_correction(state_manager, "with_outside")

    _assert_same_corrected_spectrum(screened, with_outside)
    assert with_outside["rate"] == len(screened_events.time) / 32
    assert with_outside["n_events"] == len(screened_events.time) == 1089
    assert with_outside["selected_n_events"] == len(original.time) > 1089
    assert with_outside["gti_exposure"] == 32
    assert with_outside["rate_population"] == "accepted_pds_segments"
    assert any(
        "accepted complete segments" in item for item in with_outside["warnings"]
    )
    np.testing.assert_array_equal(original.time, original_times)
    np.testing.assert_array_equal(original.gti, original_gtis)


def test_model_rate_ignores_discarded_tails_and_short_gtis(state_manager):
    # Four complete segments: [0,4), [4,8), [30,34), [34,38).
    # [8,10) is a tail and [20,22) is shorter than a segment.
    all_events = observed_window(((0, 10), (20, 22), (30, 38)))
    usable = observed_window(((0, 8), (30, 38)))
    usable.gti = all_events.gti.copy()
    state_manager.add_event_data("complete", usable)
    state_manager.add_event_data("tails", all_events)

    complete = _model_correction(state_manager, "complete")
    tails = _model_correction(state_manager, "tails")

    _assert_same_corrected_spectrum(complete, tails)
    assert tails["n_events"] == len(usable.time)
    assert tails["n_segments"] == 4
    assert tails["exposure"] == 16
    assert tails["gti_exposure"] == 20
    assert tails["rate"] == pytest.approx(tails["n_events"] / 16)
    assert tails["selected_n_events"] > tails["n_events"]


def test_model_rate_uses_half_open_segment_and_gti_boundaries(state_manager):
    source = observed_window(((0, 13),))
    # Align each stop to a measured arrival so the source contains both
    # excluded right endpoints, including the final photon of the selection.
    stops = source.time[np.searchsorted(source.time, [4.0, 12.0])]
    gtis = np.column_stack((stops - 4, stops))
    baseline_events = observed_window(gtis)
    full = observed_window(np.column_stack((stops - 4, np.nextafter(stops, np.inf))))
    assert len(full.time) == len(baseline_events.time) + 2
    full.gti = gtis.copy()
    state_manager.add_event_data("boundaries", baseline_events)
    state_manager.add_event_data("with_stops", full)

    baseline = _model_correction(state_manager, "boundaries")
    with_stops = _model_correction(state_manager, "with_stops")

    _assert_same_corrected_spectrum(baseline, with_stops)
    assert with_stops["n_events"] == len(baseline_events.time)
    assert with_stops["exposure"] == 8
    assert with_stops["rate"] == len(baseline_events.time) / 8


def test_model_correction_is_invariant_to_photon_order(state_manager):
    events = observed_window(((0, 32),))
    shuffled_events = events.apply_mask(np.argsort(events.pi, kind="stable"))
    assert np.any(np.diff(shuffled_events.time) < 0)
    state_manager.add_event_data("ordered", events)
    state_manager.add_event_data("shuffled", shuffled_events)
    stored = state_manager.get_event_data("shuffled")
    before = stored.time.copy()

    ordered = _model_correction(state_manager, "ordered")
    shuffled = _model_correction(state_manager, "shuffled")

    _assert_same_corrected_spectrum(ordered, shuffled)
    np.testing.assert_array_equal(stored.time, before)


def test_model_rate_applies_selection_before_segment_population(state_manager):
    source = observed_window(((-2, 22),))
    source.gti = np.array([[0, 20]], dtype=np.longdouble)
    times, energies = source.time, source.energy
    state_manager.add_event_data("selected", source)
    selection = EventSelection(energy_range=(4, 8), time_intervals=((4, 14),))
    expected_count = np.count_nonzero(
        (times >= 4) & (times < 12) & (energies >= 4) & (energies < 8)
    )

    selected = _model_correction(state_manager, "selected", selection=selection)

    assert selected["n_events"] == expected_count == 51
    assert selected["exposure"] == 8
    assert selected["rate"] == expected_count / 8
    assert selected["selected_n_events"] == 59
    assert selected["gti_exposure"] == 10
    assert selected["selection"]["energy_range_kev"] == [4.0, 8.0]


def test_model_rate_excludes_skipped_single_photon_segments(state_manager):
    # The first 4 s contain one photon and are skipped by the event FFT.
    # The second segment contains four photons and contributes all exposure.
    events = observed_window(((0, 8),), pi=(74, 76))
    np.testing.assert_array_equal(np.histogram(events.time, [0, 4, 8])[0], [1, 4])
    state_manager.add_event_data("sparse", events)

    sparse = _model_correction(state_manager, "sparse")

    assert sparse["n_segments"] == 1
    assert sparse["n_events"] == 4
    assert sparse["exposure"] == 4
    assert sparse["rate"] == 1
    assert sparse["selected_n_events"] == 5
    assert sparse["warnings"]


def _coarse_clock(duration):
    # Re-express actual arrivals at the centres of coarser clock ticks.
    # This exercises non-binary clock rounding, not RXTE's native cadence.
    events = observed_window(((0, duration),))
    events.dt = 0.3
    events.time = (np.floor(events.time / events.dt) + 0.5) * events.dt
    return events


def test_model_rate_and_settings_use_actual_instrument_bin_width(state_manager):
    events = _coarse_clock(24)
    times = events.time.copy()
    assert len(times) == 836
    state_manager.add_event_data("instrument_clock", events)

    result = DeadtimeService(state_manager).calculate_pds_correction(
        "instrument_clock", dt=0.5, segment_size=3.1, dead_time=0.0001, limit_k=20
    )

    assert result["success"], result
    data = result["data"]
    assert data["requested_dt"] == 0.5
    assert data["dt"] == pytest.approx(0.6)
    assert data["requested_segment_size"] == 3.1
    assert data["segment_size"] == pytest.approx(3.0)
    assert data["n_segments"] == 8
    assert data["exposure"] == pytest.approx(24)
    assert data["n_events"] == len(times)
    assert data["rate"] == pytest.approx(len(times) / 24)
    assert any("time resolution" in item for item in data["warnings"])
    assert any("segment_size was rounded" in item for item in data["warnings"])
    assert result["warnings"] == data["warnings"]
    assert events.dt == 0.3
    np.testing.assert_array_equal(events.time, times)


def test_model_correction_validates_effective_segment_after_rounding(state_manager):
    events = _coarse_clock(3)
    state_manager.add_event_data("rounded_exposure", events)

    result = DeadtimeService(state_manager).calculate_pds_correction(
        "rounded_exposure", dt=0.5, segment_size=3.1, dead_time=0.0001, limit_k=20
    )

    assert result["success"], result
    assert result["data"]["segment_size"] == pytest.approx(3)
    assert result["data"]["exposure"] == pytest.approx(3)
    assert result["data"]["rate"] == pytest.approx(len(events.time) / 3)


@pytest.mark.parametrize(
    "segment_size,message", [(2, "complete segment"), (1.5, "3x dt")]
)
def test_model_correction_preserves_binning_warnings_when_preflight_fails(
    state_manager, segment_size, message
):
    events = _coarse_clock(4)
    indices = np.searchsorted(events.time, [0.5, 2.5])
    state_manager.add_event_data("rounded_sparse", events.apply_mask(indices))

    result = DeadtimeService(state_manager).calculate_pds_correction(
        "rounded_sparse",
        dt=0.5,
        segment_size=segment_size,
        dead_time=0.0001,
        limit_k=20,
    )

    assert not result["success"], result
    assert message in result["message"]
    assert any("time resolution" in item for item in result["warnings"])


@pytest.mark.parametrize(
    "case", ["empty", "singletons", "outside", "fragmented", "no_exposure"]
)
def test_model_correction_rejects_unusable_exposure_readably(state_manager, case):
    window = ((0, 8),)
    if case == "empty":
        events = empty_pi_band(window)
    elif case == "singletons":
        events = observed_window(window, pi=(21, 22))
        np.testing.assert_array_equal(np.histogram(events.time, [0, 4, 8])[0], [1, 1])
    elif case == "outside":
        events = observed_window(((40, 50),))
        events.gti = np.asarray(window, dtype=np.longdouble)
    elif case == "fragmented":
        events = observed_window(((0, 2), (8, 10), (16, 18)))
    else:
        events = observed_window(window)
        events.gti = events.gti[:0]
    state_manager.add_event_data("unusable", events)

    result = DeadtimeService(state_manager).calculate_pds_correction(
        "unusable", dt=0.0625, segment_size=4, dead_time=0.0001, limit_k=20
    )

    assert result["success"] is False
    assert result["data"] is None
    assert any(
        text in result["message"]
        for text in ("contains no events", "complete segment", "no good-time exposure")
    ), result


def _register_deadtime_pair(state):
    """Apply a further four-tick dead time to the two measured counters."""
    a, b = detector_pair()
    for name, stream in (("det_a", a), ("det_b", b)):
        filtered = stream.apply_deadtime(float(4 * stream.dt))
        assert np.isin(filtered.time, stream.time).all()
        state.add_event_data(name, filtered)
    return float(20 * a.dt)


def test_fad_correction_returns_finite_serializable_columns(state_manager):
    dt = _register_deadtime_pair(state_manager)
    svc = DeadtimeService(state_manager)
    result = svc.calculate_fad_correction(
        "det_a", "det_b", dt=dt, segment_size=26 * dt, smoothing_length=3
    )
    assert result["success"], result
    json.dumps(result, allow_nan=False)
    data = result["data"]

    assert data["n_segments"] == 32
    assert data["norm"] == "frac"
    n_freq = len(data["freq"])
    assert n_freq > 0
    for column in ("pds1", "pds2", "ptot", "cs"):
        values = data[column]
        assert len(values) == n_freq
        assert all(v is not None for v in values)
        assert np.isfinite(np.asarray(values, dtype=float)).all()
    # cs is the magnitude of a complex column; the signed cospectrum comes too.
    assert len(data["cs_real"]) == n_freq
    assert all(v >= 0 for v in data["cs"])
    assert not any("fewer than 30" in w for w in data["warnings"])


def test_fad_correction_warns_below_thirty_segments_but_still_computes(state_manager):
    dt = _register_deadtime_pair(state_manager) / 2
    svc = DeadtimeService(state_manager)
    result = svc.calculate_fad_correction(
        "det_a", "det_b", dt=dt, segment_size=220 * dt, smoothing_length=3
    )
    assert result["success"], result
    assert result["data"]["n_segments"] == 8
    assert any("fewer than 30" in w for w in result["data"]["warnings"])
    assert len(result["data"]["freq"]) > 0


def test_fad_correction_does_not_mutate_stored_event_lists(state_manager):
    # FAD assigns the GTI intersection onto BOTH inputs; the service must shield
    # the objects held in StateManager from that side effect.
    a, b = detector_pair()
    a.gti = np.array([[a.gti[0, 0], a.time[-10]]])
    b.gti = np.array([[b.time[20], b.gti[0, 1]]])
    assert a.gti[0, 0] < b.gti[0, 0] < a.gti[0, 1] < b.gti[0, 1]
    expected = {}
    for name, stream in (("gti_a", a), ("gti_b", b)):
        expected[name] = (stream.time.copy(), stream.gti.copy())
        state_manager.add_event_data(name, stream)

    dt = float(100 * a.dt)
    result = DeadtimeService(state_manager).calculate_fad_correction(
        "gti_a", "gti_b", dt=dt, segment_size=64 * dt, smoothing_length=3
    )
    assert result["success"], result
    for name, (times, gtis) in expected.items():
        stored = state_manager.get_event_data(name)
        np.testing.assert_array_equal(stored.time, times)
        np.testing.assert_array_equal(stored.gti, gtis)


def test_fad_correction_is_invariant_to_photon_order(state_manager):
    originals = {}
    for name, stream in zip(("a", "b"), detector_pair()):
        shuffled = stream.apply_mask(np.arange(len(stream.time))[::-1])
        originals[name] = shuffled.time.copy()
        state_manager.add_event_data(name, stream)
        state_manager.add_event_data(f"{name}_shuffled", shuffled)
    service = DeadtimeService(state_manager)
    dt = float(20 * stream.dt)
    options = dict(dt=dt, segment_size=24 * dt, smoothing_length=3)

    ordered = service.calculate_fad_correction("a", "b", **options)
    shuffled = service.calculate_fad_correction("a_shuffled", "b_shuffled", **options)

    assert ordered["success"], ordered
    assert shuffled["success"], shuffled
    for column in ("freq", "pds1", "pds2", "ptot", "cs", "cs_real"):
        np.testing.assert_array_equal(ordered["data"][column], shuffled["data"][column])
    for name, values in originals.items():
        np.testing.assert_array_equal(
            state_manager.get_event_data(f"{name}_shuffled").time, values
        )


@pytest.fixture
def rxte_pair(state_manager):
    state_manager.add_event_data("ev1", observed_window(pi=(0, 64)))
    state_manager.add_event_data("ev2", observed_window(pi=(64, 256)))
    return state_manager


def test_fad_correction_missing_event_list_soft_fails(rxte_pair):
    svc = DeadtimeService(rxte_pair)
    result = svc.calculate_fad_correction("ev1", "nope", dt=1 / 64, segment_size=8.0)
    assert not result["success"]
    assert "not found" in result["message"]


def test_fad_correction_rejects_disjoint_event_lists(rxte_pair):
    rxte_pair.add_event_data("ev_far", observed_window(((72, 88),)))
    svc = DeadtimeService(rxte_pair)
    result = svc.calculate_fad_correction("ev1", "ev_far", dt=1 / 64, segment_size=8.0)
    assert not result["success"]
    assert "no overlapping time range" in result["message"]


def test_fad_correction_rejects_tiny_segment_size(rxte_pair):
    svc = DeadtimeService(rxte_pair)
    result = svc.calculate_fad_correction("ev1", "ev2", dt=0.0625, segment_size=0.125)
    assert not result["success"]
    assert "3x dt" in result["message"]


def test_fad_correction_rejects_empty_event_list(rxte_pair):
    # `EventList(time=np.array([]))` normalizes `.time` to None, not an empty
    # array, so the preflight must not call `len()` on it directly (that
    # would raise a raw TypeError instead of a readable rejection).
    rxte_pair.add_event_data(
        "ev_empty", empty_pi_band(((0, 64),))
    )
    svc = DeadtimeService(rxte_pair)

    result = svc.calculate_fad_correction("ev1", "ev_empty", dt=1 / 64, segment_size=8.0)
    assert not result["success"]
    assert result["data"] is None
    assert "contains no events" in result["message"]

    # Same rejection regardless of which argument position is empty.
    result_swapped = svc.calculate_fad_correction(
        "ev_empty", "ev1", dt=1 / 64, segment_size=8.0
    )
    assert not result_swapped["success"]
    assert "contains no events" in result_swapped["message"]


def test_fad_correction_rejects_zero_exposure_event_list(rxte_pair):
    # A fully-screened observation: real event times, but a GTI array with
    # zero rows (all good time removed by screening). Before the preflight
    # this reached stingray's FAD() unguarded and raised a bare
    # `IndexError: list index out of range`.
    screened = observed_window()
    screened.gti = screened.gti[screened.gti[:, 0] > screened.time[-1]]
    assert screened.gti.shape == (0, 2)
    rxte_pair.add_event_data("ev_no_gti", screened)
    svc = DeadtimeService(rxte_pair)

    result = svc.calculate_fad_correction("ev1", "ev_no_gti", dt=1 / 64, segment_size=8.0)
    assert not result["success"]
    assert result["data"] is None
    assert "no good-time exposure" in result["message"]
    assert "ev_no_gti" in result["message"]


def test_fad_correction_handles_nan_fad_delta_without_crashing(state_manager):
    # Force fad_delta to NaN the same way a real user would trigger it: pick
    # the same event list for both "detectors" (e.g. testing with one loaded
    # file, or accidentally selecting the same detector twice). The smoothed
    # Fourier difference between two byte-identical inputs is exactly zero,
    # so `average_diff / smooth_real**0.5` is 0/0 -> NaN -> fad_delta is NaN.
    # Without a finite-or-None guard, that NaN reaches `json.dumps(...,
    # allow_nan=False)` unguarded and turns a success:true result into an
    # unhandled 500 at the JSON-encoding layer.
    state_manager.add_event_data("ev1", observed_window())
    svc = DeadtimeService(state_manager)
    result = svc.calculate_fad_correction("ev1", "ev1", dt=1.0 / 512, segment_size=2.0)

    assert result["success"], result
    json.dumps(result, allow_nan=False)  # must not raise
    data = result["data"]

    assert data["fad_delta"] is None
    assert data["n_segments"] == 32  # 64 s / 2 s segments, above MIN_FAD_SEGMENTS
    assert any(
        "fad_delta" in w and "could not be computed" in w for w in data["warnings"]
    )


def _client(state):
    """httpx client over the real app, wired to a pre-populated StateManager."""
    from main import create_app

    app = create_app(session_secret=TEST_BACKEND_SESSION_SECRET)
    # ASGITransport does not run the lifespan; provide state manually.
    app.state.state_manager = state
    app.state.performance_monitor = PerformanceMonitor()
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers=TEST_BACKEND_AUTH_HEADERS,
    )


@pytest.mark.asyncio
async def test_pds_correction_route_matches_the_request_contract(deadtime_state):
    async with _client(deadtime_state) as client:
        response = await client.post(
            "/api/deadtime/pds-correction",
            json={
                "event_list_name": "ev1",
                "dt": 0.0625,
                "segment_size": 8.0,
                "dead_time": 0.0001,
                "background_rate": 0.0,
                "limit_k": 200,
            },
        )
    assert response.status_code == 200
    body = response.json()
    assert body["success"], body
    data = body["data"]
    assert set(
        [
            "freq",
            "power_uncorrected",
            "power_corrected",
            "rate",
            "n_segments",
            "warnings",
        ]
    ) <= set(data)
    assert data["n_segments"] == 8  # 64 s / 8 s segments


@pytest.mark.asyncio
async def test_fad_correction_route_matches_the_request_contract(state_manager):
    dt = _register_deadtime_pair(state_manager)
    async with _client(state_manager) as client:
        response = await client.post(
            "/api/deadtime/fad-correction",
            json={
                "event_list_1_name": "det_a",
                "event_list_2_name": "det_b",
                "dt": dt,
                "segment_size": 26 * dt,
                "smoothing_length": 3,
                "norm": "frac",
            },
        )
    assert response.status_code == 200
    body = response.json()
    assert body["success"], body
    data = body["data"]
    assert set(["freq", "pds1", "pds2", "ptot", "cs", "n_segments", "warnings"]) <= set(
        data
    )
    assert data["n_segments"] == 32
