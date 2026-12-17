"""Segment streaming must reproduce the existing light-curve calculation."""

import numpy as np
import pytest
from stingray import EventList

from services.spectrum_service import SpectrumService


@pytest.mark.parametrize("norm", ["leahy", "frac", "abs", "none"])
def test_stream_matches_stored_spectrum_across_gaps_and_empty_segments(
    state_manager, norm
):
    # The first and last GTIs have tails. Include duplicate photons, photons
    # at boundaries, an empty complete segment and events outside good time.
    times = np.array(
        [
            -1,
            0,
            0,
            0.125,
            0.375,
            0.5,
            0.75,
            0.99,
            1,
            1.25,
            1.5,
            2,
            2.25,
            2.5,
            2.5,
            2.75,
            3.5,
            3.875,
            3.99,
            4,
            4.125,
            4.25,
        ]
    )
    offset = 12345678.0
    gtis = np.array([[0, 1.25], [2, 4.25]]) + offset
    events = EventList(time=times + offset, gti=gtis)
    state_manager.add_event_data("events", events)
    service = SpectrumService(state_manager)
    settings = dict(event_list_name="events", dt=0.125, segment_size=0.5, norm=norm)
    expected = service.create_averaged_power_spectrum(**settings, output_name="full")
    assert expected["success"], expected["message"]
    actual = service.create_averaged_power_spectrum(
        **settings, output_name="streamed", stream_segments=True
    )
    assert actual["success"], actual["message"]
    for field in (
        "inputs",
        "warnings",
        "freq",
        "power",
        "norm",
        "dt",
        "n_segments",
        "segment_size",
    ):
        assert expected["data"][field] == actual["data"][field], field
    assert actual["data"]["parameters"]["stream_segments"] is True
    assert "stream_segments" not in expected["data"]["parameters"]
    full = state_manager.get_spectrum_data("full")
    streamed = state_manager.get_spectrum_data("streamed")
    for field in (
        "gti",
        "power_err",
        "unnorm_power",
        "unnorm_power_err",
        "m",
        "nphots",
        "df",
    ):
        np.testing.assert_array_equal(getattr(streamed, field), getattr(full, field))
    assert streamed.m == 5


def test_stream_refuses_off_grid_intervals_without_changing_normal_path(state_manager):
    events = EventList(time=np.arange(0.0, 10.0, 0.125), gti=[[0, 1.35], [3, 10]])
    state_manager.add_event_data("events", events)
    service = SpectrumService(state_manager)
    options = dict(event_list_name="events", dt=0.125, segment_size=1)
    assert service.create_averaged_power_spectrum(**options)["success"]
    result = service.create_averaged_power_spectrum(
        **options, output_name="invalid", stream_segments=True
    )
    assert not result["success"]
    assert "aligned" in result["message"]
    assert state_manager.get_spectrum_data("invalid") is None


@pytest.mark.parametrize("chunk_size", [1, 2, 7, 65, 257, 65536])
@pytest.mark.parametrize("dt", [0.125, 0.1])
def test_segment_counts_match_independent_fft_and_stingray(chunk_size, dt):
    from stingray import AveragedPowerspectrum
    from services.streamed_spectrum import segment_counts, streamed_event_power

    rng = np.random.default_rng(108)
    origin = 2048.0
    intervals = np.array([[0, 115], [141, 147], [151, 221]]) * dt + origin
    # Include every exact nominal boundary and more than one photon per bin.
    times = np.sort(np.r_[rng.uniform(-1, 222, 302), np.arange(223)] * dt + origin)
    events = EventList(time=times, gti=intervals)
    chunks = (times[i : i + chunk_size] for i in range(0, len(times), chunk_size))
    actual = np.asarray(list(segment_counts(chunks, intervals, dt, dt * 16)))
    # Directly slice the full reference light curve. GTI 2 is too short.
    lc = events.to_lc(dt)
    expected = np.stack(
        [lc.counts[i : i + 16] for i in [*range(0, 112, 16), *range(151, 215, 16)]]
    )
    np.testing.assert_array_equal(actual, expected)
    reference = AveragedPowerspectrum.from_lightcurve(lc, dt * 16, norm="leahy")
    streamed = streamed_event_power(events, dt, dt * 16, "leahy", chunk_size=chunk_size)
    assert streamed.m == reference.m == 11
    np.testing.assert_array_equal(streamed.freq, reference.freq)
    np.testing.assert_array_equal(streamed.power, reference.power)
    unnormalized = np.abs(np.fft.rfft(expected, axis=1)[:, 1:-1]) ** 2
    independent = 2 * unnormalized.mean(axis=0) / expected.sum(axis=1).mean()
    np.testing.assert_allclose(streamed.power, independent, rtol=1e-13, atol=1e-13)


@pytest.mark.parametrize(
    "chunks,gtis,segment,reason",
    [
        ([[0, 0.75], [0.5]], [[0, 1]], 1, "ascending"),
        ([[0.25, np.nan]], [[0, 1]], 1, "finite"),
        ([[0.25]], [[0, 1], [0.5, 2]], 1, "non-overlapping"),
        ([[0.25]], [[0, 1]], 1.04, "integer"),
        ([[0.25]], [[0, 1]], 2**20, "integer"),
        ([[0.25]], [[0, 1]], 2, "No complete"),
        ([[], [1.1]], [[0, 1]], 1, "No complete"),
        ([[0.25]], None, 1, "explicit"),
    ],
)
def test_invalid_stream_fails_clearly(chunks, gtis, segment, reason):
    from services.streamed_spectrum import segment_counts

    with pytest.raises(ValueError, match=reason):
        list(segment_counts(chunks, gtis, 0.125, segment))


def test_iterator_yields_before_reading_the_rest_of_a_long_observation():
    from services.streamed_spectrum import segment_counts

    def chunks():
        yield np.array([0, 0.125, 0.5])
        yield np.array([1.25])
        raise AssertionError("Read past the first completed segment")

    stream = segment_counts(chunks(), [[0, 1e9]], 0.125, 1)
    np.testing.assert_array_equal(next(stream), [1, 1, 0, 0, 1, 0, 0, 0])


def test_stream_preserves_clock_adjustment_and_warnings(loaded_state):
    service = SpectrumService(loaded_state)
    loaded_state.get_event_data("ev1").dt = 1 / 64
    options = dict(event_list_name="ev1", dt=0.061, segment_size=4)
    full = service.create_averaged_power_spectrum(**options)
    streamed = service.create_averaged_power_spectrum(**options, stream_segments=True)
    assert full["success"] and streamed["success"]
    assert full["warnings"] == streamed["warnings"]
    assert any("time resolution" in w for w in streamed["warnings"])
    assert full["data"]["dt"] == streamed["data"]["dt"] == 0.0625
    assert full["data"]["power"] == streamed["data"]["power"]


def test_stream_choice_cannot_reinterpret_stored_curves(loaded_state):
    service = SpectrumService(loaded_state)
    loaded_state.add_lightcurve_data(
        "lc", loaded_state.get_event_data("ev1").to_lc(dt=0.125)
    )
    options = dict(lightcurve_name="lc", segment_size=4)
    assert service.create_averaged_power_spectrum(**options)["success"]
    result = service.create_averaged_power_spectrum(**options, stream_segments=True)
    assert not result["success"]
    assert "requires an event list" in result["message"]
