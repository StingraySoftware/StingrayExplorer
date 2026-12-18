"""Reusing a display name must not authorize stale view or deletion requests."""

import pytest
from services.lightcurve_service import LightcurveService
from services.spectrum_service import SpectrumService
from tests.test_process_jobs import _client, app as app


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["data", "lightcurve", "spectrum"])
async def test_selected_delete_rejects_reused_names(app, kind):
    state = app.state.state_manager

    def create():
        if kind == "data":
            source = state.copy_event_data_with_identity("ev")[0]
            state.add_event_data("example", source)
            return state.get_event_identity("example")
        if kind == "lightcurve":
            result = LightcurveService(state).create_lightcurve_from_event_list(
                "ev", 0.125, "example"
            )
        else:
            result = SpectrumService(state).create_power_spectrum(
                "ev", 0.125, output_name="example"
            )
        assert result["success"], result
        return result["data"]["result_id"]

    endpoint = f"/api/{kind}/example"
    param = "expected_dataset_id" if kind == "data" else "expected_result_id"
    async with await _client(app) as client:
        first = create()
        assert (await client.delete(endpoint)).json()["success"]
        second = create()
        assert first != second
        if kind == "lightcurve":
            stale = (await client.get(endpoint, params={param: first})).json()
            assert not stale["success"] and stale["data"] is None
            correct = (
                await client.get(endpoint, params={param: second, "max_points": 2})
            ).json()
            assert correct["data"]["result_id"] == second
            assert len(correct["data"]["time"]) <= 2
        stale = (await client.delete(endpoint, params={param: first})).json()
        assert not stale["success"] and "replaced" in stale["message"]
        assert (await client.delete(endpoint, params={param: second})).json()["success"]
        assert not (await client.delete(endpoint)).json()["success"]
