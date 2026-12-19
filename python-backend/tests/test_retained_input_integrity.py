"""Exercise the complete-read integrity gate with actual NICER observations."""

import gzip
import hashlib
import os
import shutil
import stat
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import psutil

from astropy.io import fits
import pytest

from services import data_service as data
from services.utility_helpers import GrantedReadFile
from tests.mission_nicer import OBSERVATION, SHA256, checked_observation


def _observed_copy(directory):
    checked_observation()
    path = directory / OBSERVATION.name
    shutil.copyfile(OBSERVATION, path)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == SHA256
    return path


def _digest_from_reference():
    with OBSERVATION.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256")


def test_repeat_read_matches_retained_nicer_bytes(tmp_path):
    path = _observed_copy(tmp_path)
    digest = _digest_from_reference()
    with path.open("rb") as stream:
        metadata = os.fstat(stream.fileno())
        data._verify_smb_retained_bytes(stream, path.stat().st_size, digest, metadata, None)
        assert stream.tell() == path.stat().st_size


def test_repeat_read_rejects_different_bytes_even_with_stable_identity(tmp_path):
    path = _observed_copy(tmp_path)
    digest = _digest_from_reference()
    # This file is a disposable copy of the actual observation. Change one
    # stored byte and hold the *new* metadata stable over the second read.
    # A stable descriptor alone must not qualify the earlier retained bytes.
    with path.open("r+b") as stream:
        original = stream.read(1)
        stream.seek(0)
        stream.write(bytes([original[0] ^ 1]))
    with path.open("rb") as stream:
        after = os.fstat(stream.fileno())
        with pytest.raises(OSError, match="Selected input changed"):
            data._verify_smb_retained_bytes(stream, path.stat().st_size, digest, after, None)


def test_repeat_read_preserves_cancellation(tmp_path):
    path = _observed_copy(tmp_path)
    calls = 0

    def cancelled():
        nonlocal calls
        calls += 1
        return calls >= 3

    with path.open("rb") as stream:
        metadata = os.fstat(stream.fileno())
        with pytest.raises(InterruptedError, match="cancelled"):
            data._verify_smb_retained_bytes(
                stream, path.stat().st_size, _digest_from_reference(), metadata, cancelled
            )
        assert 0 < stream.tell() < path.stat().st_size


@pytest.mark.parametrize("mutation", ["bytes", "mtime", "mode"])
def test_normal_pin_rejects_actual_observation_mutation(tmp_path, mutation):
    path = _observed_copy(tmp_path)
    original_mode = stat.S_IMODE(path.stat().st_mode)
    # Mutate only this disposable, checksum-verified mission file after the
    # real spool has read every byte and before the original identity gate.
    # Observe the actual generator return; do not replace any I/O function.
    changed = False

    def inspect(frame, event, result):
        nonlocal changed
        if (
            not changed
            and event == "return"
            and frame.f_code is data._bounded_input_spool.__wrapped__.__code__
        ):
            changed = True
            if mutation == "bytes":
                with path.open("r+b") as stream:
                    original = stream.read(1)
                    stream.seek(0)
                    stream.write(bytes([original[0] ^ 1]))
            if mutation == "mode":
                path.chmod(original_mode & ~0o222)
                return
            # Ensure non-SMB timestamp checks also reject on filesystems
            # with coarser timestamp resolution than the copied bytes.
            metadata = path.stat()
            os.utime(path, ns=(metadata.st_atime_ns, metadata.st_mtime_ns + 2_000_000_000))

    with path.open("rb") as stream:
        source = GrantedReadFile(path, stream, path.stat().st_size)
        previous = sys.getprofile()
        sys.setprofile(inspect)
        try:
            with pytest.raises(OSError, match="Selected input changed"):
                with data._spooled_copy(source, max_bytes=source.size_bytes):
                    pytest.fail("A changed input was accepted")
        finally:
            sys.setprofile(previous)
            if mutation == "mode":
                path.chmod(original_mode)
    assert changed


def test_local_pinned_read_preserves_observed_binary_bytes(tmp_path):
    path = _observed_copy(tmp_path)
    with path.open("rb") as stream:
        source = GrantedReadFile(path, stream, path.stat().st_size)
        with data._spooled_copy(source, max_bytes=source.size_bytes) as retained:
            assert hashlib.file_digest(retained, "sha256").hexdigest() == SHA256


def _is_smb_directory(directory):
    """Use actual mount metadata and device identity before creating a test file."""
    try:
        resolved = directory.resolve(strict=True)
        candidates = [mount for mount in psutil.disk_partitions(all=True)
                      if resolved.is_relative_to(Path(mount.mountpoint))]
        if not candidates or not resolved.is_dir():
            return False
        mount = max(candidates, key=lambda item: len(Path(item.mountpoint).parts))
        return mount.fstype == "smbfs" and resolved.stat().st_dev == Path(mount.mountpoint).stat().st_dev
    except (OSError, ValueError, psutil.Error):
        return False


@contextmanager
def _smb_test_directory(tmp_path):
    if _is_smb_directory(tmp_path):
        # Explicit callers may already have allocated an SMB pytest directory.
        yield tmp_path
        return
    mount = Path("/Volumes/data")
    parent = mount / "StingrayExplorer"
    if not mount.is_mount() or parent.is_symlink() or not _is_smb_directory(parent):
        pytest.skip("Requires an actual Darwin SMB test directory")
    # The standard local qualification suite keeps its ordinary temporary
    # files on SSD. Only these two genuine SMB cases use a unique owned NAS
    # directory, which the context manager removes even when the case fails.
    with TemporaryDirectory(prefix="stingray-native-smb-tests-", dir=parent) as directory:
        yield Path(directory)


@pytest.mark.skipif(sys.platform != "darwin", reason="Darwin SMB timestamp regression")
@pytest.mark.parametrize("mutate", [False, True])
def test_smb_forward_access_time_with_real_nicer_mapping(tmp_path, mutate):
    with _smb_test_directory(tmp_path) as directory:
        _exercise_smb_forward_access_time(directory, mutate)


def _exercise_smb_forward_access_time(tmp_path, mutate):
    # Concurrent read-only FITS mappings reproduce the real Darwin client
    # timestamp anomaly; the filesystem supplies all metadata.
    checked_observation()
    path = tmp_path / "observed.evt"
    with gzip.open(OBSERVATION, "rb") as compressed, path.open("xb") as output:
        shutil.copyfileobj(compressed, output)
    # The disposable file uses the SMB share's permissive mode so that its
    # first permission-cache refresh does not change the observed mode.
    path.chmod(0o777)
    with fits.open(path, memmap=True) as original, path.open("rb") as stream:
        reference_channel = int(original["EVENTS"].data["PI"][100])
        source = GrantedReadFile(path, stream, path.stat().st_size)
        before = os.fstat(stream.fileno())
        if not data._macos_smb_source(source, before):
            pytest.skip("Requires an actual Darwin SMB test directory")
        after = None

        def reopen_mapping(frame, event, result):
            nonlocal after
            if (
                after is None
                and event == "return"
                and frame.f_code is data._bounded_input_spool.__wrapped__.__code__
            ):
                if mutate:
                    # Corrupt one byte of this disposable FITS copy and
                    # restore its original mtime. A second read-only mapping
                    # then produces the same client timestamp anomaly.
                    with path.open("r+b") as changed:
                        changed.seek(-1, os.SEEK_END)
                        original_byte = changed.read(1)
                        changed.seek(-1, os.SEEK_END)
                        changed.write(bytes([original_byte[0] ^ 1]))
                        changed.flush()
                        os.fsync(changed.fileno())
                    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
                time.sleep(0.2)
                with fits.open(path, memmap=True) as reopened:
                    assert int(reopened["EVENTS"].data["PI"][100]) == reference_channel
                after = os.fstat(stream.fileno())

        previous = sys.getprofile()
        sys.setprofile(reopen_mapping)
        try:
            if mutate:
                with pytest.raises(OSError, match="Selected input changed"):
                    with data._spooled_copy(source, max_bytes=source.size_bytes):
                        pytest.fail("A changed input was accepted")
            else:
                with data._spooled_copy(source, max_bytes=source.size_bytes) as retained:
                    assert hashlib.file_digest(retained, "sha256").hexdigest() == (
                        "2b65f275f24f1b8f35726b88333ece2946f0141e5b72199495df934006575011"
                    )
        finally:
            sys.setprofile(previous)
        assert after is not None
        assert data._pinned_security_identity(before) == data._pinned_security_identity(after)
        assert data._smb_access_time_advanced(before, after)
