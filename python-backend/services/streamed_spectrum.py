"""Bound the binning workspace of an averaged event power spectrum."""

import numpy as np
from stingray import AveragedPowerspectrum

from .scientific_compatibility import compatible_event_dt


def _grid(gti, dt, segment_size):
    """Only accept intervals that match the whole-light-curve bin grid."""
    if not np.isfinite(dt) or dt <= 0 or not np.isfinite(segment_size):
        raise ValueError("Streaming requires finite positive bin and segment sizes")
    ratio = segment_size / dt
    if not 3 <= ratio <= 2**20 or not np.isclose(
        ratio, round(ratio), rtol=0, atol=1e-8
    ):
        raise ValueError(
            "Streaming requires an integer segment length of 3 to 1,048,576 bins. "
            "Adjust the segment size or turn off segment streaming."
        )
    if np.ma.is_masked(gti):
        raise ValueError("Streaming cannot use masked GTI boundaries")
    intervals = np.asarray(gti)
    if (
        intervals.ndim != 2
        or intervals.shape[1] != 2
        or not intervals.size
        or not np.isfinite(intervals).all()
        or np.any(intervals[:, 1] <= intervals[:, 0])
        or np.any(intervals[1:, 0] < intervals[:-1, 1])
    ):
        raise ValueError("Streaming requires explicit, ordered, non-overlapping GTIs")
    origin = intervals[0, 0]
    edges = (intervals - origin) / dt
    rounded = np.rint(edges)
    # Lightcurve.make_lightcurve truncates a fractional final bin below
    # 99% exposure. No later GTI depends on this edge. Keep refusing
    # ambiguous near-full bins (Stingray can round them up), and require
    # all internal edges to align so a gap never changes the bin grid.
    final = edges[-1, 1]
    if final - np.floor(final) < 0.99:
        edges[-1, 1] = rounded[-1, 1] = np.floor(final)
    if (
        not np.allclose(edges, rounded, rtol=0, atol=1e-6)
        or np.max(np.abs(intervals)) / dt > 2**40
    ):
        raise ValueError(
            "Streaming requires GTIs aligned with the time bins except for "
            "a final partial bin below 99% exposure. "
            "Adjust dt or turn off segment streaming."
        )
    return origin, rounded.astype(np.int64), round(ratio)


def segment_counts(chunks, gti, dt, segment_size):
    """Count sorted photon chunks on the original common time grid.

    A chunk may span several intervals or end inside a bin. Carry only the
    unfinished segment. Like Stingray's avg_pds_from_iterable, skip all-zero
    segments. Never join tails across GTIs or start a new grid at a chunk.
    """
    origin, edges, bins = _grid(gti, dt, segment_size)
    starts = edges[:, 0]
    stops = starts + (edges[:, 1] - starts) // bins * bins
    previous = None
    current = None
    counts = None
    for times in chunks:
        if np.ma.is_masked(times):
            raise ValueError("Streaming cannot use masked photon times")
        times = np.asarray(times)
        if not times.size:
            continue
        if (
            times.ndim != 1
            or not np.isfinite(times).all()
            or np.any(times[1:] < times[:-1])
            or (previous is not None and times[0] < previous)
        ):
            raise ValueError(
                "Streaming requires finite photon times in ascending order"
            )
        previous = times[-1]
        # Match Lightcurve.make_lightcurve, including float floor division
        # at boundaries. Time cuts alone can put a boundary photon in a
        # different bin for a non-binary clock.
        times = times[(times >= origin) & (times < origin + edges[-1, 1] * dt)]
        indices = ((times - origin) // dt).astype(np.int64)
        interval = np.searchsorted(starts, indices, side="right") - 1
        keep = indices < stops[interval]
        indices = indices[keep]
        first = starts[interval[keep]]
        segment = first + (indices - first) // bins * bins
        begin = 0
        for end in np.append(
            np.flatnonzero(segment[1:] != segment[:-1]) + 1, len(segment)
        ):
            if end == begin:
                continue
            start = segment[begin]
            if start != current:
                if counts is not None:
                    yield counts
                current = start
                counts = np.zeros(bins, dtype=float)
            np.add.at(counts, indices[begin:end] - start, 1)
            begin = end
    if counts is None:
        raise ValueError("No complete GTI segment contains photons")
    yield counts


def streamed_event_power(events, dt, segment_size, norm, *, chunk_size=65536):
    """Keep the original event source, but never allocate its full light curve."""
    dt = compatible_event_dt(events, dt)
    # EventList.to_lc also applies Stingray's instrument clock rule on
    # releases that provide it. Preserve its warnings as well as its dt.
    if hasattr(events, "suggest_compatible_dt"):
        dt = events.suggest_compatible_dt(dt)
    gti = getattr(events, "_gti", None)
    times = events.time
    chunks = (times[i : i + chunk_size] for i in range(0, len(times), chunk_size))
    spectrum = AveragedPowerspectrum.from_lc_iterable(
        segment_counts(chunks, gti, dt, segment_size),
        dt,
        segment_size=segment_size,
        norm=norm,
        silent=True,
    )
    spectrum.gti = np.array(gti, copy=True)
    return spectrum
