"""Verify native M82 correlation results against Stingray and direct lag sums."""

import argparse
from pathlib import Path

import numpy as np

from tests.mission_rxte import reference_events
from tests.test_rxte_correlation_views import verify
from tests.test_rxte_energy_units import read_native


def check(project):
    dataset, records, views = read_native(project)
    events = reference_events()
    start, stop = events.gti[0]
    seen = set()
    for name, dt, norm, page in (
        ("acf_var", 2, "variance", "Auto Correlation"),
        ("ccf_two", 2, "none", None),
        ("ccf_var", 32, "variance", "Cross Correlation"),
    ):
        data = records[name]
        history = data["provenance"]
        identity = history["result_id"]
        assert identity and identity not in seen
        seen.add(identity)
        source = history["input_source"]
        params = history["parameters"]
        request = dict(dt=dt, norm=norm, mode="same", output_name=name)
        for key, value in request.items():
            assert params[key] == value
        assert params["requested_dt"] == dt
        assert params["interval"] == [start, start + dt * int((stop - start) // dt)]
        if name == "acf_var":
            assert source["dataset_id"] == dataset and source["selection"] is None
            assert params["source_interval"] == [start, stop]
            request.update(
                operation="auto_correlation",
                event_list_name="m82",
                expected_dataset_id=dataset,
            )
        else:
            assert source["names"] == ["m82", "m82"]
            assert source["dataset_ids"] == [dataset, dataset]
            assert params["time_shift_convention"] == "positive: first list lags second"
            request.update(
                operation="cross_correlation",
                event_list_1_name="m82",
                event_list_2_name="m82",
                expected_dataset_ids=[dataset, dataset],
            )
            for i, (sel, band, count) in enumerate(
                zip(
                    source["selections"],
                    ([0, 64], [64, 256]),
                    (1828, 1690),
                    strict=True,
                ),
                start=1,
            ):
                assert sel["pi_range"] == band
                assert sel["n_events"] == count and sel["parent_n_events"] == 3518
                np.testing.assert_array_equal(
                    np.asarray(sel["effective_gti"], float), events.gti
                )
                for key in (
                    "energy_range_kev",
                    "detector_ids",
                    "time_intervals",
                    "gti",
                ):
                    assert sel[key] is None
                request[f"selection_{i}"] = dict(pi_range=band)
        verify(events, request, data)
        assert data["metadata"]["units"] == {
            "time_lags": "s",
            "corr": "ct2" if norm == "none" else "",
        }
        if page:
            view = views[page]
            assert view["resultInputs"] == request
            assert view["resultIdentity"]["resultId"] == identity
            for key, value in view["result"].items():
                np.testing.assert_equal(data[key], value)
        print(name, data["n"], data["time_shift"], max(np.asarray(data["corr"], float)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    check(parser.parse_args().project)
