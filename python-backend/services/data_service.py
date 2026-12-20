"""
Data service for EventList operations.

Handles loading, saving, and managing event lists.
Includes lazy loading support for large files.
"""

import asyncio
import gc
import gzip
import hashlib
import os
import re
import sys
import tempfile
import threading
import time
import warnings
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import (
    Any,
    AsyncGenerator,
    BinaryIO,
    Callable,
    Dict,
    Generator,
    List,
    Optional,
)

from copy import deepcopy

import numpy as np
import psutil
from astropy import units as u
from astropy.io import fits
from stingray import EventList
from stingray.gti import cross_two_gtis
from stingray.io import FITSTimeseriesReader

try:
    import h5py
except ImportError:  # Optional format support must not prevent app startup.
    h5py = None

from models.event_formats import (
    TimeOrigin,
    require_time_origin,
    require_batch_input_formats,
    require_input_event_format,
    shared_batch_formats,
)

from models.event_selection import EventSelection

from .base_service import BaseService
from .event_gti_clock import (
    EventClock, gti_factors, gti_seconds, read_event_timing, same_time_reference,
)
from .event_selection import selection_mask
from .event_tables import EventTableError, EventTableReader
from .fits_nulls import check_gti_boundaries, missing_codes
from .generic_event_fits import GenericEventTable, read_generic_events
from .event_calibration import (
    IncompatibleResponse, calibration_status, channel_range, check_response_identity, mark_import,
)
from .pulsar_clock import clock_warnings
from .scientific_compatibility import event_read_options, stored_gti
from .remote_source import (
    GENERAL_HTTPS_POLICY,
    RemoteSourceCancelled,
    RemoteSourceClient,
    RemoteSourceError,
)
from .utility_helpers import (
    MAX_FITS_INSPECT_BYTES,
    MAX_RMF_BYTES,
    GrantedReadFile,
    open_verified_read_grant,
    operation_provenance,
    validate_derived_name,
)


SPOOL_MEMORY_LIMIT = 64 * 1024**2
REMOTE_EVENT_LIMIT = MAX_FITS_INSPECT_BYTES
COPY_CHUNK_SIZE = 1024 * 1024
MAX_PUBLIC_SCIENTIFIC_WARNINGS = 32
MAX_PUBLIC_WARNING_CHARS = 4096
_PRIVATE_LOCATOR = re.compile(
    r"(?:[A-Za-z][A-Za-z0-9+.-]*://|stingray-input-|"
    r"(?:^|[\s'\"(<])(?:/[^\s'\"<>]+|[A-Za-z]:[\\/]|\\\\))"
)


def _to_python_float(val):
    """Convert numpy numeric types to Python float for JSON serialization."""
    if val is None:
        return None
    try:
        # Handle numpy scalars (including longdouble/float128)
        return float(val)
    except (TypeError, ValueError):
        return None


def _to_python_float_list(arr):
    """Convert numpy array to list of Python floats for JSON serialization."""
    if arr is None:
        return None
    try:
        # Convert each element explicitly to handle longdouble
        return [float(x) for x in arr]
    except (TypeError, ValueError):
        return arr.tolist() if hasattr(arr, "tolist") else list(arr)


def _channel_bounds(values, cast, selection=None):
    bounds = channel_range(values, selection)
    if bounds is None or not np.isfinite(bounds).all():
        return None
    return [cast(bound) for bound in bounds]


def _channel_preview(values, limit, cast):
    if values is None:
        return None
    sample = values[:limit]
    missing = np.ma.getmaskarray(sample) | ~np.isfinite(np.asarray(sample))
    return [
        None if hidden else cast(value)
        for value, hidden in zip(np.asarray(sample), missing, strict=True)
    ]


def _detector_coverage(detectors, selection):
    """Keep the original inventory distinct from detectors in selected rows."""
    if detectors is None:
        return None, None
    available, kept = set(), set()
    for first in range(0, len(detectors), 65536):
        block = slice(first, first + 65536)
        channels = detectors[block]
        values = np.asarray(channels)
        selected = selection[block]
        if np.ma.is_masked(channels):
            valid = ~np.ma.getmaskarray(channels)
            values, selected = values[valid], selected[valid]
        ids = np.unique(values).tolist()
        available.update(ids)
        if selected.any():
            if len(ids) > 1 and not selected.all():
                ids = np.unique(values[selected]).tolist()
            kept.update(ids)
    return sorted(map(int, available)), sorted(map(int, kept))


def _safe_scientific_warning(captured_warning: Any) -> str | None:
    """Keep useful bounded warnings while dropping locator-bearing details."""
    if issubclass(captured_warning.category, ResourceWarning):
        return None
    text = str(captured_warning.message)[:MAX_PUBLIC_WARNING_CHARS]
    if _PRIVATE_LOCATOR.search(text):
        return f"{captured_warning.category.__name__} details were omitted"
    return text


@contextmanager
def _open_granted_source(
    file_path: str,
    file_grant: str | None,
    pinned_source: GrantedReadFile | None,
) -> Generator[GrantedReadFile, None, None]:
    """Yield an already pinned source or verify and pin a native grant now."""
    if pinned_source is not None:
        yield pinned_source
        return
    if not file_grant:
        raise PermissionError("A native read grant is required for the selected file")
    source_context = open_verified_read_grant(file_path, file_grant)
    try:
        source = source_context.__enter__()
    except Exception:
        # Native open failures can contain the selected pathname.  Keep that
        # capability out of API responses and framework exception logs.
        raise PermissionError(
            "The selected file could not be verified; select it again"
        ) from None

    body_failed = False
    try:
        yield source
    except BaseException:
        body_failed = True
        raise
    finally:
        try:
            source_context.__exit__(None, None, None)
        except Exception:
            if not body_failed:
                raise OSError("The selected input could not be closed safely") from None


def _macos_smb_source(source, source_stat):
    """Recognize the containing SMB mount of this already pinned descriptor."""
    if sys.platform != "darwin":
        return False
    try:
        mounts = [
            mount for mount in psutil.disk_partitions(all=True)
            if source.path.is_relative_to(Path(mount.mountpoint))
        ]
        if not mounts:
            return False
        mount = max(mounts, key=lambda item: len(Path(item.mountpoint).parts))
        return (
            mount.fstype == "smbfs"
            and os.stat(mount.mountpoint).st_dev == source_stat.st_dev
        )
    except (OSError, ValueError, psutil.Error):
        return False


def _pinned_read_identity(metadata):
    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )


def _pinned_security_identity(metadata):
    """Supplement file identity when an SMB change time is incoherent."""
    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_mode,
        metadata.st_uid,
        metadata.st_gid,
        metadata.st_nlink,
    )


def _smb_access_time_advanced(before, after):
    """Recognize a forward, client-generated SMB access/change time pair."""
    if after.st_ctime_ns <= before.st_ctime_ns or after.st_atime_ns <= before.st_atime_ns:
        return False
    # SMB FILETIME has 100-ns resolution. Darwin can instead stamp a local
    # nanosecond change time immediately after updating access time. Require
    # both observed change times to have this extra precision and fall in a
    # narrow access-time window, as measured on a real SMB observation.
    return all(
        metadata.st_ctime_ns % 100 != 0
        and metadata.st_atime_ns % 100 == 0
        and 0 < metadata.st_ctime_ns - metadata.st_atime_ns <= 20_000_000
        for metadata in (before, after)
    )


def _verify_smb_retained_bytes(
    stream, expected_size, retained_digest, metadata, cancellation_check,
    *, require_stable_access_time=False,
):
    """Verify one bounded repeat read from the same descriptor, never by path."""
    def unchanged():
        current = os.fstat(stream.fileno())
        return (
            _pinned_read_identity(current) == _pinned_read_identity(metadata)
            and _pinned_security_identity(current) == _pinned_security_identity(metadata)
            and (
                not require_stable_access_time
                or current.st_atime_ns == metadata.st_atime_ns
            )
        )

    _raise_if_cancelled(cancellation_check)
    if not unchanged():
        raise OSError("Selected input changed while it was being retained")
    stream.seek(0)
    verified = hashlib.sha256()
    remaining = expected_size
    while remaining:
        _raise_if_cancelled(cancellation_check)
        chunk = stream.read(min(COPY_CHUNK_SIZE, remaining))
        if not chunk:
            raise OSError("Selected input changed while it was being retained")
        if require_stable_access_time and not unchanged():
            raise OSError("Selected input changed while it was being retained")
        verified.update(chunk)
        remaining -= len(chunk)
    _raise_if_cancelled(cancellation_check)
    if (
        stream.read(1)
        or stream.tell() != expected_size
        or not unchanged()
        or verified.digest() != retained_digest.digest()
    ):
        raise OSError("Selected input changed while it was being retained")


@contextmanager
def _checked_pinned_read(
    source: GrantedReadFile,
    *,
    max_bytes: int,
    cancellation_check=None,
) -> Generator[tuple[BinaryIO, Any], None, None]:
    """Validate the pinned descriptor around a complete, bounded read."""
    if source.size_bytes < 0 or source.size_bytes > max_bytes:
        raise ValueError(f"Selected input exceeds the {max_bytes}-byte safety cap")
    before = os.fstat(source.stream.fileno())
    if before.st_size != source.size_bytes:
        raise OSError("Selected input changed before it could be retained")
    retained_digest = hashlib.sha256() if _macos_smb_source(source, before) else None
    source.stream.seek(0)
    _raise_if_cancelled(cancellation_check)
    yield source.stream, retained_digest
    if source.stream.tell() != source.size_bytes:
        raise OSError("Selected input changed while it was being retained")
    after = os.fstat(source.stream.fileno())
    if _pinned_security_identity(before) != _pinned_security_identity(after):
        raise OSError("Selected input changed while it was being retained")
    before_identity = _pinned_read_identity(before)
    after_identity = _pinned_read_identity(after)
    if after_identity != before_identity:
        # macOS SMB can return a cached, later change time at open and an
        # earlier server change time after a complete read. A concurrent
        # read-only mapping can also advance its client-generated change
        # and access times together. In either case require a stable second
        # read that matches every byte actually retained.
        access_time_advanced = _smb_access_time_advanced(before, after)
        if (
            retained_digest is None
            or (after.st_ctime_ns >= before.st_ctime_ns and not access_time_advanced)
            or not _macos_smb_source(source, after)
        ):
            raise OSError("Selected input changed while it was being retained")
        _verify_smb_retained_bytes(
            source.stream, source.size_bytes, retained_digest, after, cancellation_check,
            require_stable_access_time=access_time_advanced,
        )
    _raise_if_cancelled(cancellation_check)


@contextmanager
def _bounded_input_spool(stream, max_bytes, expected_bytes, cancellation_check, *, retained_digest=None):
    with tempfile.SpooledTemporaryFile(
        max_size=SPOOL_MEMORY_LIMIT, mode="w+b"
    ) as spool:
        stream.seek(0)
        copied = 0
        while True:
            _raise_if_cancelled(cancellation_check)
            chunk = stream.read(COPY_CHUNK_SIZE)
            if not chunk:
                break
            copied += len(chunk)
            if copied > max_bytes:
                raise ValueError(
                    f"Selected input exceeds the {max_bytes}-byte safety cap"
                )
            if retained_digest is not None:
                retained_digest.update(chunk)
            spool.write(chunk)
        if copied != expected_bytes:
            raise OSError("Selected input changed while it was being retained")
        spool.seek(0)
        yield spool


@contextmanager
def _spooled_copy(
    source: GrantedReadFile,
    *,
    max_bytes: int,
    cancellation_check=None,
) -> Generator[BinaryIO, None, None]:
    """Copy one pinned input into a bounded anonymous application-owned file."""
    with ExitStack() as stack:
        with _checked_pinned_read(
            source, max_bytes=max_bytes, cancellation_check=cancellation_check
        ) as (stream, retained_digest):
            spool = stack.enter_context(
                _bounded_input_spool(
                    stream, max_bytes, source.size_bytes, cancellation_check,
                    retained_digest=retained_digest,
                )
            )
        yield spool


def _rewind(stream: BinaryIO | None) -> None:
    if stream is not None:
        stream.seek(0)


def _raise_if_cancelled(cancellation_check) -> None:
    if cancellation_check is not None and cancellation_check():
        raise InterruptedError("The data operation was cancelled")


def _validation_blocks(values, cancellation_check):
    """Keep transient masks bounded even when the observation fills memory."""
    for first in range(0, len(values), 65536):
        _raise_if_cancelled(cancellation_check)
        yield first, values[first : first + 65536]


def _channel_quality(values, column, validations, cancellation_check):
    """Count channel problems in measured rows only, preserving cancellation."""
    missing = negative = nonfinite = 0
    for _, block in _validation_blocks(values, cancellation_check):
        data = np.asarray(block)
        if np.ma.is_masked(block):
            data = data[~np.ma.getmaskarray(block)]
            missing += len(block) - len(data)
        if data.dtype.kind not in "iu":
            nonfinite += int(np.count_nonzero(~np.isfinite(data)))
        negative += int(np.count_nonzero(data < 0))
    if missing:
        validations.append({
            "type": f"masked_{column}",
            "name": f"Missing {column.upper() if column == 'pi' else column} measurements",
            "status": "fail",
            "severity": "warning",
            "message": f"{missing} masked rows. Only measured values contribute to the range.",
            "count": missing,
            "total": len(values),
        })
    return nonfinite, negative, len(values) - missing


def _apply_import_response(events, bounds, cancellation_check):
    """Verify every channel against the pinned, unit-normalized EBOUNDS table."""
    from .io_utility_service import _ebounds_digest, _energy_midpoints

    channels, lower, upper, unit, identity, messages = bounds
    check_response_identity(events, identity, messages)
    if np.ma.is_masked(getattr(events, "pi", None)):
        raise ValueError("Missing PI channels cannot be calibrated")
    pi = np.asarray(getattr(events, "pi", None))
    if pi.ndim != 1 or pi.shape != events.time.shape or pi.dtype.kind not in "iuf":
        raise ValueError("A scalar PI channel is required for every event")
    order = np.argsort(channels)
    sorted_channels = channels[order]
    midpoints = _energy_midpoints(lower, upper)[order]
    energy = np.empty(len(pi), dtype=float)
    for first, block in _validation_blocks(pi, cancellation_check):
        if block.dtype.kind == "f" and (
            not np.isfinite(block).all() or np.any(block != np.floor(block))
        ):
            raise ValueError("Nonintegral PI channels")
        positions = np.searchsorted(sorted_channels, block)
        if np.any(positions == len(channels)) or np.any(sorted_channels[positions] != block):
            raise ValueError("No exact EBOUNDS match for one or more PI channels")
        energy[first : first + len(block)] = midpoints[positions]
    if np.ma.is_masked(events.energy) or not np.array_equal(events.energy, energy):
        events.energy = energy
        messages.append("Used exact channel matches and independently normalized EBOUNDS midpoints in keV.")
    point_table = np.array_equal(lower, upper)
    events.energy_origin = "point_table" if point_table else "rmf"
    events.rmf_conversion_provenance = operation_provenance(
        "import_rmf_pi_to_energy",
        input_source={"kind": "granted_response"},
        parameters={
            "ebounds_sha256": _ebounds_digest(channels, lower, upper),
            "channel_count": len(channels),
            "point_table": point_table,
            "response_identity": identity,
        },
        calibrated=not point_table,
        energy_unit=unit,
    )


def _count_outside_gtis(times, gti, ordered, cancellation_check):
    outside = 0
    for _, block in _validation_blocks(times, cancellation_check):
        if ordered and len(gti) > 8:
            # The last interval starting at or before each photon is its
            # only possible match. Preserve inclusive stop times here.
            index = np.searchsorted(gti[:, 0], block, side="right") - 1
            inside = (index >= 0) & (block <= gti[index, 1])
        else:
            # Keep the union semantics for unsorted or overlapping GTIs.
            inside = np.zeros(len(block), dtype=bool)
            for i, (start, stop) in enumerate(gti):
                if i and i % 256 == 0:
                    _raise_if_cancelled(cancellation_check)
                inside |= (block >= start) & (block <= stop)
        outside += int(np.sum(~inside))
    return outside


def _fits_compression(stream: BinaryIO) -> str | None:
    """Recognize the compressed FITS streams supported by the native readers."""
    _rewind(stream)
    magic = stream.read(6)
    _rewind(stream)
    if magic.startswith(b"\x1f\x8b"):
        return "gzip"
    if magic.startswith(b"BZ"):
        return "bzip2"
    if magic.startswith(b"\xfd7zXZ\x00"):
        return "xz"
    if magic.startswith(b"\x1f\x9d"):
        return "lzw"
    if magic.startswith(b"PK\x03\x04"):
        return "zip"
    return None


class _SingleMemberZipInput:
    """Keep ZIP directory reads within the existing input-copy chunk size.

    ZipFile reads the entire central directory before exposing its entries.
    A directory for one file has at most three 65535-byte variable fields
    (name, extra metadata, comment) and small fixed ZIP/ZIP64 records.
    """

    def __init__(self, stream: BinaryIO):
        self.stream = stream

    def read(self, size: int = -1) -> bytes:
        if size < 0:
            position = self.stream.tell()
            end = self.stream.seek(0, os.SEEK_END)
            self.stream.seek(position)
            size = max(0, end - position)
        if size > COPY_CHUNK_SIZE:
            raise ValueError("ZIP event archive directory exceeds the single-file metadata cap")
        return self.stream.read(size)

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        return self.stream.seek(offset, whence)

    def tell(self) -> int:
        return self.stream.tell()

    def seekable(self) -> bool:
        return self.stream.seekable()


@contextmanager
def _open_fits_compression(
    stream: BinaryIO, compression: str, *, maximum: int, label: str,
) -> Generator[BinaryIO, None, None]:
    """Open one transport encoding for an already retained FITS input."""
    with ExitStack() as stack:
        if compression == "gzip":
            reader = gzip.GzipFile(fileobj=stream, mode="rb")
        elif compression == "bzip2":
            import bz2

            reader = bz2.BZ2File(stream, mode="rb")
        elif compression == "xz":
            import lzma

            reader = lzma.LZMAFile(stream, mode="rb")
        elif compression == "lzw":
            try:
                from uncompresspy import LZWFile
            except ImportError as error:
                raise ValueError("UNIX compress FITS inputs require uncompresspy") from error

            header = stream.read(3)
            _rewind(stream)
            if len(header) != 3 or not 9 <= (header[2] & 0x1f) <= 16:
                raise ValueError("Invalid UNIX compress LZW code width")
            # Sequential decoding does not need saved seek checkpoints.
            reader = LZWFile(stream, mode="rb", save_checkpoints=False)
        else:
            import zipfile

            archive = stack.enter_context(zipfile.ZipFile(_SingleMemberZipInput(stream)))
            members = archive.infolist()
            if len(members) != 1 or members[0].is_dir():
                raise ValueError("A ZIP event archive must contain exactly one FITS file")
            entry = members[0]
            if entry.file_size > maximum:
                raise ValueError(f"Decompressed {label} exceeds the scientific input cap")
            reader = archive.open(entry)

        compressed = stack.enter_context(reader)
        if _fits_compression(compressed) is not None:
            raise ValueError("Nested compressed FITS archives are unsupported")
        yield compressed


@contextmanager
def _decoded_event_stream(
    stream: BinaryIO,
    *,
    fmt: str,
    cancellation_check=None,
    max_bytes: int = MAX_FITS_INSPECT_BYTES,
    label: str = "event input",
    allow_zip: bool = False,
) -> Generator[BinaryIO, None, None]:
    """Decode compressed OGIP input into a capped anonymous spool."""
    _rewind(stream)
    compression = _fits_compression(stream) if fmt in {"ogip", "fits"} else None
    if compression is None or (compression == "zip" and not allow_zip):
        yield stream
        return

    maximum = min(max_bytes, MAX_FITS_INSPECT_BYTES)
    with _open_fits_compression(
        stream, compression, maximum=maximum, label=label,
    ) as compressed:
        with tempfile.SpooledTemporaryFile(
            max_size=SPOOL_MEMORY_LIMIT, mode="w+b"
        ) as decoded:
            copied = 0
            while True:
                _raise_if_cancelled(cancellation_check)
                chunk = compressed.read(COPY_CHUNK_SIZE)
                if not chunk:
                    break
                copied += len(chunk)
                if copied > maximum:
                    raise ValueError(
                        f"Decompressed {label} exceeds the scientific input cap"
                    )
                decoded.write(chunk)
            decoded.seek(0)
            _raise_if_cancelled(cancellation_check)
            yield decoded


@contextmanager
def _cloned_stream(
    stream: BinaryIO, *, cancellation_check=None
) -> Generator[BinaryIO, None, None]:
    """Give a reader that closes file objects its own bounded anonymous clone."""
    with tempfile.SpooledTemporaryFile(
        max_size=SPOOL_MEMORY_LIMIT, mode="w+b"
    ) as clone:
        _rewind(stream)
        copied = 0
        while True:
            _raise_if_cancelled(cancellation_check)
            chunk = stream.read(COPY_CHUNK_SIZE)
            if not chunk:
                break
            copied += len(chunk)
            if copied > MAX_FITS_INSPECT_BYTES:
                raise ValueError("Event input exceeds the scientific input cap")
            clone.write(chunk)
        _rewind(stream)
        clone.seek(0)
        _raise_if_cancelled(cancellation_check)
        yield clone


@contextmanager
def _scientific_reader_source(
    stream: BinaryIO,
    *,
    fmt: str,
    cancellation_check=None,
    retained_digest=None,
) -> Generator[BinaryIO | str, None, None]:
    """Adapt a retained stream for third-party readers that reopen by name.

    Astropy table/HDF5 readers consume file objects safely. Stingray's OGIP
    reader reopens its input multiple times, so it receives a private 0700
    directory snapshot rather than the originally selected pathname.
    """
    if fmt not in {"ogip", "fits"}:
        _rewind(stream)
        yield stream
        return

    with tempfile.TemporaryDirectory(prefix="stingray-input-") as directory:
        snapshot = Path(directory) / "events.evt"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC
        descriptor = os.open(snapshot, flags, 0o600)
        try:
            _rewind(stream)
            copied = 0
            while True:
                _raise_if_cancelled(cancellation_check)
                chunk = stream.read(COPY_CHUNK_SIZE)
                if not chunk:
                    break
                copied += len(chunk)
                if copied > MAX_FITS_INSPECT_BYTES:
                    raise ValueError("Event input exceeds the scientific input cap")
                if retained_digest is not None:
                    retained_digest.update(chunk)
                remaining = memoryview(chunk)
                while remaining:
                    written = os.write(descriptor, remaining)
                    if written <= 0:
                        raise OSError("Could not retain the selected event input")
                    remaining = remaining[written:]
            os.fsync(descriptor)
            _raise_if_cancelled(cancellation_check)
        finally:
            os.close(descriptor)
        yield str(snapshot)


@contextmanager
def _partial_event_source(source: GrantedReadFile, fmt, cancellation_check):
    """Snapshot the pinned FITS descriptor once before any reader opens it."""
    if fmt not in {"ogip", "fits"}:
        # Keep the existing unsupported-format response from the slice methods.
        with _spooled_copy(
            source,
            max_bytes=MAX_FITS_INSPECT_BYTES,
            cancellation_check=cancellation_check,
        ) as retained:
            yield retained
        return

    with ExitStack() as snapshot:
        with (
            _checked_pinned_read(
                source,
                max_bytes=MAX_FITS_INSPECT_BYTES,
                cancellation_check=cancellation_check,
            ) as (stream, retained_digest),
            ExitStack() as decoding,
        ):
            # Raw FITS goes directly to the private file. Limit compressed
            # input separately, then decode into the same bounded destination.
            compression = _fits_compression(stream)
            if compression is not None:
                retained = decoding.enter_context(
                    _bounded_input_spool(
                        stream,
                        MAX_FITS_INSPECT_BYTES,
                        source.size_bytes,
                        cancellation_check,
                        retained_digest=retained_digest,
                    )
                )
                stream = decoding.enter_context(
                    _open_fits_compression(
                        retained, compression, maximum=MAX_FITS_INSPECT_BYTES,
                        label="event input",
                    )
                )
                retained_digest = None
            path = snapshot.enter_context(
                _scientific_reader_source(
                    stream, fmt=fmt, cancellation_check=cancellation_check,
                    retained_digest=retained_digest,
                )
            )
        # The size and identity checks must finish before the reader runs.
        yield path


def _mission_event_extension(source, error):
    """Recognize the primary-only mission lookup in earlier Stingray readers."""
    if not isinstance(source, str) or error.args != ("Keyword 'TELESCOP' not found.",):
        return None
    with fits.open(source, memmap=True) as hdus:
        if "TELESCOP" in hdus[0].header or "MISSION" in hdus[0].header:
            return None
        events = [hdu for hdu in hdus if hdu.name in {"EVENTS", "XTE_SE"}]
        if len(events) != 1 or not isinstance(events[0], fits.BinTableHDU):
            return None
        hdu = events[0]
        mission = hdu.header.get("MISSION") or hdu.header.get("TELESCOP")
        if not mission or (hdu.name == "XTE_SE" and str(mission).lower() != "xte"):
            return None
        return hdu.name


@contextmanager
def _partial_fits_reader(source, **options):
    """Keep the upstream reader inside the lifetime of its private snapshot."""
    detector_requested = any(
        name.upper() == "DET_ID" for name in options.get("additional_columns") or ()
    )
    try:
        reader = FITSTimeseriesReader(source, **options)
    except KeyError as error:
        extension = _mission_event_extension(source, error)
        if "force_hduname" in options or extension is None:
            raise
        reader = FITSTimeseriesReader(source, force_hduname=extension, **options)
    try:
        if reader.mission == "astrosat" and str(reader.instr).upper().startswith("LAXPC"):
            _prepare_laxpc_columns(reader)
        # Stingray needs TSTART in seconds for the PI calibration epoch
        # before it can return any photons, even from a later index slice.
        if reader.data_kind == "events":
            hdu = reader.data_hdu
            # Retain only the names, not the Astropy FITS_rec's ColDefs.
            # A borrowed ColDefs outliving the mapped table makes its
            # destructor preserve the entire column arrays on close.
            column_names = tuple(
                (hdu.data.columns if "data" in vars(hdu) else hdu.columns).names
            )
            # NICER and NuSTAR cleaned events record the actual detector in
            # DET_ID, although the installed Stingray mission mapping can
            # omit that field. Use the normal native detector/GTI path.
            if reader.mission in {"nicer", "nustar"} and reader.detector_key not in column_names:
                detector = next((name for name in column_names if name.upper() == "DET_ID"), None)
                if detector is not None:
                    reader.detector_key = detector
                    reader._read_gtis(reader.gti_file)
                    # Preserve the previously available extra column when
                    # explicitly requested by an existing caller.
                    reader.preserve_detector_alias = detector_requested
            # Early Stingray readers look for the lower-case literal even
            # when the actual FITS field has a different spelling.
            if reader.energy_column not in column_names:
                for name in column_names:
                    if name.upper() == "ENERGY":
                        reader.energy_column = name
                        break
            clock = EventClock.from_hdu(reader.data_hdu, reader.time_column)
            if clock is not None and (reader.t_start is None or clock.header_scale != (1, 1)):
                reader.t_start = clock.observation_bound(reader.data_hdu, "TSTART")
        yield reader
    finally:
        hdus = getattr(reader, "data_hdus", None)
        if hdus is not None:
            hdus.close()
        else:
            # Early 2.2 releases keep just the selected HDU from fits.open.
            hdu = reader.data_hdu
            info = hdu.fileinfo()
            if info is not None:
                try:
                    if "data" in vars(hdu):
                        del hdu.data
                finally:
                    info["file"].close()


def _prepare_laxpc_columns(reader):
    """Supply measured field names missing from early mission databases."""
    hdu = reader.data_hdu
    columns = hdu.data.columns if "data" in vars(hdu) else hdu.columns
    names = {name.upper(): name for name in columns.names}
    detector = names.get("LAXPC_NO.")
    if detector is not None and reader.detector_key not in columns.names:
        reader.detector_key = detector
        # The constructor already probed detector-specific GTIs without
        # the column. Repeat the native probe before selecting a time range.
        reader._read_gtis(reader.gti_file)


def _preview_event_hdu(hdus):
    """Recognise mission event headers without loading the photon table."""
    fallback = None
    for index, hdu in enumerate(hdus):
        if not isinstance(hdu, (fits.BinTableHDU, fits.TableHDU)):
            continue
        if hdu.name.upper() in {"EVENTS", "EVT"}:
            return hdu
        kind = str(hdu.header.get("HDUCLAS1", "")).strip().upper()
        if kind in {"EVENT", "EVENTS"}:
            fallback = hdu
        elif index == 1 and not kind and hdu.name.upper() not in {"RATE", "SPECTRUM"}:
            # LAXPC stores the event table first with a non-standard name.
            names = {name.upper() for name in hdu.columns.names}
            if "TIME" in names and names & {"ENERGY", "PI", "PHA"} and not names & {"RATE", "COUNTS"}:
                fallback = hdu
    return fallback


def _preview_gtis(hdus, events, clock, cancellation_check=None):
    """Intersect repeated GTI extensions on the photon clock, independent of order."""
    first_name = None
    common = None
    for hdu in hdus:
        name = hdu.name.upper()
        if name not in {"GTI", "STDGTI"} or (first_name and name != first_name):
            continue
        if not isinstance(hdu, (fits.BinTableHDU, fits.TableHDU)):
            continue
        if not {"START", "STOP"} <= {key.upper() for key in hdu.columns.names}:
            continue
        first_name = name
        check_gti_boundaries(hdu, EventTableError, cancellation_check)
        conversion = None
        if clock is not None and same_time_reference(events.header, hdu.header):
            conversion = gti_factors(hdu, events.header.get("TIMEUNIT", "s"), clock.offset)
        if conversion is None:
            # Preserve the existing single-table raw preview. Never combine
            # intervals when their clocks cannot be reconciled.
            if common is not None:
                return None
            common = np.column_stack([hdu.data["START"], hdu.data["STOP"]])
            clock = None
        else:
            intervals = gti_seconds(hdu, *conversion)
            if common is None:
                common = intervals
            elif not len(common) or not len(intervals):
                return np.empty((0, 2), dtype=np.longdouble)
            else:
                common = cross_two_gtis(common, intervals)
    return common


def _event_columns_to_read(file_type_info, requested=None):
    # FITSTimeseriesReader assigns extra columns after converting the photon
    # clock and energy units. Raw TIME or ENERGY would overwrite those values.
    # Give the reader its own list because it appends the detector column.
    columns = [
        name for name in requested or () if name.upper() not in {"TIME", "ENERGY"}
    ]
    # Stingray's calibrated ENERGY branch skips PI. Request the measured
    # channels as well, without re-calibrating energy or changing user options.
    pi = file_type_info["details"].get("calibrated_pi")
    if pi is not None and pi not in columns:
        columns.append(pi)
    return columns or None


def _read_scientific_events(source, fmt, options, *, prepare_reader=False, cancellation_check=None):
    if fmt == "fits":
        return read_generic_events(source, cancellation_check=cancellation_check)
    if fmt == "ascii.ecsv":
        # EventList forwards unknown keywords to StingrayObject.read, which
        # only accepts the source and format. ECSV already reads all columns.
        events = EventTableReader.read(source, fmt=fmt)
        if options.get("high_precision") and events.time is not None:
            events.high_precision = True
            events.time = np.asarray(events.time, dtype=np.longdouble)
        return events
    reader_options = {}
    if not prepare_reader:
        try:
            events = EventList.read(source, fmt=fmt, **options)
            if fmt == "ogip":
                _detach_fits_columns(events, options.get("additional_columns"))
            return events
        except KeyError as error:
            extension = _mission_event_extension(source, error) if fmt == "ogip" else None
            if extension is None:
                raise
            # Early EventList.read ignores force_hduname.
            reader_options["force_hduname"] = extension

    # Use the same upstream reader and calibration sequence for files
    # requiring an explicit HDU, mission columns or a corrected calibration epoch.
    columns = options.get("additional_columns")
    with _partial_fits_reader(
        source, output_class=EventList, additional_columns=columns, **reader_options
    ) as reader:
        events = _read_fits_rows(reader, slice(None), cancellation_check)
    rmf = options.get("rmf_file")
    if rmf is not None:
        _rewind(rmf)
        events.convert_pi_to_energy(rmf)
    return events


@contextmanager
def _selection_reader(source, fmt, details, columns, cancellation_check):
    """Use one open snapshot for metadata and selected event records."""
    if fmt == "fits" and details.get("generic_table"):
        with fits.open(source, memmap=True) as hdus:
            reader = GenericEventTable(hdus, cancellation_check)
            observation = tuple(reader.meta.get(key) for key in ("mjdref", "mission", "instr"))
            yield reader, reader.clock, reader.gti, [], observation
        return
    with _partial_fits_reader(
        source, output_class=EventList, data_kind="events", additional_columns=columns,
    ) as reader:
        timing = read_event_timing(source, reader, cancellation_check=cancellation_check)
        observation = tuple(getattr(reader, key, None) for key in ("mjdref", "mission", "instr"))
        yield reader, *timing, observation


def _event_row_count(reader) -> int:
    # NAXIS2 on the HDU selected by Stingray, not necessarily extension 1.
    rows = getattr(reader, "nphot", None)
    if rows is None:
        rows = reader.data_hdu.header["NAXIS2"]
    return int(rows)


def _fits_event_gtis(reader, interval=None, *, cancellation_check=None):
    """Match the clock of the events returned by Stingray's slice reader.

    The reader searches unshifted file times and keeps its GTIs on that
    clock. Both event slices and time-only chunks include reader.timezero.
    """
    clock, aligned, _ = read_event_timing(
        reader.fname, reader, cancellation_check=cancellation_check
    )
    if clock is None:
        raise ValueError("Check FITS time units and reference frames before a segmented scan")
    if aligned is not None:
        if interval is not None and len(aligned):
            return cross_two_gtis(aligned, [clock.seconds(interval)])
        return aligned
    intervals = reader.gti
    if intervals is None:
        return None
    if interval is not None:
        intervals = cross_two_gtis(intervals, [interval])
    return np.asarray(intervals) + reader.timezero


def _exact_fits_time_slice(
    reader, interval, cancellation_check, *, absolute=False, aligned_gtis=None, clock=None
):
    """Locate a half-open range on the reader's actual, sorted event clock.

    Stingray's time grid probes extension 1 and treats sub-millisecond
    changes to both outer GTI edges as a whole-file request. For these
    cases search the selected TIME column and keep the mission reader's
    transformation of every event column. Probe one record at a time so
    a scaled TIME column need not be materialized for the whole file.
    """
    # Subtracting TIMEZERO from a requested absolute bound can round it
    # past a coincident photon. Compare on the same clock as the request.
    if aligned_gtis is not None:
        gtis = aligned_gtis
        absolute = True
    elif clock is not None and clock.changed and reader.gti is None:
        gtis = None
        absolute = True
    else:
        gtis = np.asarray(reader.gti) + reader.timezero if absolute else reader.gti
    intervals = np.asarray([interval]) if gtis is None else cross_two_gtis(gtis, [interval])
    if len(intervals) == 0:
        return None

    def first_at_or_after(bound):
        low, high = 0, _event_row_count(reader)
        while low < high:
            _raise_if_cancelled(cancellation_check)
            mid = (low + high) // 2
            values = reader.data_hdu.data[mid : mid + 1][reader.time_column]
            if isinstance(reader, GenericEventTable) or (clock is not None and clock.changed):
                values = clock.seconds(values)
            elif absolute:
                values = values + reader.timezero
            if values[0] < bound:
                low = mid + 1
            else:
                high = mid
        return low

    start = first_at_or_after(intervals[0, 0])
    stop = first_at_or_after(intervals[-1, 1])
    if start >= stop:
        return None
    _raise_if_cancelled(cancellation_check)
    selected = _read_fits_rows(reader, slice(start, stop), cancellation_check)
    if clock is not None and not isinstance(reader, GenericEventTable):
        clock.apply(selected, reader.data_hdu, start, cancellation_check)
    selected.gti = intervals if absolute else np.asarray(intervals) + reader.timezero
    return selected


def _fits_time_chunks(
    reader, total_events, cancellation_check, *, chunk_size=65536, window_bytes=32 << 20
):
    """Scan only TIME from a private snapshot, releasing touched mmap pages.

    Stingray applies the time offset to each slice, yielding detached arrays.
    Astropy caches the mapped FITS record array on the HDU until released.
    Dropping that cache periodically keeps old pages out of a long scan.
    """
    generic = isinstance(reader, GenericEventTable)
    if not generic and reader.data_kind != "times":
        raise ValueError("A time-only FITS reader is required")
    hdu = reader.data_hdu
    clock = reader.clock if generic else EventClock.from_hdu(
        hdu, reader.time_column, reader_zero=reader.timezero
    )
    row_bytes = max(1, int(hdu.header["NAXIS1"]))
    batch = min(chunk_size, max(1, window_bytes // row_bytes))
    mapped_bytes = 0
    for first in range(0, total_events, batch):
        _raise_if_cancelled(cancellation_check)
        stop = min(first + batch, total_events)
        size = (stop - first) * row_bytes
        # A non-mapped Astropy configuration already holds the table in
        # memory. Evicting it there would reread the entire file each time.
        if fits.conf.use_memmap and mapped_bytes and mapped_bytes + size > window_bytes:
            del hdu.data
            mapped_bytes = 0
        if generic or (clock is not None and clock.changed):
            yield clock.seconds(hdu.data[first:stop][reader.time_column])
        else:
            yield reader[first:stop]
        mapped_bytes += size


@contextmanager
def _selection_times(source, reader):
    if isinstance(reader, GenericEventTable):
        yield reader
    else:
        with _partial_fits_reader(source, data_kind="times") as times_reader:
            yield times_reader


def _duration_without_gtis(source, total_events, cancellation_check, *, reader=None):
    """Match max(time) - min(time), including TIMEZERO and unsorted inputs."""
    if total_events == 0:
        return 0.0
    low, high = np.inf, -np.inf
    with _selection_times(source, reader) as times_reader:
        for times in _fits_time_chunks(times_reader, total_events, cancellation_check):
            low = np.minimum(low, times.min())
            high = np.maximum(high, times.max())
    return float(high - low)


def _unordered_time_probes(reader, total, cancellation_check):
    """Detect disorder before asking the mission reader to search a sorted grid.

    Check small tables in full. Keep probes bounded for large files, where
    loading a narrow interval must not require reading the entire table.
    """
    if total < 2:
        return False
    width = min(total, 1024, max(1, (1 << 20) // reader.data_hdu.header["NAXIS1"]))
    previous = None
    blocks = (total + width - 1) // width
    for block in np.linspace(0, blocks - 1, min(16, blocks), dtype=int):
        _raise_if_cancelled(cancellation_check)
        first = block * width
        values = reader.data_hdu.data[first:first + width][reader.time_column]
        if np.any(values[1:] < values[:-1]):
            return True
        if previous is not None and values[0] < previous:
            return True
        previous = values[-1]
    return False


def _invalid_time_selection(times, window, cancellation_check):
    """Check every returned row, including those between order probes."""
    previous = None
    for _, block in _validation_blocks(times, cancellation_check):
        if not (block[0] >= window[0] and block[-1] < window[1]):
            return True
        if previous is not None and block[0] < previous:
            return True
        if not np.all(block[1:] >= block[:-1]):
            return True
        previous = block[-1]
    return False


def _scan_fits_time_range(source, reader, clock, start, stop, cancellation_check, *, intervals=None):
    """Scan on the photon clock when a sorted GTI search is unavailable.

    The events need not be sorted. Keep contiguous selections as slices
    and only gather row indices for disjoint matches, in original order.
    """
    low, high = np.inf, -np.inf
    total = _event_row_count(reader)
    offset = 0
    pieces = []
    with _selection_times(source, reader) as times_reader:
        for times in _fits_time_chunks(times_reader, total, cancellation_check):
            finite = np.isfinite(times)
            if not np.all(finite):
                raise ValueError("A time range needs finite photon times")
            low = np.minimum(low, times.min())
            high = np.maximum(high, times.max())
            matches = np.flatnonzero((times >= start) & (times < stop))
            if len(matches):
                matches += offset
                first, end = int(matches[0]), int(matches[-1]) + 1
                if end - first == len(matches):
                    if pieces and isinstance(pieces[-1], slice) and pieces[-1].stop == first:
                        first = pieces.pop().start
                    pieces.append(slice(first, end))
                else:
                    pieces.append(matches)
            offset += len(times)
    if not pieces:
        return None, 0.0
    _raise_if_cancelled(cancellation_check)
    if len(pieces) == 1:
        rows = pieces[0]
    else:
        rows = np.concatenate([
            np.arange(piece.start, piece.stop) if isinstance(piece, slice) else piece
            for piece in pieces
        ])
    selected = _read_fits_rows(reader, rows, cancellation_check)
    if clock is not None and not isinstance(reader, GenericEventTable):
        clock.apply(selected, reader.data_hdu, rows.start if isinstance(rows, slice) else rows,
                    cancellation_check)
    if intervals is not None:
        selected.gti = intervals
        return selected, float(high - low)
    # The requested window is not evidence of exposure beyond the file.
    # Use header bounds only if consistent with the photon clock.
    header = reader.data_hdu.header
    begin = clock.keyword_seconds(header, "TSTART") if clock is not None else None
    end = clock.keyword_seconds(header, "TSTOP") if clock is not None else None
    if begin is None or not np.isfinite(begin) or begin > low:
        begin = low
    if end is None or not np.isfinite(end) or end <= high:
        end = np.nextafter(float(high), np.inf)
    selected.gti = np.asarray([[max(start, begin), min(stop, end)]], dtype=np.longdouble)
    return selected, float(high - low)


def _read_fits_rows(reader, rows, cancellation_check):
    """Release mapped columns before clock adjustment or cancellation."""
    if isinstance(reader, GenericEventTable):
        return reader.read(rows, cancellation_check)
    # The mission reader can translate PHA codes in place. TNULLn always
    # refers to the raw stored integer, before translation or TSCAL/TZERO.
    masks = _fits_measurement_masks(reader, rows, cancellation_check)
    events = reader[rows]
    if events is not None:
        _detach_fits_columns(events, reader.additional_columns)
        if getattr(reader, "preserve_detector_alias", False) and events.detector_id is not None:
            events.det_id = events.detector_id.copy()
        _check_fits_energy_unit(events, reader, rows, cancellation_check)
        for attr, missing in masks.items():
            values = getattr(events, attr, None)
            if isinstance(values, np.ndarray) and values.shape == missing.shape:
                setattr(events, attr, np.ma.array(values, mask=missing, copy=False))
    return events


def _check_fits_energy_unit(events, reader, rows, cancellation_check):
    """Normalize native ENERGY only when the upstream reader left it unscaled."""
    name = reader.energy_column
    if not name or events.energy is None:
        return
    hdu = reader.data_hdu
    unit = hdu.data.columns[name].unit
    if not unit or unit == "keV":
        return
    factor = u.Unit(unit).to(u.keV)
    if factor == 1:
        return
    # Compare against the physical column, including FITS scaling. This
    # covers backported readers without guessing behaviour from a version.
    # Slice before accessing the column to avoid decoding unselected rows.
    events.energy_input_unit = unit
    for first, block in _validation_blocks(events.energy, cancellation_check):
        end = first + len(block)
        if isinstance(rows, slice):
            start = rows.start or 0
            indices = slice(start + first, start + end)
        else:
            indices = rows[first:end]
        if not np.array_equal(block, hdu.data[indices][name], equal_nan=True):
            return
    events.energy = events.energy * factor


def _fits_measurement_masks(reader, rows, cancellation_check):
    """Follow the actual mission mapping, including PI-derived energies."""
    hdu = reader.data_hdu
    column_names = tuple(
        (hdu.data.columns if "data" in vars(hdu) else hdu.columns).names
    )
    fields = {}
    if reader.energy_column in column_names:
        fields["energy"] = reader.energy_column
    elif reader.pi_column in column_names:
        fields["pi"] = fields["energy"] = reader.pi_column
    # Stingray assigns requested columns last, including the independent
    # PI column requested alongside a calibrated energy measurement.
    for name in reader.additional_columns or ():
        if name != reader.detector_key and name in column_names:
            fields[name.lower().replace(".", "_")] = name

    # A missing coordinate cannot be represented by an ordinary EventList.
    # Check only the selected rows, before any scaling or mission conversion.
    required = {reader.time_column: "time", reader.detector_key: "detector ID"}
    masks = {}
    for name in set(fields.values()).union(required.keys() & set(column_names)):
        failure = None
        if name in required:
            failure = EventTableError(
                f"The selected FITS rows contain a missing {required[name]}."
            )
        missing = missing_codes(hdu, name, rows, cancellation_check, required=failure)
        if missing is not None:
            masks[name] = missing
    return {attr: masks[name] for attr, name in fields.items() if name in masks}


def _detach_fits_columns(events, additional_columns=None):
    # The upstream reader can hand out PI and detector views into its mmap.
    # A retained view keeps the whole snapshot open past the granted read.
    extra = [name.lower().replace(".", "_") for name in additional_columns or ()]
    for attr in ("pi", "energy", "detector_id", *extra):
        values = getattr(events, attr, None)
        if isinstance(values, np.ndarray) and not values.flags.owndata:
            setattr(events, attr, values.copy())
    if str(getattr(events, "mission", "")).lower() == "xte":
        # PCA calibration parses an ASCII table. Astropy converter traceback
        # cycles can retain Stingray's FITS slice even after every column is
        # detached. Release those unreachable frames before NTFS cleanup.
        gc.collect()


def _stored_interval_count(events):
    intervals = stored_gti(events, fall_back_to_public=True)
    return 0 if intervals is None else len(intervals)


def _import_gti_summary(events):
    """Keep original import diagnostics off derived or selected products."""
    if getattr(events, "event_lineage", None) is not None:
        return {}
    text = getattr(events, "_import_gti_warnings", None)
    if not isinstance(text, str) or not text or len(text) > MAX_PUBLIC_WARNING_CHARS:
        return {}
    return {"gti_warnings": text.splitlines()[:MAX_PUBLIC_SCIENTIFIC_WARNINGS]}


def _arrival_range(times):
    """An empty observation has no first or last detected photon."""
    if not len(times):
        return [None, None]
    return [_to_python_float(times.min()), _to_python_float(times.max())]


def _arrival_span(times):
    return _to_python_float(times.max() - times.min()) if len(times) else None


def _ordered_arrivals(times):
    """Reuse an ordered photon array for read-only inspection, including ties."""
    if np.ma.isMaskedArray(times):
        return np.sort(times)
    for first, block in _validation_blocks(times, None):
        if first and not block[0] >= times[first - 1]:
            return np.sort(times)
        if not np.all(block[1:] >= block[:-1]):
            return np.sort(times)
    return times


def _arrival_statistics(sorted_times):
    if len(sorted_times) < 2:
        return {}
    # Only the private differences may be partitioned. Finish all reductions
    # in the original order first to keep their floating-point results exact.
    gaps = sorted_times[1:] - sorted_times[:-1]
    result = {
        "min_time_diff": _to_python_float(gaps.min()),
        "max_time_diff": _to_python_float(gaps.max()),
        "mean_time_diff": _to_python_float(np.mean(gaps)),
        "std_time_diff": _to_python_float(np.std(gaps)),
    }
    result["median_time_diff"] = _to_python_float(np.median(gaps, overwrite_input=True))
    return result


def _invalid_gti_count(intervals, cancellation_check=None):
    """Count each bad row once, including conflicts across validation blocks."""
    bounds = np.asarray(intervals)
    count = 0
    for first, block in _validation_blocks(bounds, cancellation_check):
        bad = ~np.isfinite(block).all(axis=1) | (block[:, 1] <= block[:, 0])
        bad[1:] |= block[1:, 0] < block[:-1, 1]
        if first:
            bad[0] |= block[0, 0] < bounds[first - 1, 1]
        count += int(np.count_nonzero(bad))
    return count


def _inspection_rates(sorted_times, intervals, events):
    """Count half-open GTIs on the same ordered times used for arrival statistics."""
    if intervals is None or not len(intervals):
        return {"gti_count": 0, **_import_gti_summary(events)}
    # Display inverted legacy bounds in chronological order without editing the
    # source. Retain the supplied precision until after each boundary search.
    bounds = np.sort(np.asarray(intervals), axis=1)
    if bounds.ndim != 2 or bounds.shape[1] != 2 or not np.isfinite(bounds).all():
        raise ValueError("Invalid good-time interval bounds")
    positions = np.searchsorted(sorted_times, bounds, side="left")
    counts = positions[:, 1] - positions[:, 0]
    widths = bounds[:, 1] - bounds[:, 0]
    total = np.sum(widths, dtype=np.longdouble)
    rows = []
    for (start, stop), count, width in zip(bounds, counts, widths):
        rows.append({
            "start": _to_python_float(start),
            "stop": _to_python_float(stop),
            "events": int(count),
            "duration": float(width),
            "rate": float(count / width) if width > 0 else None,
        })
    result = {
        "gti_count": len(rows),
        "gti_list": [[row["start"], row["stop"]] for row in rows],
        **_import_gti_summary(events),
        "per_gti_rates": rows,
    }
    # Never present a doubly counted or malformed exposure as an aggregate.
    if _invalid_gti_count(intervals):
        result["gti_warnings"] = [
            "GTIs overlap, are out of order or have nonpositive duration. "
            "Combined exposure and good-time rate are unavailable.",
            *result.get("gti_warnings", []),
        ][:MAX_PUBLIC_SCIENTIFIC_WARNINGS]
    else:
        result["total_gti_time"] = float(total)
        result["good_time_count_rate"] = float(counts.sum() / total)
    return result


class DataService(BaseService):
    """
    Service for EventList data operations.

    Handles loading, saving, and managing event lists without any UI dependencies.
    """

    def _fix_inverted_gti(self, event_list: EventList, *, cancellation_check=None) -> bool:
        """
        Fix inverted GTI intervals in an EventList (in-place).

        When Stingray loads unsorted data without a GTI extension, it sets
        GTI to [time[0], time[-1]] which can have start > stop for unsorted times.
        This causes Stingray's internal check_gtis to fail on later operations.

        This method sorts each GTI interval to ensure start <= stop.

        Args:
            event_list: The EventList to fix (modified in-place)

        Returns:
            True if any GTI was fixed, False otherwise
        """
        intervals = stored_gti(event_list, fall_back_to_public=True)
        if intervals is None or len(intervals) == 0:
            return False

        # Leave valid tables in place and publish repairs only after the
        # last block. Never edit a borrowed array or leave half a repair.
        original = np.asarray(intervals)
        fixed_gti = None
        for first, block in _validation_blocks(original, cancellation_check):
            inverted = np.flatnonzero(block[:, 1] < block[:, 0])
            if inverted.size:
                if fixed_gti is None:
                    fixed_gti = original.copy()
                fixed_gti[first + inverted, :2] = block[inverted, 1::-1]

        if fixed_gti is None:
            return False
        _raise_if_cancelled(cancellation_check)
        event_list.gti = fixed_gti
        return True

    def _validate_gti(self, event_list: EventList, *, cancellation_check=None) -> List[str]:
        """
        Validate GTI (Good Time Intervals) for an EventList.

        Checks for:
        - Empty or missing GTI
        - Invalid GTI intervals (stop <= start)
        - Events falling outside GTI boundaries

        Args:
            event_list: The EventList to validate

        Returns:
            List of warning messages (empty if no issues found)
        """
        warnings: List[str] = []

        # Check 1: Empty or missing GTI
        intervals = stored_gti(event_list, fall_back_to_public=True)
        if intervals is None or len(intervals) == 0:
            warnings.append(
                "GTI is empty or missing - no valid observation intervals defined"
            )
            return warnings  # Can't do further checks without GTI

        # Check 2: Invalid GTI intervals (stop <= start)
        invalid_intervals = []
        invalid_count = 0
        ordered = True
        gti = np.asarray(intervals)
        for i, (start, stop) in enumerate(gti):
            if i % 256 == 0:
                _raise_if_cancelled(cancellation_check)
            if not start < stop or (i and start < gti[i - 1, 1]):
                ordered = False
            if stop <= start:
                invalid_count += 1
                if invalid_count <= 5:
                    invalid_intervals.append(i)
        if invalid_intervals:
            warnings.append(
                f"Found {invalid_count} invalid GTI interval(s) where stop <= start "
                f"(indices: {invalid_intervals}{'...' if invalid_count > 5 else ''})"
            )

        # Check 3: Events outside GTI boundaries
        if event_list.time is not None and len(event_list.time) > 0:
            times = event_list.time
            events_outside = _count_outside_gtis(times, gti, ordered, cancellation_check)
            if events_outside > 0:
                total_events = len(times)
                percent_outside = (events_outside / total_events) * 100
                warnings.append(
                    f"{events_outside} events ({percent_outside:.2f}%) fall outside GTI boundaries"
                )

        return warnings

    def _validate_data_quality(
        self, event_list: EventList, *, cancellation_check=None
    ) -> List[Dict[str, Any]]:
        """
        Validate data quality beyond GTI checks.

        Performs comprehensive validation including:
        - Non-finite or masked values in time and channel arrays
        - Time ordering (monotonically increasing)
        - Negative energy/PI values

        Args:
            event_list: The EventList to validate

        Returns:
            List of all validation check results with type, status, severity, message, and details
        """
        validations: List[Dict[str, Any]] = []

        # Check 1: Unavailable photon times
        if event_list.time is not None and len(event_list.time) > 0:
            nonfinite_count = disorder_count = 0
            previous = None
            for first, block in _validation_blocks(event_list.time, cancellation_check):
                data = np.asarray(block)
                unavailable = ~np.isfinite(data)
                if np.ma.is_masked(block):
                    unavailable |= np.ma.getmaskarray(block)
                nonfinite_count += int(np.count_nonzero(unavailable))
                # Count measured neighboring pairs, including each block
                # boundary once. A masked payload is not a photon time.
                if first and previous is not None and not unavailable[0]:
                    disorder_count += int(data[0] < previous)
                disorder_count += int(np.count_nonzero(
                    (data[1:] < data[:-1]) & ~unavailable[1:] & ~unavailable[:-1]
                ))
                previous = None if unavailable[-1] else data[-1]
            validations.append(
                {
                    "type": "nan_time",
                    "name": "Non-finite Time Check",
                    "description": "Check for NaN, infinite or masked values in time array",
                    "status": "fail" if nonfinite_count > 0 else "pass",
                    "severity": "error" if nonfinite_count > 0 else "pass",
                    "message": f"Found {nonfinite_count} non-finite or masked time values"
                    if nonfinite_count > 0
                    else "All time values are finite",
                    "count": nonfinite_count,
                    "total": len(event_list.time),
                }
            )

            # Check 2: Time ordering (monotonically increasing)
            validations.append(
                {
                    "type": "time_ordering",
                    "name": "Time Ordering Check",
                    "description": "Check if time values are monotonically increasing",
                    "status": "fail" if disorder_count > 0 else "pass",
                    "severity": "warning" if disorder_count > 0 else "pass",
                    "message": f"Found {disorder_count} time inversions (not monotonically increasing)"
                    if disorder_count > 0
                    else "Time values are monotonically increasing",
                    "count": disorder_count,
                    "total": len(event_list.time) - 1,
                }
            )
        else:
            validations.append(
                {
                    "type": "nan_time",
                    "name": "Non-finite Time Check",
                    "description": "Check for NaN, infinite or masked values in time array",
                    "status": "skip",
                    "severity": "skip",
                    "message": "No time data available",
                    "count": 0,
                    "total": 0,
                }
            )
            validations.append(
                {
                    "type": "time_ordering",
                    "name": "Time Ordering Check",
                    "description": "Check if time values are monotonically increasing",
                    "status": "skip",
                    "severity": "skip",
                    "message": "No time data available",
                    "count": 0,
                    "total": 0,
                }
            )

        # Check 3: Non-finite energy values
        energy_count = 0
        if event_list.energy is not None and len(event_list.energy) > 0:
            nonfinite_energy, neg_energy, energy_count = _channel_quality(
                event_list.energy, "energy", validations, cancellation_check
            )
        if energy_count:
            validations.append(
                {
                    "type": "nan_energy",
                    "name": "Non-finite Energy Check",
                    "description": "Check for NaN and infinite values in energy array",
                    "status": "fail" if nonfinite_energy > 0 else "pass",
                    "severity": "error" if nonfinite_energy > 0 else "pass",
                    "message": f"Found {nonfinite_energy} non-finite values"
                    if nonfinite_energy > 0
                    else "All measured energy values are finite",
                    "count": nonfinite_energy,
                    "total": energy_count,
                }
            )

            # Check 4: Negative energy values
            validations.append(
                {
                    "type": "negative_energy",
                    "name": "Negative Energy Check",
                    "description": "Check for negative energy values (physically invalid)",
                    "status": "fail" if neg_energy > 0 else "pass",
                    "severity": "error" if neg_energy > 0 else "pass",
                    "message": f"Found {neg_energy} negative energy values"
                    if neg_energy > 0
                    else "All energy values are non-negative",
                    "count": neg_energy,
                    "total": energy_count,
                }
            )
        else:
            validations.append(
                {
                    "type": "nan_energy",
                    "name": "Non-finite Energy Check",
                    "description": "Check for NaN and infinite values in energy array",
                    "status": "skip",
                    "severity": "skip",
                    "message": "No energy data available",
                    "count": 0,
                    "total": 0,
                }
            )
            validations.append(
                {
                    "type": "negative_energy",
                    "name": "Negative Energy Check",
                    "description": "Check for negative energy values",
                    "status": "skip",
                    "severity": "skip",
                    "message": "No energy data available",
                    "count": 0,
                    "total": 0,
                }
            )

        # Check 5: Negative PI values
        pi_count = 0
        if event_list.pi is not None and len(event_list.pi) > 0:
            nonfinite_pi, neg_pi, pi_count = _channel_quality(
                event_list.pi, "pi", validations, cancellation_check
            )
            if nonfinite_pi:
                validations.append(
                    {
                        "type": "nonfinite_pi",
                        "name": "Non-finite PI Check",
                        "description": "Check for NaN and infinite PI channel values",
                        "status": "fail",
                        "severity": "error",
                        "message": f"Found {nonfinite_pi} non-finite PI values",
                        "count": nonfinite_pi,
                        "total": pi_count,
                    }
                )
        if pi_count:
            validations.append(
                {
                    "type": "negative_pi",
                    "name": "Negative PI Check",
                    "description": "Check for negative PI (Pulse Invariant) channel values",
                    "status": "fail" if neg_pi > 0 else "pass",
                    "severity": "error" if neg_pi > 0 else "pass",
                    "message": f"Found {neg_pi} negative PI values"
                    if neg_pi > 0
                    else "All PI values are non-negative",
                    "count": neg_pi,
                    "total": pi_count,
                }
            )
        else:
            validations.append(
                {
                    "type": "negative_pi",
                    "name": "Negative PI Check",
                    "description": "Check for negative PI channel values",
                    "status": "skip",
                    "severity": "skip",
                    "message": "No PI data available",
                    "count": 0,
                    "total": 0,
                }
            )

        # Check 6: GTI duration and order, including overlapping rows.
        intervals = stored_gti(event_list, fall_back_to_public=True)
        if intervals is not None and len(intervals) > 0:
            invalid_gti = _invalid_gti_count(intervals, cancellation_check)
            validations.append(
                {
                    "type": "gti_validity",
                    "name": "GTI Interval Check",
                    "description": "Check for finite, ordered, nonoverlapping GTIs with positive durations",
                    "status": "fail" if invalid_gti > 0 else "pass",
                    "severity": "error" if invalid_gti > 0 else "pass",
                    "message": f"Found {invalid_gti} invalid, overlapping or out-of-order GTI rows"
                    if invalid_gti > 0
                    else "All GTI intervals are valid",
                    "count": invalid_gti,
                    "total": len(intervals),
                }
            )
        else:
            validations.append(
                {
                    "type": "gti_validity",
                    "name": "GTI Interval Check",
                    "description": "Check for finite, ordered, nonoverlapping GTIs with positive durations",
                    "status": "skip",
                    "severity": "skip",
                    "message": "No GTI data available",
                    "count": 0,
                    "total": 0,
                }
            )

        return validations

    def _parse_fits_header_string(self, header_str: str) -> Dict[str, str]:
        """
        Parse a FITS header string into a dictionary.

        FITS headers have 80-character lines with format:
        KEYWORD = value / comment
        or
        KEYWORD = 'string value' / comment

        Args:
            header_str: Raw FITS header string

        Returns:
            Dictionary of keyword -> value mappings
        """
        parsed: Dict[str, str] = {}

        # Split into 80-character cards (FITS standard)
        # Some headers may be newline-separated instead
        if "\n" in header_str:
            lines = header_str.split("\n")
        else:
            # Split into 80-char chunks
            lines = [header_str[i : i + 80] for i in range(0, len(header_str), 80)]

        for line in lines:
            if not line or len(line) < 8:
                continue

            # Skip COMMENT, HISTORY, and END cards
            keyword = line[:8].strip()
            if not keyword or keyword in ("COMMENT", "HISTORY", "END", ""):
                continue

            # Check for value indicator '='
            if len(line) > 9 and line[8] == "=":
                value_part = line[9:].strip()

                # Handle quoted string values
                if value_part.startswith("'"):
                    # Find closing quote (may contain escaped quotes '')
                    end_quote = 1
                    while end_quote < len(value_part):
                        if value_part[end_quote] == "'":
                            if (
                                end_quote + 1 < len(value_part)
                                and value_part[end_quote + 1] == "'"
                            ):
                                end_quote += 2  # Skip escaped quote
                            else:
                                break
                        else:
                            end_quote += 1
                    value = value_part[1:end_quote].replace("''", "'").strip()
                else:
                    # Numeric or boolean value - take until comment marker
                    if "/" in value_part:
                        value = value_part.split("/")[0].strip()
                    else:
                        value = value_part.strip()

                    # Handle boolean
                    if value == "T":
                        value = "True"
                    elif value == "F":
                        value = "False"

                if value:
                    parsed[keyword] = value

        return parsed

    def _extract_fits_header(self, event_list: EventList) -> Dict[str, Any]:
        """
        Extract key FITS header information from an EventList.

        Extracts commonly used header keywords including:
        - Object name, observation ID
        - RA/Dec coordinates
        - Exposure, ontime, livetime
        - Observation dates
        - Creator software

        Args:
            event_list: The EventList to extract headers from

        Returns:
            Dictionary containing extracted header information
        """
        header_info: Dict[str, Any] = {}
        raw_header = getattr(event_list, "header", None)

        if raw_header is None:
            return header_info

        # Parse string headers into a dictionary first
        header_dict: Dict[str, str] = {}
        if isinstance(raw_header, str):
            header_dict = self._parse_fits_header_string(raw_header)
        elif isinstance(raw_header, dict):
            header_dict = {str(k): str(v) for k, v in raw_header.items()}
        elif hasattr(raw_header, "get"):
            # Handle astropy Header-like objects - convert to dict
            try:
                for key in raw_header.keys():
                    if key and key.strip() and key not in ("COMMENT", "HISTORY", ""):
                        val = raw_header.get(key)
                        if val is not None:
                            header_dict[str(key)] = str(val)
            except Exception:
                pass

        if not header_dict:
            return header_info

        # Define key headers to extract with output key and type conversion
        key_headers = [
            ("OBJECT", "object", str),
            ("OBS_ID", "obs_id", str),
            ("RA_NOM", "ra_nom", float),
            ("DEC_NOM", "dec_nom", float),
            ("RA_OBJ", "ra_obj", float),
            ("DEC_OBJ", "dec_obj", float),
            ("EXPOSURE", "exposure", float),
            ("ONTIME", "ontime", float),
            ("LIVETIME", "livetime", float),
            ("DATE-OBS", "date_obs", str),
            ("DATE-END", "date_end", str),
            ("TSTART", "tstart", float),
            ("TSTOP", "tstop", float),
            ("CREATOR", "creator", str),
            ("TELESCOP", "telescop", str),
            ("INSTRUME", "instrume", str),
            ("DATAMODE", "datamode", str),
            ("OBSERVER", "observer", str),
        ]

        for fits_key, output_key, type_func in key_headers:
            if fits_key in header_dict:
                value = header_dict[fits_key]
                try:
                    if type_func is float:
                        header_info[output_key] = _to_python_float(float(value))
                    else:
                        header_info[output_key] = type_func(value)
                except (ValueError, TypeError):
                    header_info[output_key] = str(value)

        # Include full raw header
        raw_header_dict = {}
        for k, v in header_dict.items():
            try:
                raw_header_dict[str(k)] = str(v)
            except Exception:
                pass
        if raw_header_dict:
            header_info["raw_header"] = raw_header_dict

        return header_info

    def _detect_fits_file_type(self, file_stream: BinaryIO | str) -> Dict[str, Any]:
        """
        Detect the type of a FITS file by reading its headers.

        This pre-check prevents cryptic Stingray errors when users try to load
        Light Curve files as Event Lists (or other type mismatches).

        Returns:
            Dictionary with:
            - file_type: 'event_list', 'light_curve', 'spectrum', 'unknown'
            - details: Dict with HDUCLAS1, EXTNAME, columns found
            - is_event_list: bool
            - error_message: str or None (user-friendly message if not event list)
        """
        result: Dict[str, Any] = {
            "file_type": "unknown",
            "details": {},
            "is_event_list": False,
            "error_message": None,
        }

        try:
            if not isinstance(file_stream, str):
                _rewind(file_stream)
            with fits.open(file_stream, memmap=False) as hdulist:
                fallback = None
                for hdu_index, hdu in enumerate(hdulist):
                    if hdu_index == 0:
                        continue

                    header = hdu.header
                    extname = header.get("EXTNAME", "").upper()
                    hduclas1 = header.get("HDUCLAS1", "").upper()

                    result["details"] = {
                        "extname": extname,
                        "hduclas1": hduclas1,
                        "extension_name": hdu.name,
                        "extension_index": hdu_index,
                        "prepare_reader": header.get("TSTART") is None
                        or header.get("TIMEUNIT", "s") not in ("s", "sec"),
                    }

                    # Check for Light Curve
                    if "LIGHT" in hduclas1 or extname == "RATE":
                        result["file_type"] = "light_curve"
                        result["is_event_list"] = False
                        result["error_message"] = (
                            f"This is a Light Curve file (HDUCLAS1='{hduclas1}', "
                            f"EXTNAME='{extname}'). "
                            f"Use the Light Curve analysis tools instead of Event List loading."
                        )
                        return result

                    # Stingray falls back to HDU 1 for unrecognised event
                    # names. Keep its columns and clock through subsequent
                    # response or GTI extensions, allowing explicit matches
                    # and type mismatches below to take precedence.
                    explicit = extname == "EVENTS" or hduclas1 == "EVENTS"
                    if (explicit or hdu_index == 1) and isinstance(hdu, fits.BinTableHDU):
                        names = {name.upper(): name for name in hdu.columns.names}
                        details = result["details"]
                        # Mission labels also belong to ordinary scientific
                        # tables. An explicit generic import of a plain table
                        # must use the same reader for full and partial data.
                        # Retain mission-specific selection for declared OGIP
                        # products, including labels carried only in PRIMARY.
                        mission_labelled = any(
                            key in cards for cards in (header, hdulist[0].header)
                            for key in ("MISSION", "TELESCOP")
                        )
                        details["generic_table"] = hduclas1 == "GENERIC" or not (
                            header.get("HDUCLASS", "").upper() == "OGIP"
                            or (hduclas1 == "EVENTS" and mission_labelled)
                        )
                        if "LAXPC_NO." in names:
                            details["prepare_reader"] = True
                        mission = next(
                            (str(cards[key]).strip().lower()
                             for cards in (header, hdulist[0].header)
                             for key in ("MISSION", "TELESCOP") if cards.get(key)),
                            "",
                        )
                        if mission in {"nicer", "nustar"} and "DET_ID" in names:
                            details["prepare_reader"] = True
                        details["nullable_columns"] = [
                            col.name for col in hdu.columns if col.null is not None
                        ]
                        details["energy_column"] = "ENERGY" in names
                        if "ENERGY" in names and "PI" in names:
                            pi = hdu.columns[names["PI"]]
                            if not pi.dim and pi.format.dtype.kind in "iuf":
                                details["calibrated_pi"] = pi.name
                        if "TIME" in names:
                            fallback = details
                    if explicit:
                        result["file_type"] = "event_list"
                        result["is_event_list"] = True
                        return result

                    # Check for Spectrum
                    if "SPECTRUM" in hduclas1 or extname == "SPECTRUM":
                        result["file_type"] = "spectrum"
                        result["is_event_list"] = False
                        result["error_message"] = (
                            f"This is a Spectrum file (HDUCLAS1='{hduclas1}'). "
                            f"Use spectral analysis tools instead of Event List loading."
                        )
                        return result

            if fallback is not None:
                result["details"] = fallback
            # If we get here, couldn't determine type - allow attempt
            result["file_type"] = "unknown"
            result["is_event_list"] = True  # Allow unknown files to attempt loading

        except Exception as e:
            # If we can't read headers, let the normal loading handle errors
            result["file_type"] = "unknown"
            result["is_event_list"] = True
            result["details"]["error"] = type(e).__name__

        return result

    def _read_import_bounds(self, stream, cancellation_check):
        from .io_utility_service import _load_valid_rmf

        _raise_if_cancelled(cancellation_check)
        try:
            bounds = _load_valid_rmf(
                stream, require_energy_unit=True, allow_point_table=True,
                cancellation_check=cancellation_check,
            )
        except InterruptedError:
            raise
        except Exception:
            return None, self.create_result(
                success=False, data=None, error="invalid_response",
                message="Invalid response. Inspect the RMF in General I/O and check channel bounds, units and checksums.",
            )
        _raise_if_cancelled(cancellation_check)
        return bounds, None

    def _calibrate_import(self, events, bounds, cancellation_check):
        try:
            _apply_import_response(events, bounds, cancellation_check)
        except IncompatibleResponse as error:
            return self.create_result(
                success=False, data=None, error="response_identity_mismatch",
                message=str(error),
            )
        except ValueError:
            return self.create_result(
                success=False, data=None, error="response_channel_mismatch",
                message="Each PI value must have an exact channel match in the selected response.",
            )
        return None

    def _finish_partial_calibration(self, events, details, response, cancellation_check):
        # The job or batch owns the pinned response. Never reopen its path or
        # calibrate the entire observation just to select a few rows.
        if response is None:
            mark_import(events, details)
            return None, None
        with _spooled_copy(
            response, max_bytes=MAX_RMF_BYTES, cancellation_check=cancellation_check
        ) as stream:
            bounds, failure = self._read_import_bounds(stream, cancellation_check)
            if failure is not None:
                return None, failure
            failure = self._calibrate_import(events, bounds, cancellation_check)
            return bounds.warnings or None, failure

    def _publish_loaded_events(
        self, name, event_list, summary, message, cancellation_check
    ) -> Dict[str, Any]:
        """Only publish a completed, validated import if its name is still free."""
        summary["calibration"] = calibration_status(event_list)
        if summary.get("gti_warnings"):
            # A scalar stays metadata even when the number of warnings
            # happens to equal the number of photons in a short selection.
            event_list._import_gti_warnings = "\n".join(summary["gti_warnings"])
        if not self.state.add_event_data_if_absent(
            name, event_list, cancellation_check=cancellation_check
        ):
            return self.create_result(
                success=False,
                data=None,
                message=f"An event list with the name '{name}' already exists.",
                error=None,
            )
        return self.create_result(success=True, data=summary, message=message)

    def load_event_list(
        self,
        file_path: str,
        name: str,
        fmt: str = "ogip",
        rmf_file: Optional[str] = None,
        additional_columns: Optional[List[str]] = None,
        high_precision: bool = False,
        skip_checks: bool = False,
        notes: Optional[str] = None,
        file_grant: str | None = None,
        rmf_grant: Optional[str] = None,
        *,
        _file_source: GrantedReadFile | None = None,
        _rmf_source: GrantedReadFile | None = None,
        _cancellation_check=None,
    ) -> Dict[str, Any]:
        """Verify native grants and load only from retained anonymous streams."""
        fmt = require_input_event_format(fmt)
        name_error = validate_derived_name(name)
        if name_error:
            raise ValueError(name_error)
        if (rmf_file is None) != (rmf_grant is None) and _rmf_source is None:
            raise ValueError("rmf_file and rmf_grant must be provided together")
        with ExitStack() as stack:
            selected = stack.enter_context(
                _open_granted_source(file_path, file_grant, _file_source)
            )
            retained_stream = stack.enter_context(
                _spooled_copy(
                    selected,
                    max_bytes=MAX_FITS_INSPECT_BYTES,
                    cancellation_check=_cancellation_check,
                )
            )
            event_stream = stack.enter_context(
                _decoded_event_stream(
                    retained_stream,
                    fmt=fmt,
                    cancellation_check=_cancellation_check,
                    allow_zip=True,
                )
            )
            rmf_stream = None
            if rmf_file is not None or _rmf_source is not None:
                rmf_selected = stack.enter_context(
                    _open_granted_source(
                        rmf_file or "<retained RMF>", rmf_grant, _rmf_source
                    )
                )
                rmf_stream = stack.enter_context(
                    _spooled_copy(
                        rmf_selected,
                        max_bytes=MAX_RMF_BYTES,
                        cancellation_check=_cancellation_check,
                    )
                )
            return self._load_event_list_from_stream(
                event_stream=event_stream,
                source_name=Path(file_path).name,
                name=name,
                fmt=fmt,
                rmf_stream=rmf_stream,
                additional_columns=additional_columns,
                high_precision=high_precision,
                skip_checks=skip_checks,
                notes=notes,
                cancellation_check=_cancellation_check,
            )

    def _load_event_list_from_stream(
        self,
        event_stream: BinaryIO,
        source_name: str,
        name: str,
        fmt: str,
        rmf_stream: BinaryIO | None,
        additional_columns: Optional[List[str]],
        high_precision: bool,
        skip_checks: bool,
        notes: Optional[str],
        cancellation_check=None,
    ) -> Dict[str, Any]:
        """
        Load an EventList from a file.

        Args:
            file_path: Path to the event file
            name: Name to assign to the loaded event list
            fmt: File format (ogip, hdf5, hea, etc.)
            rmf_file: Optional path to RMF file
            additional_columns: Optional list of additional columns to read
            high_precision: Request extended precision where supported by the reader and host
            skip_checks: Request fewer upstream checks when supported
            notes: Optional user notes/comments about this data

        Returns:
            Result dictionary with the EventList data
        """
        try:
            # Validate the name doesn't already exist
            if self.state.has_event_data(name):
                return self.create_result(
                    success=False,
                    data=None,
                    message=f"An event list with the name '{name}' already exists.",
                    error=None,
                )

            # Auto-detect format from file extension if not explicitly specified differently
            file_ext = os.path.splitext(source_name)[1].lower()
            if file_ext in [".hdf5", ".h5"]:
                fmt = "hdf5"
            elif file_ext in [".ecsv"]:
                fmt = "ascii.ecsv"
            # Otherwise use the provided fmt (default: ogip for FITS files)

            # Detect file type before attempting to load (for FITS files)
            is_fits = fmt in ("ogip", "fits")
            if is_fits:
                with _cloned_stream(
                    event_stream, cancellation_check=cancellation_check
                ) as detection_stream:
                    file_type_info = self._detect_fits_file_type(detection_stream)
                if not file_type_info["is_event_list"]:
                    return self.create_result(
                        success=False,
                        data=None,
                        message=f"Cannot load '{name}' as Event List: "
                        f"{file_type_info['error_message']}",
                        error=f"File type: {file_type_info['file_type']}",
                    )

            # Capture Stingray/library warnings during loading
            if fmt == "ogip":
                additional_columns = _event_columns_to_read(file_type_info, additional_columns)
            stingray_warnings: List[str] = []
            bounds = None
            if rmf_stream is not None and (is_fits or fmt in ("ascii.ecsv", "hdf5")):
                bounds, failure = self._read_import_bounds(rmf_stream, cancellation_check)
                if failure is not None:
                    return failure
            timing_notes = []
            with warnings.catch_warnings(record=True) as caught_warnings:
                warnings.simplefilter("always")  # Catch all warnings

                # Load the event list using Stingray
                _rewind(rmf_stream)
                with _scientific_reader_source(
                    event_stream,
                    fmt=fmt,
                    cancellation_check=cancellation_check,
                ) as reader_source:
                    if fmt == "hdf5":
                        if h5py is None:
                            raise RuntimeError("HDF5 support is unavailable")
                        with h5py.File(reader_source, "r") as hdf5_source:
                            event_list = EventTableReader.read_hdf5_events(hdf5_source, h5py)
                    else:
                        event_list = _read_scientific_events(
                            reader_source,
                            fmt,
                            event_read_options(
                                fmt,
                                # The verified response mapping is applied once
                                # below. Upstream must not reopen a compressed
                                # or otherwise different raw response stream.
                                rmf_file=rmf_stream if bounds is None else None,
                                additional_columns=additional_columns,
                                high_precision=high_precision,
                                skip_checks=skip_checks,
                            ),
                            cancellation_check=cancellation_check,
                            prepare_reader=fmt == "ogip" and (
                                file_type_info["details"].get("prepare_reader", False)
                                or file_type_info["details"].get("energy_column", False)
                                # Native channel names depend on mission and instrument.
                                # Resolve them with the same reader as partial imports.
                                or bool(file_type_info["details"].get("nullable_columns"))
                            ),
                        )
                        if fmt == "ogip":
                            _, aligned_gtis, timing_notes = read_event_timing(
                                reader_source, event_list, full_events=event_list,
                                cancellation_check=cancellation_check,
                            )
                            if aligned_gtis is not None:
                                event_list.gti = aligned_gtis

                if is_fits and bounds is None:
                    mark_import(event_list, file_type_info["details"])
                if bounds is not None:
                    failure = self._calibrate_import(event_list, bounds, cancellation_check)
                    if failure is not None:
                        return failure
                    stingray_warnings.extend(bounds.warnings)

                # Collect warning messages
                for w in caught_warnings:
                    safe_warning = _safe_scientific_warning(w)
                    if safe_warning is not None:
                        stingray_warnings.append(safe_warning)
                    if len(stingray_warnings) >= MAX_PUBLIC_SCIENTIFIC_WARNINGS:
                        break

            # Fix inverted GTI intervals (common with unsorted data)
            # This must be done before storing, as Stingray's check_gtis
            # will fail on later operations if GTI has start > stop
            gti_was_fixed = self._fix_inverted_gti(event_list, cancellation_check=cancellation_check)
            if gti_was_fixed:
                stingray_warnings.append(
                    "GTI intervals were inverted (start > stop) and have been automatically fixed. "
                    "This typically occurs with unsorted event data."
                )

            # Store user notes on the event list object
            if notes:
                event_list.notes = notes

            _raise_if_cancelled(cancellation_check)

            # Validate GTI and collect warnings
            gti_warnings = self._validate_gti(
                event_list, cancellation_check=cancellation_check
            )
            gti_warnings[:0] = timing_notes

            # Run comprehensive data quality validation
            validation_issues = self._validate_data_quality(
                event_list, cancellation_check=cancellation_check
            )

            # Prepare serializable summary (use helper for numpy type conversion)
            summary = {
                "name": name,
                "n_events": len(event_list.time),
                "time_range": [
                    _to_python_float(event_list.time.min()),
                    _to_python_float(event_list.time.max()),
                ],
                "has_energy": event_list.energy is not None,
                "has_pi": event_list.pi is not None,
                "gti_count": _stored_interval_count(event_list),
                "gti_warnings": gti_warnings if gti_warnings else None,
                "stingray_warnings": stingray_warnings if stingray_warnings else None,
                "validation_issues": validation_issues if validation_issues else None,
                "notes": notes if notes else None,
            }

            # Build message with warnings if present
            message = f"EventList '{name}' loaded successfully ({len(event_list.time)} events)"
            if gti_warnings:
                message += f" [GTI warnings: {len(gti_warnings)}]"
            if stingray_warnings:
                message += f" [Stingray warnings: {len(stingray_warnings)}]"
            if validation_issues:
                error_count = sum(
                    1 for v in validation_issues if v["severity"] == "error"
                )
                warn_count = sum(
                    1 for v in validation_issues if v["severity"] == "warning"
                )
                if error_count > 0:
                    message += f" [Data errors: {error_count}]"
                if warn_count > 0:
                    message += f" [Data warnings: {warn_count}]"

            return self._publish_loaded_events(
                name, event_list, summary, message, cancellation_check
            )

        except EventTableError as exc:
            return self.create_result(False, None, str(exc), error="invalid_event_table")
        except Exception:
            return self.create_result(
                success=False,
                data=None,
                message="The selected event file could not be read",
                error="event_read_failed",
            )

    def load_event_list_from_url(
        self,
        url: str,
        name: str,
        fmt: str = "ogip",
        rmf_file: Optional[str] = None,
        rmf_grant: Optional[str] = None,
        additional_columns: Optional[List[str]] = None,
        high_precision: bool = False,
        skip_checks: bool = False,
        notes: Optional[str] = None,
        *,
        _rmf_source: GrantedReadFile | None = None,
        _cancellation_check=None,
    ) -> Dict[str, Any]:
        """Fetch one bounded HTTPS source and load it from an anonymous spool."""
        fmt = require_input_event_format(fmt)
        name_error = validate_derived_name(name)
        if name_error:
            raise ValueError(name_error)
        if (rmf_file is None) != (rmf_grant is None) and _rmf_source is None:
            raise ValueError("rmf_file and rmf_grant must be provided together")
        with ExitStack() as stack:
            retained_rmf = _rmf_source
            if retained_rmf is None and rmf_file is not None:
                retained_rmf = stack.enter_context(
                    _open_granted_source(rmf_file, rmf_grant, None)
                )
            return asyncio.run(
                self._load_event_list_from_url_async(
                    url=url,
                    name=name,
                    fmt=fmt,
                    rmf_file=rmf_file,
                    rmf_grant=rmf_grant,
                    additional_columns=additional_columns,
                    high_precision=high_precision,
                    skip_checks=skip_checks,
                    notes=notes,
                    rmf_source=retained_rmf,
                    cancellation_check=_cancellation_check,
                )
            )

    async def _load_event_list_from_url_async(
        self,
        *,
        url: str,
        name: str,
        fmt: str,
        rmf_file: str | None,
        rmf_grant: str | None,
        additional_columns: List[str] | None,
        high_precision: bool,
        skip_checks: bool,
        notes: str | None,
        rmf_source: GrantedReadFile | None,
        cancellation_check,
    ) -> Dict[str, Any]:
        if self.state.has_event_data(name):
            return self.create_result(
                success=False,
                data=None,
                message=f"An event list with the name '{name}' already exists.",
                error=None,
            )

        client = RemoteSourceClient(GENERAL_HTTPS_POLICY)
        try:
            with tempfile.SpooledTemporaryFile(
                max_size=SPOOL_MEMORY_LIMIT, mode="w+b"
            ) as event_stream:
                async with client.stream(
                    url,
                    max_bytes=REMOTE_EVENT_LIMIT,
                    cancellation_check=cancellation_check,
                ) as remote_stream:
                    async for chunk in remote_stream.aiter_bytes():
                        event_stream.write(chunk)
                event_stream.seek(0)
                return await asyncio.to_thread(
                    self._load_remote_stream,
                    event_stream,
                    name,
                    fmt,
                    rmf_file,
                    rmf_grant,
                    additional_columns,
                    high_precision,
                    skip_checks,
                    notes,
                    rmf_source,
                    cancellation_check,
                )
        except RemoteSourceCancelled:
            return self.create_result(
                success=False,
                data=None,
                message="Remote load was cancelled",
                error="cancelled",
            )
        except RemoteSourceError as error:
            return self.create_result(
                success=False,
                data=None,
                message="The selected remote event source could not be retrieved",
                error=type(error).__name__,
            )
        except Exception:
            return self.create_result(
                success=False,
                data=None,
                message="The selected remote event source could not be read",
                error="remote_event_read_failed",
            )

    def _load_remote_stream(
        self,
        event_stream: BinaryIO,
        name: str,
        fmt: str,
        rmf_file: str | None,
        rmf_grant: str | None,
        additional_columns: List[str] | None,
        high_precision: bool,
        skip_checks: bool,
        notes: str | None,
        rmf_source: GrantedReadFile | None,
        cancellation_check=None,
    ) -> Dict[str, Any]:
        if (rmf_file is None) != (rmf_grant is None) and rmf_source is None:
            raise ValueError("rmf_file and rmf_grant must be provided together")
        with ExitStack() as stack:
            rmf_stream = None
            if rmf_file is not None or rmf_source is not None:
                selected = stack.enter_context(
                    _open_granted_source(
                        rmf_file or "<retained RMF>", rmf_grant, rmf_source
                    )
                )
                rmf_stream = stack.enter_context(
                    _spooled_copy(
                        selected,
                        max_bytes=MAX_RMF_BYTES,
                        cancellation_check=cancellation_check,
                    )
                )
            decoded_stream = stack.enter_context(
                _decoded_event_stream(
                    event_stream,
                    fmt=fmt,
                    cancellation_check=cancellation_check,
                    allow_zip=True,
                )
            )
            result = self._load_event_list_from_stream(
                event_stream=decoded_stream,
                source_name=(
                    "remote.hdf5"
                    if fmt == "hdf5"
                    else "remote.ecsv"
                    if fmt == "ascii.ecsv"
                    else "remote.evt"
                ),
                name=name,
                fmt=fmt,
                rmf_stream=rmf_stream,
                additional_columns=additional_columns,
                high_precision=high_precision,
                skip_checks=skip_checks,
                notes=notes,
                cancellation_check=cancellation_check,
            )
            if result.get("success"):
                result["message"] = f"EventList '{name}' loaded successfully from URL"
            return result

    async def load_event_list_from_url_stream(
        self,
        url: str,
        name: str,
        fmt: str = "ogip",
        rmf_file: Optional[str] = None,
        rmf_grant: Optional[str] = None,
        additional_columns: Optional[List[str]] = None,
        high_precision: bool = False,
        skip_checks: bool = False,
        notes: Optional[str] = None,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """Stream bounded remote progress without exposing the selected URL."""
        fmt = require_input_event_format(fmt)
        name_error = validate_derived_name(name)
        if name_error:
            raise ValueError(name_error)
        if self.state.has_event_data(name):
            yield {
                "type": "error",
                "error": f"An event list with the name '{name}' already exists.",
            }
            return

        cancellation_signal = threading.Event()
        client = RemoteSourceClient(GENERAL_HTTPS_POLICY)
        try:
            with ExitStack() as stack:
                if (rmf_file is None) != (rmf_grant is None):
                    raise ValueError("rmf_file and rmf_grant must be provided together")
                retained_rmf = None
                if rmf_file is not None:
                    retained_rmf = stack.enter_context(
                        _open_granted_source(rmf_file, rmf_grant, None)
                    )
                event_stream = stack.enter_context(
                    tempfile.SpooledTemporaryFile(
                        max_size=SPOOL_MEMORY_LIMIT, mode="w+b"
                    )
                )
                async with client.stream(
                    url,
                    max_bytes=REMOTE_EVENT_LIMIT,
                    cancellation_check=cancellation_signal.is_set,
                ) as remote_stream:
                    total_bytes = remote_stream.info.content_length or 0
                    async for chunk in remote_stream.aiter_bytes():
                        event_stream.write(chunk)
                        downloaded = remote_stream.bytes_read
                        percent = (
                            downloaded / total_bytes * 100 if total_bytes > 0 else 0
                        )
                        yield {
                            "type": "progress",
                            "bytes_downloaded": downloaded,
                            "total_bytes": total_bytes,
                            "percent": round(percent, 1),
                        }
                        await asyncio.sleep(0)

                yield {
                    "type": "processing",
                    "message": "Download complete, loading event list...",
                }
                event_stream.seek(0)
                processing_task = asyncio.create_task(
                    asyncio.to_thread(
                        self._load_remote_stream,
                        event_stream,
                        name,
                        fmt,
                        rmf_file,
                        rmf_grant,
                        additional_columns,
                        high_precision,
                        skip_checks,
                        notes,
                        retained_rmf,
                        cancellation_signal.is_set,
                    )
                )
                try:
                    result = await asyncio.shield(processing_task)
                except asyncio.CancelledError:
                    # to_thread workers are not cancelled with their awaiting
                    # task. Signal the worker and drain it before ExitStack
                    # closes the pinned RMF and anonymous event snapshot.
                    cancellation_signal.set()
                    while not processing_task.done():
                        try:
                            await asyncio.shield(processing_task)
                        except asyncio.CancelledError:
                            # Repeated disconnect/cancel signals must not break
                            # ownership before the non-cancellable thread exits.
                            continue
                        except BaseException:
                            # A cancelled scientific worker can raise while
                            # draining. Preserve the consumer's cancellation
                            # rather than returning an unrelated error envelope.
                            break
                    try:
                        processing_task.result()
                    except BaseException:
                        pass
                    raise
                if result.get("success"):
                    yield {
                        "type": "complete",
                        "data": result.get("data"),
                        "message": result.get("message"),
                    }
                else:
                    yield {
                        "type": "error",
                        "error": result.get("message") or "Remote load failed",
                    }
        except RemoteSourceCancelled:
            yield {"type": "error", "error": "Remote load was cancelled"}
        except RemoteSourceError:
            yield {
                "type": "error",
                "error": "The selected remote event source could not be retrieved",
            }
        except asyncio.CancelledError:
            raise
        except Exception:
            yield {
                "type": "error",
                "error": "Error loading the selected remote event list",
            }
        finally:
            cancellation_signal.set()

    def delete_event_list(self, name: str, expected_dataset_id: Optional[str] = None) -> Dict[str, Any]:
        """Delete an EventList from state."""
        try:
            with self.state.guard_event_source(name, expected_dataset_id):
                if not self.state.remove_event_data(name):
                    return self.create_result(
                        success=False,
                        data=None,
                        message=f"No event list found with name '{name}'",
                        error=None,
                    )

            return self.create_result(
                success=True,
                data={"name": name},
                message=f"EventList '{name}' deleted successfully",
            )

        except Exception as e:
            return self.handle_error(e, "Deleting event list", name=name)

    def get_event_list_info(self, name: str, expected_dataset_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Get information about an EventList.

        Args:
            name: Name of the event list

        Returns:
            Result dictionary with event list information
        """
        try:
            captured = self.state.copy_event_data_with_identity(name, expected_dataset_id=expected_dataset_id)
            if captured is None:
                return self.create_result(
                    success=False,
                    data=None,
                    message=f"No event list found with name '{name}'",
                    error=None,
                )

            event_list, dataset_id = captured
            intervals = stored_gti(event_list)
            sorted_times = _ordered_arrivals(event_list.time)

            # Basic info - use helper functions for numpy type conversion
            duration = _arrival_span(event_list.time)
            info = {
                "name": name,
                "calibration": calibration_status(event_list),
                "dataset_id": dataset_id,
                "n_events": len(event_list.time),
                "time_range": _arrival_range(event_list.time),
                "duration": duration,
                "has_energy": event_list.energy is not None,
                "has_pi": event_list.pi is not None,
                "mjdref": _to_python_float(event_list.mjdref),
            }

            info.update(_inspection_rates(sorted_times, intervals, event_list))

            # Energy/PI range
            for column, cast in (("energy", float), ("pi", int)):
                bounds = _channel_bounds(getattr(event_list, column), cast)
                if bounds is not None:
                    info[f"{column}_range"] = bounds

            # Mission metadata (if available)
            if hasattr(event_list, "mission") and event_list.mission:
                info["mission"] = str(event_list.mission)
            if hasattr(event_list, "instr") and event_list.instr:
                info["instrument"] = str(event_list.instr)

            # Time statistics
            if len(event_list.time) > 1:
                info.update(_arrival_statistics(sorted_times))
                info["mean_count_rate"] = (
                    _to_python_float(len(event_list.time) / duration)
                    if duration and duration > 0
                    else None
                )

            # Notes
            info["notes"] = getattr(event_list, "notes", None) or None

            return self.create_result(
                success=True,
                data=info,
                message=f"EventList '{name}' info retrieved",
            )

        except Exception as e:
            return self.handle_error(e, "Getting event list info", name=name)

    def preview_event_selection(
        self, event_list_name: str, selection: EventSelection,
        expected_dataset_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Count the photons a selection keeps without copying any photon arrays."""
        try:
            captured = self.state.copy_event_data_with_identity(
                event_list_name, expected_dataset_id=expected_dataset_id
            )
            if captured is None:
                return self.create_result(
                    success=False,
                    data=None,
                    message=f"EventList '{event_list_name}' not found",
                    error=None,
                )
            events, dataset_id = captured
            mask, gti = selection_mask(events, selection)

            available, kept = _detector_coverage(getattr(events, "detector_id", None), mask)
            data = {
                "event_list_name": event_list_name,
                "dataset_id": dataset_id,
                "n_events": int(np.count_nonzero(mask)),
                "parent_n_events": int(mask.size),
                "energy_coverage": _channel_bounds(events.energy, float, mask),
                "pi_coverage": _channel_bounds(events.pi, int, mask),
                "detector_ids": available,
                "detector_coverage": kept,
                "exposure_inferred": stored_gti(events, fall_back_to_public=True) is None,
                "exposure": float(np.sum(np.diff(gti, axis=1))),
            }
            return self.create_result(
                success=True,
                data=data,
                message=f"{data['n_events']} of {data['parent_n_events']} events selected",
            )
        except Exception as error:
            return self.handle_error(
                error, "Previewing an event selection", event_list=event_list_name
            )

    def list_event_lists(self) -> Dict[str, Any]:
        """List all loaded EventLists."""
        try:
            summaries = []
            for name in self.state.list_event_names():
                captured = self.state.copy_event_data_with_identity(name)
                if captured is None:
                    # A concurrent delete can remove a name after discovery.
                    continue
                event_list, dataset_id = captured
                intervals = stored_gti(event_list)
                summaries.append(
                    {
                        "name": name,
                        "calibration": calibration_status(event_list),
                        "dataset_id": dataset_id,
                        "pulsar_clock_warnings": clock_warnings(event_list),
                        "n_events": len(event_list.time),
                        "time_range": _arrival_range(event_list.time),
                        "has_energy": event_list.energy is not None,
                        "has_pi": event_list.pi is not None,
                        "has_detector_id": getattr(event_list, "detector_id", None)
                        is not None,
                        "lineage": deepcopy(getattr(event_list, "event_lineage", None)),
                        **_import_gti_summary(event_list),
                        "mission": (
                            str(event_list.mission)
                            if getattr(event_list, "mission", None)
                            else None
                        ),
                        "gti_count": len(intervals)
                        if intervals is not None
                        else 0,
                    }
                )

            return self.create_result(
                success=True,
                data=summaries,
                message=f"Found {len(summaries)} event list(s)",
            )

        except Exception as e:
            return self.handle_error(e, "Listing event lists")

    def check_file_size(
        self,
        file_path: str,
        file_grant: str | None = None,
        *,
        _file_source: GrantedReadFile | None = None,
        _cancellation_check=None,
    ) -> Dict[str, Any]:
        """Check file size and provide loading recommendations based on available RAM."""
        try:
            with _open_granted_source(file_path, file_grant, _file_source) as selected:
                file_size = selected.size_bytes
                file_size_mb = file_size / (1024**2)
                file_size_gb = file_size / (1024**3)

            # Get memory info first - we need this for smart recommendations
            memory_info = self._get_memory_info()
            available_ram_mb = memory_info["available_mb"]

            # Estimate memory needed to load the EventList
            # FITS files typically expand to ~3x file size in memory
            estimated_memory_mb = self._estimate_memory_usage(file_size, "fits") / (
                1024**2
            )

            # Calculate what percentage of available RAM this would use
            ram_usage_percent = (
                (estimated_memory_mb / available_ram_mb) * 100
                if available_ram_mb > 0
                else 100
            )

            # Determine risk level based on RAM usage percentage
            # This is smarter than just file size - adapts to user's system
            if ram_usage_percent > 80:
                risk_level = "critical"  # Would use >80% of available RAM
            elif ram_usage_percent > 50:
                risk_level = "risky"  # Would use >50% of available RAM
            elif ram_usage_percent > 30:
                risk_level = "caution"  # Would use >30% of available RAM
            else:
                risk_level = "safe"  # Would use <30% of available RAM

            # Recommend lazy loading if it would use more than 30% of available RAM
            recommend_lazy = ram_usage_percent > 30

            return self.create_result(
                success=True,
                data={
                    "file_size_bytes": file_size,
                    "file_size_mb": file_size_mb,
                    "file_size_gb": file_size_gb,
                    "risk_level": risk_level,
                    "recommend_lazy": recommend_lazy,
                    "estimated_memory_mb": estimated_memory_mb,
                    "ram_usage_percent": round(ram_usage_percent, 1),
                    "memory_info": memory_info,
                },
                message=f"File size: {file_size_mb:.2f} MB, Est. RAM usage: {ram_usage_percent:.1f}% of available",
            )

        except Exception:
            return self.create_result(
                success=False,
                data=None,
                message="The selected file size could not be checked",
                error="file_size_check_failed",
            )

    def clear_all_event_lists(self) -> Dict[str, Any]:
        """Clear all loaded event lists from memory."""
        try:
            count = self.state.clear_event_data()

            return self.create_result(
                success=True,
                data={"count": count},
                message=f"Cleared {count} event list(s) from memory",
            )

        except Exception as e:
            return self.handle_error(e, "Clearing all event lists")

    def _get_memory_info(self) -> Dict[str, Any]:
        """Get current system memory information."""
        vm = psutil.virtual_memory()
        process = psutil.Process()
        return {
            "total_mb": vm.total / (1024**2),
            "available_mb": vm.available / (1024**2),
            "used_mb": vm.used / (1024**2),
            "percent": vm.percent,
            "process_mb": process.memory_info().rss / (1024**2),
        }

    def _estimate_memory_usage(self, file_size: int, fmt: str = "fits") -> int:
        """
        Estimate memory needed to load file into EventList.

        Based on Stingray's official benchmarks:
        - FITS event file: ~3x file size
        - HDF5: ~2x file size
        """
        fmt = require_input_event_format(fmt)
        multipliers = {
            "fits": 3,
            "ogip": 3,
            "hdf5": 2,
        }
        multiplier = multipliers.get(fmt, 3)
        return int(file_size * multiplier)

    def _can_load_safely(
        self,
        file_size: int,
        safety_margin: float = 0.5,
        fmt: str = "fits",
    ) -> bool:
        """Check if file can be safely loaded into memory."""
        fmt = require_input_event_format(fmt)
        available_ram = psutil.virtual_memory().available
        needed_ram = self._estimate_memory_usage(file_size, fmt)
        safe_limit = available_ram * safety_margin
        return needed_ram < safe_limit

    def get_event_list_full_preview(
        self, name: str, time_limit: int = 10, expected_dataset_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Get full preview of an EventList with all attributes.

        Args:
            name: Name of the event list
            time_limit: Number of time entries to show in preview

        Returns:
            Result dictionary with comprehensive preview data
        """
        try:
            captured = self.state.copy_event_data_with_identity(name, expected_dataset_id=expected_dataset_id)
            if captured is None:
                return self.create_result(
                    success=False,
                    data=None,
                    message=f"No event list found with name '{name}'",
                    error=None,
                )

            event_list, dataset_id = captured
            intervals = stored_gti(event_list)
            sorted_times = _ordered_arrivals(event_list.time)

            # Build comprehensive preview
            # Use helper functions to convert numpy types (including longdouble) to Python types
            preview = {
                "name": name,
                "calibration": calibration_status(event_list),
                "dataset_id": dataset_id,
                # Core data - use explicit float conversion for longdouble support
                "times_preview": _to_python_float_list(event_list.time[:time_limit]),
                "n_events": len(event_list.time),
                "time_range": _arrival_range(event_list.time),
                "duration": _arrival_span(event_list.time),
                # Energy data
                "has_energy": event_list.energy is not None,
                "energy_preview": _channel_preview(event_list.energy, time_limit, float),
                "energy_range": _channel_bounds(event_list.energy, float),
                # PI data
                "has_pi": event_list.pi is not None,
                "pi_preview": _channel_preview(event_list.pi, time_limit, int),
                "pi_range": _channel_bounds(event_list.pi, int),
                # GTI data - sort each interval to handle inverted GTIs from unsorted data
                # When Stingray loads unsorted data without a GTI extension, it sets
                # GTI to [time[0], time[-1]] which can have start > stop for unsorted times
                "gti_count": 0,  # Will be set below
                "gti_list": None,  # Will be set below
                "total_gti_time": None,  # Will be set below
                # Reference time - mjdref is often numpy.longdouble
                "mjdref": _to_python_float(event_list.mjdref),
                # Metadata (if available) - convert to string to be safe
                "mission": str(getattr(event_list, "mission", None))
                if getattr(event_list, "mission", None)
                else None,
                "instrument": str(getattr(event_list, "instr", None))
                if getattr(event_list, "instr", None)
                else None,
                "detector_id": (
                    str(getattr(event_list, "detector_id", None))
                    if hasattr(event_list, "detector_id")
                    and event_list.detector_id is not None
                    else None
                ),
                "ephem": str(getattr(event_list, "ephem", None))
                if getattr(event_list, "ephem", None)
                else None,
                "timeref": str(getattr(event_list, "timeref", None))
                if getattr(event_list, "timeref", None)
                else None,
                "timesys": str(getattr(event_list, "timesys", None))
                if getattr(event_list, "timesys", None)
                else None,
                # Statistics
                "mean_count_rate": None,
                "min_time_diff": None,
                "max_time_diff": None,
            }

            preview.update(_inspection_rates(sorted_times, intervals, event_list))

            # Calculate time statistics
            duration = preview["duration"]
            if duration and duration > 0:
                preview["mean_count_rate"] = _to_python_float(
                    len(event_list.time) / duration
                )

            preview.update(_arrival_statistics(sorted_times))

            # Check for additional columns
            additional_cols = []
            for attr in dir(event_list):
                # Stingray computes mask from GTIs on access. It is not a
                # source column and can fail on the very rows being inspected.
                if attr == "mask":
                    continue
                if not attr.startswith("_") and attr not in [
                    "time",
                    "energy",
                    "pi",
                    "gti",
                    "mjdref",
                    "mission",
                    "instr",
                    "detector_id",
                    "ephem",
                    "timeref",
                    "timesys",
                    "header",
                    "notes",
                    "ncounts",
                    "dt",
                    "n",
                ]:
                    val = getattr(event_list, attr, None)
                    if isinstance(val, np.ndarray) and len(val) == len(event_list.time):
                        additional_cols.append(attr)
            preview["additional_columns"] = additional_cols

            # User notes
            preview["notes"] = getattr(event_list, "notes", None) or None

            # Data quality validation
            validation_issues = self._validate_data_quality(event_list)
            preview["validation_issues"] = (
                validation_issues if validation_issues else None
            )

            # FITS header information
            header_info = self._extract_fits_header(event_list)
            preview["header_info"] = header_info if header_info else None

            return self.create_result(
                success=True,
                data=preview,
                message=f"Full preview for '{name}' retrieved",
            )

        except Exception as e:
            return self.handle_error(e, "Getting event list full preview", name=name)

    # =========================================================================
    # PARTIAL LOADING METHODS
    # These methods use FITSTimeseriesReader to load only a portion of the file
    # =========================================================================
    #
    # TODO: Implement true chunk-based lazy loading for streaming analysis
    #
    # FITSTimeseriesReader supports genuine lazy/streaming I/O via:
    # - reader.split_by_number_of_samples(N) -> Generator yielding N-event chunks
    # - reader.filter_at_time_intervals(intervals) -> Generator for time ranges
    # - reader.apply_gti_lists(gti_lists) -> Generator for GTI-based splits
    #
    # This would allow processing huge files without loading them fully:
    #   for chunk in reader.split_by_number_of_samples(100000):
    #       ps = AveragedPowerspectrum(chunk, segment_size=128)
    #       # Aggregate results...
    #
    # Implementation would require:
    # 1. Store FITSTimeseriesReader objects in StateManager (not just EventLists)
    # 2. Create generator-based iteration endpoints
    # 3. Implement chunked analysis methods (works well with Averaged* classes)
    #
    # Note: Only "averaged" analysis methods (AveragedPowerspectrum, etc.) benefit
    # from chunking. Single-FFT methods need all data at once.
    # =========================================================================

    def load_event_list_by_time_range(
        self,
        file_path: str,
        name: str,
        start_time: float,
        end_time: float,
        fmt: str = "ogip",
        notes: Optional[str] = None,
        file_grant: str | None = None,
        *,
        scan_all_times: bool = False,
        time_origin: TimeOrigin = "auto",
        additional_columns: Optional[List[str]] = None,
        _file_source: GrantedReadFile | None = None,
        _rmf_source: GrantedReadFile | None = None,
        _cancellation_check=None,
    ) -> Dict[str, Any]:
        """Load a time slice after retaining the exact granted input."""
        fmt = require_input_event_format(fmt)
        require_time_origin(time_origin)
        name_error = validate_derived_name(name)
        if name_error:
            raise ValueError(name_error)
        with ExitStack() as stack:
            selected = stack.enter_context(
                _open_granted_source(file_path, file_grant, _file_source)
            )
            event_source = stack.enter_context(
                _partial_event_source(selected, fmt, _cancellation_check)
            )
            return self._load_event_list_by_time_range_from_stream(
                event_source,
                name,
                start_time,
                end_time,
                fmt,
                notes,
                _cancellation_check,
                additional_columns=additional_columns,
                rmf_source=_rmf_source,
                scan_all_times=scan_all_times,
                time_origin=time_origin,
            )

    def _load_event_list_by_time_range_from_stream(
        self,
        event_stream: BinaryIO | str,
        name: str,
        start_time: float,
        end_time: float,
        fmt: str,
        notes: Optional[str],
        cancellation_check=None,
        *,
        scan_all_times=False,
        time_origin: TimeOrigin = "auto",
        additional_columns=None,
        rmf_source=None,
    ) -> Dict[str, Any]:
        """
        Load events within a specific time range using true lazy loading.

        Uses FITSTimeseriesReader.filter_at_time_intervals() to load only
        events within the specified time window without reading the entire file.

        Args:
            file_path: Path to the FITS event file
            name: Name to assign to the loaded event list
            start_time: Inclusive lower bound in seconds
            end_time: Exclusive upper bound in seconds
            time_origin: Event clock, first GTI start or legacy auto selection
            fmt: File format (only FITS formats supported for lazy loading)
            notes: Optional user notes/comments about this data

        Returns:
            Result dictionary with the filtered EventList
        """
        try:
            # Validate the name doesn't already exist
            if self.state.has_event_data(name):
                return self.create_result(
                    success=False,
                    data=None,
                    message=f"An event list with the name '{name}' already exists.",
                    error=None,
                )

            # Check format - only FITS supports true lazy loading
            is_fits = fmt in ("ogip", "fits")
            if not is_fits:
                return self.create_result(
                    success=False,
                    data=None,
                    message=f"True lazy loading only supports FITS formats. Got: {fmt}",
                    error="Unsupported format for lazy loading",
                )

            # Detect file type before attempting to load
            if isinstance(event_stream, str):
                file_type_info = self._detect_fits_file_type(event_stream)
            else:
                with _cloned_stream(
                    event_stream, cancellation_check=cancellation_check
                ) as detection_stream:
                    file_type_info = self._detect_fits_file_type(detection_stream)
            if not file_type_info["is_event_list"]:
                return self.create_result(
                    success=False,
                    data=None,
                    message=f"Cannot load '{name}' as Event List: "
                    f"{file_type_info['error_message']}",
                    error=f"File type: {file_type_info['file_type']}",
                )

            # Create the reader
            if not isinstance(event_stream, str):
                _rewind(event_stream)
            columns = _event_columns_to_read(file_type_info, additional_columns)
            with _selection_reader(
                event_stream, fmt, file_type_info["details"], columns, cancellation_check
            ) as (reader, clock, aligned_gtis, timing_notes, observation):
                original_gti = reader.gti if aligned_gtis is None else aligned_gtis
                mjdref, mission, instr = observation

                total_events = _event_row_count(reader)
                _raise_if_cancelled(cancellation_check)

                has_gti = original_gti is not None and len(original_gti) > 0
                if time_origin == "gti_start" and not has_gti:
                    return self.create_result(
                        success=False, data=None,
                        message="Offsets require a first GTI. Choose absolute event times for this file.",
                        error="Missing GTI for relative time range",
                    )
                # Only legacy auto mode infers an origin from the numeric bounds.
                relative = has_gti and (
                    time_origin == "gti_start"
                    or (time_origin == "auto" and start_time < 1000 and end_time < 1000)
                )
                # Corrected intervals are already on the returned photon clock.
                converted = clock is not None and clock.changed
                offset = 0 if converted or aligned_gtis is not None or original_gti is None else reader.timezero
                if aligned_gtis is not None and len(aligned_gtis) == 0:
                    return self.create_result(
                        success=False, data=None, message="No common good time intervals",
                        error="Empty time range",
                    )
                if has_gti:
                    gti_start = float(original_gti[0, 0])
                    gti_end = float(original_gti[-1, 1])
                    total_duration = float(np.sum(original_gti[:, 1] - original_gti[:, 0]))

                    if relative:
                        abs_start = gti_start + start_time
                        abs_end = gti_start + end_time
                    else:
                        abs_start = start_time - offset
                        abs_end = end_time - offset

                    # Clamp to valid range
                    abs_start = max(abs_start, gti_start)
                    abs_end = min(abs_end, gti_end)
                else:
                    abs_start = start_time - offset
                    abs_end = end_time - offset
                    total_duration = 0.0

                if abs_start >= abs_end:
                    return self.create_result(
                        success=False,
                        data=None,
                        message=f"Invalid time range: start ({abs_start + offset}) >= end ({abs_end + offset})",
                        error="Invalid time range",
                    )

                time_intervals = [[abs_start, abs_end]]
                hdus = getattr(reader, "data_hdus", None)
                # Early 2.2 readers keep the selected HDU only.
                later_extension = (
                    hdus[1] is not reader.data_hdu if hdus is not None
                    else file_type_info["details"].get("extension_index", 1) != 1
                )
                absolute_clock = bool(offset) and not relative
                # Preserve the source rows for FITS null masks and energy unit
                # checks. Stingray's interval filter returns only the events.
                exact_slice = converted or original_gti is not None and len(original_gti) > 0 and (
                    aligned_gtis is not None or absolute_clock or later_extension
                    or bool(file_type_info["details"].get("nullable_columns"))
                    or bool(file_type_info["details"].get("energy_column"))
                    or reader.time_column.upper() != "TIME"
                    or (abs_start - gti_start < 1e-3 and gti_end - abs_end < 1e-3)
                )
                window = ([start_time, end_time] if absolute_clock
                          else [abs_start + offset, abs_end + offset])
                scan_required = (
                    original_gti is not None and len(original_gti) > 0
                    and (scan_all_times or _unordered_time_probes(reader, total_events, cancellation_check))
                )
                scanned_all_times = original_gti is None
                event_list = None
                if original_gti is None:
                    event_list, total_duration = _scan_fits_time_range(
                        event_stream, reader, clock, abs_start, abs_end, cancellation_check
                    )
                    if event_list is not None:
                        abs_start, abs_end = map(float, event_list.gti[0])
                        timing_notes.append(
                            "No GTI table was available. The selected window assumes "
                            "continuous exposure. Check for gaps before analysis."
                        )
                elif not scan_required and exact_slice:
                    event_list = _exact_fits_time_slice(
                        reader,
                        [start_time, end_time] if absolute_clock else time_intervals[0],
                        cancellation_check,
                        absolute=absolute_clock,
                        aligned_gtis=aligned_gtis,
                        clock=clock,
                    )
                elif not scan_required:
                    for filtered_events in reader.filter_at_time_intervals(time_intervals):
                        event_list = filtered_events
                        if event_list is not None:
                            _detach_fits_columns(event_list, columns)
                        break  # Only one interval

                if scan_required or (
                    original_gti is not None and event_list is not None
                    and _invalid_time_selection(event_list.time, window, cancellation_check)
                ):
                    intervals = cross_two_gtis(np.asarray(original_gti) + offset, [window])
                    event_list = None
                    if len(intervals):
                        event_list, _ = _scan_fits_time_range(
                            event_stream, reader, clock, intervals[0, 0], intervals[-1, 1],
                            cancellation_check, intervals=intervals,
                        )
                    exact_slice = True  # Intervals are already on the absolute clock.
                    scanned_all_times = True
                    if not scan_all_times:
                        timing_notes.append(
                            "Unordered photon times detected. Scanned the time column and "
                            "kept the matching rows in file order. Sort before timing analysis."
                        )

                if event_list is None or len(event_list.time) == 0:
                    return self.create_result(
                        success=False,
                        data=None,
                        message=f"No events found in time range [{start_time}, {end_time}]",
                        error="Empty time range",
                    )

                if not exact_slice and offset and original_gti is not None:
                    # A partial filter writes raw GTIs back onto shifted
                    # photons. A whole-file filter already shifted both.
                    # Re-derive from the original to avoid a double shift.
                    intervals = cross_two_gtis(original_gti, time_intervals)
                    event_list.gti = np.asarray(intervals) + offset

            # Keep the reader's split-epoch precision in scientific state.
            # Only the JSON summary may narrow the reference to binary64.
            event_list.mjdref = mjdref if mjdref is not None else 0.0
            if mission:
                event_list.mission = mission
            if instr:
                event_list.instr = instr

            response_warnings, failure = self._finish_partial_calibration(
                event_list, file_type_info["details"], rmf_source, cancellation_check
            )
            if failure is not None:
                return failure

            # Store user notes on the event list object
            if notes:
                event_list.notes = notes

            # Fix inverted GTI intervals (common with unsorted data)
            gti_was_fixed = self._fix_inverted_gti(event_list, cancellation_check=cancellation_check)

            _raise_if_cancelled(cancellation_check)

            # Validate GTI and collect warnings
            gti_warnings = self._validate_gti(
                event_list, cancellation_check=cancellation_check
            )
            gti_warnings[:0] = timing_notes
            if gti_was_fixed:
                gti_warnings.insert(
                    0, "GTI intervals were inverted and automatically fixed."
                )

            # Run comprehensive data quality validation
            validation_issues = self._validate_data_quality(
                event_list, cancellation_check=cancellation_check
            )

            # Calculate loaded duration
            # Keep the scientific selection at native precision while making
            # the public duration a JSON-serializable numeric scalar.
            loaded_duration = _to_python_float(abs_end - abs_start)

            summary = {
                "name": name,
                "n_events": len(event_list.time),
                "time_range": [
                    _to_python_float(event_list.time.min()),
                    _to_python_float(event_list.time.max()),
                ],
                "has_energy": event_list.energy is not None,
                "has_pi": event_list.pi is not None,
                "gti_count": _stored_interval_count(event_list),
                "gti_warnings": gti_warnings if gti_warnings else None,
                "validation_issues": validation_issues if validation_issues else None,
                "notes": notes if notes else None,
                "stingray_warnings": response_warnings,
                "lazy_loading_info": {
                    "method": "time_range",
                    "scanned_all_times": scanned_all_times,
                    "requested_range": [start_time, end_time],
                    "time_origin": time_origin,
                    "resolved_time_origin": "gti_start" if relative else "absolute",
                    "actual_range": [float(abs_start + offset), float(abs_end + offset)],
                    "loaded_duration": loaded_duration,
                    "total_file_duration": total_duration,
                    "total_file_events": total_events,
                    "events_loaded_percent": (len(event_list.time) / total_events * 100)
                    if total_events > 0
                    else 0,
                },
            }

            if time_origin != "auto":
                event_list.gti_selection = {
                    "operation": "fits_time_range",
                    "units": "s",
                    "time_origin": time_origin,
                    "requested_range": [start_time, end_time],
                    "actual_range": list(summary["lazy_loading_info"]["actual_range"]),
                    "scanned_all_times": scanned_all_times,
                }

            message = (
                f"Lazy loaded '{name}': {len(event_list.time)} events "
                f"({summary['lazy_loading_info']['events_loaded_percent']:.1f}% of file) "
                f"from time range [{start_time:.1f}s - {end_time:.1f}s]"
            )
            if gti_warnings:
                message += f" [GTI warnings: {len(gti_warnings)}]"
            if validation_issues:
                error_count = sum(
                    1 for v in validation_issues if v["severity"] == "error"
                )
                warn_count = sum(
                    1 for v in validation_issues if v["severity"] == "warning"
                )
                if error_count > 0:
                    message += f" [Data errors: {error_count}]"
                if warn_count > 0:
                    message += f" [Data warnings: {warn_count}]"

            return self._publish_loaded_events(
                name, event_list, summary, message, cancellation_check
            )

        except EventTableError as exc:
            return self.create_result(False, None, str(exc), error="invalid_event_table")
        except Exception:
            return self.create_result(
                success=False,
                data=None,
                message="The selected event time range could not be read",
                error="event_range_read_failed",
            )

    def load_event_list_by_event_count(
        self,
        file_path: str,
        name: str,
        start_index: int = 0,
        count: int = 10000,
        fmt: str = "ogip",
        notes: Optional[str] = None,
        file_grant: str | None = None,
        *,
        additional_columns: Optional[List[str]] = None,
        _file_source: GrantedReadFile | None = None,
        _rmf_source: GrantedReadFile | None = None,
        _cancellation_check=None,
    ) -> Dict[str, Any]:
        """Load an event slice after retaining the exact granted input."""
        fmt = require_input_event_format(fmt)
        name_error = validate_derived_name(name)
        if name_error:
            raise ValueError(name_error)
        with ExitStack() as stack:
            selected = stack.enter_context(
                _open_granted_source(file_path, file_grant, _file_source)
            )
            event_source = stack.enter_context(
                _partial_event_source(selected, fmt, _cancellation_check)
            )
            return self._load_event_list_by_event_count_from_stream(
                event_source,
                name,
                start_index,
                count,
                fmt,
                notes,
                _cancellation_check,
                additional_columns=additional_columns,
                rmf_source=_rmf_source,
            )

    def _load_event_list_by_event_count_from_stream(
        self,
        event_stream: BinaryIO | str,
        name: str,
        start_index: int,
        count: int,
        fmt: str,
        notes: Optional[str],
        cancellation_check=None,
        *,
        additional_columns=None,
        rmf_source=None,
    ) -> Dict[str, Any]:
        """
        Load a specific number of events using true lazy loading.

        Uses FITSTimeseriesReader slicing to load only the requested events
        without reading the entire file into memory.

        Args:
            file_path: Path to the FITS event file
            name: Name to assign to the loaded event list
            start_index: Starting event index (0-based)
            count: Number of events to load
            fmt: File format (only FITS formats supported for lazy loading)
            notes: Optional user notes/comments about this data

        Returns:
            Result dictionary with the sliced EventList
        """
        try:
            # Validate the name doesn't already exist
            if self.state.has_event_data(name):
                return self.create_result(
                    success=False,
                    data=None,
                    message=f"An event list with the name '{name}' already exists.",
                    error=None,
                )

            # Check format
            is_fits = fmt in ("ogip", "fits")
            if not is_fits:
                return self.create_result(
                    success=False,
                    data=None,
                    message=f"True lazy loading only supports FITS formats. Got: {fmt}",
                    error="Unsupported format for lazy loading",
                )

            # Detect file type before attempting to load
            if isinstance(event_stream, str):
                file_type_info = self._detect_fits_file_type(event_stream)
            else:
                with _cloned_stream(
                    event_stream, cancellation_check=cancellation_check
                ) as detection_stream:
                    file_type_info = self._detect_fits_file_type(detection_stream)
            if not file_type_info["is_event_list"]:
                return self.create_result(
                    success=False,
                    data=None,
                    message=f"Cannot load '{name}' as Event List: "
                    f"{file_type_info['error_message']}",
                    error=f"File type: {file_type_info['file_type']}",
                )

            # Create the reader
            if not isinstance(event_stream, str):
                _rewind(event_stream)
            columns = _event_columns_to_read(file_type_info, additional_columns)
            with _selection_reader(
                event_stream, fmt, file_type_info["details"], columns, cancellation_check
            ) as (reader, clock, aligned_gtis, timing_notes, observation):
                original_gti = reader.gti if aligned_gtis is None else aligned_gtis
                mjdref, mission, instr = observation

                total_events = _event_row_count(reader)
                _raise_if_cancelled(cancellation_check)

                if original_gti is not None and (len(original_gti) > 0 or aligned_gtis is not None):
                    total_duration = float(np.sum(original_gti[:, 1] - original_gti[:, 0]))
                else:
                    total_duration = _duration_without_gtis(
                        event_stream, total_events, cancellation_check, reader=reader
                    )

                # Validate indices
                if start_index < 0:
                    start_index = 0
                if start_index >= total_events:
                    return self.create_result(
                        success=False,
                        data=None,
                        message=f"Start index {start_index} exceeds total events {total_events}",
                        error="Invalid start index",
                    )

                end_index = min(start_index + count, total_events)
                actual_count = end_index - start_index
                if actual_count < total_events and original_gti is not None and len(original_gti):
                    timing_notes.append(
                        f"This row selection includes {actual_count:,} of {total_events:,} events. "
                        "Good-time rates divide selected counts by the source GTI durations. "
                        "Use a time range with verified exposure to measure a source rate."
                    )

                # Use slice to load only requested events
                event_list = _read_fits_rows(reader, slice(start_index, end_index), cancellation_check)

                if event_list is None or len(event_list.time) == 0:
                    return self.create_result(
                        success=False,
                        data=None,
                        message=f"No events found in range [{start_index}:{end_index}]",
                        error="Empty event range",
                    )

                if clock is not None and not isinstance(reader, GenericEventTable):
                    clock.apply(event_list, reader.data_hdu, start_index, cancellation_check)
                if aligned_gtis is not None:
                    event_list.gti = aligned_gtis

            # Keep the reader's split-epoch precision in scientific state.
            # Only the JSON summary may narrow the reference to binary64.
            event_list.mjdref = mjdref if mjdref is not None else 0.0
            if mission:
                event_list.mission = mission
            if instr:
                event_list.instr = instr

            response_warnings, failure = self._finish_partial_calibration(
                event_list, file_type_info["details"], rmf_source, cancellation_check
            )
            if failure is not None:
                return failure

            # Store user notes on the event list object
            if notes:
                event_list.notes = notes

            # Fix inverted GTI intervals (common with unsorted data)
            gti_was_fixed = self._fix_inverted_gti(event_list, cancellation_check=cancellation_check)

            _raise_if_cancelled(cancellation_check)

            # Validate GTI and collect warnings
            gti_warnings = self._validate_gti(
                event_list, cancellation_check=cancellation_check
            )
            gti_warnings[:0] = timing_notes
            if gti_was_fixed:
                gti_warnings.insert(
                    0, "GTI intervals were inverted and automatically fixed."
                )

            # Run comprehensive data quality validation
            validation_issues = self._validate_data_quality(
                event_list, cancellation_check=cancellation_check
            )

            summary = {
                "name": name,
                "n_events": len(event_list.time),
                "time_range": [
                    _to_python_float(event_list.time.min()),
                    _to_python_float(event_list.time.max()),
                ],
                "has_energy": event_list.energy is not None,
                "has_pi": event_list.pi is not None,
                "gti_count": _stored_interval_count(event_list),
                "gti_warnings": gti_warnings if gti_warnings else None,
                "validation_issues": validation_issues if validation_issues else None,
                "notes": notes if notes else None,
                "stingray_warnings": response_warnings,
                "lazy_loading_info": {
                    "method": "event_count",
                    "start_index": start_index,
                    "end_index": end_index,
                    "events_requested": count,
                    "events_loaded": actual_count,
                    "total_file_events": total_events,
                    "total_file_duration": total_duration,
                    "events_loaded_percent": (actual_count / total_events * 100)
                    if total_events > 0
                    else 0,
                },
            }

            message = (
                f"Lazy loaded '{name}': {actual_count} events "
                f"({summary['lazy_loading_info']['events_loaded_percent']:.1f}% of file) "
                f"from indices [{start_index}:{end_index}]"
            )
            if gti_warnings:
                message += f" [GTI warnings: {len(gti_warnings)}]"
            if validation_issues:
                error_count = sum(
                    1 for v in validation_issues if v["severity"] == "error"
                )
                warn_count = sum(
                    1 for v in validation_issues if v["severity"] == "warning"
                )
                if error_count > 0:
                    message += f" [Data errors: {error_count}]"
                if warn_count > 0:
                    message += f" [Data warnings: {warn_count}]"

            return self._publish_loaded_events(
                name, event_list, summary, message, cancellation_check
            )

        except EventTableError as exc:
            return self.create_result(False, None, str(exc), error="invalid_event_table")
        except Exception:
            return self.create_result(
                success=False,
                data=None,
                message="The selected event range could not be read",
                error="event_count_read_failed",
            )

    def get_file_metadata(
        self,
        file_path: str,
        fmt: str = "ogip",
        file_grant: str | None = None,
        *,
        _file_source: GrantedReadFile | None = None,
        _cancellation_check=None,
    ) -> Dict[str, Any]:
        """Inspect metadata only through the exact granted input."""
        fmt = require_input_event_format(fmt)
        with ExitStack() as stack:
            selected = stack.enter_context(
                _open_granted_source(file_path, file_grant, _file_source)
            )
            stream = stack.enter_context(
                _partial_event_source(selected, fmt, _cancellation_check)
            )
            return self._get_file_metadata_from_stream(
                stream, selected.size_bytes, fmt, cancellation_check=_cancellation_check
            )

    def _get_file_metadata_from_stream(
        self,
        file_stream: BinaryIO | str,
        file_size: int,
        fmt: str,
        *,
        cancellation_check=None,
    ) -> Dict[str, Any]:
        """
        Get metadata from a FITS file without loading the full data.

        Uses FITS headers, GTI tables and, when needed, bounded detector
        or endpoint reads to obtain metadata:
        - Total event count
        - Time range
        - GTI information
        - Mission/instrument info
        - Available columns

        This is useful for previewing large files before deciding
        what portion to load.

        Args:
            file_path: Path to the FITS event file
            fmt: File format

        Returns:
            Result dictionary with file metadata
        """
        try:
            _raise_if_cancelled(cancellation_check)
            # Check format
            is_fits = fmt in ("ogip", "fits")
            if not is_fits:
                return self.create_result(
                    success=False,
                    data=None,
                    message=f"Metadata preview only supports FITS formats. Got: {fmt}",
                    error="Unsupported format",
                )

            file_size_mb = file_size / (1024**2)
            file_size_gb = file_size / (1024**3)

            # Read metadata directly from FITS headers - NO full data loading!
            # This is much faster than using FITSTimeseriesReader for large files
            total_events = 0
            time_min = None
            time_max = None
            time_range_from_rows = False
            available_columns = []
            mjdref = 0.0
            mission = None
            instr = None
            original_gti = None
            clock = None

            if not isinstance(file_stream, str):
                _rewind(file_stream)
            with fits.open(file_stream, memmap=isinstance(file_stream, str)) as hdulist:
                events_hdu = _preview_event_hdu(hdulist)

                if events_hdu is not None:
                    # Get row count from header (NAXIS2) - no data loading!
                    total_events = events_hdu.header.get("NAXIS2", 0)
                    available_columns = [col.name for col in events_hdu.columns]

                    # Get MJDREF from header
                    mjdref = events_hdu.header.get("MJDREF", 0.0)
                    if mjdref == 0.0:
                        # Some files split MJDREF into integer and fractional parts
                        mjdrefi = events_hdu.header.get("MJDREFI", 0)
                        mjdreff = events_hdu.header.get("MJDREFF", 0.0)
                        mjdref = mjdrefi + mjdreff

                    # Get mission/instrument from header
                    primary = hdulist[0].header
                    mission = (
                        events_hdu.header.get("TELESCOP") or events_hdu.header.get("MISSION")
                        or primary.get("TELESCOP") or primary.get("MISSION")
                    )
                    instr = events_hdu.header.get("INSTRUME") or primary.get("INSTRUME")

                    # Get time range from header keywords if available (fast!)
                    tstart = events_hdu.header.get("TSTART", None)
                    tstop = events_hdu.header.get("TSTOP", None)
                    if "TIME" in {name.upper() for name in available_columns}:
                        clock = EventClock.from_hdu(events_hdu)
                        if clock is not None:
                            tstart = clock.keyword_seconds(events_hdu.header, "TSTART")
                            tstop = clock.keyword_seconds(events_hdu.header, "TSTOP")

                    if tstart is not None and tstop is not None:
                        time_min = float(tstart)
                        time_max = float(tstop)
                    elif total_events > 0:
                        # Slice the rows first. Extracting a scaled TIME column
                        # before slicing can convert the entire table in memory.
                        first = events_hdu.data[:1]["TIME"]
                        last = events_hdu.data[-1:]["TIME"]
                        if clock is not None:
                            first, last = clock.seconds(first), clock.seconds(last)
                        time_min, time_max = sorted((float(first[0]), float(last[0])))
                        time_range_from_rows = True

                # A detector can first appear after the upstream 100-row
                # probe. Use the same mission and clock rules as the import
                # before suggesting absolute or GTI-relative time bounds.
                detector_gtis = events_hdu is not None and any(
                    re.search(r"GTI[0-9]{2}", hdu.name.upper()) for hdu in hdulist
                )
                if not detector_gtis:
                    original_gti = _preview_gtis(hdulist, events_hdu, clock, cancellation_check)

            _raise_if_cancelled(cancellation_check)
            if detector_gtis:
                with _partial_fits_reader(file_stream, data_kind="times") as reader:
                    original_gti = _fits_event_gtis(
                        reader, cancellation_check=cancellation_check
                    )
            _raise_if_cancelled(cancellation_check)

            # Calculate duration
            duration = (
                (time_max - time_min)
                if (time_min is not None and time_max is not None)
                else 0.0
            )

            # GTI info
            gti_count = len(original_gti) if original_gti is not None else 0
            total_gti_time = None
            if original_gti is not None and len(original_gti) > 0:
                total_gti_time = float(np.sum(original_gti[:, 1] - original_gti[:, 0]))

            # Determine risk level for loading
            if file_size_gb > 10:
                risk_level = "critical"
            elif file_size_gb > 5:
                risk_level = "risky"
            elif file_size_gb > 1:
                risk_level = "caution"
            else:
                risk_level = "safe"

            metadata = {
                "file_size_mb": file_size_mb,
                "file_size_gb": file_size_gb,
                "risk_level": risk_level,
                "total_events": total_events,
                "time_range": [time_min, time_max],
                "time_range_from_rows": time_range_from_rows,
                "duration": duration,
                "gti_count": gti_count,
                "total_gti_time": total_gti_time,
                "gti_list": (
                    [
                        [_to_python_float(g[0]), _to_python_float(g[1])]
                        for g in original_gti
                    ]
                    if original_gti is not None
                    else None
                ),
                "mjdref": _to_python_float(mjdref),
                "mission": mission,
                "instrument": instr,
                "available_columns": available_columns,
                "recommended_loading": self._recommend_loading_strategy(
                    total_events, file_size_gb, risk_level
                ),
            }

            if time_range_from_rows and gti_count == 0:
                # Row times are inclusive samples. Only the suggested half-open
                # selection needs a successor, not the reported span or GTIs.
                metadata["suggested_time_range"] = [
                    time_min, min(time_min + 100, float(np.nextafter(time_max, np.inf))),
                ]
            return self.create_result(
                success=True,
                data=metadata,
                message=f"Metadata retrieved: {total_events} events, {file_size_mb:.1f} MB, {gti_count} GTI",
            )

        except InterruptedError:
            return self.create_result(
                success=False,
                data=None,
                message="File metadata preview cancelled",
                error="metadata_cancelled",
            )
        except EventTableError as exc:
            return self.create_result(False, None, str(exc), error="invalid_event_table")
        except Exception:
            return self.create_result(
                success=False,
                data=None,
                message="The selected file metadata could not be read",
                error="metadata_read_failed",
            )

    def _recommend_loading_strategy(
        self,
        total_events: int,
        file_size_gb: float,
        risk_level: str,
    ) -> Dict[str, Any]:
        """
        Recommend a loading strategy based on file characteristics.

        Returns recommendations for how to load the file efficiently.

        Strategies:
        - 'full': Safe to load the entire file
        - 'time_range': Use partial loading by time range
        - 'event_count': Use partial loading by event count (for very large files)
        """
        recommendations = {
            "can_load_full": risk_level in ["safe"],
            "recommend_lazy": risk_level in ["caution", "risky", "critical"],
            "suggested_chunk_size": None,
            "suggested_time_chunk": None,
            "strategy": "full",
        }

        if risk_level == "critical":
            # Very large file (>10GB) - must use partial loading
            recommendations["strategy"] = "event_count"
            recommendations["suggested_chunk_size"] = min(
                100000, max(1000, total_events // 10)
            )
            recommendations["suggested_time_chunk"] = 100.0  # seconds
        elif risk_level == "risky":
            # Large file (5-10GB) - strongly recommend partial loading
            recommendations["strategy"] = "time_range"
            recommendations["suggested_chunk_size"] = min(
                500000, max(10000, total_events // 5)
            )
            recommendations["suggested_time_chunk"] = 500.0
        elif risk_level == "caution":
            # Medium file (1-5GB) - partial loading recommended
            recommendations["strategy"] = "time_range"
            recommendations["suggested_chunk_size"] = min(
                1000000, max(50000, total_events // 2)
            )
            recommendations["suggested_time_chunk"] = 1000.0
        else:
            # Small file (<1GB) - safe to load fully
            recommendations["strategy"] = "full"

        return recommendations

    # =========================================================================
    # BATCH LOADING METHODS
    # Load multiple files in parallel using ThreadPoolExecutor
    # =========================================================================

    def _get_risk_level(self, ram_percent: float) -> str:
        """Determine risk level based on RAM usage percentage."""
        if ram_percent > 80:
            return "critical"
        elif ram_percent > 50:
            return "risky"
        elif ram_percent > 30:
            return "caution"
        else:
            return "safe"

    def check_batch_file_size(
        self,
        files: List[Dict[str, str]],
        *,
        _file_sources: List[GrantedReadFile] | None = None,
    ) -> Dict[str, Any]:
        """Check a bounded batch after atomically pinning every selected input."""
        try:
            with ExitStack() as stack:
                sources: List[GrantedReadFile] = []
                for index, item in enumerate(files):
                    retained = (
                        _file_sources[index] if _file_sources is not None else None
                    )
                    sources.append(
                        stack.enter_context(
                            _open_granted_source(
                                item["file_path"],
                                item.get("file_grant"),
                                retained,
                            )
                        )
                    )

                memory_info = self._get_memory_info()
                available_ram_mb = memory_info["available_mb"]
                files_info = []
                total_size_mb = 0.0
                total_estimated_ram_mb = 0.0

                for item, source in zip(files, sources):
                    size_bytes = source.size_bytes
                    size_mb = size_bytes / (1024**2)
                    suffix = source.path.suffix.lower()
                    fmt = (
                        "fits"
                        if suffix in {".fits", ".fit", ".fts", ".evt", ".gz"}
                        else "hdf5"
                        if suffix in {".hdf5", ".h5"}
                        else "fits"
                    )
                    estimated_ram_mb = self._estimate_memory_usage(size_bytes, fmt) / (
                        1024**2
                    )
                    ram_percent = (
                        estimated_ram_mb / available_ram_mb * 100
                        if available_ram_mb > 0
                        else 100
                    )
                    files_info.append(
                        {
                            "file_name": source.path.name,
                            "size_bytes": size_bytes,
                            "size_mb": round(size_mb, 1),
                            "estimated_ram_mb": round(estimated_ram_mb, 1),
                            "ram_percent": round(ram_percent, 1),
                            "risk_level": self._get_risk_level(ram_percent),
                        }
                    )
                    total_size_mb += size_mb
                    total_estimated_ram_mb += estimated_ram_mb

                total_ram_percent = (
                    total_estimated_ram_mb / available_ram_mb * 100
                    if available_ram_mb > 0
                    else 100
                )
                return self.create_result(
                    success=True,
                    data={
                        "files": files_info,
                        "total": {
                            "size_mb": round(total_size_mb, 1),
                            "estimated_ram_mb": round(total_estimated_ram_mb, 1),
                            "ram_percent": round(total_ram_percent, 1),
                            "risk_level": self._get_risk_level(total_ram_percent),
                        },
                        "available_ram_mb": round(available_ram_mb, 1),
                        "file_count": len(files),
                        "recommend_partial_loading": total_ram_percent > 30,
                    },
                    message=(
                        f"Checked {len(files)} files: {total_size_mb:.1f} MB total, "
                        f"~{total_ram_percent:.0f}% of available RAM"
                    ),
                )
        except Exception:
            return self.create_result(
                success=False,
                data=None,
                message="The selected batch sizes could not be checked",
                error="batch_size_check_failed",
            )

    def load_batch_event_lists(
        self,
        files: List[Dict[str, Any]],
        use_same_settings: bool = True,
        shared_fmt: str = "ogip",
        shared_rmf_file: Optional[str] = None,
        shared_rmf_grant: Optional[str] = None,
        shared_additional_columns: Optional[List[str]] = None,
        shared_high_precision: bool = False,
        shared_skip_checks: bool = False,
        shared_use_partial_loading: bool = False,
        shared_partial_mode: str = "time_range",
        shared_time_range_start: Optional[float] = None,
        shared_time_range_end: Optional[float] = None,
        shared_event_start_index: Optional[int] = None,
        shared_event_count: Optional[int] = None,
        max_workers: Optional[int] = None,
        *,
        shared_time_origin: TimeOrigin = "auto",
        _file_sources: List[GrantedReadFile] | None = None,
        _rmf_sources: List[GrantedReadFile | None] | None = None,
        _shared_rmf_source: GrantedReadFile | None = None,
        _cancellation_check=None,
        _on_file_complete: Callable[[Dict[str, Any]], None] | None = None,
    ) -> Dict[str, Any]:
        """Pin an entire batch before loading and never reopen selected paths."""
        require_time_origin(shared_time_origin)
        files, shared_fmt = require_batch_input_formats(files, shared_fmt)
        for item in files:
            name_error = validate_derived_name(item.get("name", ""))
            if name_error:
                raise ValueError(name_error)
        start_time = time.time()
        if not files:
            return self.create_result(
                success=False, message="No files provided for batch loading"
            )

        names = [item.get("name", "") for item in files]
        duplicate_names = sorted({name for name in names if names.count(name) > 1})
        if duplicate_names:
            return self.create_result(
                success=False, message=f"Duplicate names in request: {duplicate_names}"
            )
        existing_names = [
            name for name in names if name and self.state.has_event_data(name)
        ]
        if existing_names:
            return self.create_result(
                success=False, message=f"Names already exist in state: {existing_names}"
            )
        if (shared_rmf_file is None) != (shared_rmf_grant is None) and (
            _shared_rmf_source is None
        ):
            raise ValueError(
                "shared_rmf_file and shared_rmf_grant must be provided together"
            )

        with ExitStack() as stack:
            retained_files: List[GrantedReadFile] = []
            retained_rmfs: List[GrantedReadFile | None] = []
            for index, item in enumerate(files):
                private_source = (
                    _file_sources[index] if _file_sources is not None else None
                )
                retained_files.append(
                    stack.enter_context(
                        _open_granted_source(
                            item["file_path"],
                            item.get("file_grant"),
                            private_source,
                        )
                    )
                )

            shared_source = None
            if shared_rmf_file is not None or _shared_rmf_source is not None:
                shared_source = stack.enter_context(
                    _open_granted_source(
                        shared_rmf_file or "<retained RMF>",
                        shared_rmf_grant,
                        _shared_rmf_source,
                    )
                )

            for index, item in enumerate(files):
                private_rmf = _rmf_sources[index] if _rmf_sources is not None else None
                if use_same_settings:
                    retained_rmfs.append(shared_source)
                    continue
                rmf_path = item.get("rmf_file")
                rmf_grant = item.get("rmf_grant")
                if (rmf_path is None) != (rmf_grant is None) and private_rmf is None:
                    raise ValueError("rmf_file and rmf_grant must be provided together")
                if rmf_path is None and private_rmf is None:
                    retained_rmfs.append(None)
                else:
                    retained_rmfs.append(
                        stack.enter_context(
                            _open_granted_source(
                                rmf_path or "<retained RMF>",
                                rmf_grant,
                                private_rmf,
                            )
                        )
                    )

            formats = shared_batch_formats(files, shared_fmt) if use_same_settings else []

            def load_single(index: int) -> Dict[str, Any]:
                item = files[index]
                name = item["name"]
                if use_same_settings:
                    fmt = formats[index]
                    rmf_path = shared_rmf_file
                    columns = shared_additional_columns
                    high_precision = shared_high_precision
                    skip_checks = shared_skip_checks
                    use_partial = shared_use_partial_loading
                    partial_mode = shared_partial_mode
                    time_origin = shared_time_origin
                    range_start = shared_time_range_start
                    range_end = shared_time_range_end
                    event_start = shared_event_start_index
                    event_count = shared_event_count
                else:
                    fmt = item.get("fmt", "ogip")
                    rmf_path = item.get("rmf_file")
                    columns = item.get("additional_columns")
                    high_precision = bool(item.get("high_precision", False))
                    skip_checks = bool(item.get("skip_checks", False))
                    use_partial = bool(item.get("use_partial_loading", False))
                    partial_mode = item.get("partial_mode", "time_range")
                    time_origin = item.get("time_origin", "auto")
                    range_start = item.get("time_range_start")
                    range_end = item.get("time_range_end")
                    event_start = item.get("event_start_index")
                    event_count = item.get("event_count")
                notes = item.get("notes")

                try:
                    if use_partial and partial_mode == "time_range":
                        if range_start is None or range_end is None:
                            raise ValueError(
                                "Partial time-range loading requires both endpoints"
                            )
                        result = self.load_event_list_by_time_range(
                            item["file_path"],
                            name,
                            range_start,
                            range_end,
                            fmt,
                            notes,
                            scan_all_times=item.get("scan_all_times", False),
                            time_origin=time_origin,
                            additional_columns=columns,
                            _rmf_source=retained_rmfs[index],
                            _file_source=retained_files[index],
                            _cancellation_check=_cancellation_check,
                        )
                    elif use_partial:
                        result = self.load_event_list_by_event_count(
                            item["file_path"],
                            name,
                            event_start or 0,
                            event_count or 10000,
                            fmt,
                            notes,
                            additional_columns=columns,
                            _rmf_source=retained_rmfs[index],
                            _file_source=retained_files[index],
                            _cancellation_check=_cancellation_check,
                        )
                    else:
                        result = self.load_event_list(
                            item["file_path"],
                            name,
                            fmt=fmt,
                            rmf_file=rmf_path,
                            additional_columns=columns,
                            high_precision=high_precision,
                            skip_checks=skip_checks,
                            notes=notes,
                            _file_source=retained_files[index],
                            _rmf_source=retained_rmfs[index],
                            _cancellation_check=_cancellation_check,
                        )
                    return {
                        "success": bool(result.get("success")),
                        "name": name,
                        "data": result.get("data"),
                        "message": result.get("message"),
                        "error": result.get("error") or result.get("message"),
                    }
                except Exception:
                    return {
                        "success": False,
                        "name": name,
                        "error": "The selected file could not be loaded",
                    }

            worker_count = max_workers or min(os.cpu_count() or 4, len(files), 8)
            worker_count = max(1, min(worker_count, len(files), 8))
            # One shared seekable RMF stream must never be consumed concurrently.
            if shared_source is not None:
                worker_count = 1

            successful: List[Dict[str, Any]] = []
            failed: List[Dict[str, Any]] = []
            with ThreadPoolExecutor(max_workers=worker_count) as executor:
                _raise_if_cancelled(_cancellation_check)
                futures = {
                    executor.submit(load_single, index): index
                    for index in range(len(files))
                }
                for future in as_completed(futures):
                    _raise_if_cancelled(_cancellation_check)
                    result = future.result()
                    if result["success"]:
                        normalized = {
                            "success": True,
                            "name": result["name"],
                            "data": result.get("data"),
                        }
                        successful.append(
                            {**normalized, "message": result.get("message")}
                        )
                    else:
                        normalized = {
                            "success": False,
                            "name": result["name"],
                            "error": result.get("error") or "Unknown error",
                        }
                        failed.append(normalized)
                    if _on_file_complete is not None:
                        _on_file_complete(normalized)

            total_time_ms = (time.time() - start_time) * 1000
            total_events = sum(
                item.get("data", {}).get("n_events", 0) if item.get("data") else 0
                for item in successful
            )
            return self.create_result(
                success=not failed,
                data={
                    "successful": successful,
                    "failed": failed,
                    "summary": {
                        "total_files": len(files),
                        "success_count": len(successful),
                        "failure_count": len(failed),
                        "total_events_loaded": total_events,
                        "total_time_ms": round(total_time_ms, 1),
                        "workers_used": worker_count,
                    },
                },
                message=(
                    f"Loaded {len(successful)}/{len(files)} files "
                    f"({total_events:,} total events) in {total_time_ms:.0f}ms"
                ),
            )

    async def load_batch_event_lists_stream(
        self,
        files: List[Dict[str, Any]],
        use_same_settings: bool = True,
        shared_fmt: str = "ogip",
        shared_rmf_file: Optional[str] = None,
        shared_rmf_grant: Optional[str] = None,
        shared_additional_columns: Optional[List[str]] = None,
        shared_high_precision: bool = False,
        shared_skip_checks: bool = False,
        shared_use_partial_loading: bool = False,
        shared_partial_mode: str = "time_range",
        shared_time_range_start: Optional[float] = None,
        shared_time_range_end: Optional[float] = None,
        shared_event_start_index: Optional[int] = None,
        shared_event_count: Optional[int] = None,
        max_workers: Optional[int] = None,
        *,
        shared_time_origin: TimeOrigin = "auto",
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """Stream one redacted completion event as each file finishes."""
        # Format policy is an admission decision, not a runtime SSE failure.
        # Preserve fail-fast behavior before any worker or native I/O exists.
        require_time_origin(shared_time_origin)
        files, shared_fmt = require_batch_input_formats(files, shared_fmt)
        cancellation_signal = threading.Event()
        loop = asyncio.get_running_loop()
        completion_queue: asyncio.Queue[Dict[str, Any] | object] = asyncio.Queue(
            maxsize=len(files) + 1
        )
        terminal = object()

        def enqueue(item: Dict[str, Any] | object) -> None:
            loop.call_soon_threadsafe(completion_queue.put_nowait, item)

        def run_loader() -> Dict[str, Any]:
            try:
                return self.load_batch_event_lists(
                    files,
                    use_same_settings,
                    shared_fmt,
                    shared_rmf_file,
                    shared_rmf_grant,
                    shared_additional_columns,
                    shared_high_precision,
                    shared_skip_checks,
                    shared_use_partial_loading,
                    shared_partial_mode,
                    shared_time_range_start,
                    shared_time_range_end,
                    shared_event_start_index,
                    shared_event_count,
                    max_workers,
                    shared_time_origin=shared_time_origin,
                    _cancellation_check=cancellation_signal.is_set,
                    _on_file_complete=enqueue,
                )
            finally:
                enqueue(terminal)

        worker = asyncio.create_task(asyncio.to_thread(run_loader))

        async def drain_worker() -> None:
            cancellation_signal.set()
            while not worker.done():
                try:
                    await asyncio.shield(worker)
                except asyncio.CancelledError:
                    continue
                except BaseException:
                    break
            try:
                worker.result()
            except BaseException:
                pass

        completed = 0
        try:
            while True:
                item = await completion_queue.get()
                if item is terminal:
                    break
                completed += 1
                success = bool(item.get("success"))
                event = {
                    "type": "file_complete",
                    "name": item.get("name", ""),
                    "success": success,
                    "completed": completed,
                    "total": len(files),
                }
                if success:
                    event["data"] = item.get("data")
                else:
                    event["error"] = item.get(
                        "error", "The selected file could not be loaded"
                    )
                yield event
                await asyncio.sleep(0)
            try:
                result = await asyncio.shield(worker)
            except Exception:
                yield {
                    "type": "error",
                    "error": "The selected batch could not be admitted or loaded",
                }
                return
        finally:
            await drain_worker()
        if result.get("data") is None:
            yield {
                "type": "error",
                "error": result.get("message") or "Batch load failed",
            }
            return

        data = result["data"]
        summary = data["summary"]
        yield {
            "type": "complete",
            "total_time_ms": summary["total_time_ms"],
            "success_count": summary["success_count"],
            "failure_count": summary["failure_count"],
            "total_events": summary["total_events_loaded"],
            "workers_used": summary["workers_used"],
        }
