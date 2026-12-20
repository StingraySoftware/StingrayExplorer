"""Read frequency-bin geometry without changing saved spectra or their records."""

from copy import copy

import numpy as np


def rebin_history(spectrum):
    """Recorded rebin operations in creation order, including derived parents."""
    identity = getattr(spectrum, "result_identity", None) or {}
    record = identity.get("provenance") or identity
    operations = []
    seen = set()
    while record:
        if not isinstance(record, dict) or id(record) in seen:
            raise ValueError("The spectrum has an invalid frequency-rebin history")
        seen.add(id(record))
        if record.get("operation") == "rebin_spectrum":
            operations.append(record.get("parameters") or {})
        record = record.get("parent_provenance") or {}
    return list(reversed(operations))


def require_spectrum_columns(spectrum, *fields):
    """Do not silently recover withheld entries when converting to NumPy."""
    for field in fields:
        if np.ma.is_masked(getattr(spectrum, field, None)):
            raise ValueError(f"Resolve masked spectrum values in {field} first")


def require_spectrum_measurements(spectrum):
    """Stingray can also transform unnormalized arrays and both auto spectra."""
    for product in (spectrum, getattr(spectrum, "pds1", None), getattr(spectrum, "pds2", None)):
        if product is not None:
            require_spectrum_columns(
                product, "freq", "df", "k", "m", "power", "power_err",
                "unnorm_power", "unnorm_power_err",
            )


def frequency_bin_widths(spectrum):
    """Actual widths: linear rebin updates df; logarithmic rebin stores df*k.

    Stingray does not correctly propagate widths when rebinning an already
    logarithmically binned product. Historical products with that ancestry
    remain preservable, but cannot supply trustworthy integration weights.
    """
    require_spectrum_columns(spectrum, "freq", "df", "k")
    logarithmic = False
    for operation in rebin_history(spectrum):
        if logarithmic:
            raise ValueError(
                "The stored spectrum was rebinned after logarithmic rebinning, "
                "so its frequency-bin widths are not reliable. Rebin the original "
                "spectrum or a uniformly rebinned parent instead."
            )
        logarithmic = bool(operation.get("log"))
    frequency = np.asarray(spectrum.freq)
    resolution = np.asarray(spectrum.df)
    counts = np.asarray(getattr(spectrum, "k", 1))
    if (
        frequency.ndim != 1
        or not frequency.size
        or np.iscomplexobj(resolution)
        or np.iscomplexobj(counts)
    ):
        raise ValueError("The spectrum's frequency-bin widths are invalid")
    try:
        widths = np.broadcast_to(
            resolution.astype(float) * counts.astype(float), frequency.shape
        )
    except (TypeError, ValueError) as exception:
        raise ValueError(
            "The spectrum's frequency-bin widths do not align with its frequencies"
        ) from exception
    if not np.isfinite(widths).all() or np.any(widths <= 0):
        raise ValueError(
            "The spectrum's frequency-bin widths must be finite and positive"
        )
    return widths


def _indexed_spectrum(source, grid):
    """Detach the frequency coordinates including both cross-spectrum parents."""
    if len(source.freq) != len(grid) or not np.allclose(
        np.diff(source.freq), source.df, rtol=1e-7, atol=0
    ):
        raise ValueError("Cannot repair a nonuniform or misaligned Fourier grid")
    indexed = copy(source)
    indexed.freq = grid
    indexed.df = 1.
    for field in ("pds1", "pds2"):
        auto = getattr(source, field, None)
        if auto is not None:
            setattr(indexed, field, _indexed_spectrum(auto, grid))
    return indexed


def _restore_hz(child, parent, expected):
    if len(child.freq) != expected:
        raise ValueError("Stingray did not return every complete linear frequency group")
    child.freq = parent.freq[0] + (child.freq - 1.) * parent.df
    child.df *= parent.df
    for field in ("pds1", "pds2"):
        auto = getattr(parent, field, None)
        if auto is not None:
            _restore_hz(getattr(child, field), auto, expected)


NATIVE_LINEAR_INDEX_GEOMETRY = "fourier_index"


def linear_group_edges(grid, width, factor, complete):
    """The native source and Stingray's actual candidate linear boundaries."""
    edges = np.hstack([grid, grid[-1] + width])
    step = factor * width
    actual = np.arange(edges[0], edges[-1] + step, step)[:complete + 1]
    expected = edges[np.arange(complete + 1) * int(factor)]
    return edges, actual, expected


def native_index_centers(first, resolution, factor, length):
    """Reconstruct Stingray's integer-grid midpoint conversion exactly."""
    centers = np.arange(length, dtype=float) * int(factor) + (int(factor) + 1) / 2
    return first + (centers - 1.) * resolution


def native_linear_index_required(spectrum, factor, physical):
    """Authorize new index rebin only for proven original wider PSDs.

    This is distinct from the existing group-count correction: Stingray may
    return the correct count while its rounded edges spill fractional powers
    between groups. Model likelihoods require genuinely disjoint Fourier bins.
    """
    if not float(factor).is_integer() or factor < 1:
        return False
    grid = np.asarray(spectrum.freq)
    power_dtype = np.asarray(spectrum.power).dtype
    complete = len(grid) // int(factor)
    if (
        grid.dtype.kind != "f"
        or power_dtype.kind != "f"
        or np.finfo(grid.dtype).nmant <= np.finfo(np.float64).nmant
        or np.finfo(power_dtype).nmant <= np.finfo(np.float64).nmant
        or len(physical.freq) != complete
        or not complete
    ):
        return False
    edges, actual, expected = linear_group_edges(grid, spectrum.df, factor, complete)
    if not np.all(np.diff(edges) > 0) or np.array_equal(actual, expected):
        return False
    # The wider normalization and original positive Fourier grid must both
    # pass the existing strict scientific identity/evaluation proofs.
    from .modeling_service import (
        eligible_psd, frequency_grid_encoding, power_evaluation_encoding,
    )

    try:
        _, evaluated, _, _ = eligible_psd(spectrum)
        return (
            frequency_grid_encoding(grid, evaluated) is not None
            and power_evaluation_encoding(spectrum) is not None
        )
    except ValueError:
        return False


def indexed_linear_rebin(spectrum, factor, expected):
    """Run Stingray on exact whole Fourier indices and restore native Hz."""
    grid = np.arange(1, len(spectrum.freq) + 1, dtype=float)
    indexed = _indexed_spectrum(spectrum, grid)
    result = indexed.rebin(f=factor)
    _restore_hz(result, spectrum, expected)
    return result


def rebin_linear_spectrum(spectrum, factor, warnings, *, settings=None):
    """Use Stingray, preserving full integer groups at rounded endpoints."""
    # The first positional argument is spacing in Hz, not a factor.
    result = spectrum.rebin(f=factor)
    if not float(factor).is_integer() or factor < 1:
        return result
    expected = len(spectrum.freq) // int(factor)
    if len(result.freq) == expected:
        if settings is None or not native_linear_index_required(spectrum, factor, result):
            return result
        # Preserve the old unmarked path for archival replay. Only a new
        # producer records that the native physical edges needed correction.
        settings["linear_bin_geometry"] = NATIVE_LINEAR_INDEX_GEOMETRY
    # In rebin_data a duration ratio of e.g. 8.999999999999998 can
    # discard the entire ninth group. On a regular grid, translation
    # and scaling to bin indices preserve exactly the same membership.
    result = indexed_linear_rebin(spectrum, factor, expected)
    warnings.append(
        "Corrected frequency edge rounding by running Stingray on Fourier "
        "bin indices and restoring the grouped frequencies in Hz."
    )
    return result


def _legacy_group_errors(values, source, result, factor):
    """Propagate standard errors over the same groups as linear rebin_data.

    Older versions take sqrt(sum(weight * error)). Feeding variances would
    still leave fractional weights unsquared. Keep the upstream powers and
    compute the norm of the weighted errors, one output window at a time.
    """
    if np.shape(values) != np.shape(source.freq) or np.ma.is_masked(values):
        raise ValueError("Use aligned, unmasked spectrum uncertainties")
    size = len(result.freq)
    if float(factor).is_integer():
        width = int(factor)
        groups = values[:size * width].reshape(size, width)
        return np.hypot.reduce(groups, axis=1) / width

    # Stingray uses the frequency coordinates as left edges for overlap
    # weighting, including the final sample's explicit width.
    edges = np.append(source.freq, source.freq[-1] + source.df)
    boundaries = np.arange(edges[0], edges[-1] + result.df, result.df)[:size + 1]
    if len(boundaries) != size + 1 or np.any(np.diff(edges) <= 0):
        raise ValueError("Cannot align linear frequency groups and their errors")
    starts = np.searchsorted(edges, boundaries[:-1], side="right") - 1
    ends = np.searchsorted(edges, boundaries[1:], side="left").clip(max=len(values))
    errors = np.empty(size, dtype=np.result_type(values, float))
    for i, (start, end) in enumerate(zip(starts, ends)):
        if start < 0 or end <= start:
            raise ValueError("A linear frequency group has no contributing bins")
        left, right = edges[start:end], edges[start + 1:end + 1]
        weights = (np.minimum(right, boundaries[i + 1]) - np.maximum(left, boundaries[i])) / (right - left)
        errors[i] = np.hypot.reduce(values[start:end] * weights) / weights.sum()
    return errors


def repair_legacy_power_errors(source, result, factor):
    """Correct real power errors, including the two auto spectra of a cross spectrum."""
    from .misc_service import LINEAR_REBIN_NEEDS_VARIANCE_INPUT

    if not LINEAR_REBIN_NEEDS_VARIANCE_INPUT:
        return False
    applied = False
    for field in ("power_err", "unnorm_power_err"):
        values = getattr(source, field, None)
        if values is not None and not np.iscomplexobj(values):
            setattr(result, field, _legacy_group_errors(values, source, result, factor))
            applied = True
    for field in ("pds1", "pds2"):
        auto = getattr(source, field, None)
        if auto is not None:
            applied |= repair_legacy_power_errors(auto, getattr(result, field), factor)
    return applied


def propagate_cross_errors(source, result, factor):
    """Propagate the two component errors stored in each complex number."""
    from stingray.utils import rebin_data
    from .misc_service import LINEAR_REBIN_NEEDS_VARIANCE_INPUT

    def combine(values):
        if LINEAR_REBIN_NEEDS_VARIANCE_INPUT:
            return _legacy_group_errors(values, source, result, factor)
        if float(factor).is_integer():
            width = int(factor)
            pairs = values[:len(result.freq) * width].reshape(-1, width)
            return np.hypot.reduce(pairs, axis=1) / width
        # Fractional groups share inputs. Apply Stingray's actual overlap
        # weights independently to the two real-valued uncertainty columns.
        _, _, errors, _ = rebin_data(
            source.freq, values, result.df, yerr=values, dx=source.df, method="mean"
        )
        if errors.shape != result.freq.shape:
            raise ValueError("Rebinned cross-spectrum uncertainties are misaligned")
        return errors

    applied = False
    for field in ("power_err", "unnorm_power_err"):
        error = getattr(source, field, None)
        if error is None or not np.iscomplexobj(error):
            continue
        if np.ma.is_masked(error) or np.shape(error) != np.shape(source.freq):
            raise ValueError("Use aligned, unmasked cross-spectrum uncertainties")
        # Assign independently so one undefined component cannot contaminate
        # the other through multiplication by a complex unit.
        corrected = np.empty(result.freq.shape, dtype=np.result_type(error, complex))
        corrected.real = combine(error.real)
        corrected.imag = combine(error.imag)
        setattr(result, field, corrected)
        applied = True
    return applied


def require_unrebinned_frequencies(spectrum):
    """Keep sinusoidal amplitude limits separate from frequency averaging.

    m combines time-segment and frequency averaging. Only the former preserves
    a sinusoid's mean signal power per segment, so m alone cannot establish a
    valid amplitude conversion. Missing geometry is refused, never inferred by
    rewriting a historical record.
    """
    widths = frequency_bin_widths(spectrum)
    try:
        samples = float(spectrum.n)
        bin_time = float(spectrum.dt)
    except (AttributeError, TypeError, ValueError) as exception:
        raise ValueError(
            "The original Fourier binning is unavailable; create an original "
            "power spectrum before calculating a modulation upper limit"
        ) from exception
    if (
        not np.isfinite(samples)
        or samples <= 0
        or not np.isfinite(bin_time)
        or bin_time <= 0
    ):
        raise ValueError(
            "The original Fourier binning is unavailable; create an original "
            "power spectrum before calculating a modulation upper limit"
        )
    fundamental = 1.0 / (samples * bin_time)
    spacing = np.diff(np.asarray(spectrum.freq, dtype=float))
    if (
        rebin_history(spectrum)
        or not np.allclose(widths, fundamental, rtol=1e-7, atol=0)
        or not np.allclose(spacing, fundamental, rtol=1e-7, atol=0)
    ):
        raise ValueError(
            "Modulation upper limits are unavailable for frequency-rebinned "
            "spectra: averaging frequency bins dilutes a narrow sinusoidal "
            "signal. Use the original spectrum before frequency rebinning; "
            "averaging time segments is supported."
        )
