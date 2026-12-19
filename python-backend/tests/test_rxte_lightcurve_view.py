"""Generate the RXTE desktop light-curve record via python -m tests.test_rxte_lightcurve_view."""

import asyncio
from contextlib import redirect_stdout
import json
from pathlib import Path
import sys

import numpy as np
import stingray

from services.state_manager import StateManager
from tests.mission_rxte import SHA256, load_observation, reference_events
from tests.test_process_jobs import _client, worker_application


def verify(record):
    assert record["observation_sha256"] == SHA256
    direct = reference_events()
    (event,) = record["events"]
    catalogue = {item["name"]: item for item in record["curves"]}
    for key, dt in (("default", 1.0), ("rounded", 314573 * 2**-20)):
        item = record[key]
        payload = item["request"]
        data = item["data"]
        stored = catalogue[payload["output_name"]]
        for field in ("result_id", "backend_session_id", "dt", "n_bins", "warnings"):
            assert stored[field] == data[field]
        assert (
            event["dataset_id"]
            == payload["expected_dataset_id"]
            == data["inputs"][0]["dataset_id"]
        )
        assert data["dt"] == dt and data["parameters"]["requested_dt"] == payload["dt"]
        start, stop = direct.gti[0]
        n = int((stop - start) // dt)
        grid = np.arange(n + 1) * dt
        counts = np.diff(np.searchsorted(direct.time - start, grid))
        assert n == data["n_bins"] and data["plot_stride"] == 1
        np.testing.assert_array_equal(data["time"], start + grid[:-1] + dt / 2)
        np.testing.assert_array_equal(data["counts"], counts)
        assert data["count_rate_mean"] == float(np.mean(counts / dt))
        curve = direct.to_lc(dt=dt)
        np.testing.assert_array_equal(data["time"], curve.time)
        np.testing.assert_array_equal(data["counts"], curve.counts)
        assert (
            item["warnings"]
            == data["warnings"]
            == list(dict.fromkeys(data["warnings"]))
        )
        if key == "rounded":
            notes = [w for w in data["warnings"] if "time resolution" in w]
            assert len(notes) == 1 and str(dt) in notes[0]


async def capture():
    state = StateManager()
    load_observation(state)
    record = dict(observation_sha256=SHA256, stingray=stingray.__version__)
    for app in worker_application(state):
        async with await _client(app) as client:
            record["events"] = (await client.get("/api/data/")).json()["data"]
            for key, name, dt in (
                ("default", "m82_lc", 1),
                ("rounded", "m82_round", 0.3),
            ):
                request = dict(
                    event_list_name="m82",
                    expected_dataset_id=state.get_event_identity("m82"),
                    dt=dt,
                    output_name=name,
                )
                response = (
                    await client.post("/api/lightcurve/from-event-list", json=request)
                ).json()
                assert response["success"], response["message"]
                record[key] = dict(
                    request=request,
                    data=response["data"],
                    warnings=response.get("warnings") or [],
                )
            record["curves"] = (await client.get("/api/lightcurve/")).json()["data"]
    verify(record)
    return record


def test_rxte_lightcurve_view():
    asyncio.run(capture())
    saved = Path(__file__).resolve().parents[2] / "src/test/rxteLightcurve.json"
    verify(json.loads(saved.read_bytes()))


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        result = asyncio.run(capture())
    print(json.dumps(result, indent=2, allow_nan=False))
