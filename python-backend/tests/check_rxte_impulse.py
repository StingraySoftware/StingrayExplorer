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


def check_relativistic(source, product):
    """Check the tutorial preset at 1/8 s against explicit two-peak weights."""
    assert source.dt == product.dt == 0.125
    # The service evaluates the documented tutorial kernel on a float64
    # grid and driver. Prove these particular measured inputs are exactly
    # representable before using the identical direct Stingray API, even
    # when the source's native time representation has 113 significant bits.
    dt = float(source.dt)
    assert np.longdouble(dt) == source.dt
    driver = np.asarray(source.counts, dtype=np.float64)
    np.testing.assert_array_equal(driver.astype(source.counts.dtype), source.counts)
    sim = Simulator(dt=dt, N=len(source.time), mean=float(driver.mean()), rms=0)
    kernel = sim.relativistic_ir(t1=3, t2=4, t3=10, p1=1, p2=1.4, rise=0.6, decay=0.1)
    # Stingray includes both endpoints on each exponential grid and
    # appends the first peak separately, so the support has 81 samples.
    rise = [1 + 0.4 * np.exp(0.6 * (i * 8 / 7 - 8)) for i in range(8)]
    tail = [np.exp(-0.1 * (i * 48 / 47)) for i in range(48)]
    weights = np.array([0] * 24 + [1] + rise + tail)
    np.testing.assert_allclose(kernel, weights, rtol=2e-14)
    direct = sim.simulate(driver, kernel, "full")
    expected = direct.counts[80:len(source.time)]
    samples = source.counts[np.arange(80, len(source.time))[:, None] - np.arange(81)]
    np.testing.assert_array_equal(product.time, source.time[80:])
    np.testing.assert_array_equal(
        product.gti, [[source.time[80] - 0.0625, source.time[-1] + 0.0625]]
    )
    np.testing.assert_allclose(product.counts, expected, rtol=2e-13, atol=1e-12)
    np.testing.assert_allclose(product.counts, samples @ weights, rtol=2e-13, atol=1e-12)
    np.testing.assert_allclose(
        product.counts_err, np.sqrt(samples @ (weights**2)), rtol=2e-13, atol=1e-12
    )
    assert product.err_dist == "gauss"
    params = product.result_identity["parameters"]
    assert params["kernel_bins"] == len(kernel)
    assert params["response_parameters"] == dict(
        t1=3, t2=4, t3=10, p1=1, p2=1.4, rise=0.6, decay=0.1
    )
    assert params["response_gain"] == float(np.sum(kernel))
    np.testing.assert_allclose(params["response_gain"], np.sum(weights, dtype=np.longdouble), rtol=2e-14)
    assert "delay_bins" not in params
    return weights


def check(project, exported, two_peak=False):
    with zipfile.ZipFile(project) as archive:
        manifest = verify(archive, allocating=True)
        state = decode(manifest["state"], arrays=ArrayReader(archive, manifest))
    source = state["lightcurve_data"]["m82_lc"]
    product = state["lightcurve_data"]["peaks" if two_peak else "echo"]
    events = reference_events()
    direct = events.to_lc(dt=0.125)
    edges = events.gti[0, 0] + np.arange(793) * 0.125
    observed = np.diff(np.searchsorted(events.time, edges))
    for field in ("time", "counts", "counts_err"):
        np.testing.assert_array_equal(getattr(source, field), getattr(direct, field))
    np.testing.assert_array_equal(source.counts, observed)
    np.testing.assert_array_equal(source.time, edges[:-1] + 0.0625)
    if two_peak:
        weights = check_relativistic(source, product)
        expected = np.convolve(observed, weights, mode="valid")
        errors = np.sqrt(np.convolve(observed, weights**2, mode="valid"))
    else:
        check_response(source, product, [slice(None)])
        sums = np.array([sum(observed[i - 119 : i - 79]) for i in range(119, 792)])
        expected, errors = sums * 0.1, np.sqrt(sums) * 0.1
    parent = source.result_identity["result_id"]
    assert product.result_identity["inputs"][0]["result_id"] == parent
    table = Table.read(exported, format="ascii.ecsv")
    assert table.meta["result_identity"] == product.result_identity
    for field, unit in (("counts", u.ct), ("counts_err", u.ct), ("time", u.s)):
        assert table[field].unit == unit
        np.testing.assert_array_equal(table[field], getattr(product, field))
    for field in ("mjdref", "dt", "gti", "timesys", "timeref", "ephem", "err_dist"):
        np.testing.assert_array_equal(table.meta[field], getattr(product, field))
    assert len(table) == (712 if two_peak else 673)
    print("Saved", manifest["stingray_version"], "direct", stingray.__version__)
    print("Source", parent, "prediction", product.result_identity["result_id"])
    print("Bins", len(table), "GTI", product.gti.tolist())
    print("Max count difference", np.max(abs(expected - product.counts)))
    print("Max error difference", np.max(abs(errors - product.counts_err)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("exported", type=Path)
    parser.add_argument("--two-peak", action="store_true")
    args = parser.parse_args()
    check(args.project, args.exported, args.two_peak)
