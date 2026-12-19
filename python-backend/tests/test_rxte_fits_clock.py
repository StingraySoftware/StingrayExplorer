"""Exercise FITS clocks on measured RXTE PCA photons and selected GTIs."""

from pathlib import Path

from astropy.io import fits
import numpy as np
import pytest
from stingray import AveragedPowerspectrum

from services import data_service as data
from services.data_service import DataService
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from services.streamed_spectrum import segment_counts
from tests.mission_rxte import OBSERVATION, reference_events
from tests.mission_session import grant, grant_session as grant_session


def _selected_clock(path, offset, gti_offset, unit="s", *, split=False, mixed=False):
    """Re-encode the same centered arrivals. Exclude one of 16 six-second spans."""
    raw = reference_events()
    origin = raw.gti[0, 0]
    intervals = origin + np.array([[0, 36], [42, 96]])
    assert intervals[-1, 1] < raw.gti[0, 1]
    raw.gti = intervals
    with fits.open(OBSERVATION) as hdus:
        table = hdus[1]
        # Centering was already applied by the original OGIP read.
        table.header.update(TIMEZERO=offset, TIMEPIXR=0.5)
        table.columns["TIME"].unit = unit
        table.data["TIME"] = (raw.time - offset) * (1_000_000 if unit == "us" else 1)
        # One table records the selection inside the original common GTI.
        selection = fits.BinTableHDU.from_columns(
            hdus[2].columns, header=hdus[2].header, nrows=len(intervals)
        )
        header = selection.header
        if gti_offset is None:
            del header["TIMEZERO"]
            gti_offset = offset
        elif split:
            del header["TIMEZERO"]
            header.update(TIMEZERI=int(gti_offset), TIMEZERF=gti_offset - int(gti_offset))
        elif mixed:
            header.update(TIMEUNIT="ms", TIMEZERO=gti_offset * 1000)
            selection.columns["START"].unit = "ms"
        else:
            header["TIMEZERO"] = gti_offset
        selection.data["START"] = (intervals[:, 0] - gti_offset) * (1000 if mixed else 1)
        selection.data["STOP"] = intervals[:, 1] - gti_offset
        fits.HDUList([hdus[0], table, selection]).writeto(path, checksum=True)
    return raw


def _scan(path, offset, gti_offset, unit):
    raw = _selected_clock(path, offset, gti_offset, unit)
    state = StateManager()
    result = DataService(state).load_event_list(str(path), "selected", file_grant=grant(path, "read"))
    assert result["success"], result
    events = state.get_event_data("selected")
    for key in ("time", "gti", "energy", "pi", "detector_id"):
        np.testing.assert_array_equal(getattr(events, key), getattr(raw, key))
    dt, length = 0.125, 6
    result = SpectrumService(state).create_averaged_power_spectrum(
        "selected", dt, length, "leahy", output_name="full"
    )
    assert result["success"], result
    expected = state.get_spectrum_data("full")
    direct = AveragedPowerspectrum.from_lightcurve(
        raw.to_lc(dt), segment_size=length, norm="leahy", silent=True
    )
    with data._open_granted_source(str(path), grant(path, "read"), None) as source:
        with data._partial_event_source(source, "ogip", None) as snapshot:
            with data._partial_fits_reader(snapshot, data_kind="times") as reader:
                first = reader.data_hdu.fileinfo()["file"]
                assert not first.closed
                gtis = data._fits_event_gtis(reader)
                np.testing.assert_array_equal(gtis, raw.gti)
                chunks = data._fits_time_chunks(
                    reader, len(raw.time), None, chunk_size=71, window_bytes=4096
                )
                counts = list(segment_counts(chunks, gtis, dt, length))
                actual = AveragedPowerspectrum.from_lc_iterable(
                    iter(counts), dt, segment_size=length, norm="leahy", silent=True
                )
            assert first.closed
    assert not Path(snapshot).exists()
    for field in ("freq", "power", "power_err", "unnorm_power", "unnorm_power_err", "m", "nphots"):
        for comparison in (expected, direct):
            np.testing.assert_array_equal(getattr(actual, field), getattr(comparison, field))
    edges = raw.gti[0, 0] + np.arange(769) * dt
    all_counts = np.diff(np.searchsorted(raw.time, edges)).reshape(16, 48)
    assert all_counts[6].sum() > 0
    good = np.delete(all_counts, 6, axis=0)
    np.testing.assert_array_equal(counts, good)
    assert actual.m == 15
    fft = np.fft.rfft(good, axis=1)[:, 1:-1]
    reference = 2 * np.mean(abs(fft) ** 2, axis=0) / good.sum(axis=1).mean()
    np.testing.assert_allclose(actual.power, reference, rtol=1e-13, atol=1e-13)
    np.testing.assert_allclose(actual.power_err, reference / np.sqrt(15), rtol=1e-13, atol=1e-13)


@pytest.mark.parametrize("offset, gti_offset, unit", [
    (0.0, None, "s"), (12345.25, 12345.25, "s"), (-5.125, -5.125, "s"),
    (12345.25, 0.0, "s"), (-5.125, 29.5, "s"), (503797844.25, 0.0, "us"),
])
def test_fits_segment_scan_matches_loaded_observation_across_gti_gap(
    tmp_path, grant_session, offset, gti_offset, unit
):
    grant_session.submit(_scan, tmp_path / "selected.evt", offset, gti_offset, unit).result()


def _check_import(path, mode, clock):
    offset = 503797844.25
    gti_offset = {
        "explicit_zero": 0.0, "split": 503797800.125, "milliseconds": 503797800.0, "inherited": None,
    }[clock]
    raw = _selected_clock(
        path, offset, gti_offset, split=clock == "split", mixed=clock == "milliseconds"
    )
    state = StateManager()
    service = DataService(state)
    inputs = dict(file_path=str(path), file_grant=grant(path, "read"), name="selected")
    if mode in ("time", "absolute"):
        low, high = raw.gti[0, 0] + np.array([8.0, 20.0])
        start, stop = (8, 20) if mode == "time" else (low, high)
        result = service.load_event_list_by_time_range(start_time=start, end_time=stop, **inputs)
        selected = (raw.time >= low) & (raw.time < high)
        expected = np.array([[low, high]])
    else:
        expected = raw.gti
        if mode == "index":
            selected = slice(1022, 1125)
            result = service.load_event_list_by_event_count(start_index=1022, count=103, **inputs)
        else:
            selected = slice(None)
            result = service.load_event_list(**inputs)
    assert result["success"], result
    events = state.get_event_data("selected")
    np.testing.assert_array_equal(events.gti, expected)
    for attr in ("time", "energy", "pi", "detector_id"):
        np.testing.assert_array_equal(getattr(events, attr), getattr(raw, attr)[selected])
    warnings = result["data"]["gti_warnings"] or []
    assert any("GTI table's own" in note for note in warnings) == (clock != "inherited")
    if clock == "milliseconds":
        assert any("Restored the GTIs" in note for note in warnings)
    if mode != "full":
        info = result["data"]["lazy_loading_info"]
        assert info["total_file_duration"] == 90
        if mode != "index":
            np.testing.assert_array_equal(info["actual_range"], expected[0])


@pytest.mark.parametrize("mode", ["full", "index", "time", "absolute"])
@pytest.mark.parametrize("clock", ["explicit_zero", "split", "milliseconds", "inherited"])
def test_independent_gti_clock_uses_event_seconds(grant_session, tmp_path, mode, clock):
    grant_session.submit(_check_import, tmp_path / "independent.evt", mode, clock).result()
