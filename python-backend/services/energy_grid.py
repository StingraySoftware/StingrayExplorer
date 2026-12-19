"""Estimate dense energy-analysis grids before asking Stingray to allocate them."""

import numpy as np

from .job_memory import JobMemoryBudget, MIB

# Stingray's time_intervals_from_gtis endpoint tolerance in seconds.
GTI_EPSILON = 1e-5


def segment_counts(spans: np.ndarray, segment_size: float) -> np.ndarray:
    """Count Stingray's eligible start times without allocating the time grid.

    time_intervals_from_gtis uses arange with an exclusive upper bound.
    Preserve the order of its arithmetic at large mission elapsed times.
    Individual energy bands can subsequently reject sparse segments.
    """
    start, stop = spans.T
    step = np.longdouble(segment_size)
    limit = stop - step + GTI_EPSILON
    eligible = (stop - start + GTI_EPSILON >= step) & (limit > start)
    return np.where(eligible, np.ceil((limit - start) / step), 0)


def fft_segment_bytes(segments, *, paired):
    """Allow for native edge arrays, Python index maps and dictionary growth.

    Traced peaks with measured RXTE timestamps reached 239 bytes per
    segment for one Stingray FFT generator and 398 for two active together.
    """
    return segments * (512 if paired else 320)


def grid_error(
    *, bins=0, segments=0, bands=0, excess=False, paired=False,
    color_result_bytes=0, budget=None,
) -> str | None:
    # Segments are processed in sequence. Budget one FFT (real time/frequency
    # arrays, complex transforms, power accumulators and workspace) or one
    # excess-variance curve including gap bins, errors, GTI mask and copies.
    # Start/stop arrays and search indices span all segments. Results include
    # energy intervals, amplitudes, errors and their Python list representations.
    if budget is None:
        budget = JobMemoryBudget(1).worker_budget_bytes
    # Colour diagrams call analyze_segments, which uses searchsorted
    # directly without the FFT generator's Python index dictionaries.
    boundaries = fft_segment_bytes(segments, paired=paired) if bins else segments * 64
    estimates = (
        (bins * (64 if excess else 128), "time bins",
         "Increase bin_time or select a shorter interval" if excess
         else "Increase bin_time or use a shorter segment"),
        (boundaries, "segment boundaries", "Use longer segments or select a shorter interval"),
        (bands * 256, "energy bands", "Reduce n_bands"),
        (color_result_bytes, "retained colour segments",
         "Use longer segments or select a shorter interval"),
    )
    biggest, axis, advice = max(estimates, key=lambda item: item[0])
    if biggest > budget or sum(item[0] for item in estimates) > budget:
        return (
            f"The energy grid exceeds the working memory budget ({budget // MIB:,} MiB). "
            f"The largest allocation is for {axis}. {advice}."
        )
    return None


def segment_grid_error(gti, duration, *, bins=0, bands=0, paired=False):
    """Bound the GTI edge arrays even when individual FFTs are tiny."""
    spans = np.asarray(gti, dtype=np.longdouble)
    with np.errstate(over="ignore"):
        segments = np.sum(segment_counts(spans, duration))
        return grid_error(segments=segments, bins=bins, bands=bands, paired=paired)


def color_grid_error(gti, duration, *, photon_count, has_color2, budget=None):
    """Include the retained colour, rate, coordinate and error columns.

    Measured RXTE grids with two colours reached roughly 900 working bytes
    per retained row beyond the initial event copy. Allow for NumPy arrays,
    Python scalar lists, concatenation and result publication. Stingray
    drops windows containing fewer than two photons, so sparse grids do
    not need storage for a numerical result in every planned window.
    """
    spans = np.asarray(gti, dtype=np.longdouble)
    with np.errstate(over="ignore"):
        segments = len(spans) if duration is None else np.sum(segment_counts(spans, duration))
        retained = min(segments, photon_count // 2)
        columns = 9 if has_color2 else 7
        # Account for the GTI-index bookkeeping as well as all segment edges.
        return grid_error(
            segments=segments + len(spans),
            color_result_bytes=retained * columns * 128,
            budget=budget,
        )


def variance_grid_error(gti, bin_time, bands):
    # _construct_lightcurves allocates the elapsed span before masking gaps.
    span = float(gti[-1, 1] - gti[0, 0])
    return grid_error(bins=np.ceil(span / bin_time), bands=bands, excess=True)
