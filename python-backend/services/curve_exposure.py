"""Validity and noise of sampled curves with fractional exposure."""

import numpy as np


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
