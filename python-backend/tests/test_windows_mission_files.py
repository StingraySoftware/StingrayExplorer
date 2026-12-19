"""Exercise real grants and NTFS staging with measured RXTE and AstroSat inputs."""

import errno
import gzip
import os

import numpy as np
import pytest

from services.secure_publication import open_secure_publication
from services.utility_helpers import (
    issue_file_grant,
    open_verified_read_grant,
    verify_file_grant,
)
from services.windows_secure_fs import WINDOWS_FILE_GRANT_VERSION
from tests import mission_astrosat as crab
from tests import mission_rxte as rxte
from tests.mission_session import grant, grant_session as grant_session

pytestmark = pytest.mark.skipif(
    os.name != "nt", reason="Real Windows NTFS handles are required"
)


def _m82():
    rxte.checked_observation()
    return gzip.decompress(rxte.OBSERVATION.read_bytes())


def _crab():
    crab.checked_rows()
    return crab.OBSERVATION.read_bytes()


def _write_grant(path):
    return grant(path, "write")


def test_windows_v3_grant_pins_read_identity_and_closes_handles(
    tmp_path, grant_session
):
    grant_session.submit(
        _v3_grant_pins_read_identity_and_closes_handles, tmp_path
    ).result()


def _v3_grant_pins_read_identity_and_closes_handles(tmp_path):
    selected = tmp_path / "events.fits"
    selected.write_bytes(_m82())
    replacement = tmp_path / "replacement.fits"
    replacement.write_bytes(_crab())

    issued = issue_file_grant(str(selected), access="read")
    parts = issued.grant.split(".")
    assert parts[0] == WINDOWS_FILE_GRANT_VERSION
    assert len(parts[2]) == 16
    assert len(parts[3]) == 32
    assert (
        verify_file_grant(
            str(selected),
            issued.grant,
            access="read",
            must_exist=True,
        )
        == selected
    )
    adjacent = tmp_path / "adjacent.fits"
    adjacent.write_bytes(_m82())
    with pytest.raises(PermissionError, match="does not match"):
        verify_file_grant(str(adjacent), issued.grant, access="read", must_exist=True)
    with pytest.raises(PermissionError, match="does not match"):
        verify_file_grant(str(selected), issued.grant, access="write", must_exist=False)

    with open_verified_read_grant(str(selected), issued.grant) as granted:
        with pytest.raises(OSError):
            os.replace(replacement, selected)
        assert granted.stream.read() == _m82()
        assert granted.size_bytes == len(_m82())

    # All retained prefix/file handles are gone after the grant context.
    os.replace(replacement, selected)
    assert selected.read_bytes() == _crab()


def test_windows_v3_grants_reject_stale_file_and_parent_identities(
    tmp_path, grant_session
):
    grant_session.submit(
        _v3_grants_reject_stale_file_and_parent_identities, tmp_path
    ).result()


def _v3_grants_reject_stale_file_and_parent_identities(tmp_path):
    selected = tmp_path / "events.fits"
    selected.write_bytes(_m82())
    stale_read_grant = issue_file_grant(str(selected), access="read").grant
    replacement = tmp_path / "replacement.fits"
    replacement.write_bytes(_crab())
    os.replace(replacement, selected)
    with pytest.raises(PermissionError, match="identity changed"):
        verify_file_grant(
            str(selected), stale_read_grant, access="read", must_exist=True
        )

    parent = tmp_path / "selected-parent"
    parent.mkdir()
    destination = parent / "artifact.fits"
    stale_write_grant = issue_file_grant(str(destination), access="write").grant
    moved_parent = tmp_path / "original-parent"
    parent.rename(moved_parent)
    parent.mkdir()
    with pytest.raises(PermissionError, match="directory identity changed"):
        with open_secure_publication(str(destination), stale_write_grant):
            pytest.fail("A stale Windows parent identity must never be yielded")


def test_windows_publication_roundtrips_real_hdf5_file_object_driver(
    tmp_path, grant_session
):
    grant_session.submit(
        _publication_roundtrips_real_hdf5_file_object_driver, tmp_path
    ).result()


def _publication_roundtrips_real_hdf5_file_object_driver(tmp_path):
    import h5py

    destination = tmp_path / "real-science.hdf5"
    expected, energy, detector = crab.checked_rows()

    with open_secure_publication(
        str(destination),
        _write_grant(destination),
    ) as publication:
        publication.reserve_staging(".hdf5")
        with publication.open_writer("w+b", encoding=None) as stream:
            with h5py.File(stream, "w") as handle:
                handle.create_dataset("events/time", data=expected)
                handle.create_dataset("events/energy", data=energy)
                handle.create_dataset("events/detector", data=detector)
                handle.attrs["schema"] = "stingray-explorer.hdf5.v1"
        with publication.open_reader("rb", encoding=None) as stream:
            with h5py.File(stream, "r") as handle:
                np.testing.assert_array_equal(handle["events/time"][:], expected)
                np.testing.assert_array_equal(handle["events/energy"][:], energy)
                np.testing.assert_array_equal(handle["events/detector"][:], detector)
                assert handle.attrs["schema"] == "stingray-explorer.hdf5.v1"
        publication.verified_size()
        publication.publish()

    with h5py.File(destination, "r") as handle:
        np.testing.assert_array_equal(handle["events/time"][:], expected)
        np.testing.assert_array_equal(handle["events/energy"][:], energy)
        np.testing.assert_array_equal(handle["events/detector"][:], detector)


def test_windows_publication_enforces_verified_lifecycle_and_nonempty_output(
    tmp_path, grant_session
):
    grant_session.submit(
        _publication_enforces_verified_lifecycle_and_nonempty_output, tmp_path
    ).result()


def _publication_enforces_verified_lifecycle_and_nonempty_output(tmp_path):
    empty_destination = tmp_path / "empty.fits"
    with open_secure_publication(
        str(empty_destination),
        _write_grant(empty_destination),
    ) as publication:
        with pytest.raises(RuntimeError, match="has not completed verification"):
            publication.publish()
        publication.reserve_staging(".fits")
        with pytest.raises(RuntimeError, match="has not completed"):
            with publication.open_reader("rb", encoding=None):
                pass
        with publication.open_writer("wb", encoding=None):
            pass
        with publication.open_reader("rb", encoding=None) as stream:
            assert stream.read() == b""
        with pytest.raises(ValueError, match="empty"):
            publication.verified_size()

    assert not empty_destination.exists()
    assert list(tmp_path.glob(".stingray-export-*")) == []

    destination = tmp_path / "verified.fits"
    with open_secure_publication(
        str(destination),
        _write_grant(destination),
    ) as publication:
        publication.reserve_staging(".fits")
        with publication.open_writer("wb", encoding=None) as stream:
            stream.write(_m82())
        with publication.open_reader("rb", encoding=None) as stream:
            assert stream.read() == _m82()
        publication.verified_size()
        publication.publish()
        with pytest.raises(RuntimeError, match="already published"):
            publication.publish()


def test_windows_publication_refuses_late_target_race_without_replacement(
    tmp_path, grant_session
):
    grant_session.submit(
        _publication_refuses_late_target_race_without_replacement, tmp_path
    ).result()


def _publication_refuses_late_target_race_without_replacement(tmp_path):
    destination = tmp_path / "artifact.fits"
    sentinel = _crab()

    with pytest.raises(FileExistsError, match="already exists"):
        with open_secure_publication(
            str(destination),
            _write_grant(destination),
        ) as publication:
            publication.assert_destination_available()
            publication.reserve_staging(".fits")
            with publication.open_writer("wb", encoding=None) as stream:
                stream.write(_m82())
            with publication.open_reader("rb", encoding=None) as stream:
                assert stream.read() == _m82()
            publication.verified_size()
            destination.write_bytes(sentinel)
            publication.publish()

    assert destination.read_bytes() == sentinel
    assert list(tmp_path.glob(".stingray-export-*")) == []


def test_windows_publication_cleans_owned_handles_after_writer_failure(
    tmp_path, grant_session
):
    grant_session.submit(
        _publication_cleans_owned_handles_after_writer_failure, tmp_path
    ).result()


def _publication_cleans_owned_handles_after_writer_failure(tmp_path):
    parent = tmp_path / "selected-parent"
    parent.mkdir()
    destination = parent / "artifact.fits"

    with pytest.raises(OSError) as failure:
        with open_secure_publication(
            str(destination),
            _write_grant(destination),
        ) as publication:
            publication.reserve_staging(".fits")
            with publication.open_writer("wb", encoding=None) as stream:
                stream.write(_m82()[:2880])
                # A genuine filesystem error after the first FITS block.
                stream.seek(-1)

    assert failure.value.errno == errno.EINVAL

    assert not destination.exists()
    assert list(parent.glob(".stingray-export-*")) == []
    moved_parent = tmp_path / "moved-parent"
    parent.rename(moved_parent)


@pytest.mark.parametrize("invalid_phase", ["writer", "reader"])
def test_windows_invalid_stream_mode_closes_every_owned_handle(
    tmp_path, grant_session, invalid_phase
):
    grant_session.submit(
        _invalid_stream_mode_closes_every_owned_handle, tmp_path, invalid_phase
    ).result()


def _invalid_stream_mode_closes_every_owned_handle(tmp_path, invalid_phase):
    parent = tmp_path / f"{invalid_phase}-parent"
    parent.mkdir()
    destination = parent / "artifact.fits"

    with pytest.raises(ValueError, match="Unsupported secure publication stream"):
        with open_secure_publication(
            str(destination),
            _write_grant(destination),
        ) as publication:
            publication.reserve_staging(".fits")
            if invalid_phase == "reader":
                with publication.open_writer("wb", encoding=None) as stream:
                    stream.write(_m82())
                with publication.open_reader("invalid", encoding=None):
                    pass
            else:
                with publication.open_writer("invalid", encoding=None):
                    pass

    assert not destination.exists()
    assert list(parent.glob(".stingray-export-*")) == []
    parent.rename(tmp_path / f"moved-{invalid_phase}-parent")
