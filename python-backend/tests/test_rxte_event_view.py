"""Generate the desktop event inspection snapshot via python -m tests.test_rxte_event_view."""

import asyncio
from contextlib import redirect_stdout
import json
from pathlib import Path
import sys

import numpy as np
import stingray

from services.state_manager import StateManager
from tests.mission_rxte import SHA256, load_observation, reference_events
from tests.rxte_event_cases import add_inspection
from tests.test_process_jobs import _client, worker_application


def verify(record):
    assert record["observation_sha256"] == SHA256
    direct = reference_events()
    times = direct.time
    bounds = times[[[2, 3], [4, 7]]]
    info = record["info"]
    assert {e["name"]: e["dataset_id"] for e in record["events"]}["inspection"] == info[
        "dataset_id"
    ]
    np.testing.assert_array_equal(info["gti_list"], bounds)
    counts = np.diff(np.searchsorted(times, bounds), axis=1).ravel()
    widths = bounds[:, 1] - bounds[:, 0]
    assert widths[0] == 10 * 2**-20
    assert info["n_events"] == sum(counts) == 4
    np.testing.assert_array_equal(info["time_range"], times[[2, 6]])
    assert info["mjdref"] == float(direct.mjdref)
    assert info["duration"] == times[6] - times[2]
    assert info["total_gti_time"] == widths.sum()
    rows = info["per_gti_rates"]
    assert [row["events"] for row in rows] == list(counts) == [1, 3]
    np.testing.assert_array_equal([row["duration"] for row in rows], widths)
    np.testing.assert_array_equal([row["rate"] for row in rows], np.asarray(counts / widths, dtype=float))


async def capture():
    state = StateManager()
    load_observation(state)
    add_inspection(state)
    for app in worker_application(state):
        async with await _client(app) as client:
            catalogue = (await client.get("/api/data/")).json()["data"]
            info = (
                await client.get(
                    "/api/data/inspection",
                    params={
                        "expected_dataset_id": state.get_event_identity("inspection"),
                    },
                )
            ).json()["data"]
            direct = reference_events()
            for limit in (10, 10000):
                preview = (
                    await client.get(
                        "/api/data/m82/full-preview",
                        params={
                            "expected_dataset_id": state.get_event_identity("m82"),
                            "time_limit": limit,
                        },
                    )
                ).json()["data"]
                np.testing.assert_array_equal(
                    preview["times_preview"], direct.time[:limit]
                )
                np.testing.assert_array_equal(
                    preview["energy_preview"], direct.energy[:limit]
                )
                assert preview["n_events"] == len(direct.time) == 3518
    record = dict(
        observation_sha256=SHA256,
        stingray=stingray.__version__,
        events=catalogue,
        info=info,
    )
    verify(record)
    return record


def test_rxte_event_view():
    asyncio.run(capture())
    saved = Path(__file__).resolve().parents[2] / "src/test/rxteEventView.json"
    verify(json.loads(saved.read_bytes()))


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        result = asyncio.run(capture())
    print(json.dumps(result, indent=2, allow_nan=False))
