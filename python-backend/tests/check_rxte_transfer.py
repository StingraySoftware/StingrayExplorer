"""Direct and independent checks of the two-channel M82 desktop example."""

import argparse
from pathlib import Path
import zipfile

from astropy import units as u
from astropy.table import Table
import numpy as np
import stingray
from stingray.simulator.simulator import Simulator
from stingray.simulator.transfer import TransferFunction

from services.project_archive import ArrayReader, verify
from services.project_service import decode
from tests.mission_rxte import reference_events


def compare(source, record, table):
    events = reference_events()
    edges = events.gti[0, 0] + np.arange(793) / 8
    counts = np.diff(np.searchsorted(events.time, edges))
    np.testing.assert_array_equal(source.counts, counts)
    np.testing.assert_array_equal(source.time, edges[:-1] + 1 / 16)
    n = len(counts)
    assert record["n"] == n == 792 and record["n_channels"] == 2
    assert record["dt"] == source.dt == 0.125
    assert np.longdouble(record["first_bin_center"]) == source.time[0]
    assert record["lightcurve_id"] == record["provenance"]["input_source"]["result_id"]
    assert table.meta["provenance"] == record["provenance"]
    simulator = Simulator(dt=0.125, N=n, mean=counts.mean(), rms=0)
    matrix = np.zeros((2, n))
    for channel, (delay, width, intensity) in enumerate(((0, 1, 1.0), (80, 40, 0.1))):
        matrix[channel, delay:delay + width] = intensity
        kernel = simulator.simple_ir(delay / 8, width / 8, intensity)
        simulator.simulate_channel(str(channel), source.counts, kernel, "full")
    transfer = TransferFunction(matrix, dt=0.125, de=2, estart=2)
    transfer.time_response()
    transfer.energy_response()
    np.testing.assert_array_equal(transfer.time, (matrix[0] + matrix[1]) / 2)
    np.testing.assert_allclose(transfer.energy, [1 / n, 4 / n], rtol=2e-15)
    for key, values in (
        ("channel", np.repeat([0, 1], n)),
        ("energy_lo", np.repeat([2, 4], n)),
        ("energy_hi", np.repeat([4, 6], n)),
        ("lag", np.tile(np.arange(n) / 8, 2)),
        ("time_offset", np.tile(source.time - source.time[0], 2)),
        ("weight", matrix.ravel()),
        ("time_response", np.tile(transfer.time, 2)),
        ("energy_response", np.repeat(transfer.energy, n)),
        ("gain", np.repeat([1.0, 4.0], n)),
    ):
        np.testing.assert_allclose(record[key], values, rtol=2e-15)
        np.testing.assert_array_equal(table[key], record[key])
    for key, unit in (("energy_lo", u.keV), ("energy_hi", u.keV), ("lag", u.s),
                      ("time_offset", u.s), ("prediction", u.ct), ("prediction_err", u.ct)):
        assert table[key].unit == unit
    for channel, direct in enumerate(simulator.get_all_channels()):
        first = 119 if channel else 0
        start = channel * n
        sums = np.array([sum(counts[i - 119:i - 79]) for i in range(first, n)]) if channel else counts
        height = 0.1 if channel else 1.0
        expected = sums * height
        np.testing.assert_allclose(direct.counts[first:n], expected, rtol=2e-13, atol=1e-12)
        for key, values in (("prediction", expected), ("prediction_err", np.sqrt(sums) * height)):
            items = record[key][start:start + n]
            column = table[key][start:start + n]
            assert items[:first] == [None] * first
            np.testing.assert_array_equal(np.ma.getmaskarray(column), np.arange(n) < first)
            np.testing.assert_array_equal(column[first:], items[first:])
            np.testing.assert_allclose(items[first:], values, rtol=2e-13, atol=1e-12)
            print(channel, key, "max difference", np.max(abs(values - items[first:])))


def check(project, exported):
    with zipfile.ZipFile(project) as archive:
        manifest = verify(archive, allocating=True)
        state = decode(manifest["state"], arrays=ArrayReader(archive, manifest))
    curve = state["lightcurve_data"]["m82_lc"]
    record = state["analysis_results"]["channels"]
    assert record["lightcurve_id"] == curve.result_identity["result_id"]
    compare(curve, record, Table.read(exported, format="ascii.ecsv"))
    print("Saved", manifest["stingray_version"], "direct", stingray.__version__)
    print("Source", record["lightcurve_id"], "transfer", record["provenance"]["result_id"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("exported", type=Path)
    args = parser.parse_args()
    check(args.project, args.exported)
