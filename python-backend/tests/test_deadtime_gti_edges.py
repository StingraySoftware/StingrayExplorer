"""Exercise measured endpoint photons within Stingray's segment tolerance."""

import numpy as np
from stingray import AveragedPowerspectrum
from stingray.deadtime.fad import FAD

from services.deadtime_service import DeadtimeService
from services.state_manager import StateManager
from tests.mission_astrosat import detector_pair
from tests.mission_rxte import observed_window
from tests.test_deadtime_mission_clock import _independent_fractional_fad, _relative


def test_rxte_pds_excludes_a_photon_at_a_tolerance_rounded_gti_stop():
    original = observed_window(((0, 13),))
    stops = original.time[np.searchsorted(original.time, [4, 12])]
    intervals = np.column_stack((stops - 4 + original.dt, stops))
    selected = observed_window(intervals)
    original.gti = intervals.copy()
    state = StateManager()
    state.add_event_data("m82", original)
    result = DeadtimeService(state).calculate_pds_correction(
        "m82",
        dt=1 / 16,
        segment_size=4,
        dead_time=0.0001,
        limit_k=20,
    )
    assert result["success"], result["message"]
    data = result["data"]
    assert data["n_events"] == len(selected.time)
    assert data["selected_n_events"] == len(original.time)
    assert data["rate"] == len(selected.time) / 8
    direct = AveragedPowerspectrum.from_events(
        selected, dt=1 / 16, segment_size=4, norm="leahy"
    )
    np.testing.assert_array_equal(data["freq"], direct.freq)
    np.testing.assert_allclose(data["power_uncorrected"], direct.power, rtol=2e-13)
    counts = []
    for start, stop in intervals:
        times = original.time[(original.time >= start) & (original.time < stop)]
        counts.append(np.histogram(times - start, bins=64, range=(0, 4))[0])
    independent = (
        2
        * np.mean(abs(np.fft.rfft(counts)[:, 1:32]) ** 2, axis=0)
        / (len(selected.time) / 2)
    )
    np.testing.assert_allclose(data["power_uncorrected"], independent, rtol=2e-13)
    np.testing.assert_array_equal(original.gti, intervals)
    assert np.isin(stops, original.time).all()


def test_fad_excludes_a_photon_at_the_other_counter_stop():
    a, b = detector_pair()
    dt = float(20 * a.dt)
    segment = 24 * dt
    stop = b.time[np.searchsorted(b.time, b.gti[0, 0] + 20 * segment)]
    start = stop - 20 * segment + 0.5 * a.dt
    a.gti = np.array([[start, stop]], dtype=np.longdouble)
    original = b.gti.copy()
    state = StateManager()
    state.add_event_data("a", a)
    state.add_event_data("b", b)
    result = DeadtimeService(state).calculate_fad_correction(
        "a",
        "b",
        dt,
        segment,
        smoothing_length=3,
    )
    assert result["success"], result["message"]
    screened = []
    for ev in (a, b):
        kept = ev.apply_mask((ev.time >= start) & (ev.time < stop))
        kept.gti = a.gti.copy()
        screened.append(_relative(kept, start))
    assert stop in b.time
    direct = FAD(
        *screened, segment, dt=dt, norm="frac", smoothing_length=3, strict=False
    )
    data = result["data"]
    independent = _independent_fractional_fad(*screened, dt, 24, 3)
    assert data["n_segments"] == direct.meta["M"] == independent["n_segments"]
    for column in ("freq", "pds1", "pds2", "ptot", "cs", "cs_real"):
        expected = (
            direct[column]
            if column not in ("cs", "cs_real")
            else (np.abs(direct["cs"]) if column == "cs" else direct["cs"].real)
        )
        np.testing.assert_allclose(data[column], expected, rtol=2e-12, atol=2e-15)
        np.testing.assert_allclose(data[column], independent[column], rtol=2e-12, atol=2e-15)
    np.testing.assert_array_equal(b.gti, original)
    np.testing.assert_array_equal(a.gti, [[start, stop]])


def test_fad_requires_simultaneous_pairs_even_with_both_detectors_populated():
    state = StateManager()
    a, b = detector_pair()
    state.add_event_data("a", a)
    state.add_event_data("b", b)
    dt = float(a.dt)
    duration = 16 * dt
    start, stop = a.gti[0]
    edges = np.arange(int((stop - start) // duration) + 1) * duration
    usable = [np.diff(np.searchsorted(ev.time - start, edges)) >= 2 for ev in (a, b)]
    assert [mask.sum() for mask in usable] == [7, 80]
    assert not np.any(usable[0] & usable[1])
    service = DeadtimeService(state)
    result = service.calculate_fad_correction(
        "a", "b", dt, duration, smoothing_length=3, output_name="pair"
    )
    assert not result["success"]
    assert (
        "two photons" in result["message"] and "both detectors" in result["message"]
    ), result["message"]
    assert state.get_analysis_result("pair") is None
    retry = service.calculate_fad_correction(
        "a", "b", dt, 32 * dt, smoothing_length=3, output_name="pair"
    )
    assert retry["success"], retry["message"]
    assert retry["data"]["n_segments"] == 3
