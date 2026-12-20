"""Generic event FITS must round-trip real photon data and their exposure."""

from copy import copy
from fractions import Fraction
from hashlib import sha256
import sys
from threading import Event
import warnings

from astropy.io import fits
from astropy.table import Table
import numpy as np
import pytest
from stingray import EventList

from services.data_service import DataService
from services.event_tables import EventTableReader
from services.generic_event_fits import _valid_checksums
from services.io_utility_service import IOUtilityService
from services.project_service import decode, encode
from services.state_manager import StateManager
from services.utility_helpers import GrantedReadFile
from tests.extended_precision import rebuild_metadata
from tests.mission_rxte import OBSERVATION, SHA256, load_observation, reference_events
from tests.mission_session import grant, grant_session as grant_session


def _load(state, path, name="read"):
    return DataService(state).load_event_list(
        str(path), name, fmt="fits", file_grant=grant(path, "read")
    )


def _fits_binary64_times(values):
    """Encode the measured RXTE times in FITS D without losing a photon tick."""
    encoded = np.asarray(values, dtype=np.float64)
    np.testing.assert_array_equal(encoded, values)
    return encoded


def _rxte_epoch_cards():
    """Retain the two original FITS reference words on the native clock."""
    with fits.open(OBSERVATION) as hdus:
        header = hdus["XTE_SE"].header
        return {key: header[key] for key in ("MJDREFI", "MJDREFF")}


def _standard_fits_epoch():
    cards = _rxte_epoch_cards()
    exact = Fraction(cards["MJDREFI"]) + Fraction(cards["MJDREFF"])
    projected = float(exact)
    # This explicitly projected reference is for the ordinary FITS reader
    # fixture only. Bound its physical clock shift by half the real RXTE tick.
    assert abs(Fraction(projected) - exact) * 86400 < Fraction(2**-21)
    return projected


def _standard_fits_observation(state):
    source_state = StateManager()
    source = load_observation(source_state)
    source_identity = source_state.get_event_identity("m82")
    native_epoch = source.mjdref
    projected = copy(source)
    projected.mjdref = _standard_fits_epoch()
    assert projected.mjdref == float(native_epoch)
    projected.notes = (
        f"Standard FITS binary64 epoch projection of verified M82 observation "
        f"SHA256 {SHA256}; the original project retains the native split epoch."
    )
    for field in ("time", "energy", "pi", "detector_id", "gti", "dt"):
        value = getattr(projected, field)
        np.testing.assert_array_equal(value, getattr(source, field))
        np.testing.assert_array_equal(value, np.asarray(value, dtype=np.float64))
    state.add_event_data("m82", projected)
    assert state.get_event_identity("m82") != source_identity
    assert source_state.get_event_identity("m82") == source_identity
    assert source.mjdref == native_epoch
    return projected


def _export(state, path, *, standard_wire=True):
    original = (
        _standard_fits_observation(state) if standard_wire else load_observation(state)
    )
    identity = state.get_event_identity("m82")
    result = IOUtilityService(state).export_object(
        "event_list",
        "m82",
        "fits",
        str(path),
        grant(path, "write"),
        expected_result_id=identity,
    )
    assert result["success"], result["message"]
    return original, identity


def _roundtrip(root):
    state = StateManager()
    path = root / "m82.fits"
    raw, identity = _export(state, path)
    digest = sha256(path.read_bytes()).digest()
    with fits.open(path) as hdus:
        assert all(h.verify_checksum() == h.verify_datasum() == 1 for h in hdus)
        assert hdus["EVENTS"].header["HDUCLAS1"] == "GENERIC"
        gti = np.column_stack([hdus["GTI"].data[key] for key in ("START", "STOP")])
        np.testing.assert_array_equal(gti, raw.gti)
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message=".*multiple tables.*")
        direct = EventList.read(str(path), fmt="fits")
    for field in ("time", "energy", "pi", "detector_id"):
        np.testing.assert_array_equal(getattr(direct, field), getattr(raw, field))
    result = _load(state, path)
    assert result["success"], result["message"]
    restored = state.get_event_data("read")
    assert result["data"]["gti_count"] == 1
    assert state.get_event_identity("read") != identity
    for events in (restored, decode(encode(restored))):
        for field in (
            "time",
            "energy",
            "pi",
            "detector_id",
            "gti",
            "dt",
            "mjdref",
            "timesys",
            "timeref",
            "ephem",
            "mission",
            "instr",
        ):
            np.testing.assert_array_equal(getattr(events, field), getattr(raw, field))
        assert events.event_export_history[-1]["result_id"] == identity
        assert events.energy_calibration["method"] == "reader_derived"
        assert events.energy_unit == "keV" and events.time_unit == "s"
        assert events.notes == raw.notes
    edges = gti[0, 0] + np.arange(793) / 8
    counts = np.diff(np.searchsorted(raw.time, edges))
    assert counts.sum() == 3415
    np.testing.assert_array_equal(restored.to_lc(dt=0.125).counts, counts)
    assert sha256(path.read_bytes()).digest() == digest


def test_rxte_generic_fits_restores_photons_gti_clock_and_history(
    tmp_path, grant_session
):
    grant_session.submit(_roundtrip, tmp_path).result()


def _native_precision_wire(root):
    import json

    state = StateManager()
    path = root / "native-rxte.fits"
    raw, identity = _export(state, path, standard_wire=False)
    digest = sha256(path.read_bytes()).digest()
    with fits.open(path) as hdus:
        assert all(h.verify_checksum() == h.verify_datasum() == 1 for h in hdus)
        metadata = json.loads(hdus["METADATA"].data["JSON"][0])
        for field in ("time", "energy", "pi", "detector_id"):
            np.testing.assert_array_equal(hdus["EVENTS"].data[field], getattr(raw, field))
        np.testing.assert_array_equal(
            np.column_stack([hdus["GTI"].data[key] for key in ("START", "STOP")]),
            raw.gti,
        )
        assert rebuild_metadata(metadata, "mjdref") == raw.mjdref
        assert metadata["event_export_history"][-1]["result_id"] == identity
        split = raw.mjdref != np.longdouble(float(raw.mjdref))
        assert bool(metadata.get("extended_precision")) == split
    result = _load(state, path)
    if split:
        assert not result["success"]
        assert "Split precision FITS values require the original project" in result["message"]
        assert state.list_event_names() == ["m82"]
    else:
        assert result["success"], result["message"]
        assert state.get_event_data("read").mjdref == raw.mjdref
    assert state.get_event_identity("m82") == identity
    assert sha256(path.read_bytes()).digest() == digest


def test_native_rxte_fits_requires_project_when_epoch_needs_residual(
    tmp_path, grant_session
):
    grant_session.submit(_native_precision_wire, tmp_path).result()


def _interrupt_checksums(root):
    state = StateManager()
    path = root / "m82.fits"
    _, identity = _export(state, path)
    digest = sha256(path.read_bytes()).digest()
    with fits.open(path) as hdus:
        hdu = hdus["EVENTS"]
        event_bytes = hdu.fileinfo()["datSpan"]
        assert event_bytes > 2880
        cursor = hdu.fileinfo()["file"].tell()
        assert _valid_checksums(hdu, None, block_bytes=2880)
        assert hdu.fileinfo()["file"].tell() == cursor
        assert hdu.verify_checksum() == hdu.verify_datasum() == 1
    cancelled = Event()
    processed = []
    checksum_code = fits.BinTableHDU._compute_checksum.__code__

    def observe(frame, event, result):
        if event != "return" or frame.f_code is not checksum_code:
            return
        if frame.f_locals["self"].name == "EVENTS":
            processed.append(frame.f_locals["data"].nbytes)
            cancelled.set()

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        response = DataService(state).load_event_list_by_event_count(
            str(path),
            "read",
            start_index=123,
            count=478,
            fmt="fits",
            file_grant=grant(path, "read"),
            _cancellation_check=cancelled.is_set,
        )
    finally:
        sys.setprofile(previous)
    assert cancelled.is_set()
    assert not response["success"]
    assert state.list_event_names() == ["m82"]
    assert state.get_event_identity("m82") == identity
    assert sha256(path.read_bytes()).digest() == digest
    assert len(processed) == 1 and processed[0] <= event_bytes


def test_partial_cancel_after_first_real_event_checksum(tmp_path, grant_session):
    grant_session.submit(_interrupt_checksums, tmp_path).result()


def _conflict(root, problem):
    state = StateManager()
    path = root / "export.fits"
    raw, identity = _export(state, path)
    changed = root / "changed.fits"
    with fits.open(path) as hdus:
        if problem == "missing":
            del hdus["GTI"]
        elif problem == "shortened":
            hdus["GTI"].data["STOP"][0] = raw.time[len(raw.time) // 2]
        elif problem == "checksum":
            hdus["EVENTS"].data["pi"][:] = raw.pi[::-1]
        hdus.writeto(changed, checksum=problem != "checksum")
    result = _load(state, changed)
    assert not result["success"]
    assert ("checksum" if problem == "checksum" else "GTI") in result["message"]
    assert state.list_event_names() == ["m82"]
    assert state.get_event_identity("m82") == identity


@pytest.mark.parametrize("problem", ["missing", "shortened", "checksum"])
def test_conflicting_export_is_not_published(tmp_path, grant_session, problem):
    grant_session.submit(_conflict, tmp_path, problem).result()


def _plain(root):
    state = StateManager()
    raw = load_observation(state)
    table = Table({
        "TIME": _fits_binary64_times(raw.time),
        "ENERGY": np.asarray(raw.energy * 1000, dtype=np.float64),
        "PI": raw.pi,
    })
    table["TIME"].unit = "s"
    table["ENERGY"].unit = "eV"
    table.meta.update(
        **_rxte_epoch_cards(), TIMESYS=raw.timesys, TIMEDEL=float(raw.dt)
    )
    path = root / "plain.fits"
    table.write(path)
    result = _load(state, path)
    assert result["success"], result["message"]
    events = state.get_event_data("read")
    assert events._gti is None
    assert events.dt == raw.dt and events.mjdref == raw.mjdref
    np.testing.assert_array_equal(events.time, raw.time)
    np.testing.assert_allclose(events.energy, raw.energy, rtol=2e-15)
    np.testing.assert_array_equal(events.pi, raw.pi)


def test_generic_fits_column_units_without_gti(tmp_path, grant_session):
    grant_session.submit(_plain, tmp_path).result()


def _partial(root, mode, exported):
    state = StateManager()
    path = root / "m82.fits"
    if exported:
        raw, identity = _export(state, path)
        order = np.arange(len(raw.time))
    else:
        raw = load_observation(state)
        order = np.arange(len(raw.time))[::-1]
        table = Table(
            {
                "TIME": _fits_binary64_times(raw.time[order] - raw.time[0]),
                "ENERGY": np.asarray(raw.energy[order] * 1000, dtype=np.float64),
                "PI": raw.pi[order],
                "DETECTOR_ID": raw.detector_id[order],
            }
        )
        table["ENERGY"].unit = "eV"
        table.meta.update(
            **_rxte_epoch_cards(),
            TIMEZERO=float(raw.time[0]),
            TIMEDEL=float(raw.dt),
            TIMESYS=raw.timesys,
        )
        table.write(path)
    digest = sha256(path.read_bytes()).digest()
    service = DataService(state)
    opts = dict(fmt="fits", file_grant=grant(path, "read"))
    if mode == "index":
        rows = order[123:601]
        result = service.load_event_list_by_event_count(
            str(path), "read", start_index=123, count=478, **opts
        )
    else:
        rows = order[(order >= 123) & (order < 601)]
        limits = raw.time[[123, 601]]
        offset = raw.gti[0, 0] if mode == "relative" else 0
        result = service.load_event_list_by_time_range(
            str(path),
            "read",
            start_time=float(limits[0] - offset),
            end_time=float(limits[1] - offset),
            time_origin="gti_start" if mode == "relative" else "absolute",
            scan_all_times=mode == "scan",
            **opts,
        )
    assert result["success"], result["message"]
    info = result["data"]["lazy_loading_info"]
    assert info["total_file_events"] == 3518
    if mode != "index":
        assert info["scanned_all_times"] == (mode == "scan" or not exported)
    events = state.get_event_data("read")
    for item in (events, decode(encode(events))):
        for field in ("time", "pi", "detector_id"):
            np.testing.assert_array_equal(
                getattr(item, field), getattr(raw, field)[rows]
            )
        np.testing.assert_allclose(item.energy, raw.energy[rows], rtol=2e-15)
        assert item.dt == raw.dt and item.mjdref == raw.mjdref
        if exported:
            assert item.event_export_history[-1]["result_id"] == identity
            assert state.get_event_identity("read") != identity
            assert item.energy_calibration["method"] == "reader_derived"
        else:
            assert info["total_file_duration"] == np.ptp(raw.time)
        if mode != "index":
            np.testing.assert_array_equal(item.gti, [limits])
        elif exported:
            np.testing.assert_array_equal(item.gti, raw.gti)
        else:
            assert item._gti is None
    assert sha256(path.read_bytes()).digest() == digest


@pytest.mark.parametrize("mode", ["index", "relative", "scan"])
def test_partial_explorer_fits_keeps_measurements_and_history(
    tmp_path, grant_session, mode
):
    grant_session.submit(_partial, tmp_path, mode, True).result()


@pytest.mark.parametrize("mode", ["index", "time"])
def test_partial_plain_fits_preserves_file_order_and_offset(
    tmp_path, grant_session, mode
):
    grant_session.submit(_partial, tmp_path, mode, False).result()


def _scaled_channels(root, partial):
    state = StateManager()
    raw = load_observation(state)
    path = root / "m82-channels.fits"
    # Channel 6 is stored as 12, which is itself a real physical PI.
    codes = raw.pi.astype(np.int32) * 2
    table = fits.BinTableHDU.from_columns(
        [
            fits.Column(name="TIME", format="D", unit="s", array=raw.time),
            fits.Column(name="PI", format="J", array=codes),
            fits.Column(name="ENERGY", format="D", unit="keV", array=raw.energy),
        ]
    )
    table.header.update(TSCAL2=0.5, TNULL2=12, MJDREF=float(raw.mjdref))
    table.writeto(path, checksum=True)
    if partial:
        rows = slice(123, 601)
        response = DataService(state).load_event_list_by_event_count(
            str(path),
            "read",
            start_index=123,
            count=478,
            fmt="fits",
            file_grant=grant(path, "read"),
        )
    else:
        rows = slice(None)
        response = _load(state, path)
    assert response["success"], response["message"]
    events = state.get_event_data("read")
    pi = raw.pi[rows]
    missing = pi == 6
    assert missing.any() and (pi == 12).any()
    np.testing.assert_array_equal(np.ma.getmaskarray(events.pi), missing)
    np.testing.assert_array_equal(events.pi[~missing], pi[~missing])
    np.testing.assert_array_equal(events.energy, raw.energy[rows])
    np.testing.assert_array_equal(events.time, raw.time[rows])


@pytest.mark.parametrize("partial", [False, True])
def test_generic_fits_null_is_in_stored_channel_space(tmp_path, grant_session, partial):
    grant_session.submit(_scaled_channels, tmp_path, partial).result()


async def _partial_job(root):
    import json
    from contextlib import contextmanager

    from services.lightcurve_service import LightcurveService
    from services.project_service import ProjectService
    from tests.check_rxte_generic import check_products
    from tests.test_process_jobs import _client, _wait, worker_application

    path = root / "m82.fits"
    _export(StateManager(), path)
    with fits.open(path) as hdus:
        history = json.loads(hdus["METADATA"].data["JSON"][0])["event_export_history"]
    state = StateManager()
    with contextmanager(worker_application)(state) as app:
        async with await _client(app) as client:
            response = await client.post(
                "/api/jobs/submit-load",
                json=dict(
                    name="m82",
                    file_path=str(path),
                    file_grant=grant(path, "read"),
                    fmt="fits",
                    use_partial_loading=True,
                    time_origin="gti_start",
                    time_range_start=2,
                    time_range_end=18,
                ),
            )
            assert response.status_code == 200 and response.json()["success"]
            job = await _wait(client, response.json()["data"]["id"])
            assert job["status"] == "completed", job
    identity = state.get_event_identity("m82")
    result = LightcurveService(state).create_lightcurve_from_event_list(
        "m82", 0.125, "fits_counts", expected_dataset_id=identity
    )
    assert result["success"], result["message"]
    saved = root / "window.srproj"
    written = ProjectService(state).save(str(saved), grant(saved, "write"), {})
    assert written["success"], written["message"]
    restored = StateManager()
    reopened = ProjectService(restored).reopen(str(saved), grant(saved, "read"))
    assert reopened["success"], reopened["message"]
    assert restored.get_event_identity("m82") == identity
    check_products(
        identity,
        restored.get_event_data("m82"),
        restored.get_lightcurve_data("fits_counts"),
        result["data"],
        history,
        partial=True,
    )


def test_partial_generic_fits_job_and_reopened_lightcurve(tmp_path, grant_session):
    from tests.mission_session import run_async

    grant_session.submit(run_async, _partial_job, tmp_path).result()


@pytest.mark.parametrize("label_location", ["extension", "primary", "primary-mission"])
def test_mission_label_on_plain_generic_fits_does_not_change_partial_reader(
    tmp_path, grant_session, label_location
):
    grant_session.submit(_plain_generic_with_mission, tmp_path, label_location).result(
        timeout=60
    )


def _plain_generic_with_mission(root, label_location):
    state = StateManager()
    raw = load_observation(state)
    table = Table(
        {
            "TIME": _fits_binary64_times(raw.time - raw.time[0]),
            "ENERGY": np.asarray(raw.energy * 1000, dtype=np.float64),
            "PI": raw.pi,
            "DETECTOR_ID": raw.detector_id,
        }
    )
    table["TIME"].unit = "s"
    table["ENERGY"].unit = "eV"
    table.meta.update(
        TELESCOP=raw.mission,
        INSTRUME=raw.instr,
        TIMESYS=raw.timesys,
        TIMEREF=raw.timeref,
        **_rxte_epoch_cards(),
        TIMEZERO=float(raw.time[0]),
        TIMEDEL=float(raw.dt),
    )
    path = root / "plain-m82.fits"
    table.write(path)
    if label_location != "extension":
        labelled = root / "primary-m82.fits"
        with fits.open(path) as hdus:
            for field in ("TELESCOP", "INSTRUME"):
                card = (
                    "MISSION"
                    if field == "TELESCOP" and label_location == "primary-mission"
                    else field
                )
                hdus[0].header[card] = hdus[1].header[field]
                del hdus[1].header[field]
            hdus.writeto(labelled, checksum=True)
        path = labelled
    digest = sha256(path.read_bytes()).hexdigest()
    service = DataService(state)
    full = _load(state, path, "full")
    assert full["success"], full["message"]
    full_events = state.get_event_data("full")
    assert full_events.mission == raw.mission and full_events.instr == raw.instr
    rows = slice(123, 601)
    by_rows = service.load_event_list_by_event_count(
        str(path),
        "rows",
        start_index=rows.start,
        count=rows.stop - rows.start,
        fmt="fits",
        file_grant=grant(path, "read"),
    )
    by_time = service.load_event_list_by_time_range(
        str(path),
        "time",
        start_time=float(raw.time[rows.start]),
        end_time=float(raw.time[rows.stop]),
        time_origin="absolute",
        fmt="fits",
        file_grant=grant(path, "read"),
    )
    for result, name in ((by_rows, "rows"), (by_time, "time")):
        assert result["success"], result["message"]
        events = state.get_event_data(name)
        for field in ("time", "pi", "detector_id"):
            np.testing.assert_array_equal(
                getattr(events, field), getattr(raw, field)[rows]
            )
            np.testing.assert_array_equal(
                getattr(events, field), getattr(full_events, field)[rows]
            )
        np.testing.assert_allclose(events.energy, raw.energy[rows], rtol=2e-15)
        assert events.mission == raw.mission and events.instr == raw.instr
        assert events.mjdref == raw.mjdref and events.dt == raw.dt
        assert events.timesys == raw.timesys and events.timeref == raw.timeref
    assert sha256(path.read_bytes()).hexdigest() == digest


def test_declared_ogip_partial_generic_selection_keeps_existing_mission_reader():
    raw = reference_events()
    state = StateManager()
    with OBSERVATION.open("rb") as stream:
        source = GrantedReadFile(OBSERVATION, stream, OBSERVATION.stat().st_size)
        response = DataService(state).load_event_list_by_event_count(
            str(OBSERVATION),
            "legacy",
            start_index=123,
            count=478,
            fmt="fits",
            _file_source=source,
        )
    assert response["success"], response["message"]
    events = state.get_event_data("legacy")
    for field in ("time", "energy", "pi", "detector_id"):
        np.testing.assert_array_equal(
            getattr(events, field), getattr(raw, field)[123:601]
        )
    np.testing.assert_array_equal(events.gti, raw.gti)
    assert events.mission == raw.mission and events.instr == raw.instr


def _measured_nanoseconds(values):
    return np.array(
        [round(Fraction(float(value)) * 10**9) for value in values], dtype=np.int64
    )


def test_generic_integer_nanosecond_clock_matches_full_and_partial_ingestion(
    tmp_path, grant_session
):
    grant_session.submit(_integer_ns, tmp_path).result(timeout=60)


def _integer_ns(root):
    raw = reference_events()
    ticks = _measured_nanoseconds(raw.time)
    assert ticks.min() > 2**53
    physical = ticks.astype(np.longdouble) / 10**9
    table = Table(
        {
            "TIME": ticks,
            "ENERGY": raw.energy,
            "PI": raw.pi,
            "DETECTOR_ID": raw.detector_id,
        }
    )
    table["TIME"].unit = "ns"
    table["ENERGY"].unit = "keV"
    table.meta.update(
        TELESCOP=raw.mission,
        INSTRUME=raw.instr,
        TIMESYS=raw.timesys,
        TIMEREF=raw.timeref,
        MJDREF=float(raw.mjdref),
        TIMEDEL=float(raw.dt),
        TIMEUNIT="s",
    )
    path = root / "m82-nanosecond-ticks.fits"
    fits.HDUList([fits.PrimaryHDU(), fits.BinTableHDU(table)]).writeto(
        path, checksum=True
    )
    state = StateManager()
    full = _load(state, path, "full")
    assert full["success"], full["message"]
    observed = state.get_event_data("full")
    np.testing.assert_array_equal(observed.time, physical)
    service = DataService(state)
    opts = dict(fmt="fits", file_grant=grant(path, "read"))
    first, last = 123, 601
    by_rows = service.load_event_list_by_event_count(
        str(path), "rows", start_index=first, count=last - first, **opts
    )
    start, stop = float(physical[first]), float(physical[last])
    by_time = service.load_event_list_by_time_range(
        str(path),
        "time",
        start_time=start,
        end_time=stop,
        time_origin="absolute",
        **opts,
    )
    for result, name, indices in (
        (by_rows, "rows", slice(first, last)),
        (
            by_time,
            "time",
            (physical >= np.longdouble(start)) & (physical < np.longdouble(stop)),
        ),
    ):
        assert result["success"], result["message"]
        events = state.get_event_data(name)
        np.testing.assert_array_equal(events.time, physical[indices])
        np.testing.assert_array_equal(events.energy, raw.energy[indices])
        np.testing.assert_array_equal(events.pi, raw.pi[indices])
        np.testing.assert_array_equal(events.detector_id, raw.detector_id[indices])
        assert events.mjdref == float(raw.mjdref) and events.dt == raw.dt


def test_event_table_nanosecond_metadata_uses_same_precise_time_units():
    raw = reference_events()
    ticks = _measured_nanoseconds(raw.time)
    boundaries = _measured_nanoseconds(raw.gti.ravel()).reshape(raw.gti.shape)
    table = Table({"time": ticks, "energy": raw.energy})
    table["time"].unit = "ns"
    table["energy"].unit = "keV"
    resolution = float(raw.dt) * 10**9
    table.meta.update(
        gti=boundaries,
        gti_time_unit="ns",
        dt=resolution,
        dt_unit="ns",
        mjdref=float(raw.mjdref),
    )
    restored = EventTableReader.from_astropy_table(table)
    np.testing.assert_array_equal(restored.time, ticks.astype(np.longdouble) / 10**9)
    np.testing.assert_array_equal(
        restored.gti, boundaries.astype(np.longdouble) / 10**9
    )
    assert restored.dt == np.longdouble(resolution) / 10**9
