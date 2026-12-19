"""Geometry and conditional independent-Gamma model for whole Fourier bins."""

from numbers import Real

import numpy as np

CONVENTION = "Common mean at each group center for all constituent Fourier bins. Independent equal-scale Gamma powers within each group. No window convolution."
LIMITATION = "This grouped Gamma model assumes a common mean within each group. Curvature or narrow peaks within a group violate that assumption. Check the original spectrum before interpreting the fit."


def require_unmasked(*values):
    """Check for withheld entries before NumPy can expose their backing data.

    Astropy MaskedNDArray carries a mask without being a numpy.ma.MaskedArray.
    """
    if any(np.ma.is_masked(value) for value in values):
        raise ValueError("PSD fitting cannot use masked data")


def require_unmasked_spectrum(spectrum):
    """The bin arrays and the metadata defining their shape are inseparable."""
    require_unmasked(*(getattr(spectrum, name, None) for name in (
        "freq", "power", "n", "dt", "m", "k", "df",
    )))


def geometry(frequency, temporal, counts, resolution):
    """Require contiguous equal-weight groups of original positive frequencies."""
    require_unmasked(frequency, counts, temporal, resolution)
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
    require_unmasked(group["bin_counts"])
    return np.asarray(group["bin_counts"], dtype=float) * record["m"]


def _verify_log_membership(freq, counts, resolution, factor):
    """Check the bounds of each contiguous group against Stingray's log edges."""
    if int(counts.sum()) != len(freq):
        raise ValueError("Logarithmic groups must cover the original PSD")
    # Use the same recurrence as rebin_data_log. An analytic geometric sum
    # can land on the other side of a measured frequency after rounding.
    width = resolution
    edge = float(freq[0]) * 0.5 + width
    stop = 0
    for size in counts:
        stop += int(size)
        if (
            not np.isfinite(edge)
            or freq[stop - 1] >= edge
            or (stop < len(freq) and freq[stop] < edge)
        ):
            raise ValueError("Logarithmic groups disagree with the recorded rebin factor")
        if stop < len(freq):
            following = edge + width * (1.0 + factor)
            width, edge = following - edge, following


def verify_source(state, spectrum, expected_original=None):
    """Reconstruct every group against the identified unrebinned spectrum."""
    from .modeling_service import (
        eligible_psd,
        frequency_grid_encoding,
        _reject_correction_flags,
        _require_float64_exact,
    )
    from .spectrum_binning import frequency_bin_widths
    from .spectrum_products import spectrum_identity

    identity = spectrum_identity(spectrum)
    provenance = identity.get("provenance") or {}
    parent = provenance.get("parent_result") or {}
    if (
        identity.get("schema") != "stingray-explorer.spectrum-result.v1"
        or not identity.get("result_id")
        or not identity.get("backend_session_id")
        or provenance.get("operation") != "rebin_spectrum"
        or not parent.get("name")
        or not parent.get("result_id")
        or parent.get("result_id") == identity["result_id"]
        or expected_original is not None
        and parent["result_id"] != expected_original
    ):
        raise ValueError("Select a single rebin of an identified original PSD")
    original = state.get_spectrum_data(parent["name"])
    if original is None:
        raise ValueError("The original spectrum is no longer available")
    root, freq, power, temporal = eligible_psd(original)
    if any(
        root.get(key) != parent.get(key) for key in ("result_id", "backend_session_id")
    ):
        raise ValueError("The original spectrum identity changed")
    if (
        type(spectrum) is not type(original)
        or spectrum.norm != original.norm
        or spectrum.err_dist != "poisson"
        or spectrum.dt != original.dt
        or spectrum.n != original.n
    ):
        raise ValueError("Grouped PSD metadata disagree with the original spectrum")
    params = provenance.get("parameters") or {}
    for value in (spectrum, provenance, params):
        _reject_correction_flags(value)
    resolution = float(original.df)
    require_unmasked_spectrum(spectrum)
    for values in (spectrum.power, spectrum.m, spectrum.k):
        if np.ma.isMaskedArray(values):
            raise ValueError("Grouped spectra cannot contain masked data")
        _require_float64_exact(np.asarray(values), "group values")
    frequency = np.asarray(spectrum.freq)
    observed = np.asarray(spectrum.power)
    if (
        frequency.ndim != 1
        or len(frequency) < 3
        or frequency.shape != observed.shape
        or np.any(observed <= 0)
    ):
        raise ValueError("Select at least three positive grouped PSD powers")
    widths = frequency_bin_widths(spectrum) / resolution
    if np.any(widths > len(freq)) or np.any(widths < 0.5):
        raise ValueError("Invalid grouped spectrum widths")
    counts = np.rint(widths).astype(np.int64)
    factor = params.get("rebin_factor")
    if (
        not isinstance(factor, Real)
        or isinstance(factor, bool)
        or not np.isfinite(factor)
        or factor <= 0
    ):
        raise ValueError("The rebin factor is invalid")
    declared = identity.get("parameters") or {}
    if any(key in declared and declared[key] != params.get(key)
           for key in ("log", "rebin_factor")):
        raise ValueError("The recorded frequency rebin settings disagree")
    if params.get("log") is False:
        if not float(factor).is_integer() or not np.all(counts == factor):
            raise ValueError(
                "Fractional rebinning shares Fourier powers across bins. Use a whole-number factor."
            )
        if len(counts) != len(freq) // int(factor):
            # With non-binary df, rebin_data can drop a final whole bin
            # when the duration ratio rounds just below an integer. Retain
            # that exact historical grid only if its edge count agrees.
            step = resolution * factor
            span = freq[-1] - freq[0] + resolution
            edge_count = int(np.ceil((freq[-1] + resolution + step - freq[0]) / step))
            expected = edge_count - 1 - int(span / step % 1 > 0)
            if len(freq) % int(factor) or len(counts) != expected:
                raise ValueError("Missing or unexpected complete linear PSD groups")
    elif params.get("log") is True:
        _verify_log_membership(freq, counts, resolution, factor)
    else:
        raise ValueError("The rebin convention is missing")
    if not np.allclose(widths, counts, rtol=0, atol=1.0e-7) or not np.array_equal(
        np.broadcast_to(spectrum.m, frequency.shape), counts.astype(float) * temporal
    ):
        raise ValueError("Grouped spectrum widths and averaging disagree")
    try:
        _require_float64_exact(frequency, "group values")
    except ValueError as loss:
        # Stingray's integer linear rebin uses its original native grid to
        # construct centers. A non-binary original resolution can retain
        # extra precision at that stage on x86. Verify those exact centers,
        # not just their rounded coordinates or approximate membership.
        original_frequency = np.asarray(original.freq)
        if (
            params.get("log") is not False
            or frequency.dtype != original_frequency.dtype
            or frequency_grid_encoding(original_frequency, freq) is None
            or not np.isfinite(frequency).all()
        ):
            raise
        native_resolution = original_frequency.dtype.type(original.df)
        group_width = native_resolution * int(factor)
        first_center = (original_frequency[0] - 0.5 * native_resolution) + 0.5 * group_width
        expected = np.arange(len(frequency)) * group_width + first_center
        if spectrum.df != group_width or not np.array_equal(frequency, expected):
            raise loss
        frequency = frequency.astype(np.float64)
        if (
            not np.isfinite(frequency).all()
            or np.any(frequency <= 0)
            or np.any(np.diff(frequency) <= 0)
        ):
            raise loss
    group = geometry(frequency, temporal, counts, resolution)
    starts = np.cumsum(counts) - counts + group["first_fourier_bin"] - 1
    end = int(starts[-1] + counts[-1])
    if (
        starts[0] != 0
        or end > len(power)
        or not np.allclose(
            freq[:end] / resolution, np.arange(1, end + 1), atol=1e-6, rtol=0
        )
    ):
        raise ValueError("The original PSD is missing Fourier bins")
    independent = np.add.reduceat(power[:end].astype(float), starts) / counts
    if not np.allclose(independent, observed, rtol=2e-12, atol=0):
        raise ValueError("Rebinned powers differ from the original group means")
    return (
        identity,
        frequency,
        observed,
        temporal,
        counts,
        resolution,
        parent["result_id"],
    )
