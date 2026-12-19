"""Capture the averaged covariance form on real RXTE PCA M82 photons.

Run python -m tests.test_rxte_averaged_covariance > NEW_FILE.json.
"""

import asyncio
from contextlib import redirect_stdout
import json
from pathlib import Path
import sys

import numpy as np
import pytest
import stingray
from stingray.varenergyspectrum import CovarianceSpectrum

from services.state_manager import StateManager
from tests.mission_rxte import SHA256, load_observation, reference_events
from tests.test_process_jobs import _client, worker_application
from tests.test_rxte_covariance_views import check_values, independent


async def capture():
    state = StateManager()
    load_observation(state)
    reference = reference_events()
    start, stop = reference.gti[0]
    inside = reference.apply_mask((reference.time >= start) & (reference.time < stop))
    inside.gti = reference.gti
    assert len(inside.time) == 3415
    output = {"observation_sha256": SHA256, "stingray": stingray.__version__}
    defaults = dict(
        event_list_name="m82",
        expected_dataset_id=state.get_event_identity("m82"),
        bin_time=0.01,
        freq_min=0.1,
        freq_max=1,
        energy_min=0.5,
        energy_max=10,
        n_bands=5,
        segment_size=8,
        log_bands=False,
        ref_min=None,
        ref_max=None,
        norm="abs",
    )
    route = "/api/varenergy/avg-covariance-spectrum"
    for app in worker_application(state):
        async with await _client(app) as client:
            output["events"] = (await client.get("/api/data/")).json()["data"]
            for key, changes in (
                ("default", {}),
                ("reference", dict(ref_min=2, ref_max=6)),
                ("undefined", dict(freq_min=6, freq_max=7)),
                ("single", dict(segment_size=64, freq_min=6, freq_max=7)),
                ("failed", dict(segment_size=128, norm="frac")),
            ):
                params = {**defaults, **changes}
                response = (await client.post(route, json=params)).json()
                if key == "failed":
                    assert not response["success"]
                    assert "longest good-time interval" in response["message"]
                    output[key] = {"request": params, "message": response["message"]}
                    continue
                assert response["success"], response["message"]
                data = response["data"]
                ref = [2, 6] if key == "reference" else None
                duration = params["segment_size"]
                assert data["ref_band"] == ref and data["segment_size"] == duration
                assert data["exposure_total"] == stop - start
                assert data["exposure_used"] == (64 if duration == 64 else 96)
                direct = CovarianceSpectrum(
                    inside,
                    energy_spec=(0.5, 10, 5, "lin"),
                    ref_band=ref,
                    freq_interval=[params["freq_min"], params["freq_max"]],
                    bin_time=params["bin_time"],
                    segment_size=duration,
                    norm="abs",
                )
                for field in ("energy", "spectrum", "spectrum_error"):
                    np.testing.assert_allclose(
                        np.asarray(data[field], float),
                        getattr(direct, field),
                        rtol=2e-13,
                        atol=2e-13,
                        equal_nan=True,
                    )
                nulls = sum(v is None for v in data["spectrum"])
                minimum = getattr(direct, "min_phot_per_segment", 0)
                assert minimum in (0, 10)
                assert nulls == (
                    5 if key in ("undefined", "single") else int(minimum > 0)
                )
                independent(inside, params, data, minimum=minimum)
                output["minimum"] = minimum
                output[key] = {"request": params, "data": data}
    return output


@pytest.mark.asyncio
async def test_m82_averaged_covariance_renderer():
    current = await capture()
    filename = (
        "rxteAvgCovariance22.json"
        if current["minimum"] == 0
        else "rxteAvgCovariance.json"
    )
    saved = json.loads(
        (Path(__file__).resolve().parents[2] / "src/test" / filename).read_bytes()
    )
    assert current["minimum"] == saved["minimum"]
    assert saved["observation_sha256"] == current["observation_sha256"] == SHA256
    for key in ("default", "reference", "undefined", "single", "failed"):
        request = saved[key]["request"]
        assert request["expected_dataset_id"] == saved["events"][0]["dataset_id"]
        assert current[key]["request"] == dict(
            request, expected_dataset_id=current["events"][0]["dataset_id"]
        )
        if key == "failed":
            assert saved[key]["message"] == current[key]["message"]
        else:
            expected = saved[key]["data"]
            check_values(expected, current[key]["data"])


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        result = asyncio.run(capture())
    print(json.dumps(result, indent=2, allow_nan=False))
