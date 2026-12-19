"""Replay both native Crab views with and without named storage."""

import json
from pathlib import Path

import numpy as np
import pytest

from tests.mission_astrosat import SHA256, detector_pair
from tests.test_deadtime_service import _client


@pytest.mark.asyncio
async def test_crab_deadtime_native_requests(state_manager):
    saved = json.loads(
        (
            Path(__file__).resolve().parents[2] / "src/test/crabDeadtime.json"
        ).read_bytes()
    )
    assert saved["observation_sha256"] == SHA256
    streams = dict(zip(("laxpc_1", "laxpc_2"), detector_pair(), strict=True))
    for row in saved["events"]:
        name = row["name"]
        assert row["n_events"] == len(streams[name].time)
        np.testing.assert_array_equal(
            row["time_range"], [streams[name].time.min(), streams[name].time.max()]
        )
        state_manager.add_event_data_with_identity(
            name, streams[name], row["dataset_id"]
        )

    async with _client(state_manager) as client:
        for label, route, fields in (
            (
                "Dead-time PDS Correction",
                "pds-correction",
                (
                    "power_model",
                    "power_corrected",
                    "power_uncorrected",
                    "rate",
                    "n_events",
                ),
            ),
            (
                "FAD Correction",
                "fad-correction",
                ("pds1", "pds2", "ptot", "cs", "cs_real", "fad_delta"),
            ),
        ):
            view = saved["views"][label]
            params = view["resultInputs"].copy()
            assert params.pop("operation") == route.replace("-", "_")
            name = params.pop("output_name")
            for named in (False, True):
                if named:
                    params["output_name"] = name
                reply = await client.post("/api/deadtime/" + route, json=params)
                assert reply.status_code == 200
                body = reply.json()
                assert body["success"], body["message"]
                data = body["data"]
                for key in ("freq", "dt", "segment_size", "n_segments", *fields):
                    np.testing.assert_allclose(
                        data[key], view["result"][key], rtol=2e-12, atol=2e-14
                    )
                assert data["norm"] == view["result"]["norm"]
                if route == "fad-correction":
                    assert data["is_compliant"] is False
                record = state_manager.get_analysis_result(name)
                if named:
                    assert (
                        record["provenance"]["result_id"]
                        == body["stored_result"]["result_id"]
                    )
                else:
                    assert record is None and not body.get("stored_result")

        def entries(rows):
            return sorted((row["name"], row["kind"]) for row in rows)

        listing = (await client.get("/api/results/stored")).json()["data"]
        assert entries(listing) == entries(saved["listing"])
        assert state_manager.remove_analysis_result("crab_model")
        remaining = (await client.get("/api/results/stored")).json()["data"]
        assert entries(remaining) == entries(saved["after_removal"])
        assert remaining == [row for row in listing if row["name"] == "crab_fad"]
