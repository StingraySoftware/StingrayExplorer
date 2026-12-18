"""Align OGIP good-time tables to the event clock on the private FITS snapshot."""

import numpy as np
from astropy.io import fits
from stingray.gti import cross_gtis, get_gti_extensions_from_pattern, get_gti_from_hdu

from .lightcurve_files import _header_number


ALIGNED_GTI_NOTE = (
    "Applied the GTI table's own time offset or units before intersecting intervals "
    "on the event clock. Verify the resulting GTIs before analysis."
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


def _selected_extensions(hdus, events, metadata):
    # Match FITSTimeseriesReader._read_gtis in supported Stingray versions.
    # A table for an unselected detector must never shorten the exposure.
    names = metadata.gtistring.split(",")
    patterns = set(names)
    key = metadata.detector_key
    if key is not None and key in events.columns.names:
        for detector in set(events.data[:100][key]):
            if not isinstance(detector, (int, np.integer)):
                return []
            for name in names:
                patterns.add(f"{name}{detector:02d}.*")
    return sorted({
        index for pattern in patterns
        for index in get_gti_extensions_from_pattern(hdus, pattern)
    })


def _same_reference(events, gti):
    for key in ("TIMESYS", "TIMEREF"):
        if key in gti and str(gti[key]).strip().upper() != str(events.get(key, "")).strip().upper():
            return False
    epoch = _header_number(gti, "MJDREF")
    return epoch is None or epoch == _header_number(events, "MJDREF")


def aligned_event_gtis(source, metadata):
    """Return corrected absolute GTIs, or None to keep Stingray's original result.

    Stingray intersects raw START/STOP values, then adds the photon offset
    to the intersection. Explicit per-table clocks need the reverse order.
    A missing GTI offset retains the mission reader's inherited offset.
    This only handles second-based event times on a shared reference epoch.
    """
    with fits.open(source, memmap=True) as hdus:
        events = hdus[metadata.hduname]
        event_unit = events.header.get("TIMEUNIT", "s")
        time_unit = events.columns[metadata.time_column].unit or event_unit
        if _seconds_per(event_unit) != (1, 1) or _seconds_per(time_unit) != (1, 1):
            return None

        tables = []
        changed = False
        for index in _selected_extensions(hdus, events, metadata):
            hdu = hdus[index]
            header = hdu.header
            if not isinstance(hdu, (fits.BinTableHDU, fits.TableHDU)):
                return None
            if not {"START", "STOP"} <= {name.upper() for name in hdu.columns.names}:
                return None
            if not _same_reference(events.header, header):
                return None
            unit = header.get("TIMEUNIT", event_unit)
            scale = _seconds_per(unit)
            factors = [_seconds_per(hdu.columns[key].unit or unit) for key in ("START", "STOP")]
            if scale is None or None in factors:
                return None
            zero = _header_number(header, "TIMEZERO")
            offset = metadata.timezero if zero is None else zero * scale[0] / scale[1]
            changed |= offset != metadata.timezero or factors != [(1, 1), (1, 1)]
            tables.append((hdu, factors, offset))

        if not changed:
            return None
        intervals = []
        for hdu, factors, offset in tables:
            values = get_gti_from_hdu(hdu)
            for column, (numerator, denominator) in enumerate(factors):
                values[:, column] *= numerator
                values[:, column] /= denominator
            values += offset
            if not np.all(np.isfinite(values)):
                raise ValueError("Non-finite GTI on the event clock")
            intervals.append(values)
        return np.asarray(cross_gtis(intervals), dtype=np.longdouble).reshape(-1, 2)
