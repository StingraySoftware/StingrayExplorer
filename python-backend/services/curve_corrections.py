"""Subtract recorded or independently measured backgrounds from stored curves."""

import numpy as np

from .analysis_helpers import timing_reference_error
from .curve_exposure import measurement_variance, require_unmasked_columns, scaled_fractions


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
    require_unmasked_columns(curve, indices, key)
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


def _rebin_background(source, output, factor, warnings, aggregate):
    """Preserve raw Poisson controls only where they still have one scale."""
    counts = getattr(source, "bg_counts", None)
    ratio = getattr(source, "bg_ratio", None)
    if counts is None and ratio is None:
        return
    for column in (counts, ratio):
        if column is not None and (
            np.shape(column) != source.time.shape or np.asarray(column).dtype.kind not in "iuf"
        ):
            raise ValueError("Stored background columns must align with the count grid")

    # A fraction of a Poisson count is not a new independent measurement.
    # Preserve the source and expose missing values on the new grid rather
    # than letting an estimator assume there was no recorded background.
    if not float(factor).is_integer():
        for key in ("bg_counts", "bg_ratio"):
            if getattr(source, key, None) is not None:
                setattr(output, key, np.ma.array(np.zeros(len(output.time)), mask=True))
        warnings.append(
            "Fractional rebinning splits background measurements. Stored background "
            "columns are masked. Subtract on the original grid before rebinning."
        )
        return

    start = np.searchsorted(source.time, output.time - output.dt / 2)
    stop = np.searchsorted(source.time, output.time + output.dt / 2)
    if np.any(stop - start != factor):
        raise ValueError("The stored background does not share the rebinned count grid")

    def any_in_group(flags):
        prefix = np.r_[0, np.cumsum(flags, dtype=np.int64)]
        return prefix[stop] != prefix[start]

    def varies(values):
        changes = np.cumsum(np.diff(np.asarray(values)) != 0, dtype=np.int64)
        transitions = np.r_[0, changes]
        return transitions[stop - 1] != transitions[start]

    incomplete = False
    if counts is not None:
        raw = np.asarray(counts)
        rejected = np.ma.getmaskarray(counts) | ~np.isfinite(raw) | (raw < 0)
        missing = any_in_group(rejected)
        totals = aggregate(np.where(rejected, 0, raw)).counts
        output.bg_counts = np.ma.array(totals, mask=missing) if missing.any() else totals
        incomplete = missing.any()
    if ratio is not None:
        areas = np.asarray(ratio)
        rejected = np.ma.getmaskarray(ratio) | ~np.isfinite(areas) | (areas <= 0)
        invalid = any_in_group(rejected) | varies(areas)
        # For a corrected source each control would be divided by its
        # own live fraction. A mean fraction cannot reproduce that sum.
        applied = getattr(source, "input_frac_exp", None)
        if applied is not None:
            invalid |= varies(applied)
        scales = areas[start]
        output.bg_ratio = np.ma.array(scales, mask=invalid) if invalid.any() else scales
        incomplete |= invalid.any()
    if incomplete:
        warnings.append(
            "Masked rebinned background values where measurements were missing or "
            "their scales differed. Subtract on the original grid before rebinning."
        )


def rebin_corrections(source, output, factor, warnings):
    """Use exactly the same GTI, tail and fractional-bin rules as the data."""
    from copy import copy

    from .curve_exposure import accepted_bins, raw_fractions
    from .scientific_compatibility import rebin_lightcurve_with_standard_errors

    def aggregate(values, errors=None):
        column = copy(source)
        column.counts = np.asarray(values, dtype=np.longdouble)
        if errors is None:
            result = column.rebin(f=factor)
        else:
            column.counts_err = np.asarray(errors, dtype=np.longdouble)
            result, _ = rebin_lightcurve_with_standard_errors(column, factor)
        if not np.array_equal(result.time, output.time):
            raise ValueError("Rebinned correction and count grids do not match")
        return result

    if getattr(source, "background_estimate", None) is not None:
        background = aggregate(source.background_estimate, source.background_error)
        output.background_estimate = background.counts
        output.background_error = background.counts_err
    if getattr(source, "baseline_counts", None) is not None:
        output.baseline_counts = aggregate(source.baseline_counts).counts
    if getattr(source, "exposure_accepted", None) is not None:
        accepted = accepted_bins(source)
        output.exposure_accepted = (
            np.ones(len(output.time), dtype=bool)
            if accepted.all()
            else aggregate(~accepted).counts == 0
        )
        if not output.exposure_accepted.all():
            warnings.append(
                "Rebinned samples containing rejected input bins remain flagged. "
                "Use Correct exposure to exclude them."
            )
    original = getattr(source, "input_frac_exp", None)
    if getattr(source, "frac_exp", None) is not None:
        if original is not None:
            raise ValueError("Ambiguous raw and previously applied exposure columns")
        # Sum the live durations using the same overlap weights as the
        # measured counts. The new duration is factor times the input dt.
        live = raw_fractions(source, slice(None))
        output.frac_exp = np.clip(aggregate(live).counts / factor, 0, 1)
    if original is not None:
        # Keep the mean live fraction for thresholding. The variance of
        # sum(N_i / f_i) depends on the individual f_i, not their mean.
        original = np.asarray(original)
        accepted = accepted_bins(source)
        fractions = scaled_fractions(source, accepted)
        safe = np.where(np.isfinite(original) & (original >= 0) & (original <= 1), original, 0)
        output.input_frac_exp = np.clip(aggregate(safe).counts / factor, 0, 1)
        if source.err_dist == "poisson" and np.any(fractions != 1):
            errors = np.zeros(len(source.time), dtype=np.longdouble)
            errors[accepted] = np.sqrt(measurement_variance(source, accepted))
            output.counts_err = aggregate(source.counts, errors).counts_err
            output.err_dist = "gauss"
            warnings.append(
                "Rebinned errors propagate the Poisson variance at each original live fraction."
            )
    _rebin_background(source, output, factor, warnings, aggregate)
