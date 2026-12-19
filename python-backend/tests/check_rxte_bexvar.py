"""Independent Bexvar integration on the unmodified M82 observation."""

import argparse
from pathlib import Path
import zipfile

from astropy import units as u
from astropy.table import Table
import numpy as np
from scipy.integrate import cumulative_simpson
from scipy.special import roots_legendre, logsumexp
from scipy.stats import gamma
from stingray import bexvar

from services.project_archive import ArrayReader, verify
from services.project_service import decode
from tests.mission_rxte import reference_events


def independent(events):
    edges = events.gti[0, 0] + np.arange(793) / 8
    counts = np.diff(np.searchsorted(events.time, edges))
    assert counts.sum() == 3415
    # Public Stingray defaults for a curve without background columns.
    grid = bexvar._lscg_gen(
        counts,
        np.zeros_like(counts),
        np.ones_like(counts),
        np.full_like(counts, 0.125, dtype=float),
        100,
    )
    assert counts.min() == 0
    hi = np.log10(gamma.ppf(0.999, counts.max() + 1) * 8)
    hi += 0.05 * (hi + 1)
    np.testing.assert_allclose(
        grid, np.linspace(-1, hi, int(np.ceil(100 * (hi + 1)))), atol=2e-15, rtol=2e-15
    )

    # A zero-count background with unit area ratio gives an exponential
    # quantile. The factorial cancels when normalizing over the rate grid.
    background = -np.log1p(-np.arange(1, 999) / 999)
    expectation = (10 ** grid[:, None]) / 8 + background
    likelihoods = []
    values, occurrences = np.unique(counts, return_counts=True)
    for count in values:
        weights = np.mean(np.exp(-expectation) * expectation**count, axis=1)
        weights /= weights.sum()
        direct = bexvar._estimate_source_cr_marginalised(grid, count, 0, 1.0, 0.125)
        np.testing.assert_allclose(weights, direct, rtol=1e-12, atol=1e-15)
        likelihoods.append(weights)

    # Use Gaussian quadrature for the mean and Simpson integration in
    # log scatter. The measure constants cancel in the normalized CDF.
    nodes, weights = roots_legendre(320)
    means = grid[0] + (nodes + 1) * (grid[-1] - grid[0]) / 2
    distance = np.subtract.outer(means, grid) ** 2
    pdfs = np.asarray(likelihoods)
    scales = np.linspace(-2, 2, 513)
    marginal = []
    for sigma in 10**scales:
        kernel = np.exp(-distance / (2 * sigma**2)) / (sigma * np.sqrt(2 * np.pi))
        prob = np.einsum("ab,cb->ac", kernel, pdfs) / grid.size
        ll = np.sum(occurrences * np.log(prob + 1e-100), axis=1)
        marginal.append(logsumexp(ll, b=weights))
    cdf = cumulative_simpson(np.exp(marginal - np.max(marginal)), x=scales, initial=0)
    return scales, cdf / cdf[-1]


def compare(record, table):
    events = reference_events()
    scales, cdf = independent(events)
    assert record["n_observed"] == record["n_input"] == 792
    assert not record["background_supplied"]
    for key in record.keys() - {"scatter_dex", "cdf", "metadata"}:
        assert table.meta[key] == record[key], key
    meta = record["provenance"]
    source = meta["input_source"]
    assert source["result_id"] == record["lightcurve_id"]
    assert source["source_digest"] == record["source_digest"]
    assert source["timesys"].upper() == "TDB"
    assert source["timeref"].upper() == "SOLARSYSTEM"
    start = events.gti[0, 0]
    np.testing.assert_array_equal(
        np.asarray(source["gti"], dtype=np.longdouble), [[start, start + 99]]
    )
    params = meta["parameters"]
    assert np.longdouble(params["origin"]) == start + 1 / 16
    assert params["dt"] == 0.125 and params["exposure_fraction_above"] == 0.1
    assert params["mean_nodes"] == 711 and params["scatter_nodes"] == 257
    np.testing.assert_array_equal(record["scatter_dex"], 10 ** np.linspace(-2, 2, 257))
    assert table["scatter_dex"].unit == u.dex and table["cdf"].unit == u.one
    for name in ("scatter_dex", "cdf"):
        np.testing.assert_array_equal(table[name], record[name])
    assert (
        np.all(np.diff(table["cdf"]) >= 0)
        and table["cdf"][0] == 0
        and table["cdf"][-1] == 1
    )
    log_scatter = np.log10(record["scatter_dex"])
    diff = np.max(abs(np.interp(log_scatter, scales, cdf) - record["cdf"]))
    quantiles = 10 ** np.interp([0.1, 0.5, 0.9], cdf, scales)
    measured = [record[k] for k in ("p10_dex", "median_dex", "p90_dex")]
    print(
        "Bexvar",
        record["provenance"]["result_id"],
        measured,
        "reference",
        quantiles,
        "max CDF difference",
        diff,
    )
    assert diff < 0.005
    np.testing.assert_allclose(measured, quantiles, rtol=0.005, atol=0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("export", type=Path)
    args = parser.parse_args()
    with zipfile.ZipFile(args.project) as archive:
        manifest = verify(archive, allocating=True)
        state = decode(manifest["state"], arrays=ArrayReader(archive, manifest))
    result = state["analysis_results"]["m82_variance"]
    assert result["lightcurve_id"] == manifest["lightcurve_ids"]["m82_lc"]
    compare(result, Table.read(args.export, format="ascii.ecsv"))
