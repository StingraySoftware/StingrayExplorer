"""Verify the paired in-memory and streamed RXTE check in qualification.rst."""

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


def check(project, export):
    with zipfile.ZipFile(project) as archive:
        manifest = verify(archive, allocating=True)
        reader = ArrayReader(archive, manifest)
        state = decode(manifest["state"], arrays=reader)
        views = decode(manifest["renderer"], arrays=reader)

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
    reference = stingray.AveragedPowerspectrum.from_lightcurve(
        raw.to_lc(dt=0.125), segment_size=8.0, norm="leahy", silent=True
    )
    frequency = np.arange(1, 32) / 8
    edges = raw.gti[0, 0] + np.arange(769) / 8
    counts = np.diff(np.searchsorted(raw.time, edges)).reshape(12, 64)
    assert counts.sum() == 3311
    modes = np.exp(-2j * np.pi * np.outer(np.arange(64) / 8, frequency))
    power = 2 * np.sum(abs(counts @ modes) ** 2, axis=0) / counts.sum()
    uncertainty = power / np.sqrt(12)
    print("Stingray", manifest["stingray_version"], "direct", stingray.__version__)
    ids = set()
    for name in ("m82_full", "m82_stream"):
        obj = state["spectrum_data"][name]
        identity = obj.result_identity
        ids.add(identity["result_id"])
        assert (
            identity["inputs"][0]["dataset_id"] == manifest["event_ids"]["xte_gx_test"]
        )
        assert identity["parameters"].get("stream_segments", False) is (
            name == "m82_stream"
        )
        assert obj.norm == "leahy" and obj.m == 12 and obj.dt == 0.125
        for field in (
            "freq",
            "power",
            "power_err",
            "unnorm_power",
            "unnorm_power_err",
            "gti",
            "df",
            "nphots",
        ):
            np.testing.assert_array_equal(
                getattr(obj, field), getattr(reference, field)
            )
        np.testing.assert_array_equal(obj.freq, frequency)
        np.testing.assert_allclose(obj.power, power, atol=1e-12, rtol=1e-12)
        np.testing.assert_allclose(obj.power_err, uncertainty, atol=1e-12, rtol=1e-12)
        print(
            name,
            identity["result_id"],
            max(abs(obj.power - power)),
            max(abs(obj.power_err - uncertainty)),
        )
    assert len(ids) == 2
    view = views["Averaged Power Spectrum"]
    assert view["resultIdentity"]["resultId"] == identity["result_id"]
    assert view["resultInputs"]["stream_segments"] is True
    for field in ("power", "freq", "df"):
        np.testing.assert_array_equal(view["result"][field], getattr(obj, field))
    table = Table.read(export, format="ascii.ecsv")
    assert table.meta["result_identity"] == identity
    for field, column in (
        ("freq", obj.freq),
        ("power", obj.power),
        ("power_err", obj.power_err),
        ("df", obj.df),
        ("n_averaged", obj.m),
        ("rebin_count", obj.k),
    ):
        np.testing.assert_array_equal(
            table[field], np.broadcast_to(column, obj.freq.shape)
        )
        assert table[field].unit == (u.Hz if field in ("freq", "df") else u.one)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("export", type=Path)
    args = parser.parse_args()
    check(args.project, args.export)
