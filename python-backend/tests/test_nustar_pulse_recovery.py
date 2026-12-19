"""Local-clock NuSTAR conditional pulse injection on real magnetar arrivals."""

from decimal import Decimal

from astropy import units as u
from astropy.table import Table
import numpy as np
from scipy.special import ndtri
from stingray.pulse.pulsar import pulse_phase, z_n_events

from services.io_utility_service import IOUtilityService
from services.project_service import ProjectService
from services.state_manager import StateManager
from tests.mission_nustar import FREQUENCY, SELECTED, magnetar_events, observation_path
from tests.mission_session import grant, grant_session as grant_session, run_async
from tests.test_process_jobs import _client, _wait, worker_application


def _scores(times, grid):
    direct = np.asarray([z_n_events(pulse_phase(times, float(freq)), 1) for freq in grid])
    # Independent complex phasor sum, including the actual gaps.  On this
    # local-clock grid phases extend over thousands of cycles, so permit
    # the extra absolute rounding from unreduced complex exponentials.
    phasors = np.exp(2j * np.pi * np.outer(grid, times)).sum(axis=1)
    independent = 2 * abs(phasors)**2 / times.size
    np.testing.assert_allclose(direct, independent, rtol=0, atol=1e-8)
    return direct


def _compare(record, events, table, request):
    origin = np.longdouble(events.gti[0, 0])
    times = (np.sort(events.time) - origin).astype(float)
    assert len(times) == record["selected_photons"] == SELECTED["A"]
    assert Decimal(record["reference_time"]) == Decimal.from_float(float(origin))
    assert record["trials"] == record["usable"] == request["trials"]
    grid = request["frequency"] + np.arange(-8, 9) * request["step_hz"]
    np.testing.assert_array_equal(record["frequency"], grid)
    np.testing.assert_array_equal(record["observed"], _scores(times, grid))
    amplitude = request["amplitude"]
    threshold = (
        1 + amplitude * np.cos(2 * np.pi * (request["frequency"] * times - request["peak_phase"]))
    ) / (1 + amplitude)
    inject, control = [
        np.random.Generator(np.random.PCG64(np.random.SeedSequence(request["seed"], spawn_key=(i,))))
        for i in range(2)
    ]
    retained = []
    scores = {"injected": [], "control": []}
    for _ in range(request["trials"]):
        uniform = inject.random(times.size)
        assert np.min(np.abs(uniform - threshold)) > 1e-10
        selected = times[uniform < threshold]
        retained.append(len(selected))
        paired = np.sort(control.choice(times, size=len(selected), replace=False))
        scores["injected"].append(_scores(selected, grid))
        scores["control"].append(_scores(paired, grid))
    np.testing.assert_array_equal(record["retained"], retained)
    assert table.meta["retained"] == retained
    assert table.meta["provenance"] == record["provenance"]
    assert table["frequency"].unit == u.Hz
    assert any("barycentric" in warning for warning in record["warnings"])
    assert any("TIMESYS differs" in warning for warning in record["warnings"])
    for arm, values in scores.items():
        values = np.asarray(values)
        n = len(values)
        peak = values == values.max(axis=1, keepdims=True)
        unique = peak.sum(axis=1) == 1
        histogram = peak[unique].sum(axis=0)
        np.testing.assert_array_equal(record[arm + "_peaks"], histogram)
        assert record[arm + "_ties"] == np.count_nonzero(~unique)
        np.testing.assert_array_equal(record[arm + "_mean"], values.mean(axis=0))
        np.testing.assert_allclose(record[arm + "_sd"], values.std(axis=0, ddof=1), rtol=1e-14)
        fraction = histogram[8] / n
        z = ndtri(.975)
        half = z * np.sqrt(fraction * (1 - fraction) / n + z**2 / (4 * n**2))
        interval = (fraction + z**2 / (2 * n) + np.array([-half, half])) / (1 + z**2 / n)
        assert record[arm + "_fraction"] == fraction
        np.testing.assert_allclose(
            [record[arm + "_low"], record[arm + "_high"]], interval, rtol=0, atol=1e-14
        )
        print(arm, "fraction", fraction, "interval", interval, "central mean", values.mean(axis=0)[8])
    for column in (
        "frequency", "observed", "injected_mean", "injected_sd", "injected_peaks",
        "control_mean", "control_sd", "control_peaks",
    ):
        np.testing.assert_array_equal(table[column], record[column])
    print("counts", min(retained), max(retained), "span", times[-1] - times[0])


async def _workflow(directory):
    events = magnetar_events("A")
    state = StateManager()
    state.add_event_data("nustar_magnetar", events)
    identity = state.get_event_identity("nustar_magnetar")
    request = {
        "event_list_name": "nustar_magnetar", "expected_event_list_id": identity,
        "frequency": float(FREQUENCY),
        "step_hz": float(.5 / (events.gti[-1, 1] - events.gti[0, 0])),
        "half_steps": 8, "amplitude": .5, "peak_phase": .125,
        "trials": 16, "seed": 1909, "output_name": "nustar_recovery",
    }
    original_times = events.time.copy()
    for app in worker_application(state):
        async with await _client(app) as client:
            response = await client.post("/api/simulator/pulse-recovery", json=request)
            assert response.status_code == 200 and response.json()["success"], response.text
            job = await _wait(client, response.json()["data"]["job_id"])
            assert job["status"] == "completed", job
            outcome = (await client.get(f"/api/jobs/{job['id']}/result")).json()
            assert outcome["success"], outcome["message"]
            record = state.get_analysis_result("nustar_recovery")
            result_id = record["provenance"]["result_id"]
            assert outcome["stored_result"]["result_id"] == result_id
            assert record["provenance"]["input_source"]["dataset_id"] == identity
            assert not (await client.post("/api/simulator/pulse-recovery", json=request)).json()["success"]
            assert state.get_analysis_result("nustar_recovery") is record

    np.testing.assert_array_equal(events.time, original_times)
    assert (events.timesys.upper(), events.timeref.upper()) == ("TT", "LOCAL")
    archive = directory / "magnetar-recovery.srproj"
    saved = ProjectService(state).save(str(archive), grant(archive, "write"), {})
    assert saved["success"], saved
    restored = StateManager()
    reopened = ProjectService(restored).reopen(str(archive), grant(archive, "read"))
    assert reopened["success"], reopened
    assert restored.get_event_identity("nustar_magnetar") == identity
    original = restored.get_event_data("nustar_magnetar")
    np.testing.assert_array_equal(original.time, events.time)
    np.testing.assert_array_equal(original.gti, events.gti)
    assert (original.timesys, original.timeref) == (events.timesys, events.timeref)
    restored_record = restored.get_analysis_result("nustar_recovery")
    assert restored_record == record
    destination = directory / "nustar_recovery.ecsv"
    exported = IOUtilityService(restored).export_object(
        "analysis_result", "nustar_recovery", "ecsv", str(destination),
        grant(destination, "write"), expected_result_id=result_id,
    )
    assert exported["success"], exported
    _compare(restored_record, events, Table.read(destination, format="ascii.ecsv"), request)


def test_nustar_pulse_injection_recovery_on_local_clock(tmp_path, grant_session):
    observation_path("A")  # report an explicit skip if the optional mission data is absent
    grant_session.submit(run_async, _workflow, tmp_path).result(timeout=180)
