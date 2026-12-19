"""Partial event imports must keep paired photon columns and exposure intervals."""

from astropy.io import fits
import numpy as np
import pytest

from services.data_service import DataService
from services.state_manager import StateManager
from services.utility_helpers import GrantedReadFile
from tests import mission_astrosat as crab
from tests import mission_rxte as m82


def _read(path, start, stop):
    state = StateManager()
    with path.open("rb") as stream:
        source = GrantedReadFile(path, stream, path.stat().st_size)
        response = DataService(state).load_event_list_by_time_range(
            str(path), "selected", start_time=start, end_time=stop, _file_source=source,
        )
    return response, state.get_event_data("selected")


def _read_rows(path, mode):
    state = StateManager()
    service = DataService(state)
    with path.open("rb") as stream:
        source = GrantedReadFile(path, stream, path.stat().st_size)
        if mode == "index":
            result = service.load_event_list_by_event_count(
                str(path), "selected", start_index=37, count=91, _file_source=source,
            )
        else:
            result = service.load_event_list(str(path), "selected", _file_source=source)
    assert result["success"], result
    return result["data"], state.get_event_data("selected")


@pytest.mark.parametrize("mode", ["full", "index", "time", "reversed"])
def test_astrosat_file_energy_without_gtis(tmp_path, mode):
    path = crab.OBSERVATION
    raw = crab.crab_events()
    order = np.arange(len(raw.time))
    if mode == "reversed":
        order = order[::-1]
        path = tmp_path / "reversed.fits"
        with fits.open(crab.OBSERVATION) as hdus:
            hdus[1].data = hdus[1].data[order]
            hdus.writeto(path, checksum=True)
    if mode in {"time", "reversed"}:
        start, stop = raw.time[[123, 601]]
        rows = order[(raw.time[order] >= start) & (raw.time[order] < stop)]
        response, events = _read(path, start, stop)
        assert response["success"], response
        data = response["data"]
        assert data["n_events"] == 478
        np.testing.assert_array_equal(events.gti, [[start, stop]])
        assert any("no gti" in s.lower() for s in data["gti_warnings"])
        info = data["lazy_loading_info"]
        assert info["actual_range"] == [start, stop]
        assert info["total_file_duration"] == np.ptp(raw.time)
    else:
        data, events = _read_rows(path, mode)
        rows = order[37:128] if mode == "index" else order
        assert events._gti is None
    assert events.mission == "astrosat" and events.instr == "LAXPC3"
    assert events.timesys.lower() == "utc" and events.mjdref == 55197
    np.testing.assert_array_equal(events.time, raw.time[rows])
    np.testing.assert_array_equal(events.energy, raw.energy[rows])
    np.testing.assert_array_equal(events.detector_id, raw.detector_id[rows])
    assert events.pi is None and not data["has_pi"]
    assert data["calibration"] == {"method": "file_energy"}
    assert events.energy_origin == "file_energy"


def _write_m82_with_channels(path, raw):
    # Store Stingray's actual PHA and PCA calibration alongside the raw words.
    # Preserve the original XTE_SE extension, photon clock and both GTI tables.
    with fits.open(m82.OBSERVATION) as hdus:
        extra = fits.ColDefs([
            fits.Column(name="PI", format="J", array=raw.pi),
            fits.Column(name="ENERGY", format="D", unit="keV", array=raw.energy),
        ])
        hdus[1] = fits.BinTableHDU.from_columns(
            hdus[1].columns + extra, header=hdus[1].header
        )
        hdus.writeto(path, checksum=True)


@pytest.mark.parametrize("mode", ["full", "index", "time"])
@pytest.mark.parametrize("stored", [True, False])
def test_rxte_keeps_pi_with_energy(tmp_path, mode, stored):
    raw = m82.reference_events()
    path = m82.OBSERVATION
    if stored:
        path = tmp_path / "calibrated.fits"
        _write_m82_with_channels(path, raw)
    if mode == "time":
        start, stop = raw.time[[123, 601]]
        rows = (raw.time >= start) & (raw.time < stop)
        response, events = _read(path, start, stop)
        assert response["success"], response
        data = response["data"]
        np.testing.assert_array_equal(events.gti, [[start, stop]])
    else:
        rows = slice(37, 128) if mode == "index" else slice(None)
        data, events = _read_rows(path, mode)
        np.testing.assert_array_equal(events.gti, raw.gti)
    for attr in ("time", "energy", "pi", "detector_id"):
        np.testing.assert_array_equal(getattr(events, attr), getattr(raw, attr)[rows])
    assert data["has_pi"] and data["has_energy"]
    origin = "file_energy" if stored else "reader_derived"
    assert data["calibration"] == {"method": origin}
    assert events.energy_origin == origin


def test_no_gti_outside_time_window_does_not_publish():
    times, _, _ = crab.checked_rows()
    result, events = _read(crab.OBSERVATION, times[-1] + 1, times[-1] + 2)
    assert not result["success"] and events is None
    assert "No events found" in result["message"]


def _preview(path):
    with path.open("rb") as stream:
        source = GrantedReadFile(path, stream, path.stat().st_size)
        metadata = DataService(StateManager()).get_file_metadata(str(path), _file_source=source)
    assert metadata["success"], metadata
    return metadata["data"]


def test_astrosat_preview_header_and_primary_identity():
    times, _, _ = crab.checked_rows()
    meta = _preview(crab.OBSERVATION)
    assert meta["total_events"] == len(times)
    assert meta["mission"] == "ASTROSAT" and meta["instrument"] == "LAXPC3"
    assert meta["mjdref"] == 55197
    assert meta["gti_count"] == 0 and meta["total_gti_time"] is None
    with fits.open(crab.OBSERVATION) as hdus:
        assert meta["available_columns"] == hdus[1].columns.names
        # The header describes the parent observation, not the cutout exposure.
        assert meta["time_range"] == [hdus[1].header[k] for k in ("TSTART", "TSTOP")]


@pytest.mark.parametrize("reverse_gtis", [False, True])
def test_rxte_preview_intersects_mixed_case_gti_tables(tmp_path, reverse_gtis):
    raw = m82.reference_events()
    path = m82.OBSERVATION
    if reverse_gtis:
        path = tmp_path / "reordered.fits"
        with fits.open(m82.OBSERVATION) as hdus:
            hdus[2], hdus[3] = hdus[3], hdus[2]
            hdus.writeto(path, checksum=True)
    meta = _preview(path)
    assert meta["total_events"] == len(raw.time)
    assert meta["mission"] == "XTE" and meta["instrument"] == "PCA"
    assert meta["mjdref"] == float(raw.mjdref)
    assert meta["gti_count"] == 1
    np.testing.assert_array_equal(meta["gti_list"], raw.gti)
    assert meta["total_gti_time"] == raw.gti[0, 1] - raw.gti[0, 0]
    with fits.open(path) as hdus:
        assert meta["available_columns"] == hdus[1].columns.names
        assert meta["time_range"] == [hdus[1].header[k] for k in ("TSTART", "TSTOP")]


@pytest.mark.parametrize("rows", [[0, 1, 2], [2, 1, 0], [987, 988]])
def test_preview_without_header_bounds_keeps_endpoint_photons(tmp_path, rows):
    path = tmp_path / "endpoints.evt"
    raw = crab.crab_events()
    times = raw.time[rows]
    with fits.open(crab.OBSERVATION) as hdus:
        hdus[1].data = hdus[1].data[rows]
        for hdu in hdus[:2]:
            for key in ("TSTART", "TSTOP"):
                for suffix in ("", "I", "F"):
                    del hdu.header[key + suffix]
        hdus.writeto(path, checksum=True)
    meta = _preview(path)
    assert meta["time_range"] == [min(times), max(times)]
    assert meta["duration"] == max(times) - min(times)
    low, high = meta.get("suggested_time_range", meta["time_range"])
    result, events = _read(path, low, high)
    assert result["success"], result
    np.testing.assert_array_equal(events.time, times)
    np.testing.assert_array_equal(events.energy, raw.energy[rows])
    np.testing.assert_array_equal(events.detector_id, raw.detector_id[rows])
    assert meta["time_range_from_rows"]


def test_no_gti_mixed_clock_keeps_coincident_photons_across_chunk_boundary(tmp_path):
    from services.data_service import _fits_time_chunks, _partial_fits_reader

    path = tmp_path / "clock.evt"
    raw = crab.crab_events()
    times = raw.time
    assert times[987] == times[988] < times[989]
    # Store residuals in microseconds and keywords in milliseconds, preserving
    # every observed arrival time including both members of the coincident pair.
    epoch = int(times[0])
    with fits.open(crab.OBSERVATION) as hdus:
        table = hdus[1]
        table.data["TIME"] = (times - epoch) * 1_000_000
        table.columns["TIME"].unit = "us"
        header = table.header
        header.update(TIMEUNIT="ms", TIMEZERO=epoch * 1000)
        for key in ("TSTART", "TSTOP", "TIMEDEL"):
            header[key] *= 1000
        for key in ("TSTARTI", "TSTARTF", "TSTOPI", "TSTOPF"):
            del header[key]
        hdus.writeto(path, checksum=True)
    with _partial_fits_reader(str(path), data_kind="times") as reader:
        chunks = list(_fits_time_chunks(reader, len(times), None, chunk_size=988))
        assert chunks[0][-1] == chunks[1][0]
        np.testing.assert_array_equal(np.concatenate(chunks), times)
    low, high = times[[987, 989]]
    result, events = _read(path, low, high)
    assert result["success"], result
    for attr in ("time", "energy", "detector_id"):
        np.testing.assert_array_equal(getattr(events, attr), getattr(raw, attr)[987:989])
    np.testing.assert_array_equal(events.gti, [[low, high]])


def test_no_gti_wide_window_clips_to_the_observation():
    path = crab.OBSERVATION
    times, _, _ = crab.checked_rows()
    header = fits.getheader(path, 1)
    start, stop = header["TSTART"], header["TSTOP"]
    response, events = _read(path, start - 1, stop + 1)
    assert response["success"]
    np.testing.assert_array_equal(events.time, times)
    np.testing.assert_array_equal(events.gti, [[start, stop]])
    info = response["data"]["lazy_loading_info"]
    assert info["actual_range"] == [start, stop]
    assert info["loaded_duration"] == stop - start
    assert info["total_file_duration"] == np.ptp(times)
    assert any("assumes continuous" in s for s in response["data"]["gti_warnings"])


def test_no_gti_cancel_after_a_time_chunk_leaves_no_events(tmp_path):
    import sys
    from services.data_service import _fits_time_chunks

    raw = m82.reference_events()
    times = raw.time
    path = tmp_path / "cancel.evt"
    _wide_m82(path, raw, np.arange(len(times)), include_gtis=False)
    state = StateManager()
    cancelled = False

    def stop_after_chunk(frame, event, result):
        nonlocal cancelled
        if event == "return" and frame.f_code is _fits_time_chunks.__code__ and result is not None:
            cancelled = True

    previous = sys.getprofile()
    with path.open("rb") as stream:
        source = GrantedReadFile(path, stream, path.stat().st_size)
        try:
            sys.setprofile(stop_after_chunk)
            response = DataService(state).load_event_list_by_time_range(
                str(path), "selected", start_time=times[0], end_time=times[-1],
                _file_source=source, _cancellation_check=lambda: cancelled,
            )
        finally:
            sys.setprofile(previous)
    assert cancelled
    assert not response["success"]
    assert state.list_event_names() == []


@pytest.mark.parametrize("relative", [True, False])
def test_unordered_calibrated_rows_respect_explicit_gtis(tmp_path, relative):
    path = tmp_path / "unordered.evt"
    raw = m82.reference_events()
    start, stop = raw.gti[0]
    # Apply two good-time selections within the verified common interval.
    intervals = [[start, start + 20], [start + 25, stop]]
    calibrated = tmp_path / "calibrated.fits"
    _write_m82_with_channels(calibrated, raw)
    with fits.open(calibrated) as hdus:
        hdus[1].data = hdus[1].data[::-1].copy()
        hdu = fits.BinTableHDU.from_columns(hdus[2].columns, header=hdus[2].header, nrows=2)
        hdu.data["START"], hdu.data["STOP"] = np.asarray(intervals).T
        hdus[2] = hdu
        hdus.writeto(path, checksum=True)
    low, high = start + 8, start + 60
    response, events = _read(path, 8, 60) if relative else _read(path, low, high)
    assert response["success"], response
    mask = (raw.time >= low) & (raw.time < high)
    for attr in ("time", "pi", "energy", "detector_id"):
        np.testing.assert_array_equal(getattr(events, attr), getattr(raw, attr)[mask][::-1])
    np.testing.assert_array_equal(events.gti, [[low, start + 20], [start + 25, high]])
    assert response["data"]["lazy_loading_info"]["total_file_duration"] == stop - start - 5
    assert not any("no gti" in s.lower() for s in response["data"]["gti_warnings"] or [])


def _wide_m82(path, raw, order, *, include_gtis=True):
    """Include the local arrival-time history as an extra vector per photon.

    A wide table crosses both the 1 MiB probe and 32 MiB scan windows using
    the observed photons only. No replication of events or altered times.
    """
    size = 1536
    context = np.lib.stride_tricks.sliding_window_view(raw.time, size)
    starts = np.clip(order - size // 2, 0, len(context) - 1)
    with fits.open(m82.OBSERVATION) as hdus:
        table = hdus[1]
        local_time = fits.Column(
            name="LOCAL_TIMES", format=f"{size}D", unit="s", array=context[starts]
        )
        output = fits.BinTableHDU.from_columns(
            table.columns + fits.ColDefs([local_time]), header=table.header
        )
        for name in table.columns.names:
            output.data[name] = table.data[name][order]
        assert output.header["NAXIS1"] * len(order) > (32 << 20)
        hdus[1] = output
        if not include_gtis:
            hdus = hdus[:2]
        hdus.writeto(path, checksum=True)


@pytest.mark.parametrize("full_scan", [False, True])
def test_unordered_photon_between_probes_and_isolated_distant_match(tmp_path, full_scan):
    from services.data_service import _partial_fits_reader, _unordered_time_probes

    raw = m82.reference_events()
    order = np.arange(len(raw.time))
    if full_scan:
        # Move one matching photon outside the binary search slice. The
        # remaining local rows still look ordered and inside the interval.
        order = np.insert(np.delete(order, 977), 2932, 977)
    else:
        # Swap two entire records. The fast slice now includes one photon
        # outside the interval and must be rejected before publication.
        order[[977, 2932]] = order[[2932, 977]]
    path = tmp_path / "displaced.evt"
    _wide_m82(path, raw, order)
    with _partial_fits_reader(str(path), data_kind="times") as reader:
        assert not _unordered_time_probes(reader, len(order), None)
    low, high = raw.time[[800, 1200]]
    state = StateManager()
    with path.open("rb") as stream:
        result = DataService(state).load_event_list_by_time_range(
            str(path), "selected", start_time=low, end_time=high,
            _file_source=GrantedReadFile(path, stream, path.stat().st_size), scan_all_times=full_scan,
        )
    assert result["success"], result
    events = state.get_event_data("selected")
    rows = order[(raw.time[order] >= low) & (raw.time[order] < high)]
    assert len(rows) == 400 and rows[-1] == 977
    for attr in ("time", "pi", "energy", "detector_id"):
        np.testing.assert_array_equal(getattr(events, attr), getattr(raw, attr)[rows])
    np.testing.assert_array_equal(events.gti, [[low, high]])
    assert result["data"]["lazy_loading_info"]["scanned_all_times"] is True
