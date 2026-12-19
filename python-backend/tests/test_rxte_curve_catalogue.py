"""Capture real light-curve catalogue changes for stale pair selection regressions."""

import argparse
import json
from pathlib import Path

import numpy as np

from services.lightcurve_service import LightcurveService
from services.state_manager import StateManager
from tests.mission_rxte import reference_events
from tests.test_curve_pairs import install

CAPTURE = Path(__file__).parents[2] / "src/test/rxteCurveCatalogue.json"


def reference():
    state = StateManager()
    args, _, _ = install(state)
    service = LightcurveService(state)
    original = service.list_lightcurves()["data"]
    assert [row["result_id"] for row in original] == args["expected_lightcurve_ids"]
    hard_id = args["expected_lightcurve_ids"][1]
    result = service.delete_lightcurve("hard", expected_result_id=hard_id)
    assert result["success"], result
    removed = service.list_lightcurves()["data"]
    assert removed == original[:1]

    photons = reference_events().filter_energy_range((64, 256), use_pi=True)
    start = photons.gti[0, 0]
    photons.gti = np.array([[start, start + 16]])
    replacement = photons.to_lc(dt=0.25)
    expected = np.diff(np.searchsorted(photons.time, start + np.arange(65) / 4))
    np.testing.assert_array_equal(replacement.counts, expected)
    state.add_lightcurve_data("hard", replacement)
    replaced = service.list_lightcurves()["data"]
    assert replaced[0] == removed[0]
    assert replaced[1]["result_id"] != hard_id
    assert replaced[1]["dt"] == 0.25 and replaced[1]["n_bins"] == len(expected)

    deleted = service.delete_lightcurve("hard", expected_result_id=replaced[1]["result_id"])
    assert deleted["success"], deleted
    photons = reference_events().filter_energy_range((96, 256), use_pi=True)
    photons.gti = np.array([[start, start + 16]])
    compatible = photons.to_lc(dt=0.125)
    expected = np.diff(np.searchsorted(photons.time, start + np.arange(129) / 8))
    np.testing.assert_array_equal(compatible.counts, expected)
    state.add_lightcurve_data("hard", compatible)
    matched = service.list_lightcurves()["data"]
    assert matched[1]["result_id"] not in (hard_id, replaced[1]["result_id"])
    assert matched[1]["dt"] == original[0]["dt"]
    return {"original": original, "removed": removed, "replaced": replaced, "matched": matched}


def test_rxte_curve_catalogue_capture():
    recorded = json.loads(CAPTURE.read_bytes())
    actual = reference()
    for key, data in actual.items():
        for first, second in zip(data, recorded[key], strict=True):
            for field in ("name", "dt", "n_bins", "time_range"):
                assert first[field] == second[field]
    for catalogue in (actual, recorded):
        assert catalogue["original"][0] == catalogue["removed"][0] == catalogue["replaced"][0]
        assert catalogue["matched"][0] == catalogue["original"][0]
        assert len({catalogue[key][1]["result_id"] for key in ("original", "replaced", "matched")}) == 3


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-capture", action="store_true")
    if parser.parse_args().write_capture:
        CAPTURE.write_text(json.dumps(reference(), separators=(",", ":"), allow_nan=False) + "\n")
    else:
        test_rxte_curve_catalogue_capture()
