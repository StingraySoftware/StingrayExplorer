"""Verify the M82 desktop workflow described in docs/source/qualification.rst.

Run from python-backend with python -m tests.check_rxte_project PROJECT [ECSV].
The optional window export must come from the same observation and settings.
"""

import argparse
from pathlib import Path
import zipfile

from astropy.io import fits
from astropy.table import Table
import numpy as np
from scipy.stats import chi2, norm
import stingray

from services.project_archive import ArrayReader, verify
from services.project_service import decode
from tests.mission_rxte import OBSERVATION, reference_events


def close(label, actual, expected):
    # The independent FFT and analytic window use different summation orders.
    # Absolute tolerance also covers Fourier nulls near machine zero.
    np.testing.assert_allclose(actual, expected, rtol=1e-12, atol=1e-12, err_msg=label)
    print(label, "max absolute difference", np.max(abs(np.asarray(actual) - expected)))


def check(project, export=None):
    with zipfile.ZipFile(project) as archive:
        manifest = verify(archive, allocating=True)
        arrays = ArrayReader(archive, manifest)
        state = decode(manifest["state"], arrays=arrays)
        views = decode(manifest["renderer"], arrays=arrays)
    print(
        "Stingray saved",
        manifest["stingray_version"],
        "reference",
        stingray.__version__,
    )
    events = reference_events()
    original = state["event_data"]["xte_gx_test"]
    for field in (
        "time",
        "gti",
        "energy",
        "pi",
        "detector_id",
        "timesys",
        "timeref",
        "mjdref",
        "dt",
    ):
        np.testing.assert_array_equal(getattr(original, field), getattr(events, field))
    curve = state["lightcurve_data"]["m82_lc"]
    direct = events.to_lc(dt=0.125)
    assert curve.dt == direct.dt == 0.125 and len(curve.time) == 792
    np.testing.assert_array_equal(curve.time, direct.time)
    np.testing.assert_array_equal(curve.counts, direct.counts)
    np.testing.assert_array_equal(curve.counts_err, direct.counts_err)
    start = events.gti[0, 0]
    edges = start + np.arange(793) / 8
    np.testing.assert_array_equal(curve.gti, [[start, start + 99]])
    np.testing.assert_array_equal(curve.time, edges[:-1] + 1 / 16)
    with fits.open(OBSERVATION) as hdus:
        hdu = hdus["XTE_SE"]
        time = hdu.data["TIME"] + hdu.header["TIMEDEL"] / 2
        counts = np.histogram(time[time < edges[-1]], edges)[0]
    assert counts.sum() == 3415
    np.testing.assert_array_equal(curve.counts, counts)
    # Symmetric average of the two one-sigma Garwood error lengths.
    low = np.zeros(len(counts))
    positive = counts > 0
    low[positive] = chi2.ppf(norm.cdf(-1), 2 * counts[positive]) / 2
    high = chi2.isf(norm.cdf(-1), 2 * (counts + 1)) / 2
    close("counts uncertainty", curve.counts_err, (high - low) / 2)
    assert (
        views["Light Curve"]["resultIdentity"]["resultId"]
        == manifest["lightcurve_ids"]["m82_lc"]
    )
    power = stingray.Powerspectrum(direct, norm="leahy")
    average = stingray.AveragedPowerspectrum.from_lightcurve(direct, 8.0, norm="leahy")
    for name, label, reference, n, m in (
        ("m82_power", "Power Spectrum", power, 792, 1),
        ("m82_avg", "Averaged Power Spectrum", average, 64, 12),
    ):
        result = state["spectrum_data"][name]
        assert (
            result.result_identity["result_id"]
            == views[label]["resultIdentity"]["resultId"]
        )
        assert result.m == m and result.n == n and result.norm == "leahy"
        assert result.dt == 0.125 and result.df == 8 / n
        for field in ("freq", "power", "power_err"):
            np.testing.assert_array_equal(
                getattr(result, field), getattr(reference, field)
            )
        for field in ("freq", "power"):
            np.testing.assert_array_equal(
                views[label]["result"][field], getattr(reference, field)
            )
        pieces = counts[: n * m].reshape(m, n)
        np.testing.assert_array_equal(result.freq, np.fft.rfftfreq(n, 0.125)[1:-1])
        fft = np.fft.rfft(pieces, axis=1)[:, 1:-1]
        leahy = 2 * np.sum(abs(fft) ** 2, axis=0) / pieces.sum()
        close(name, result.power, leahy)
        close(name + " uncertainty", result.power_err, leahy / np.sqrt(m))
    window = state["analysis_results"]["m82_window"]
    view = views["GTI-corrected periodogram"]
    assert view["resultIdentity"]["resultId"] == window["provenance"]["result_id"]
    assert window["probe_frequency"] == 1.375 and window["sigma"] == 3
    assert window["n_observed"] == window["n_grid"] == 792
    delta = window["probe_frequency"] - power.freq
    expected = (np.sinc(99 * delta) / np.sinc(delta / 8)) ** 2
    for field in ("continuous_response", "sampled_response"):
        close(field, window[field], expected)
    for field in ("power", "power_err", "freq"):
        np.testing.assert_array_equal(window[field], getattr(power, field))
    assert all(window["retained"]) and window["n_flagged"] == 0
    if export:
        table = Table.read(export, format="ascii.ecsv")
        assert str(table["freq"].unit) == "Hz"
        for field in (
            "freq",
            "power",
            "power_err",
            "sampled_response",
            "continuous_response",
            "window_leahy",
            "retained",
        ):
            if field not in ("freq", "retained"):
                assert str(table[field].unit) == ""
            np.testing.assert_array_equal(table[field], window[field])
    print(
        "RXTE M82 matched all 792 bins, 395 powers, 31 averages and sampling response"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("export", type=Path, nargs="?")
    check(**vars(parser.parse_args()))
