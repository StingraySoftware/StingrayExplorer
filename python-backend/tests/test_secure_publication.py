"""Contract tests for format-independent secure publication."""

from __future__ import annotations

import os
import time

import pytest

import services.secure_publication as publication_module
import services.utility_helpers as utility_helpers
from services.secure_publication import open_secure_publication
from services.utility_helpers import (
    FILE_GRANT_SECRET_ENV,
    FILE_GRANT_TTL_SECONDS,
    SECURE_DIR_FD_OPERATIONS_SUPPORTED,
    issue_file_grant,
)

TEST_SECRET = "secure-publication-test-secret-at-least-32-bytes"

requires_posix_publication = pytest.mark.skipif(
    os.name != "posix" or not SECURE_DIR_FD_OPERATIONS_SUPPORTED,
    reason="POSIX descriptor-relative publication primitives are required",
)


@pytest.fixture(autouse=True)
def file_grant_secret(monkeypatch):
    monkeypatch.setenv(FILE_GRANT_SECRET_ENV, TEST_SECRET)


def _write_grant(path) -> str:
    return issue_file_grant(str(path), access="write").grant


@requires_posix_publication
def test_posix_publication_contract_writes_reopens_and_publishes(tmp_path, monkeypatch):
    destination = tmp_path / "artifact.bin"
    real_fsync = os.fsync
    flushed_descriptors: list[int] = []

    def tracked_fsync(descriptor: int) -> None:
        flushed_descriptors.append(descriptor)
        real_fsync(descriptor)

    monkeypatch.setattr(publication_module.os, "fsync", tracked_fsync)

    with open_secure_publication(
        str(destination),
        _write_grant(destination),
    ) as publication:
        assert publication.path == destination.resolve()
        assert publication.filename == destination.name
        publication.revalidate("destination changed")
        publication.assert_destination_available()
        publication.reserve_staging(".bin")
        with publication.open_writer("wb", encoding=None) as stream:
            stream.write(b"scientifically verified bytes")
            with pytest.raises(RuntimeError, match="writer is already active"):
                with publication.open_writer("wb", encoding=None):
                    pass
        assert len(flushed_descriptors) == 1
        with publication.open_reader("rb", encoding=None) as stream:
            assert stream.read() == b"scientifically verified bytes"
            with pytest.raises(RuntimeError, match="reader is already active"):
                with publication.open_reader("rb", encoding=None):
                    pass
        assert publication.verified_size() == len(b"scientifically verified bytes")
        assert publication.publish() == []

    assert destination.read_bytes() == b"scientifically verified bytes"
    assert list(tmp_path.glob(".stingray-export-*")) == []


@requires_posix_publication
def test_posix_publication_writer_supports_seekable_read_write_stream(tmp_path):
    destination = tmp_path / "artifact.hdf5"

    with open_secure_publication(
        str(destination),
        _write_grant(destination),
    ) as publication:
        publication.reserve_staging(".hdf5")
        with publication.open_writer("w+b", encoding=None) as stream:
            assert stream.seekable() is True
            assert stream.readable() is True
            assert stream.writable() is True
            stream.write(b"HDF5-compatible stream")
            stream.seek(0)
            assert stream.read() == b"HDF5-compatible stream"
        with publication.open_reader("rb", encoding=None) as stream:
            assert stream.read() == b"HDF5-compatible stream"
        publication.verified_size()
        publication.publish()

    assert destination.read_bytes() == b"HDF5-compatible stream"


@requires_posix_publication
def test_posix_publication_uses_fixed_grant_admission_time(tmp_path, monkeypatch):
    destination = tmp_path / "long-running.bin"
    grant = _write_grant(destination)
    future_time = int(time.time()) + FILE_GRANT_TTL_SECONDS + 30

    with open_secure_publication(str(destination), grant) as publication:
        publication.reserve_staging(".bin")
        with publication.open_writer("wb", encoding=None) as stream:
            stream.write(b"long-running export")
        monkeypatch.setattr(utility_helpers.time, "time", lambda: future_time)
        with publication.open_reader("rb", encoding=None) as stream:
            assert stream.read() == b"long-running export"
        publication.verified_size()
        publication.publish()

    assert destination.read_bytes() == b"long-running export"


@requires_posix_publication
def test_posix_publication_rejects_grant_expired_before_admission(
    tmp_path, monkeypatch
):
    destination = tmp_path / "expired.bin"
    admission_time = int(time.time())
    monkeypatch.setattr(
        utility_helpers.time,
        "time",
        lambda: admission_time - FILE_GRANT_TTL_SECONDS - 1,
    )
    expired_grant = _write_grant(destination)
    monkeypatch.setattr(utility_helpers.time, "time", lambda: admission_time)

    with pytest.raises(PermissionError, match="expired"):
        with open_secure_publication(str(destination), expired_grant):
            pytest.fail("An expired grant must not be admitted")


@requires_posix_publication
def test_posix_publication_refuses_a_late_existing_target(tmp_path):
    destination = tmp_path / "artifact.bin"
    sentinel = b"user-owned target"

    with pytest.raises(FileExistsError, match="already exists"):
        with open_secure_publication(
            str(destination),
            _write_grant(destination),
        ) as publication:
            publication.assert_destination_available()
            publication.reserve_staging(".bin")
            with publication.open_writer("wb", encoding=None) as stream:
                stream.write(b"new bytes")
            with publication.open_reader("rb", encoding=None) as stream:
                assert stream.read() == b"new bytes"
            publication.verified_size()
            destination.write_bytes(sentinel)
            publication.publish()

    assert destination.read_bytes() == sentinel
    assert list(tmp_path.glob(".stingray-export-*")) == []


@requires_posix_publication
def test_posix_publication_cleans_owned_staging_after_writer_failure(tmp_path):
    destination = tmp_path / "artifact.bin"

    with pytest.raises(OSError, match="synthetic writer failure"):
        with open_secure_publication(
            str(destination),
            _write_grant(destination),
        ) as publication:
            publication.assert_destination_available()
            publication.reserve_staging(".bin")
            with publication.open_writer("wb", encoding=None) as stream:
                stream.write(b"partial private bytes")
                raise OSError("synthetic writer failure")

    assert not destination.exists()
    assert list(tmp_path.glob(".stingray-export-*")) == []


@requires_posix_publication
def test_posix_publication_enforces_verified_lifecycle(tmp_path):
    destination = tmp_path / "artifact.bin"

    with open_secure_publication(
        str(destination),
        _write_grant(destination),
    ) as publication:
        with pytest.raises(RuntimeError, match="has not completed verification"):
            publication.publish()

        publication.reserve_staging(".bin")
        with pytest.raises(RuntimeError, match="has not completed"):
            with publication.open_reader("rb", encoding=None):
                pass
        with pytest.raises(RuntimeError, match="has not completed verification"):
            publication.publish()

        with publication.open_writer("wb", encoding=None) as stream:
            stream.write(b"verified bytes")
        with publication.open_reader("rb", encoding=None) as stream:
            assert stream.read() == b"verified bytes"
        with pytest.raises(RuntimeError, match="reader already completed"):
            with publication.open_reader("rb", encoding=None):
                pass
        publication.verified_size()
        publication.publish()
        with pytest.raises(RuntimeError, match="already published"):
            publication.publish()

    assert destination.read_bytes() == b"verified bytes"


@requires_posix_publication
def test_posix_writer_stream_construction_closes_descriptor_once(tmp_path, monkeypatch):
    destination = tmp_path / "artifact.bin"

    with open_secure_publication(
        str(destination),
        _write_grant(destination),
    ) as publication:
        publication.reserve_staging(".bin")
        writer_descriptor = publication._writer_descriptor
        real_close = publication_module.os.close
        closed: list[int] = []

        def tracked_close(descriptor: int) -> None:
            closed.append(descriptor)
            real_close(descriptor)

        def fail_file_io(*_args, **_kwargs):
            raise OSError("synthetic stream construction failure")

        monkeypatch.setattr(publication_module.os, "close", tracked_close)
        monkeypatch.setattr(publication_module.io, "FileIO", fail_file_io)

        with pytest.raises(OSError, match="synthetic stream construction failure"):
            with publication.open_writer("wb", encoding=None):
                pass

        assert closed.count(writer_descriptor) == 1

    assert not destination.exists()


@requires_posix_publication
def test_posix_invalid_stream_modes_close_transferred_descriptors(
    tmp_path, monkeypatch
):
    writer_destination = tmp_path / "invalid-writer.bin"
    with open_secure_publication(
        str(writer_destination),
        _write_grant(writer_destination),
    ) as publication:
        publication.reserve_staging(".bin")
        writer_descriptor = publication._writer_descriptor
        real_close = publication_module.os.close
        closed: list[int] = []

        def tracked_close(descriptor: int) -> None:
            closed.append(descriptor)
            real_close(descriptor)

        monkeypatch.setattr(publication_module.os, "close", tracked_close)
        with pytest.raises(ValueError, match="Unsupported secure publication stream"):
            with publication.open_writer("invalid", encoding=None):
                pass
        assert closed.count(writer_descriptor) == 1

    reader_destination = tmp_path / "invalid-reader.bin"
    with open_secure_publication(
        str(reader_destination),
        _write_grant(reader_destination),
    ) as publication:
        publication.reserve_staging(".bin")
        with publication.open_writer("wb", encoding=None) as stream:
            stream.write(b"private bytes")
        closed.clear()
        opened: list[int] = []
        real_open = publication_module.os.open

        def tracked_open(*args, **kwargs):
            descriptor = real_open(*args, **kwargs)
            opened.append(descriptor)
            return descriptor

        monkeypatch.setattr(publication_module.os, "open", tracked_open)
        with pytest.raises(ValueError, match="Unsupported secure publication stream"):
            with publication.open_reader("invalid", encoding=None):
                pass
        assert opened
        assert closed.count(opened[-1]) == 1

    assert not writer_destination.exists()
    assert not reader_destination.exists()
    assert list(tmp_path.glob(".stingray-export-*")) == []


def test_secure_publication_fails_closed_without_a_platform_adapter(
    tmp_path, monkeypatch
):
    destination = tmp_path / "artifact.bin"
    monkeypatch.setattr(publication_module, "_platform_name", lambda: "unsupported")

    with pytest.raises(NotImplementedError, match="not supported"):
        with open_secure_publication(str(destination), "unused"):
            pytest.fail("An unsupported platform must not yield a publication")


def _interrupt_project_save(destination, checkpoint):
    """Stop a real writer without unwinding its context managers."""
    import sys

    import numpy as np
    from stingray import EventList
    from services.project_service import ProjectService
    from services.state_manager import StateManager

    state = StateManager()
    state.add_event_data("photons", EventList(time=np.arange(1024) + 0.125))
    grant = _write_grant(destination)

    def interrupt(frame, event, function):
        if (
            frame.f_code is publication_module.PosixSecurePublication.publish.__code__
            and function is os.link
            and event == checkpoint
        ):
            os._exit(73)

    sys.setprofile(interrupt)
    try:
        ProjectService(state_manager=state).save(str(destination), grant, {})
    finally:
        sys.setprofile(None)
    raise AssertionError("Atomic publication checkpoint was never reached")


@requires_posix_publication
@pytest.mark.parametrize("checkpoint", ["c_call", "c_return"], ids=["before", "after"])
def test_project_abrupt_exit_at_atomic_link(tmp_path, checkpoint):
    import multiprocessing

    import numpy as np
    from services.project_service import ProjectService
    from services.state_manager import StateManager

    destination = tmp_path / "session.srproj"
    child = multiprocessing.get_context("spawn").Process(
        target=_interrupt_project_save, args=(destination, checkpoint)
    )
    child.start()
    try:
        child.join(timeout=60)
        assert child.exitcode == 73
    finally:
        if child.is_alive():
            child.kill()
            child.join()
        child.close()

    staging, = tmp_path.glob(".stingray-export-*")
    assert staging.stat().st_mode & 0o077 == 0
    state = StateManager()
    service = ProjectService(state_manager=state)
    if checkpoint == "c_call":
        assert not destination.exists()
        # A retry must use its own private staging area.
        assert service.save(str(destination), _write_grant(destination), {})["success"]
        assert staging.is_dir()
    else:
        grant = issue_file_grant(str(destination), access="read").grant
        assert service.reopen(str(destination), grant)["success"]
        np.testing.assert_array_equal(
            state.get_event_data("photons").time, np.arange(1024) + 0.125
        )
        original = destination.read_bytes()
        assert not service.save(str(destination), _write_grant(destination), {})["success"]
        assert destination.read_bytes() == original


@requires_posix_publication
def test_project_save_reports_incomplete_cleanup_without_deleting_other_files(tmp_path):
    import sys

    from services.project_service import ProjectService
    from services.state_manager import StateManager

    destination = tmp_path / "session.srproj"
    service = ProjectService(state_manager=StateManager())

    def add_other_file(frame, event, function):
        if (
            frame.f_code is publication_module.PosixSecurePublication.publish.__code__
            and event == "c_return"
            and function is os.link
        ):
            staging, = tmp_path.glob(".stingray-export-*")
            (staging / "unrelated").write_bytes(b"keep")

    previous = sys.getprofile()
    sys.setprofile(add_other_file)
    try:
        receipt = service.save(str(destination), _write_grant(destination), {})
    finally:
        sys.setprofile(previous)
    staging, = tmp_path.glob(".stingray-export-*")
    assert (staging / "unrelated").read_bytes() == b"keep"
    assert receipt["success"] and destination.stat().st_size == receipt["data"]["bytes"]
    assert "private staging" in receipt["message"]
    assert receipt["data"]["warnings"][0] in receipt["message"]
