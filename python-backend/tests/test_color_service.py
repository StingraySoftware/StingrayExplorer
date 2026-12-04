"""Colour-colour and hardness-intensity diagrams (ColorService).

Expected values are counted directly from the synthetic photons with numpy
(half-open bands, segments of exactly ``segment_size`` inside each GTI), not
taken from another call to Stingray. The colour uncertainty is Stingray's
documented definition, recomputed from those counts.
"""

import inspect

import httpx
import numpy as np
import pytest
from stingray import EventList

from main import create_app
from models.event_selection import NonSpectralEventSelection
from services.color_service import ColorService
from services.scientific_compatibility import time_segmented_events
from services.state_manager import StateManager
from tests.backend_auth import TEST_BACKEND_AUTH_HEADERS, TEST_BACKEND_SESSION_SECRET

SOFT, HARD = (0.5, 2.0), (2.0, 4.0)
SOFT2, HARD2 = (4.0, 6.0), (6.0, 10.0)
TOTAL = (0.5, 10.0)


def _events(seed=5, n=6000, length=64.0, dt=None, gti=None):
    rng = np.random.default_rng(seed)
    times = np.sort(rng.uniform(0.0, length, n))
    energy = rng.uniform(0.5, 10.0, n)
    kwargs = {} if dt is None else {"dt": dt}
    return EventList(
        time=times,
        energy=energy,
        gti=gti if gti is not None else [[0.0, length]],
        **kwargs,
    )


def _counts(events, start, stop, band, column="energy"):
    times = np.asarray(events.time)
    values = np.asarray(getattr(events, column))
    inside = (times >= start) & (times < stop)
    return int(np.count_nonzero(inside & (values >= band[0]) & (values < band[1])))


def _expected_color(events, start, stop, soft, hard, column="energy"):
    n_soft = _counts(events, start, stop, soft, column)
    n_hard = _counts(events, start, stop, hard, column)
    color = n_hard / n_soft
    error = color * (np.sqrt(n_soft) / n_soft + np.sqrt(n_hard) / n_hard)
    return color, error


def _run(state, name="obs", **options):
    params = dict(
        color1_soft=SOFT,
        color1_hard=HARD,
        intensity_band=TOTAL,
        segment_size=8.0,
    )
    params.update(options)
    return ColorService(state).color_evolution(name, **params)


@pytest.fixture
def state():
    manager = StateManager()
    manager.add_event_data("obs", _events())
    return manager


def test_stingray_offers_the_colour_and_intensity_estimators():
    """Capability probe: the interface this service calls."""
    color = inspect.signature(EventList.get_color_evolution).parameters
    intensity = inspect.signature(EventList.get_intensity_evolution).parameters
    assert list(color) == ["self", "energy_ranges", "segment_size", "use_pi"]
    assert list(intensity) == ["self", "energy_range", "segment_size", "use_pi"]


def test_colours_and_intensity_match_direct_photon_counts(state):
    result = _run(state, color2_soft=SOFT2, color2_hard=HARD2, hid_color="color2")
    assert result["success"], result
    data = result["data"]
    events = state.get_event_data("obs")
    assert data["start"] == [8.0 * k for k in range(8)]
    assert data["stop"] == [8.0 * (k + 1) for k in range(8)]
    assert data["time"] == [8.0 * k + 4.0 for k in range(8)]
    for index, (start, stop) in enumerate(zip(data["start"], data["stop"])):
        for key, soft, hard in (("color1", SOFT, HARD), ("color2", SOFT2, HARD2)):
            color, error = _expected_color(events, start, stop, soft, hard)
            assert data[key][index] == pytest.approx(color, rel=1e-12)
            assert data[f"{key}_error"][index] == pytest.approx(error, rel=1e-12)
        n_total = _counts(events, start, stop, TOTAL)
        assert data["intensity"][index] == pytest.approx(n_total / 8.0, rel=1e-12)
        assert data["intensity_error"][index] == pytest.approx(
            np.sqrt(n_total) / 8.0, rel=1e-12
        )
    assert data["hid_color"] == "color2"
    assert data["band_unit"] == "keV"
    assert data["n_segments"] == 8 and data["n_skipped_segments"] == 0
    assert data["warnings"] == []
    assert data["selection"] is None


def test_event_lists_with_a_clock_resolution_are_cut_by_time():
    """Without the adapter Stingray cuts photons as if they were light-curve
    bins when dt is set (every 2.2 release) or close to the median photon
    separation (2.3 and later), giving segments that are not 8 s long."""
    plain = _events(n=20000)
    resolution = float(np.median(np.diff(plain.time)))
    events = _events(n=20000, dt=resolution)
    state = StateManager()
    state.add_event_data("obs", events)
    data = _run(state)["data"]
    assert data["start"] == [8.0 * k for k in range(8)]
    for index, start in enumerate(data["start"]):
        n_total = _counts(events, start, start + 8.0, TOTAL)
        assert data["intensity"][index] == pytest.approx(n_total / 8.0, rel=1e-12)
    # The stored EventList keeps its own resolution.
    assert state.get_event_data("obs").dt == resolution
    copy = time_segmented_events(events)
    assert copy.dt == 0 and events.dt == resolution
    assert copy.time is events.time


def test_whole_gtis_are_segments_without_a_segment_size():
    gti = [[0.0, 20.0], [30.0, 64.0]]
    events = _events(gti=gti)
    state = StateManager()
    state.add_event_data("obs", events)
    data = _run(state, segment_size=None)["data"]
    assert data["start"] == [0.0, 30.0]
    assert data["stop"] == [20.0, 64.0]
    assert data["segment_size"] is None
    kept = (events.time < 20.0) | (events.time >= 30.0)
    for index, (start, stop) in enumerate(gti):
        n_total = _counts(events, start, stop, TOTAL)
        assert data["intensity"][index] == pytest.approx(n_total / (stop - start))
    assert data["exposure_used"] == data["exposure_total"] == 54.0
    assert kept.any()


def test_segments_without_photons_keep_every_value_at_its_own_time():
    """Stingray drops a segment with at most one photon from the values but not
    from the returned edges; the service must not shift later values."""
    rng = np.random.default_rng(3)
    times = np.sort(
        np.concatenate([rng.uniform(0.0, 8.0, 500), rng.uniform(16.0, 32.0, 900)])
    )
    events = EventList(
        time=np.concatenate([times[times < 8.0], [10.0], times[times >= 16.0]]),
        energy=rng.uniform(0.5, 10.0, times.size + 1),
        gti=[[0.0, 32.0]],
    )
    state = StateManager()
    state.add_event_data("obs", events)
    data = _run(state)["data"]
    assert data["start"] == [0.0, 16.0, 24.0]
    assert data["n_skipped_segments"] == 1
    for index, start in enumerate(data["start"]):
        color, _ = _expected_color(events, start, start + 8.0, SOFT, HARD)
        assert data["color1"][index] == pytest.approx(color, rel=1e-12)
    assert any("at most one photon" in text for text in data["warnings"])
    assert not any("one data point or less" in text for text in data["warnings"])


@pytest.mark.parametrize(
    ("gti", "segment_size"),
    [([[0.0, 64.0]], 8.0), ([[0.0, 16.0], [18.0, 30.0], [32.0, 64.0]], None)],
    ids=["segments", "whole-gtis"],
)
def test_no_segment_with_more_than_one_photon_explains_why(gti, segment_size):
    """Stingray's analyze_segments returns no results at all when every
    segment holds at most one photon; the service must say so instead of
    surfacing the failed unpacking inside get_color_evolution."""
    events = EventList(time=[1.0, 20.0, 40.0], energy=[1.0, 3.0, 5.0], gti=gti)
    state = StateManager()
    state.add_event_data("obs", events)
    result = _run(state, segment_size=segment_size, output_name="sparse")
    assert not result["success"]
    assert "No segment holds more than one photon" in result["message"]
    assert "unpack" not in result["message"]
    assert state.get_analysis_result() == []


def test_an_empty_band_gives_gaps_and_says_why(state):
    data = _run(state, color1_hard=(20.0, 30.0))["data"]
    assert data["color1"] == [None] * 8
    assert data["color1_error"] == [None] * 8
    assert any("undefined in every segment" in text for text in data["warnings"])
    assert all(value is not None for value in data["intensity"])


def test_pi_channels_select_photons_by_channel():
    rng = np.random.default_rng(9)
    times = np.sort(rng.uniform(0.0, 32.0, 4000))
    events = EventList(
        time=times, pi=rng.integers(0, 1000, times.size), gti=[[0.0, 32.0]]
    )
    state = StateManager()
    state.add_event_data("obs", events)
    data = _run(
        state,
        color1_soft=(30, 200),
        color1_hard=(200, 500),
        intensity_band=(30, 1000),
        use_pi=True,
    )["data"]
    assert data["band_unit"] == "PI"
    for index, start in enumerate(data["start"]):
        color, _ = _expected_color(
            events, start, start + 8.0, (30, 200), (200, 500), column="pi"
        )
        assert data["color1"][index] == pytest.approx(color, rel=1e-12)
    no_energy = _run(state)
    assert not no_energy["success"]
    assert "no energy column" in no_energy["message"]


def test_the_time_selection_is_applied_and_recorded(state):
    selection = NonSpectralEventSelection(time_intervals=[(0.0, 32.0)])
    data = _run(state, selection=selection)["data"]
    assert data["start"] == [0.0, 8.0, 16.0, 24.0]
    assert data["selection"]["time_intervals"] == [[0.0, 32.0]]


@pytest.mark.parametrize("transformation", ["permutation", "outside_gtis"])
def test_values_depend_only_on_observed_photons(state, transformation):
    events = state.get_event_data("obs")
    times, energy = events.time.copy(), events.energy.copy()
    if transformation == "permutation":
        order = np.random.default_rng(1).permutation(times.size)
        times, energy = times[order], energy[order]
    else:
        times = np.concatenate(([-2.0], times, [64.0, 70.0]))
        energy = np.concatenate(([1.0], energy, [1.0, 3.0]))
    state.add_event_data(
        "changed",
        EventList(time=times, energy=energy, gti=[[0.0, 64.0]], skip_checks=True),
    )
    original = _run(state)["data"]
    changed = _run(state, name="changed")["data"]
    for key in ("start", "color1", "color1_error", "intensity"):
        assert changed[key] == original[key], key


def test_invalid_requests_fail_before_any_calculation(state):
    checks = {
        "no colour 2": dict(hid_color="color2"),
        "both a soft and a hard": dict(color2_soft=SOFT2),
        "lower edge": dict(color1_soft=(2.0, 1.0)),
        "longer than every": dict(segment_size=100.0),
        "must be a positive": dict(segment_size=-1.0),
        "not supported": dict(hid_color="color3"),
    }
    for expected, options in checks.items():
        result = _run(state, **options)
        assert not result["success"], options
        assert expected in result["message"], (expected, result["message"])
    missing = ColorService(state).color_evolution(
        "missing", SOFT, HARD, TOTAL, segment_size=8.0
    )
    assert "not found" in missing["message"]
    assert state.get_analysis_result() == []


def test_overlapping_bands_and_dropped_gtis_are_reported():
    state = StateManager()
    state.add_event_data("obs", _events(gti=[[0.0, 5.0], [10.0, 64.0]]))
    data = _run(state, color1_hard=(1.5, 4.0))["data"]
    assert data["exposure_total"] == 59.0
    assert data["exposure_used"] == 48.0
    assert any("overlap" in text for text in data["warnings"])
    assert any("1 good-time interval is shorter" in text for text in data["warnings"])


@pytest.mark.asyncio
async def test_route_validates_bands_and_returns_the_diagram():
    app = create_app(session_secret=TEST_BACKEND_SESSION_SECRET)
    app.state.state_manager = StateManager()
    app.state.performance_monitor = None
    app.state.state_manager.add_event_data("obs", _events())
    body = {
        "event_list_name": "obs",
        "color1_soft": [0.5, 2.0],
        "color1_hard": [2.0, 4.0],
        "intensity_band": [0.5, 10.0],
        "segment_size": 8.0,
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers=TEST_BACKEND_AUTH_HEADERS,
    ) as client:
        ok = (await client.post("/api/varenergy/color-evolution", json=body)).json()
        reversed_band = await client.post(
            "/api/varenergy/color-evolution",
            json={**body, "color1_soft": [2.0, 0.5]},
        )
        hid_without_color2 = await client.post(
            "/api/varenergy/color-evolution", json={**body, "hid_color": "color2"}
        )
        spectral_selection = await client.post(
            "/api/varenergy/color-evolution",
            json={**body, "selection": {"energy_range": [1.0, 2.0]}},
        )
    assert ok["success"] and ok["data"]["n_segments"] == 8
    assert ok["data"]["color2"] is None
    for response in (reversed_band, hid_without_color2, spectral_selection):
        assert response.status_code == 422
