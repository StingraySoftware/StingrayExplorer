"""Record actual RXTE event selectors before and after a named replacement.

Run python -m tests.rxte_event_catalog > NEW_FILE.json from python-backend.
All IDs originate in the application and vary with the run.
"""

import asyncio
from contextlib import redirect_stdout
import json
import sys

import numpy as np

from services.state_manager import StateManager
from tests.mission_rxte import SHA256, load_observation, reference_events
from tests.test_process_jobs import _client, worker_application


async def capture():
    state = StateManager()
    direct = reference_events()
    result = {"observation_sha256": SHA256}
    for app in worker_application(state):
        async with await _client(app) as client:
            async def catalogue():
                listing = (await client.get("/api/data/")).json()
                assert listing["success"], listing["message"]
                return listing["data"]

            result["empty"] = await catalogue()
            assert result["empty"] == []
            load_observation(state)
            parent = state.get_event_identity("m82")
            for name, lo, hi in (("soft", 0, 64), ("hard", 64, 256), ("hard", 64, 128)):
                if state.has_event_data(name):
                    result["original"] = await catalogue()
                    assert state.remove_event_data(name)
                    result["removed"] = await catalogue()
                request = dict(
                    event_list_name="m82", expected_dataset_id=parent, output_name=name,
                    selection=dict(pi_range=[lo, hi]),
                )
                response = (await client.post("/api/data/derived/filter", json=request)).json()
                assert response["success"], response["message"]
                actual = state.get_event_data(name)
                expected = direct.filter_energy_range([lo, hi], use_pi=True)
                for key in ("time", "pi", "energy", "detector_id", "gti"):
                    np.testing.assert_array_equal(getattr(actual, key), getattr(expected, key))
                assert response["data"]["dataset_id"] == state.get_event_identity(name)
            result["replaced"] = await catalogue()
    assert [v["n_events"] for v in result["original"]] == [3518, 1828, 1690]
    assert result["original"][:2] == result["removed"] == result["replaced"][:2]
    first, second = result["original"][2], result["replaced"][2]
    assert first["dataset_id"] != second["dataset_id"] and first["n_events"] > second["n_events"]
    return result


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        result = asyncio.run(capture())
    print(json.dumps(result, indent=2, allow_nan=False))
