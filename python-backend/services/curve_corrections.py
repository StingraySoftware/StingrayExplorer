"""Subtract recorded or independently measured backgrounds from stored curves."""

import numpy as np

from .analysis_helpers import timing_reference_error
from .curve_exposure import measurement_variance, scaled_fractions


def require_normalized(curve, indices):
    exposure = getattr(curve, "frac_exp", None)
    if exposure is not None and (
        np.shape(exposure) != curve.time.shape
        or not np.all(np.asarray(exposure)[indices] == 1)
    ):
        raise ValueError(
            "Correct partial exposures before subtracting a background or baseline"
        )


def _aligned_column(curve, key, indices):
    values = np.asarray(getattr(curve, key, None))
    if values.shape != curve.time.shape or values.dtype.kind not in "iuf":
        raise ValueError(f"An aligned {key} column is required")
    values = values[indices].astype(np.longdouble)
    if not np.isfinite(values).all() or np.any(values < 0):
        raise ValueError(f"{key} must have finite nonnegative values")
    return values


def subtract_background(curves, indices, output, scale, warnings, other_indices=None):
    source = curves[0]
    require_normalized(source, indices)
    if getattr(source, "background_estimate", None) is not None:
        raise ValueError("Background was already subtracted from this curve")
    if len(curves) == 1:
        counts = _aligned_column(source, "bg_counts", indices)
        ratio = _aligned_column(source, "bg_ratio", indices)
        if np.any(ratio <= 0):
            raise ValueError("Source to background area ratios must be positive")
        fractions = scaled_fractions(source, indices)
        if fractions is not None:
            ratio = ratio / fractions
        background = counts * ratio
        variance = counts * ratio**2
        warnings.append(
            "Stored background counts assume independent Poisson noise and the same live exposure as the source."
        )
    else:
        other = curves[1]
        issue = timing_reference_error(source, other)
        if issue:
            raise ValueError(issue)
        require_normalized(other, other_indices)
        if source.dt != other.dt or not np.array_equal(
            source.time[indices], other.time[other_indices]
        ):
            raise ValueError(
                "Both curves must have identical observed bins and bin widths"
            )
        background = (
            np.asarray(other.counts, dtype=np.longdouble)[other_indices] * scale
        )
        variance = (
            measurement_variance(other, other_indices) * np.longdouble(scale) ** 2
        )
        warnings.append(
            "The two curves are assumed statistically independent. Check the extraction regions and supplied scale."
        )
    corrected = np.asarray(source.counts, dtype=np.longdouble)[indices] - background
    errors = np.sqrt(measurement_variance(source, indices) + variance)
    if not np.isfinite(corrected).all() or not np.isfinite(errors).all():
        raise ValueError(
            "Unrepresentable background-subtracted counts or uncertainties"
        )
    output.counts = corrected
    output.counts_err = errors
    output.err_dist = "gauss"
    output.background_estimate = background
    output.background_error = np.sqrt(variance)
