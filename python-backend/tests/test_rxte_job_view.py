"""Record public summaries from real load jobs with python -m tests.test_rxte_job_view."""

import json
from pathlib import Path
from contextlib import redirect_stdout
import sys

import numpy as np
import stingray

from services.data_service import DataService
from services.job_manager import JobManager
from services.state_manager import StateManager
from tests.mission_rxte import OBSERVATION, SHA256, reference_events
from tests.mission_session import _start_session, grant, grant_session as grant_session
from tests.test_mission_batch import _wait_for_load


def capture():
    direct = reference_events()
    state = StateManager()
    service = DataService(state)
    manager = JobManager(state, service, max_workers=1)
    jobs = {}

    def source(name):
        return dict(
            name=name, file_path=str(OBSERVATION), file_grant=grant(OBSERVATION, "read")
        )

    try:
        for name, options, times in [
            ("m82", {}, direct.time),
            (
                "close",
                dict(
                    use_partial_loading=True,
                    partial_mode="event_count",
                    event_start_index=2,
                    event_count=2,
                ),
                direct.time[2:4],
            ),
        ]:
            job = manager.submit_load_job(**source(name), **options)
            _wait_for_load(job)
            assert job.status.value == "completed"
            np.testing.assert_array_equal(state.get_event_data(name).time, times)
            jobs[name] = job.to_dict()
        assert len(service.get_event_list_info("m82")["data"]["gti_warnings"]) == 2

        job = manager.submit_batch_load_job(
            [
                source("full"),
                dict(
                    source("past_end"),
                    use_partial_loading=True,
                    partial_mode="event_count",
                    event_start_index=len(direct.time),
                    event_count=1,
                ),
            ],
            use_same_settings=False,
        )
        _wait_for_load(job)
        assert job.status.value == "completed"
        assert state.get_event_data("past_end") is None
        np.testing.assert_array_equal(state.get_event_data("full").time, direct.time)
        jobs["batch"] = job.to_dict()
    finally:
        manager.shutdown()
    record = dict(observation_sha256=SHA256, stingray=stingray.__version__, jobs=jobs)
    verify(record, direct.time)
    return record


def verify(record, times):
    assert record["observation_sha256"] == SHA256
    jobs = record["jobs"]
    for job in jobs.values():
        assert job["completed_items"] == job["total_items"]
        assert job["status"] == "completed" and job["progress"] == 1
    for token in ("file_path", "grant", "url", "params", str(OBSERVATION)):
        assert token not in json.dumps(jobs)
    for name, selected in (("m82", times), ("close", times[2:4])):
        summary = jobs[name]["result"]
        assert summary["event_count"] == len(selected)
        assert summary["time_start"] == min(selected)
        assert summary["time_end"] == max(selected)
        assert "GTI validation reported warnings" in summary["warnings"]
    batch = jobs["batch"]["result"]
    assert (
        batch["total_files"] == 2
        and batch["success_count"] == batch["failure_count"] == 1
    )
    assert batch["successful"] == [{"name": "full"}]
    assert batch["failed"] == [
        dict(name="past_end", error="The selected file could not be loaded")
    ]


def test_public_mission_jobs(grant_session):
    grant_session.submit(capture).result()
    saved = Path(__file__).resolve().parents[2] / "src/test/rxteJobView.json"
    verify(json.loads(saved.read_bytes()), reference_events().time)


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        _start_session()
        result = capture()
    print(json.dumps(result, indent=2, allow_nan=False))
