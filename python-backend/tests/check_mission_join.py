"""Prepare and verify the desktop join and clock mismatch walkthrough."""

import argparse
from pathlib import Path
import zipfile

from astropy import units as u
from astropy.table import Table
import numpy as np
import stingray

from services.project_archive import ArrayReader, verify
from services.project_service import ProjectService, decode
from services.scientific_compatibility import stored_gti
from services.state_manager import StateManager
from tests.mission_astrosat import crab_events
from tests.mission_rxte import reference_events
from tests.mission_session import _start_session, grant

INPUT = "join-inputs.srproj"
COLUMNS = ("time", "energy", "pi", "detector_id")
FRAME = ("mjdref", "timesys", "timeref", "ephem")


def parents():
    raw = reference_events()
    low = raw.filter_energy_range([0, 64], use_pi=True)
    high = raw.filter_energy_range([64, 256], use_pi=True)
    assert (len(low.time), len(high.time)) == (1828, 1690)
    return {
        "low": low,
        "later": high.change_mjdref(high.mjdref + 0.125),
        "crab": crab_events(),
    }


def prepare(folder):
    folder.mkdir(mode=0o700)
    destination = folder / INPUT
    _start_session()
    state = StateManager()
    for name, events in parents().items():
        state.add_event_data(name, events)
    result = ProjectService(state).save(
        str(destination), grant(destination, "write"), {}
    )
    assert result["success"], result["message"]
    print(destination)


def read(path):
    with zipfile.ZipFile(path) as archive:
        manifest = verify(archive, allocating=True)
        state = decode(manifest["state"], arrays=ArrayReader(archive, manifest))
        return state["event_data"], manifest["event_ids"]


def compare(actual, expected):
    for key in COLUMNS + FRAME:
        np.testing.assert_array_equal(
            getattr(actual, key), getattr(expected, key), err_msg=key
        )
    np.testing.assert_array_equal(stored_gti(actual), stored_gti(expected))


def check(folder, snapshot, export):
    inputs, ids = read(folder / INPUT)
    results, after = read(folder / snapshot)
    originals = parents()
    assert set(inputs) == set(originals)
    assert set(results) == set(inputs) | {"combined"}
    for name, source in originals.items():
        assert after[name] == ids[name]
        compare(inputs[name], source)
        compare(results[name], source)
    joined = results["combined"]
    raw = reference_events()
    low = inputs["low"]
    direct = low.join(inputs["later"].change_mjdref(low.mjdref), strategy="infer")
    compare(joined, raw)
    compare(joined, direct)
    lineage = joined.event_lineage
    assert [p["dataset_id"] for p in lineage["parents"]] == [ids["low"], ids["later"]]
    assert lineage["parameters"]["epoch_shifts"][0]["offset_s"] == "10800.0"
    if export:
        table = Table.read(folder / export, format="ascii.ecsv")
        for key in COLUMNS:
            np.testing.assert_array_equal(table[key], getattr(raw, key))
        for key in FRAME + ("event_lineage", "gti", "dt"):
            np.testing.assert_array_equal(table.meta[key], getattr(joined, key))
        assert table["energy"].unit == u.keV and table["time"].unit == u.s
        print("ECSV rows, units, clock and lineage match")
    print(
        f"Stingray {stingray.__version__}, {len(joined.time)} photons, GTI and parents exact"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--prepare", action="store_true")
    action.add_argument("--snapshot", type=Path)
    parser.add_argument("--export", type=Path)
    args = parser.parse_args()
    if args.prepare:
        if args.export:
            parser.error("--export requires --snapshot")
        prepare(args.folder.resolve())
    else:
        check(args.folder.resolve(), args.snapshot, args.export)
