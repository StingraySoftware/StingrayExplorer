"""Numerically verify both logarithmic rebinning examples in qualification.rst."""

import argparse
from pathlib import Path
import zipfile

from astropy import units as u
from astropy.table import Table
import numpy as np
import stingray

from services.project_archive import verify, ArrayReader
from services.project_service import decode
from tests.mission_rxte import reference_events


def independent(events, dt, size, segments, factor):
    # Reconstruct the complete integration windows directly from event times.
    edges = events.gti[0, 0] + np.arange(size * segments + 1) * dt
    counts = np.diff(np.searchsorted(events.time, edges)).reshape(segments, size)
    bins = np.arange(1, (size + 1) // 2)
    transform = np.exp(-2j * np.pi * np.outer(np.arange(size), bins) / size)
    power = 2 * np.sum(abs(counts @ transform) ** 2, axis=0) / counts.sum()
    # Group in units of the original Fourier spacing. The geometric edges
    # govern membership, while k governs the integrated frequency width.
    boundary = 0.5
    groups = []
    while boundary <= bins[-1]:
        upper = boundary + (1 + factor) ** len(groups)
        groups.append((bins >= boundary) & (bins < upper))
        boundary = upper
    width = np.array([group.sum() for group in groups])
    assert np.all(width > 0) and width.sum() == len(bins)
    frequency = bins / (size * dt)
    grouped = np.array([power[group].mean() for group in groups])
    uncertainty = np.array([np.linalg.norm(power[group]) for group in groups]) / (
        width * np.sqrt(segments)
    )
    centers = np.array([frequency[group].mean() for group in groups])
    return (
        counts.sum(),
        (frequency, power, power / np.sqrt(segments)),
        (centers, grouped, uncertainty, width),
    )


def check(project, export):
    with zipfile.ZipFile(project) as archive:
        manifest = verify(archive, allocating=True)
        reader = ArrayReader(archive, manifest)
        state = decode(manifest["state"], arrays=reader)
        views = decode(manifest["renderer"], arrays=reader)
    print(
        "Stingray saved", manifest["stingray_version"], "direct", stingray.__version__
    )
    raw = reference_events()
    original = state["event_data"]["xte_gx_test"]
    for field in (
        "time",
        "gti",
        "mjdref",
        "pi",
        "detector_id",
        "timesys",
        "timeref",
        "ephem",
    ):
        np.testing.assert_array_equal(getattr(original, field), getattr(raw, field))
    spectra = state["spectrum_data"]
    for label, name, child, dt, size, segments, factor in (
        ("Power Spectrum", "m82_power", "m82_log", 2, 49, 1, 0.15),
        ("Averaged Power Spectrum", "m82_avg", "m82_avg_log", 0.125, 64, 12, 0.2),
    ):
        curve = raw.to_lc(dt=dt)
        direct = (
            stingray.Powerspectrum(curve, norm="leahy")
            if segments == 1
            else stingray.AveragedPowerspectrum.from_lightcurve(curve, 8, norm="leahy")
        )
        rebinned = direct.rebin_log(factor)
        photons, base, log = independent(raw, dt, size, segments, factor)
        print(label, photons, "photons", log[3], "bins per group")
        records = [(name, direct, base), (child, rebinned, log)]
        if segments == 1:
            scale = size * dt / photons
            records.append(
                (
                    "m82_log_frac",
                    rebinned.to_norm("frac"),
                    (log[0], log[1] * scale, log[2] * scale, log[3]),
                )
            )
        for key, reference, expected in records:
            obj = spectra[key]
            assert obj.norm == reference.norm
            assert (
                obj.result_identity["inputs"][0]["dataset_id"]
                == manifest["event_ids"]["xte_gx_test"]
            )
            for field in ("freq", "power", "power_err", "k", "m", "df"):
                np.testing.assert_array_equal(
                    getattr(obj, field), getattr(reference, field)
                )
            for field, values in zip(
                ("freq", "power", "power_err"), expected[:3], strict=True
            ):
                np.testing.assert_allclose(
                    getattr(obj, field), values, atol=1e-12, rtol=1e-12
                )
            if key != name:
                np.testing.assert_array_equal(obj.k, expected[3])
                np.testing.assert_array_equal(obj.m, expected[3] * segments)
            print(
                key,
                obj.result_identity["result_id"],
                "independent max errors",
                np.max(abs(obj.power - expected[1])),
                np.max(abs(obj.power_err - expected[2])),
            )
        view = views[label]
        assert view["resultIdentity"]["resultId"] == obj.result_identity["result_id"]
        for field in ("power", "freq", "df"):
            np.testing.assert_array_equal(view["result"][field], getattr(obj, field))
        np.testing.assert_array_equal(
            view["result"]["frequency_bin_width"], obj.df * obj.k
        )
        assert view["result"]["metadata"]["units"]["frequency_bin_width"] == "Hz"
    table = Table.read(export, format="ascii.ecsv")
    obj = spectra["m82_avg_log"]
    assert table.meta["result_identity"] == obj.result_identity
    for field, actual in (
        ("freq", obj.freq),
        ("power", obj.power),
        ("power_err", obj.power_err),
        ("df", obj.df),
        ("n_averaged", obj.m),
        ("rebin_count", obj.k),
    ):
        np.testing.assert_array_equal(
            table[field], np.broadcast_to(actual, obj.freq.shape)
        )
        assert table[field].unit == (u.Hz if field in ("freq", "df") else u.one)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("export", type=Path)
    args = parser.parse_args()
    check(args.project, args.export)
