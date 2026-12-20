"""Read identified RXTE exports using HENDRICS in its own scientific runtime."""

import argparse
from importlib.metadata import version
from pathlib import Path

import numpy as np
from astropy import units as u
from astropy.table import Table

if __package__:
    from .extended_precision import rebuild_column, rebuild_metadata
    from .mission_rxte import reference_events
else:
    from extended_precision import rebuild_column, rebuild_metadata
    from mission_rxte import reference_events


def check(event_file, curve_file):
    from hendrics.io import load_events, load_lcurve

    photons = reference_events()
    curve = photons.to_lc(dt=0.125)
    start = photons.gti[0, 0]
    curve.gti = np.array([[start, start + 99]])
    expected = np.diff(np.searchsorted(photons.time, start + np.arange(793) / 8))
    np.testing.assert_array_equal(curve.counts, expected)
    assert len(photons.time) == 3518 and expected.sum() == 3415
    print("HENDRICS", version("hendrics"), "Stingray", version("stingray"))
    for path, read, reference, fields in (
        (event_file, load_events, photons, ("energy", "pi", "detector_id")),
        (curve_file, load_lcurve, curve, ("counts", "counts_err")),
    ):
        table = Table.read(path, format="ascii.ecsv")
        product = read(str(path))
        assert table["time"].unit == u.s
        # EventList.to_lc does not transfer instrument identity. Explorer
        # keeps it from the photon list when constructing the stored curve.
        for key in ("mission", "instr"):
            assert getattr(product, key) == table.meta[key] == getattr(photons, key)
        split = table.meta.get("extended_precision", {})
        split_columns = split.get("columns", {})
        split_metadata = {tuple(record["path"]) for record in split.get("metadata", [])}
        for key in ("time", "gti", "dt", "mjdref", *fields):
            expected = getattr(reference, key)
            if key in split_columns or (key,) in split_metadata:
                # HENDRICS reads the ordinary portable base. The Explorer
                # residuals independently restore the full source value.
                base = table[key] if key in split_columns else table.meta[key]
                rebuilt = (rebuild_column(table, key) if key in split_columns
                           else rebuild_metadata(table.meta, key))
                np.testing.assert_array_equal(getattr(product, key), base)
                np.testing.assert_array_equal(rebuilt, expected)
            else:
                np.testing.assert_array_equal(getattr(product, key), expected)
        dropped = []
        for key in ("timesys", "timeref", "ephem"):
            assert table.meta[key] == getattr(photons, key)
            if getattr(product, key, None) is None:
                dropped.append(key)
            else:
                assert getattr(product, key) == table.meta[key]
        if reference is photons:
            assert table["energy"].unit == u.keV
            key = "event_export_history"
            assert table.meta[key][-1]["result_id"]
        else:
            assert table["counts"].unit == u.ct
            key = "result_identity"
            assert table.meta[key]["result_id"]
        if getattr(product, key, None) is None:
            dropped.append(key)
        else:
            assert getattr(product, key) == table.meta[key]
        print(len(table), "rows verified. Recover from ECSV metadata", dropped)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("events", type=Path)
    parser.add_argument("curve", type=Path)
    args = parser.parse_args()
    check(args.events, args.curve)
