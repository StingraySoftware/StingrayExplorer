"""Verify the saved eV input and both energy-resolved M82 profiles."""

import argparse
from decimal import Decimal
from pathlib import Path
import zipfile

from astropy import units as u
from astropy.table import Table
import numpy as np
import stingray
from stingray.pulse.pulsar import fold_events, phase_exposure

from services.project_archive import ArrayReader, verify
from services.project_service import ProjectService, decode
from services.state_manager import StateManager
from tests.mission_rxte import load_observation, reference_events
from tests.mission_session import _start_session, grant


def prepare(destination):
    _start_session()
    state = StateManager()
    original = load_observation(state)
    measured = reference_events()
    for key in ("time", "gti", "energy", "pi"):
        np.testing.assert_array_equal(getattr(original, key), getattr(measured, key))
    measured.energy = (measured.energy * u.keV).to(u.eV)
    state.add_event_data("m82_eV", measured)
    result = ProjectService(state).save(str(destination), grant(destination, "write"), {})
    assert result["success"], result["message"]


def check(project, exported):
    with zipfile.ZipFile(project) as archive:
        manifest = verify(archive, allocating=True)
        state = decode(manifest["state"], arrays=ArrayReader(archive, manifest))
    measurement = state["analysis_results"]["m82_bands"]
    table = Table.read(exported, format="ascii.ecsv")
    raw = reference_events()
    source = state["event_data"]["m82_eV"]
    assert source.energy.unit == u.eV
    np.testing.assert_array_equal(source.energy.value, (raw.energy * u.keV).to_value(u.eV))
    for key in ("time", "pi", "detector_id", "gti", "timesys", "timeref", "mjdref"):
        np.testing.assert_array_equal(getattr(source, key), getattr(raw, key))
    for key in ("profiles", "exposure", "reference_time", "provenance", "dataset_id"):
        assert table.meta[key] == measurement[key]
    assert measurement["dataset_id"] == manifest["event_ids"]["m82_eV"]
    parent = measurement["provenance"]["input_source"]
    assert parent["dataset_id"] == measurement["dataset_id"]
    assert parent["energy_input_unit"] == "eV" and parent["energy_range_unit"] == "keV"
    parameters = measurement["provenance"]["parameters"]
    assert parameters["nbin"] == 8 and parameters["frequency"] == 1
    assert parameters["fdot"] == parameters["fddot"] == 0
    assert parameters["exposure_unit"] == "s" and parameters["axis"] == "energy"
    start, stop = raw.gti[0]
    assert Decimal(measurement["reference_time"]) == Decimal.from_float(float(start))
    span = float(stop - start)
    # Each complete second visits all phase bins. Intersect the tail with
    # each bin directly, including the photon-free time at the end.
    exposure = int(span) / 8 + np.clip(span % 1 - np.arange(8) / 8, 0, .125)
    np.testing.assert_array_equal(measurement["exposure"], exposure)
    relative = phase_exposure(0., span, 1., nbin=8, gti=raw.gti - start)
    np.testing.assert_allclose(relative, exposure / exposure.max(), rtol=1e-14)
    assert table["band_low"].unit == table["band_high"].unit == u.keV
    assert table["photons"].unit == u.ct
    assert measurement["upper_bound"] == [None, None]
    assert np.ma.getmaskarray(table["upper_bound"]).all()
    for key in ("band_low", "band_high", "photons", "pulsed_fraction"):
        np.testing.assert_array_equal(table[key], measurement[key])
    for i, (lo, hi) in enumerate([(3, 10), (10, 31)]):
        assert (table["band_low"][i], table["band_high"][i]) == (lo, hi)
        direct = raw.filter_energy_range([lo, hi])
        times = direct.time[(direct.time >= start) & (direct.time < stop)]
        phase, counts, errors = fold_events(times, 1., nbin=8, ref_time=start,
                                             gti=raw.gti, expocorr=False)
        np.testing.assert_array_equal(phase, (np.arange(8) + .5) / 8)
        np.testing.assert_array_equal(measurement["profiles"][i], counts)
        np.testing.assert_array_equal(errors, np.sqrt(counts))
        keep = (raw.energy >= lo) & (raw.energy < hi) & (raw.time >= start) & (raw.time < stop)
        bins = np.floor((raw.time[keep] - start) % 1 * 8).astype(int)
        np.testing.assert_array_equal(counts, np.bincount(bins, minlength=8))
        assert table["photons"][i] == len(bins)
        rates = counts / exposure
        fraction = (rates.max() - rates.min()) / (rates.max() + rates.min())
        np.testing.assert_allclose(table["pulsed_fraction"][i], fraction, rtol=1e-14)
        print(lo, hi, counts, fraction)
    print("Saved", manifest["stingray_version"], "direct", stingray.__version__,
          measurement["provenance"]["result_id"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("exported", type=Path, nargs="?")
    parser.add_argument("--prepare", action="store_true")
    args = parser.parse_args()
    if args.prepare:
        if args.exported:
            parser.error("Preparation takes only a new project path")
        prepare(args.project.resolve())
    elif args.exported:
        check(args.project, args.exported)
    else:
        parser.error("Supply the ECSV result or use --prepare")
