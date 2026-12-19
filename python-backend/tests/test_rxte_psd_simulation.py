"""Exercise the actual simulator against single and averaged RXTE PSDs."""

from io import StringIO
import json

from astropy.table import Table
import numpy as np
import pytest

from services.ecsv_header import EcsvTextWriter
from services.io_utility_service import _export_table_for_object
from services.project_service import decode, encode
from tests.check_rxte_psd_simulation import compare
from tests.test_process_jobs import _client, _wait, worker_application
from tests.mission_rxte import reference_events
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from services.modeling_service import ModelingService
from models.modeling import PsdFitRequest


def prepare(state, averaged=False, name="m82_psd"):
    if not state.has_lightcurve_data("m82"):
        state.add_lightcurve_data("m82", reference_events().to_lc(dt=0.125))
    service = SpectrumService(state)
    settings = dict(lightcurve_name="m82", dt=0.125, norm="leahy", output_name=name)
    result = (
        service.create_averaged_power_spectrum(segment_size=8.0, **settings)
        if averaged else service.create_power_spectrum(**settings)
    )
    assert result["success"], result["message"]
    return dict(name=name, expected_result_id=result["data"]["result_id"])


def fit(state, parent):
    request = PsdFitRequest(
        **parent, model="constant", output_name="m82_fit",
        min_freq=0.5, max_freq=3.0, background=False,
        parameters={"noise": dict(value=2., lower=0.001, upper=100.)},
    )
    result = ModelingService(state).fit(request)
    assert result["success"], result["message"]
    return dict(fit_name=request.output_name, expected_fit_id=result["data"]["result_id"])


ENDPOINT = "/api/simulator/psd"


@pytest.fixture
def app():
    yield from worker_application(StateManager())


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["fit", "measured", "power_law"])
async def test_m82_simulation(app, mode):
    state = app.state.state_manager
    parent = prepare(state, averaged=mode == "fit")
    body = dict(**parent, mode=mode, seed=1909, rms=0.4, output_name="m82_tk")
    if mode == "fit":
        body.update(fit(state, parent))
    if mode == "power_law":
        body.update(index=1.)
    async with await _client(app) as client:
        response = await client.post(ENDPOINT, json=body)
        assert response.status_code == 200 and response.json()["success"], response.text
        job = await _wait(client, response.json()["data"]["job_id"])
        assert job["status"] == "completed", job
        assert job["display_name"] == "Timmer-Koenig simulation"
        outcome = (await client.get(f"/api/jobs/{job['id']}/result")).json()
        assert outcome["success"], outcome["message"]
        record = state.get_analysis_result("m82_tk")
        assert record["provenance"]["result_id"] == outcome["stored_result"]["result_id"]
        np.testing.assert_array_equal(record["counts"], outcome["data"]["counts"])
        assert not (await client.post(ENDPOINT, json=body)).json()["success"]
        assert state.get_analysis_result("m82_tk") is record
    restored = decode(json.loads(json.dumps(encode(record), allow_nan=False)))
    assert restored == record
    table = _export_table_for_object(restored, "analysis_result")
    stream = StringIO()
    table.write(EcsvTextWriter(stream), format="ascii.ecsv")
    compare(
        state.get_spectrum_data(parent["name"]), state.get_analysis_result("m82_fit"),
        restored, Table.read(stream.getvalue(), format="ascii.ecsv"),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["cancel", "bins", "fit"])
async def test_protect_psd_draw(app, action):
    from services.psd_simulation import PsdSimulationRequest, PsdSimulationService

    state = app.state.state_manager
    parent = prepare(state, averaged=True)
    identity = fit(state, parent)
    request = PsdSimulationRequest(
        **parent, **identity, mode="fit", seed=1909, rms=.4, output_name="candidate",
    )
    async with await _client(app) as client:
        with state._lock:
            submitted = PsdSimulationService(state).submit(request, app.state.job_manager)
            assert submitted["success"], submitted["message"]
            job_id = submitted["data"]["job_id"]
            if action == "bins":
                # Replace a bin outside the fit range with another measured
                # ordinate, leaving the ID and every fitted bin untouched.
                spectrum = state.get_spectrum_data(parent["name"])
                spectrum.power[0] = spectrum.power[1]
            elif action == "fit":
                state.remove_analysis_result(identity["fit_name"])
        if action == "cancel":
            assert (await client.post(f"/api/jobs/{job_id}/cancel")).json()["success"]
        job = await _wait(client, job_id)
        assert job["status"] == ("cancelled" if action == "cancel" else "failed"), job
        assert state.get_analysis_result("candidate") is None


@pytest.mark.asyncio
async def test_refuse_mismatched_fits_and_invalid_settings(app):
    state = app.state.state_manager
    single = prepare(state)
    averaged = prepare(state, averaged=True, name="averaged")
    body = dict(**single, **fit(state, averaged), seed=1909, mode="fit", rms=.4, output_name="wrong")
    async with await _client(app) as client:
        rejected = (await client.post(ENDPOINT, json=body)).json()
        assert not rejected["success"] and "exact ungrouped" in rejected["message"]
        for extra in (dict(seed=-1), dict(rms=0.), dict(mode="measured"), dict(expected_fit_id=None)):
            assert (await client.post(ENDPOINT, json={**body, **extra})).status_code == 422
        assert state.get_analysis_result("wrong") is None
