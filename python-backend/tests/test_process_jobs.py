"""Long analyses in spawned worker processes: progress, partials, cancel, memory cap."""

import json
import sys
import time

import httpx
import numpy as np
import psutil
import pytest

from main import create_app
from services import process_jobs
from services.data_service import DataService
from services.job_manager import JobManager
from services.job_memory import JobMemoryBudget
from services.process_jobs import run_process_job
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.backend_auth import TEST_BACKEND_AUTH_HEADERS, TEST_BACKEND_SESSION_SECRET
from tests.mission_rxte import observed_window
from tests.test_streamed_spectrum import assert_stream_warnings

TARGETS = "tests.process_job_targets"


def _gone(pid, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if psutil.Process(pid).status() == psutil.STATUS_ZOMBIE:
                return True
        except psutil.NoSuchProcess:
            return True
        time.sleep(0.05)
    return False


def test_workers_use_the_spawn_start_method():
    assert process_jobs.CONTEXT.get_start_method() == "spawn"


def _rxte_dynamical_payload(*, dt=1 / 16, segment_size=1):
    state = StateManager()
    events = observed_window()
    state.add_event_data("m82", events)
    return {
        "events": events,
        "event_list_name": "m82",
        "dataset_id": state.get_event_identity("m82"),
        "session_id": state.session_id,
        "selection": None,
        "params": dict(dt=dt, segment_size=segment_size, norm="frac", output_name="actual-process"),
    }


def test_progress_and_partials_arrive_before_the_result():
    events = []
    payload = _rxte_dynamical_payload()
    outcome = run_process_job(
        "services.analysis_jobs:dynamical_power_spectrum",
        payload,
        on_progress=lambda fraction, message: events.append(("progress", fraction)),
        on_partial=lambda partial: events.append(("partial", partial)),
    )
    assert outcome.status == "completed", outcome
    assert outcome.result["response"]["success"]
    preview, = [value for kind, value in events if kind == "partial"]
    assert preview["preview"] and preview["n_segments"] == 16
    data = outcome.result["response"]["data"]
    assert outcome.partials == [preview]
    assert [kind for kind, _ in events] == ["progress", "progress", "partial", "progress", "progress"]
    fractions = [value for kind, value in events if kind == "progress"]
    assert fractions == sorted(fractions)
    measured = payload["events"]
    counts = np.histogram(measured.time, np.arange(1025, dtype=np.longdouble) / 16)[0].reshape(64, 16)
    for rows, projection in ((16, preview), (64, data)):
        selected = counts[:rows]
        transforms = np.fft.rfft(selected, axis=1)[:, 1:-1]
        # Fractional-rms density: 2 * dt / (N * mean_bin_count**2).
        expected = 2 * (1 / 16) * abs(transforms)**2 / (16 * selected.mean()**2)
        np.testing.assert_allclose(projection["dyn_ps"], expected.T, rtol=2e-13, atol=1e-13)
        np.testing.assert_array_equal(projection["freq"], np.arange(1, 8))
        np.testing.assert_array_equal(projection["time"], np.arange(rows) + 0.5)
    assert outcome.result["stored"].result_identity["result_id"] == data["result_id"]


def test_startup_cancellation_terminates_before_input_serialization():
    import threading

    # A lock cannot cross the process boundary. A cancelled launch must
    # stop before touching the payload, even when the child imports slowly.
    payload = _rxte_dynamical_payload()
    payload["events"].unsupported_metadata = threading.Lock()
    outcome = run_process_job(
        "services.analysis_jobs:dynamical_power_spectrum", payload, should_cancel=lambda: True
    )
    assert outcome.status == "cancelled"
    assert outcome.worker_pid is not None
    assert _gone(outcome.worker_pid)
    assert not outcome.partials


def test_worker_errors_are_reported():
    payload = _rxte_dynamical_payload()
    del payload["session_id"]
    outcome = run_process_job("services.analysis_jobs:dynamical_power_spectrum", payload)
    assert outcome.status == "failed"
    assert outcome.error == "KeyError: 'session_id'"
    assert _gone(outcome.worker_pid)


def test_cancellation_terminates_the_worker_and_its_children():
    seen = {}
    outcome = run_process_job(
        f"{TARGETS}:sleeper_with_child",
        {},
        on_partial=seen.update,
        should_cancel=lambda: "child_pid" in seen,
    )
    assert outcome.status == "cancelled"
    assert _gone(seen["worker_pid"])
    assert _gone(seen["child_pid"])
    assert _gone(seen["child_process_pid"])


def test_memory_cap_kills_a_dense_measured_workload_cleanly():
    sampled_peak = 0

    def observe_resident_bytes(frame, event, result):
        nonlocal sampled_peak
        if event == "return" and frame.f_code is process_jobs._resident_bytes.__code__:
            sampled_peak = max(sampled_peak, result)

    # Establish the genuine worker's measured RSS on an ordinary spectrum
    # before sizing a cap for the same observation at finer time resolution.
    previous = sys.getprofile()
    sys.setprofile(observe_resident_bytes)
    try:
        baseline = run_process_job(
            "services.analysis_jobs:dynamical_power_spectrum", _rxte_dynamical_payload(),
            memory_cap_bytes=768 * 1024**2,
        )
    finally:
        sys.setprofile(previous)
    assert baseline.status == "completed" and baseline.result["response"]["success"]
    assert sampled_peak > 0
    cap = sampled_peak + 128 * 1024**2
    started = time.monotonic()

    # On the original 64 seconds of actual RXTE photons, dt=1/131072 s
    # creates 8,388,608 elapsed bins. The first 16 half-second segments
    # still fit the preview allowance; the full matrix must hit the cap.
    dense = _rxte_dynamical_payload(dt=1 / 131072, segment_size=0.5)
    outcome = run_process_job(
        "services.analysis_jobs:dynamical_power_spectrum",
        dense,
        memory_cap_bytes=cap,
    )
    assert outcome.status == "memory_exceeded", outcome
    assert f"{cap / 1024**2:.0f} MB" in outcome.error
    preview, = outcome.partials
    assert preview["preview"] and preview["n_segments"] == 16
    assert _gone(outcome.worker_pid)
    assert time.monotonic() - started < 60


def test_memory_cap_also_covers_worker_imports_before_target_execution():
    outcome = run_process_job(
        "services.analysis_jobs:dynamical_power_spectrum", _rxte_dynamical_payload(),
        memory_cap_bytes=2 * 1024**2
    )
    assert outcome.status == "memory_exceeded", outcome
    assert not outcome.partials, "the import cap must apply before target execution"
    assert _gone(outcome.worker_pid)


# --- the dynamical power spectrum behind its existing endpoint ------------


@pytest.fixture
def app():
    state = StateManager()
    state.add_event_data("ev", observed_window(((0, 80),)))
    yield from worker_application(state)


def worker_application(state):
    """Start the real application and process workers for a supplied workspace."""
    application = create_app(session_secret=TEST_BACKEND_SESSION_SECRET)
    application.state.state_manager = state
    application.state.performance_monitor = None
    application.state.job_manager = JobManager(state, DataService(state), max_workers=2)
    try:
        yield application
    finally:
        application.state.job_manager.shutdown()


async def _client(app):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers=TEST_BACKEND_AUTH_HEADERS,
    )


async def _wait(client, job_id, timeout=120.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = (await client.get(f"/api/jobs/{job_id}")).json()["data"]
        if job["status"] in {"completed", "failed", "cancelled"}:
            return job
        time.sleep(0.1)
    raise AssertionError("job did not finish")


BODY = {"event_list_name": "ev", "dt": 0.0625, "segment_size": 4.0, "norm": "frac"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path,background",
    [
        ("power-spectrum", False),
        ("power-spectrum", True),
        ("averaged-power-spectrum", False),
        ("averaged-power-spectrum", True),
        ("dynamical-power-spectrum", False),
        ("dynamical-power-spectrum", True),
    ],
)
async def test_spectrum_handoff_rejects_replaced_events(app, path, background):
    state = app.state.state_manager
    expected = state.get_event_identity("ev")
    state.remove_event_data("ev")
    state.add_event_data("ev", observed_window(((8, 88),)))
    assert state.get_event_identity("ev") != expected
    request = {
        **BODY,
        "expected_dataset_id": expected,
        "output_name": "handoff",
    }
    if path == "power-spectrum":
        del request["segment_size"]
    if background:
        request["background"] = True
    async with await _client(app) as client:
        response = (await client.post(f"/api/spectrum/{path}", json=request)).json()
        assert not response["success"]
        assert "event list" in str(response).lower()
        assert not response.get("data")
        assert state.get_spectrum_data("handoff") is None


@pytest.mark.asyncio
async def test_background_dynamical_power_spectrum_matches_the_direct_result(app):
    async with await _client(app) as client:
        direct = (
            await client.post(
                "/api/spectrum/dynamical-power-spectrum",
                json={**BODY, "output_name": "direct"},
            )
        ).json()
        assert direct["success"], direct
        submitted = (
            await client.post(
                "/api/spectrum/dynamical-power-spectrum",
                json={
                    **BODY,
                    "output_name": "background",
                    "background": True,
                    "expected_dataset_id": app.state.state_manager.get_event_identity("ev"),
                },
            )
        ).json()
        assert submitted["success"], submitted
        job = await _wait(client, submitted["data"]["job_id"])
        assert job["status"] == "completed", job
        assert job["type"] == "analysis"
        assert job["result"]["name"] == "background"
        assert job["partial_count"] >= 1

        result = (await client.get(f"/api/jobs/{job['id']}/result")).json()
        assert result["success"], result
        payload = result["data"]
        for key in ("freq", "time", "dyn_ps"):
            np.testing.assert_array_equal(
                np.asarray(payload[key], dtype=float),
                np.asarray(direct["data"][key], dtype=float),
            )
        assert payload["inputs"] == direct["data"]["inputs"]
        assert payload["parameters"]["norm"] == "frac"
        stored = app.state.state_manager.get_spectrum_data("background")
        assert stored.result_identity["result_id"] == payload["result_id"]

        partials = (await client.get(f"/api/jobs/{job['id']}/partials")).json()["data"]
        assert partials[0]["preview"] is True
        assert partials[0]["n_segments"] == 16
        assert len(stored.time) == 20
        np.testing.assert_array_equal(partials[0]["time"], stored.time[:16])
        events = app.state.state_manager.get_event_data("ev")
        counts = np.diff(np.searchsorted(events.time, np.arange(1281) / 16))
        for size, data in ((16, partials[0]), (20, payload)):
            blocks = counts.reshape(20, 64)[:size]
            transform = np.fft.rfft(blocks, axis=1)[:, 1:-1]
            power = 2 * BODY["dt"] * abs(transform)**2 / (64 * blocks.mean()**2)
            np.testing.assert_allclose(data["dyn_ps"], power.T, rtol=1e-12, atol=1e-12)
            np.testing.assert_array_equal(data["freq"], np.arange(1, 32) / 4)
        json.dumps(partials, allow_nan=False)


@pytest.mark.asyncio
async def test_unnamed_direct_and_background_display_results_retain_full_matrices(app):
    """A bounded response cannot be the only surviving copy of a full result."""
    async with await _client(app) as client:
        direct = (
            await client.post(
                "/api/spectrum/dynamical-power-spectrum",
                json={**BODY, "dt": 1 / 64, "segment_size": 32.0},
            )
        ).json()
        assert direct["success"], direct
        submitted = (
            await client.post(
                "/api/spectrum/dynamical-power-spectrum",
                json={**BODY, "dt": 1 / 64, "segment_size": 32.0, "background": True},
            )
        ).json()
        assert submitted["success"], submitted
        job = await _wait(client, submitted["data"]["job_id"])
        assert job["status"] == "completed", job
        background = (await client.get(f"/api/jobs/{job['id']}/result")).json()
        assert background["success"], background
        records = [direct["data"], background["data"]]
        assert records[0]["name"] != records[1]["name"]
        assert records[0]["result_id"] != records[1]["result_id"]
        matrices = []
        for record in records:
            assert isinstance(record["name"], str) and record["name"]
            stored = app.state.state_manager.get_spectrum_data(record["name"])
            assert stored is not None
            assert stored.result_identity["result_id"] == record["result_id"]
            assert record["shape"] == list(stored.dyn_ps.shape)
            assert stored.dyn_ps.shape[0] > len(record["freq"])
            assert record["display_projection"]["method"] == "finite_mean"
            matrices.append(stored.dyn_ps)
        assert job["result"]["name"] == background["data"]["name"]
        np.testing.assert_array_equal(matrices[0], matrices[1])


@pytest.mark.asyncio
async def test_dynamical_worker_rechecks_source_before_publication(app):
    state = app.state.state_manager
    replacement = observed_window(((8, 88),))
    original_id = state.get_event_identity("ev")
    # Hold the state lock through capture and replacement. The real worker
    # cannot publish until the original name has acquired its new identity.
    with state._lock:
        submitted = SpectrumService(state).submit_dynamical_power_spectrum_job(
            app.state.job_manager,
            **BODY,
            expected_dataset_id=original_id,
            output_name="late_result",
        )
        assert submitted["success"], submitted
        state.add_event_data("ev", replacement)
    assert state.get_event_identity("ev") != original_id
    async with await _client(app) as client:
        job_id = submitted["data"]["job_id"]
        job = await _wait(client, job_id)
        assert job["status"] == "failed"
        assert "replaced" in job["error"].lower()
        assert state.get_spectrum_data("late_result") is None
        assert not (await client.get(f"/api/jobs/{job_id}/result")).json()["success"]


@pytest.mark.asyncio
async def test_cancelled_background_job_publishes_nothing(app):
    # Keep a grid of more than four million bins without inventing photons.
    app.state.state_manager.add_event_data("big", observed_window(((0, 80),)))
    async with await _client(app) as client:
        submitted = (
            await client.post(
                "/api/spectrum/dynamical-power-spectrum",
                json={
                    **BODY,
                    "event_list_name": "big",
                    "dt": 1 / 65536,
                    "segment_size": 2.0,
                    "output_name": "cancelled",
                    "background": True,
                },
            )
        ).json()
        job_id = submitted["data"]["job_id"]
        cancel = (await client.post(f"/api/jobs/{job_id}/cancel")).json()
        assert cancel["success"], cancel
        job = await _wait(client, job_id)
        assert job["status"] == "cancelled"
        time.sleep(0.5)
        assert app.state.state_manager.get_spectrum_data("cancelled") is None
        result = (await client.get(f"/api/jobs/{job_id}/result")).json()
        assert result["success"] is False


@pytest.mark.asyncio
async def test_background_jobs_report_scientific_errors(app):
    async with await _client(app) as client:
        submitted = (
            await client.post(
                "/api/spectrum/dynamical-power-spectrum",
                json={**BODY, "segment_size": 10000.0, "background": True},
            )
        ).json()
        job = await _wait(client, submitted["data"]["job_id"])
        assert job["status"] == "failed"
        assert "segment" in job["error"].lower()


TIMING_REQUESTS = {
    "bispectrum": {"event_list_name": "ev", "maxlag": 5},
    "power-colors": {
        "event_list_name": "ev",
        "segment_size": 8,
        "freq_ranges": {"A": [0.125, 0.5], "B": [0.5, 1], "C": [1, 2], "D": [2, 4]},
    },
    "time-lags": {
        "event_list_1_name": "ev",
        "event_list_2_name": "ev",
        "segment_size": 8,
    },
    "coherence": {
        "event_list_1_name": "ev",
        "event_list_2_name": "ev",
        "segment_size": 8,
    },
}


@pytest.mark.asyncio
@pytest.mark.parametrize("background", [False, True])
async def test_bispectrum_refuses_replaced_observation(app, background):
    state = app.state.state_manager
    dataset_id = state.get_event_identity("ev")
    state.add_event_data("ev", state.get_event_data("ev"))
    assert state.get_event_identity("ev") != dataset_id
    async with await _client(app) as client:
        body = dict(TIMING_REQUESTS["bispectrum"], dt=0.0625, background=background,
                    expected_dataset_id=dataset_id, output_name="stale")
        response = (await client.post("/api/timing/bispectrum", json=body)).json()
        assert not response["success"]
        assert "replaced" in response["message"].lower()
        assert not state.has_analysis_result("stale")


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", TIMING_REQUESTS)
async def test_timing_process_preserves_science_and_identity(app, operation):
    url = f"/api/timing/{operation}"
    body = {**TIMING_REQUESTS[operation], "dt": 0.0625}
    dataset_id = app.state.state_manager.get_event_identity("ev")
    pair = "event_list_1_name" in body
    key = "dataset_ids" if pair else "dataset_id"
    expected = [dataset_id, dataset_id] if pair else dataset_id
    async with await _client(app) as client:
        direct = (await client.post(url, json=body)).json()
        assert direct["success"], direct
        assert direct["data"]["provenance"]["input_source"][key] == expected
        body["expected_" + key] = expected
        submitted = (
            await client.post(
                url, json={**body, "background": True, "output_name": "first"}
            )
        ).json()
        assert submitted["success"] and "job_id" in submitted["data"]
        job = await _wait(client, submitted["data"]["job_id"])
        assert job["status"] == "completed", job
        result = (await client.get(f"/api/jobs/{job['id']}/result")).json()
        assert result["success"], result
        assert result["data"]["provenance"]["input_source"][key] == expected
        assert result["stored_result"]["result_id"] == job["result"]["result_id"]
        assert (
            result["stored_result"]["backend_session_id"]
            == app.state.state_manager.session_id
        )
        for key, value in direct["data"].items():
            if key not in {"name", "provenance"}:
                assert value == result["data"][key], key
        assert (
            app.state.state_manager.copy_analysis_result(
                "first", expected_result_id=job["result"]["result_id"]
            )
            is not None
        )
        duplicate = (
            await client.post(
                url, json={**body, "background": True, "output_name": "first"}
            )
        ).json()
        assert not duplicate["success"]


@pytest.mark.asyncio
async def test_cancelled_bispectrum_is_never_published(app):
    async with await _client(app) as client:
        submitted = (
            await client.post(
                "/api/timing/bispectrum",
                json={
                    "event_list_name": "ev",
                    "dt": 0.0625,
                    "maxlag": 25,
                    "output_name": "cancelled",
                    "background": True,
                },
            )
        ).json()
        job_id = submitted["data"]["job_id"]
        assert (await client.post(f"/api/jobs/{job_id}/cancel")).json()["success"]
        job = await _wait(client, job_id)
        assert job["status"] == "cancelled"
        assert not app.state.state_manager.has_analysis_result("cancelled")
        assert not (await client.get(f"/api/jobs/{job_id}/result")).json()["success"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path,source,named",
    [
        ("averaged-power-spectrum", "events", True),
        ("averaged-power-spectrum", "stream", True),
        ("averaged-power-spectrum", "curve", True),
        ("power-spectrum", "curve", False),
        ("power-spectrum", "events", True),
        ("cross-spectrum", "pair", False),
        ("averaged-cross-spectrum", "bands", True),
    ],
)
async def test_spectrum_worker_matches_direct(app, path, source, named):
    state = app.state.state_manager
    body = {"dt": 0.0625, "norm": "leahy"}
    if path.startswith("averaged"):
        body["segment_size"] = 4.0
    if source in ("events", "stream"):
        body.update(
            event_list_name="ev",
            expected_dataset_id=state.get_event_identity("ev"),
            selection={"energy_range": [1.0, 7.0]},
        )
    elif source == "curve":
        # A legacy light curve without a result_identity has a state-owned ID.
        curve = state.get_event_data("ev").to_lc(dt=body.pop("dt"))
        state.add_lightcurve_data("lc", curve)
        body.update(
            lightcurve_name="lc", expected_lightcurve_id=state.get_lightcurve_identity("lc")
        )
    else:
        if source == "pair":
            state.add_event_data("ref", observed_window(((0, 80),), pi=(0, 64)))
        body.update(
            event_list_1_name="ev",
            event_list_2_name="ref" if source == "pair" else "ev",
            expected_dataset_ids=[
                state.get_event_identity("ev"),
                state.get_event_identity("ref" if source == "pair" else "ev"),
            ],
            selection_1={"energy_range": [1.0, 5.0]},
            selection_2={"energy_range": [4.0, 8.0]},
        )
    url = "/api/spectrum/" + path
    async with await _client(app) as client:
        direct = (await client.post(url, json=body)).json()
        assert direct["success"], direct["message"]
        if named:
            body["output_name"] = "worker"
        request = {**body, "background": True}
        if source == "stream":
            request["stream_segments"] = True
        submitted = (await client.post(url, json=request)).json()
        assert submitted["success"], submitted["message"]
        assert "job_id" in submitted["data"], "Background request ran synchronously"
        job = await _wait(client, submitted["data"]["job_id"])
        assert job["status"] == "completed", job
        result = (await client.get(f"/api/jobs/{job['id']}/result")).json()
        assert result["success"]
        actual, expected = result["data"], direct["data"]
        assert actual["result_id"] != expected["result_id"]
        assert job["result"]["result_id"] == actual["result_id"]
        for key in ("freq", "power", "inputs", "backend_session_id", "operation", "norm"):
            assert actual[key] == expected[key], key
        if source == "stream":
            events = state.get_event_data("ev").filter_energy_range(
                body["selection"]["energy_range"]
            )
            assert_stream_warnings(
                expected["warnings"], actual["warnings"], events, body["dt"]
            )
            assert actual["parameters"]["stream_segments"] is True
            assert "stream_segments" not in expected["parameters"]
        else:
            assert actual["warnings"] == expected["warnings"], "warnings"
        if source in ("bands", "pair"):
            assert actual["power_phase"] == expected["power_phase"]
        if source == "bands":
            assert actual["warnings"]  # overlapping energy channels
        if source == "curve":
            assert actual["inputs"][0]["result_id"] == body["expected_lightcurve_id"]
        if named:
            stored = state.get_spectrum_data("worker")
            assert stored.result_identity["result_id"] == actual["result_id"]
            assert stored.result_identity["provenance"] == actual["provenance"]
            duplicate = (await client.post(url, json=request)).json()
            assert not duplicate["success"]
            assert state.get_spectrum_data("worker") is stored
        else:
            assert actual["name"] is None
            assert not state.list_spectrum_names()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["curve", "second", "session", "claimed"])
async def test_spectrum_worker_revalidates_inputs_and_output(app, change):
    state = app.state.state_manager
    service = SpectrumService(state)
    curve = state.get_event_data("ev").to_lc(dt=BODY["dt"])
    state.add_lightcurve_data("lc", curve)
    state.add_event_data("other", observed_window(((0, 80),), pi=(0, 64)))
    operation = "averaged_power_spectrum"
    params = {"lightcurve_name": "lc", "segment_size": 4.0, "output_name": "target"}
    if change == "second":
        operation = "cross_spectrum"
        params = {
            "event_list_1_name": "ev",
            "event_list_2_name": "other",
            "dt": BODY["dt"],
            "output_name": None,
        }
    with state._lock:
        submitted = service.submit_spectrum_job(app.state.job_manager, operation, params)
        assert submitted["success"], submitted
        if change == "curve":
            state.add_lightcurve_data("lc", curve)
        elif change == "second":
            state.add_event_data("other", observed_window(((0, 80),), pi=(64, 256)))
        elif change == "session":
            state.session_id = StateManager().session_id
        else:
            winner = service.create_averaged_power_spectrum(**BODY, output_name="target")
            assert winner["success"]
    async with await _client(app) as client:
        job_id = submitted["data"]["job_id"]
        job = await _wait(client, job_id)
        assert job["status"] == "failed", job
        assert not (await client.get(f"/api/jobs/{job_id}/result")).json()["success"]
        if change == "claimed":
            assert "already exists" in job["error"]
            stored = state.get_spectrum_data("target")
            assert stored.result_identity["result_id"] == winner["data"]["result_id"]
        else:
            assert "replaced" in job["error"]
            assert not state.list_spectrum_names()


def _wait_for_condition(condition, timeout=30):
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() >= deadline:
            raise AssertionError("Expected worker state did not arrive")
        time.sleep(0.01)


@pytest.mark.parametrize("phase", ["queued", "running", "oversized"])
def test_spectrum_cancellation_and_memory_cleanup(phase):
    state = StateManager()
    state.add_event_data("ev", observed_window(((0, 80),)))
    budget = JobMemoryBudget(
        1, budget_bytes=4096 if phase == "oversized" else 1024**3
    )
    manager = JobManager(state, DataService(state), max_workers=1, memory_budget=budget)
    release = None
    try:
        if phase == "queued":
            deadline = time.monotonic() + 30
            release = budget.acquire_worker(
                "held", budget.worker_budget_bytes, lambda: time.monotonic() >= deadline
            )
            assert release is not None
        service = SpectrumService(state)
        previous = service.create_averaged_power_spectrum(**BODY, output_name="previous")
        assert previous["success"]
        submitted = service.submit_spectrum_job(
            manager, "averaged_power_spectrum", {**BODY, "output_name": "later"}
        )
        if phase == "oversized":
            assert not submitted["success"]
            assert "queued analysis inputs" in str(submitted)
            assert not manager.list_jobs()
        else:
            assert submitted["success"], submitted
            job_id = submitted["data"]["job_id"]
            job = manager.get_job(job_id)
            if phase == "queued":
                _wait_for_condition(lambda: budget.snapshot()["waiting_jobs"] == 1)
                assert job.started_at is None
            else:
                _wait_for_condition(lambda: job.started_at is not None)
            assert manager.cancel_job(job_id)
            assert manager.get_analysis_output(job_id)["response"] is None
            if release:
                release()
                release = None
            assert job.status.value == "cancelled"
        _wait_for_condition(lambda: manager.memory_status()["reserved_bytes"] == 0)
        assert manager.memory_status()["retained_payload_jobs"] == 0
        assert state.list_spectrum_names() == ["previous"]
        stored = state.get_spectrum_data("previous")
        assert stored.result_identity["result_id"] == previous["data"]["result_id"]
    finally:
        if release:
            release()
        manager.shutdown()


@pytest.mark.asyncio
async def test_bad_segment_in_spectrum_job_does_not_replace_previous_result(app):
    state = app.state.state_manager
    endpoint = "/api/spectrum/averaged-power-spectrum"
    async with await _client(app) as client:
        previous = (await client.post(endpoint, json={**BODY, "output_name": "ok"})).json()
        assert previous["success"]
        started = (await client.post(endpoint, json={
            **BODY, "output_name": "too_long", "segment_size": 1024, "background": True,
        })).json()
        assert started["success"]
        job_id = started["data"]["job_id"]
        job = await _wait(client, job_id)
        assert job["status"] == "failed"
        assert job["error"]
        assert not (await client.get(f"/api/jobs/{job_id}/result")).json()["success"]
        assert state.list_spectrum_names() == ["ok"]
        original = state.get_spectrum_data("ok")
        assert original.result_identity["result_id"] == previous["data"]["result_id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("background", [False, True])
@pytest.mark.parametrize("case", ["first", "second", "bands"])
async def test_cross_spectrum_rejects_replaced_input_before_work(app, case, background):
    state = app.state.state_manager
    state.add_event_data("other", observed_window(((0, 80),), pi=(0, 64)))
    first, second = "ev", "ev" if case == "bands" else "other"
    ids = [state.get_event_identity(first), state.get_event_identity(second)]
    if case == "bands":
        # A stale second ID must not be hidden by deduplication in the queue.
        ids[1] = state.get_event_identity("other")
    else:
        state.add_event_data(
            first if case == "first" else second, observed_window(((0, 80),), pi=(64, 256))
        )
    body = {
        "event_list_1_name": first,
        "event_list_2_name": second,
        "expected_dataset_ids": ids,
        "dt": 0.0625,
        "background": background,
        "output_name": "wrong_pair",
    }
    method = "cross-spectrum"
    if case != "first":
        body["segment_size"] = 4.0
        method = "averaged-cross-spectrum"
    async with await _client(app) as client:
        response = (await client.post(f"/api/spectrum/{method}", json=body)).json()
    assert not response["success"]
    assert "replaced" in response["message"].lower()
    assert not response.get("data")
    assert not state.list_spectrum_names()


def test_cross_spectrum_does_not_publish_a_pair_changed_during_analysis(app):
    import sys

    state = app.state.state_manager
    state.add_event_data("other", observed_window(((0, 80),), pi=(0, 64)))
    ids = (state.get_event_identity("ev"), state.get_event_identity("other"))
    service = SpectrumService(state)

    def replace_before_publication(frame, event, arg):
        if event == "call" and frame.f_code is SpectrumService._complete.__code__:
            state.add_event_data("other", observed_window(((0, 80),), pi=(64, 256)))

    previous = sys.getprofile()
    sys.setprofile(replace_before_publication)
    try:
        result = service.create_cross_spectrum(
            "ev", "other", 0.0625, output_name="wrong_pair", expected_dataset_ids=ids
        )
    finally:
        sys.setprofile(previous)
    assert state.get_event_identity("other") != ids[1]
    assert not result["success"]
    assert "replaced" in result["message"].lower()
    assert not state.list_spectrum_names()
