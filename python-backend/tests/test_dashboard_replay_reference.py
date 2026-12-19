"""Dashboard replay validates physical units for original measured panels."""

from copy import deepcopy

from models.dashboard import DashboardReport, DashboardRun
from services.dashboard_replay import fingerprint, replay
from services.dashboard_service import DashboardService
from services.data_service import DataService
from services.job_manager import JobManager
from services.job_memory import JobMemoryBudget
from services.project_service import ProjectService
from services.state_manager import StateManager
from tests.mission_dashboard import CONFIG, observations
from tests.mission_session import grant, grant_session as grant_session
from tests.test_process_jobs import _wait_for_condition


def test_replay_checks_recorded_units_without_rejecting_older_missing_units(
    tmp_path, grant_session
):
    grant_session.submit(_run, tmp_path).result()


def _run(directory):
    state = StateManager()
    for name, events in observations().items():
        state.add_event_data(name, events)
    items = [
        {"name": name, "dataset_id": state.get_event_identity(name)}
        for name in state.list_event_names()
    ]
    request = DashboardRun(config=CONFIG, observations=items)
    manager = JobManager(
        state,
        DataService(state),
        max_workers=1,
        memory_budget=JobMemoryBudget(1, budget_bytes=1024**3),
    )
    try:
        submitted = DashboardService(state).submit(manager, request)
        assert submitted["success"], submitted
        job_id = submitted["data"]["job_id"]
        job = manager.get_job(job_id)
        _wait_for_condition(
            lambda: job.status.value in ("completed", "failed", "cancelled")
        )
        assert job.status.value == "completed", job.error
        report = manager.get_analysis_output(job_id)["response"]["data"]
        assert report["failures"] == 0
    finally:
        manager.shutdown()

    def run_report(filename, report):
        renderer = {
            "QuickLook dashboard": {
                "result": report,
                "resultIdentity": {
                    "resultId": report["result_id"],
                    "backendSessionId": state.session_id,
                    "backendGeneration": 1,
                    "completedAt": report["created_at"],
                },
                "resultInputs": request.model_dump(mode="json", exclude_none=True),
            }
        }
        archive = directory / filename
        saved = ProjectService(state).save(
            str(archive), grant(archive, "write"), renderer
        )
        assert saved["success"], saved
        return replay(archive, fingerprint(DashboardReport.model_validate(report)))

    power = report["observations"][0]["panels"]["power"]["data"]
    assert power["metadata"]["units"]["freq"] == "Hz"
    damaged = deepcopy(report)
    damaged["observations"][0]["panels"]["power"]["data"]["metadata"]["units"][
        "freq"
    ] = "mHz"
    try:
        run_report("damaged.srproj", damaged)
    except ValueError as exc:
        assert "changed units" in str(exc)
    else:
        raise AssertionError("Replay accepted different recorded frequency units")
    power["metadata"].pop("units")
    assert len(run_report("legacy.srproj", report)["observations"]) == 2
