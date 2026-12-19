"""Capture real measured analysis job events for renderer reducer replays."""

import json
from pathlib import Path
import threading
from time import monotonic, sleep

import numpy as np
import stingray

from services.data_service import DataService
from services.job_manager import JobManager
from services.job_memory import JobMemoryBudget
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import SHA256, observed_window

CAPTURE = Path(__file__).parents[2] / "src/test/rxteJobLifecycle.json"


def _wait(condition):
    deadline = monotonic() + 30
    while not condition():
        assert monotonic() < deadline
        sleep(0.01)


def capture():
    events = observed_window()
    state = StateManager()
    state.add_event_data("m82", events)
    source_id = state.get_event_identity("m82")
    service = SpectrumService(state)
    budget = JobMemoryBudget(1, budget_bytes=1024**3)
    manager = JobManager(state, DataService(state), max_workers=1, memory_budget=budget)
    armed, preview, release = threading.Event(), threading.Event(), threading.Event()
    recorded = {}

    def observe(frame, event, result):
        if (
            event == "return" and armed.is_set()
            and frame.f_code.co_qualname == "JobManager._run_admitted_analysis_job.<locals>.on_partial"
        ):
            preview.set()
            assert release.wait(20)

    previous = threading.getprofile()
    threading.setprofile(observe)

    def submit(name, dt, segment):
        result = service.submit_dynamical_power_spectrum_job(
            manager, "m82", dt, segment, norm="frac", output_name=name,
            expected_dataset_id=source_id,
        )
        assert result["success"], result
        return manager.get_job(result["data"]["job_id"])

    def save(name, job, status):
        _wait(lambda: job.is_finished and job.id not in manager._futures)
        assert job.status.value == status, job.error
        with manager._update_queue.mutex:
            updates = [record for record in manager._update_queue.queue if record["job"]["id"] == job.id]
        recorded[name] = updates

    def verify_spectrum(name, dt, segment):
        product = state.get_spectrum_data(name)
        bins = int(64 / dt)
        n = int(segment / dt)
        rows = bins // n
        counts = np.histogram(events.time, np.arange(bins + 1, dtype=np.longdouble) * dt)[0].reshape(rows, n)
        transform = np.fft.rfft(counts, axis=1)[:, 1:-1]
        expected = 2 * dt * abs(transform)**2 / (n * counts.mean()**2)
        np.testing.assert_allclose(product.dyn_ps, expected.T, rtol=2e-13, atol=1e-13)
        np.testing.assert_array_equal(product.freq, np.arange(1, n // 2) / segment)
        np.testing.assert_array_equal(product.time, (np.arange(rows) + 0.5) * segment)
        assert product.result_identity["inputs"][0]["dataset_id"] == source_id

    try:
        for name, dt, segment in (("completed", 1/16, 1), ("completed_alt", 1/32, 2)):
            job = submit(name, dt, segment)
            save(name, job, "completed")
            verify_spectrum(name, dt, segment)
        for name, dt, segment in (("failed", 1/16, 512), ("failed_alt", 1, 0.5)):
            job = submit(name, dt, segment)
            save(name, job, "failed")
        armed.set()
        cancelled = submit("cancelled", 1/16, 1)
        assert preview.wait(20)
        assert cancelled.partial_count == 1 and manager.cancel_job(cancelled.id)
        release.set()
        armed.clear()
        save("cancelled", cancelled, "cancelled")
        deadline = monotonic() + 15
        held = budget.acquire_worker("qualification-reservation", budget.worker_budget_bytes, lambda: monotonic() >= deadline)
        assert held is not None
        try:
            pending = submit("cancelled_alt", 1/16, 1)
            _wait(lambda: manager.memory_status()["waiting_jobs"] == 1)
            assert manager.cancel_job(pending.id)
        finally:
            held()
        save("cancelled_alt", pending, "cancelled")
        assert set(state.list_spectrum_names()) == {"completed", "completed_alt"}
        assert manager.memory_status()["reserved_bytes"] == 0
    finally:
        release.set()
        threading.setprofile(previous)
        manager.shutdown()
        manager._executor.shutdown(wait=True)
    result = {"observation_sha256": SHA256, "stingray": stingray.__version__, "jobs": recorded}
    verify_capture(result)
    return result


def verify_capture(record):
    assert record["observation_sha256"] == SHA256
    assert set(record["jobs"]) == {status + suffix for status in ("completed", "failed", "cancelled") for suffix in ("", "_alt")}
    ids = set()
    for name, updates in record["jobs"].items():
        jobs = [update["job"] for update in updates]
        assert len({job["id"] for job in jobs}) == 1
        ids.add(jobs[0]["id"])
        assert all(job["type"] == "analysis" for job in jobs)
        kinds = [update["type"] for update in updates]
        assert kinds[0] == "job_created" and jobs[0]["status"] == "pending"
        terminal = name.split("_")[0]
        assert kinds[-1] == "job_" + terminal and jobs[-1]["status"] == terminal
        if name != "cancelled_alt":
            assert "job_started" in kinds and "job_progress" in kinds and "job_partial" in kinds
            assert jobs[-1]["partial_count"] > 0
        if terminal == "completed":
            assert jobs[-1]["result"]["name"] == name
            assert jobs[-1]["result"]["kind"] == "dynamical_power_spectrum"
            assert jobs[-1]["result"]["result_id"]
        else:
            assert jobs[-1]["result"] is None
            assert bool(jobs[-1]["error"]) == (terminal == "failed")
    assert len(ids) == 6
    text = json.dumps(record, allow_nan=False)
    assert all(field not in text for field in ("file_path", "grant", '"params"'))


def test_job_lifecycle_capture_matches_real_worker_schema_and_measurements():
    actual = capture()
    recorded = json.loads(CAPTURE.read_bytes())
    verify_capture(recorded)
    if recorded["stingray"] == actual["stingray"]:
        # UUIDs, result IDs and timestamps vary by run. Every other public
        # field is reproducible with the same measured source and runtime.
        def replayable(record):
            return {
                name: [
                    (
                        update["type"],
                        {
                            key: value for key, value in update["job"].items()
                            if key not in {"id", "created_at", "started_at", "completed_at", "result"}
                        },
                        {
                            key: value for key, value in (update["job"]["result"] or {}).items()
                            if key != "result_id"
                        },
                    )
                    for update in updates
                ]
                for name, updates in record["jobs"].items()
            }
        assert replayable(actual) == replayable(recorded)


if __name__ == "__main__":
    # The fixture contains actual safe DTOs, with original generated IDs and
    # timestamps retained so the renderer can replay genuine job events.
    output = capture()
    CAPTURE.write_text(json.dumps(output, indent=2, allow_nan=False) + "\n")
