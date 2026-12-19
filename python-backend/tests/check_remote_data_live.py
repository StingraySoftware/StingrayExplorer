"""Opt-in real HEASARC remote ingest, resource ownership and cancellation checks.

Run explicitly: python -m tests.check_remote_data_live [general|direct|stream|
wrong-format|disconnect]. The production HTTPS client and file readers are
unchanged. All downloads are anonymous production spools and are discarded.
"""

import argparse
import asyncio
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time

from astropy.io import fits
import numpy as np
from stingray import EventList

from services import data_service as data_module
from services.data_service import DataService
from services.state_manager import StateManager
from tests.file_grants import rename_pinned
from tests.mission_channel_references import channel_reference
from tests.mission_rxte import OBSERVATION, checked_observation
from tests.mission_rxte_compressed import SMALL, REFERENCES, checked_channels
from tests.mission_session import _start_session, grant
from tests.test_mission_response import RESPONSE, checked_bounds


RXTE_URL = (
    "https://heasarc.gsfc.nasa.gov/FTP/xte/data/archive/AO12/P93087/93087-01-02-11/pca/"
    + SMALL.name
)
ORBIT_URL = "https://heasarc.gsfc.nasa.gov/FTP/nicer/data/obs/2019_12/2300020114/auxil/ni2300020114.orb.gz"
ORBIT_SHA = "b1d0f7c944d9df62372b1eb3c3cbea7375ab4200c6744eaacfc349e5bcb6e94d"


@contextmanager
def observing(callback):
    previous, previous_thread = sys.getprofile(), threading.getprofile()
    try:
        sys.setprofile(callback)
        threading.setprofile(callback)
        yield
    finally:
        sys.setprofile(previous)
        threading.setprofile(previous_thread)


def _spool_sha(stream):
    position = stream.tell()
    digest = sha256()
    stream.seek(0)
    while chunk := stream.read(1024 * 1024):
        digest.update(chunk)
    stream.seek(position)
    return digest.hexdigest()


def _observe_remote(digests, policies, caps, before_stream=None):
    client_init = data_module.RemoteSourceClient.__init__.__code__
    client_stream = data_module.RemoteSourceClient.stream.__wrapped__.__code__
    reader = DataService._load_remote_stream.__code__

    def observe(frame, event, result):
        if event != "call":
            return
        if frame.f_code is client_init:
            policies.append(frame.f_locals["policy"])
        elif frame.f_code is client_stream and not caps:
            caps.append(frame.f_locals["max_bytes"])
            if before_stream:
                before_stream()
        elif frame.f_code is reader:
            digests.append(_spool_sha(frame.f_locals["event_stream"]))

    return observe


def _assert_transport(digests, policies, caps, digest):
    assert digests == [digest], digests
    assert policies == [data_module.GENERAL_HTTPS_POLICY], policies
    assert caps == [data_module.REMOTE_EVENT_LIMIT], caps


def general_load(_directory):
    measured_local, measured_channels = checked_channels(SMALL)
    expected = EventList.read(str(SMALL), fmt="ogip")
    digests, policies, caps = [], [], []
    state = StateManager()
    supplied = RXTE_URL + "?qualification=public"
    with observing(_observe_remote(digests, policies, caps)):
        result = DataService(state).load_event_list_from_url(supplied, "events", fmt="ogip")
    assert result["success"], result
    _assert_transport(digests, policies, caps, REFERENCES[SMALL][0])
    loaded = state.get_event_data("events")
    assert len(loaded.time) == len(measured_local) == 7535
    np.testing.assert_array_equal(loaded.pi, measured_channels)
    np.testing.assert_array_equal(loaded.pi, expected.pi)
    np.testing.assert_array_equal(loaded.time, expected.time)
    assert supplied not in repr(result) and "qualification=public" not in repr(result)


def rmf_load(directory, streaming):
    from tests.mission_nustar import observation_path, reference_events

    archive = channel_reference("NUSTAR")
    source = observation_path("A")
    expected = reference_events("A")
    with fits.open(source, memmap=False) as hdus:
        det3 = hdus["EVENTS"].data["DET_ID"] == 3
    assert det3.sum() == 7282
    _, lower, upper = checked_bounds()
    checked_observation()
    selected = directory / "selected.rmf"
    original = directory / "original.rmf"
    shutil.copyfile(RESPONSE, selected)
    rmf_grant = grant(selected, "read")
    supplied = archive["url"]
    digests, policies, caps = [], [], []
    swapped = []

    def attempt_swap():
        changed = rename_pinned(selected, original)
        swapped.append(changed)
        if changed:
            shutil.copyfile(OBSERVATION, selected)

    state = StateManager()
    service = DataService(state)
    with observing(_observe_remote(digests, policies, caps, attempt_swap)):
        if streaming:
            async def collect():
                return [item async for item in service.load_event_list_from_url_stream(
                    supplied, "events", fmt="ogip", rmf_file=str(selected), rmf_grant=rmf_grant,
                )]
            events = asyncio.run(collect())
            result = events[-1]
            assert result["type"] == "complete", result
            assert any(row["type"] == "progress" for row in events)
            assert max(row["bytes_downloaded"] for row in events if row["type"] == "progress") == archive["compressed_size_bytes"]
        else:
            result = service.load_event_list_from_url(
                supplied, "events", fmt="ogip", rmf_file=str(selected), rmf_grant=rmf_grant,
            )
            assert result["success"], result
    assert swapped
    _assert_transport(digests, policies, caps, archive["sha256"])
    assert supplied not in repr(result)
    loaded = state.get_event_data("events")
    np.testing.assert_array_equal(loaded.pi, expected.pi)
    np.testing.assert_array_equal(loaded.time, expected.time)
    # The explicitly chosen historical response is FPMA DET3, not an
    # observation-specific calibration for other detector modules. Check
    # actual DET3 rows only for the scientific response mapping.
    oracle = ((lower.astype(float) + upper) / 2)[expected.pi[det3]]
    np.testing.assert_allclose(loaded.energy[det3], oracle, rtol=2e-15, atol=1e-14)


def wrong_format(_directory):
    supplied = ORBIT_URL + "?qualification=public"
    digests, policies, caps = [], [], []
    state = StateManager()
    with observing(_observe_remote(digests, policies, caps)):
        result = DataService(state).load_event_list_from_url(supplied, "events", fmt="hdf5")
    _assert_transport(digests, policies, caps, ORBIT_SHA)
    assert not result["success"] and result["error"] == "event_read_failed", result
    assert supplied not in repr(result) and "qualification=public" not in repr(result)
    assert not state.has_event_data("events")


def disconnect(directory):
    archive = channel_reference("SWIFT")
    rmf = directory / "selected.rmf"
    shutil.copyfile(RESPONSE, rmf)
    checked_bounds()
    state = StateManager()
    service = DataService(state)
    started, cancellation_seen, allow_exit = threading.Event(), threading.Event(), threading.Event()
    observed = {}

    def observe(frame, event, result):
        if event == "call" and frame.f_code is DataService._load_remote_stream.__code__:
            event_stream = frame.f_locals["event_stream"]
            rmf_source = frame.f_locals["rmf_source"]
            observed.update(event_stream=event_stream, rmf_source=rmf_source, sha=_spool_sha(event_stream))
            started.set()
            check = frame.f_locals["cancellation_check"]
            deadline = time.monotonic() + 30
            while not check():
                assert time.monotonic() < deadline
                time.sleep(0.005)
            observed["open_during_cancel"] = (not event_stream.closed, not rmf_source.stream.closed)
            cancellation_seen.set()
            assert allow_exit.wait(30)

    async def consume():
        async for _ in service.load_event_list_from_url_stream(archive["url"], "events", rmf_file=str(rmf), rmf_grant=grant(rmf, "read")):
            pass

    async def cancel_consumer():
        task = asyncio.create_task(consume())
        try:
            assert await asyncio.to_thread(started.wait, 60)
            task.cancel()
            assert await asyncio.to_thread(cancellation_seen.wait, 30)
            task.cancel()
            await asyncio.sleep(0)
            assert not observed["rmf_source"].stream.closed
            allow_exit.set()
            with_cancel = False
            try:
                await task
            except asyncio.CancelledError:
                with_cancel = True
            assert with_cancel
        finally:
            allow_exit.set()
            if not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

    with observing(observe):
        asyncio.run(cancel_consumer())
    assert observed["sha"] == archive["sha256"]
    assert observed["open_during_cancel"] == (True, True)
    assert observed["rmf_source"].stream.closed and observed["event_stream"].closed
    assert not state.has_event_data("events")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("general", "direct", "stream", "wrong-format", "disconnect"))
    options = parser.parse_args()
    _start_session()
    with tempfile.TemporaryDirectory(prefix="stingray-remote-data-") as temporary:
        path = Path(temporary)
        if options.mode == "general":
            general_load(path)
        elif options.mode in {"direct", "stream"}:
            rmf_load(path, streaming=options.mode == "stream")
        elif options.mode == "wrong-format":
            wrong_format(path)
        else:
            disconnect(path)
    print(f"Actual remote data {options.mode} qualification passed")


if __name__ == "__main__":
    main()
