"""Capture the genuine lightweight listing for renderer tests.

From python-backend, run python -m tests.rxte_listing > NEW_FILE.json.
Only registered result names, types, timestamps and public IDs are saved.
"""

import asyncio
from contextlib import redirect_stdout
import json
import sys

from services.harmonic_waveform import WaveformRequest, WaveformService
from services.scientific_compatibility import compatible_bispectrum
from services.stored_results import list_stored_records
from tests.mission_rxte import SHA256
from tests.test_energy_transfer import observation, settings
from tests.test_process_jobs import _client, worker_application


async def capture():
    records = {}
    for case in ("current", "recomputed", "different", "legacy", "empty"):
        state = observation()
        body = settings(state)
        name = body["output_name"]
        if case == "different":
            result = WaveformService(state).run(WaveformRequest(
                name="m82", expected_result_id=body["expected_result_id"],
                fundamental_bin=8, output_name=name,
            ))
            assert result["success"], result["message"]
        if case == "legacy":
            # A native Stingray bispectrum has no Explorer result identity.
            bispectrum = compatible_bispectrum(state.get_lightcurve_data("m82"), maxlag=4)
            state.add_analysis_result(name, bispectrum)
        for app in worker_application(state):
            async with await _client(app) as client:
                if case in ("current", "recomputed"):
                    response = (await client.post("/api/lightcurve/energy-transfer", json=body)).json()
                    assert response["success"], response["message"]
                listing = (await client.get("/api/results/stored")).json()
                assert listing["success"] and listing["data"] == list_stored_records(state)
                records[case] = listing["data"]
    assert records["current"][0]["result_id"] != records["recomputed"][0]["result_id"]
    assert records["legacy"][0]["result_id"] is None
    return dict(observation_sha256=SHA256, records=records)


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        result = asyncio.run(capture())
    print(json.dumps(result, indent=2, allow_nan=False))
