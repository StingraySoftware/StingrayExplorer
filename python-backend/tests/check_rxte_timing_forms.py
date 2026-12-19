"""Verify the native RXTE PCA coherence and lag projects, including saved views."""

import argparse
from pathlib import Path

import numpy as np

from tests.mission_rxte import reference_events
from tests.test_rxte_energy_units import read_native
from tests.test_rxte_timing_views import verify


def check(project):
    dataset, records, views = read_native(project)
    events = reference_events()
    ids = set()
    for name, dt, page in (
        ("coh_raw", 0.5, None),
        ("coh_vn", 1, "Coherence"),
        ("lag_avg", 0.5, "Time Lags"),
    ):
        data = records[name]
        history = data["provenance"]
        identity = history["result_id"]
        assert identity and identity not in ids
        ids.add(identity)
        source = history["input_source"]
        assert source["names"] == ["m82", "m82"]
        assert source["dataset_ids"] == [dataset, dataset]
        params = history["parameters"]
        request = dict(dt=dt, segment_size=8, output_name=name)
        for key, value in request.items():
            assert params[key] == value
        assert params["requested_segment_size"] == 8
        request.update(
            event_list_1_name="m82",
            event_list_2_name="m82",
            expected_dataset_ids=[dataset, dataset],
        )
        for i, (sel, band, count) in enumerate(
            zip(source["selections"], ([0, 64], [64, 256]), (1828, 1690), strict=True),
            start=1,
        ):
            assert sel["pi_range"] == band
            assert sel["n_events"] == count and sel["parent_n_events"] == 3518
            np.testing.assert_array_equal(
                np.asarray(sel["effective_gti"], float), events.gti
            )
            for key in ("energy_range_kev", "detector_ids", "time_intervals", "gti"):
                assert sel[key] is None
            request[f"selection_{i}"] = dict(pi_range=band)
        if name == "lag_avg":
            assert (
                params["spectrum_type"] == "averaged" and params["freq_range"] is None
            )
            units = dict(time_lags="s", phase_lags="rad")
            request["operation"] = "time_lags"
            assert (
                data["phase_lags_err"].count(None)
                == data["time_lags_err"].count(None)
                == 4
            )
        else:
            assert params["intrinsic_adjust_bias"] is False
            units = dict(coherence="1", intrinsic_coherence="1")
            request["operation"] = "coherence"
            assert data["intrinsic_coherence"].count(None) == (7 if dt == 0.5 else 2)
        assert data["metadata"]["units"] == {
            "freq": "Hz",
            **units,
            **{k + "_err": v for k, v in units.items()},
        }
        verify(events, request, data)
        if page:
            view = views[page]
            assert view["resultInputs"] == request
            assert view["resultIdentity"]["resultId"] == identity
            for key, value in view["result"].items():
                np.testing.assert_equal(data[key], value)
        print(name, data["n_segments"], data["freq"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    check(parser.parse_args().project)
