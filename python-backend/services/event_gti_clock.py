"""Align OGIP good-time tables to the event clock on the private FITS snapshot."""

from dataclasses import dataclass
import re

import numpy as np
from astropy.io import fits
from stingray.gti import cross_gtis, get_gti_extensions_from_pattern, get_gti_from_hdu

from .fits_nulls import check_gti_boundaries
from .lightcurve_files import _header_number


class EventTableError(ValueError):
    """Fixed, user-facing guidance without paths or input values."""


ALIGNED_GTI_NOTE = (
    "Applied the GTI table's own time offset or units before intersecting intervals "
    "on the event clock. Verify the resulting GTIs before analysis."
)
CONVERTED_NOTE = (
    "Converted photon times and resolution to seconds using the event column unit, "
    "header units and time offset. The stored FITS header retains the original units."
)
UNVERIFIED_NOTE = (
    "The event and GTI clocks could not be reconciled. The original reader values "
    "were retained. Check time units, reference epoch and time system before analysis."
)


# Use integer ratios so e.g. exact millisecond boundaries are divided
# directly instead of being multiplied by a rounded reciprocal.
_SECONDS = {
    "s": (1, 1),
    "sec": (1, 1),
    "ms": (1, 1000),
    "us": (1, 1000000),
    "ns": (1, 1000000000),
    "ks": (1000, 1),
    "d": (86400, 1),
}


def _seconds_per(unit):
    return _SECONDS.get(str(unit).strip())


def _event_columns(hdu):
    # After row access, hdu.columns would cache the live column definitions
    # on the HDU. Astropy then copies every retained column when the first
    # mapped window is released. Read metadata from the loaded rows directly.
    return hdu.data.columns if "data" in vars(hdu) else hdu.columns


@dataclass(frozen=True)
class EventClock:
    """Keep the original column and keyword scales distinct until conversion."""

    column: str
    column_scale: tuple[int, int]
    header_scale: tuple[int, int]
    offset: np.longdouble
    split_zero: bool
    missing_centering: bool

    @classmethod
    def from_hdu(cls, hdu, column="TIME", *, reader_zero=None):
        header = hdu.header
        unit = header.get("TIMEUNIT", "s")
        header_scale = _seconds_per(unit)
        column_scale = _seconds_per(_event_columns(hdu)[column].unit or unit)
        if header_scale is None or column_scale is None:
            return None
        zero = _header_number(header, "TIMEZERO")
        split_zero = zero is not None and header.get("TIMEZERO") is None
        zero = np.longdouble(0) if zero is None else zero
        if "TIMEPIXR" in header:
            zero += (np.longdouble(0.5) - np.longdouble(header["TIMEPIXR"])) * np.longdouble(
                header.get("TIMEDEL", 0)
            )
        # Older Stingray readers return the leading edge for TIMEPIXR=0.
        # Compare actual offsets so newer readers never shift a photon twice.
        missing_centering = (
            reader_zero is not None and "TIMEPIXR" in header and reader_zero != zero
        )
        return cls(
            column, column_scale, header_scale,
            zero * header_scale[0] / header_scale[1], split_zero, missing_centering,
        )

    @property
    def changed(self):
        return (
            self.split_zero or self.missing_centering
            or self.header_scale != (1, 1) or self.column_scale != (1, 1)
        )

    def seconds(self, raw):
        # Convert the FITS column before adding the offset. Subtracting a
        # large offset from already shifted photons can lose close pairs.
        values = np.array(raw, dtype=np.longdouble, copy=True)
        values *= self.column_scale[0]
        values /= self.column_scale[1]
        values += self.offset
        return values

    def keyword_seconds(self, header, key):
        value = _header_number(header, key)
        if value is None:
            return None
        return value * self.header_scale[0] / self.header_scale[1]

    def observation_bound(self, hdu, key):
        value = self.keyword_seconds(hdu.header, key)
        if value is not None or not hdu.header["NAXIS2"]:
            return value
        rows = hdu.data[:1] if key == "TSTART" else hdu.data[-1:]
        return self.seconds(rows[self.column])[0]

    def apply(self, events, hdu, start, cancellation_check):
        """Adjust only freshly read photons, leaving mission columns intact."""
        if events.time is None:
            return
        if self.changed or hdu.header.get("TSTART") is None:
            # TSTART and TSTOP are observation bounds, not residuals in TIME.
            events.t_start = self.observation_bound(hdu, "TSTART")
            events.t_stop = self.observation_bound(hdu, "TSTOP")
        if not self.changed:
            if not events.dt and "TIMEDEL" in hdu.header:
                events.dt = self.keyword_seconds(hdu.header, "TIMEDEL")
            return
        times = events.time
        if not (times.flags.owndata and times.flags.writeable and times.dtype == np.longdouble):
            times = np.empty(len(times), dtype=np.longdouble)
        for first in range(0, len(times), 65536):
            if cancellation_check is not None and cancellation_check():
                raise InterruptedError("The data operation was cancelled")
            stop = min(first + 65536, len(times))
            rows = start[first:stop] if isinstance(start, np.ndarray) else slice(start + first, start + stop)
            raw = hdu.data[rows][self.column]
            times[first:stop] = self.seconds(raw)
        if times is not events.time:
            events.time = times
        events.timezero = self.offset
        events.dt = self.keyword_seconds(hdu.header, "TIMEDEL") or np.longdouble(0)


def gti_factors(hdu, event_unit, event_offset):
    """Return column scales and the explicit or inherited offset in seconds."""
    header = hdu.header
    unit = header.get("TIMEUNIT", event_unit)
    scale = _seconds_per(unit)
    factors = [_seconds_per(hdu.columns[key].unit or unit) for key in ("START", "STOP")]
    if scale is None or None in factors:
        return None
    zero = _header_number(header, "TIMEZERO")
    offset = event_offset if zero is None else zero * scale[0] / scale[1]
    return factors, offset


def gti_seconds(hdu, factors, offset):
    values = get_gti_from_hdu(hdu)
    for column, (numerator, denominator) in enumerate(factors):
        values[:, column] *= numerator
        values[:, column] /= denominator
    values += offset
    if not np.all(np.isfinite(values)):
        raise ValueError("Non-finite GTI on the event clock")
    return values


def _selected_extensions(hdus, events, metadata, cancellation_check, *, window_bytes=32 << 20):
    # Follow the mission reader's patterns. Only scan detector IDs when
    # additional detector-specific GTIs could change the intersection.
    names = metadata.gtistring.split(",")
    patterns = set(names)
    key = metadata.detector_key
    if key is not None and key in _event_columns(events).names:
        for detector in set(events.data[:100][key]):
            if not isinstance(detector, (int, np.integer)):
                return [], False
            for name in names:
                patterns.add(f"{name}{detector:02d}.*")
    selected = {
        index for pattern in patterns
        for index in get_gti_extensions_from_pattern(hdus, pattern)
    }
    if key is None or key not in _event_columns(events).names:
        return sorted(selected), False

    candidates = {
        index for name in names
        for index in get_gti_extensions_from_pattern(hdus, name + "[0-9]{2}.*")
    } - selected
    extra = set()
    if candidates:
        # Limit the matching work to detector numbers that can actually
        # match a GTI name. Suffixes are allowed, including numeric ones.
        possible = set()
        for index in candidates:
            for name in names:
                match = re.fullmatch(name + r"(?P<detector>[0-9]{2,20}).*", hdus[index].name)
                if match:
                    digits = match["detector"]
                    possible.update(int(digits[:n]) for n in range(2, len(digits) + 1))
        rows = int(events.header["NAXIS2"])
        width = max(1, int(events.header["NAXIS1"]))
        batch = min(65536, max(1, window_bytes // width))
        for start in range(100, rows, batch):
            if cancellation_check is not None and cancellation_check():
                raise InterruptedError("The data operation was cancelled")
            detectors = np.unique(events.data[start : start + batch][key])
            if fits.conf.use_memmap:
                del events.data
            present = possible.intersection(detectors)
            possible.difference_update(present)
            for detector in present:
                for name in names:
                    pattern = f"{name}{detector:02d}.*"
                    if pattern in patterns:
                        continue
                    extra.update(get_gti_extensions_from_pattern(hdus, pattern))
            if not possible or candidates <= extra:
                break
    return sorted(selected | extra), bool(extra - selected)


def same_time_reference(events, gti):
    for key in ("TIMESYS", "TIMEREF"):
        if key in gti and str(gti[key]).strip().upper() != str(events.get(key, "")).strip().upper():
            return False
    epoch = _header_number(gti, "MJDREF")
    return epoch is None or epoch == _header_number(events, "MJDREF")


def read_event_timing(source, metadata, *, full_events=None, cancellation_check=None):
    """Return the clock, any corrected absolute GTIs and the import notes.

    Stingray intersects raw START/STOP values, then adds the photon offset
    to the intersection. Explicit per-table clocks need the reverse order.
    A missing GTI offset retains the mission reader's inherited offset.
    Never combine a converted column with unconverted GTIs from another frame.
    """
    with fits.open(source, memmap=True) as hdus:
        events = hdus[metadata.hduname]
        event_unit = events.header.get("TIMEUNIT", "s")
        clock = EventClock.from_hdu(events, metadata.time_column, reader_zero=metadata.timezero)
        if clock is None:
            return None, None, [UNVERIFIED_NOTE]

        tables = []
        changed = False
        indices, late_detector = _selected_extensions(hdus, events, metadata, cancellation_check)
        for index in indices:
            hdu = hdus[index]
            header = hdu.header
            if not isinstance(hdu, (fits.BinTableHDU, fits.TableHDU)):
                return None, None, [UNVERIFIED_NOTE]
            if not {"START", "STOP"} <= {name.upper() for name in hdu.columns.names}:
                return None, None, [UNVERIFIED_NOTE]
            check_gti_boundaries(hdu, EventTableError, cancellation_check)
            if not same_time_reference(events.header, header):
                return None, None, [UNVERIFIED_NOTE]
            conversion = gti_factors(hdu, event_unit, clock.offset)
            if conversion is None:
                return None, None, [UNVERIFIED_NOTE]
            factors, offset = conversion
            changed |= offset != clock.offset or factors != [(1, 1), (1, 1)]
            tables.append((hdu, factors, offset))

        notes = []
        aligned = None
        if tables and (changed or clock.changed or late_detector):
            intervals = [gti_seconds(*table) for table in tables]
            aligned = np.asarray(cross_gtis(intervals), dtype=np.longdouble).reshape(-1, 2)
            if changed:
                notes.append(ALIGNED_GTI_NOTE)
            if late_detector:
                notes.append(
                    "Included GTIs for detectors first seen after the first 100 event rows."
                )
            native = metadata.gti if full_events is None else getattr(metadata, "_gti", None)
            if native is None and len(aligned):
                notes.append(
                    "Restored the GTIs from their source tables after the initial reader "
                    "warning. The full-observation fallback was not used."
                )
        if clock.changed:
            notes.append(CONVERTED_NOTE)
        if events.header.get("TSTART") is None and _header_number(events.header, "TSTART") is None:
            notes.append(
                "Missing TSTART. Used the first photon time for the observation start. "
                "Check the event order and calibration epoch."
            )
        if full_events is not None:
            clock.apply(full_events, events, 0, cancellation_check)
        return clock, aligned, notes


def aligned_event_gtis(source, metadata):
    """Return corrected intervals for callers needing only the GTI table."""
    return read_event_timing(source, metadata)[1]
