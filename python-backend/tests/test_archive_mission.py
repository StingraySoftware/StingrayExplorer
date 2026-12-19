"""Exercise archive resource ownership offline with measured RXTE file bytes."""

import asyncio
from contextlib import ExitStack
from hashlib import sha256
import hmac
import os
import secrets
import sys
import threading
import time
from urllib.parse import urlsplit

import pytest
from pydantic import ValidationError

from routes.archive_routes import ListFilesRequest

from services.archive_service import (
    ARCHIVE_DOWNLOAD_COORDINATOR,
    MAX_AGGREGATE_ARCHIVE_DOWNLOAD_BYTES,
    MAX_ARCHIVE_DOWNLOAD_BYTES,
    MAX_CONCURRENT_ARCHIVE_DOWNLOADS,
    SUPPORTED_CATALOGS,
    ArchiveArtifactWriter,
    ArchiveService,
)
from services.remote_source import RemoteSourceCancelled, RemoteSourceClient
from services.secure_publication import open_secure_publication
from services.state_manager import StateManager
from services.utility_helpers import (
    FILE_GRANT_SECRET_ENV,
    FILE_GRANT_VERSION,
    FileGrantEligibilityError,
    _file_grant_message,
    _windows_file_grant_message,
    issue_file_grant,
)
from tests.mission_rxte import OBSERVATION, SHA256, checked_observation
from tests.mission_channel_references import channel_reference
from tests.mission_session import grant, grant_session as grant_session, run_async


# Actual RXTE XTEMASTER row and event products independently checked against
# the public AO12 directory by the live HEASARC qualification.
RXTE_ARCHIVE_OBSID = "93087-01-02-11"
RXTE_PROPOSAL = "93087"


@pytest.mark.parametrize("mission", ["XMM-Newton", "IXPE", "Swift", "Chandra", "NuSTAR"])
def test_real_mission_archive_event_products_are_classified(mission):
    filename = urlsplit(channel_reference(mission)["url"]).path.rsplit("/", 1)[-1]
    assert ArchiveService(StateManager())._classify_file_type(filename, mission) == "event"


def test_asca_archive_uses_catalog_sequence_number_and_screened_event_product():
    # Actual public sequence from the HEASARC ASCA archive guide and its
    # screened event file confirmed against the live directory.
    service = ArchiveService(StateManager())
    obsid = "60000000"
    assert SUPPORTED_CATALOGS["ASCA"]["obsid_column"] == "sequence_number"
    assert service._get_observation_directory_url("ASCA", obsid) == (
        "https://heasarc.gsfc.nasa.gov/FTP/asca/data/rev2/60000000/"
    )
    assert service._construct_download_urls("ASCA", obsid)["browse"].endswith("&sequence_number=60000000")
    assert service._classify_file_type("ad60000000g200170m.evt.gz", "ASCA") == "event"


def test_rxte_archive_uses_measured_catalog_cycle_and_classifies_event_products():
    actual = ListFilesRequest.model_validate({
        "mission": "RXTE", "obsid": RXTE_ARCHIVE_OBSID, "obs_time": "54478.52994",
        "obs_data": {"prnb": RXTE_PROPOSAL, "cycle": 12},
    })
    service = ArchiveService(StateManager())
    metadata = service._validate_archive_crawl_request(
        actual.mission, actual.obsid, actual.obs_time, actual.obs_data.model_dump(),
        actual.recursive, actual.max_depth,
    )
    archive = service._get_observation_directory_url(actual.mission, actual.obsid, actual.obs_time, metadata)
    expected = f"https://heasarc.gsfc.nasa.gov/FTP/xte/data/archive/AO12/P{RXTE_PROPOSAL}/{RXTE_ARCHIVE_OBSID}/"
    assert archive == expected
    # Older saved lookup data can still use the legacy proposal estimate.
    assert service._get_observation_directory_url(actual.mission, actual.obsid, actual.obs_time, {"prnb": RXTE_PROPOSAL}) == expected.replace("AO12", "AO11")
    for filename in ("SE7_1a654a70-1a654ad1.evt.gz", "SE7_1a654af0-1a654fbe.evt.gz"):
        assert service._classify_file_type(filename, "RXTE") == "event"


@pytest.mark.parametrize("cycle", [-1, 17, True, 12.5, "12", "../../AO12"])
def test_rxte_archive_cycle_is_strictly_bounded(cycle):
    metadata = {"prnb": RXTE_PROPOSAL, "cycle": cycle}
    with pytest.raises(ValidationError):
        ListFilesRequest.model_validate({"mission": "RXTE", "obsid": RXTE_ARCHIVE_OBSID, "obs_data": metadata})
    with pytest.raises(ValueError):
        ArchiveService._validate_archive_crawl_request("RXTE", RXTE_ARCHIVE_OBSID, None, metadata, True, 3)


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


def _write_grant_expiring_at(target, expiration):
    # Sign a native selection with a newly generated credential in the
    # disposable test session. This avoids replacing the system clock or
    # reading the session's previous credential.
    test_credential = secrets.token_hex(32)
    os.environ[FILE_GRANT_SECRET_ENV] = test_credential
    issued = issue_file_grant(str(target), access="write", secret=test_credential)
    version, _, first, second, _ = issued.grant.split(".")
    if version == FILE_GRANT_VERSION:
        message = _file_grant_message(
            access="write", expires_at=expiration, path=issued.path,
            device=int(first), inode=int(second),
        )
    else:
        message = _windows_file_grant_message(
            access="write", expires_at=expiration, path=issued.path,
            volume_serial=int(first, 16), file_id=bytes.fromhex(second),
        )
    digest = hmac.new(test_credential.encode(), message, sha256).hexdigest()
    return f"{version}.{expiration}.{first}.{second}.{digest}"


@pytest.mark.parametrize("case", [
    "malformed", "malformed_v2", "different_destination", "expired",
    "read_grant", "existing", "invalid_filename", "busy", "capacity",
])
def test_archive_refuses_before_staging_or_transport(grant_session, tmp_path, case):
    grant_session.submit(run_async, _refused_archive, tmp_path, case).result(timeout=60)


async def _refused_archive(directory, case):
    checked_observation()
    target = directory / OBSERVATION.name
    occupied = []
    error = "The save authorization is invalid or expired; choose the destination again"
    if case == "malformed":
        token = "malformed"
    elif case == "malformed_v2":
        token = "v2.1.2.3.bad"
    elif case == "different_destination":
        token = grant(directory / ("other-" + OBSERVATION.name), "write")
    elif case == "expired":
        token = _write_grant_expiring_at(target, int(time.time()) - 1)
    elif case == "read_grant":
        target.write_bytes(OBSERVATION.read_bytes())
        token = grant(target, "read")
    elif case == "existing":
        target.write_bytes(OBSERVATION.read_bytes())
        token = grant(target, "write")
        error = "A file already exists at the selected destination"
    elif case == "busy":
        token = grant(target, "write")
        occupied = [target]
        error = "A download is already using the selected destination"
    elif case == "capacity":
        assert MAX_CONCURRENT_ARCHIVE_DOWNLOADS == 2
        assert MAX_AGGREGATE_ARCHIVE_DOWNLOAD_BYTES == MAX_CONCURRENT_ARCHIVE_DOWNLOADS * MAX_ARCHIVE_DOWNLOAD_BYTES
        token = grant(target, "write")
        occupied = [directory / (f"active-{index}-" + OBSERVATION.name) for index in range(MAX_CONCURRENT_ARCHIVE_DOWNLOADS)]
        error = "Too many archive downloads are already active"
    else:
        target = directory / ("unsafe\n" + OBSERVATION.name)
        if os.name == "nt":
            with pytest.raises(FileGrantEligibilityError):
                grant(target, "write")
            token = grant(directory / OBSERVATION.name, "write")
        else:
            token = grant(target, "write")
        error = "The download could not be published safely"

    opened = []

    def observe(frame, event, _):
        if event == "call" and (
            frame.f_code is RemoteSourceClient.__init__.__code__
            or frame.f_code is ArchiveArtifactWriter.start.__code__
            or frame.f_code.co_name == "reserve_staging"
        ):
            opened.append(frame.f_code.co_name)

    # A local URI names the real RXTE observation. Archive source policy
    # additionally guarantees this test cannot create a network request if
    # a preceding authorization or exclusive-publication check regresses.
    service = ArchiveService(StateManager())
    # Pin genuine publication destinations and occupy the native global claims
    # for offline admission tests. The opt-in live HEASARC concurrency check
    # also holds these claims through actual paused remote transfers.
    with ExitStack() as owners:
        for path in occupied:
            publication = owners.enter_context(open_secure_publication(str(path), grant(path, "write")))
            key = sha256(os.fsencode(os.path.normcase(str(publication.path)))).digest()
            owners.enter_context(ARCHIVE_DOWNLOAD_COORDINATOR.claim(key))
        previous = sys.getprofile()
        try:
            sys.setprofile(observe)
            events = [event async for event in service.download_file_to_disk(
                OBSERVATION.as_uri(), str(target), token,
            )]
        finally:
            sys.setprofile(previous)
    assert events == [{"type": "error", "error": error}], events
    assert not opened, opened
    assert not any(t.name == "archive-artifact-writer" for t in threading.enumerate())
    if case in ("read_grant", "existing"):
        assert list(directory.iterdir()) == [target]
        assert sha256(target.read_bytes()).hexdigest() == SHA256
    else:
        assert not list(directory.iterdir())


def test_admitted_archive_can_publish_after_actual_grant_expiration(grant_session, tmp_path):
    grant_session.submit(run_async, _publish_after_expiration, tmp_path).result(timeout=60)


async def _publish_after_expiration(directory):
    checked_observation()
    target = directory / OBSERVATION.name
    raw = OBSERVATION.read_bytes()
    expiration = int(time.time()) + 3
    token = _write_grant_expiring_at(target, expiration)
    with open_secure_publication(str(target), token) as publication:
        publication.assert_destination_available()
        publication.reserve_staging(".download")
        writer = ArchiveArtifactWriter(publication)
        writer.start()
        try:
            await writer.write(raw, None)
            await writer.finish(None)
            while int(time.time()) <= expiration:
                await asyncio.sleep(.05)
            # The same authentic grant may no longer admit any new operation.
            with pytest.raises(PermissionError):
                with open_secure_publication(str(target), token):
                    pass
            # The already admitted native publication retains its pinned
            # identity and must finish verification and exclusive publication.
            await ArchiveService._run_download_verification(
                publication, len(raw), bytes.fromhex(SHA256), None,
            )
            assert not target.exists()
            assert publication.publish() == []
        finally:
            await writer.abort_and_join()
    assert int(time.time()) > expiration
    assert list(directory.iterdir()) == [target]
    assert sha256(target.read_bytes()).hexdigest() == SHA256
    assert not any(t.name == "archive-artifact-writer" for t in threading.enumerate())


@pytest.mark.parametrize("stage", ["writer", "verifier"])
def test_archive_cancellation_joins_real_descriptor_owner(grant_session, tmp_path, stage):
    grant_session.submit(run_async, _cancel_descriptor_owner, tmp_path, stage).result(timeout=60)


async def _cancel_descriptor_owner(directory, stage):
    checked_observation()
    target = directory / OBSERVATION.name
    raw = OBSERVATION.read_bytes()
    entered = threading.Event()
    release = threading.Event()
    completed_io = threading.Event()
    calls = []
    if stage == "writer":
        code = ArchiveArtifactWriter._run.__code__
        method = "write"
    else:
        code = ArchiveService._verify_download_artifact.__code__
        method = "read"

    def observe(frame, event, function):
        if frame.f_code is code and getattr(function, "__name__", None) == method:
            if event == "c_call":
                calls.append(method)
                entered.set()
                if not release.wait(5):
                    raise TimeoutError("The descriptor-owner check was not released")
            elif event == "c_return":
                completed_io.set()

    async def wait_for(event):
        async with asyncio.timeout(3):
            while not event.is_set():
                await asyncio.sleep(.01)

    with open_secure_publication(str(target), grant(target, "write")) as publication:
        publication.assert_destination_available()
        publication.reserve_staging(".download")
        if stage == "verifier":
            with publication.open_writer("wb", encoding=None) as writer:
                writer.write(raw)
        previous = threading.getprofile()
        try:
            # Pause the worker during its actual file operation, after the
            # native publication has exposed the owned staging descriptor.
            # No descriptor, stream or timing function is substituted.
            threading.setprofile(observe)
            if stage == "writer":
                writer = ArchiveArtifactWriter(publication)
                writer.start()
                try:
                    await writer.write(raw, None)
                    await wait_for(entered)
                    with pytest.raises(RemoteSourceCancelled):
                        await writer.finish(lambda: True)
                    join = asyncio.create_task(writer.abort_and_join())
                    await asyncio.sleep(0)
                    assert not join.done() and not target.exists()
                    release.set()
                    await asyncio.wait_for(join, timeout=3)
                    assert not any(t.name == "archive-artifact-writer" for t in threading.enumerate())
                finally:
                    release.set()
                    await writer.abort_and_join()
            else:
                cancelled = threading.Event()
                cancellation_observed = threading.Event()

                def check_cancelled():
                    if cancelled.is_set():
                        cancellation_observed.set()
                        return True
                    return False

                verification = asyncio.create_task(ArchiveService._run_download_verification(
                    publication, len(raw), bytes.fromhex(SHA256), check_cancelled,
                ))
                try:
                    await wait_for(entered)
                    requested_at = time.monotonic()
                    cancelled.set()
                    await wait_for(cancellation_observed)
                    assert not verification.done() and not target.exists()
                    release.set()
                    with pytest.raises(RemoteSourceCancelled):
                        await asyncio.wait_for(verification, timeout=3)
                    assert time.monotonic() - requested_at < 1
                finally:
                    release.set()
                    if not verification.done():
                        await asyncio.gather(verification, return_exceptions=True)
        finally:
            release.set()
            threading.setprofile(previous)
        assert completed_io.is_set() and calls == [method]
        assert not target.exists() and list(directory.iterdir())
    assert not list(directory.iterdir())
