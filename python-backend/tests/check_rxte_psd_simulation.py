"""Direct Stingray and independent inverse sums for M82 PSD simulations."""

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


def compare(spectrum, fit, result, table):
    events = reference_events()
    edges = events.gti[0, 0] + np.arange(793) / 8
    bins = np.diff(np.searchsorted(events.time, edges))
    n = result["n"]
    assert n in (64, 792) and result["dt"] == 0.125
    observed = bins[:(792 // n) * n].reshape(-1, n)
    mean = observed.mean()
    assert result["mean"] == mean
    power = 2 * np.mean(abs(np.fft.rfft(observed)[:, 1:-1])**2, axis=0) / (n * mean)
    np.testing.assert_allclose(spectrum.power, power, atol=1e-12, rtol=1e-12)
    frequency = np.arange(1, n // 2 + 1) / (n / 8)
    np.testing.assert_allclose(spectrum.freq, frequency[:-1], atol=1e-15, rtol=0)
    provenance = result["provenance"]
    params = provenance["parameters"]
    assert table.meta["provenance"] == provenance
    assert result["spectrum_id"] == spectrum.result_identity["result_id"]
    assert result["seed"] == 1909 and result["rms"] == 0.4
    shape = np.zeros_like(frequency)
    if result["mode"] == "fit":
        assert fit["model"] == "constant" and fit["result_id"] == params["expected_fit_id"]
        use = (frequency >= .5) & (frequency <= 3)
        np.testing.assert_array_equal(fit["freq"], frequency[use])
        # The constant Gamma maximum-likelihood estimate is the sample mean.
        np.testing.assert_allclose(fit["model_power"], power[use[:-1]].mean(), rtol=1e-6)
        shape[use] = 1
    elif result["mode"] == "power_law":
        assert params["index"] == 1
        shape[:-1] = 1 / frequency[:-1]
    else:
        assert result["mode"] == "measured"
        shape[:-1] = spectrum.power
    shape /= shape.max()
    np.testing.assert_allclose(result["shape"][:n // 2], shape, rtol=1e-14)
    np.testing.assert_allclose(result["frequency"][:n // 2], frequency, atol=1e-15, rtol=0)
    simulator = Simulator(dt=.125, N=n, mean=mean, rms=.4, random_state=1909,
                          red_noise=1, poisson=False)
    before = np.random.get_state()
    try:
        np.random.seed(1909)
        direct = simulator.simulate(np.array(result["shape"][:n // 2]))
    finally:
        np.random.set_state(before)
    np.testing.assert_array_equal(direct.time, np.arange(n) / 8)
    np.testing.assert_array_equal(result["time"], direct.time)
    np.testing.assert_array_equal(result["counts"], direct.counts)
    # The same two batches of standard normals, evaluated as a real
    # trigonometric polynomial. No FFT, DC offset or library scaling.
    random = np.random.RandomState(1909)
    a, b = random.normal(size=(2, n // 2)) * np.sqrt(shape / 2)
    phase = (np.outer(np.arange(n), np.arange(1, n // 2 + 1)) % n) * (2 * np.pi / n)
    y = np.cos(phase) @ a - np.sin(phase) @ b
    expected = mean + .4 * mean * (y - y.mean()) / y.std()
    diff = np.max(abs(expected - direct.counts))
    np.testing.assert_allclose(result["counts"], expected, rtol=0, atol=1e-11)
    for key, unit in (("frequency", u.Hz), ("time", u.s), ("counts", u.ct)):
        assert table[key].unit == unit
    for key in ("frequency", "shape", "time", "counts"):
        size = n // 2 if key in ("frequency", "shape") else n
        np.testing.assert_array_equal(table[key][:size], result[key][:size])
        np.testing.assert_array_equal(np.ma.getmaskarray(table[key]), np.arange(n) >= size)
        assert result[key][size:] == [None] * (n - size)
    print(result["mode"], n, "bins, maximum independent difference", diff)


def check(project, exported, name):
    with zipfile.ZipFile(project) as archive:
        manifest = verify(archive, allocating=True)
        state = decode(manifest["state"], arrays=ArrayReader(archive, manifest))
    record = state["analysis_results"][name]
    name_of_fit = record["provenance"]["parameters"]["fit_name"]
    fit = state["analysis_results"].get(name_of_fit)
    spectrum = state["spectrum_data"][record["spectrum_name"]]
    print("Saved", manifest["stingray_version"], "direct", stingray.__version__)
    print(record["spectrum_id"], record["provenance"]["result_id"])
    compare(spectrum, fit, record, Table.read(exported, format="ascii.ecsv"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("exported", type=Path)
    parser.add_argument("--name", default="m82_tk")
    args = parser.parse_args()
    check(args.project, args.exported, args.name)
