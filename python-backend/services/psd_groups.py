"""Geometry and conditional independent-Gamma model for whole Fourier bins."""

from numbers import Real

import numpy as np

CONVENTION = "Common mean at each group center for all constituent Fourier bins. Independent equal-scale Gamma powers within each group. No window convolution."
LIMITATION = "This grouped Gamma model assumes a common mean within each group. Curvature or narrow peaks within a group violate that assumption. Check the original spectrum before interpreting the fit."


def geometry(frequency, temporal, counts, resolution):
    """Require contiguous equal-weight groups of original positive frequencies."""
    frequency = np.asarray(frequency, dtype=float)
    if (
        not isinstance(resolution, Real)
        or isinstance(resolution, (bool, np.bool_))
        or not np.isfinite(resolution)
        or resolution <= 0
        or not 1 <= temporal <= 2**53 - 1
        or int(temporal) != temporal
    ):
        raise ValueError("Invalid grouped spectrum resolution or temporal averaging")
    if (
        np.ma.isMaskedArray(counts)
        or isinstance(counts, (list, tuple))
        and any(isinstance(v, (bool, np.bool_)) for v in counts)
    ):
        raise ValueError("Original frequency counts must be unmasked integers")
    integers = np.asarray(counts)
    if (
        integers.dtype.kind not in "ui"
        or integers.shape != frequency.shape
        or not len(integers)
        or np.any(integers < 1)
        or np.any(integers > (2**53 - 1) // int(temporal))
    ):
        raise ValueError(
            "Each PSD group needs a positive integer number of original powers"
        )
    widths = integers.astype(float)
    start = frequency[0] / resolution - (widths[0] - 1) / 2
    first = np.rint(start)
    centers = first + np.cumsum(widths) - (widths + 1) / 2
    if (
        first < 1
        or not np.isfinite(centers).all()
        or centers[-1] > 2**52
        or not np.allclose(frequency / resolution, centers, atol=1e-6, rtol=0)
    ):
        raise ValueError(
            "PSD groups must cover contiguous original Fourier bins without overlap"
        )
    return {
        "fourier_resolution": float(resolution),
        "first_fourier_bin": int(first),
        "bin_counts": integers.tolist(),
    }


def effective_averages(record):
    group = record.get("grouping")
    if group is None:
        return float(record["m"])
    return np.asarray(group["bin_counts"], dtype=float) * record["m"]
