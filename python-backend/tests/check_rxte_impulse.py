"""Check an RXTE desktop impulse response project and ECSV export."""

import argparse
from pathlib import Path
import zipfile

from astropy import units as u
from astropy.table import Table
import numpy as np
import stingray
from stingray.simulator.simulator import Simulator

from services.project_archive import ArrayReader, verify
from services.project_service import decode
from tests.mission_rxte import reference_events


def check_response(source, result, runs, delay=80, width=40, height=0.1):
    dt = source.dt
    simulator = Simulator(dt=dt, N=len(source.time), mean=source.meancounts, rms=0)
    kernel = simulator.simple_ir(delay * dt, width * dt, height)
    times, counts, errors, gtis = [], [], [], []
    for region in runs:
        driver = source.counts[region]
        time = source.time[region]
        first = len(kernel) - 1
        direct = simulator.simulate(driver, kernel, "full")
        valid = direct.counts[first:len(driver)]
        indices = np.arange(first, len(driver))[:, None] - np.arange(delay, delay + width)
        expected = driver[indices].sum(axis=1) * height
        np.testing.assert_allclose(valid, expected, rtol=2e-13, atol=1e-12)
        variance = driver if source.err_dist == "poisson" else source.counts_err[region] ** 2
        times.extend(time[first:])
        counts.extend(expected)
        errors.extend(np.sqrt(variance[indices].sum(axis=1)) * height)
        gtis.append([time[first] - dt / 2, time[-1] + dt / 2])
    np.testing.assert_array_equal(result.time, times)
    np.testing.assert_array_equal(result.gti, gtis)
    np.testing.assert_allclose(result.counts, counts, rtol=2e-13, atol=1e-12)
    np.testing.assert_allclose(result.counts_err, errors, rtol=2e-13, atol=1e-12)
    assert result.dt == dt and result.err_dist == "gauss"
    for field in ("mjdref", "mission", "instr", "timesys", "timeref", "ephem"):
        assert getattr(result, field, None) == getattr(source, field, None)
    identity = result.result_identity
    assert identity["operation"] == "lightcurve_impulse"
    assert identity["parameters"]["delay_bins"] == delay
    assert identity["parameters"]["width_bins"] == width
    assert identity["parameters"]["intensity"] == height
    assert any("prediction" in message for message in identity["warnings"])


def check(project, exported):
    with zipfile.ZipFile(project) as archive:
        manifest = verify(archive, allocating=True)
        state = decode(manifest["state"], arrays=ArrayReader(archive, manifest))
    source = state["lightcurve_data"]["m82_lc"]
    product = state["lightcurve_data"]["echo"]
    events = reference_events()
    direct = events.to_lc(dt=0.125)
    edges = events.gti[0, 0] + np.arange(793) * 0.125
    observed = np.diff(np.searchsorted(events.time, edges))
    for field in ("time", "counts", "counts_err"):
        np.testing.assert_array_equal(getattr(source, field), getattr(direct, field))
    np.testing.assert_array_equal(source.counts, observed)
    np.testing.assert_array_equal(source.time, edges[:-1] + 0.0625)
    check_response(source, product, [slice(None)])
    parent = source.result_identity["result_id"]
    assert product.result_identity["inputs"][0]["result_id"] == parent
    table = Table.read(exported, format="ascii.ecsv")
    assert table.meta["result_identity"] == product.result_identity
    for field, unit in (("counts", u.ct), ("counts_err", u.ct), ("time", u.s)):
        assert table[field].unit == unit
        np.testing.assert_array_equal(table[field], getattr(product, field))
    for field in ("mjdref", "dt", "gti", "timesys", "timeref", "ephem", "err_dist"):
        np.testing.assert_array_equal(table.meta[field], getattr(product, field))
    assert len(table) == 673
    sums = np.array([sum(observed[i - 119 : i - 79]) for i in range(119, 792)])
    print("Saved", manifest["stingray_version"], "direct", stingray.__version__)
    print("Source", parent, "prediction", product.result_identity["result_id"])
    print("Bins", len(table), "GTI", product.gti.tolist())
    print("Max count difference", np.max(abs(sums * 0.1 - product.counts)))
    print("Max error difference", np.max(abs(np.sqrt(sums) * 0.1 - product.counts_err)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("exported", type=Path)
    args = parser.parse_args()
    check(args.project, args.exported)
