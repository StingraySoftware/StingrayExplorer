"""Partial event imports must keep paired photon columns and exposure intervals."""

from pathlib import Path

from astropy.io import fits
import numpy as np
import pytest

from services.data_service import DataService
from services.state_manager import StateManager
from services.utility_helpers import GrantedReadFile
from tests import mission_astrosat as crab
from tests import mission_rxte as m82


DATA = Path(__file__).resolve().parents[2] / "files/data"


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
    path = tmp_path / "clock.evt"
    raw = np.arange(65540, dtype=np.int64) * 125
    raw[65535:] = np.array([750, 0, 750, 1250, 1000])
    channels = np.arange(len(raw), dtype=np.int32) % 512
    table = fits.BinTableHDU.from_columns([
        fits.Column(name="TIME", format="K", unit="us", array=raw),
        fits.Column(name="PI", format="J", array=channels),
    ], name="EVENTS")
    table.header.update(
        TELESCOP="NICER", INSTRUME="XTI", MJDREFI=58000, MJDREFF=0.0,
        TIMEUNIT="ms", TIMEZERO=10000, TSTART=10000, TSTOP=19000,
    )
    table.writeto(path)
    result, events = _read(path, 10.00075, 10.00125)
    assert result["success"], result
    times = raw.astype(np.longdouble) / 1_000_000 + 10
    selected = (times >= 10.00075) & (times < 10.00125)
    np.testing.assert_array_equal(events.time, times[selected])
    np.testing.assert_array_equal(events.pi, channels[selected])
    np.testing.assert_allclose(events.energy, channels[selected] * 0.01, rtol=1e-14)
    np.testing.assert_array_equal(events.gti, [[10.00075, 10.00125]])


def test_no_gti_wide_window_clips_to_the_observation():
    path = DATA / "monol_testA_calib.evt"
    response, events = _read(path, 79_999_000, 80_002_000)
    assert response["success"]
    np.testing.assert_array_equal(events.time, fits.getdata(path, "EVENTS")["TIME"])
    np.testing.assert_array_equal(events.gti, [[80_000_000, 80_001_025]])
    info = response["data"]["lazy_loading_info"]
    assert info["actual_range"] == [80_000_000, 80_001_025]
    assert info["loaded_duration"] == 1025


def test_no_gti_cancel_after_a_time_chunk_leaves_no_events(tmp_path):
    import sys
    from services.data_service import _fits_time_chunks
    from tests.test_secure_data_boundary import _write_slice_observation

    path = tmp_path / "long.evt"
    _write_slice_observation(path, with_gti=False, nrows=131073)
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
                str(path), "selected", start_time=0, end_time=512,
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
    with fits.open(DATA / "monol_testA_calib_unsrt.evt") as hdus:
        gti = fits.BinTableHDU.from_columns([
            fits.Column(name="START", format="D", array=[80_000_000, 80_000_350]),
            fits.Column(name="STOP", format="D", array=[80_000_300, 80_001_025]),
        ], name="GTI")
        hdus.append(gti)
        hdus.writeto(path)
    rows = fits.getdata(path, "EVENTS")
    start, stop = 80_000_128, 80_000_622
    response, events = _read(path, 128, 622) if relative else _read(path, start, stop)
    assert response["success"], response
    mask = (rows["TIME"] >= start) & (rows["TIME"] < stop)
    np.testing.assert_array_equal(events.time, rows["TIME"][mask])
    np.testing.assert_array_equal(events.energy, rows["ENERGY"][mask])
    np.testing.assert_array_equal(events.gti, [[start, 80_000_300], [80_000_350, stop]])
    assert response["data"]["lazy_loading_info"]["total_file_duration"] == 975
    assert not any("no gti" in s.lower() for s in response["data"]["gti_warnings"] or [])


def test_unordered_row_between_probes_cannot_escape_the_requested_interval(tmp_path):
    from tests.test_secure_data_boundary import _write_slice_observation

    path = tmp_path / "displaced.evt"
    times = _write_slice_observation(path)
    with fits.open(path, mode="update") as hdus:
        times[[35901, 61801]] = times[[61801, 35901]]
        hdus[1].data["TIME"] = times
        pi = hdus[1].data["PI"].copy()
    response, events = _read(path, 128, 160)
    assert response["success"]
    selected = (times >= 128) & (times < 160)
    np.testing.assert_array_equal(events.time, times[selected])
    np.testing.assert_array_equal(events.pi, pi[selected])
    np.testing.assert_array_equal(events.gti, [[128, 160]])


def test_complete_scan_finds_an_isolated_extra_photon_in_a_distant_block(tmp_path):
    from tests.test_secure_data_boundary import _write_slice_observation

    path = tmp_path / "hidden.evt"
    times = _write_slice_observation(path)
    with fits.open(path, mode="update") as hdus:
        times[61801] = 146.0
        hdus[1].data["TIME"] = times
        pi = hdus[1].data["PI"].copy()
    state = StateManager()
    with path.open("rb") as stream:
        result = DataService(state).load_event_list_by_time_range(
            str(path), "selected", start_time=128, end_time=160,
            _file_source=GrantedReadFile(path, stream, path.stat().st_size), scan_all_times=True,
        )
    assert result["success"], result
    events = state.get_event_data("selected")
    mask = (times >= 128) & (times < 160)
    assert mask.sum() == 8193
    np.testing.assert_array_equal(events.time, times[mask])
    np.testing.assert_array_equal(events.pi, pi[mask])
    np.testing.assert_array_equal(events.gti, [[128, 160]])
    assert result["data"]["lazy_loading_info"]["scanned_all_times"] is True
