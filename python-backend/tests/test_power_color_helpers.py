"""Numerical contracts independent of the Stingray power-colour wrapper."""

import json
import math

import numpy as np
import pytest
from stingray.power_colors import hue_from_power_color, power_color

from services.power_color_helpers import (
    integrate_power_colors,
    validate_power_color_inputs,
)
from tests.check_rxte_cyg import OBSERVATIONS
from tests.check_rxte_red_noise import CATALOG, COMPLETE_COUNTS

DF = 1 / 128
EDGES = np.array([1, 4, 8, 16, 32]) * DF
BANDS = dict(zip("ABCD", zip(EDGES[:-1], EDGES[1:]), strict=True))


@pytest.fixture(scope="module")
def cyg():
    """Measured average from 80 complete, fully exposed 128 s intervals."""
    measured = json.loads(CATALOG.read_text(encoding="utf-8"))
    source = measured["source"]
    assert source["sha256"] == OBSERVATIONS["std1_ao9_01_01.lc"][0]
    m = measured["m"]
    assert m == 80 and measured["norm"] == "leahy"
    freq = np.array(measured["freq_hz"])
    np.testing.assert_array_equal(freq, np.arange(1, 64) * DF)
    rate = COMPLETE_COUNTS / (m * 128)
    power = np.array(measured["power"]) / rate
    np.testing.assert_allclose(
        np.array(measured["power_err"]) / rate, power / np.sqrt(m)
    )
    return freq, power, 2 / rate, m


def test_integrates_noise_subtracted_variance_with_bandwidth_and_quadrature_errors(cyg):
    frequency, power, noise, m = cyg
    result = integrate_power_colors(frequency, power[:, None], DF, BANDS, noise, m=m)
    for name, (lower, upper) in BANDS.items():
        subset = power[(frequency >= lower) & (frequency <= upper)]
        weights = np.full(subset.size, DF)
        weights[[0, -1]] /= 2
        expected = np.dot(weights, subset - noise)
        assert result["power_colors"][name][0] == pytest.approx(expected)
        error = np.linalg.norm(weights * subset) / math.sqrt(m)
        assert result["band_variance_errors"][name][0] == pytest.approx(error)


def test_single_fourier_bin_is_clipped_on_both_sides(cyg):
    frequency, power, noise, m = cyg
    bands = {
        label: ((i - 0.2) * DF, (i + 0.2) * DF) for i, label in enumerate("ABCD", 2)
    }
    result = integrate_power_colors(frequency, power[:, None], DF, bands, noise, m=m)
    for i, name in enumerate(bands, 1):
        assert result["power_colors"][name][0] == pytest.approx(
            (power[i] - noise) * 0.4 * DF
        )
        assert result["band_variance_errors"][name][0] == pytest.approx(
            power[i] * 0.4 * DF / math.sqrt(m)
        )


def test_heil_ratios_use_c_over_a_and_b_over_d_with_covariance_aware_error(cyg):
    frequency, power, noise, m = cyg
    result = integrate_power_colors(frequency, power[:, None], DF, BANDS, noise, m=m)
    assert result["valid_segments"] == [True]
    inverse, _, ratio, _ = power_color(
        frequency, power, freq_edges=EDGES, df=DF, m=m, poisson_power=noise
    )
    assert result["pc1"][0] == pytest.approx(1 / inverse, rel=2e-13)
    assert result["pc2"][0] == pytest.approx(ratio, rel=2e-13)
    angle = hue_from_power_color(1 / inverse, ratio)
    assert result["hue"][0] == pytest.approx(math.degrees(angle) % 360, abs=1e-10)
    variance = result["power_colors"]
    errors = result["band_variance_errors"]
    for key, top, bottom in (("pc1", "C", "A"), ("pc2", "B", "D")):
        expected = variance[top][0] / variance[bottom][0]
        assert result[key][0] == pytest.approx(expected)
        error = expected * np.hypot(
            errors[top][0] / variance[top][0], errors[bottom][0] / variance[bottom][0]
        )
        assert result[key + "_err"][0] == pytest.approx(error, rel=2e-13)


def test_null_ratios_for_noise_or_undetected_variances_preserve_time_alignment():
    frequency = np.arange(0.5, 8.0, 0.01)
    bands = {"A": (0.5, 1.0), "B": (1.0, 2.0), "C": (2.0, 4.0), "D": (4.0, 7.0)}
    powers = np.column_stack(
        [
            np.full(frequency.size, 100.0),
            np.full(frequency.size, 2.0),
            np.full(frequency.size, 1.0),
        ]
    )
    result = integrate_power_colors(frequency, powers, 0.01, bands, 2.0)
    assert result["valid_segments"] == [True, False, False]
    assert result["pc1"][1:] == [None, None]
    assert result["pc2"][1:] == [None, None]
    assert result["power_colors"]["A"][2] < 0


@pytest.mark.parametrize(
    "dt, segment_size, bands, match",
    [
        (
            float("nan"),
            256,
            {"A": (1 / 256, 1 / 32), "B": (1 / 32, 0.25), "C": (0.25, 2), "D": (2, 16)},
            "dt",
        ),
        (
            0,
            256,
            {"A": (1 / 256, 1 / 32), "B": (1 / 32, 0.25), "C": (0.25, 2), "D": (2, 16)},
            "dt",
        ),
        (
            1 / 64,
            64,
            {"A": (1 / 256, 1 / 32), "B": (1 / 32, 0.25), "C": (0.25, 2), "D": (2, 16)},
            "resolution",
        ),
        (
            0.11,
            256,
            {"A": (1 / 256, 1 / 32), "B": (1 / 32, 0.25), "C": (0.25, 2), "D": (2, 16)},
            "integer",
        ),
        (
            1 / 32,
            256,
            {"A": (1 / 256, 1 / 32), "B": (1 / 32, 0.25), "C": (0.25, 2), "D": (2, 16)},
            "support",
        ),
        (
            1 / 64,
            256,
            {"A": (1 / 256, 0.25), "B": (1 / 32, 0.25), "C": (0.25, 2), "D": (2, 16)},
            "overlap",
        ),
        (
            1 / 64,
            256,
            {"A": (1 / 256, 1 / 32), "B": (0.04, 0.041), "C": (0.25, 2), "D": (2, 16)},
            "Fourier",
        ),
    ],
)
def test_rejects_unresolved_truncated_or_invalid_requests(
    dt, segment_size, bands, match
):
    with pytest.raises(ValueError, match=match):
        validate_power_color_inputs(dt, segment_size, bands)


def test_ratio_error_accounts_for_shared_fourier_bins(cyg):
    # The helper can split one measured ordinate. All pieces then share
    # precisely the same error, so their ratio has zero propagated error.
    frequency, power, noise, m = cyg
    bounds = np.arange(6, 11) * DF / 8
    bands = dict(zip("ABCD", zip(bounds[:-1], bounds[1:]), strict=True))
    result = integrate_power_colors(frequency, power[:, None], DF, bands, noise, m=m)
    assert result["pc1"][0] == pytest.approx(1.0)
    assert result["pc1_err"][0] == pytest.approx(0.0, abs=1e-14)


# Hue and total rms. Independent references: the Heil et al. (2015) angle
# written out with math.atan2, and finite-difference derivatives of a
# re-implemented band integral with respect to every Fourier power.
HUE_CENTER = (4.51920, 0.453724)
CONTIGUOUS = {"A": (0.5, 1.0), "B": (1.0, 2.0), "C": (2.0, 4.0), "D": (4.0, 7.0)}


def _reference_hue_degrees(pc1, pc2):
    x = math.log10(pc1 / HUE_CENTER[0])
    y = math.log10(pc2 / HUE_CENTER[1])
    # Clockwise from the upper-left (-45 degree) direction.
    return (135.0 - math.degrees(math.atan2(y, x))) % 360.0


def _band_power(variances, m=1):
    """Fourier powers on edge-aligned bins giving each band the variance."""
    frequency = np.arange(0.505, 7.0, 0.01)
    power = np.zeros((frequency.size, 1))
    for name, (lower, upper) in CONTIGUOUS.items():
        inside = (frequency > lower) & (frequency < upper)
        power[inside, 0] = variances[name] / (upper - lower)
    return frequency, power


def test_stingray_release_provides_the_hue_functions():
    import stingray.power_colors as power_colors

    if not hasattr(power_colors, "hue_from_power_color"):
        pytest.skip("installed Stingray has no hue_from_power_color")
    assert hasattr(power_colors, "hue_from_logpower_color")
    # Same centre and orientation as the paper: a point to the right of the
    # centre (higher PC1 only) is 135 degrees clockwise from the upper left.
    angle = power_colors.hue_from_power_color(
        HUE_CENTER[0] * 10, HUE_CENTER[1], center=list(HUE_CENTER)
    )
    assert math.degrees(angle) == pytest.approx(135.0)


@pytest.mark.parametrize(
    "x, y", [(1, 0), (0, 1), (-1, 1), (0, -1), (1, 1), (-1, -0.5), (0.3, -2)]
)
def test_hue_follows_heil_angle_about_the_published_centre(x, y):
    pc1 = HUE_CENTER[0] * 10**x
    pc2 = HUE_CENTER[1] * 10**y
    variances = {"A": 1.0, "B": pc2, "C": pc1, "D": 1.0}
    frequency, power = _band_power(variances)
    result = integrate_power_colors(frequency, power, 0.01, CONTIGUOUS, 0.0, m=1000)
    assert result["valid_segments"] == [True]
    assert result["pc1"][0] == pytest.approx(pc1, rel=1e-9)
    assert result["pc2"][0] == pytest.approx(pc2, rel=1e-9)
    difference = result["hue"][0] - _reference_hue_degrees(pc1, pc2)
    # Compare on the circle: 359.9999... and 0 are the same hue.
    assert (difference + 180) % 360 - 180 == pytest.approx(0, abs=1e-7)
    assert 0 <= result["hue"][0] < 360


def _reference_hue_from_powers(frequency, power, df, bands, noise):
    variances = {}
    for name, (lower, upper) in bands.items():
        widths = np.maximum(
            0,
            np.minimum(frequency + df / 2, upper)
            - np.maximum(frequency - df / 2, lower),
        )
        variances[name] = float(np.sum((power - noise) * widths))
    return _reference_hue_degrees(
        variances["C"] / variances["A"], variances["B"] / variances["D"]
    )


def test_hue_error_propagates_every_fourier_power_including_shared_bins(cyg):
    frequency, power, noise, m = cyg
    df = DF
    # Each boundary splits a measured ordinate between neighbouring bands.
    edges = np.array([1.2, 4.3, 8.07, 16.1, 32.4]) * df
    bands = dict(zip("ABCD", zip(edges[:-1], edges[1:]), strict=True))
    result = integrate_power_colors(frequency, power[:, None], df, bands, noise, m=m)
    assert result["valid_segments"] == [True]
    reference = _reference_hue_from_powers(frequency, power, df, bands, noise)
    assert result["hue"][0] == pytest.approx(reference, abs=1e-9)
    gradient = np.empty(frequency.size)
    for index in range(frequency.size):
        step = power[index] * 1e-6
        up, down = power.copy(), power.copy()
        up[index] += step
        down[index] -= step
        gradient[index] = (
            _reference_hue_from_powers(frequency, up, df, bands, noise)
            - _reference_hue_from_powers(frequency, down, df, bands, noise)
        ) / (2 * step)
    expected = np.sqrt(np.sum((gradient * power) ** 2 / m))
    assert result["hue_err"][0] == pytest.approx(expected, rel=1e-5)


def test_total_rms_sums_band_variances_with_quadrature_error(cyg):
    frequency, power, noise, m = cyg
    result = integrate_power_colors(frequency, power[:, None], DF, BANDS, noise, m=m)
    # Two half-width endpoints in the union. Shared internal bins count once.
    weights = np.full(32, DF)
    weights[[0, -1]] /= 2
    rms = math.sqrt(np.dot(power[:32] - noise, weights))
    assert result["total_rms"][0] == pytest.approx(rms, rel=2e-13)
    variance_error = np.linalg.norm(power[:32] * weights) / math.sqrt(m)
    assert result["total_rms_err"][0] == pytest.approx(
        variance_error / (2 * rms), rel=2e-13
    )


def test_hue_and_rms_are_null_where_undefined_and_keep_time_alignment():
    frequency = np.arange(0.5, 8.0, 0.01)
    powers = np.column_stack(
        [
            np.full(frequency.size, 100.0),
            np.full(frequency.size, 2.0),
            np.full(frequency.size, 1.0),
        ]
    )
    result = integrate_power_colors(frequency, powers, 0.01, CONTIGUOUS, 2.0)
    assert result["valid_segments"] == [True, False, False]
    assert result["hue"][0] is not None and result["hue_err"][0] is not None
    assert result["hue"][1:] == [None, None]
    assert result["hue_err"][1:] == [None, None]
    # Pure noise has zero variance and noise below the Poisson level negative
    # variance: neither has a real rms.
    assert result["total_rms"][1:] == [None, None]
    assert result["total_rms_err"][1:] == [None, None]
    assert len(result["hue"]) == len(result["total_rms"]) == 3


def test_point_at_the_hue_centre_has_no_hue():
    variances = {"A": 1.0, "B": HUE_CENTER[1], "C": HUE_CENTER[0], "D": 1.0}
    frequency, power = _band_power(variances)
    result = integrate_power_colors(frequency, power, 0.01, CONTIGUOUS, 0.0, m=1000)
    assert result["valid_segments"] == [True]
    if result["hue"][0] is not None:
        # Rounding can leave the point a hair off centre; then the hue is
        # defined but its linearised error must be huge, never small.
        assert result["hue_err"][0] > 1e3


def test_propagated_hue_error_matches_the_scatter_of_simulated_periodograms():
    # Distributional reference: m=1 periodogram powers are exponentially
    # distributed about the true power, sigma(P) = P. Evaluated at the true
    # powers, the propagated error must match the scatter of the measured hue.
    # (Evaluated at each observed power, as for every colour error here and in
    # Stingray, it is larger on average because E[P_obs**2] = 2 P**2.)
    rng = np.random.default_rng(11)
    variances = {"A": 1.0, "B": 0.2, "C": 30.0, "D": 1.0}
    frequency, power = _band_power(variances)
    expected = integrate_power_colors(frequency, power, 0.01, CONTIGUOUS, 0.0)
    draws = power * rng.exponential(1.0, (frequency.size, 4000))
    result = integrate_power_colors(frequency, draws, 0.01, CONTIGUOUS, 0.0)
    hue = np.array(result["hue"], dtype=float)
    assert np.isfinite(hue).all()
    assert np.std(hue) == pytest.approx(expected["hue_err"][0], rel=0.05)
