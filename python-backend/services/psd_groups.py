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


def _exact_rebin_fields(stored, replay):
    """Compare native numerical arrays, including the unnormalized powers."""
    for field in ("freq", "power", "unnorm_power", "power_err", "unnorm_power_err", "df", "m", "k"):
        left = getattr(stored, field, None)
        right = getattr(replay, field, None)
        require_unmasked(left, right)
        if left is None and right is None:
            continue
        actual = np.asarray(left)
        expected = np.asarray(right)
        if actual.dtype != expected.dtype or not np.array_equal(actual, expected):
            raise ValueError(f"Native PSD group {field} differs from its original rebin")


def _native_linear_replay(original, factor, *, producer_error_method=None, indexed_geometry=False):
    from .spectrum_binning import (
        indexed_linear_rebin, linear_group_edges, native_linear_index_required,
        rebin_linear_spectrum, repair_legacy_power_errors,
    )

    replay = original.rebin(f=factor)
    width = original.df
    grid = np.asarray(original.freq)
    group_size = int(factor)
    complete = len(grid) // group_size
    if indexed_geometry:
        if not native_linear_index_required(original, factor, replay):
            raise ValueError("Invalid native Fourier-index PSD group producer")
        replay = indexed_linear_rebin(original, factor, complete)
        grid = np.arange(1, len(grid) + 1, dtype=float)
        width = 1.
    elif len(replay.freq) != complete:
        # The production rebin retries on Fourier indices if the physical
        # grid loses a complete group to edge rounding. Only that exact
        # retry can authorize the corresponding stored native result.
        replay = rebin_linear_spectrum(original, factor, [])
        grid = np.arange(1, len(grid) + 1, dtype=float)
        width = 1.
    edges, actual_boundaries, expected_boundaries = linear_group_edges(grid, width, factor, complete)
    if (
        not np.all(np.diff(edges) > 0)
        or len(replay.freq) != complete
        or not np.array_equal(actual_boundaries, expected_boundaries)
    ):
        raise ValueError("Native linear PSD groups must have exact whole-bin boundaries")
    # At exactly aligned edges Stingray's accumulation is the sum of
    # the complete interior bins followed by the last bin, divided by
    # the integer count. Reconstruct in the original numerical dtype.
    fraction_dtype = np.result_type(edges.dtype, actual_boundaries.dtype)
    for field in ("power", "unnorm_power"):
        values = np.asarray(getattr(original, field))
        groups = values[:complete * group_size].reshape(complete, group_size)
        accumulated = groups[:, :-1].sum(axis=1)
        accumulated += groups[:, -1] * fraction_dtype.type(1)
        expected = accumulated / group_size
        if not np.array_equal(getattr(replay, field), expected):
            raise ValueError(f"Native linear PSD group {field} differs from its whole-bin mean")
    if producer_error_method is None:
        repair_legacy_power_errors(original, replay, factor)
    else:
        # Cross-version replay must compare the uncertainty calculation
        # recorded in the archive. Legacy corrected linear rebinning uses
        # hypot.reduce; upstream standard-error propagation sums squares.
        # The latter accumulates in the original error dtype, with the
        # last complete bin multiplied in the native edge dtype first.
        for field in ("power_err", "unnorm_power_err"):
            values = np.asarray(getattr(original, field, None))
            if (
                values.shape != np.shape(original.power)
                or values.dtype.kind != "f"
                or not np.isfinite(values).all()
                or np.any(values < 0)
            ):
                raise ValueError(f"Invalid native grouped PSD source {field}")
            groups = values[:complete * group_size].reshape(complete, group_size)
            if producer_error_method == "weighted_quadrature":
                expected = np.hypot.reduce(groups, axis=1) / group_size
            elif producer_error_method == "upstream_quadrature":
                variance = (groups[:, :-1] ** 2).sum(axis=1)
                variance += (groups[:, -1] * fraction_dtype.type(1)) ** 2
                expected = np.sqrt(variance) / group_size
            else:
                raise ValueError("Unknown native linear PSD uncertainty producer")
            if not np.isfinite(expected).all():
                raise ValueError(f"Native grouped PSD {field} exceeds working precision")
            # This detached replay is used only for the exact comparison;
            # the saved spectrum and its uncertainties stay unchanged.
            setattr(replay, field, expected)
    return replay


def _native_log_replay(original, factor, counts):
    """Verify the native log edges and the actual double-precision binning."""
    x = np.asarray(original.freq)
    width = original.df
    base = x[0] * 0.5
    edges = [base, base + width]
    for _ in range(1, len(counts)):
        following = edges[-1] + width * (1.0 + factor)
        width = following - edges[-1]
        edges.append(following)
    edges = np.asarray(edges)
    cast_edges = edges.astype(np.float64)
    cast_x = x.astype(np.float64)
    if (
        int(counts.sum()) != len(x)
        or not np.isfinite(edges).all()
        or not np.isfinite(cast_edges).all()
        or not np.all(np.diff(edges) > 0)
        or not np.all(np.diff(cast_edges) > 0)
        or edges[-2] > x[-1] or edges[-1] <= x[-1]
        or cast_edges[-1] <= cast_x[-1]
    ):
        raise ValueError("Invalid native logarithmic PSD group boundaries")
    members = np.repeat(np.arange(len(counts)), counts)
    # Stingray's rebin_data_log casts the sample coordinates and powers to
    # double for scipy.stats.binned_statistic. Require identical membership
    # on the native and actual double grids before accepting the result.
    if (
        not np.array_equal(np.searchsorted(edges, x, side="right") - 1, members)
        or not np.array_equal(np.searchsorted(cast_edges, cast_x, side="right") - 1, members)
    ):
        raise ValueError("Native logarithmic PSD group membership changes after casting")
    replay = original.rebin_log(factor)
    for field in ("freq", "power", "unnorm_power"):
        values = np.asarray(getattr(original, field), dtype=np.float64)
        expected = np.bincount(members, weights=values, minlength=len(counts)) / counts
        actual = np.asarray(getattr(replay, field))
        if actual.dtype != np.dtype(np.float64) or not np.array_equal(actual, expected):
            raise ValueError(f"Native logarithmic PSD group {field} differs from its double-precision mean")
    return replay


def _verify_native_rebin(original, spectrum, root, identity, params, counts, factor):
    """Only a canonical wider source and an exactly replayed group qualify."""
    import stingray
    from packaging.version import InvalidVersion, Version
    from .project_compatibility import SUPPORTED

    provenance = identity["provenance"]
    versions = provenance.get("versions")
    producer_version = provenance.get("stingray_version")
    try:
        supported = Version(producer_version) in SUPPORTED and Version(stingray.__version__) in SUPPORTED
    except (TypeError, InvalidVersion):
        supported = False
    if (
        identity.get("operation") != "rebin_spectrum"
        or identity.get("parameters") != params
        or identity.get("inputs") != root.get("inputs")
        or provenance.get("parent_provenance") != root.get("provenance")
        or provenance.get("input_source") != root["provenance"].get("input_source")
        or provenance.get("original_parameters") != root["provenance"].get("original_parameters")
        or not supported
        or not isinstance(versions, dict)
        or versions.get("stingray") != producer_version
        or params.get("norm") != original.norm
    ):
        raise ValueError("Native grouped PSD requires the recorded original producer and matching rebin lineage")
    for product in (original, spectrum):
        require_unmasked(*(getattr(product, field, None) for field in (
            "unnorm_power", "power_err", "unnorm_power_err",
        )))
    if params["log"]:
        if "linear_error_propagation" in params:
            raise ValueError("Invalid native logarithmic PSD uncertainty producer")
        replay = _native_log_replay(original, factor, counts)
    else:
        method = params.get("linear_error_propagation")
        if "linear_error_propagation" in params and method != "weighted_quadrature":
            raise ValueError("Unknown native linear PSD uncertainty producer")
        cross_version = Version(producer_version) != Version(stingray.__version__)
        producer_error_method = (method or "upstream_quadrature") if cross_version else None
        replay = _native_linear_replay(
            original, factor, producer_error_method=producer_error_method,
            indexed_geometry="linear_bin_geometry" in params,
        )
    _exact_rebin_fields(spectrum, replay)


def group_power_evaluation_encoding(spectrum, proof, selected):
    """Use a verified group proof with the selected original native powers."""
    if proof is None:
        return None
    from .fit_products import power_rounding_bounds

    bounds = power_rounding_bounds(np.asarray(spectrum.power)[selected])
    return {**proof, **bounds} if bounds is not None else None


def verify_source(state, spectrum, expected_original=None, *, with_power_encoding=False, source_lookup=None):
    """Reconstruct every group against the identified unrebinned spectrum."""
    from .modeling_service import (
        eligible_psd,
        frequency_grid_encoding,
        _reject_correction_flags,
        _require_float64_exact,
        power_evaluation_encoding,
    )
    from .spectrum_binning import frequency_bin_widths, native_index_centers, NATIVE_LINEAR_INDEX_GEOMETRY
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
    lookup = state.get_spectrum_data if source_lookup is None else source_lookup
    original = lookup(parent["name"])
    if original is None:
        raise ValueError("The original spectrum is no longer available")
    root, freq, power, temporal = eligible_psd(original)
    # Wider source powers must already satisfy the canonical original
    # normalization proof. Portable sources retain their historical path.
    native_source = False
    try:
        _require_float64_exact(power, "original grouped source powers")
    except ValueError:
        if power_evaluation_encoding(original) is None:
            raise
        native_source = True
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
    indexed_geometry = "linear_bin_geometry" in params
    declared_geometry = (identity.get("parameters") or {}).get("linear_bin_geometry")
    if (indexed_geometry or declared_geometry is not None) and (
        not native_source
        or params.get("log") is not False
        or params.get("linear_bin_geometry") != NATIVE_LINEAR_INDEX_GEOMETRY
        or declared_geometry != NATIVE_LINEAR_INDEX_GEOMETRY
    ):
        raise ValueError("Invalid native Fourier-index PSD group producer")
    for value in (spectrum, provenance, params):
        _reject_correction_flags(value)
    resolution = float(original.df)
    require_unmasked_spectrum(spectrum)
    if np.ma.isMaskedArray(spectrum.power):
        raise ValueError("Grouped spectra cannot contain masked data")
    required_exact = (spectrum.m, spectrum.k) if native_source else (spectrum.power, spectrum.m, spectrum.k)
    for values in required_exact:
        if np.ma.isMaskedArray(values):
            raise ValueError("Grouped spectra cannot contain masked data")
        _require_float64_exact(np.asarray(values), "group values")
    frequency = np.asarray(spectrum.freq)
    observed = np.asarray(spectrum.power)
    if (
        frequency.ndim != 1
        or len(frequency) < 3
        or frequency.shape != observed.shape
        or observed.dtype.kind not in "fiu"
        or not np.isfinite(observed).all()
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
        if not native_source:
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
        if indexed_geometry:
            # The indexed producer calculates the exact whole-bin centers
            # before converting back to the original native frequency units.
            expected = native_index_centers(
                original_frequency[0], native_resolution, factor, len(frequency)
            )
        else:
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
    proof = None
    if native_source:
        _verify_native_rebin(original, spectrum, root, identity, params, counts, factor)
        try:
            _require_float64_exact(observed, "group values")
        except ValueError:
            from .fit_products import power_rounding_bounds

            if params["log"] or observed.dtype != np.asarray(original.power).dtype:
                raise
            bounds = power_rounding_bounds(observed)
            if bounds is None:
                raise
            proof = {
                "normalization": spectrum.norm,
                "source_precision_bits": np.finfo(observed.dtype).nmant + 1,
                "model_power_dtype": "float64",
                "normalization_proof": "grouped_linear_native_exact",
                **bounds,
            }
    else:
        independent = np.add.reduceat(power[:end].astype(float), starts) / counts
        if not np.allclose(independent, observed, rtol=2e-12, atol=0):
            raise ValueError("Rebinned powers differ from the original group means")
    verified = (
        identity,
        frequency,
        observed,
        temporal,
        counts,
        resolution,
        parent["result_id"],
    )
    return (*verified, proof) if with_power_encoding else verified
