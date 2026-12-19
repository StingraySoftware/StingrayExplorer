"""Segment streaming must reproduce the existing light-curve calculation."""

import numpy as np
import pytest
from stingray import EventList

from services.spectrum_service import SpectrumService
from tests.mission_rxte import OBSERVATION, load_observation, reference_events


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
    events = load_observation(state_manager, "events")
    events.gti = events.gti[0, 0] + np.array([[0, 1.35], [3, 10]])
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


def test_stream_preserves_clock_adjustment_and_warnings(state_manager):
    service = SpectrumService(state_manager)
    events = load_observation(state_manager, "ev1")
    options = dict(event_list_name="ev1", dt=1 / 256 - 0.49 * events.dt, segment_size=4)
    full = service.create_averaged_power_spectrum(**options)
    streamed = service.create_averaged_power_spectrum(**options, stream_segments=True)
    assert full["success"] and streamed["success"]
    assert full["warnings"] == streamed["warnings"]
    assert any("time resolution" in w for w in streamed["warnings"])
    assert full["data"]["dt"] == streamed["data"]["dt"] == 1 / 256
    assert full["data"]["power"] == streamed["data"]["power"]


def test_stream_choice_cannot_reinterpret_stored_curves(state_manager):
    service = SpectrumService(state_manager)
    state_manager.add_lightcurve_data("lc", reference_events().to_lc(dt=0.125))
    options = dict(lightcurve_name="lc", segment_size=4)
    assert service.create_averaged_power_spectrum(**options)["success"]
    result = service.create_averaged_power_spectrum(**options, stream_segments=True)
    assert not result["success"]
    assert "requires an event list" in result["message"]


@pytest.mark.parametrize("fraction", [0.98, 0.9995, 1.0])
def test_rxte_final_bin_at_segment_boundary(fraction):
    from stingray import AveragedPowerspectrum
    from services.streamed_spectrum import streamed_event_power

    events = reference_events()
    events.gti = [[events.gti[0, 0], events.gti[0, 0] + (767 + fraction) / 8]]
    if fraction == 0.9995:
        with pytest.raises(ValueError, match="99%"):
            streamed_event_power(events, 0.125, 8, "leahy")
        return
    reference = AveragedPowerspectrum.from_lightcurve(
        events.to_lc(0.125), segment_size=8, norm="leahy", silent=True
    )
    result = streamed_event_power(events, 0.125, 8, "leahy", chunk_size=113)
    assert result.m == reference.m == (12 if fraction == 1 else 11)
    for key in ("freq", "power", "power_err", "gti"):
        np.testing.assert_array_equal(getattr(result, key), getattr(reference, key))


def test_rxte_native_gti_stream_matches_in_memory_and_fits(state_manager):
    from stingray import AveragedPowerspectrum
    from services.data_service import (
        _fits_event_gtis,
        _fits_time_chunks,
        _partial_event_source,
        _partial_fits_reader,
    )
    from services.streamed_spectrum import segment_counts
    from services.utility_helpers import GrantedReadFile

    events = load_observation(state_manager)
    raw = reference_events()
    dt, length = 0.125, 8
    reference = AveragedPowerspectrum.from_lightcurve(
        raw.to_lc(dt), segment_size=length, norm="leahy", silent=True
    )
    # Use the real granted descriptor and the private, bounded decoded snapshot.
    with OBSERVATION.open("rb") as stream:
        file = GrantedReadFile(OBSERVATION, stream, OBSERVATION.stat().st_size)
        with _partial_event_source(file, "ogip", None) as snapshot:
            with _partial_fits_reader(snapshot, data_kind="times") as reader:
                gti = _fits_event_gtis(reader)
                np.testing.assert_array_equal(gti, raw.gti)
                chunks = _fits_time_chunks(
                    reader, len(raw.time), None, chunk_size=71, window_bytes=4096
                )
                np.testing.assert_array_equal(np.concatenate(list(chunks)), raw.time)
                chunks = _fits_time_chunks(
                    reader, len(raw.time), None, chunk_size=71, window_bytes=4096
                )
                rows = np.stack(list(segment_counts(chunks, gti, dt, length)))
    edges = raw.gti[0, 0] + np.arange(769) * dt
    counts = np.diff(np.searchsorted(raw.time, edges)).reshape(12, 64)
    assert counts.sum() == 3311
    np.testing.assert_array_equal(rows, counts)
    independent = (
        2 * np.sum(abs(np.fft.rfft(counts)[:, 1:-1]) ** 2, axis=0) / counts.sum()
    )
    service = SpectrumService(state_manager)
    for name in ("full", "streamed"):
        result = service.create_averaged_power_spectrum(
            "m82",
            dt,
            length,
            "leahy",
            output_name=name,
            expected_dataset_id=state_manager.get_event_identity("m82"),
            stream_segments=name == "streamed",
        )
        assert result["success"], result["message"]
        saved = state_manager.get_spectrum_data(name)
        for key in (
            "freq",
            "power",
            "power_err",
            "unnorm_power",
            "unnorm_power_err",
            "m",
            "df",
            "nphots",
            "gti",
        ):
            np.testing.assert_array_equal(getattr(saved, key), getattr(reference, key))
        np.testing.assert_allclose(saved.power, independent, rtol=1e-13, atol=1e-13)
        np.testing.assert_allclose(
            saved.power_err, independent / np.sqrt(12), rtol=1e-13, atol=1e-13
        )
    np.testing.assert_array_equal(events.gti, raw.gti)
