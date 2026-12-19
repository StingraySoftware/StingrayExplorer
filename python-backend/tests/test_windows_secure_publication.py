"""Real-Windows coverage for FILE_ID_INFO grants and NTFS publication."""

from __future__ import annotations

import ctypes
import gzip
import hashlib
import hmac
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

import pytest

from services.secure_publication import open_secure_publication
from services.utility_helpers import (
    FILE_GRANT_MAX_FUTURE_SECONDS,
    FILE_GRANT_SECRET_ENV,
    FileGrantEligibilityError,
    _windows_file_grant_message,
    issue_file_grant,
    verify_file_grant,
)
from services.windows_secure_fs import (
    FILE_RENAME_INFORMATION_CLASS,
    WINDOWS_FILE_GRANT_VERSION,
    WindowsNativeApi,
    _build_file_rename_information,
    _FILE_RENAME_INFORMATION,
    _FILE_RENAME_OPERATION,
    canonicalize_windows_path,
    pin_windows_path,
    validate_windows_path_text,
)
from tests import mission_astrosat as crab
from tests import mission_rxte as rxte
from tests.mission_session import grant, grant_session as grant_session

WINDOWS_REQUIRED_ENV = "STINGRAY_REQUIRE_WINDOWS_SECURE_EXPORT"

requires_windows = pytest.mark.skipif(
    os.name != "nt",
    reason="Real Windows NTFS handles are required",
)


def _measured_m82():
    rxte.checked_observation()
    return gzip.decompress(rxte.OBSERVATION.read_bytes())


def _grant_with_expiry(path: Path, access: str, expires_at: int) -> str:
    # Issue a real native grant in this disposable child session. Sign its
    # actual canonical path and NTFS identity with the requested test expiry.
    secret = secrets.token_hex(32)
    os.environ[FILE_GRANT_SECRET_ENV] = secret
    issued = issue_file_grant(str(path), access=access, secret=secret)
    version, _, volume, file_id, _ = issued.grant.split(".")
    assert version == WINDOWS_FILE_GRANT_VERSION
    message = _windows_file_grant_message(
        access=access,
        expires_at=expires_at,
        path=issued.path,
        volume_serial=int(volume, 16),
        file_id=bytes.fromhex(file_id),
    )
    digest = hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
    return f"{version}.{expires_at}.{volume}.{file_id}.{digest}"


def test_windows_ci_capability_gate_cannot_pass_via_skips(tmp_path, grant_session):
    """The dedicated workflow sets the gate, making Windows capability required."""
    if os.environ.get(WINDOWS_REQUIRED_ENV) != "1":
        return
    assert os.name == "nt"
    grant_session.submit(_require_native_grant_capability, tmp_path).result()


def _require_native_grant_capability(tmp_path):
    assert WindowsNativeApi().kernel32 is not None
    selected = tmp_path / "observed.fits"
    selected.write_bytes(_measured_m82())
    issued = issue_file_grant(str(selected), access="read")
    assert issued.grant.startswith(f"{WINDOWS_FILE_GRANT_VERSION}.")
    assert (
        verify_file_grant(str(selected), issued.grant, access="read", must_exist=True)
        == selected
    )
    destination = tmp_path / "capability.fits"
    issued = issue_file_grant(str(destination), access="write")
    assert issued.grant.startswith(f"{WINDOWS_FILE_GRANT_VERSION}.")
    assert (
        verify_file_grant(
            str(destination), issued.grant, access="write", must_exist=False
        )
        == destination
    )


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


@requires_windows
def test_windows_native_rename_uses_nt_class_10_and_relative_parent_handle(
    tmp_path, grant_session
):
    grant_session.submit(_native_rename, tmp_path).result()


def _native_rename(tmp_path):
    destination = tmp_path / "observed.fits"
    observed = _measured_m82()
    captured = []
    with open_secure_publication(
        str(destination), grant(destination, "write")
    ) as publication:
        publication.reserve_staging(".fits")
        with publication.open_writer("wb", encoding=None) as stream:
            stream.write(observed)
        with publication.open_reader("rb", encoding=None) as stream:
            assert stream.read() == observed
        publication.verified_size()
        reservation = publication._reservation
        parent_handle = reservation.parent.handle
        artifact_handle = reservation.artifact_handle
        artifact_identity = reservation.api.identity(artifact_handle)

        # Inspect the real kernel-call buffer and result after the native
        # rename returns. No native method or its return value is replaced.
        def observe(frame, event, result):
            if (
                frame.f_code is WindowsNativeApi.rename_no_replace.__code__
                and event == "return"
            ):
                local = frame.f_locals
                if "status" not in local:
                    return
                captured.append(
                    (
                        local["handle"],
                        local["parent_handle"],
                        local["filename"],
                        bytes(local["buffer"]),
                        local["buffer_size"],
                        local["status"],
                    )
                )

        previous = sys.getprofile()
        sys.setprofile(observe)
        try:
            assert publication.publish() == []
        finally:
            sys.setprofile(previous)

    assert len(captured) == 1
    handle, parent, filename, raw, buffer_size, status = captured[0]
    assert handle == artifact_handle and parent == parent_handle
    assert filename == destination.name
    assert buffer_size == len(raw) and status == 0
    assert FILE_RENAME_INFORMATION_CLASS == 10
    pointer_size = ctypes.sizeof(ctypes.c_void_p)
    root_offset = _FILE_RENAME_INFORMATION.RootDirectory.offset
    assert int.from_bytes(raw[root_offset : root_offset + pointer_size], "little") == (
        parent_handle
    )
    name_offset = _FILE_RENAME_INFORMATION.FileName.offset
    encoded_name = filename.encode("utf-16-le")
    assert raw[name_offset : name_offset + len(encoded_name)] == encoded_name
    with pin_windows_path(destination, directory=False) as pinned:
        assert pinned.identity == artifact_identity
    assert destination.read_bytes() == observed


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
def test_windows_v3_grant_rejects_malformed_and_future_tokens(tmp_path, grant_session):
    grant_session.submit(_malformed_and_future_tokens, tmp_path).result()


def _malformed_and_future_tokens(tmp_path):
    selected = tmp_path / "events.fits"
    selected.write_bytes(_measured_m82())
    issued = issue_file_grant(str(selected), access="read")
    malformed = [
        issued.grant.replace("v3.", "v2.", 1),
        "v3.123.bad.00000000000000000000000000000000." + "0" * 64,
        "v3.123.0000000000000000." + "f" * 31 + "." + "0" * 64,
    ]
    for token in malformed:
        with pytest.raises(PermissionError):
            verify_file_grant(str(selected), token, access="read", must_exist=True)

    future = _grant_with_expiry(
        selected, "read", int(time.time()) + FILE_GRANT_MAX_FUTURE_SECONDS + 60
    )
    with pytest.raises(PermissionError, match="expiry is invalid"):
        verify_file_grant(str(selected), future, access="read", must_exist=True)


@requires_windows
def test_windows_publication_is_seekable_verified_and_handle_clean(
    tmp_path, grant_session
):
    grant_session.submit(_seekable_verified_and_handle_clean, tmp_path).result()


def _seekable_verified_and_handle_clean(tmp_path):
    parent = tmp_path / "selected-parent"
    parent.mkdir()
    destination = parent / "artifact.fits"
    moved_parent = tmp_path / "moved-parent"
    observed = _measured_m82()
    expires_at = int(time.time()) + 15
    short_grant = _grant_with_expiry(destination, "write", expires_at)

    with open_secure_publication(
        str(destination),
        short_grant,
    ) as publication:
        reservation = publication._reservation
        private_descriptors: list[object] = []
        flushed_handles: list[int] = []

        def observe(frame, event, result):
            if frame.f_locals.get("self") is not reservation.api:
                return
            if (
                frame.f_code
                is WindowsNativeApi.private_security_descriptor.__wrapped__.__code__
                and event == "return"
                and result is not None
            ):
                private_descriptors.append(result)
            if frame.f_code is WindowsNativeApi.flush.__code__ and event == "call":
                flushed_handles.append(frame.f_locals["handle"])

        previous = sys.getprofile()
        sys.setprofile(observe)
        try:
            publication.assert_destination_available()
            publication.reserve_staging(".fits")
            artifact_handle = reservation.artifact_handle
            with pytest.raises(OSError):
                parent.rename(moved_parent)
            with publication.open_writer("w+b", encoding=None) as stream:
                assert stream.seekable() and stream.readable() and stream.writable()
                stream.write(observed)
                stream.seek(0)
                assert stream.read() == observed
                with pytest.raises(RuntimeError, match="writer is already active"):
                    with publication.open_writer("w+b", encoding=None):
                        pass
        finally:
            sys.setprofile(previous)

        # The publication retains its genuine admission while a new request
        # using this actual short-lived grant must now fail.
        time.sleep(max(0, expires_at + 1 - time.time()))
        with pytest.raises(PermissionError, match="expired"):
            verify_file_grant(
                str(destination), short_grant, access="write", must_exist=False
            )
        with publication.open_reader("rb", encoding=None) as stream:
            assert stream.read() == observed
            with pytest.raises(RuntimeError, match="reader is already active"):
                with publication.open_reader("rb", encoding=None):
                    pass
        assert publication.verified_size() == len(observed)
        assert publication.publish() == []

    assert len(private_descriptors) == 1
    assert flushed_handles == [artifact_handle]
    assert destination.read_bytes() == observed
    assert list(parent.glob(".stingray-export-*")) == []
    parent.rename(moved_parent)
    moved_parent.rename(parent)


@requires_windows
def test_windows_publication_rejects_grant_expired_before_admission(
    tmp_path, grant_session
):
    grant_session.submit(_expired_before_admission, tmp_path).result()


def _expired_before_admission(tmp_path):
    destination = tmp_path / "expired.fits"
    expired_grant = _grant_with_expiry(destination, "write", int(time.time()) - 1)

    with pytest.raises(PermissionError, match="expired"):
        with open_secure_publication(str(destination), expired_grant):
            pytest.fail("An expired Windows grant must not be admitted")
    assert not destination.exists()
    assert list(tmp_path.glob(".stingray-export-*")) == []


@requires_windows
def test_windows_publication_checks_final_reopen_identity(tmp_path, grant_session):
    grant_session.submit(_final_reopen_identity, tmp_path).result()


def _final_reopen_identity(tmp_path):
    destination = tmp_path / "artifact.fits"
    replacement = tmp_path / "replacement.fits"
    observed = _measured_m82()
    crab.checked_rows()
    alternate = crab.OBSERVATION.read_bytes()
    replacement.write_bytes(alternate)

    with open_secure_publication(
        str(destination), grant(destination, "write")
    ) as publication:
        publication.reserve_staging(".fits")
        with publication.open_writer("wb", encoding=None) as stream:
            stream.write(observed)
        with publication.open_reader("rb", encoding=None) as stream:
            assert stream.read() == observed
        publication.verified_size()

        reservation = publication._reservation
        expected_identity = reservation.api.identity(reservation.artifact_handle)
        reopened = []
        identities = []
        replacement_errors = []

        # Try a real competing rename after publication's namespace change.
        # The retained native handle must block the replacement while the final
        # path is reopened and its measured artifact identity is checked.
        def observe(frame, event, result):
            local = frame.f_locals
            if local.get("self") is not reservation.api or event != "return":
                return
            if (
                frame.f_code is WindowsNativeApi.rename_no_replace.__code__
                and local.get("status") == 0
            ):
                try:
                    os.replace(replacement, destination)
                except OSError as error:
                    replacement_errors.append(error)
            if (
                frame.f_code is WindowsNativeApi.open_relative.__code__
                and local["name"] == destination.name
                and local["share_delete"]
            ):
                reopened.append(result)
            if (
                frame.f_code is WindowsNativeApi.identity.__code__
                and local["handle"] in reopened
            ):
                identities.append(result)

        previous = sys.getprofile()
        sys.setprofile(observe)
        try:
            assert publication.publish() == []
        finally:
            sys.setprofile(previous)

    assert len(replacement_errors) == 1
    assert replacement_errors[0].winerror in {5, 32}
    assert len(reopened) == 1 and identities == [expected_identity]
    with pin_windows_path(destination, directory=False) as pinned:
        assert pinned.identity == expected_identity
    assert destination.read_bytes() == observed
    assert replacement.read_bytes() == alternate
    assert list(tmp_path.glob(".stingray-export-*")) == []


@requires_windows
def test_windows_grants_reject_junction_prefixes(tmp_path, grant_session):
    grant_session.submit(_junction_prefixes, tmp_path).result()


def _junction_prefixes(tmp_path):
    real_parent = tmp_path / "real-parent"
    real_parent.mkdir()
    selected = real_parent / "observed.fits"
    selected.write_bytes(_measured_m82())
    junction = tmp_path / "junction-parent"
    result = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junction), str(real_parent)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout

    try:
        with pytest.raises(FileGrantEligibilityError, match="reparse points"):
            issue_file_grant(str(junction / "artifact.fits"), access="write")
        with pytest.raises(FileGrantEligibilityError, match="reparse points"):
            issue_file_grant(str(junction / selected.name), access="read")
    finally:
        junction.rmdir()
