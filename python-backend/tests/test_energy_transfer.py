"""Exercise multi-channel prediction with the full-band RXTE M82 driver."""

import numpy as np
import pytest
from astropy.table import Table

from services.state_manager import StateManager
from tests.mission_rxte import reference_events
from tests.mission_session import grant, grant_session as grant_session
from tests.test_process_jobs import _client, _wait, worker_application


ENDPOINT = "/api/lightcurve/energy-transfer"


def observation():
    source = reference_events().to_lc(dt=0.125)
    state = StateManager()
    state.add_lightcurve_data("m82", source)
    return state


def settings(state):
    return dict(
        name="m82",
        expected_result_id=state.get_lightcurve_identity("m82"),
        energy_start=2.0, energy_step=2.0,
        channels=[
            dict(delay_bins=0, width_bins=1, intensity=1.0),
            dict(delay_bins=80, width_bins=40, intensity=0.1),
        ],
        output_name="channels",
    )


@pytest.fixture
def app():
    yield from worker_application(observation())


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["complete", "cancel", "change"])
async def test_worker(app, action):
    state = app.state.state_manager
    body = dict(**settings(state), background=True)
    async with await _client(app) as client:
        if action == "complete":
            # Importing Stingray's posterior module enables NumPy underflow
            # warnings in the application process, but a new worker starts
            # with the default policy. Exercise that difference explicitly.
            with np.errstate(under="warn"):
                direct = (await client.post(
                    ENDPOINT, json={**body, "background": False, "output_name": "direct"},
                )).json()
            assert direct["success"], direct["message"]
        if action == "change":
            from services.energy_transfer import EnergyTransferRequest, EnergyTransferService

            with state._lock:
                response = EnergyTransferService(state).run(
                    EnergyTransferRequest(**body), app.state.job_manager
                )
                source = state.get_lightcurve_data("m82")
                source.gti[0, 1] = source.time[353] - source.dt / 2
        else:
            submitted = await client.post(ENDPOINT, json=body)
            assert submitted.status_code == 200, submitted.text
            response = submitted.json()
        assert response["success"], response
        job_id = response["data"]["job_id"]
        if action == "cancel":
            assert (await client.post(f"/api/jobs/{job_id}/cancel")).json()["success"]
        job = await _wait(client, job_id, timeout=240)
        if action != "complete":
            assert job["status"] == ("cancelled" if action == "cancel" else "failed"), job
            if action == "change":
                assert "changed" in job["error"]
            assert state.list_analysis_result_names() == []
            return
        assert job["status"] == "completed", job
        result = (await client.get(f"/api/jobs/{job_id}/result")).json()
        assert result["data"] == direct["data"]
        assert "underflow encountered in nextafter" not in direct["data"]["warnings"]
        record = state.get_analysis_result("channels")
        assert result["stored_result"]["result_id"] == record["provenance"]["result_id"]
        assert result["data"]["prediction"] == record["prediction"]
        assert len(record["prediction"]) == 1584
        np.testing.assert_array_equal(
            record["prediction"][:792], state.get_lightcurve_data("m82").counts
        )


def _round_trip(root):
    from services.energy_transfer import EnergyTransferRequest, EnergyTransferService
    from services.io_utility_service import IOUtilityService
    from services.project_service import ProjectService
    from tests.check_rxte_transfer import compare

    state = observation()
    request = EnergyTransferRequest(**settings(state))
    service = EnergyTransferService(state)
    result = service.run(request)
    assert result["success"], result["message"]
    assert not service.run(request)["success"]
    record = state.get_analysis_result("channels")
    archive = root / "transfer.srproj"
    saved = ProjectService(state).save(str(archive), grant(archive, "write"), {})
    assert saved["success"], saved["message"]
    restored = StateManager()
    reopened = ProjectService(restored).reopen(str(archive), grant(archive, "read"))
    assert reopened["success"], reopened["message"]
    assert restored.get_analysis_result("channels") == record
    path = root / "channels.ecsv"
    exported = IOUtilityService(restored).export_object(
        "analysis_result", "channels", "ecsv", str(path), grant(path, "write"),
        expected_result_id=record["provenance"]["result_id"],
    )
    assert exported["success"], exported["message"]
    compare(restored.get_lightcurve_data("m82"), record, Table.read(path, format="ascii.ecsv"))


def test_project_export(tmp_path, grant_session):
    grant_session.submit(_round_trip, tmp_path).result()


@pytest.mark.parametrize("problem", ["gap", "mask", "range", "width", "channels"])
def test_invalid_observation_or_settings(problem):
    from services.energy_transfer import EnergyTransferRequest, EnergyTransferService

    state = observation()
    curve = state.get_lightcurve_data("m82")
    args = settings(state)
    if problem == "gap":
        curve.gti = np.array([curve[:353].gti[0], curve[391:].gti[0]])
    elif problem == "mask":
        curve.counts = np.ma.array(curve.counts, mask=curve.counts == curve.counts.max())
    elif problem == "range":
        args["channels"][1]["delay_bins"] = len(curve.time)
    else:
        if problem == "width":
            args["channels"][0]["width_bins"] = 0
        else:
            args["channels"].pop()
        with pytest.raises(ValueError):
            EnergyTransferRequest(**args)
        return
    result = EnergyTransferService(state).run(EnergyTransferRequest(**args))
    assert not result["success"] and state.list_analysis_result_names() == []


def test_square_transfer_includes_the_last_measured_channel():
    from stingray.simulator.transfer import TransferFunction

    from services.energy_transfer import EnergyTransferRequest, EnergyTransferService

    state = observation()
    original = state.get_lightcurve_data("m82")
    # The first two measured bins contain no events. Test the refusal,
    # then use the brightest observed bin and its neighbour.
    state.add_lightcurve_data("m82", original[:2])
    args = settings(state)
    args["channels"][1].update(delay_bins=1, width_bins=1)
    refused = EnergyTransferService(state).run(EnergyTransferRequest(**args))
    assert not refused["success"] and "detected counts" in refused["message"]
    assert not state.list_analysis_result_names()
    state.add_lightcurve_data("m82", original[9:11])
    args["expected_result_id"] = state.get_lightcurve_identity("m82")
    result = EnergyTransferService(state).run(EnergyTransferRequest(**args))
    assert result["success"], result["message"]
    data = result["data"]
    transfer = TransferFunction(np.reshape(data["weight"], (2, 2)), dt=0.125)
    transfer.time_response(0, 2)
    np.testing.assert_array_equal(transfer.time, [0.5, 0.05])
    np.testing.assert_array_equal(data["time_response"], np.tile(transfer.time, 2))
    assert data["prediction"][2] is None
    assert data["prediction"][3] == pytest.approx(original.counts[9] * 0.1)
