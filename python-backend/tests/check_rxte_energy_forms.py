"""Verify the stored measurements and three visible native M82 energy forms."""

import argparse
from pathlib import Path

import numpy as np

from tests.test_rxte_energy_units import read_native
from tests.test_rxte_lag_views import verify
from tests.test_rxte_rms_views import check_rms, in_good_time


def check(project):
    dataset, records, views = read_native(project)
    events = in_good_time()
    seen = set()
    print("M82", dataset)
    for name, label, operation, bounds, reference, visible in (
        (
            "rms run",
            "RMS Energy Spectrum",
            "rms_energy_spectrum",
            (0.5, 10),
            None,
            True,
        ),
        (
            "lag_default",
            "Lag-Energy Spectrum",
            "lag_energy_spectrum",
            (0.5, 10),
            None,
            False,
        ),
        (
            "lag_reference",
            "Lag-Energy Spectrum",
            "lag_energy_spectrum",
            (0.5, 10),
            [2, 4],
            True,
        ),
        (
            "bands_default",
            "Variable Energy Spectrum",
            "variable_energy_spectrum",
            (0.5, 10),
            None,
            False,
        ),
        (
            "bands_sparse",
            "Variable Energy Spectrum",
            "variable_energy_spectrum",
            (106, 110),
            None,
            False,
        ),
        (
            "bands_empty",
            "Variable Energy Spectrum",
            "variable_energy_spectrum",
            (0.5, 1.1),
            None,
            True,
        ),
    ):
        combined = operation == "variable_energy_spectrum"
        rms = operation == "rms_energy_spectrum"
        record = records[name]
        history = record["provenance"]
        identity = history["result_id"]
        assert identity and identity not in seen
        seen.add(identity)
        assert history["input_source"]["dataset_id"] == dataset
        assert history["input_source"]["selection"] is None
        params = history["parameters"]
        assert params["output_name"] == name and params["fft_origin_s"] == "0"
        assert params["requested_segment_size"] == params["segment_size"] == 8
        assert params["bin_time"] == (
            0.01 if operation == "lag_energy_spectrum" else 0.1
        )
        assert (params["energy_min"], params["energy_max"]) == bounds
        assert (params["freq_min"], params["freq_max"]) == (0.1, 1)
        assert params["n_bands"] == 5 and not params["log_bands"]
        assert params.get("ref_band") == reference
        request = {
            k: v
            for k, v in params.items()
            if k not in ("requested_segment_size", "fft_origin_s", "ref_band")
        }
        if not rms:
            request.update(
                ref_min=reference[0] if reference else None,
                ref_max=reference[1] if reference else None,
            )
        units = record["metadata"]["units"]
        assert units["energy"] == "keV"
        data = dict(record)
        if combined:
            for panel, unit in (("counts", "ct"), ("rms", ""), ("lag", "s")):
                assert units.get(panel, "") == units.get(panel + "_error", "") == unit
                data[panel] = {
                    "spectrum": record[panel],
                    "error": record[panel + "_error"],
                }
        else:
            assert units["spectrum"] == units["spectrum_error"] == ("" if rms else "s")
        if rms:
            assert params["norm"] == "frac"
            check_rms(events, data, "frac")
        else:
            verify(events, request, data, combined)
        if visible:
            view = views[label]
            assert view["resultIdentity"]["resultId"] == identity
            assert view["resultInputs"] == dict(
                request,
                operation=operation,
                event_list_name="m82",
                expected_dataset_id=dataset,
            )
            for column in (
                "energy",
                "freq_range",
                "n_segments_hint",
                "selection",
                "warnings",
            ):
                np.testing.assert_array_equal(view["result"][column], data[column])
            if combined:
                for panel in ("counts", "rms", "lag"):
                    for column in ("spectrum", "error"):
                        np.testing.assert_array_equal(
                            view["result"][panel][column], data[panel][column]
                        )
            else:
                for column in ("spectrum", "spectrum_error"):
                    np.testing.assert_array_equal(view["result"][column], data[column])
            for key in ("norm", "ref_band"):
                if key in data:
                    assert view["result"][key] == data[key]
        print(name, identity)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    check(parser.parse_args().project)
