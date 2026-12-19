"""Validity and noise of sampled curves with fractional exposure."""

import numpy as np

from .scientific_compatibility import stored_gti


def exact_bin_grid(time, dt):
    """Can the regular grid be stepped exactly from its first centre?

    Use the coarsest timestamp spacing across the ordered grid. A tolerance
    on exactly representable edges can admit a photon outside the requested
    interval. Keep the existing allowance on decimal and mixed precision grids.
    """
    half = np.longdouble(dt) / 2
    scale = max(1, abs(np.longdouble(time[0])), abs(np.longdouble(time[-1]))) + half
    dtype = time.dtype.type if time.dtype.kind == "f" and time.dtype.itemsize < 8 else float
    spacing = np.spacing(dtype(scale))
    return half >= spacing and half % spacing == 0 and time[0] % spacing == 0


def require_curve_samples(curve, indices=slice(None), *, errors=False):
    """Reject missing measurements before array conversion drops their masks."""
    for label, column in (
        ("times", curve.time),
        ("GTI boundaries", stored_gti(curve)),
        ("exposure flags", getattr(curve, "exposure_accepted", None)),
    ):
        if np.ma.is_masked(column):
            raise ValueError(f"Resolve masked light-curve {label} before selecting bins")
    keys = ("counts", "frac_exp", "input_frac_exp")
    if errors:
        keys += ("_counts_err", "_countrate_err")
    require_unmasked_columns(curve, indices, *keys)


def require_unmasked_columns(curve, indices, *keys):
    """Check only the measurements used by the selected estimator."""
    for key in keys:
        column = getattr(curve, key, None)
        if not np.ma.is_masked(column):
            continue
        mask = np.ma.getmaskarray(column)
        if mask.shape != curve.time.shape or mask[indices].any():
            raise ValueError(
                f"The selected bins contain masked {key.lstrip('_')}. "
                "Choose a range with complete measurements."
            )


def accepted_bins(curve):
    """Distinguish a valid measured zero from a rejected FITS grid placeholder."""
    accepted = getattr(curve, "exposure_accepted", None)
    if accepted is None:
        return np.ones(len(curve.time), dtype=bool)
    valid = np.asarray(accepted)
    if valid.shape != curve.time.shape or valid.dtype.kind != "b":
        raise ValueError("Invalid light-curve exposure flags")
    return valid.copy()


def scaled_fractions(curve, indices):
    """Exposure used for counts already normalized to a full bin, if recorded."""
    original = getattr(curve, "input_frac_exp", None)
    if original is None:
        return None
    original = np.asarray(original)
    if original.shape != curve.time.shape or original.dtype.kind not in "iuf":
        raise ValueError("Exposure must supply one fraction per bin")
    fractions = original[indices]
    if not np.isfinite(fractions).all() or np.any((fractions <= 0) | (fractions > 1)):
        raise ValueError("Invalid fractional exposure for an accepted bin")
    return fractions


def measurement_variance(curve, indices):
    """Variance in count units, respecting the original measurement model."""
    model = str(curve.err_dist).lower()
    if model == "poisson":
        counts = np.asarray(curve.counts, dtype=np.longdouble)[indices]
        if np.any(counts < 0):
            raise ValueError("Poisson counting errors require nonnegative data")
        fractions = scaled_fractions(curve, indices)
        return counts if fractions is None else counts / fractions
    if model != "gauss" or (
        getattr(curve, "_counts_err", None) is None
        and getattr(curve, "_countrate_err", None) is None
    ):
        raise ValueError("Supply measurement errors or use Poisson counts")
    errors = np.asarray(curve.counts_err, dtype=np.longdouble)[indices]
    if not np.isfinite(errors).all() or np.any(errors < 0):
        raise ValueError("Invalid light-curve uncertainties")
    return errors**2


def raw_fractions(curve, indices):
    """Validate live fractions before selection or aggregation."""
    raw = np.asarray(curve.frac_exp)
    if raw.shape != curve.time.shape or raw.dtype.kind not in "iuf":
        raise ValueError("Fractional exposures must align with the stored bins")
    fractions = raw[indices].astype(np.longdouble)
    if not np.isfinite(fractions).all() or np.any(
        (fractions < 0) | (fractions > 1)
    ):
        raise ValueError("Exposure fractions must be finite and between zero and one")
    return fractions


def exposure_selection(curve, indices, minimum, warnings):
    raw = getattr(curve, "frac_exp", None)
    normalized = scaled_fractions(curve, indices)
    if raw is not None and normalized is not None:
        raise ValueError("Ambiguous raw and previously applied exposure columns")
    if raw is None:
        if normalized is None and getattr(curve, "exposure_accepted", None) is None:
            raise ValueError(
                "This curve has no recorded exposure fractions or validity flags"
            )
        fractions = normalized if normalized is not None else np.ones(len(indices))
        warnings.append(
            "Kept previously scaled FITS values without dividing by exposure again."
        )
    else:
        fractions = raw_fractions(curve, indices)
    keep = (fractions > 0) & (fractions >= minimum)
    if not keep.any():
        raise ValueError("No bins meet the exposure threshold")
    retained = indices[keep]
    removed = len(curve.time) - len(retained)
    if removed:
        warnings.append(
            f"Excluded {removed:,} {'bin' if removed == 1 else 'bins'} "
            "outside good times or failing exposure checks."
        )
    return retained, fractions[keep], raw is not None


def normalize_exposure(curve, output, indices, fractions, divide, warnings):
    """Scale raw counts and standard errors once. Keep the original f per bin."""
    scale = fractions if divide else 1
    with np.errstate(over="ignore", invalid="ignore"):
        counts = np.asarray(curve.counts, dtype=np.longdouble)[indices] / scale
        errors = np.sqrt(measurement_variance(curve, indices)) / scale
    if not np.isfinite(counts).all() or not np.isfinite(errors).all():
        raise ValueError(
            "Exposure correction produced unrepresentable counts or errors"
        )
    if divide:
        output.counts = counts
        output.frac_exp = None
        output.input_frac_exp = fractions.copy()
        output.exposure_accepted = np.ones(len(indices), dtype=bool)
    if np.any(fractions != 1):
        output.counts_err = errors
        output.err_dist = "gauss"
        warnings.append(
            "Exposure-normalized counts use propagated standard errors with the exposure held fixed."
        )
