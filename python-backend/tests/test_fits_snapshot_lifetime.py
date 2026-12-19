"""FITS snapshots must close before unlink, even with live science arrays."""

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
from tests import mission_rxte as rxte
from tests.mission_session import grant, grant_session as grant_session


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
        from tests.test_rxte_fits_clock import _selected_clock

        path = corrected_path
        _selected_clock(path, int(raw.time[0]), 0, "us")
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
