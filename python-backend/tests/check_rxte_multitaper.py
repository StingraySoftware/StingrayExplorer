"""Read back the native adaptive multitaper comparison in qualification.rst."""

import argparse
from pathlib import Path
import zipfile

from astropy import units as u
from astropy.table import Table
import numpy as np
from scipy.signal.windows import dpss
import stingray
from stingray.multitaper import Multitaper

from services.project_archive import ArrayReader, verify
from services.project_service import decode
from tests.mission_rxte import reference_events


def independent_spectrum(curve, adaptive):
    """Explicit Fourier sums and iterative adaptive power weights.

    The small-grid test separately verifies the DPSS by diagonalizing the
    concentration kernel. Use periodic SciPy tapers for this full observation.
    """
    y = curve.counts.astype(float)
    n = len(y)
    windows, eigen = dpss(n, 4, Kmax=8, sym=False, return_ratios=True)
    windows, eigen = windows[eigen > 0.9], eigen[eigen > 0.9]
    assert len(eigen) == 7
    bins = np.arange(1, n // 2)
    phase = -2 * np.pi * np.outer(np.arange(n) / n, bins)
    data = windows * (y - y.mean())
    estimates = 2 * ((data @ np.cos(phase)) ** 2 + (data @ np.sin(phase)) ** 2)

    def estimate(mask):
        raw, concentration = estimates[mask], eigen[mask]
        initial = np.average(raw, axis=0, weights=concentration)
        if not adaptive:
            return initial
        noise = (initial.sum() - (initial[0] + initial[-1]) / 2) / (2 * len(initial))
        trial = np.average(raw[:2], axis=0, weights=concentration[:2])
        previous = 0.0
        for _ in range(150):
            weights = np.sqrt(concentration[:, None]) / (
                concentration[:, None] + np.outer(1 - concentration, noise / trial)
            )
            if np.max(((weights - previous) ** 2).mean(axis=0)) < 1e-10:
                return trial
            previous = weights
            trial = np.average(raw, axis=0, weights=weights**2)
        raise AssertionError("Adaptive weights did not converge")

    k = len(eigen)
    power = estimate(slice(None)) * 2 / float(curve.dt)
    logs = np.log([estimate(np.arange(k) != j) for j in range(k)])
    variance = logs.var(axis=0) * (k - 1) ** 2 / (k - 0.5)
    return bins / (n * float(curve.dt)), power, variance


def check(project, export, *, fixed=False, rebinned=False):
    with zipfile.ZipFile(project) as archive:
        manifest = verify(archive, allocating=True)
        state = decode(manifest["state"], arrays=ArrayReader(archive, manifest))
    print(
        "Stingray saved", manifest["stingray_version"], "direct", stingray.__version__
    )
    events = reference_events()
    original = state["event_data"]["xte_gx_test"]
    for field in (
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
        np.testing.assert_array_equal(getattr(original, field), getattr(events, field))
    curve = events.to_lc(dt=0.125)
    curve.gti = np.array([[events.gti[0, 0], events.gti[0, 0] + 99]])
    saved = state["lightcurve_data"]["m82_lc"]
    for field in ("time", "counts", "counts_err", "dt", "gti", "mjdref"):
        np.testing.assert_array_equal(getattr(saved, field), getattr(curve, field))
    assert len(curve.time) == 792 and curve.counts.sum() == 3415
    name = "m82_fixed" if fixed else "m82_rebin" if rebinned else "m82_adaptive"
    record = state["analysis_results"][name]
    if fixed:
        original = state["analysis_results"]["m82_adaptive"]
        assert original["provenance"]["result_id"] != record["provenance"]["result_id"]
        assert original["lightcurve_id"] == record["lightcurve_id"]
    provenance = record["provenance"]
    source = provenance["input_source"]
    assert (
        source["result_id"]
        == manifest["lightcurve_ids"]["m82_lc"]
        == record["lightcurve_id"]
    )
    np.testing.assert_array_equal(
        np.array(source["gti"], dtype=np.longdouble), curve.gti
    )
    assert source["mjdref"] == str(np.longdouble(saved.mjdref))
    params = provenance["parameters"]
    assert (
        params["norm"] == "abs"
        and params["adaptive"] is (not fixed)
        and params["nw"] == 4
    )
    assert params["low_bias"] and params["jackknife"] and not params["lombscargle"]
    direct = Multitaper(
        curve, norm="abs", adaptive=not fixed, NW=4, low_bias=True, jackknife=True
    )
    factor = 7 if rebinned else 1
    assert params.get("rebin_factor", 1) == factor
    if rebinned:
        assert params["rebin_method"] == "mean" and params["rebin_grid"] == "Hz"
        assert params["native_df"] == direct.df
        assert params["dropped_frequency_bins"] == 3
        direct = direct.rebin(f=factor, method="mean")
        assert params["df"] == direct.df == record["df"]
    table = Table.read(export, format="ascii.ecsv")
    assert len(table) == 395 // factor and table.meta["provenance"] == provenance
    for data in (record, table.meta):
        np.testing.assert_array_equal(data["eigvals"], direct.eigvals)
        assert data["half_bandwidth_hz"] == 4 / 99
    for field, values, unit in (
        ("freq", direct.freq, u.Hz),
        ("power", direct.power, u.ct**2 / u.s**2 / u.Hz),
        ("power_err", direct.power_err, u.ct**2 / u.s**2 / u.Hz),
        ("log_power_variance", direct.jk_var_deg_freedom, u.one),
    ):
        np.testing.assert_array_equal(record[field], values)
        np.testing.assert_array_equal(table[field], values)
        assert (table[field].unit or u.one) == unit
    print("Direct and ECSV arrays exact", len(table), "rows", provenance["result_id"])
    # The dense trigonometric sums differ in summation order from FFTs.
    freq, power, variance = independent_spectrum(curve, not fixed)

    def groups(values):
        return values[:len(table) * factor].reshape(-1, factor)

    for field, expected in (
        ("freq", groups(freq).mean(axis=1)),
        ("power", groups(power).mean(axis=1)),
        ("log_power_variance", groups(variance).mean(axis=1)),
        ("power_err", np.linalg.norm(groups(power), axis=1) / factor),
    ):
        print(
            field,
            "maximum absolute error",
            np.max(abs(np.asarray(record[field]) - expected)),
        )
        np.testing.assert_allclose(record[field], expected, atol=1e-12, rtol=1e-12)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("export", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fixed", action="store_true")
    mode.add_argument("--rebinned", action="store_true")
    args = parser.parse_args()
    check(args.project, args.export, fixed=args.fixed, rebinned=args.rebinned)
