"""Segment streaming must reproduce the existing light-curve calculation."""

import warnings

import numpy as np
import pytest
from stingray import Lightcurve

from services.spectrum_service import SpectrumService
from tests.mission_rxte import OBSERVATION, load_observation, reference_events


def assert_stream_warnings(full, streamed, events, dt):
    # A measured Stingray light curve can emit its Windows integer-to-float
    # conversion advisory. Streamed segments are already floating arrays.
    conversion_advisory = (
        "On Windows, the size of an integer is 32 bits. "
        "To avoid integer overflow, I'm converting the input array to float"
    )
    with warnings.catch_warnings(record=True) as captured:
        warnings.simplefilter("always")
        events.to_lc(dt)
    upstream = [str(item.message) for item in captured]
    assert full.count(conversion_advisory) == int(conversion_advisory in upstream)
    assert conversion_advisory not in streamed
    assert streamed == [message for message in full if message != conversion_advisory]


@pytest.mark.parametrize("norm", ["leahy", "frac", "abs", "none"])
def test_stream_matches_stored_spectrum_across_gaps_and_empty_segments(
    state_manager, norm
):
    events = load_observation(state_manager, "events")
    # Start on a measured photon. The two selected intervals have populated
    # tails and are separated by a gap containing unselected photons.
    origin = events.time[150]
    dt = 1 / 64
    events.gti = origin + np.array([[0, 10], [16, 34]]) * dt
    counts = np.diff(np.searchsorted(events.time, origin + np.arange(35) * dt))
    assert counts[8:10].sum() and counts[10:16].sum() and counts[32:].sum()
    windows = np.r_[counts[:8], counts[16:32]].reshape(6, 4)
    np.testing.assert_array_equal(windows.sum(axis=1), [6, 5, 1, 6, 3, 0])
    service = SpectrumService(state_manager)
    settings = dict(event_list_name="events", dt=dt, segment_size=4 * dt, norm=norm)
    expected = service.create_averaged_power_spectrum(**settings, output_name="full")
    assert expected["success"], expected["message"]
    actual = service.create_averaged_power_spectrum(
        **settings, output_name="streamed", stream_segments=True
    )
    assert actual["success"], actual["message"]
    for field in (
        "inputs",
        "freq",
        "power",
        "norm",
        "dt",
        "n_segments",
        "segment_size",
    ):
        assert expected["data"][field] == actual["data"][field], field
    assert_stream_warnings(
        expected["data"]["warnings"], actual["data"]["warnings"], events, dt
    )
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

    events = reference_events()
    origin = events.time[1600]
    # The public event path rounds 0.1 s to the instrument clock. Exercise
    # the specified non-binary grid independently below as well.
    dt = round(dt / events.dt) * events.dt
    intervals = np.array([[0, 115], [141, 147], [151, 221]]) * dt + origin
    events.gti = intervals
    times = events.time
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


@pytest.mark.parametrize("dt", [0.125, 0.1])
def test_measured_photon_at_every_nominal_bin_boundary(dt):
    from services.streamed_spectrum import segment_counts

    events = reference_events()
    # Slide the analysis window, never the measured photons. Check every
    # nominal boundary even on the decimal grid before clock adjustment.
    times = events.time
    anchor = times[1600]
    for boundary in range(223):
        origin = anchor - boundary * dt
        gti = np.array([[origin, origin + 224 * dt]])
        assert events.gti[0, 0] <= origin and gti[0, 1] <= events.gti[0, 1]
        curve = Lightcurve.make_lightcurve(times, dt, gti=gti, mjdref=events.mjdref)
        rows = list(segment_counts((times[:1600], times[1600:]), gti, dt, 16 * dt))
        np.testing.assert_array_equal(np.concatenate(rows), curve.counts)


def test_overlapping_rxte_reads_count_both_copies_at_chunk_boundary():
    from services.streamed_spectrum import segment_counts

    events = reference_events()
    start = events.time[150]
    gti = np.array([[start, start + 1]])
    # Deliberately overlap two actual row selections by one row. The
    # accumulator must keep every input row, including coincident times.
    times = events.time
    rows = (times[100:151], times[150:])
    counts = next(segment_counts(rows, gti, 0.125, 1))
    edges = start + np.arange(9) / 8
    expected = sum(np.diff(np.searchsorted(part, edges)) for part in rows)
    np.testing.assert_array_equal(counts, expected)
    assert counts.sum() == np.count_nonzero((times >= start) & (times < start + 1)) + 1


@pytest.mark.parametrize(
    "case,segment,reason",
    [
        ("reversed", 1, "ascending"),
        ("overlap", 1, "non-overlapping"),
        ("fractional", 1.04, "integer"),
        ("too_many", 2**20, "integer"),
        ("too_short", 2, "No complete"),
        ("outside", 1, "No complete"),
        ("missing", 1, "explicit"),
    ],
)
def test_invalid_stream_fails_clearly(case, segment, reason):
    from services.streamed_spectrum import segment_counts

    events = reference_events()
    start = events.gti[0, 0]
    gtis = start + np.array([[0, 1]])
    chunks = [events.time]
    if case == "reversed":
        chunks = [events.time[1:], events.time[:1]]
    elif case == "overlap":
        gtis = start + np.array([[0, 1], [0.5, 2]])
    elif case == "outside":
        chunks = [events.time[:0], events.time[events.time >= start + 1]]
    elif case == "missing":
        gtis = None
    with pytest.raises(ValueError, match=reason):
        list(segment_counts(chunks, gtis, 0.125, segment))


@pytest.mark.parametrize("representation", ["pandas", "masked"])
def test_nonfinite_stream_fails_clearly(representation):
    import pandas as pd
    from services.streamed_spectrum import segment_counts

    events = reference_events()
    # A PI selection that retains the original row index leaves missing
    # timestamps in rejected rows. Neither representation may silently
    # contribute the excluded high-channel photons to the periodogram.
    accepted = events.pi < 64
    assert 0 < accepted.sum() < len(events.time)
    if representation == "pandas":
        times = pd.Series(events.time).where(accepted).to_numpy()
        assert np.isnan(times).any()
    else:
        times = np.ma.masked_where(~accepted, events.time)
    with pytest.raises(ValueError, match="finite|masked"):
        list(segment_counts([times], events.gti, 0.125, 1))


def test_iterator_yields_before_reading_the_rest_of_a_long_observation():
    from services.streamed_spectrum import segment_counts

    events = reference_events()
    times = events.time
    step = 1 / 1024
    first = events.time[150]
    stop = np.searchsorted(times, first + 1)
    chunks = iter((times[:stop], times[stop : stop + 1], times[stop + 1 :]))
    stream = segment_counts(chunks, [[first, events.gti[0, 1]]], step, 1)
    expected = np.diff(np.searchsorted(times, first + np.arange(1025) * step))
    np.testing.assert_array_equal(next(stream), expected)
    np.testing.assert_array_equal(next(chunks), times[stop + 1 :])


def test_stream_preserves_clock_adjustment_and_warnings(state_manager):
    service = SpectrumService(state_manager)
    events = load_observation(state_manager, "ev1")
    options = dict(event_list_name="ev1", dt=1 / 256 - 0.49 * events.dt, segment_size=4)
    full = service.create_averaged_power_spectrum(**options)
    streamed = service.create_averaged_power_spectrum(**options, stream_segments=True)
    assert full["success"] and streamed["success"]
    assert_stream_warnings(full["warnings"], streamed["warnings"], events, options["dt"])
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


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("mask_type", ["numpy", "astropy"])
def test_masked_mission_times_cannot_publish_an_unfiltered_spectrum(
    state_manager, stream, mask_type
):
    from astropy.utils.masked import Masked

    raw = reference_events()
    rejected = raw.pi >= 64
    raw.time = (
        np.ma.masked_where(rejected, raw.time)
        if mask_type == "numpy"
        else Masked(raw.time, mask=rejected)
    )
    assert np.ma.is_masked(raw.time)
    state_manager.add_event_data("m82", raw)
    result = SpectrumService(state_manager).create_averaged_power_spectrum(
        "m82", 0.125, 8, "leahy", output_name="masked", stream_segments=stream
    )
    assert not result["success"] and "masked" in result["message"], result["message"]
    assert state_manager.get_spectrum_data("masked") is None
    np.testing.assert_array_equal(raw.time.mask, rejected)


def test_rxte_explicit_channel_selection_remains_available(state_manager):
    from models.event_selection import EventSelection
    from stingray import AveragedPowerspectrum

    events = load_observation(state_manager)
    selected = reference_events().filter_energy_range([0, 64], use_pi=True)
    reference = AveragedPowerspectrum.from_lightcurve(
        selected.to_lc(0.125), segment_size=8, norm="leahy", silent=True
    )
    for stream in (False, True):
        result = SpectrumService(state_manager).create_averaged_power_spectrum(
            "m82",
            0.125,
            8,
            "leahy",
            selection=EventSelection(pi_range=(0, 64)),
            stream_segments=stream,
        )
        assert result["success"], result["message"]
        np.testing.assert_array_equal(result["data"]["power"], reference.power)
        np.testing.assert_array_equal(result["data"]["freq"], reference.freq)
    assert len(events.time) == 3518


def test_stream_rejects_masked_exposure_edges():
    from services.streamed_spectrum import segment_counts

    events = reference_events()
    # Restrict the analysis to the first 96 seconds. Masking the GTI stop
    # instead of clipping the interval must not restore the excluded tail.
    gtis = np.ma.masked_greater(events.gti, events.gti[0, 0] + 96)
    assert np.ma.is_masked(gtis)
    with pytest.raises(ValueError, match="masked"):
        list(segment_counts([events.time], gtis, 0.125, 8))


@pytest.mark.parametrize("column", ["pi", "energy", "detector_id"])
def test_masked_selection_cannot_restore_excluded_channels(state_manager, column):
    from models.event_selection import EventSelection
    from services.event_selection import EventSelectionError

    events = reference_events()
    values = getattr(events, column)
    setattr(events, column, np.ma.masked_where(events.pi >= 64, values))
    assert np.ma.is_masked(getattr(events, column))
    state_manager.add_event_data("m82", events)
    selection = {
        "pi": EventSelection(pi_range=(0, 256)),
        "energy": EventSelection(energy_range=(0, float(max(events.energy)) + 1)),
        "detector_id": EventSelection(detector_ids=[2]),
    }[column]
    with pytest.raises(EventSelectionError, match=f"{column} column contains masked"):
        SpectrumService(state_manager).create_averaged_power_spectrum(
            "m82",
            0.125,
            8,
            "leahy",
            output_name="masked",
            selection=selection,
            stream_segments=True,
        )
    assert state_manager.get_spectrum_data("masked") is None


@pytest.mark.parametrize("column", ["pi", "energy"])
def test_unselected_band_metadata_respects_valid_measurements(state_manager, column):
    events = reference_events()
    values = getattr(events, column)
    rejected = events.pi >= 64
    setattr(events, column, np.ma.masked_where(rejected, values))
    state_manager.add_event_data("m82", events)
    result = SpectrumService(state_manager).create_averaged_power_spectrum(
        "m82", 0.125, 8, "leahy", output_name="full", stream_segments=True
    )
    assert result["success"], result["message"]
    spectrum = state_manager.get_spectrum_data("full")
    assert spectrum.nphots * spectrum.m == pytest.approx(3311)
    source = spectrum.result_identity["inputs"][0]
    assert source[column + "_range"] == [min(values[~rejected]), max(values[~rejected])]
    assert source[column + "_masked_rows"] == int(rejected.sum())
