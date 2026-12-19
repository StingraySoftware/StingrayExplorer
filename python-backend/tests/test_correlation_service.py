"""Tests for CorrelationService (auto/cross correlation).

RXTE/PCA M82 and the no-GTI AstroSat/LAXPC Crab excerpt. Time cuts, PI
bands and controlled changes of clock or row order retain the measured rows.
"""

import json

import httpx
import numpy as np
import pytest
from stingray.crosscorrelation import CrossCorrelation

from services.correlation_service import (
    MAX_BINS,
    CorrelationService,
    _shared_grid_lightcurves,
)
from services.state_manager import StateManager
from tests.mission_astrosat import crab_events
from tests.mission_rxte import local_epoch_events, reference_events
from tests.backend_auth import (
    TEST_BACKEND_AUTH_HEADERS,
    TEST_BACKEND_SESSION_SECRET,
)
from utils.performance_monitor import PerformanceMonitor

DT = 0.05
LENGTH = 64.0


def _window(events, start=0.0, stop=LENGTH, *, band=None):
    """Select a complete interval of the measured M82 exposure."""
    assert events.gti[0, 0] <= start < stop <= events.gti[0, 1]
    take = (events.time >= start) & (events.time < stop)
    if band is not None:
        take &= band
    result = events.apply_mask(take)
    result.gti = np.array([[start, stop]], dtype=np.longdouble)
    return result


@pytest.fixture
def measured_state(state_manager: StateManager) -> StateManager:
    events = local_epoch_events()
    full = _window(events)
    assert len(full.time) == 2198
    for name, photons in (
        ("ev1", _window(events, band=events.pi < 64)),
        ("ev2", _window(events, band=events.pi >= 64)),
        ("m82", full),
        # Controlled clock translation of the same photons, not an astrophysical lag.
        ("ev_delayed", full.shift(0.5)),
        ("ev_truncated", _window(events, 16.0)),
    ):
        state_manager.add_event_data(name, photons)
    return state_manager


# --------------------------------------------------------------------------
# auto-correlation
# --------------------------------------------------------------------------


def test_auto_correlation_serializes_with_zero_time_shift(measured_state):
    svc = CorrelationService(measured_state)
    result = svc.auto_correlation("ev1", dt=DT)
    assert result["success"], result
    json.dumps(result, allow_nan=False)
    data = result["data"]
    assert data["time_shift"] == 0.0
    assert data["mode"] == "same"
    assert data["norm"] == "none"
    assert data["dt"] == DT
    assert data["n"] == len(data["corr"]) == len(data["time_lags"])
    assert isinstance(data["warnings"], list)
    # Explicit observing exposure, including empty edge bins, is 64 seconds.
    assert data["n"] == 1280


def test_auto_correlation_full_mode_doubles_the_lag_axis(measured_state):
    svc = CorrelationService(measured_state)
    same = svc.auto_correlation("ev1", dt=DT, mode="same")
    full = svc.auto_correlation("ev1", dt=DT, mode="full")
    assert full["success"], full
    assert full["data"]["mode"] == "full"
    assert full["data"]["n"] == 2 * same["data"]["n"] - 1
    assert len(full["data"]["time_lags"]) == full["data"]["n"]


def test_auto_correlation_variance_norm_is_bounded(measured_state):
    # AutoCorrelation drops norm. Compare a measured positive-variance window
    # directly with CrossCorrelation(lc, lc) and the independent zero-lag sum.
    events = _window(local_epoch_events(), 7, 19)
    measured_state.add_event_data("bright", events)
    lc = events.to_lc(dt=4)
    np.testing.assert_array_equal(lc.counts, [170, 127, 121])
    direct = CrossCorrelation(lc, lc, mode="same", norm="variance")
    svc = CorrelationService(measured_state)
    raw = svc.auto_correlation("bright", dt=4, norm="none")
    normed = svc.auto_correlation("bright", dt=4, norm="variance")
    assert normed["success"], normed
    json.dumps(normed, allow_nan=False)
    assert normed["data"]["norm"] == "variance"
    assert normed["data"]["time_shift"] == 0.0
    peak_raw = max(v for v in raw["data"]["corr"] if v is not None)
    peak_normed = max(v for v in normed["data"]["corr"] if v is not None)
    assert peak_raw > 1000.0
    assert 0 < peak_normed < 2.0
    assert peak_raw == pytest.approx(np.sum((lc.counts - lc.counts.mean()) ** 2))
    np.testing.assert_allclose(normed["data"]["corr"], direct.corr, rtol=1e-12)
    np.testing.assert_array_equal(normed["data"]["time_lags"], direct.time_lags)


def test_auto_correlation_rejects_unknown_mode(measured_state):
    svc = CorrelationService(measured_state)
    result = svc.auto_correlation("ev1", dt=DT, mode="valid")
    assert not result["success"]
    assert "mode" in result["message"]
    assert "same" in result["message"] and "full" in result["message"]


def test_auto_correlation_rejects_unknown_norm(measured_state):
    svc = CorrelationService(measured_state)
    result = svc.auto_correlation("ev1", dt=DT, norm="leahy")
    assert not result["success"]
    assert "norm" in result["message"]


def test_auto_correlation_rejects_unknown_event_list(measured_state):
    svc = CorrelationService(measured_state)
    result = svc.auto_correlation("nope", dt=DT)
    assert not result["success"]
    assert "not found" in result["message"]
    assert result["data"] is None


def test_auto_correlation_rejects_non_positive_dt(measured_state):
    svc = CorrelationService(measured_state)
    result = svc.auto_correlation("ev1", dt=0.0)
    assert not result["success"]
    assert "dt" in result["message"]


def test_auto_correlation_rejects_dt_larger_than_the_data(measured_state):
    svc = CorrelationService(measured_state)
    result = svc.auto_correlation("ev1", dt=40.0)
    assert not result["success"]
    assert "at least 3" in result["message"]


# --------------------------------------------------------------------------
# cross-correlation
# --------------------------------------------------------------------------


def test_cross_correlation_sign_convention_for_delayed_second_list(measured_state):
    # ev_delayed = m82 + 0.5 s, so the FIRST list leads and time_shift < 0.
    # Documented for the UI as: positive time_shift means the first list lags
    # the second.
    svc = CorrelationService(measured_state)
    result = svc.cross_correlation("m82", "ev_delayed", dt=DT)
    assert result["success"], result
    assert result["data"]["time_shift"] == pytest.approx(-0.5, abs=2 * DT)
    # ...and the reversed pair flips the sign.
    reversed_result = svc.cross_correlation("ev_delayed", "m82", dt=DT)
    assert reversed_result["data"]["time_shift"] == pytest.approx(0.5, abs=2 * DT)


def test_cross_correlation_bins_both_lists_on_one_shared_grid(measured_state):
    # ev_truncated holds the same photons as m82 but only from t=16 s on.
    # Binning each list independently (EventList.to_lc) puts identical features
    # 320 bins apart, and stingray correlates by POSITION, so the naive answer
    # is time_shift = +16.0 s. A shared bin-edge grid gives the true 0.0 s.
    m82 = measured_state.get_event_data("m82")
    ev_truncated = measured_state.get_event_data("ev_truncated")
    naive = CrossCorrelation(
        m82.to_lc(dt=DT), ev_truncated.to_lc(dt=DT), mode="same"
    )
    assert abs(float(naive.time_shift)) > 10.0  # measured 16.0

    svc = CorrelationService(measured_state)
    result = svc.cross_correlation("m82", "ev_truncated", dt=DT)
    assert result["success"], result
    assert result["data"]["time_shift"] == pytest.approx(0.0, abs=2 * DT)
    assert result["data"]["n"] * DT == LENGTH - 16.0
    assert result["data"]["n"] < 0.8 * (LENGTH / DT)


def test_cross_correlation_warns_when_the_common_range_crops_the_data(measured_state):
    svc = CorrelationService(measured_state)
    result = svc.cross_correlation("m82", "ev_truncated", dt=DT)
    assert result["success"], result
    assert any("common time range" in w for w in result["data"]["warnings"])


def test_cross_correlation_serializes_for_independent_lists(measured_state):
    svc = CorrelationService(measured_state)
    result = svc.cross_correlation("ev1", "ev2", dt=DT)
    assert result["success"], result
    json.dumps(result, allow_nan=False)
    data = result["data"]
    assert data["dt"] == DT
    assert data["mode"] == "same"
    assert data["norm"] == "none"
    assert data["n"] == len(data["corr"]) == len(data["time_lags"])
    assert isinstance(data["warnings"], list)


def test_cross_correlation_variance_nan_nulls_the_time_shift(measured_state):
    # Complementary bands in the first 96 s of the common RXTE GTI have
    # opposite noise-subtracted variance signs, so the denominator is NaN.
    events = reference_events()
    start = events.gti[0, 0]
    for name, band, expected in (
        ("low", events.pi < 64, [636, 519, 569]),
        ("high", events.pi >= 64, [505, 545, 537]),
    ):
        photons = _window(events, start, start + 96, band=band)
        measured_state.add_event_data(name, photons)
        lc = photons.to_lc(dt=32)
        np.testing.assert_array_equal(lc.counts, expected)
        assert (np.var(lc.counts) > np.mean(lc.counts_err) ** 2) == (name == "low")
    svc = CorrelationService(measured_state)
    result = svc.cross_correlation("high", "low", dt=32, norm="variance")
    assert result["success"], result
    json.dumps(result, allow_nan=False)
    data = result["data"]
    assert data["time_shift"] is None
    assert all(v is None for v in data["corr"])
    assert any("NaN" in w for w in data["warnings"])
    assert any("negative" in w.lower() for w in data["warnings"])


def test_cross_correlation_rejects_disjoint_event_lists(measured_state):
    measured_state.add_event_data("ev_far", _window(local_epoch_events(), 72, 90))
    svc = CorrelationService(measured_state)
    result = svc.cross_correlation("ev1", "ev_far", dt=DT)
    assert not result["success"]
    assert "no overlapping" in result["message"]


def test_cross_correlation_rejects_unknown_event_lists(measured_state):
    svc = CorrelationService(measured_state)
    first = svc.cross_correlation("nope", "ev2", dt=DT)
    assert not first["success"]
    assert "nope" in first["message"] and "not found" in first["message"]
    second = svc.cross_correlation("ev1", "nope", dt=DT)
    assert not second["success"]
    assert "nope" in second["message"] and "not found" in second["message"]


def test_cross_correlation_rejects_unknown_mode(measured_state):
    svc = CorrelationService(measured_state)
    result = svc.cross_correlation("ev1", "ev2", dt=DT, mode="valid")
    assert not result["success"]
    assert "mode" in result["message"]


def test_cross_correlation_rejects_unknown_norm(measured_state):
    svc = CorrelationService(measured_state)
    result = svc.cross_correlation("ev1", "ev2", dt=DT, norm="frac")
    assert not result["success"]
    assert "norm" in result["message"]


def test_cross_correlation_rejects_dt_larger_than_the_overlap(measured_state):
    svc = CorrelationService(measured_state)
    result = svc.cross_correlation("ev1", "ev2", dt=30.0)
    assert not result["success"]
    assert "at least 3" in result["message"]


def test_cross_correlation_full_mode_lengths_agree(measured_state):
    svc = CorrelationService(measured_state)
    result = svc.cross_correlation("m82", "ev_delayed", dt=DT, mode="full")
    assert result["success"], result
    data = result["data"]
    # stingray's cross= construction path desyncs corr/time_lags in 'full'
    # mode; the two-Lightcurve path used here must not.
    assert data["n"] == len(data["corr"]) == len(data["time_lags"])
    assert data["time_shift"] == pytest.approx(-0.5, abs=2 * DT)


def test_variance_norm_warns_when_noise_subtracted_variance_is_negative(measured_state):
    # Both PI bands have negative terms. Their positive product hides the
    # problem if the caller only looks for NaN.
    first, second, *_ = _shared_grid_lightcurves(
        measured_state.get_event_data("ev1"), measured_state.get_event_data("ev2"), DT
    )
    for lc in (first, second):
        assert np.var(lc.counts) < np.mean(lc.counts_err) ** 2
    svc = CorrelationService(measured_state)
    result = svc.cross_correlation("ev1", "ev2", dt=DT, norm="variance")
    assert result["success"], result
    assert result["data"]["time_shift"] is not None
    assert any("negative" in w.lower() for w in result["data"]["warnings"])


# --------------------------------------------------------------------------
# grid robustness (unsorted input, bin cap, dt fidelity, float precision)
# --------------------------------------------------------------------------


def test_cross_correlation_uses_the_full_span_of_an_unsorted_event_list(measured_state):
    # EventList.read() does not forward skip_checks in stingray 2.2.10, so real
    # unsorted event files reach the service with time[0]/time[-1] pointing at
    # interior photons. Deriving the grid from them correlated a sliver of the
    # data (measured 26 lags instead of ~1280) or inverted start/stop and faked
    # a "no overlapping time range" rejection.
    ordered_events = measured_state.get_event_data("m82")
    events = ordered_events.apply_mask(np.roll(np.arange(len(ordered_events.time)), 70))
    assert float(events.time[0]) > float(np.min(events.time))
    assert float(events.time[-1]) < float(np.max(events.time))
    measured_state.add_event_data("ev_shuffled", events)

    svc = CorrelationService(measured_state)
    ordered = svc.cross_correlation("m82", "ev_delayed", dt=DT)
    unordered = svc.cross_correlation("ev_shuffled", "ev_delayed", dt=DT)
    assert unordered["success"], unordered
    # np.histogram is order-independent, so the results must be identical.
    assert unordered["data"]["n"] == ordered["data"]["n"]
    assert unordered["data"]["corr"] == ordered["data"]["corr"]
    assert unordered["data"]["time_shift"] == ordered["data"]["time_shift"]
    # The grid spans the whole overlap (~63.5 s), not an interior sliver.
    assert unordered["data"]["n"] * DT == pytest.approx(LENGTH - 0.5, abs=0.5)

    # The auto path used to derive its span the same way.
    assert (
        svc.auto_correlation("ev_shuffled", dt=DT)["data"]["n"]
        == svc.auto_correlation("m82", dt=DT)["data"]["n"]
    )


def test_correlation_rejects_a_dt_that_would_blow_up_the_bin_count(measured_state):
    # Nothing else bounds the grid: two 3 ks lists at dt=1e-3 already serialise
    # ~93 MB of JSON and add ~750 MB of RSS, and a finer dt OOMs the backend.
    svc = CorrelationService(measured_state)
    cases = (
        (svc.auto_correlation("ev1", dt=1e-5), "the span of 'ev1'"),
        (svc.cross_correlation("ev1", "ev2", dt=1e-5), "the overlapping time range"),
    )
    for result, what in cases:
        assert not result["success"], result
        assert result["data"] is None
        message = result["message"]
        assert message.startswith(f"dt (1e-05s) over {what} (64.")
        assert "bins;" in message
        assert (
            f"increase dt or shorten the range (the cap is {MAX_BINS:,} bins)"
            in message
        )
        # Explicit GTIs preserve the entire 64 seconds of observing exposure.
        assert "6,400,000" in message

    # A large-but-workable grid is still accepted.
    ok = svc.cross_correlation("ev1", "ev2", dt=1e-3)
    assert ok["success"], ok
    assert ok["data"]["n"] < MAX_BINS


def test_requested_dt_is_the_dt_used_by_both_endpoints(state_manager):
    # Use a non-integral number of the actual PCA ticks (2**-20 s).
    # At half a tick, rounding up to the instrument resolution would halve
    # the number of bins. Limit the window to 1,280 bins around a measured photon.
    events = local_epoch_events()
    dt = events.dt / 2
    start = events.time[0] - 640 * dt
    for name in ("ev_res", "ev_res_copy"):
        state_manager.add_event_data(name, _window(events, start, start + 1280 * dt))
    svc = CorrelationService(state_manager)
    auto = svc.auto_correlation("ev_res", dt=dt)
    cross = svc.cross_correlation("ev_res", "ev_res_copy", dt=dt)
    assert auto["success"], auto
    assert cross["success"], cross
    assert auto["data"]["dt"] == dt
    assert cross["data"]["dt"] == dt
    assert auto["data"]["n"] == cross["data"]["n"] == 1280
    # The success message must describe the run that actually happened.
    assert f"({auto['data']['n']} lags, dt={dt}s)" in auto["message"]
    assert f"({cross['data']['n']} lags, dt={dt}s)" in cross["message"]
    # Binning on our own grid bypasses stingray's beat-artefact guard, so the
    # mismatch is surfaced instead of silently rewriting the user's dt.
    for result in (auto, cross):
        assert any("time resolution" in w for w in result["data"]["warnings"])


def test_large_absolute_times_do_not_stretch_the_lag_axis(state_manager):
    # The original M82 MET exceeds 5e8 s. Adding dt on this absolute clock
    # repeatedly would accumulate a measurable drift in the bin edges.
    events = reference_events()
    start = events.gti[0, 0]
    assert start > 5e8
    first = _window(events, start, start + LENGTH)
    state_manager.add_event_data("ev_met", first)
    state_manager.add_event_data("ev_met_delayed", first.shift(0.5))
    lc1, lc2, grid_start, grid_stop = _shared_grid_lightcurves(
        state_manager.get_event_data("ev_met"),
        state_manager.get_event_data("ev_met_delayed"),
        0.01,
    )
    assert lc1.n == lc2.n
    assert (grid_stop - grid_start) / lc1.n == pytest.approx(0.01, abs=1e-9)

    svc = CorrelationService(state_manager)
    result = svc.cross_correlation("ev_met", "ev_met_delayed", dt=DT)
    assert result["success"], result
    assert result["data"]["time_shift"] == pytest.approx(-0.5, abs=2 * DT)


# --------------------------------------------------------------------------
# exposure policy: one continuous GTI, with no artificial exposure in gaps
# --------------------------------------------------------------------------


def test_auto_correlation_rejects_disjoint_good_time_intervals(state_manager):
    events = _window(local_epoch_events(), 0, 10)
    events.gti = np.array([[0.0, 4.0], [6.0, 10.0]])
    state_manager.add_event_data("gapped", events)

    result = CorrelationService(state_manager).auto_correlation("gapped", dt=0.5)

    assert not result["success"], result
    assert "continuous" in result["message"]
    assert "GTI" in result["message"]
    assert "select" in result["message"].lower()


def test_correlation_accepts_exactly_adjacent_gtis_as_continuous_exposure(
    state_manager,
):
    events = local_epoch_events()
    for name, gtis in (
        ("adjacent", [[0.0, 32.0], [32.0, LENGTH]]),
        ("continuous", [[0.0, LENGTH]]),
    ):
        selected = _window(events)
        selected.gti = np.array(gtis)
        state_manager.add_event_data(name, selected)
    svc = CorrelationService(state_manager)

    auto = svc.auto_correlation("adjacent", dt=DT)
    cross = svc.cross_correlation("adjacent", "continuous", dt=DT)
    expected = svc.auto_correlation("continuous", dt=DT)

    assert auto["success"], auto
    assert cross["success"], cross
    assert expected["success"], expected
    assert auto["data"]["corr"] == cross["data"]["corr"] == expected["data"]["corr"]
    assert cross["data"]["time_shift"] == 0.0
    np.testing.assert_array_equal(
        state_manager.get_event_data("adjacent").gti,
        [[0.0, 32.0], [32.0, LENGTH]],
    )


def test_cross_correlation_rejects_multiple_disjoint_common_gtis(state_manager):
    events = local_epoch_events()
    for name, band in (("first", events.pi < 64), ("second", events.pi >= 64)):
        photons = _window(events, 0, 12, band=band)
        photons.gti = np.array([[0.0, 4.0], [6.0, 12.0]])
        state_manager.add_event_data(name, photons)

    result = CorrelationService(state_manager).cross_correlation(
        "first", "second", dt=0.5
    )

    assert not result["success"], result
    assert "continuous" in result["message"]
    assert "GTI" in result["message"]
    assert "select" in result["message"].lower()


def test_cross_correlation_rejects_nonoverlapping_gtis_despite_overlapping_photons(
    state_manager,
):
    # Input files can retain unscreened photons outside their GTIs. Their time
    # extrema overlap, but there is no common observing exposure to correlate.
    events = local_epoch_events()
    for name, interval in (("early", [0.0, 4.0]), ("late", [6.0, 10.0])):
        photons = _window(events, 0, 10)
        photons.gti = np.array([interval])
        state_manager.add_event_data(name, photons)

    result = CorrelationService(state_manager).cross_correlation(
        "early", "late", dt=0.5
    )

    assert not result["success"], result
    assert "overlap" in result["message"].lower()
    assert "GTI" in result["message"] or "good-time" in result["message"]


def test_shared_grid_uses_only_one_continuous_common_gti_and_full_bins():
    # The first observation is gapped, but the second selects a single
    # continuous portion. Events at the final GTI boundary belong to no bin.
    events = local_epoch_events()
    first = _window(events, 0, 12)
    first.gti = np.array([[0.0, 4.0], [6.0, 12.0]])
    second = _window(events, 6, 12, band=events.pi < 64)
    boundary = second.time[second.time >= 11][0]
    assert boundary in first.time and boundary < 11.5
    second.gti = np.array([[boundary - 4, boundary + 0.1]])
    original = [
        (np.array(events.time, copy=True), np.array(events.gti, copy=True))
        for events in (first, second)
    ]

    lc1, lc2, start, stop = _shared_grid_lightcurves(first, second, dt=1.0)

    assert start == boundary - 4
    assert stop == boundary
    assert lc1.dt == lc2.dt == 1.0
    assert lc1.n == lc2.n == 4
    np.testing.assert_array_equal(lc1.time, start + np.arange(4) + 0.5)
    np.testing.assert_array_equal(lc2.time, lc1.time)
    for curve, photons in ((lc1, first), (lc2, second)):
        expected = [
            np.count_nonzero((photons.time >= left) & (photons.time < left + 1))
            for left in start + np.arange(4)
        ]
        np.testing.assert_array_equal(curve.counts, expected)
    np.testing.assert_array_equal(lc1.gti, [[start, stop]])
    np.testing.assert_array_equal(lc2.gti, lc1.gti)
    for events, (times, gtis) in zip((first, second), original):
        np.testing.assert_array_equal(events.time, times)
        np.testing.assert_array_equal(events.gti, gtis)


def test_auto_correlation_excludes_out_of_gti_photons_without_mutating_inputs(
    state_manager,
):
    dirty = _window(local_epoch_events(), 0, 10)
    right = dirty.time[dirty.time >= 8][0]
    screened = _window(dirty, right - 6, right)
    dirty.gti = screened.gti.copy()
    assert dirty.time[0] < right - 6 and right in dirty.time and right not in screened.time
    state_manager.add_event_data("dirty", dirty)
    state_manager.add_event_data("screened", screened)
    original_times = np.array(dirty.time, copy=True)
    original_gtis = np.array(dirty.gti, copy=True)
    svc = CorrelationService(state_manager)

    result = svc.auto_correlation("dirty", dt=1.0)
    expected = svc.auto_correlation("screened", dt=1.0)

    assert result["success"], result
    assert expected["success"], expected
    assert result["data"]["n"] == 6
    assert result["data"]["corr"] == expected["data"]["corr"]
    assert result["data"]["time_lags"] == expected["data"]["time_lags"]
    np.testing.assert_array_equal(dirty.time, original_times)
    np.testing.assert_array_equal(dirty.gti, original_gtis)


def test_correlation_does_not_materialize_a_missing_parent_gti(state_manager):
    events = crab_events()
    assert events._gti is None
    state_manager.add_event_data("implicit", events)
    svc = CorrelationService(state_manager)

    auto = svc.auto_correlation("implicit", dt=0.01)
    cross = svc.cross_correlation("implicit", "implicit", dt=0.01)

    assert auto["success"], auto
    assert cross["success"], cross
    assert auto["data"]["corr"] == cross["data"]["corr"]
    assert events._gti is None


@pytest.mark.parametrize("gtis", [[], [[0.0, np.nan]], [[4.0, 2.0]]])
def test_auto_correlation_rejects_invalid_explicit_gtis(state_manager, gtis):
    events = _window(local_epoch_events())
    # Preserve invalid imported metadata so the service's validator handles it.
    events._gti = np.asarray(gtis)
    state_manager.add_event_data("invalid", events)

    result = CorrelationService(state_manager).auto_correlation("invalid", dt=0.5)

    assert not result["success"], result
    assert "GTI" in result["message"] or "good-time" in result["message"]


@pytest.mark.parametrize(
    "attribute, first_value, second_value",
    [
        ("mjdref", 59000.0, 59001.0),
        ("timesys", "tt", "tdb"),
        ("timeref", "local", "solarsystem"),
        ("ephem", "de200", "de440"),
    ],
)
def test_cross_correlation_rejects_incompatible_time_references(
    state_manager, attribute, first_value, second_value
):
    # Deliberately conflict one metadata field at a time on measured rows.
    for name, value in (("first", first_value), ("second", second_value)):
        events = _window(local_epoch_events(), 0, 10)
        setattr(events, attribute, value)
        state_manager.add_event_data(name, events)

    result = CorrelationService(state_manager).cross_correlation(
        "first", "second", dt=0.5
    )

    assert not result["success"], result
    assert attribute.upper() in result["message"].upper()


# --------------------------------------------------------------------------
# routes
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_correlation_routes_are_wired(measured_state):
    from main import create_app

    app = create_app(session_secret=TEST_BACKEND_SESSION_SECRET)
    app.state.state_manager = measured_state
    app.state.performance_monitor = PerformanceMonitor()

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
        headers=TEST_BACKEND_AUTH_HEADERS,
    ) as client:
        auto = await client.post(
            "/api/correlation/auto-correlation",
            json={"event_list_name": "ev1", "dt": DT},
        )
        cross = await client.post(
            "/api/correlation/cross-correlation",
            json={
                "event_list_1_name": "ev1",
                "event_list_2_name": "ev2",
                "dt": DT,
                "mode": "same",
                "norm": "none",
            },
        )

    assert auto.status_code == 200
    assert auto.json()["success"], auto.json()
    assert auto.json()["data"]["time_shift"] == 0.0
    assert cross.status_code == 200
    assert cross.json()["success"], cross.json()
    assert "warnings" in cross.json()["data"]


@pytest.mark.asyncio
async def test_correlation_routes_soft_fail_with_http_200(measured_state):
    from main import create_app

    app = create_app(session_secret=TEST_BACKEND_SESSION_SECRET)
    app.state.state_manager = measured_state
    app.state.performance_monitor = PerformanceMonitor()

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
        headers=TEST_BACKEND_AUTH_HEADERS,
    ) as client:
        response = await client.post(
            "/api/correlation/auto-correlation",
            json={"event_list_name": "missing", "dt": DT},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["success"] is False
    assert body["data"] is None
