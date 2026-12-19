"""Replay the AstroSat dead-time walkthrough from the original LAXPC rows."""

import argparse
from pathlib import Path

from astropy import units as u
from astropy.table import Table
import numpy as np
import stingray

from services.scientific_compatibility import stored_gti
from tests.check_mission_join import read
from tests.mission_astrosat import checked_rows, crab_events


def compare(source, result, parent_id, table, paralyzable, duration=0.0025):
    times, energy, detectors = checked_rows()
    last = {}
    keep = []
    for i, (t, detector) in enumerate(zip(times, detectors)):
        live = t - last.get(detector, -np.inf) >= duration
        if live:
            keep.append(i)
        if live or paralyzable:
            last[detector] = t
    if duration == 0.0025:
        assert len(keep) == (79 if paralyzable else 236)
    assert stored_gti(source) is None and stored_gti(result) is None
    assert source.mjdref == result.mjdref == 55197
    assert source.timesys.lower() == result.timesys.lower() == "utc"
    assert table.meta["timesys"].lower() == "utc" and table.meta["mjdref"] == 55197
    for name, column in (("time", times), ("energy", energy), ("detector_id", detectors)):
        np.testing.assert_array_equal(getattr(source, name), column)
        np.testing.assert_array_equal(getattr(result, name), column[keep])
        np.testing.assert_array_equal(table[name], column[keep])
    direct = crab_events()
    for detector in np.unique(detectors):
        part = direct.apply_mask(detectors == detector, inplace=False)
        expected = part.apply_deadtime(duration, paralyzable=paralyzable)
        select = result.detector_id == detector
        assert result.pi is None and expected.pi is None
        for key in ("time", "energy", "detector_id"):
            np.testing.assert_array_equal(getattr(result, key)[select], getattr(expected, key))
    lineage = result.event_lineage
    assert lineage["operation"] == "apply_deadtime"
    assert lineage["parents"][0]["dataset_id"] == parent_id
    assert lineage["parameters"] == dict(
        dead_time=duration, dt_sigma=None, paralyzable=paralyzable,
        per_detector=True, detector_ids=[1, 2],
    )
    assert table.meta["event_lineage"] == lineage
    assert table["time"].unit == u.s and table["energy"].unit == u.keV
    assert table.meta["gti_status"] == "missing" and "gti" not in table.meta
    print(stingray.__version__, paralyzable, len(keep), "events", parent_id)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("exported", type=Path)
    parser.add_argument("--source", default="crab")
    parser.add_argument("--paralyzable", action="store_true")
    args = parser.parse_args()
    events, ids = read(args.project)
    name = "crab_par" if args.paralyzable else "crab_dead"
    print(name, ids[name])
    table = Table.read(args.exported, format="ascii.ecsv")
    export = table.meta["event_export_history"][-1]
    assert export["name"] == name and export["result_id"] == ids[name]
    compare(events[args.source], events[name], ids[args.source], table, args.paralyzable)
