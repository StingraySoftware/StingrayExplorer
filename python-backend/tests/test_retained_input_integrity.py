"""Exercise the complete-read integrity gate with actual NICER observations."""

import hashlib
import os
import shutil
import stat
import sys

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
