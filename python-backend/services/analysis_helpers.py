"""
Shared helpers for analysis services.

Paired analyses validate the physical time reference and actual common exposure
before binning. These checks never convert reference frames or mutate inputs.
"""

import sys as _sys
import threading as _threading
import warnings as _warnings
import re
import copy
from contextlib import contextmanager
from typing import Iterator, List, Optional

import numpy as np

# CPython 3.14 added "context-aware warnings": when enabled, catch_warnings
# stores its saved state in a contextvars.ContextVar instead of module globals,
# which makes concurrent captures genuinely isolated (asyncio.to_thread copies
# the caller's context per call, and a plain threading.Thread starts with its
# own context, so neither can see another block's saved state).
#
# The flag is off by default. It can be turned on with -X context_aware_warnings=1
# or PYTHON_CONTEXT_AWARE_WARNINGS=1; electron/pythonManager.ts and the
# `python:dev` npm script set it so real launches get the fast path.
# getattr() keeps this importable on Python < 3.14, where the flag does not exist.
#
# Caveat that mode carries: the legacy catch_warnings(record=True) resets
# warnings.showwarning to the default on entry so recording cannot be bypassed,
# but the context-aware path does not. So in that mode anything which replaces
# the global warnings.showwarning must chain to the handler it displaced, or
# capture here silently yields an empty list. utils/log_stream.py (installed for
# the whole process by main.py's lifespan) does chain - see its _capture_warning
# - and tests/test_analysis_helpers.py pins that down in both modes.
CONTEXT_AWARE_WARNINGS = bool(getattr(_sys.flags, "context_aware_warnings", 0))

# Fallback for interpreters without that mode: serialize warning capture.
#
# warnings.catch_warnings(record=True) mutates PROCESS-GLOBAL state
# (warnings.filters, warnings.showwarning, warnings._showwarnmsg_impl) on entry
# and restores whatever it saw on exit. Every analysis service runs its stingray
# call inside collect_warnings, and every route dispatches through
# asyncio.to_thread onto the default multi-worker executor, so two in-flight
# requests really do execute these blocks concurrently. Without serialization
# that produces two verified failure modes:
#
#   1. Misattribution - if block B enters while block A is still open, A's
#      warnings are recorded into B's sink and A's sink comes back empty. A
#      stingray advisory about one request's data is then rendered in another
#      request's warning Alert, and dropped from the response it belongs to.
#   2. Permanent global corruption - with a non-LIFO interleave (A enters, B
#      enters, A exits, B exits), B's __exit__ restores the _showwarnmsg_impl it
#      captured on entry, which is A's now-orphaned record list. Every warning
#      raised anywhere in the process afterwards is silently appended to that
#      dead list instead of reaching stderr/the server log, for the lifetime of
#      the backend.
#
# An RLock (not a plain Lock) so that a future nested collect_warnings on the
# same thread cannot deadlock; nesting within a single thread is already safe
# because catch_warnings restores in LIFO order there.
_CAPTURE_LOCK = None if CONTEXT_AWARE_WARNINGS else _threading.RLock()


def finite_list(arr) -> list:
    """Convert a float array to a list, replacing non-finite values with None."""
    values = np.asarray(arr, dtype=float)
    if np.isfinite(values).all():
        return values.tolist()
    return [float(v) if np.isfinite(v) else None for v in values]


def segment_size_error(segment_size: float, dt: float) -> Optional[str]:
    """Human-readable rejection for segment sizes that stingray fails on cryptically.

    Needs at least 3 time bins per segment to produce a non-empty spectrum.
    """
    if not np.isfinite(dt) or dt <= 0:
        return "dt must be a finite positive number of seconds"
    if not np.isfinite(segment_size) or segment_size <= 0:
        return "segment_size must be a finite positive number of seconds"
    if segment_size / dt < 3:
        return (
            f"segment_size ({segment_size}s) must be at least 3x dt ({dt}s) "
            "to produce a non-empty spectrum"
        )
    return None


_UNKNOWN_REFERENCE = {"", "unknown", "none", "null", "n/a"}
_TIME_SYSTEMS = {"tai", "tt", "tdb", "tcb", "tcg", "utc", "ut1", "gps"}
_TIME_REFERENCES = {
    "local": "local",
    "solarsystem": "solarsystem",
    "barycenter": "solarsystem",
    "barycentre": "solarsystem",
    "barycentric": "solarsystem",
    "ssb": "solarsystem",
    "geocenter": "geocenter",
    "geocentre": "geocenter",
    "geocentric": "geocenter",
    "heliocenter": "heliocenter",
    "heliocentre": "heliocenter",
    "heliocentric": "heliocenter",
    "topocenter": "topocenter",
    "topocentre": "topocenter",
    "topocentric": "topocenter",
}


def _reference_value(events, field):
    value = getattr(events, field, None)
    label = field.upper()
    if value is None:
        return None
    if field == "mjdref":
        array = np.asarray(value)
        if array.ndim != 0 or array.dtype.kind not in "fiu" or not np.isfinite(array):
            raise ValueError(f"{label} must be a finite numeric scalar")
        # Preserve long-double reference epochs. A float64 cast can hide a
        # scientifically relevant difference between high-precision origins.
        return np.longdouble(value)
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a recognized string or unknown")
    value = value.strip().lower()
    if value in _UNKNOWN_REFERENCE:
        return None
    if field == "timesys":
        value = "tt" if value == "tdt" else value
        if value in _TIME_SYSTEMS:
            return value
    elif field == "timeref":
        value = value.replace(" ", "").replace("_", "").replace("-", "")
        if value in _TIME_REFERENCES:
            return _TIME_REFERENCES[value]
    elif field == "ephem":
        value = re.sub(r"^jpl[\s_-]*", "", value)
        value = re.sub(r"^de[\s_-]*", "de", value)
        if re.fullmatch(r"de[0-9]{3,4}[a-z]?", value):
            return value
    raise ValueError(f"{label} contains an unsupported timing reference")


def timing_reference_error(events1, events2) -> Optional[str]:
    """Reject incompatible physical time references without inventing conversions.

    Equal default MJDREF=0 and unknown/unknown optional metadata remain useful
    for synthetic data and same-reference files with incomplete headers. Known
    metadata on only one input is insufficient to establish compatibility.
    MJDREF must match exactly: aligning different origins or time scales is an
    explicit preprocessing operation, not an invisible analysis side effect.
    """
    for field in ("mjdref", "timesys", "timeref", "ephem"):
        try:
            first = _reference_value(events1, field)
            second = _reference_value(events2, field)
        except (TypeError, ValueError, OverflowError) as exception:
            return f"Cannot compare event lists: {exception}"
        if (first is None) != (second is None):
            return (
                f"Cannot compare event lists: {field.upper()} is known for only one "
                "input; timing-reference compatibility cannot be established"
            )
        if first != second:
            return (
                f"Cannot compare event lists with different {field.upper()} values; "
                "align their physical time references before analysis"
            )
    return None


def event_gtis(events) -> np.ndarray:
    """Return validated detached GTIs without populating Stingray's lazy cache.

    Explicit GTIs describe exposure, including empty photon bins near their
    boundaries. With no supplied GTI, infer a conservative min/max photon span,
    preserving unsorted input order and leaving the original object untouched.
    """
    times = getattr(events, "time", None)
    if times is None:
        raise ValueError("one of the event lists contains no events")
    if np.ma.is_masked(times):
        raise ValueError("Event times contain masked rows. Select the valid photons explicitly.")
    times = np.asarray(times)
    if times.size == 0:
        raise ValueError("one of the event lists contains no events")
    if times.ndim != 1 or times.dtype.kind not in "fiu" or not np.isfinite(times).all():
        raise ValueError("event times must be a one-dimensional finite numeric array")
    # Reading .gti on a Stingray object with no explicit GTIs writes to _gti.
    # Read the backing attribute directly so preflight stays non-mutating.
    from .scientific_compatibility import stored_gti

    intervals = stored_gti(events, fall_back_to_public=True)
    if intervals is None:
        intervals = [[np.min(times), np.max(times)]]
    if np.ma.is_masked(intervals):
        raise ValueError("GTIs contain masked boundaries. Supply complete intervals.")
    try:
        raw = np.asarray(intervals)
        if raw.dtype.kind not in "fiu":
            raise ValueError
        intervals = np.array(raw, dtype=np.longdouble, copy=True)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(
            "GTIs must be a finite numeric array of start/stop pairs"
        ) from None
    if intervals.ndim != 2 or intervals.shape[1] != 2 or intervals.shape[0] == 0:
        raise ValueError("GTIs must contain at least one start/stop pair")
    if not np.isfinite(intervals).all() or np.any(intervals[:, 1] <= intervals[:, 0]):
        raise ValueError("GTI boundaries must be finite with start strictly below stop")
    if np.any(intervals[1:, 0] < intervals[:-1, 1]):
        raise ValueError("GTIs must be ordered and non-overlapping")
    # Adjacent rows encode continuous exposure. Keep real gaps, however small,
    # while avoiding false segment failures for a mere interval boundary.
    merged = [intervals[0].copy()]
    for start, stop in intervals[1:]:
        if start == merged[-1][1]:
            merged[-1][1] = stop
        else:
            merged.append(np.array([start, stop], dtype=np.longdouble))
    return np.asarray(merged, dtype=np.longdouble)


def common_gtis(events1, events2) -> np.ndarray:
    """Intersect valid exposure intervals; raise ValueError for malformed inputs."""
    first, second = event_gtis(events1), event_gtis(events2)
    result = []
    left = right = 0
    while left < len(first) and right < len(second):
        start = max(first[left, 0], second[right, 0])
        stop = min(first[left, 1], second[right, 1])
        if stop > start:
            result.append((start, stop))
        if first[left, 1] < second[right, 1]:
            left += 1
        else:
            right += 1
    return np.asarray(result, dtype=np.longdouble).reshape(-1, 2)


def pair_binning_error(events1, events2, dt: float) -> Optional[str]:
    """Require the requested common bin width to fit both instrument clocks.

    Stingray's from_events path snaps dt using only the first event list. Reject
    requests needing that adjustment instead of silently using an asymmetric or
    changed grid; the caller can choose an explicit multiple of both clocks.
    """
    requested = np.asarray(dt)
    if (
        requested.ndim != 0
        or requested.dtype.kind not in "fiu"
        or not np.isfinite(requested)
        or dt <= 0
    ):
        return "dt must be a finite positive number of seconds"
    for events in (events1, events2):
        resolution = getattr(events, "dt", 0.0)
        if resolution is None:
            continue
        array = np.asarray(resolution)
        if array.ndim != 0 or array.dtype.kind not in "fiu" or not np.isfinite(array):
            return "event time resolution must be a finite non-negative scalar"
        if resolution < 0:
            return "event time resolution must be a finite non-negative scalar"
        if resolution > 0:
            with np.errstate(over="ignore", invalid="ignore"):
                ratio = np.longdouble(dt) / np.longdouble(resolution)
            if (
                not np.isfinite(ratio)
                or ratio < 1
                or not np.isclose(ratio, np.rint(ratio), rtol=0, atol=1e-7)
            ):
                return (
                    "dt must be a multiple of both event time resolutions; "
                    "automatic adjustment of only one input would change the shared bin grid"
                )
    return None


def analysis_event_copy(events, *, filter_gtis=False):
    """Make a spectral-analysis wrapper with explicit GTIs and sorted photons.

    Stingray's averaged event FFT slices with searchsorted and silently assumes
    sorted times. Sort every aligned event attribute on a detached wrapper so
    photon permutations cannot change a spectrum or mutate the saved dataset.
    Already sorted arrays can remain shared because these analysis paths only
    read them; GTIs and lazy caches belong to the wrapper in all cases.
    ``filter_gtis`` also removes photons outside half-open observing intervals,
    for estimators whose counts/reference-band paths do not apply GTIs.
    """
    intervals = event_gtis(events)
    detached = copy.copy(events)
    detached.gti = intervals
    times = np.asarray(events.time)
    if np.any(times[1:] < times[:-1]):
        order = np.argsort(times, kind="stable")
        detached = detached.apply_mask(order, inplace=False)
    if filter_gtis:
        times = np.asarray(detached.time)
        boundaries = np.searchsorted(times, intervals, side="left")
        inside = np.zeros(times.size, dtype=bool)
        for first, last in boundaries:
            inside[first:last] = True
        if not inside.all():
            detached = detached.apply_mask(inside, inplace=False)
        # Photon filtering must retain the full observed exposure, including
        # bins with no photons, rather than infer new GTIs from event extrema.
        detached.gti = intervals
    return detached


def localize_fft_clock(intervals, segment_size, *working_events):
    """Translate detached FFT inputs together when mission seconds lose precision.

    Stingray steps through each GTI with arange. At a large starting epoch
    the rounded increment can move photons to other bins over many segments.
    Keep the existing arrays for exactly representable steps or clocks already
    close to zero. Time-domain callers must add the returned origin back
    to reported times. The source MJDREF, saved photons and selection times
    are unchanged.
    """
    start = intervals[0, 0]
    starts = intervals[:, 0]
    if abs(start) <= intervals[-1, 1] - start or np.all(
        (starts + segment_size) - starts == segment_size
    ):
        return "0"
    for events in working_events:
        events.time = np.subtract(events.time, start, dtype=np.longdouble)
        events.gti = events.gti - start
    return str(start)


def isolate_fft_gtis(segment_size, notes, *streams):
    """Keep photons in their own GTIs during independent segment FFTs.

    Stingray accepts nominal stops just beyond the GTI, then slices the
    entire photon array. At a sufficiently short gap this can count the
    same arrival twice. Add an exact binary separation on detached FFT
    inputs only, common to all channels. Never change a segment-relative
    time or a segment boundary relative to its GTI.
    """
    from .energy_grid import GTI_EPSILON, segment_counts

    gti = np.asarray(streams[0].gti, dtype=np.longdouble)
    if len(gti) < 2 or np.all(gti[1:, 0] - gti[:-1, 1] > GTI_EPSILON):
        return {}
    from stingray.gti import time_intervals_from_gtis

    counts = segment_counts(gti, segment_size).astype(np.intp)
    if not counts.any():
        return {}
    starts, stops = time_intervals_from_gtis(gti, segment_size)
    ends = np.cumsum(counts)
    if len(starts) != ends[-1]:
        raise ValueError("Cannot associate FFT segments with their GTIs")
    candidates = np.flatnonzero(counts[:-1])
    boundaries = candidates[stops[ends[candidates] - 1] > gti[candidates + 1, 0]] + 1
    if not boundaries.size:
        return {}

    # Each step exceeds Stingray's 10 microsecond tolerance. Check that the
    # translated grid has exactly the same edges, including any final tail.
    step = 2.0**-15
    offsets = np.zeros(len(gti), dtype=np.longdouble)
    offsets[boundaries] = step
    np.cumsum(offsets, out=offsets)
    shifted = gti + offsets[:, None]
    error = (
        "Cannot separate adjacent FFT windows without changing their timing. "
        "Choose a shorter segment or analyse these GTIs separately."
    )
    if not np.array_equal(shifted - offsets[:, None], gti) or not np.array_equal(
        segment_counts(shifted, segment_size), counts
    ):
        raise ValueError(error)
    new_starts, new_stops = time_intervals_from_gtis(shifted, segment_size)
    shifts = np.repeat(offsets, counts)
    if not (
        np.array_equal(new_starts - shifts, starts)
        and np.array_equal(new_stops - shifts, stops)
        and np.all(new_stops[ends[candidates] - 1] <= shifted[candidates + 1, 0])
    ):
        raise ValueError(error)
    for events in streams:
        if not np.array_equal(events.gti, gti):
            raise ValueError("FFT inputs must share the same screened GTIs")
        times = np.asarray(events.time, dtype=np.longdouble)
        translated = times.copy()
        indexes = np.searchsorted(times, gti[boundaries, 0])
        for a, b, delta in zip(indexes, np.append(indexes[1:], len(times)), offsets[boundaries], strict=True):
            translated[a:b] += delta
            if not np.array_equal(translated[a:b] - delta, times[a:b]):
                raise ValueError(error)
        events.time = translated
        events.gti = shifted.copy()
    notes.append(
        "The nominal FFT windows reach a later GTI. The FFT uses the GTIs "
        "separately so each photon contributes only within its own GTI."
    )
    return {"fft_gti_guard": {"before_gti": boundaries.tolist(), "step_s": step}}


def cross_grid_error(gti, dt, segment_size, *, budget=None):
    """Bound paired FFT working arrays and live boundary dictionaries.

    Both auto powers are retained alongside the complex cross spectrum.
    On M82, the larger grids needed 182–195 traced bytes per time bin
    through conversion to display arrays. Allow for FFT workspace as well.
    """
    from .energy_grid import fft_segment_bytes, segment_counts
    from .job_memory import JobMemoryBudget, MIB

    if budget is None:
        budget = JobMemoryBudget(1).worker_budget_bytes
    spans = np.asarray(gti, dtype=np.longdouble)
    with np.errstate(over="ignore"):
        if segment_size is None:
            duration = spans[0, 1] - spans[0, 0]
            boundaries = 0
        else:
            duration = np.longdouble(segment_size)
            boundaries = fft_segment_bytes(
                segment_counts(spans, duration).sum(), paired=True
            )
        transform = np.ceil(duration / dt) * 256
    if transform + boundaries > budget:
        reason = (
            "Too many time bins. Increase dt or use shorter segments."
            if transform >= boundaries else
            "Too many segment boundaries. Use longer segments or a shorter selection."
        )
        return f"The cross spectrum exceeds the working memory budget ({budget // MIB:,} MiB). {reason}"
    return None


def has_paired_fft_segment(first, second, duration: float) -> bool:
    """Stingray skips an event FFT if either stream has fewer than two arrivals.

    Both streams have already been sorted and screened on the same FFT clock.
    """
    from stingray.gti import time_intervals_from_gtis

    if any(stream.time is None or len(stream.time) < 2 for stream in (first, second)):
        return False
    # For well populated data avoid a second allocation of the time grid.
    start, stop = first.gti[0]
    end = start + duration
    if end <= stop and max(first.time[1], second.time[1]) < end:
        return True
    starts, stops = time_intervals_from_gtis(first.gti, duration)
    for offset in range(0, len(starts), 65536):
        block = slice(offset, offset + 65536)
        populated = np.ones(len(starts[block]), dtype=bool)
        for events in (first, second):
            counts = events.time.searchsorted(stops[block]) - events.time.searchsorted(starts[block])
            populated &= counts >= 2
        if populated.any():
            return True
    return False


def averaged_event_cross_spectrum(
    first, second, gti, dt, segment_size, norm, *, silent=False, clock_parameters=None
):
    """Run Stingray on two detached, sorted streams with one FFT origin."""
    from stingray import AveragedCrossspectrum
    from stingray.utils import fix_segment_size_to_integer_samples
    from .scientific_compatibility import compatible_event_dt

    duration, _ = fix_segment_size_to_integer_samples(segment_size, compatible_event_dt(first, dt))
    problem = cross_grid_error(gti, dt, duration)
    if problem:
        raise ValueError(problem)
    # Restrict both streams before binning. One counter can have valid
    # photons inside the other counter's gap or at its excluded stop.
    def screened(source):
        detached = copy.copy(source)
        detached.gti = gti.copy()
        return analysis_event_copy(detached, filter_gtis=True)

    first, second = screened(first), screened(second)
    if any(stream.time is None or not stream.time.size for stream in (first, second)):
        raise ValueError("Both inputs need photons in the common good-time intervals")
    origin = localize_fft_clock(gti, duration, first, second)
    notes = []
    guard = isolate_fft_gtis(duration, notes, first, second)
    if not has_paired_fft_segment(first, second, duration):
        raise ValueError(
            "Each event list needs at least two photons in the same complete segment. "
            "Try a longer segment or select more photons in each band."
        )
    if clock_parameters is not None:
        clock_parameters.update(guard)
    for note in notes:
        _warnings.warn(note, UserWarning, stacklevel=2)
    spectrum = AveragedCrossspectrum.from_events(
        events1=first,
        events2=second,
        dt=dt,
        segment_size=segment_size,
        norm=norm,
        silent=silent,
        gti=first.gti,
    )
    if origin != "0" or guard:
        # Persist the original common exposure, including sparse segments.
        # The local clock is private to the FFT, including the two auto spectra.
        for product in (spectrum, spectrum.pds1, spectrum.pds2):
            product.gti = gti.copy()
    return spectrum, origin


def single_event_cross_spectrum(first, second, gti, dt, norm, warnings):
    """Run Stingray on one common, complete-bin window of sorted photons.

    With segment_size=None Stingray chooses an integer sample count but
    histograms the *entire* GTI span. A fractional tail would therefore
    stretch every sample without changing the Fourier frequency labels.
    """
    from stingray import Crossspectrum
    from .scientific_compatibility import compatible_event_dt

    if len(gti) != 1:
        raise ValueError(
            "A single cross spectrum needs one continuous common good-time "
            "interval. Average over segments instead."
        )
    start, stop = gti[0]
    width = np.longdouble(compatible_event_dt(first, dt))
    ratio = (stop - start) / width
    if not np.isfinite(ratio) or ratio >= 2**53:
        raise ValueError("Cannot represent the common cross-spectrum grid")
    nearest = np.rint(ratio)
    tolerance = 8 * np.finfo(float).eps * max(1, ratio)
    n = int(nearest if abs(ratio - nearest) <= tolerance else np.floor(ratio))
    if n < 3:
        raise ValueError("The common good-time interval needs at least 3 complete bins")
    problem = cross_grid_error(gti, width, None)
    if problem:
        raise ValueError(problem)
    duration = n * width
    end = min(start + duration, stop)
    if end <= start:
        raise ValueError("Insufficient time precision for the common cross-spectrum grid")
    if ratio - n > tolerance:
        warnings.append(
            f"Excluded the incomplete final bin ({float(stop - end):.12g} s) "
            f"from the common exposure. Used {n} complete bins."
        )

    def selected(events):
        # A non-segmented histogram can include a photon exactly at STOP.
        # Limit the detached inputs explicitly, including the other band's GTI.
        lo, hi = np.searchsorted(events.time, [start, end])
        if hi - lo < 2:
            raise ValueError("Each band needs at least two photons in the common bins")
        window = events.apply_mask(slice(lo, hi)) if lo or hi < len(events.time) else copy.copy(events)
        # At a large mission epoch adding duration to start can round the
        # absolute endpoint. Keep the requested duration on a relative grid.
        window.time = np.asarray(window.time, dtype=np.longdouble) - start
        window.gti = np.array([[0, duration]])
        return window

    spectrum = Crossspectrum.from_events(
        selected(first), selected(second), dt=float(width), norm=norm,
        gti=np.array([[0, duration]]),
    )
    if spectrum.n != n or not np.isclose(spectrum.dt, width, rtol=1e-12, atol=0):
        raise ValueError("Stingray changed the common cross-spectrum grid")
    for product in (spectrum, spectrum.pds1, spectrum.pds2):
        product.gti = np.array([[start, end]])
    return spectrum


def continuous_event_lightcurve(
    events, dt, *, analysis="This analysis", check_bins=None
):
    """Bin only complete observed samples for an unweighted time estimator.

    Gaps cannot be filled with zeros or removed by concatenating intervals:
    both operations invent time samples for a cumulant/correlation estimator.
    Exact GTI adjacency is already merged by ``event_gtis``; every positive
    gap is refused. Histogram on a relative grid to retain the requested bin
    width at large mission epochs and explicitly exclude the final right edge.
    The parent photons, aligned attributes, and GTI cache remain untouched.
    """
    from stingray import Lightcurve

    from .scientific_compatibility import compatible_event_dt

    if not np.isfinite(dt) or dt <= 0:
        raise ValueError("dt must be a finite positive number of seconds")
    working = analysis_event_copy(events)
    intervals = event_gtis(working)
    if len(intervals) != 1:
        raise ValueError(
            f"{analysis} requires one continuous good-time interval (GTI); "
            "multiple disjoint intervals would treat gaps as exposure. "
            "Select one continuous interval with the GTI utility."
        )
    start, stop = intervals[0]
    actual_dt = compatible_event_dt(working, dt)
    ratio = (stop - start) / np.longdouble(actual_dt)
    nearest = np.rint(ratio)
    tolerance = 8 * np.finfo(float).eps * max(np.longdouble(1), abs(ratio))
    n_bins = int(nearest if abs(ratio - nearest) <= tolerance else np.floor(ratio))
    if n_bins < 3:
        raise ValueError(
            f"{analysis} requires at least three complete observed time bins; "
            "use a smaller dt or select a longer continuous GTI."
        )
    if check_bins is not None:
        check_bins(n_bins)
    if ratio - n_bins > tolerance:
        _warnings.warn(
            f"Excluded the incomplete final bin ({float(stop - start - n_bins * np.longdouble(actual_dt)):.12g} s) "
            f"from the observed interval. Used {n_bins} complete bins.",
            UserWarning,
        )
    edges = np.arange(n_bins + 1, dtype=np.longdouble) * np.longdouble(actual_dt)
    times = np.asarray(working.time, dtype=np.longdouble)
    relative = times - start
    inside = (relative >= 0) & (relative < edges[-1]) & (times < stop)
    if not np.any(inside):
        raise ValueError(f"{analysis} has no photons within the complete observed bins")
    counts, _ = np.histogram(relative[inside], bins=edges)
    centres = start + edges[:-1] + np.longdouble(actual_dt) / 2
    return Lightcurve(
        time=centres,
        counts=counts,
        dt=float(actual_dt),
        gti=[[start, min(stop, start + edges[-1])]],
        mjdref=getattr(working, "mjdref", 0),
        skip_checks=True,
    )


def overlap_error(
    events1, events2, segment_size: Optional[float] = None
) -> Optional[str]:
    """Readable rejection for reference, exposure, or segment incompatibility."""
    reference_error = timing_reference_error(events1, events2)
    if reference_error:
        return reference_error
    try:
        intervals = common_gtis(events1, events2)
    except (TypeError, ValueError, OverflowError) as exception:
        return str(exception)
    if len(intervals) == 0:
        first, second = event_gtis(events1), event_gtis(events2)
        return (
            "the two event lists have no overlapping time range in their good-time intervals "
            f"({first[0, 0]:.1f}-{first[-1, 1]:.1f}s vs "
            f"{second[0, 0]:.1f}-{second[-1, 1]:.1f}s)"
        )
    if segment_size is not None:
        if not np.isfinite(segment_size) or segment_size <= 0:
            return "segment_size must be a finite positive number of seconds"
        longest = np.max(intervals[:, 1] - intervals[:, 0])
        if longest < segment_size:
            return (
                f"the longest overlapping good-time interval ({longest:.1f}s) is shorter than "
                f"the segment size ({segment_size}s)"
            )
    return None


@contextmanager
def collect_warnings(sink: List[str]) -> Iterator[None]:
    """Capture warnings raised inside the block into `sink` (deduplicated).

    Lets services surface stingray's low-count / NaN advisories to the UI
    instead of losing them to the server log.

    Thread safety: catch_warnings is only safe to run concurrently when the
    interpreter has context-aware warnings enabled (see CONTEXT_AWARE_WARNINGS
    above). When it does not, the capture is serialized on _CAPTURE_LOCK, which
    is held for the whole block so that entry and exit are strictly LIFO across
    threads. That costs concurrency on the analysis call inside, but it is the
    only way to stop concurrent requests from stealing each other's warnings and
    from permanently corrupting the process-global warning hooks.
    """
    if _CAPTURE_LOCK is None:
        with _capture_warnings(sink):
            yield
    else:
        with _CAPTURE_LOCK:
            with _capture_warnings(sink):
                yield


def _warning_key(message: str) -> str:
    # EventList.to_lc can repeat the compatibility layer's clock warning.
    # Keep the original text, detector resolution and chosen width distinct.
    if message.startswith("The input event list has a time resolution of "):
        return message.replace(". Using a multiple of that as dt (", ". Using a multiple as dt (")
    return message


@contextmanager
def _capture_warnings(sink: List[str]) -> Iterator[None]:
    """The raw catch_warnings capture, without any locking."""
    with _warnings.catch_warnings(record=True) as caught:
        _warnings.simplefilter("always")
        try:
            yield
        finally:
            # A failed calculation still has useful advisories. Drain the
            # capture while unwinding without intercepting the original error.
            if caught:
                seen = {_warning_key(note) for note in sink}
                for warning in caught:
                    message = str(warning.message)
                    key = _warning_key(message)
                    if key not in seen:
                        seen.add(key)
                        sink.append(message)
