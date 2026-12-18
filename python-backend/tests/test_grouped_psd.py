"""Grouped-bin Gamma likelihoods compared with distribution and score oracles."""

import numpy as np
import pytest
from scipy.optimize import brentq
from scipy.stats import gamma

from services.psd_fit_math import fit_psd


def noise():
    return dict(noise=dict(value=2.0, lower=0.01, upper=15.0, fixed=False))


def test_grouped_constant_mean_curvature_and_deviance():
    powers = np.array([4.0, 1.0, 2.0, 3.0, 1.0, 1.1])
    counts = np.array([1, 1, 2, 4, 5, 7])
    freq = (counts.cumsum() - (counts - 1) / 2) * 0.125
    result = fit_psd(
        freq,
        powers,
        8,
        "constant",
        noise(),
        bin_counts=counts,
        fourier_resolution=0.125,
    )
    mean = np.average(powers, weights=counts)
    assert mean != pytest.approx(powers.mean())
    shape = counts * 8
    row = result["parameters"][0]
    assert row["value"] == pytest.approx(mean)
    assert row["standard_error"] == pytest.approx(mean / np.sqrt(shape.sum()))
    likelihood = gamma.logpdf(powers, shape, scale=mean / shape).sum()
    saturated = gamma.logpdf(powers, shape, scale=powers / shape).sum()
    assert result["statistics"]["log_likelihood"] == pytest.approx(likelihood)
    assert result["statistics"]["saturated_deviance"] == pytest.approx(
        2 * (saturated - likelihood)
    )


def test_grouped_continuum_weighted_score_and_hessian():
    counts = np.arange(1, 21)
    freq = (counts.cumsum() - (counts - 1) / 2) * 0.125
    base = 1.5 / np.sqrt(freq)
    power = 2.0 + base + np.sin(freq)
    params = noise()
    params.update(
        continuum_amplitude=dict(value=1.5, lower=0, upper=2, fixed=True),
        continuum_index=dict(value=0.5, lower=0, upper=2, fixed=True),
    )
    result = fit_psd(
        freq,
        power,
        12,
        "power_law_constant",
        params,
        bin_counts=counts,
        fourier_resolution=0.125,
    )
    assert result["convergence"]["success"]
    root = brentq(
        lambda v: np.sum(counts * (power - v - base) / (v + base) ** 2), 1.0, 3.0
    )
    information = np.sum(12 * counts * (2 * power - root - base) / (root + base) ** 3)
    assert result["parameters"][0]["value"] == pytest.approx(root, rel=1e-7)
    assert result["parameters"][0]["standard_error"] == pytest.approx(
        information**-0.5, rel=1e-7
    )


@pytest.mark.parametrize(
    "counts", [[1, 2], [1, 1.5, 2], [0, 1, 3], [1, True, 2], [1, 1, 2**53], [1, 1, 1]]
)
def test_grouped_shapes_refuse_misaligned_or_nonphysical_counts(counts):
    with pytest.raises(ValueError):
        fit_psd(
            [0.1, 0.2, 0.4],
            [2.0, 2.0, 2.0],
            4,
            "constant",
            noise(),
            bin_counts=counts,
            fourier_resolution=0.1,
        )
