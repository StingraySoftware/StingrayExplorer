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


def subtract_baseline(curve, indices, breaks, output, request, warnings):
    """Fit the asymmetric least-squares baseline independently on each run."""
    from stingray.utils import baseline_als

    require_normalized(curve, indices)
    if getattr(curve, "baseline_counts", None) is not None:
        raise ValueError("A baseline was already subtracted from this curve")
    if len(indices) * request.iterations > 5_000_000 or len(breaks) > 1025:
        raise ValueError(
            "Limit baseline work to 5,000,000 bin iterations and 1,024 runs"
        )
    if np.min(np.diff(breaks)) < 3:
        raise ValueError("Each observed run needs at least three bins for a baseline")
    counts = np.asarray(curve.counts[indices], dtype=float)
    if not np.isfinite(counts).all():
        raise ValueError("Counts exceed the baseline solver precision")
    baseline = np.empty_like(counts)
    for start, stop in zip(breaks[:-1], breaks[1:]):
        values = counts[start:stop]
        # An affine series has exactly zero curvature and zero residual.
        # Passing all ties into the iterative reweighting can zero every weight.
        if np.all(np.diff(values, n=2) == 0):
            baseline[start:stop] = values
            continue
        _, fitted = baseline_als(
            np.asarray(output.time[start:stop]),
            values,
            lam=request.smoothing,
            p=request.asymmetry,
            niter=request.iterations,
            return_baseline=True,
            offset_correction=False,
        )
        baseline[start:stop] = fitted
    corrected = counts - baseline
    errors = np.sqrt(measurement_variance(curve, indices))
    if not np.isfinite(corrected).all() or not np.isfinite(errors).all():
        raise ValueError(
            "Unstable baseline fit. Check the smoothing and asymmetry parameters."
        )
    output.baseline_counts = baseline
    output.counts = corrected
    output.counts_err = errors
    output.err_dist = "gauss"
    warnings.append(
        "Baseline fitted separately within each observed run. Reported errors describe the input measurements only. "
        "They exclude fit uncertainty and correlations induced by detrending."
    )
