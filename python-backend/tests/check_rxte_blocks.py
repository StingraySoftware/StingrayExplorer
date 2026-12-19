"""Verify binned Poisson blocks on the RXTE exposure in qualification.rst."""

import argparse
from pathlib import Path
import zipfile

from astropy import units as u
from astropy.stats import bayesian_blocks
from astropy.table import Table
import numpy as np
from scipy.stats import chi2, norm
import stingray

from services.project_archive import ArrayReader, verify
from services.project_service import decode
from tests.mission_rxte import reference_events


def check(events, saved, identity, record, table):
    direct = reference_events()
    for key in (
        "time",
        "gti",
        "pi",
        "energy",
        "detector_id",
        "dt",
        "mjdref",
        "timesys",
        "timeref",
        "ephem",
    ):
        np.testing.assert_array_equal(getattr(events, key), getattr(direct, key))
    curve = direct.to_lc(dt=0.125)
    start = direct.gti[0, 0]
    curve.gti = np.array([[start, start + 99]])
    for key in ("time", "counts", "counts_err", "dt", "gti", "mjdref"):
        np.testing.assert_array_equal(getattr(saved, key), getattr(curve, key))

    provenance = record["provenance"]
    assert table.meta["provenance"] == provenance
    source = provenance["input_source"]
    assert source["result_id"] == identity == record["lightcurve_id"]
    assert source["mjdref"] == str(np.longdouble(curve.mjdref))
    np.testing.assert_array_equal(
        np.array(source["gti"], dtype=np.longdouble), curve.gti
    )
    params = provenance["parameters"]
    assert params["penalty"] == 4 and params["fitness"] == "poisson"
    assert params["interval"] == "Garwood" and params["sigma"] == 1
    assert params["origin"] == record["origin"] == str(np.longdouble(curve.time[0]))
    assert params["dt"] == record["dt"] == 0.125
    assert record["n_observed"] == 792 and record["n_runs"] == 1

    # Astropy places the two endpoints at the centres. On this observation
    # its interior change points agree with the full-bin likelihood.
    offsets = np.asarray(curve.time - curve.time[0], float)
    edges = bayesian_blocks(offsets, x=curve.counts, fitness="events", ncp_prior=4.0)
    assert edges[0] == 0 and edges[-1] == 98.875
    edges[0], edges[-1] = -0.0625, 98.9375
    indices = np.searchsorted(offsets, edges)
    np.testing.assert_array_equal(indices, [0, 2, 3, 7, 12, 44, 79, 146, 154, 792])
    # Count the original photons directly, independently of to_lc and reduceat.
    counts = np.diff(np.searchsorted(direct.time, start + indices * curve.dt))
    exposure = np.diff(edges)
    assert counts.sum() == 3415 and exposure.sum() == 99
    assert len(table) == record["n_blocks"] == 9
    for key, values, unit in (
        ("first_bin", indices[:-1], u.one),
        ("stop_bin", indices[1:], u.one),
        ("start", edges[:-1], u.s),
        ("stop", edges[1:], u.s),
        ("counts", counts, u.ct),
        ("exposure", exposure, u.s),
        ("rate", counts / exposure, u.ct / u.s),
        (
            "rate_low",
            chi2.ppf(norm.cdf(-1), 2 * counts.clip(min=1))
            * (counts > 0)
            / (2 * exposure),
            u.ct / u.s,
        ),
        (
            "rate_high",
            chi2.isf(norm.sf(1), 2 * (counts + 1)) / (2 * exposure),
            u.ct / u.s,
        ),
    ):
        np.testing.assert_array_equal(record[key], table[key])
        assert (table[key].unit or u.one) == unit
        if key in ("rate_low", "rate_high"):
            # Independent chi-square quantiles can differ in the last bits.
            np.testing.assert_allclose(record[key], values, rtol=1e-12, atol=0)
        else:
            np.testing.assert_array_equal(record[key], values)
    print(
        "Verified 9 RXTE blocks",
        provenance["result_id"],
        "Stingray",
        stingray.__version__,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("export", type=Path)
    args = parser.parse_args()
    with zipfile.ZipFile(args.project) as archive:
        manifest = verify(archive, allocating=True)
        state = decode(manifest["state"], arrays=ArrayReader(archive, manifest))
    print("Saved with Stingray", manifest["stingray_version"])
    check(
        state["event_data"]["xte_gx_test"],
        state["lightcurve_data"]["m82_lc"],
        manifest["lightcurve_ids"]["m82_lc"],
        state["analysis_results"]["m82_blocks"],
        Table.read(args.export, format="ascii.ecsv"),
    )
