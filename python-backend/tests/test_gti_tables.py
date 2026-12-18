"""Interval conditions checked against individual physical sampling windows."""

import httpx
import numpy as np
import pytest
from stingray import Lightcurve

from services.gti_tables import (
    Condition,
    IntervalFilter,
    condition_intervals,
    filter_intervals,
)
from services.state_manager import StateManager
from tests.test_gti_service import _route_app


def install(state):
    curve = Lightcurve(
        np.array([0.25, 0.75, 1.25, 1.75, 2.25, 2.75, 4.25, 4.75, 5.25]),
        np.array([2, 3, 5, 4, 3, 3, 3, 3, 3]),
        gti=[[0, 1.9], [2, 5.5]],
        mjdref=59001.125,
        dt=0.5,
        skip_checks=True,
    )
    curve.timesys = "TT"
    curve.timeref = "LOCAL"
    curve.frac_exp = np.array([1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 0.8, 1.0])
    state.add_lightcurve_data("windows", curve)
    return dict(
        name="windows", expected_result_id=state.get_lightcurve_identity("windows")
    )


def rows(data):
    return [[item["start"], item["stop"]] for item in data["intervals"]]


@pytest.mark.parametrize("quantity,factor", [("counts", 1), ("rate", 2)])
def test_condition_thresholds_and_gaps(quantity, factor):
    state = StateManager()
    args = install(state)
    settings = Condition(
        **args, quantity=quantity, minimum=2 * factor, maximum=5 * factor
    )
    data = condition_intervals(state, settings)
    assert rows(data) == [[0, 1], [2, 3], [4, 4.5], [5, 5.5]]
    assert data["total_exposure_s"] == 3
    assert (
        data["metadata"]["condition"]["expected_result_id"]
        == args["expected_result_id"]
    )
    assert float(data["metadata"]["mjdref"]) == 59001.125
    assert data["metadata"]["timesys"] == "TT"
    assert any("incomplete exposure" in w for w in data["warnings"])
    assert state.get_lightcurve_data("windows").frac_exp[-2] == 0.8


def test_conditional_trim_then_minimum_duration():
    state = StateManager()
    args = install(state)
    data = condition_intervals(
        state,
        Condition(
            **args,
            quantity="counts",
            maximum=5,
            trim_start_s=0.125,
            trim_stop_s=0.25,
            min_duration_s=0.625,
        ),
    )
    assert rows(data) == [[0.125, 0.75], [2.125, 2.75]]
    assert data["total_exposure_s"] == 1.25
    assert any("Removed 2" in w for w in data["warnings"])


def test_invalid_exposure_and_replaced_curve():
    state = StateManager()
    request = Condition(**install(state), quantity="counts", minimum=0)
    state.get_lightcurve_data("windows").frac_exp[-1] = -1
    with pytest.raises(ValueError, match="exposure"):
        condition_intervals(state, request)
    install(state)
    with pytest.raises(ValueError, match="no longer"):
        condition_intervals(state, request)


def test_interval_filter_precision_and_gaps():
    settings = dict(gtis=[[0, 0.25], [2, 3], [5, 6]], time_reference="relative_seconds")
    data = filter_intervals(
        IntervalFilter(**settings, trim_start_s=0.25, trim_stop_s=0.125)
    )
    assert rows(data) == [[2.25, 2.875], [5.25, 5.875]]
    assert data["time_reference"] == "relative_seconds"
    with pytest.raises(ValueError, match="precision"):
        filter_intervals(IntervalFilter(**settings, trim_start_s=1e-30))
    with pytest.raises(ValueError, match="No intervals"):
        filter_intervals(IntervalFilter(**settings, min_duration_s=3))


@pytest.mark.asyncio
async def test_condition_routes():
    app = _route_app()
    args = dict(**install(app.state.state_manager), quantity="counts")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        for addition in [
            {},
            {"minimum": True},
            {"minimum": 5, "maximum": 5},
            {"maximum": 5, "trim_stop_s": -1},
        ]:
            response = await client.post(
                "/api/utilities/gti/condition", json={**args, **addition}
            )
            assert response.status_code == 422
        no_match = await client.post(
            "/api/utilities/gti/condition", json={**args, "minimum": 100}
        )
        assert "No fully exposed" in no_match.json()["message"]
        response = await client.post(
            "/api/utilities/gti/condition", json={**args, "minimum": 5}
        )
        assert rows(response.json()["data"]) == [[1, 1.5]]
        filtered = await client.post(
            "/api/utilities/gti/filter",
            json={
                "gtis": [[1, 1.5]],
                "time_reference": "absolute_mission_time",
                "trim_stop_s": 0.25,
            },
        )
        assert rows(filtered.json()["data"]) == [[1, 1.25]]
