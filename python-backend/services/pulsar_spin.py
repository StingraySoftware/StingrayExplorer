"""Polynomial spin frequency and elapsed seconds in each phase bin."""

from fractions import Fraction
from math import ceil, floor

import numpy as np


MAX_CROSSINGS = 4_000_000


def coefficients(settings):
    if "fdot" not in settings and "fddot" not in settings:
        return ()
    return (settings.get("fdot", 0.0), settings.get("fddot", 0.0))


def turns(x, frequency, derivatives):
    """Unwrapped turns, retaining rational endpoints for bin membership."""
    if not derivatives:
        return x * frequency
    a, b = map(Fraction, derivatives)
    return x * (frequency + x * (a / 2 + x * b / 6))


def validate_model(settings, intervals):
    """Check both ends of a trial grid and the quadratic's interior extremum."""
    a, b = map(Fraction, coefficients(settings))
    low = Fraction(settings.get("frequency", settings.get("frequency_min")))
    high = Fraction(settings.get("frequency", settings.get("frequency_max")))
    extrema = [intervals[0][0], intervals[-1][1]]
    if b and extrema[0] < -a / b < extrema[1]:
        extrema.append(-a / b)
    for x in extrema:
        drift = x * (a + x * b / 2)
        if low + drift < Fraction(1e-12) or high + drift > 1_000_000:
            raise ValueError(
                "The instantaneous frequency must remain between 1e-12 and 1e6 Hz"
            )
    # Largest phase advance at the highest trial frequency. Each GTI and
    # phaseogram cut can add one partial bin beyond the whole traversals.
    derivative = (a, b)
    count = sum(
        1
        + ceil(
            settings["nbin"]
            * (turns(stop, high, derivative) - turns(start, high, derivative))
        )
        for start, stop in intervals
    )
    if (
        settings.get("frequency_count", 1) * count + settings.get("nt", 1)
        > MAX_CROSSINGS
    ):
        raise ValueError(
            "Reduce frequencies, bins or observing duration to stay within the spin phase crossing budget"
        )


def _crossings(targets, duration, initial, slope, curvature):
    """Invert the monotone phase in local seconds to avoid large epoch subtraction."""
    low = np.zeros_like(targets)
    high = np.full_like(targets, duration)
    for _ in range(56):
        x = (low + high) / 2
        before = x * (initial + x * (slope / 2 + x * curvature / 6)) < targets
        low = np.where(before, x, low)
        high = np.where(before, high, x)
    return (low + high) / 2


def exposure(intervals, frequency, nbin, derivatives, cancel=None):
    """Integrate a spin polynomial over disjoint epoch-relative GTIs."""
    result = np.zeros(nbin)
    a, b = map(Fraction, derivatives)
    f = Fraction(frequency)
    for start, stop in intervals:
        first = turns(start, f, derivatives) * nbin
        last = turns(stop, f, derivatives) * nbin
        begin, end = floor(first), ceil(last)
        duration = float(stop - start)
        if end == begin + 1:
            result[begin % nbin] += duration
            continue
        initial = float(f + start * (a + start * b / 2))
        slope, curvature = float(a + start * b), float(b)
        for offset in range(begin, end, 65536):
            if cancel:
                cancel()
            limit = min(offset + 65536, end)
            # Bin boundaries are known exactly in turns. Use their differences
            # divided by the exact polynomial mean frequency on each interval.
            # Subtracting rounded times would lose short edge fragments.
            targets = (float(offset - first) + np.arange(limit - offset + 1)) / nbin
            widths = np.full(len(targets) - 1, 1.0 / nbin)
            if offset == begin:
                targets[0] = 0
                widths[0] = float((begin + 1 - first) / nbin)
            if limit == end:
                targets[-1] = float((last - first) / nbin)
                widths[-1] = float((last - end + 1) / nbin)
            x = _crossings(targets, duration, initial, slope, curvature)
            if offset == begin:
                x[0] = 0
            if limit == end:
                x[-1] = duration
            mid = (x[1:] + x[:-1]) / 2
            mean = (
                initial
                + mid * (slope + mid * curvature / 2)
                + curvature * np.diff(x) ** 2 / 24
            )
            if not np.all(np.isfinite(mean) & (mean > 0)):
                raise ValueError("Spin phase crossings lost frequency precision")
            result += np.bincount(
                np.arange(offset, limit) % nbin, weights=widths / mean, minlength=nbin
            )
    if not np.isfinite(result).all() or not np.isclose(
        result.sum(), sum(float(y - x) for x, y in intervals), atol=0, rtol=2e-12
    ):
        raise ValueError("Spin phase exposure lost observing duration")
    return result
