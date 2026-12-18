"""Common time windows, complex cells, gaps and ordered clock identities."""

import numpy as np
import pytest

from services.curve_pairs import CurvePairRequest, CurvePairService
from services.state_manager import StateManager
from tests.test_curve_pairs import install
from tests.test_process_jobs import _client, _wait, app as app


@pytest.mark.parametrize("norm", ["none", "leahy", "frac", "abs"])
def test_dynamic_cells_and_mean(norm):
    state = StateManager()
    args, first, second = install(state)
    for name, mission in (("soft", "NICER"), ("hard", "NuSTAR")):
        curve = state.get_lightcurve_data(name)
        curve.mission = mission
        curve.timesys = "TDB"
        curve.timeref = "SOLARSYSTEM"
        curve.ephem = "DE440"
    params = dict(**args, segment_size=2, norm=norm)
    service = CurvePairService(state)
    response = service.run(
        CurvePairRequest(
            **params, operation="dynamical_cross_spectrum", output_name="dynamic"
        )
    )
    assert response["success"], response
    data = response["data"]
    np.testing.assert_array_equal(data["time"], np.repeat([2, 4, 6, 13, 15, 17, 19], 7))
    np.testing.assert_array_equal(data["freq"], np.tile(np.arange(1, 8) / 2, 7))
    assert data["dropped_tail_bins"] == 8
    assert data["empty_segments"] == 0
    assert any("clock calibration" in w for w in data["warnings"])
    provenance = state.get_analysis_result("dynamic")["provenance"]
    inputs = provenance["input_source"]["inputs"]
    assert [row["timing"]["mission"] for row in inputs] == ["NICER", "NuSTAR"]
    assert all(row["timing"]["ephem"] == "DE440" for row in inputs)
    x, y = [a[np.r_[8:56, 96:160]].reshape(-1, 16) for a in (first, second)]
    counts = np.sqrt(x.sum(axis=1).mean() * y.sum(axis=1).mean())
    scale = {"none": 1, "leahy": 2 / counts, "frac": 4 / counts**2, "abs": 1}[norm]
    transform = np.exp(-2j * np.pi * np.arange(16)[:, None] * np.arange(1, 8) / 16)
    expected = (x @ transform).conj() * (y @ transform) * scale
    cells = (np.array(data["power_real"]) + 1j * np.array(data["power_imag"])).reshape(
        7, 7
    )
    np.testing.assert_allclose(cells, expected, rtol=1e-11, atol=1e-10)
    np.testing.assert_allclose(
        np.exp(1j * np.array(data["phase"])),
        np.exp(1j * np.angle(expected.ravel())),
        atol=1e-11,
    )
    average = service.run(
        CurvePairRequest(
            **params, operation="averaged_cross_spectrum", output_name="average"
        )
    )
    assert average["success"], average
    np.testing.assert_allclose(
        cells.mean(axis=0),
        state.get_spectrum_data("average").power,
        rtol=1e-12,
        atol=1e-12,
    )


def test_empty_segment_does_not_shift_odd_grid():
    state = StateManager()
    args, _, _ = install(state)
    curve = state.get_lightcurve_data("soft")
    curve.counts[8:23] = 0
    curve.counts[23:38] = 2
    request = CurvePairRequest(
        **args, segment_size=15 / 8, operation="dynamical_cross_spectrum"
    )
    result = CurvePairService(state).run(request)
    assert result["success"], result
    data = result["data"]
    assert data["empty_segments"] == 1
    assert data["n_freq"] == 7
    assert data["time"][0] == 23 / 8 + 15 / 16
    assert data["phase"][:7] == [None] * 7
    assert state.get_analysis_result() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["complete", "cancel", "replace"])
async def test_dynamic_worker(app, action):
    state = app.state.state_manager
    args, _, _ = install(state)
    request = CurvePairRequest(
        **args,
        segment_size=2,
        operation="dynamical_cross_spectrum",
        background=True,
        output_name="map",
    )
    async with await _client(app) as client:
        if action == "replace":
            with state._lock:
                response = CurvePairService(state).run(request, app.state.job_manager)
                install(state)
        else:
            response = (
                await client.post(
                    "/api/spectrum/lightcurve-pair", json=request.model_dump()
                )
            ).json()
        assert response["success"], response
        job_id = response["data"]["job_id"]
        if action == "cancel":
            assert (await client.post(f"/api/jobs/{job_id}/cancel")).json()["success"]
        job = await _wait(client, job_id)
        if action == "complete":
            assert job["status"] == "completed", job
            assert state.get_analysis_result("map")["n_segments"] == 7
        else:
            assert job["status"] == ("cancelled" if action == "cancel" else "failed")
            assert state.get_analysis_result("map") is None
