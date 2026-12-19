"""Integrated, noise-subtracted power colours with explicit Heil conventions.

Heil et al. (2015), https://arxiv.org/html/1405.2024v2, defines C/A and
B/D and propagates variance errors in quadrature. The installed Stingray
power_color wrapper instead returns A/C and adds relative errors linearly.
Its Fourier integrator also overwrites the lower-edge correction when both
edges lie within one Fourier bin. Keep these small numerical operations explicit.

The hue is Stingray's ``stingray.power_colors.hue_from_power_color``, identical
in every supported release (2.2 to 2.3.2): the clockwise angle, measured from
the -45 degree (upper-left) direction, of (log10 PC1, log10 PC2) about the
Heil et al. (2015) centre (PC1, PC2) = (4.51920, 0.453724). That centre is
defined for PC1 = C/A and PC2 = B/D, the colours computed here. Stingray gives
no hue uncertainty; it is propagated here from the same periodogram errors.
"""

import numpy as np
from stingray.power_colors import hue_from_power_color

BAND_ORDER = ("A", "B", "C", "D")
CANONICAL_BANDS = {
    "A": (1 / 256, 1 / 32),
    "B": (1 / 32, 0.25),
    "C": (0.25, 2.0),
    "D": (2.0, 16.0),
}
# Heil et al. (2015) hue centre, also Stingray's hue_from_power_color default.
HEIL_HUE_CENTER = (4.51920, 0.453724)


def check_power_color_allocation(gti, dt, segment_size, budget):
    """Bound the complete frequency-by-time product, including skipped columns."""
    from .energy_grid import segment_counts
    from .job_memory import MIB

    bins = round(segment_size / dt)
    with np.errstate(over="ignore"):
        segments = segment_counts(np.asarray(gti, dtype=np.longdouble), segment_size).sum()
        # Segment indexes, rates, null placeholders, four variances plus
        # uncertainties and derived colours. Sparse segments keep their times.
        columns = 1024 * segments
        # Dynamic powers, expanded grid, weighted products, derivatives,
        # propagation of errors and temporaries. Also allow a working FFT.
        grid = 64 * bins * segments + 128 * bins
    if columns + grid > budget:
        advice = []
        if columns >= budget / 2:
            advice.append("Use longer segments to reduce the number of segment boundaries.")
        if grid >= budget / 2:
            advice.append("Increase dt to reduce the number of Fourier bins.")
        raise ValueError(
            f"The power-colour grid exceeds the working memory budget ({budget // MIB:,} MiB). "
            f"{' '.join(advice)} A shorter time selection also reduces the grid."
        )


def validate_power_color_inputs(dt, segment_size, freq_ranges):
    """Reject unresolved, unordered, or partially unavailable requested bands."""
    if not np.isfinite(dt) or dt <= 0:
        raise ValueError("dt must be finite and positive")
    if not np.isfinite(segment_size) or segment_size <= 0:
        raise ValueError("segment_size must be finite and positive")
    bins = segment_size / dt
    if not np.isfinite(bins) or bins < 3:
        raise ValueError("segment_size must be at least 3x dt")
    if not np.isclose(bins, round(bins), rtol=0, atol=1e-7):
        raise ValueError("segment_size must contain an integer number of dt samples")
    if bins > 1_000_000:
        raise ValueError(
            "A power-colour segment is limited to 1,000,000 time bins; increase dt or reduce segment_size"
        )
    if not isinstance(freq_ranges, dict) or set(freq_ranges) != set(BAND_ORDER):
        raise ValueError("Exactly four frequency bands named A, B, C, D are required")
    count = int(round(bins))
    resolution = 1 / segment_size
    # Stingray excludes the even-length FFT's Nyquist ordinate. Its highest
    # positive bin's finite support therefore ends half a resolution below it.
    last_index = (count - 1) // 2
    support_max = (last_index + 0.5) * resolution
    previous_max = 0.0
    bands = {}
    for name in BAND_ORDER:
        limits = freq_ranges[name]
        if len(limits) != 2:
            raise ValueError(f"Band {name} must have two frequency bounds")
        lower, upper = map(float, limits)
        if not np.isfinite([lower, upper]).all() or not 0 < lower < upper:
            raise ValueError(
                f"Band {name} must have finite bounds with 0 < minimum < maximum"
            )
        if lower < previous_max:
            raise ValueError("Bands A, B, C, D must be ordered without overlap")
        if lower < resolution * (1 - 1e-12):
            raise ValueError(
                f"Band {name} starts below Fourier resolution 1/segment_size ({resolution:g} Hz); increase segment_size"
            )
        if upper > support_max * (1 + 1e-12):
            raise ValueError(
                f"Band {name} exceeds available Fourier support ({support_max:g} Hz; Nyquist {1 / (2 * dt):g} Hz); decrease dt"
            )
        # Require an actual Fourier ordinate in every requested band. Merely
        # overlapping the skirt of an adjacent bin is insufficient resolution.
        first = max(1, int(np.ceil(lower / resolution - 1e-10)))
        if first > last_index or first * resolution >= upper - resolution * 1e-10:
            raise ValueError(
                f"Band {name} contains no Fourier frequency bins; increase segment_size"
            )
        bands[name] = (lower, upper)
        previous_max = upper
    return bands


def _finite(values):
    return [float(value) if np.isfinite(value) else None for value in values]


def integrate_power_colors(frequency, power, df, bands, poisson_power, m=1):
    """Integrate fractional-rms PSDs; retain negative estimates and aligned nulls.

    Bin widths are exact intersections with the requested frequency ranges.
    sigma(P_i)=P_i/sqrt(m), the periodogram error model used by Stingray's
    Fourier integrator. Ratio derivatives include covariance when an editable
    band boundary splits one Fourier bin across numerator and denominator.
    Colours require all four variances positive and >=3 sigma, as in Heil.
    These propagated Gaussian errors are approximate for few Fourier bins.
    """
    frequency = np.asarray(frequency, dtype=float)
    power = np.asarray(power, dtype=float)
    if frequency.ndim != 1 or power.ndim != 2 or power.shape[0] != frequency.size:
        raise ValueError("Power must have frequency-by-segment shape")
    if (
        frequency.size == 0
        or not np.isfinite(frequency).all()
        or np.any(np.diff(frequency) <= 0)
    ):
        raise ValueError("Fourier frequencies must be finite and strictly increasing")
    poisson_power = np.asarray(poisson_power, dtype=float)
    if poisson_power.ndim == 0:
        poisson_power = np.full(power.shape[1], float(poisson_power))
    if (
        not np.isfinite([df, m]).all()
        or poisson_power.shape != (power.shape[1],)
        or not np.isfinite(poisson_power).all()
        or df <= 0
        or np.any(poisson_power < 0)
        or m <= 0
    ):
        raise ValueError(
            "Fourier resolution, Poisson level and averaging count must be finite and valid"
        )
    low_edges = frequency - df / 2
    high_edges = frequency + df / 2
    weights = {}
    variances = {}
    errors = {}
    for name in BAND_ORDER:
        lower, upper = bands[name]
        if lower < low_edges[0] - df * 1e-10 or upper > high_edges[-1] + df * 1e-10:
            raise ValueError(f"Band {name} exceeds available Fourier support")
        widths = np.maximum(
            0.0, np.minimum(high_edges, upper) - np.maximum(low_edges, lower)
        )
        if not np.any(widths > 0):
            raise ValueError(f"Band {name} contains no Fourier frequency bins")
        weights[name] = widths
        selected = widths > 0
        with np.errstate(over="ignore", invalid="ignore"):
            variances[name] = np.sum(
                (power[selected] - poisson_power) * widths[selected, None], axis=0
            )
            errors[name] = np.sqrt(
                np.sum((power[selected] * widths[selected, None]) ** 2 / m, axis=0)
            )
    valid = np.ones(power.shape[1], dtype=bool)
    for name in BAND_ORDER:
        valid &= np.isfinite(variances[name]) & np.isfinite(errors[name])
        valid &= (variances[name] > 0) & (variances[name] >= 3 * errors[name])
    ratios = {}
    for key, numerator_name, denominator_name in (("pc1", "C", "A"), ("pc2", "B", "D")):
        numerator, denominator = variances[numerator_name], variances[denominator_name]
        ratio = np.full(power.shape[1], np.nan)
        ratio_error = np.full(power.shape[1], np.nan)
        with np.errstate(divide="ignore", over="ignore", invalid="ignore"):
            ratio[valid] = numerator[valid] / denominator[valid]
            derivative = (
                weights[numerator_name][:, None] / denominator[None, valid]
                - numerator[None, valid]
                * weights[denominator_name][:, None]
                / denominator[None, valid] ** 2
            )
            selected = (weights[numerator_name] > 0) | (weights[denominator_name] > 0)
            ratio_error[valid] = np.sqrt(
                np.sum(
                    (derivative[selected] * power[selected][:, valid]) ** 2 / m, axis=0
                )
            )
        valid &= np.isfinite(ratio) & np.isfinite(ratio_error)
        ratios[key] = ratio
        ratios[f"{key}_err"] = ratio_error
    for values in ratios.values():
        values[~valid] = np.nan
    hue, hue_error = _hue_with_errors(
        ratios["pc1"], ratios["pc2"], variances, weights, power, valid, m
    )
    total_rms, total_rms_error = _total_rms_with_errors(variances, weights, power, m)
    return {
        "power_colors": {name: _finite(variances[name]) for name in BAND_ORDER},
        "band_variance_errors": {name: _finite(errors[name]) for name in BAND_ORDER},
        **{name: _finite(values) for name, values in ratios.items()},
        "hue": _finite(hue),
        "hue_err": _finite(hue_error),
        "total_rms": _finite(total_rms),
        "total_rms_err": _finite(total_rms_error),
        "valid_segments": valid.tolist(),
        "band_bin_counts": {
            name: int(np.count_nonzero(weights[name] > 0)) for name in BAND_ORDER
        },
    }


def _hue_with_errors(pc1, pc2, variances, weights, power, valid, m):
    """Hue in degrees on [0, 360) with linearly propagated 1-sigma errors.

    The value is Stingray's hue_from_power_color(PC1, PC2) about the Heil
    centre, wrapped to [0, 360) as Stingray's plot_hues does. Stingray gives
    no uncertainty. With x = log10(PC1/PC1_0), y = log10(PC2/PC2_0) and
    hue = 3*pi/4 - atan2(y, x), dhue/dx = y/r**2 and dhue/dy = -x/r**2. Each
    log colour is differentiated with respect to every Fourier power P_i
    (bandwidth weights over the band variances), so a bin split between two
    bands contributes covariance; sigma(P_i) = P_i/sqrt(m) as for the colours.
    Linearisation fails near the centre (small r), where errors grow large.
    A point exactly at the centre has no defined hue and stays null.
    """
    count = power.shape[1]
    hue = np.full(count, np.nan)
    hue_error = np.full(count, np.nan)
    if not valid.any():
        return hue, hue_error
    with np.errstate(divide="ignore", over="ignore", invalid="ignore"):
        radians = np.asarray(
            hue_from_power_color(pc1[valid], pc2[valid], center=list(HEIL_HUE_CENTER)),
            dtype=float,
        )
        x = np.log10(pc1[valid] / HEIL_HUE_CENTER[0])
        y = np.log10(pc2[valid] / HEIL_HUE_CENTER[1])
        radius_squared = x**2 + y**2
        ln10 = np.log(10)
        dx = (
            weights["C"][:, None] / variances["C"][None, valid]
            - weights["A"][:, None] / variances["A"][None, valid]
        ) / ln10
        dy = (
            weights["B"][:, None] / variances["B"][None, valid]
            - weights["D"][:, None] / variances["D"][None, valid]
        ) / ln10
        derivative = (y * dx - x * dy) / radius_squared
        error = np.sqrt(np.sum((derivative * power[:, valid]) ** 2 / m, axis=0))
    defined = (radius_squared > 0) & np.isfinite(radians) & np.isfinite(error)
    values = np.full(radians.shape, np.nan)
    errors = np.full(radians.shape, np.nan)
    values[defined] = np.degrees(np.mod(radians[defined], 2 * np.pi))
    errors[defined] = np.degrees(error[defined])
    hue[valid] = values
    hue_error[valid] = errors
    return hue, hue_error


def _total_rms_with_errors(variances, weights, power, m):
    """Fractional rms over the union of the four bands, with 1-sigma errors.

    Heil et al. (2015) plot the total fractional rms in 0.0039-16 Hz against
    hue; with contiguous bands A to D the summed band variances cover exactly
    that range. rms = sqrt(sum of band variances), null unless that sum is
    positive. The variance error uses the summed bandwidth weights of each
    Fourier bin and sigma(P_i) = P_i/sqrt(m); sigma(rms) = sigma(var)/(2 rms).
    """
    total_weights = sum(weights[name] for name in BAND_ORDER)
    selected = total_weights > 0
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        total_variance = sum(variances[name] for name in BAND_ORDER)
        variance_error = np.sqrt(
            np.sum((power[selected] * total_weights[selected, None]) ** 2 / m, axis=0)
        )
        defined = np.isfinite(total_variance) & (total_variance > 0)
        rms = np.where(defined, np.sqrt(np.where(defined, total_variance, 1.0)), np.nan)
        rms_error = np.where(defined, variance_error / (2 * rms), np.nan)
    rms_error[~np.isfinite(rms_error)] = np.nan
    rms[~np.isfinite(rms_error)] = np.nan
    return rms, rms_error
