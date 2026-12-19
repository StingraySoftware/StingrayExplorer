"""Replay the two-band M82 desktop project and ECSV with direct Stingray."""

import argparse
from pathlib import Path
import zipfile

from astropy import units as u
from astropy.table import Table
import numpy as np
from scipy.special import gammaincinv, ndtr
import stingray
from stingray.utils import excess_variance
from stingray.varenergyspectrum import ExcessVarianceSpectrum

from services.project_archive import ArrayReader, verify
from services.project_service import decode
from tests.mission_rxte import reference_events


def selection(events):
    return events.gti[0, 0] + np.array([[0, .25], [.375, .5], [.75, .875], [1, 161]]) / 8


def compare(record, table, source=None):
    events = reference_events()
    intervals = selection(events)
    assert record["selection"]["n_events"] == 744
    np.testing.assert_array_equal(np.array(record["selection"]["gti"]), intervals)
    assert table.meta["provenance"] == record["provenance"]
    edges = intervals[-1, 0] + np.arange(161) / 8
    if source is not None:
        np.testing.assert_array_equal(source.time, edges[:-1] + 1 / 16)
        np.testing.assert_array_equal(source.counts, np.diff(np.searchsorted(events.time, edges)))
        np.testing.assert_array_equal(source.gti, intervals[-1:])
        assert source.dt == 0.125 and source.counts.sum() == 744
    # The first three windows contain no photons or complete bins.
    keep = (events.time >= edges[0]) & (events.time < edges[-1])
    selected = events.apply_mask(keep)
    selected.gti = intervals
    normalization = record["normalization"]
    direct = ExcessVarianceSpectrum(
        selected, [0.0, 4.0], (1., 27., 2, "lin"), bin_time=0.125,
        normalization=normalization,
    )
    np.testing.assert_array_equal(direct.energy, [7.5, 20.5])
    np.testing.assert_array_equal(record["energy"], direct.energy)
    np.testing.assert_array_equal(table["energy"], direct.energy)
    assert table["energy"].unit == u.keV
    for i, (low, high) in enumerate(direct.energy_intervals):
        curve = direct._construct_lightcurves((low, high), exclude=False, only_base=True)
        measured = events.time[(events.energy >= low) & (events.energy < high)]
        counts = np.diff(np.searchsorted(measured, edges))
        observed = curve[1:161]
        np.testing.assert_array_equal(observed.counts, counts)
        np.testing.assert_array_equal(observed.time, edges[:-1] + 1 / 16)
        expected = excess_variance(observed, normalization)
        # Invert the central Poisson confidence limits independently.
        upper = gammaincinv(counts + 1, ndtr(1.0))
        lower = np.zeros_like(upper)
        lower[counts > 0] = gammaincinv(counts[counts > 0], ndtr(-1.0))
        noise = np.mean(((upper - lower) / 2)**2)
        variance = np.mean((counts - counts.mean())**2) - noise
        assert (variance > 0) == (i == 0)
        error = np.sqrt((2 * noise**2 + 4 * noise * variance) / len(counts)) if i == 0 else np.nan
        if normalization == "fvar":
            error = error / (2 * counts.mean() * np.sqrt(variance)) if i == 0 else np.nan
            variance = np.sqrt(variance) / counts.mean() if i == 0 else np.nan
        np.testing.assert_allclose(expected, [variance, error], rtol=1e-12, atol=1e-14)
        print(low, high, "keV", int(counts.sum()), "photons", expected)
        for key, value in zip(("spectrum", "spectrum_error"), expected, strict=True):
            if np.isfinite(value):
                assert record[key][i] == value and table[key][i] == value
            else:
                assert record[key][i] is None and np.ma.is_masked(table[key][i])
    if normalization == "none":
        for key in ("spectrum", "spectrum_error"):
            assert table[key].unit == u.ct**2, key
        assert any("uncertainty" in w for w in record["warnings"])


def check(project, exported, name="m82_xs"):
    with zipfile.ZipFile(project) as archive:
        manifest = verify(archive, allocating=True)
        state = decode(manifest["state"], arrays=ArrayReader(archive, manifest))
    curve = state["lightcurve_data"]["m82_short"]
    record = state["analysis_results"][name]
    print("Saved", manifest["stingray_version"], "direct", stingray.__version__)
    print(curve.result_identity["result_id"], record["provenance"]["result_id"])
    compare(record, Table.read(exported, format="ascii.ecsv"), curve)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("exported", type=Path)
    parser.add_argument("--name", default="m82_xs")
    args = parser.parse_args()
    check(args.project, args.exported, args.name)
