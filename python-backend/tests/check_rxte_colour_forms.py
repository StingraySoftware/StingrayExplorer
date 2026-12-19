"""Compare four native M82 colour runs, including the 10 ms worker output."""

import argparse
import json
from pathlib import Path
import warnings

import numpy as np

from tests.test_rxte_colour_views import verify
from tests.test_rxte_energy_units import read_native
from tests.test_rxte_rms_views import in_good_time


def check(project):
    dataset, records, views = read_native(project)
    print("M82", dataset)
    saved = json.loads(
        (Path(__file__).resolve().parents[2] / "src/test/rxteColor.json").read_bytes()
    )
    events = in_good_time()
    seen = set()
    for name, key in (
        ("default16", "default"),
        ("sparse2", "sparse"),
        ("short10ms", "default"),
        ("ccd run", "whole"),
    ):
        record = records[name]
        history = record["provenance"]
        assert (
            history["input_source"]["dataset_id"]
            == dataset
            == record["source_dataset_id"]
        )
        assert history["input_source"]["selection"] is None
        identity = history["result_id"]
        assert identity and identity not in seen
        seen.add(identity)
        params = history["parameters"]
        request = dict(
            saved[key]["request"], output_name=name, expected_dataset_id=dataset
        )
        if name == "short10ms":
            request["segment_size"] = 0.01
        origin = events.gti[0, 0] if name == "short10ms" else 0
        assert float(params["segment_origin_s"]) == origin
        for field in (
            "output_name",
            "hid_color",
            "use_pi",
            "segment_size",
            "intensity_band",
        ):
            assert params[field] == request[field]
        for field in ("color1", "color2"):
            bands = (
                [request[field + "_soft"], request[field + "_hard"]]
                if field + "_soft" in request
                else None
            )
            assert params[field + "_bands"] == bands
        assert record["metadata"]["units"] == {
            "time": "s",
            "start": "s",
            "stop": "s",
            "intensity": "ct / s",
            "intensity_error": "ct / s",
        }
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore", message=r"Segment .*has one data point or less"
            )
            warnings.filterwarnings(
                "ignore", message="No counts in one of the energy ranges"
            )
            verify(events, request, record)
        if key == "whole":
            view = views["Colour Diagrams"]
            assert view["resultInputs"] == dict(request, operation="color_evolution")
            assert view["resultIdentity"]["resultId"] == identity
            for field, value in view["result"].items():
                np.testing.assert_equal(record[field], value)
        print(
            name,
            record["n_segments"],
            record["n_skipped_segments"],
            *[
                np.isfinite(np.asarray(record[field], float)).sum()
                for field in ("color1", "color2", "intensity")
            ],
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    check(parser.parse_args().project)
