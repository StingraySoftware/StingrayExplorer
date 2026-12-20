"""Reproduce the two-harmonic M82 reconstruction and counting uncertainty."""

import argparse
from pathlib import Path
import zipfile

from astropy import units as u
from astropy.modeling.models import Lorentz1D
from astropy.table import Table
import numpy as np
import stingray
from stingray import spectroscopy

from services.project_archive import verify, ArrayReader
from services.project_service import decode
from tests.mission_rxte import reference_events


def independent(record, counts, dt):
    n, k = len(counts), record["fundamental_bin"]
    assert record["n"] == n and record["dt"] == dt
    phase = np.arange(len(record["phase"])) / len(record["phase"])
    np.testing.assert_array_equal(record["phase"], 2 * np.pi * phase)
    omega = 2 * np.pi * k * np.arange(n) / n
    # Compute individual linear weights for each original time bin. This
    # retains the covariance between the sample mean and both harmonics.
    delta = 2 * np.pi * phase[:, None] - omega
    weights = (1 + 2 * np.cos(delta) + 2 * np.cos(2 * delta)) / (n * dt)
    rate = weights @ counts
    error = np.sqrt((weights**2) @ counts)
    x = np.exp(-1j * np.outer([1, 2], omega)) @ counts
    rms = np.sqrt(2) * abs(x) / counts.sum()
    phi = np.angle(x)
    mean = counts.mean() / dt
    direct = spectroscopy.waveform(-2 * np.pi * phase, mean, *rms, *phi)
    # The public waveform frequency is a binary64 scalar. Retain the
    # direct native calculation of the harmonic basis and covariance.
    assert record["frequency_hz"] == float(k / (n * dt))
    np.testing.assert_allclose(
        [
            record[key]
            for key in (
                "mean_rate",
                "first_fractional_rms",
                "second_fractional_rms",
                "first_phase_rad",
                "second_phase_rad",
                "phase_difference_rad",
            )
        ],
        [mean, *rms, *phi, (phi[1] / 2 - phi[0]) % np.pi],
        atol=1e-12,
        rtol=1e-12,
    )
    for key, expected in (("rate", direct), ("rate", rate), ("rate_err", error)):
        np.testing.assert_allclose(record[key], expected, atol=1e-12, rtol=1e-12)
    return np.max(abs(record["rate"] - rate)), np.max(abs(record["rate_err"] - error))


def compare(record, table):
    raw = reference_events()
    edges = raw.gti[0, 0] + np.arange(793) / 8
    counts = np.diff(np.searchsorted(raw.time, edges))
    assert counts.sum() == 3415
    assert record["fundamental_bin"] == 8
    assert len(record["phase"]) == 64
    meta = record["provenance"]
    assert np.longdouble(meta["parameters"]["first_bin_center"]) == edges[0] + 1 / 16
    assert meta["input_source"]["result_id"] == record["lightcurve_id"]
    assert meta["input_source"]["source_digest"] == record["source_digest"]
    np.testing.assert_array_equal(
        np.asarray(meta["input_source"]["gti"], dtype=np.longdouble),
        [[edges[0], edges[-1]]],
    )
    for key in record.keys() - {"phase", "rate", "rate_err", "metadata"}:
        assert table.meta[key] == record[key], key
    for key, unit in (
        ("phase", u.rad),
        ("rate", u.ct / u.s),
        ("rate_err", u.ct / u.s),
    ):
        np.testing.assert_array_equal(table[key], record[key])
        assert table[key].unit == unit
    errors = independent(record, counts, 0.125)
    print(
        "Waveform",
        meta["result_id"],
        "maximum rate and uncertainty differences",
        errors,
    )
    # Check the measured fractional rms independently against Stingray's PSD.
    curve = raw.to_lc(dt=0.125)
    power = stingray.Powerspectrum(curve, norm="frac")
    indices = [7, 15]
    np.testing.assert_allclose(
        np.sqrt(power.power[indices] * power.df),
        [record["first_fractional_rms"], record["second_fractional_rms"]],
        rtol=1e-12,
    )
    # The helper reads only the two centroids. Use the measured frequencies,
    # powers and resolution, without fitting a QPO or simulating a light curve.
    components = [
        Lorentz1D(amplitude=power.power[i], x_0=power.freq[i], fwhm=power.df)
        for i in indices
    ]
    _, first, second, _ = spectroscopy.get_parameters(
        counts, 0.125, components[0] + components[1]
    )
    print(
        "Stingray",
        stingray.__version__,
        "get_parameters phases",
        first,
        second,
        "positive bins",
        record["first_phase_rad"],
        record["second_phase_rad"],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("export", type=Path)
    args = parser.parse_args()
    with zipfile.ZipFile(args.project) as archive:
        manifest = verify(archive, allocating=True)
        reader = ArrayReader(archive, manifest)
        state = decode(manifest["state"], arrays=reader)
        views = decode(manifest["renderer"], arrays=reader)
    record = state["analysis_results"]["m82_wave"]
    assert record["lightcurve_id"] == manifest["lightcurve_ids"]["m82_lc"]
    view = views["Harmonic waveform"]
    assert view["resultIdentity"]["resultId"] == record["provenance"]["result_id"]
    for field in view["result"]:
        assert view["result"][field] == record[field], field
    compare(record, Table.read(args.export, format="ascii.ecsv"))
