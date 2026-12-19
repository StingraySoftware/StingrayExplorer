"""Exercise pulse injection by thinning genuine RXTE arrivals only."""

from io import StringIO
import json

from astropy.table import Table
import numpy as np
import pytest

from services.ecsv_header import EcsvTextWriter
from services.io_utility_service import _export_table_for_object
from services.project_service import decode, encode
from services.state_manager import StateManager
from tests.mission_rxte import load_observation
from tests.test_process_jobs import _client, _wait, worker_application


ENDPOINT = "/api/simulator/pulse-recovery"


@pytest.fixture
def app():
    state = StateManager()
    load_observation(state)
    yield from worker_application(state)


def request(state):
    return dict(
        event_list_name="m82", expected_event_list_id=state.get_event_identity("m82"),
        frequency=1.25, step_hz=.0025, half_steps=16, amplitude=.12, peak_phase=.125,
        trials=32, seed=1909, output_name="m82_recovery",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("amplitude", [.12, .25, .5])
async def test_m82_conditional_recovery(app, amplitude):
    state = app.state.state_manager
    body = dict(request(state), amplitude=amplitude)
    source = state.get_event_data("m82")
    before = source.time.copy()
    async with await _client(app) as client:
        response = await client.post(ENDPOINT, json=body)
        assert response.status_code == 200 and response.json()["success"], response.text
        job = await _wait(client, response.json()["data"]["job_id"])
        assert job["status"] == "completed", job
        outcome = (await client.get(f"/api/jobs/{job['id']}/result")).json()
        assert outcome["success"], outcome["message"]
        record = state.get_analysis_result(body["output_name"])
        assert record["provenance"]["result_id"] == outcome["stored_result"]["result_id"]
        np.testing.assert_array_equal(outcome["data"]["injected_mean"], record["injected_mean"])
        assert not (await client.post(ENDPOINT, json=body)).json()["success"]
        assert state.get_analysis_result(body["output_name"]) is record
    np.testing.assert_array_equal(source.time, before)
    restored = decode(json.loads(json.dumps(encode(record), allow_nan=False)))
    assert restored == record
    table = _export_table_for_object(restored, "analysis_result")
    stream = StringIO()
    table.write(EcsvTextWriter(stream), format="ascii.ecsv")
    from tests.check_rxte_pulse_recovery import compare
    compare(restored, Table.read(stream.getvalue(), format="ascii.ecsv"), amplitude)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["cancel", "mutate", "delete"])
async def test_protect_m82_recovery(app, action):
    from services.pulse_recovery import PulseRecoveryRequest, PulseRecoveryService

    state = app.state.state_manager
    settings = PulseRecoveryRequest(**request(state))
    async with await _client(app) as client:
        with state._lock:
            submitted = PulseRecoveryService(state).submit(settings, app.state.job_manager)
            assert submitted["success"], submitted["message"]
            if action == "mutate":
                events = state.get_event_data("m82")
                events.time[:] = events.time[::-1]
            elif action == "delete":
                assert state.remove_event_data("m82")
        job_id = submitted["data"]["job_id"]
        if action == "cancel":
            assert (await client.post(f"/api/jobs/{job_id}/cancel")).json()["success"]
        job = await _wait(client, job_id)
        assert job["status"] == ("cancelled" if action == "cancel" else "failed"), job
        assert state.get_analysis_result(settings.output_name) is None


@pytest.mark.asyncio
async def test_pulse_admission(app):
    from tests.mission_astrosat import crab_events

    state = app.state.state_manager
    body = request(state)
    async with await _client(app) as client:
        for bad in (dict(peak_phase=1.), dict(amplitude=-.1), dict(seed=-1),
                    dict(step_hz=1e-18), dict(step_hz=.25), dict(trials=1)):
            assert (await client.post(ENDPOINT, json=dict(body, **bad))).status_code == 422
        state.add_event_data("crab", crab_events())
        identity = state.get_event_identity("crab")
        for bad, issue in (
            (dict(event_list_name="crab", expected_event_list_id=identity), "explicit"),
            (dict(expected_event_list_id=identity), "identity"),
            (dict(half_steps=256, trials=256), "100 million"),
        ):
            response = (await client.post(ENDPOINT, json=dict(body, **bad))).json()
            assert not response["success"] and issue in response["message"], response
    assert state.get_analysis_result(body["output_name"]) is None


def test_zero_amplitude_matches_observation(app):
    from services.pulse_recovery import calculate

    state = app.state.state_manager
    body = dict(request(state), amplitude=0., trials=2)
    _, source = state.capture_pulsar_source("m82", body["expected_event_list_id"])
    data = calculate(dict(source=source, request=body))
    assert data["retained"] == [3415, 3415]
    assert data["observed"] == data["injected_mean"] == data["control_mean"]
    assert not any(data["injected_sd"]) and not any(data["control_sd"])
