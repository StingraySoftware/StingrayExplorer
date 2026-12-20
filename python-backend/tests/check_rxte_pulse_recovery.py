"""Direct Stingray unbinned Rayleigh and independent complex-vector checks."""

import argparse
from decimal import Decimal
from pathlib import Path
import zipfile

from astropy import units as u
import numpy as np
from astropy.table import Table
from scipy.special import ndtri
import stingray
from stingray.pulse.pulsar import pulse_phase, z_n_events

from services.project_archive import ArrayReader, verify
from services.project_service import decode
from tests.mission_rxte import reference_events


def _scores(times, grid):
    # The measured GTI-relative offsets are exact binary64 values even on
    # extended-precision hosts. Match the application's Stingray phase input
    # after proving conversion is lossless; Numba's z_n_events array signature
    # cannot consume binary128 phases. The independent complex sum retains
    # every native input bit, without sharing this direct-API conversion.
    portable = times.astype(np.float64)
    np.testing.assert_array_equal(portable.astype(times.dtype), times)
    direct = [z_n_events(pulse_phase(portable, float(f)), 1) for f in grid]
    # No library folding or phase reduction in the reference calculation.
    sums = np.exp(2j * np.pi * np.outer(grid, times)).sum(axis=1)
    independent = 2 * abs(sums)**2 / len(times)
    np.testing.assert_allclose(direct, independent, rtol=0, atol=1e-10)
    return np.array(direct), np.max(abs(independent - direct))


def compare(record, table, amplitude=.25):
    raw = reference_events()
    start, stop = raw.gti[0]
    times = np.sort(raw.time[(raw.time >= start) & (raw.time < stop)]) - start
    assert len(times) == record["selected_photons"] == 3415
    assert Decimal(record["reference_time"]) == Decimal.from_float(float(start))
    assert record["trials"] == record["usable"] == 32
    assert record["amplitude"] == amplitude and record["peak_phase"] == .125
    assert record["seed"] == 1909 and record["center"] == 16
    assert table.meta["provenance"] == record["provenance"]
    parent = record["provenance"]["input_source"]
    assert parent["dataset_id"] == record["dataset_id"]
    assert parent["source_digest"] == record["source_digest"]
    assert table["frequency"].unit == u.Hz
    grid = 1.25 + np.arange(-16, 17) / 400
    np.testing.assert_array_equal(record["frequency"], grid)
    original, discrepancy = _scores(times, grid)
    np.testing.assert_array_equal(record["observed"], original)
    generators = [np.random.Generator(np.random.PCG64(np.random.SeedSequence(1909, spawn_key=(i,))))
                  for i in range(2)]
    # Calculate phase selection independently from the raw GTI offsets.
    probability = (1 + amplitude * np.cos(2 * np.pi * (1.25 * times - .125))) / (1 + amplitude)
    scores = {"injected": [], "control": []}
    sizes = []
    for _ in range(32):
        uniforms = generators[0].random(times.size)
        assert np.min(np.abs(uniforms - probability)) > 1e-12
        events = times[uniforms < probability]
        sizes.append(len(events))
        control = np.sort(generators[1].choice(times, size=len(events), replace=False))
        for arm, sample in (("injected", events), ("control", control)):
            measured, error = _scores(sample, grid)
            discrepancy = max(discrepancy, error)
            scores[arm].append(measured)
    assert record["retained"] == sizes == table.meta["retained"]
    for arm, values in scores.items():
        values = np.asarray(values)
        means = values.sum(axis=0) / 32
        deviations = np.sqrt(((values - means)**2).sum(axis=0) / 31)
        peaks = (values == values.max(axis=1, keepdims=True))
        assert np.all(peaks.sum(axis=1) == 1) and record[arm + "_ties"] == 0
        np.testing.assert_array_equal(record[arm + "_peaks"], peaks.sum(axis=0))
        np.testing.assert_array_equal(record[arm + "_mean"], means)
        np.testing.assert_allclose(record[arm + "_sd"], deviations, rtol=1e-14)
        p = peaks[:, 16].mean()
        z = ndtri(.975)
        half = z * np.sqrt(p * (1 - p) / 32 + z**2 / (4 * 32**2))
        bounds = (p + z**2 / 64 + np.array([-half, half])) / (1 + z**2 / 32)
        assert record[arm + "_fraction"] == p
        np.testing.assert_allclose([record[arm + "_low"], record[arm + "_high"]],
                                   bounds, atol=1e-14, rtol=0)
        print(arm, "fraction", p, "interval", bounds, "central mean", means[16])
    for key in ("frequency", "observed", "injected_mean", "injected_sd", "injected_peaks",
                "control_mean", "control_sd", "control_peaks"):
        np.testing.assert_array_equal(record[key], table[key])
    if amplitude in (.12, .25, .5):
        assert record["injected_peaks"][16] == {.12: 0, .25: 11, .5: 32}[amplitude]
        assert record["injected_peaks"][17] == 32 - record["injected_peaks"][16]
    print("counts", min(sizes), max(sizes), "max absolute difference", discrepancy)


def check(project, exported):
    with zipfile.ZipFile(project) as archive:
        manifest = verify(archive, allocating=True)
        state = decode(manifest["state"], arrays=ArrayReader(archive, manifest))
    record = state["analysis_results"]["m82_recovery"]
    assert record["dataset_id"] == manifest["event_ids"]["m82"]
    raw = reference_events()
    for key in ("time", "gti", "timesys", "timeref", "mjdref"):
        np.testing.assert_array_equal(getattr(state["event_data"]["m82"], key), getattr(raw, key))
    compare(record, Table.read(exported, format="ascii.ecsv"))
    print("Saved", manifest["stingray_version"], "direct", stingray.__version__,
          record["dataset_id"], record["provenance"]["result_id"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("exported", type=Path)
    args = parser.parse_args()
    check(args.project, args.exported)
