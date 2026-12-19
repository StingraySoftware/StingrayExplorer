"""Real-Windows coverage for FILE_ID_INFO grants and NTFS publication."""

from __future__ import annotations

import ctypes
import os
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

import services.utility_helpers as utility_helpers
from services.secure_publication import open_secure_publication
from services.utility_helpers import (
    FILE_GRANT_MAX_FUTURE_SECONDS,
    FILE_GRANT_SECRET_ENV,
    FILE_GRANT_TTL_SECONDS,
    FileGrantEligibilityError,
    issue_file_grant,
    verify_file_grant,
)
from services.windows_secure_fs import (
    FILE_RENAME_INFORMATION_CLASS,
    WINDOWS_FILE_GRANT_VERSION,
    WindowsFileIdentity,
    WindowsNativeApi,
    _build_file_rename_information,
    _FILE_RENAME_INFORMATION,
    _FILE_RENAME_OPERATION,
    canonicalize_windows_path,
    pin_windows_path,
    validate_windows_path_text,
)

TEST_SECRET = "windows-secure-publication-test-secret-32-bytes"
WINDOWS_REQUIRED_ENV = "STINGRAY_REQUIRE_WINDOWS_SECURE_EXPORT"

requires_windows = pytest.mark.skipif(
    os.name != "nt",
    reason="Real Windows NTFS handles are required",
)


@pytest.fixture(autouse=True)
def file_grant_secret(monkeypatch):
    monkeypatch.setenv(FILE_GRANT_SECRET_ENV, TEST_SECRET)


def _write_grant(path: Path) -> str:
    return issue_file_grant(str(path), access="write").grant


def test_windows_ci_capability_gate_cannot_pass_via_skips(tmp_path):
    """The dedicated workflow sets the gate, making Windows capability required."""
    if os.environ.get(WINDOWS_REQUIRED_ENV) != "1":
        return
    assert os.name == "nt"
    assert WindowsNativeApi().kernel32 is not None
    issued = issue_file_grant(str(tmp_path / "capability.bin"), access="write")
    assert issued.grant.startswith(f"{WINDOWS_FILE_GRANT_VERSION}.")


def test_windows_path_canonicalizes_drive_case_and_separators():
    canonical = canonicalize_windows_path("c:/Science/Events.fits")
    assert str(canonical) == r"C:\Science\Events.fits"
    assert str(canonicalize_windows_path("d:/artifact.bin")) == r"D:\artifact.bin"
    assert str(canonicalize_windows_path("e:/")) == "E:\\"


def test_windows_native_rename_buffer_matches_file_rename_information_abi():
    pointer_size = ctypes.sizeof(ctypes.c_void_p)
    assert ctypes.sizeof(_FILE_RENAME_OPERATION) == 4
    assert _FILE_RENAME_INFORMATION.RootDirectory.offset == (
        8 if pointer_size == 8 else 4
    )
    assert _FILE_RENAME_INFORMATION.FileNameLength.offset == (
        16 if pointer_size == 8 else 8
    )
    assert _FILE_RENAME_INFORMATION.FileName.offset == (20 if pointer_size == 8 else 12)
    assert ctypes.sizeof(_FILE_RENAME_INFORMATION) == (24 if pointer_size == 8 else 16)

    parent_handle = 0x01020304 if pointer_size == 4 else 0x0102030405060708
    filename = "artifact.bin"
    encoded_name = filename.encode("utf-16-le")
    buffer, buffer_size = _build_file_rename_information(parent_handle, filename)
    raw = bytes(buffer)

    assert FILE_RENAME_INFORMATION_CLASS == 10
    assert buffer_size == ctypes.sizeof(_FILE_RENAME_INFORMATION) + len(encoded_name)
    assert raw[:4] == b"\0" * 4
    root_offset = _FILE_RENAME_INFORMATION.RootDirectory.offset
    assert int.from_bytes(raw[root_offset : root_offset + pointer_size], "little") == (
        parent_handle
    )
    length_offset = _FILE_RENAME_INFORMATION.FileNameLength.offset
    assert int.from_bytes(raw[length_offset : length_offset + 4], "little") == len(
        encoded_name
    )
    name_offset = _FILE_RENAME_INFORMATION.FileName.offset
    assert raw[name_offset : name_offset + len(encoded_name)] == encoded_name


def test_windows_native_rename_uses_nt_class_10_and_relative_parent_handle():
    captured: dict[str, object] = {}

    class FakeNtdll:
        def NtSetInformationFile(
            self,
            handle,
            io_status,
            buffer,
            buffer_size,
            information_class,
        ):
            captured["handle"] = handle.value
            captured["io_status"] = io_status
            captured["buffer"] = bytes(buffer)
            captured["buffer_size"] = buffer_size
            captured["information_class"] = information_class
            return 0

        def RtlNtStatusToDosError(self, status):
            raise AssertionError(
                f"Successful NT status was unexpectedly mapped: {status}"
            )

    api = object.__new__(WindowsNativeApi)
    api.ntdll = FakeNtdll()
    parent_handle = 0x1234
    filename = "artifact.bin"
    api.rename_no_replace(0x5678, parent_handle, filename)

    assert captured["handle"] == 0x5678
    assert captured["information_class"] == FILE_RENAME_INFORMATION_CLASS
    assert captured["buffer_size"] == len(captured["buffer"])
    raw = captured["buffer"]
    assert isinstance(raw, bytes)
    pointer_size = ctypes.sizeof(ctypes.c_void_p)
    root_offset = _FILE_RENAME_INFORMATION.RootDirectory.offset
    assert int.from_bytes(raw[root_offset : root_offset + pointer_size], "little") == (
        parent_handle
    )


@pytest.mark.parametrize(
    "unsafe_path, expected",
    [
        (r"\\server\share\events.fits", "UNC"),
        (r"\\?\C:\science\events.fits", "UNC"),
        (r"C:\science\events.fits:stream", "alternate data streams"),
        (r"C:\science\CON.fits", "reserved device"),
        (r"C:\science\COM1 .fits", "reserved device"),
        (r"C:\science\event.fits. ", "space or period"),
        (r"C:\science\..\event.fits", "dot components"),
    ],
)
def test_windows_path_policy_rejects_ambiguous_names(unsafe_path, expected):
    with pytest.raises(ValueError, match=expected):
        validate_windows_path_text(unsafe_path)


@requires_windows
def test_windows_drive_root_is_really_pinned(tmp_path):
    drive_root = Path(tmp_path.anchor)
    with pin_windows_path(drive_root, directory=True) as pinned:
        assert pinned.path == drive_root
        assert pinned.directory is True
        assert len(pinned.identity.file_id) == 16


@requires_windows
def test_windows_v3_grant_rejects_malformed_and_future_tokens(tmp_path, monkeypatch):
    selected = tmp_path / "events.fits"
    selected.write_bytes(b"events")
    issued = issue_file_grant(str(selected), access="read")
    malformed = [
        issued.grant.replace("v3.", "v2.", 1),
        "v3.123.bad.00000000000000000000000000000000." + "0" * 64,
        "v3.123.0000000000000000." + "f" * 31 + "." + "0" * 64,
    ]
    for token in malformed:
        with pytest.raises(PermissionError):
            verify_file_grant(str(selected), token, access="read", must_exist=True)

    now = int(time.time())
    monkeypatch.setattr("services.utility_helpers.time.time", lambda: now)
    future = issue_file_grant(str(selected), access="read")
    monkeypatch.setattr(
        "services.utility_helpers.time.time",
        lambda: now - FILE_GRANT_MAX_FUTURE_SECONDS,
    )
    with pytest.raises(PermissionError, match="expiry is invalid"):
        verify_file_grant(str(selected), future.grant, access="read", must_exist=True)


@requires_windows
def test_windows_publication_is_seekable_verified_and_handle_clean(
    tmp_path, monkeypatch
):
    parent = tmp_path / "selected-parent"
    parent.mkdir()
    destination = parent / "artifact.hdf5"
    moved_parent = tmp_path / "moved-parent"

    with open_secure_publication(
        str(destination),
        _write_grant(destination),
    ) as publication:
        future_time = int(time.time()) + FILE_GRANT_TTL_SECONDS + 30
        reservation = publication._reservation
        real_private_descriptor = reservation.api.private_security_descriptor
        real_flush = reservation.api.flush
        private_descriptors: list[object] = []
        flushed_handles: list[int] = []

        @contextmanager
        def tracked_private_descriptor():
            with real_private_descriptor() as descriptor:
                private_descriptors.append(descriptor)
                yield descriptor

        def tracked_flush(handle):
            flushed_handles.append(handle)
            real_flush(handle)

        monkeypatch.setattr(
            reservation.api,
            "private_security_descriptor",
            tracked_private_descriptor,
        )
        monkeypatch.setattr(reservation.api, "flush", tracked_flush)
        publication.assert_destination_available()
        publication.reserve_staging(".hdf5")
        with pytest.raises(OSError):
            parent.rename(moved_parent)
        with publication.open_writer("w+b", encoding=None) as stream:
            assert stream.seekable() and stream.readable() and stream.writable()
            stream.write(b"verified HDF5-compatible bytes")
            stream.seek(0)
            assert stream.read() == b"verified HDF5-compatible bytes"
            with pytest.raises(RuntimeError, match="writer is already active"):
                with publication.open_writer("w+b", encoding=None):
                    pass
        monkeypatch.setattr(utility_helpers.time, "time", lambda: future_time)
        with publication.open_reader("rb", encoding=None) as stream:
            assert stream.read() == b"verified HDF5-compatible bytes"
            with pytest.raises(RuntimeError, match="reader is already active"):
                with publication.open_reader("rb", encoding=None):
                    pass
        assert publication.verified_size() == len(b"verified HDF5-compatible bytes")
        assert publication.publish() == []

    assert len(private_descriptors) == 1
    assert len(flushed_handles) == 1
    assert destination.read_bytes() == b"verified HDF5-compatible bytes"
    assert list(parent.glob(".stingray-export-*")) == []
    parent.rename(moved_parent)
    moved_parent.rename(parent)


@requires_windows
def test_windows_publication_rejects_grant_expired_before_admission(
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
            pytest.fail("An expired Windows grant must not be admitted")


@requires_windows
def test_windows_publication_checks_final_reopen_identity(tmp_path, monkeypatch):
    destination = tmp_path / "artifact.bin"

    with pytest.raises(PermissionError, match="changed during publication"):
        with open_secure_publication(
            str(destination),
            _write_grant(destination),
        ) as publication:
            publication.reserve_staging(".bin")
            with publication.open_writer("wb", encoding=None) as stream:
                stream.write(b"published bytes")
            with publication.open_reader("rb", encoding=None) as stream:
                assert stream.read() == b"published bytes"
            publication.verified_size()

            reservation = publication._reservation
            real_identity = reservation.api.identity

            def mismatched_final_identity(handle):
                identity = real_identity(handle)
                if handle != reservation.artifact_handle:
                    return WindowsFileIdentity(
                        volume_serial=identity.volume_serial,
                        file_id=b"\xff" * 16,
                    )
                return identity

            monkeypatch.setattr(reservation.api, "identity", mismatched_final_identity)
            publication.publish()

    # Rename already occurred before the final reopen check. Failures never
    # trigger a destructive retry against the published destination.
    assert destination.read_bytes() == b"published bytes"
    assert list(tmp_path.glob(".stingray-export-*")) == []


@requires_windows
def test_windows_grants_reject_junction_prefixes(tmp_path):
    real_parent = tmp_path / "real-parent"
    real_parent.mkdir()
    junction = tmp_path / "junction-parent"
    result = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junction), str(real_parent)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout

    with pytest.raises(FileGrantEligibilityError, match="reparse points"):
        issue_file_grant(str(junction / "artifact.bin"), access="write")
