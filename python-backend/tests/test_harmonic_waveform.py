"""Measured RXTE phase, rate, Poisson covariance and storage checks."""

from astropy.table import Table
import numpy as np
import pytest

from services.harmonic_waveform import WaveformRequest, WaveformService
from services.state_manager import StateManager
from tests.check_rxte_waveform import compare, independent
from tests.mission_rxte import load_observation, partial_first_bin, reference_events
from tests.mission_session import grant, grant_session as grant_session
from tests.test_process_jobs import _client, _wait, worker_application


def request(state, k=8):
    return WaveformRequest(
        name="m82_lc",
        expected_result_id=state.get_lightcurve_identity("m82_lc"),
        fundamental_bin=k,
        output_name="m82_wave",
    )


def export_wave(root):
    from services.io_utility_service import IOUtilityService
    from services.lightcurve_service import LightcurveService
    from services.project_service import ProjectService

    state = StateManager()
    load_observation(state)
    result = LightcurveService(state).create_lightcurve_from_event_list(
        "m82", 0.125, "m82_lc", expected_dataset_id=state.get_event_identity("m82")
    )
    assert result["success"], result["message"]
    service = WaveformService(state)
    fit = service.run(request(state))
    assert fit["success"], fit["message"]
    assert not service.run(request(state))["success"]
    record = state.get_analysis_result("m82_wave")
    project = root / "wave.srproj"
    saved = ProjectService(state).save(str(project), grant(project, "write"), {})
    assert saved["success"], saved["message"]
    target = StateManager()
    opened = ProjectService(target).reopen(str(project), grant(project, "read"))
    assert opened["success"], opened["message"]
    assert target.get_analysis_result("m82_wave") == record
    table = root / "wave.ecsv"
    exported = IOUtilityService(target).export_object(
        "analysis_result",
        "m82_wave",
        "ecsv",
        str(table),
        grant(table, "write"),
        expected_result_id=record["provenance"]["result_id"],
    )
    assert exported["success"], exported["message"]
    compare(record, Table.read(table, format="ascii.ecsv"))


def test_rxte_waveform_export(tmp_path, grant_session):
    grant_session.submit(export_wave, tmp_path).result()


@pytest.mark.parametrize("n,k", [(31, 7), (64, 9), (792, 8)])
def test_two_harmonics(n, k):
    curve = reference_events().to_lc(dt=0.125)[:n]
    state = StateManager()
    state.add_lightcurve_data("m82_lc", curve)
    result = WaveformService(state).run(request(state, k))
    assert result["success"], result["message"]
    independent(result["data"], curve.counts, curve.dt)
    assert np.isclose(np.mean(result["data"]["rate"]), curve.counts.mean() / curve.dt)


@pytest.mark.parametrize(
    "case,reason",
    [
        ("gap", "continuous"),
        ("partial", "exposed"),
        ("nyquist", "Nyquist"),
        ("empty", "photons"),
    ],
)
def test_refuse_unusable_input(case, reason):
    curve = (
        partial_first_bin() if case == "partial" else reference_events().to_lc(dt=0.125)
    )
    if case == "gap":
        curve.gti = np.array([curve[:128].gti[0], curve[256:].gti[0]])
    if case == "empty":
        curve = reference_events().to_lc(dt=1 / 256)[:32]
        assert not curve.counts.any()
    state = StateManager()
    state.add_lightcurve_data("m82_lc", curve)
    result = WaveformService(state).run(request(state, 198 if case == "nyquist" else 1))
    assert not result["success"] and reason in result["message"], result
    assert not state.list_analysis_result_names()


@pytest.fixture
def app():
    yield from worker_application(StateManager())


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["complete", "cancel", "change_gti"])
async def test_worker(app, action):
    state = app.state.state_manager
    curve = reference_events().to_lc(dt=0.125)
    state.add_lightcurve_data("m82_lc", curve)
    body = request(state).model_dump()
    body["background"] = True
    async with await _client(app) as client:
        if action == "change_gti":
            with state._lock:
                response = WaveformService(state).run(
                    WaveformRequest(**body), app.state.job_manager
                )
                curve.gti[0, 1] = curve.time[320] - curve.dt / 2
        else:
            response = (
                await client.post("/api/lightcurve/harmonic-waveform", json=body)
            ).json()
        assert response["success"], response
        job_id = response["data"]["job_id"]
        if action == "cancel":
            assert (await client.post(f"/api/jobs/{job_id}/cancel")).json()["success"]
        job = await _wait(client, job_id, timeout=240)
        if action != "complete":
            assert job["status"] == ("cancelled" if action == "cancel" else "failed"), (
                job
            )
            if action == "change_gti":
                assert "changed" in job["error"]
            assert not state.list_analysis_result_names()
            return
        assert job["status"] == "completed", job
        result = (await client.get(f"/api/jobs/{job_id}/result")).json()
        record = state.get_analysis_result("m82_wave")
        assert result["stored_result"]["result_id"] == record["provenance"]["result_id"]
        independent(record, curve.counts, curve.dt)


def export_formats(root):
    import json
    from astropy.io import fits
    from astropy import units as u
    from services.io_utility_service import IOUtilityService

    state = StateManager()
    state.add_lightcurve_data("m82_lc", reference_events().to_lc(dt=0.125))
    fit = WaveformService(state).run(request(state))
    assert fit["success"], fit["message"]
    record = state.get_analysis_result("m82_wave")
    for fmt in ("csv", "json", "fits"):
        dest = root / f"wave.{fmt}"
        response = IOUtilityService(state).export_object(
            "analysis_result",
            "m82_wave",
            fmt,
            str(dest),
            grant(dest, "write"),
            expected_result_id=record["provenance"]["result_id"],
        )
        assert response["success"] and response["data"]["verified"], response
        if fmt == "json":
            exported = json.loads(dest.read_text())
            assert exported["metadata"]["provenance"] == record["provenance"]
            assert exported["column_units"] == record["metadata"]["units"]
            columns = exported["columns"]
        elif fmt == "csv":
            columns = Table.read(dest, format="ascii.csv")
        else:
            with fits.open(dest, checksum=True, memmap=False) as hdus:
                assert hdus["DATA"].verify_checksum() == 1
                assert u.Unit(hdus["DATA"].columns["phase"].unit, format="fits") == u.rad
                for field in ("rate", "rate_err"):
                    assert u.Unit(hdus["DATA"].columns[field].unit, format="fits") == u.ct / u.s
                columns = hdus["DATA"].data.copy()
        for field in ("phase", "rate", "rate_err"):
            np.testing.assert_array_equal(columns[field], record[field])


def test_table_formats(tmp_path, grant_session):
    grant_session.submit(export_formats, tmp_path).result()
