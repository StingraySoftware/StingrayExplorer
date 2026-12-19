"""RXTE PCA GTI endpoints in colour diagrams and hardness-intensity results."""

import numpy as np
import pytest

from models.event_selection import NonSpectralEventSelection
from services.color_service import ColorService
from services.scientific_compatibility import time_segmented_events
from services.state_manager import StateManager
from tests.mission_rxte import load_observation, reference_events


@pytest.mark.parametrize("tail", [0, 3])
def test_colour_exposure_excludes_unobserved_tick(tail):
    state = StateManager()
    load_observation(state)
    events = reference_events()
    t = events.gti[0, 0]
    gtis = t + np.array([[0, 8 - events.dt], [16, 24 + tail]], dtype=np.longdouble)
    observed = np.logical_or.reduce([
        (events.time >= lo) & (events.time < hi) for lo, hi in gtis
    ])
    selected = events.apply_mask(observed)
    selected.gti = gtis
    segmented = time_segmented_events(selected)
    soft, hard, total = [0.5, 6], [6, 80], [0.5, 80]
    start, stop, colour, errors = segmented.get_color_evolution([soft, hard], segment_size=8)
    _, _, rates, noise = segmented.get_intensity_evolution(total, segment_size=8)
    result = ColorService(state).color_evolution(
        "m82", soft, hard, total, segment_size=8, output_name="colours",
        selection=NonSpectralEventSelection(gti=gtis.tolist()),
    )
    assert result["success"], result["message"]
    data = result["data"]
    for field, measured in (
        ("start", start), ("stop", stop), ("color1", colour), ("color1_error", errors),
        ("intensity", rates), ("intensity_error", noise),
    ):
        np.testing.assert_array_equal(data[field], measured)
    assert len(start) == 2
    for i, lo in enumerate(start):
        energy = selected.energy[(selected.time >= lo) & (selected.time < lo + 8)]
        a = np.count_nonzero((energy >= 0.5) & (energy < 6))
        b = np.count_nonzero((energy >= 6) & (energy < 80))
        assert rates[i] == (a + b) / 8
        assert noise[i] == np.sqrt(a + b) / 8
        assert colour[i] == b / a
        assert errors[i] == pytest.approx((b / a) * (1 / np.sqrt(a) + 1 / np.sqrt(b)), rel=2e-15)
    for record in (data, state.get_analysis_result("colours")):
        assert record["exposure_total"] == 16 + tail - events.dt
        assert record["exposure_used"] == 16 - events.dt
        assert any("tolerance" in note and "intensity" in note for note in record["warnings"])


@pytest.mark.parametrize("second_duration", [8, 3])
def test_colour_tolerance_does_not_borrow_next_gti_photon(second_duration):
    state = StateManager()
    original = load_observation(state)
    events = reference_events()
    chosen = (events.time > events.gti[0, 0] + 12) & (events.energy >= 0.5) & (events.energy < 80)
    t = events.time[chosen][0]
    tick = events.dt
    gtis = np.array([[t - 8 + tick, t - tick], [t, t + second_duration]])
    soft, hard, total = [0.5, 6], [6, 80], [0.5, 80]
    result = ColorService(state).color_evolution(
        "m82", soft, hard, total, segment_size=8, output_name="boundary",
        color2_soft=[4, 6], color2_hard=[6, 10],
        selection=NonSpectralEventSelection(gti=gtis.tolist()),
    )
    assert result["success"], result["message"]
    data = result["data"]
    expected = [248, 277] if second_duration == 8 else [248]
    np.testing.assert_array_equal(np.asarray(data["intensity"]) * 8, expected)
    assert data["n_segments"] == len(expected) and not data["n_skipped_segments"]
    for i, count in enumerate(expected):
        lo, hi = gtis[i]
        single = events.apply_mask((events.time >= lo) & (events.time < hi))
        single.gti = gtis[i:i+1]
        single.dt = 0
        assert np.count_nonzero((single.energy >= 0.5) & (single.energy < 80)) == count
        left, right, rate, err = single.get_intensity_evolution(total, 8)
        assert data["start"][i] == left[0] == lo
        assert data["stop"][i] == right[0] == lo + 8
        assert data["intensity"][i] == rate[0] == count / 8
        assert data["intensity_error"][i] == err[0] == np.sqrt(count) / 8
        for key, bands in (("color1", [soft, hard]), ("color2", [[4, 6], [6, 10]])):
            _, _, colour, error = single.get_color_evolution(bands, 8)
            assert data[key][i] == colour[0]
            assert data[key + "_error"][i] == error[0]
    assert data["exposure_used"] == 8 * len(expected) - 2 * tick
    assert any("separately" in w for w in data["warnings"])
    record = state.get_analysis_result("boundary")
    assert record["provenance"]["parameters"]["isolated_gti_boundaries"] == 1
    assert record["intensity"] == data["intensity"]
    np.testing.assert_array_equal(events.time, original.time)
    np.testing.assert_array_equal(events.gti, original.gti)


def test_colour_empty_tolerance_group_does_not_discard_later_measured_segments():
    state = StateManager()
    original = load_observation(state)
    events = reference_events()
    size = 1 / 16
    tick = events.dt
    following = events.time[1:]
    indices = np.flatnonzero(
        (np.diff(events.time) > size + 2 * tick)
        & (following > events.gti[0, 0] + size)
        & (following + 1 < events.gti[0, 1])
    )
    t = following[indices[0]]
    gtis = np.array([[t - size + tick, t - tick], [t, t + 1]])
    assert np.searchsorted(events.time, gtis[0, 0]) == np.searchsorted(
        events.time, gtis[0, 1]
    )
    result = ColorService(state).color_evolution(
        "m82",
        (0.5, 6),
        (6, 80),
        (0.5, 80),
        segment_size=size,
        selection=NonSpectralEventSelection(gti=gtis.tolist()),
        output_name="quiet",
    )
    assert result["success"], result["message"]
    data = result["data"]
    starts = t + np.arange(16) * size
    valid = [
        lo
        for lo in starts
        if np.count_nonzero((events.time >= lo) & (events.time < lo + size)) > 1
    ]
    assert len(valid) > 0
    np.testing.assert_array_equal(data["start"], valid)
    assert data["n_skipped_segments"] == 17 - len(valid)
    for i, lo in enumerate(valid):
        energy = events.energy[(events.time >= lo) & (events.time < lo + size)]
        count = np.count_nonzero((energy >= 0.5) & (energy < 80))
        assert data["intensity"][i] == count / size
        assert data["intensity_error"][i] == np.sqrt(count) / size
    np.testing.assert_array_equal(original.time, events.time)
    np.testing.assert_array_equal(original.gti, events.gti)


def test_colour_reports_no_photons_within_the_measured_gti():
    events = reference_events()
    good = (events.time >= events.gti[0, 0]) & (events.time < events.gti[0, 1])
    outside = events.apply_mask(~good)
    outside.gti = events.gti
    assert len(outside.time) == 103
    state = StateManager()
    state.add_event_data("outside", outside)
    result = ColorService(state).color_evolution(
        "outside", (0.5, 6), (6, 80), (0.5, 80), segment_size=8
    )
    assert not result["success"] and "no photons within its GTIs" in result["message"]


@pytest.mark.parametrize("column", ["energy", "pi"])
@pytest.mark.parametrize("invalid", ["masked", "nonfinite"])
def test_colour_uses_only_valid_photons_inside_gtis(column, invalid):
    raw = reference_events()
    state = StateManager()
    state.add_event_data("original", raw)
    outside = (raw.time < raw.gti[0, 0]) | (raw.time >= raw.gti[0, 1])
    assert outside.sum() == 103
    events = raw.apply_mask(slice(None), inplace=False)
    if invalid == "masked":
        setattr(events, column, np.ma.array(getattr(raw, column), mask=outside))
    else:
        values = np.asarray(getattr(raw, column), dtype=float).copy()
        values[outside] = np.inf
        setattr(events, column, values)
    state.add_event_data("masked_outside", events)
    args = (
        ((0, 64), (64, 256), (0, 256))
        if column == "pi"
        else ((0.5, 6), (6, 80), (0.5, 80))
    )
    service = ColorService(state)
    original = service.color_evolution(
        "original", *args, segment_size=8, use_pi=column == "pi"
    )
    result = service.color_evolution(
        "masked_outside", *args, segment_size=8, use_pi=column == "pi"
    )
    assert original["success"] and result["success"], result["message"]
    for field in (
        "start",
        "stop",
        "color1",
        "color1_error",
        "intensity",
        "intensity_error",
    ):
        np.testing.assert_array_equal(result["data"][field], original["data"][field])
    if invalid == "masked":
        np.testing.assert_array_equal(
            np.ma.getmaskarray(getattr(events, column)), outside
        )
    else:
        np.testing.assert_array_equal(~np.isfinite(getattr(events, column)), outside)


@pytest.mark.parametrize("column", ["energy", "pi"])
@pytest.mark.parametrize("invalid", ["masked", "nonfinite"])
def test_colour_refuses_unavailable_measured_channel_inside_gti(column, invalid):
    raw = reference_events()
    values = np.asarray(getattr(raw, column), dtype=float).copy()
    index = np.flatnonzero((raw.time >= raw.gti[0, 0]) & (raw.time < raw.gti[0, 1]))[5]
    if invalid == "masked":
        values = np.ma.array(values, mask=np.arange(len(values)) == index)
    else:
        values[index] = np.inf
    setattr(raw, column, values)
    state = StateManager()
    state.add_event_data("bad", raw)
    args = (
        ((0, 64), (64, 256), (0, 256))
        if column == "pi"
        else ((0.5, 6), (6, 80), (0.5, 80))
    )
    result = ColorService(state).color_evolution(
        "bad", *args, segment_size=8, use_pi=column == "pi", output_name="wrong"
    )
    assert not result["success"]
    assert ("non-finite" if invalid == "nonfinite" else "masked") in result["message"]
    assert state.get_analysis_result("wrong") is None
