"""Generic event tables and the separate clock and GTI records in Explorer FITS."""

import numpy as np
from astropy.io import fits
from astropy.table import Table

from .event_gti_clock import EventClock, gti_factors, gti_seconds, same_time_reference
from .event_tables import EventTableError, EventTableReader
from .fits_nulls import check_gti_boundaries, missing_codes
from .lightcurve_files import _header_number
from .lightcurve_fits_metadata import read_explorer_metadata


def _check_cancelled(check):
    if check is not None and check():
        raise InterruptedError("The data operation was cancelled")


def _valid_checksums(hdu, cancellation_check, *, block_bytes=4 << 20):
    """Check an untouched Explorer HDU in a single pass over its stored bytes."""
    info = hdu.fileinfo()
    header = hdu.header
    # Retain native verification for header-only checks and versions without
    # Astropy's incremental FITS sum or header encoder.
    if (
        info is None
        or not info["datSpan"]
        or "DATASUM" not in header
        or not hasattr(hdu, "_compute_checksum")
        or not hasattr(hdu, "_calculate_checksum")
    ):
        return hdu.verify_checksum() != 0 and hdu.verify_datasum() != 0
    if block_bytes <= 0 or block_bytes % 4:
        raise ValueError("A checksum block must contain whole 32-bit words")
    # Astropy's verify_checksum and verify_datasum each read the entire
    # table. Use the same functions on aligned blocks, including pad bytes,
    # before accessing any decoded columns. Restore the lazy HDU cursor.
    stream = info["file"]
    position = stream.tell()
    total = 0
    remaining = info["datSpan"]
    try:
        stream.seek(info["datLoc"])
        while remaining:
            _check_cancelled(cancellation_check)
            size = min(block_bytes, remaining)
            data = stream.read(size)
            if len(data) != size:
                return False
            total = hdu._compute_checksum(np.frombuffer(data, dtype=np.uint8), total)
            remaining -= size
    finally:
        stream.seek(position)
    _check_cancelled(cancellation_check)
    return int(header["DATASUM"]) == total and (
        "CHECKSUM" not in header or hdu._calculate_checksum(total) == header["CHECKSUM"]
    )


def _explorer_metadata(hdus, cancellation_check):
    # Only the exported scientific fields below may enter the EventList.
    # An export history records prior identities, never a new workspace ID.
    for hdu in hdus:
        _check_cancelled(cancellation_check)
        if not _valid_checksums(hdu, cancellation_check):
            raise EventTableError("Explorer FITS checksum verification failed.")
    saved = read_explorer_metadata(hdus)
    if saved is None:
        raise EventTableError(
            "Expected one Explorer v1 FITS metadata record up to 1 MiB."
        )
    if saved.get("extended_precision"):
        raise EventTableError(
            "Split precision FITS values require the original project."
        )
    history = saved.get("event_export_history", [])
    if not isinstance(history, list) or not all(
        isinstance(row, dict)
        and row.keys() == {"name", "result_id", "backend_session_id"}
        and all(isinstance(value, str) for value in row.values())
        for row in history
    ):
        raise EventTableError("Invalid Explorer event export history.")
    return saved


def _intervals(hdus, header, clock, saved, cancellation_check):
    tables = [hdu for hdu in hdus if hdu.name in ("GTI", "STDGTI")]
    expected = saved.get("gti_status")
    if (
        len(tables) > 1
        or (expected == "present" and not tables)
        or (expected == "missing" and tables)
    ):
        raise EventTableError(
            "Missing or ambiguous GTI table in the generic FITS file."
        )
    if not tables:
        return None
    (hdu,) = tables
    if not isinstance(hdu, fits.BinTableHDU) or not same_time_reference(
        header, hdu.header
    ):
        raise EventTableError("The event and GTI tables need the same time reference.")
    if any("residual" in name.lower() for name in hdu.columns.names):
        raise EventTableError(
            "Split precision FITS values require the original project."
        )
    check_gti_boundaries(hdu, EventTableError, cancellation_check)
    conversion = gti_factors(hdu, header.get("TIMEUNIT", "s"), clock.offset)
    if conversion is None:
        raise EventTableError("Unsupported generic FITS GTI units.")
    intervals = gti_seconds(hdu, *conversion)
    if "gti" in saved and not np.array_equal(
        intervals, np.asarray(saved["gti"]).reshape(-1, 2)
    ):
        raise EventTableError("The GTI table disagrees with the exported observation.")
    return intervals


class GenericEventTable:
    """A single event table on an open private FITS snapshot."""

    def __init__(self, hdus, cancellation_check):
        candidates = [
            hdu
            for hdu in hdus
            if isinstance(hdu, fits.BinTableHDU)
            and "TIME" in {name.upper() for name in hdu.columns.names}
        ]
        if len(candidates) != 1:
            raise EventTableError(
                "Choose a generic FITS file with one event time table."
            )
        (hdu,) = candidates
        header = hdu.header
        explorer = (
            header.get("HDUCLASS") == "STINGRAY"
            and header.get("HDUCLAS1") == "GENERIC"
            and hdu.name == "EVENTS"
        )
        saved = _explorer_metadata(hdus, cancellation_check) if explorer else {}
        names = {name.lower(): name for name in hdu.columns.names}
        if len(names) != len(hdu.columns.names) or any(
            key.startswith("time_residual") for key in names
        ):
            raise EventTableError(
                "Ambiguous event columns or split precision time values."
            )
        clock = EventClock.from_hdu(hdu, names["time"])
        if clock is None:
            raise EventTableError("Unsupported generic FITS time unit.")
        _check_cancelled(cancellation_check)
        # Discard FITS structural cards. Use column units first, then the
        # header time unit. TIMEDEL is independent of the TIME column unit.
        meta = {
            key: saved[key]
            for key in (
                "mission",
                "instr",
                "mode",
                "timesys",
                "timeref",
                "ephem",
                "energy_calibration",
                "event_export_history",
                "event_lineage",
                "energy_unit",
                "notes",
            )
            if key in saved
        }
        for field, card in (
            ("mission", "TELESCOP"),
            ("instr", "INSTRUME"),
            ("timesys", "TIMESYS"),
            ("timeref", "TIMEREF"),
            ("ephem", "PLEPHEM"),
        ):
            label = header.get(card)
            if field == "mission" and label is None:
                label = header.get("MISSION")
            if label is not None:
                if (
                    field in meta
                    and str(meta[field]).strip().lower()
                    != str(label).strip().lower()
                ):
                    raise EventTableError(
                        "Conflicting generic FITS observation labels."
                    )
                meta[field] = label
            elif field in ("mission", "instr") and field not in meta:
                # Descriptive mission/instrument labels can live in PRIMARY.
                # Preserve them when the event table has no own label.
                primary = hdus[0].header
                label = primary.get(card)
                if field == "mission" and label is None:
                    label = primary.get("MISSION")
                if label is not None:
                    meta[field] = label
        epoch = _header_number(header, "MJDREF")
        if epoch is not None:
            meta["mjdref"] = epoch
        width = clock.keyword_seconds(header, "TIMEDEL")
        if width is not None:
            meta.update(dt=width, dt_unit="s")
        if not hdu.columns[names["time"]].unit:
            meta["time_unit"] = header.get("TIMEUNIT", "s")
        intervals = _intervals(hdus, header, clock, saved, cancellation_check)
        if intervals is not None:
            meta.update(gti=intervals, gti_time_unit="s")
        self.data_hdu = hdu
        self.names = names
        self.time_column = names["time"]
        self.clock = clock
        self.gti = intervals
        self.meta = meta

    def read(self, rows, cancellation_check):
        _check_cancelled(cancellation_check)
        hdu = self.data_hdu
        if rows is not None:
            # Slice the FITS records before asking Astropy to decode columns.
            # Only selected rows may outlive the private memory map.
            hdu = fits.BinTableHDU(data=hdu.data[rows], header=hdu.header)
        table = Table.read(hdu, format="fits")
        for key, name in self.names.items():
            column = hdu.data.columns[name]
            if column.null is not None and column.format.dtype.base.kind in "iu":
                # Astropy compares TNULL with decoded values. A valid physical
                # channel may equal the stored code of a different channel.
                mask = missing_codes(hdu, name, slice(None), cancellation_check)
                table[name].mask = False if mask is None else mask
            if name != key:
                table.rename_column(name, key)
        if rows is not None:
            table = table.copy(copy_data=True)
        table.meta = self.meta.copy()
        _check_cancelled(cancellation_check)
        events = EventTableReader.from_astropy_table(table)
        clock = self.clock
        if clock.offset:
            events.time = np.asarray(events.time, dtype=np.longdouble) + clock.offset
        return events


def read_generic_events(source, *, cancellation_check=None):
    """Use Stingray's table conversion, without forwarding OGIP-only arguments."""
    with fits.open(source, memmap=False) as hdus:
        return GenericEventTable(hdus, cancellation_check).read(
            None, cancellation_check
        )
