"""FITS snapshots must close before unlink, even with live science arrays."""

from contextlib import contextmanager
import gzip
import mmap
from pathlib import Path
import sys
import tempfile
import threading

import numpy as np
import psutil
import pytest

from services import data_service as data
from services.data_service import DataService
from services.state_manager import StateManager
from tests import mission_astrosat as crab
from tests import mission_nicer as nicer
from tests import mission_rxte as rxte
from tests.mission_session import grant, grant_session as grant_session


@contextmanager
def assert_released_snapshot():
    """Observe actual private reader handles at the deletion boundary."""
    snapshots = []
    open_at_cleanup = []

    def inspect(frame, event, result):
        if event == "return" and frame.f_code is data._scientific_reader_source.__wrapped__.__code__:
            if isinstance(result, str):
                snapshots.append(Path(result).resolve())
        if event == "call" and frame.f_code is tempfile.TemporaryDirectory.cleanup.__code__:
            target = Path(frame.f_locals["self"].name).resolve() / "events.evt"
            if target in snapshots:
                open_at_cleanup.append(any(
                    Path(item.path).resolve() == target for item in psutil.Process().open_files()
                ))

    previous = sys.getprofile()
    try:
        sys.setprofile(inspect)
        yield
    finally:
        sys.setprofile(previous)
    assert len(snapshots) == 1
    assert open_at_cleanup == [False], open_at_cleanup
    assert not snapshots[0].parent.exists()


def test_retained_fits_snapshot_preserves_binary_bytes_on_windows():
    rxte.checked_observation()
    compressed = rxte.OBSERVATION.read_bytes()
    assert b"\r\n" in compressed and len(set(compressed)) == 256
    for opener, original in (
        (open, compressed),
        (gzip.open, gzip.decompress(compressed)),
    ):
        assert b"\x1a" in original and b"\x00" in original
        with opener(rxte.OBSERVATION, "rb") as source:
            with data._scientific_reader_source(source, fmt="ogip") as path:
                assert Path(path).read_bytes() == original
            assert not Path(path).exists()


def _check_import_storage(kind, mode, extra, corrected_path=None):
    mission = rxte if kind == "rxte" else crab
    raw = rxte.reference_events() if kind == "rxte" else crab.crab_events()
    path = mission.OBSERVATION
    cancelled = threading.Event()
    if corrected_path is not None:
        path = corrected_path
        rxte.selected_clock(path, int(raw.time[0]), 0, "us")
    state = StateManager()
    service = DataService(state)
    inputs = dict(file_path=str(path), file_grant=grant(path, "read"), name="observed")
    if corrected_path is not None:
        inputs["_cancellation_check"] = cancelled.is_set
    if extra:
        inputs["additional_columns"] = [extra]
    snapshots = []
    open_at_cleanup = []

    # Observe the real context manager at its return and cleanup boundaries.
    # No reader, descriptor, cleanup operation or I/O method is replaced.
    def inspect(frame, event, result):
        if corrected_path is not None and event == "call" and frame.f_code is data.EventClock.apply.__code__:
            cancelled.set()
        if event == "return" and frame.f_code is data._scientific_reader_source.__wrapped__.__code__:
            if isinstance(result, str):
                snapshots.append(Path(result).resolve())
        if event == "call" and frame.f_code is tempfile.TemporaryDirectory.cleanup.__code__:
            target = Path(frame.f_locals["self"].name).resolve() / "events.evt"
            if target in snapshots:
                open_at_cleanup.append(any(
                    Path(item.path).resolve() == target for item in psutil.Process().open_files()
                ))

    reopened = []
    checking = kind == "rxte" and mode == "full" and extra is None and corrected_path is None
    if checking:
        # The hook lives only in this isolated grant worker. Once the pinned
        # input has been copied the reader must only open the private file.
        def audit(event, args):
            if checking and event == "open" and snapshots and args[0] == str(path):
                reopened.append(path)

        sys.addaudithook(audit)

    previous = sys.getprofile()
    try:
        sys.setprofile(inspect)
        if mode == "index":
            selected = slice(37, 128)
            response = service.load_event_list_by_event_count(start_index=37, count=91, **inputs)
        elif mode == "time":
            low, high = raw.time[[123, 601]]
            selected = (raw.time >= low) & (raw.time < high)
            response = service.load_event_list_by_time_range(start_time=low, end_time=high, **inputs)
        else:
            selected = slice(None)
            response = service.load_event_list(**inputs)
    finally:
        checking = False
        sys.setprofile(previous)
    assert not reopened
    assert len(snapshots) == 1 and not snapshots[0].parent.exists()
    assert "stingray-input-" not in repr(response)
    if corrected_path is not None:
        assert cancelled.is_set() and not response["success"]
        assert not state.has_event_data("observed")
        assert open_at_cleanup == [False], open_at_cleanup
        return
    assert response["success"], response
    if mode == "full":
        assert response["data"]["n_events"] == len(raw.time)
    stored = state.get_event_data("observed")
    if kind == "rxte":
        assert stored.mission == raw.mission == "xte"
        assert stored.mjdref == raw.mjdref
        assert stored.dt == raw.dt == 2**-20
        assert stored.timezero == raw.timezero == 2**-21
    for key in ("time", "energy", "pi", "detector_id"):
        actual = getattr(stored, key)
        reference = getattr(raw, key)
        if reference is None:
            assert actual is None
        else:
            np.testing.assert_array_equal(actual, reference[selected])
    if extra:
        from astropy.io import fits

        with fits.open(path) as hdus:
            np.testing.assert_array_equal(getattr(stored, extra.lower()), hdus[1].data[extra][selected])
    retained = []
    for key, column in vars(stored).items():
        while isinstance(column, np.ndarray):
            column = column.base
        if isinstance(column, mmap.mmap):
            retained.append(key)
    assert not retained, retained
    assert open_at_cleanup == [False], open_at_cleanup


@pytest.mark.parametrize("extension", ["XTE_SE", "EVENTS"])
def test_mission_reader_fallback_requires_a_unique_events_header(tmp_path, extension):
    from astropy.io import fits

    rxte.checked_observation()
    path = tmp_path / "m82.evt"
    with fits.open(rxte.OBSERVATION) as hdus:
        hdus[1].name = extension
        hdus.writeto(path, checksum=True)
    with fits.open(path) as hdus, pytest.raises(KeyError) as missing:
        hdus[0].header["TELESCOP"]
    check = data._mission_event_extension
    assert check(str(path), missing.value) == extension
    with fits.open(path, mode="update") as hdus:
        with pytest.raises(KeyError) as unrelated:
            hdus[0].header["TIME"]
        assert check(str(path), unrelated.value) is None
        hdus[0].header["TELESCOP"] = hdus[1].header["TELESCOP"]
    assert check(str(path), missing.value) is None
    # Appending an HDU resizes this disposable file. Astropy can invalidate
    # borrowed memory maps during that resize on Windows.
    with fits.open(path, mode="update", memmap=False) as hdus:
        del hdus[0].header["TELESCOP"]
        hdus.append(hdus[1].copy())
    assert check(str(path), missing.value) is None


def test_event_mission_in_extension_preserves_additional_columns(grant_session):
    grant_session.submit(_check_import_storage, "rxte", "full", "PHA").result()


def test_rxte_scan_and_import_share_the_centered_clock():
    from services.utility_helpers import GrantedReadFile

    raw = rxte.reference_events()
    path = rxte.OBSERVATION
    with path.open("rb") as stream:
        pinned = GrantedReadFile(path, stream, path.stat().st_size)
        with data._partial_event_source(pinned, "ogip", None) as snapshot:
            with data._partial_fits_reader(snapshot, data_kind="times") as reader:
                np.testing.assert_array_equal(data._fits_event_gtis(reader), raw.gti)
                chunks = data._fits_time_chunks(reader, len(raw.time), None, chunk_size=71)
                np.testing.assert_array_equal(np.concatenate(list(chunks)), raw.time)
    assert not Path(snapshot).exists()


@pytest.mark.parametrize("mode", ["full", "index", "time"])
def test_cancel_clock_correction_releases_snapshot(grant_session, tmp_path, mode):
    grant_session.submit(_check_import_storage, "rxte", mode, None, tmp_path / "m82.evt").result()


def test_gzip_ogip_load_is_preserved_without_reopening_selected_path(grant_session):
    grant_session.submit(_check_import_storage, "rxte", "full", None).result()


@pytest.mark.parametrize("kind,mode,extra", [
    ("rxte", "time", None), ("crab", "full", None),
    ("rxte", "full", "ANODEID"), ("crab", "full", "Layer"),
    ("rxte", "index", None), ("crab", "time", None),
])
def test_snapshot_is_released_before_cleanup(grant_session, kind, mode, extra):
    grant_session.submit(_check_import_storage, kind, mode, extra).result()


def _check_nicer_partial_column_lifetime(mode):
    times, channels, detectors, intervals = nicer.checked_observation()
    source = nicer.OBSERVATION
    copies = []
    state = StateManager()
    service = DataService(state)

    # Astropy preserves externally borrowed ColDefs by copying complete
    # fields in FITS_rec.__del__, even if the request selected few rows.
    # Observe the actual ndarray copy calls without replacing Astropy or
    # the scientific reader. The published data must still detach normally.
    def observe(frame, event, function):
        if (
            event == "c_call"
            and frame.f_code.co_name == "__del__"
            and Path(frame.f_code.co_filename).name == "fitsrec.py"
            and getattr(function, "__name__", None) == "copy"
        ):
            array = getattr(function, "__self__", None)
            if isinstance(array, np.ndarray) and array.ndim and len(array) == len(times):
                copies.append(str(frame.f_locals["col"].name))

    previous = sys.getprofile()
    sys.setprofile(observe)
    try:
        options = dict(file_grant=grant(source, "read"), additional_columns=["DET_ID"])
        if mode == "index":
            selected = slice(123, 254)
            result = service.load_event_list_by_event_count(
                str(source), "observed", start_index=123, count=131, **options
            )
            expected_gtis = intervals
        else:
            start, end = 187470884, 187470948
            selected = (times >= start) & (times < end)
            result = service.load_event_list_by_time_range(
                str(source), "observed", start_time=start, end_time=end,
                time_origin="absolute", **options,
            )
            expected_gtis = np.array([[start, end]])
    finally:
        sys.setprofile(previous)
    assert result["success"], result["message"]
    observed = state.get_event_data("observed")
    np.testing.assert_array_equal(observed.time, times[selected])
    np.testing.assert_array_equal(observed.pi, channels[selected])
    np.testing.assert_array_equal(observed.detector_id, detectors[selected])
    np.testing.assert_array_equal(observed.det_id, detectors[selected])
    np.testing.assert_array_equal(observed.gti, expected_gtis)
    assert not copies, copies


@pytest.mark.parametrize("mode", ["index", "time"])
def test_nicer_partial_close_does_not_copy_full_columns(grant_session, mode):
    grant_session.submit(_check_nicer_partial_column_lifetime, mode).result()
