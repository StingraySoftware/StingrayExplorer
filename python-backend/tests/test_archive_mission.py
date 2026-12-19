"""Exercise archive resource ownership offline with measured RXTE file bytes."""

import asyncio
from hashlib import sha256
import sys
import threading

import pytest

from services.archive_service import ArchiveArtifactWriter, ArchiveService
from services.remote_source import RemoteSourceCancelled
from services.secure_publication import open_secure_publication
from services.state_manager import StateManager
from tests.mission_rxte import OBSERVATION, SHA256, checked_observation
from tests.mission_session import grant, grant_session as grant_session, run_async


def test_pre_cancelled_download_does_not_stage_or_start_writer(grant_session, tmp_path):
    grant_session.submit(run_async, _cancelled_download, tmp_path).result(timeout=60)


async def _cancelled_download(directory):
    checked_observation()
    target = directory / OBSERVATION.name
    service = ArchiveService(StateManager())
    cancel = asyncio.Event()
    cancel.set()
    opened = []

    def observe(frame, event, _):
        if event == "call" and frame.f_code.co_name in {"reserve_staging", "start"}:
            if (
                frame.f_code.co_name == "reserve_staging"
                or frame.f_code is ArchiveArtifactWriter.start.__code__
            ):
                opened.append(frame.f_code.co_name)

    # A local file URI is forbidden by archive policy even if cancellation
    # regresses. The pre-cancelled call must end before transport or staging.
    download = service.download_file_to_disk(
        OBSERVATION.as_uri(), str(target), grant(target, "write"), cancel.is_set
    )
    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        events = [event async for event in download]
    finally:
        sys.setprofile(previous)
    assert events == [{"type": "error", "error": "Download cancelled"}]
    assert not list(directory.iterdir())
    assert not opened, opened


@pytest.mark.parametrize("stage", ["write", "verified", "published"])
def test_cancellation_keeps_only_committed_rxte_bytes(grant_session, tmp_path, stage):
    grant_session.submit(run_async, _publication, tmp_path, stage).result(timeout=60)


async def _publication(directory, stage):
    checked_observation()
    target = directory / OBSERVATION.name
    raw = OBSERVATION.read_bytes()
    cancelled = asyncio.Event()
    with open_secure_publication(str(target), grant(target, "write")) as publication:
        publication.assert_destination_available()
        publication.reserve_staging(".download")
        writer = ArchiveArtifactWriter(publication)
        writer.start()
        try:
            await writer.write(raw[:4096], cancelled.is_set)
            if stage == "write":
                cancelled.set()
                with pytest.raises(RemoteSourceCancelled):
                    await writer.write(raw[4096:], cancelled.is_set)
            else:
                await writer.write(raw[4096:], cancelled.is_set)
                await writer.finish(cancelled.is_set)
                await ArchiveService._run_download_verification(
                    publication, len(raw), bytes.fromhex(SHA256), cancelled.is_set
                )
                assert not target.exists()
                if stage == "published":
                    publication.publish()
                cancelled.set()
                with pytest.raises(RemoteSourceCancelled):
                    await ArchiveService._raise_if_download_cancelled(cancelled.is_set)
        finally:
            await writer.abort_and_join()
    assert not any(t.name == "archive-artifact-writer" for t in threading.enumerate())
    if stage == "published":
        assert list(directory.iterdir()) == [target]
        assert sha256(target.read_bytes()).hexdigest() == SHA256
        with open_secure_publication(str(target), grant(target, "write")) as retry:
            with pytest.raises(FileExistsError):
                retry.assert_destination_available()
        assert target.read_bytes() == raw
    else:
        assert not list(directory.iterdir())
