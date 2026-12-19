"""Direct and independent checks of the delayed RXTE response prediction."""

import numpy as np
import pytest
from astropy import units as u
from astropy.table import Table
from stingray.simulator.simulator import Simulator

from services.curve_transforms import CurveTransformRequest, CurveTransformService
from services.state_manager import StateManager
from tests.mission_rxte import reference_events
from tests.mission_session import grant, grant_session as grant_session


def prepare(**options):
    source = reference_events().to_lc(dt=0.125)
    state = StateManager()
    state.add_lightcurve_data("m82", source)
    request = CurveTransformRequest(
        name="m82", expected_result_id=state.get_lightcurve_identity("m82"),
        method="impulse", output_name="echo",
        **{"delay_bins": 80, "width_bins": 40, "intensity": 0.1, **options},
    )
    return state, source, request


def check_response(source, result, runs, delay=80, width=40, height=0.1):
    dt = source.dt
    simulator = Simulator(dt=dt, N=len(source.time), mean=source.meancounts, rms=0)
    kernel = simulator.simple_ir(delay * dt, width * dt, height)
    times, counts, errors, gtis = [], [], [], []
    for region in runs:
        driver = source.counts[region]
        time = source.time[region]
        first = len(kernel) - 1
        direct = simulator.simulate(driver, kernel, "full")
        valid = direct.counts[first:len(driver)]
        indices = np.arange(first, len(driver))[:, None] - np.arange(delay, delay + width)
        expected = driver[indices].sum(axis=1) * height
        np.testing.assert_allclose(valid, expected, rtol=2e-13, atol=1e-12)
        variance = driver if source.err_dist == "poisson" else source.counts_err[region] ** 2
        times.extend(time[first:])
        counts.extend(expected)
        errors.extend(np.sqrt(variance[indices].sum(axis=1)) * height)
        gtis.append([time[first] - dt / 2, time[-1] + dt / 2])
    np.testing.assert_array_equal(result.time, times)
    np.testing.assert_array_equal(result.gti, gtis)
    np.testing.assert_allclose(result.counts, counts, rtol=2e-13, atol=1e-12)
    np.testing.assert_allclose(result.counts_err, errors, rtol=2e-13, atol=1e-12)
    assert result.dt == dt and result.err_dist == "gauss"
    for field in ("mjdref", "mission", "instr", "timesys", "timeref", "ephem"):
        assert getattr(result, field, None) == getattr(source, field, None)
    identity = result.result_identity
    assert identity["operation"] == "lightcurve_impulse"
    assert identity["parameters"]["delay_bins"] == delay
    assert identity["parameters"]["width_bins"] == width
    assert identity["parameters"]["intensity"] == height
    assert any("prediction" in message for message in identity["warnings"])


def _round_trip(root):
    from services.io_utility_service import IOUtilityService
    from services.project_service import ProjectService

    state, source, request = prepare()
    service = CurveTransformService(state)
    response = service.run(request)
    assert response["success"], response["message"]
    assert not service.run(request)["success"]
    product = state.get_lightcurve_data("echo")
    check_response(source, product, [slice(None)])
    assert product.result_identity["inputs"][0]["result_id"] == request.expected_result_id
    project = root / "m82.srproj"
    saved = ProjectService(state).save(str(project), grant(project, "write"), {})
    assert saved["success"], saved["message"]
    restored = StateManager()
    opened = ProjectService(restored).reopen(str(project), grant(project, "read"))
    assert opened["success"], opened["message"]
    curve = restored.get_lightcurve_data("echo")
    check_response(source, curve, [slice(None)])
    path = root / "echo.ecsv"
    exported = IOUtilityService(restored).export_object(
        "lightcurve", "echo", "ecsv", str(path), grant(path, "write"),
        expected_result_id=product.result_identity["result_id"],
    )
    assert exported["success"], exported["message"]
    table = Table.read(path, format="ascii.ecsv")
    assert table.meta["result_identity"] == product.result_identity
    for field, unit in (("time", u.s), ("counts", u.ct), ("counts_err", u.ct)):
        assert table[field].unit == unit
        np.testing.assert_array_equal(table[field], getattr(product, field))


def test_tutorial_response_and_export(grant_session, tmp_path):
    grant_session.submit(_round_trip, tmp_path).result()


@pytest.mark.parametrize("delay,width", [(0, 1), (80, 40)])
def test_no_gap_leakage(delay, width):
    state, source, request = prepare(delay_bins=delay, width_bins=width)
    source.gti = np.array([source[:353].gti[0], source[391:].gti[0]])
    source.counts_err = np.sqrt(source.counts)
    source.err_dist = "gauss"
    result = CurveTransformService(state).run(request)
    assert result["success"], result["message"]
    check_response(source, state.get_lightcurve_data("echo"),
                   [slice(0, 353), slice(391, None)], delay, width)


@pytest.mark.parametrize("issue", ["missing", "no_history", "stale", "partial"])
def test_unusable_driver(issue):
    from tests.mission_rxte import partial_first_bin

    state, source, request = prepare()
    if issue == "missing":
        source.counts = np.ma.array(source.counts, mask=source.counts == source.counts.max())
    elif issue == "no_history":
        request = request.model_copy(update={"delay_bins": len(source.time)})
    elif issue == "stale":
        state.add_lightcurve_data("m82", source[:353])
    else:
        state.add_lightcurve_data("m82", partial_first_bin(dt=0.125, bins=240))
        request = request.model_copy(update={"expected_result_id": state.get_lightcurve_identity("m82")})
    response = CurveTransformService(state).run(request)
    assert not response["success"]
    assert state.list_lightcurve_names() == ["m82"]


@pytest.fixture
def app():
    from tests.test_process_jobs import worker_application

    state, _, _ = prepare()
    yield from worker_application(state)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["complete", "cancel", "change_gti"])
async def test_response_job(app, action):
    from tests.test_process_jobs import _client, _wait

    state = app.state.state_manager
    source = state.get_lightcurve_data("m82")
    body = dict(
        name="m82", expected_result_id=state.get_lightcurve_identity("m82"),
        method="impulse", output_name="echo", delay_bins=80, width_bins=40,
        intensity=0.1, background=True,
    )
    async with await _client(app) as client:
        if action == "change_gti":
            with state._lock:
                response = CurveTransformService(state).run(
                    CurveTransformRequest(**body), app.state.job_manager
                )
                source.gti[0, 1] = source.time[353] - source.dt / 2
        else:
            response = (await client.post("/api/lightcurve/transform", json=body)).json()
        assert response["success"], response
        job_id = response["data"]["job_id"]
        if action == "cancel":
            assert (await client.post(f"/api/jobs/{job_id}/cancel")).json()["success"]
        job = await _wait(client, job_id, timeout=240)
        if action != "complete":
            assert job["status"] == ("cancelled" if action == "cancel" else "failed"), job
            if action == "change_gti":
                assert "changed" in job["error"]
            assert state.list_lightcurve_names() == ["m82"]
            return
        assert job["status"] == "completed", job
        result = (await client.get(f"/api/jobs/{job_id}/result")).json()
        assert result["data"]["result_id"] == state.get_lightcurve_identity("echo")
        check_response(source, state.get_lightcurve_data("echo"), [slice(None)])
