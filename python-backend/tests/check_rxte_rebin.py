"""Verify the live QuickLook rebin workflow against RXTE and direct Stingray."""

import argparse
from pathlib import Path
import zipfile

from astropy import units as u
from astropy.table import Table
import numpy as np
from scipy.stats import chi2, norm
import stingray

from services.project_archive import ArrayReader, verify
from services.project_service import decode
from tests.mission_rxte import reference_events


def check(project, exported):
    with zipfile.ZipFile(project) as archive:
        manifest = verify(archive, allocating=True)
        state = decode(manifest["state"], arrays=ArrayReader(archive, manifest))
    parent = state["lightcurve_data"]["m82_lc"]
    product = state["lightcurve_data"]["m82_lc_r1.5"]
    identity = product.result_identity
    ancestor = identity["provenance"]["parent_result"]
    assert ancestor["result_id"] == parent.result_identity["result_id"]
    assert identity["result_id"] != ancestor["result_id"]
    assert identity["parameters"]["rebin_factor"] == 1.5
    assert any("correlations" in warning for warning in identity["warnings"])
    table = Table.read(exported, format="ascii.ecsv")
    assert table.meta["result_identity"] == identity

    events = reference_events()
    edges = events.gti[0, 0] + np.arange(793) / 8
    counts = np.diff(np.searchsorted(events.time, edges))
    assert counts.sum() == 3415
    np.testing.assert_array_equal(parent.counts, counts)
    np.testing.assert_array_equal(parent.time, edges[:-1] + 1 / 16)
    # Symmetric average of the two one-sigma Garwood errors.
    alpha = norm.sf(1)
    lower = np.zeros(len(counts))
    positive = counts > 0
    lower[positive] = chi2.ppf(alpha, 2 * counts[positive]) / 2
    upper = chi2.isf(alpha, 2 * (counts + 1)) / 2
    sigma = (upper - lower) / 2
    np.testing.assert_allclose(parent.counts_err, sigma, rtol=2e-14)
    direct = events.to_lc(dt=0.125)
    direct.gti = np.array([[edges[0], edges[-1]]])
    integer = direct.rebin(f=1.5)
    direct.counts = direct.counts.astype(float)
    expected = direct.rebin(f=1.5)
    # Three original bins become two bins sharing the middle measurement.
    a, b, c = counts.reshape(-1, 3).T
    values = np.column_stack((a + b / 2, c + b / 2)).ravel()
    x, y, z = sigma.reshape(-1, 3).T
    errors = np.column_stack((np.hypot(x, y / 2), np.hypot(z, y / 2))).ravel()
    times = edges[0] + (np.arange(528) + 0.5) * 0.1875
    for field, independent, unit in (
        ("time", times, u.s),
        ("counts", values, u.ct),
        ("counts_err", errors, u.ct),
    ):
        assert table[field].unit == unit
        for array in (getattr(product, field), table[field], getattr(expected, field)):
            if field == "counts_err":
                np.testing.assert_allclose(array, independent, rtol=2e-14, atol=0)
            else:
                np.testing.assert_array_equal(array, independent)
    for field in ("mjdref", "timesys", "timeref", "ephem"):
        assert table.meta[field] == getattr(product, field) == getattr(parent, field)
    for gti in (table.meta["gti"], product.gti, expected.gti):
        np.testing.assert_array_equal(gti, [[edges[0], edges[-1]]])
    assert product.dt == expected.dt == table.meta["dt"] == 0.1875
    assert product.err_dist == table.meta["err_dist"] == "gauss"
    assert values.sum() == counts.sum()
    print("Saved", manifest["stingray_version"], "direct", stingray.__version__)
    print("Parent", ancestor["result_id"], "child", identity["result_id"])
    print("Bins", len(values), "counts", values.sum(), "integer sum", integer.counts.sum())
    print("Integer mismatches", np.count_nonzero(integer.counts != values))
    print("Max error discrepancy", np.max(np.abs(product.counts_err - errors)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("exported", type=Path)
    args = parser.parse_args()
    check(args.project, args.exported)
