"""Reproduce the two-band M82 desktop workflow from the original mission file."""

import argparse
from pathlib import Path
import zipfile

from astropy.io import fits
from astropy.table import Table
from astropy import units as u
import numpy as np
from scipy.optimize import least_squares
from stingray import AveragedCrossspectrum

from services.project_archive import ArrayReader, verify
from services.project_service import decode
from tests.check_rxte_project import close
from tests.mission_rxte import OBSERVATION, reference_events

BANDS = ((0, 64), (64, 256))


def check_delay(fit, freq, cross):
    """Independent joint fit in real coordinates and a bound on the rejected range."""

    def residual(pair):
        amplitude, delay = pair
        phase = 2 * np.pi * freq * delay
        return np.r_[
            cross.real - amplitude * np.cos(phase),
            cross.imag - amplitude * np.sin(phase),
        ]

    for limit in (0.5, 4):
        times = np.linspace(-limit, limit, 20001)
        phase = 2 * np.pi * times[:, None] * freq
        magnitudes = np.mean(
            cross.real * np.cos(phase) + cross.imag * np.sin(phase), axis=1
        )
        if limit == 0.5:
            # Even between grid points the maximum cannot reach zero. The
            # first derivative is bounded by the triangle inequality.
            slope_bound = np.mean(2 * np.pi * freq * np.abs(cross))
            assert magnitudes.max() + slope_bound * limit / (len(times) - 1) < 0
            continue
        start = (magnitudes.max(), times[np.argmax(magnitudes)])
        solution = least_squares(
            residual,
            start,
            bounds=([0, -limit], [np.inf, limit]),
            jac="3-point",
            xtol=1e-14,
            gtol=1e-13,
            ftol=None,
        )
        assert solution.success
        # The independent optimizer stops at finite-difference resolution.
        np.testing.assert_allclose(
            solution.x, [fit["amplitude"], fit["delay"]], atol=1e-7, rtol=0
        )
        close(
            "delay residual fraction",
            fit["relative_residual_power"],
            solution.cost * 2 / np.vdot(cross, cross).real,
        )
        model = fit["amplitude"] * np.exp(2j * np.pi * freq * fit["delay"])
        for key, z in (("cross", cross), ("model", model), ("residual", cross - model)):
            close(
                key,
                np.asarray(fit[key + "_real"]) + 1j * np.asarray(fit[key + "_imag"]),
                z,
            )


def check_exports(
    directory, products, names=("m82_lags", "m82_coherence", "m82_delay")
):
    for name in names:
        original = products[name]
        table = Table.read(directory / (name + ".ecsv"), format="ascii.ecsv")
        assert (
            table.meta["provenance"]["result_id"] == original["provenance"]["result_id"]
        )
        units = original["metadata"]["units"]
        assert set(table.colnames) == set(units)
        for key in table.colnames:
            assert table[key].unit == u.Unit(units[key])
            values = np.asarray(original[key], dtype=float)
            np.testing.assert_array_equal(
                np.ma.getmaskarray(table[key]), np.isnan(values)
            )
            np.testing.assert_array_equal(
                np.ma.filled(table[key].astype(float), np.nan), values
            )
        print(name, "ECSV matched", len(table), "rows including units and masks")


def independent_powers(events):
    edges = events.gti[0, 0] + np.arange(769) / 8
    with fits.open(OBSERVATION) as hdus:
        hdu = hdus["XTE_SE"]
        time = hdu.data["TIME"] + hdu.header["TIMEDEL"] / 2
        pi = hdu.data["PHA"]
        pieces = [
            np.histogram(time[(pi >= lo) & (pi < hi) & (time < edges[-1])], edges)[
                0
            ].reshape(12, 64)
            for lo, hi in BANDS
        ]
    freq = np.arange(1, 32) / 8
    x, y = [
        np.fft.rfft(rows, axis=1)[:, 1:-1] * np.sqrt(2 / rows.sum(axis=1).mean())
        for rows in pieces
    ]
    z = np.mean(x.conj() * y, axis=0)
    px, py = [np.mean(abs(values) ** 2, axis=0) for values in (x, y)]
    return freq, z, px, py


def check_coherence(coh, z, px, py):
    raw = np.maximum(abs(z) ** 2 - (2 * px + 2 * py - 4) / 12, 0) / (px * py)
    close("raw coherence", coh["coherence"], raw)
    close(
        "coherence error",
        coh["coherence_err"],
        np.maximum(np.sqrt(raw / 6) * (1 - raw), 1 / 12),
    )
    assert np.all(np.minimum(px, py) <= 2 + 6 / np.sqrt(12))
    assert all(v is None for v in coh["intrinsic_coherence"])
    return raw


def check(project, exports=None):
    with zipfile.ZipFile(project) as archive:
        manifest = verify(archive, allocating=True)
        arrays = ArrayReader(archive, manifest)
        state = decode(manifest["state"], arrays=arrays)
        views = decode(manifest["renderer"], arrays=arrays)
    products = state["analysis_results"]
    cs = state["spectrum_data"]["m82_cross"]
    lag = products["m82_lags"]
    coh = products["m82_coherence"]
    delay = products["m82_delay"]
    assert delay["parent_result_id"] == cs.result_identity["result_id"]
    assert (
        cs.result_identity["result_id"]
        == views["Averaged Cross Spectrum"]["resultIdentity"]["resultId"]
    )
    for product, label in (
        (lag, "Time Lags"),
        (coh, "Coherence"),
        (delay, "AvgCrossSpectrum delay fit"),
    ):
        assert (
            product["provenance"]["result_id"]
            == views[label]["resultIdentity"]["resultId"]
        )
        np.testing.assert_array_equal(product["freq"], cs.freq)
    assert lag["metadata"]["units"] == dict(
        freq="Hz",
        time_lags="s",
        phase_lags="rad",
        time_lags_err="s",
        phase_lags_err="rad",
    )
    assert coh["metadata"]["units"]["freq"] == "Hz"
    assert all(v == "1" for k, v in coh["metadata"]["units"].items() if k != "freq")
    events = reference_events()
    a, b = [events.filter_energy_range(band, use_pi=True) for band in BANDS]
    assert (len(a.time), len(b.time)) == (1828, 1690)
    ref = AveragedCrossspectrum.from_events(
        a, b, dt=0.125, segment_size=8.0, norm="leahy", silent=True
    )
    assert cs.m == ref.m == 12 and cs.norm == "leahy"
    for field in ("freq", "power", "power_err", "unnorm_power"):
        np.testing.assert_array_equal(getattr(cs, field), getattr(ref, field))
    for product, key, reference in (
        (lag, "phase_lags", ref.phase_lag()),
        (lag, "time_lags", ref.time_lag()),
        (coh, "coherence", ref.raw_coherence()),
        (coh, "intrinsic_coherence", ref.intrinsic_coherence()),
    ):
        for col, expected in zip((key, key + "_err"), reference, strict=True):
            actual = np.asarray(product[col], float)
            finite = np.isfinite(expected)
            np.testing.assert_array_equal(np.isfinite(actual), finite)
            assert all(
                value is None
                for value, keep in zip(product[col], finite, strict=True)
                if not keep
            )
            if np.any(finite):
                close("Stingray " + col, actual[finite], expected[finite])
    freq, z, px, py = independent_powers(events)
    np.testing.assert_array_equal(cs.freq, freq)
    close("complex cross power", cs.power, z)
    re = np.sqrt((px * py + z.real**2 - z.imag**2) / 24)
    im = np.sqrt((px * py - z.real**2 + z.imag**2) / 24)
    close("complex error", cs.power_err, re + 1j * im)
    close("phase lag", lag["phase_lags"], np.angle(z))
    close("time lag", lag["time_lags"], np.angle(z) / (2 * np.pi * freq))
    raw = check_coherence(coh, z, px, py)
    valid = raw > 0
    assert valid.sum() == 11
    error = np.sqrt((1 - raw[valid]) / (24 * raw[valid]))
    close("phase error", np.asarray(lag["phase_lags_err"], float)[valid], error)
    close(
        "time error",
        np.asarray(lag["time_lags_err"], float)[valid],
        error / (2 * np.pi * freq[valid]),
    )
    check_delay(delay, freq, z)
    if exports:
        check_exports(exports, products)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--exports", type=Path)
    check(**vars(parser.parse_args()))
