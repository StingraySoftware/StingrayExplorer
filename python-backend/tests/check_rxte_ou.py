"""Dense reference for the time-domain fit to the real RXTE PCA Cyg X-2 curve."""

import argparse
from pathlib import Path
import zipfile

from astropy import units as u
from astropy.table import Table
import numpy as np
from scipy.linalg import cho_solve, solve_triangular

from services.project_archive import ArrayReader, verify
from services.project_service import decode
from tests.check_rxte_cyg import reference


def dense_reference(t, rate, error, rms, tau):
    """Generalized least squares with no recursion or interpolation at gaps."""
    covariance = rms**2 * np.exp(-abs(np.subtract.outer(t, t)) / tau)
    covariance[np.diag_indices_from(covariance)] += error**2
    lower = np.linalg.cholesky(covariance)
    weights = cho_solve((lower, True), np.ones(len(t)))
    mean = weights @ rate / weights.sum()
    residual = solve_triangular(lower, rate - mean, lower=True)
    sigma = lower.diagonal()
    density = -0.5 * (np.log(2 * np.pi * sigma**2) + residual**2)
    return dict(
        mean_rate=mean,
        mean_error=weights.sum() ** -0.5,
        residual=residual,
        predicted_rate=rate - sigma * residual,
        log_density=density,
        log_likelihood=density.sum(),
    )


def compare(directory, record, curve_id, table):
    ref = reference(directory / "std2_ao9_01_00.lc")
    assert record["method"] == "ou"
    assert record["lightcurve_id"] == curve_id
    meta = record["provenance"]
    assert meta["input_source"]["result_id"] == curve_id
    assert meta["parameters"]["stationary_rms"] == 100
    assert meta["parameters"]["correlation_time"] == 64
    assert np.longdouble(record["origin"]) == ref.time[0]
    assert len(ref.time) == record["n_input"] == 651
    np.testing.assert_array_equal(record["bin_index"], np.arange(len(ref.time)))
    np.testing.assert_array_equal(record["offset"], ref.time - ref.time[0])
    np.testing.assert_array_equal(record["exposure"], ref.dt)
    np.testing.assert_array_equal(record["rate"], ref.countrate)
    expected = dense_reference(
        ref.time.astype(float), ref.countrate, ref.countrate_err, 100, 64
    )
    for name, value in expected.items():
        diff = np.max(abs(np.asarray(record[name]) - value))
        print(name, "max difference", diff)
        np.testing.assert_allclose(record[name], value, atol=1e-12, rtol=1e-12)
    assert table.meta["provenance"] == meta
    for name in (
        "warnings",
        "mean_rate",
        "mean_error",
        "log_likelihood",
        "origin",
        "source_digest",
    ):
        assert table.meta[name] == record[name]
    units = {
        "offset": u.s,
        "exposure": u.s,
        "rate": u.ct / u.s,
        "predicted_rate": u.ct / u.s,
        "log_density": u.one,
        "residual": u.one,
        "bin_index": None,
    }
    assert set(table.colnames) == set(units)
    for name, unit in units.items():
        assert table[name].unit == unit, (name, table[name].unit)
        np.testing.assert_array_equal(table[name], record[name])
    print(
        "Cyg X-2",
        meta["result_id"],
        record["mean_rate"],
        record["mean_error"],
        record["log_likelihood"],
    )


def check(directory, project, export):
    with zipfile.ZipFile(project) as z:
        manifest = verify(z, allocating=True)
        reader = ArrayReader(z, manifest)
        state = decode(manifest["state"], arrays=reader)
        views = decode(manifest["renderer"], arrays=reader)
    record = state["analysis_results"]["cyg_ou"]
    if "Light curve likelihood" in views:
        view = views["Light curve likelihood"]
        assert view["resultIdentity"]["resultId"] == record["provenance"]["result_id"]
        for name, value in view["result"].items():
            assert record[name] == value
    compare(
        directory,
        record,
        manifest["lightcurve_ids"]["cyg_std2"],
        Table.read(export, format="ascii.ecsv"),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("project", type=Path)
    parser.add_argument("export", type=Path)
    check(**vars(parser.parse_args()))
