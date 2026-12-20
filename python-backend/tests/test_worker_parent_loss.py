"""A crashed backend must not leave a running analysis or its descendants."""

import json
from pathlib import Path
import subprocess
import sys
import time

import psutil


def _reported_backend(launcher_process, pid, owned):
    """Use the task's real interpreter PID, which may have a venv launcher."""
    backend = psutil.Process(pid)
    assert backend == launcher_process or backend in owned
    return backend


def test_measured_analysis_exits_on_backend_loss(tmp_path):
    report = tmp_path / "natively-computed-preview.json"
    launcher = subprocess.Popen(
        [
            sys.executable,
            "-c",
            """
from pathlib import Path
from multiprocessing.process import BaseProcess
import json
import os
import sys
import threading

from services.process_jobs import run_process_job
from services.state_manager import StateManager
from tests.mission_rxte import observed_window

state = StateManager()
events = observed_window()
state.add_event_data("m82", events)
payload = dict(
    events=events, event_list_name="m82",
    dataset_id=state.get_event_identity("m82"), session_id=state.session_id,
    selection=None,
    params=dict(dt=1/32768, segment_size=1, norm="frac", output_name="parent-loss"),
)
pids = []

def observe(frame, event, result):
    if event == "return" and frame.f_code is BaseProcess.start.__code__:
        process = frame.f_locals["self"]
        if process.name == "stingray-analysis":
            pids.append(process.pid)

def started(data):
    assert data["preview"] and data["n_segments"] == 16
    report = Path(sys.argv[1])
    pending = report.with_suffix(".tmp")
    pending.write_text(json.dumps({
        "backend_pid": os.getpid(), "worker_pid": pids[0],
        "n_segments": data["n_segments"],
        "first_time": data["time"][0],
    }))
    pending.replace(report)
    # Keep the actual delivery callback open until the test kills this
    # disposable backend. The worker continues the real scientific request.
    threading.Event().wait(120)

sys.setprofile(observe)
run_process_job("services.analysis_jobs:dynamical_power_spectrum", payload,
                on_partial=started, memory_cap_bytes=768*1024**2)
""",
            str(report),
        ],
        cwd=Path(__file__).resolve().parents[1],
    )
    launcher_process = psutil.Process(launcher.pid)
    owned = []
    try:
        deadline = time.monotonic() + 120
        while not report.exists():
            assert launcher.poll() is None, "launcher exited before measured preview"
            assert time.monotonic() < deadline
            time.sleep(0.05)
        measured = json.loads(report.read_text())
        assert measured["n_segments"] == 16 and measured["first_time"] == 0.5
        owned = launcher_process.children(recursive=True)
        backend = _reported_backend(launcher_process, measured["backend_pid"], owned)
        worker = psutil.Process(measured["worker_pid"])
        assert worker.parent() == backend
        assert worker.is_running() and worker.status() != psutil.STATUS_ZOMBIE
        assert worker in owned
        backend.kill()
        launcher.wait(timeout=10)
        _, alive = psutil.wait_procs(owned, timeout=10)
        assert not alive, f"backend-owned processes survived backend loss: {alive}"
    finally:
        if launcher.poll() is None:
            owned = list(dict.fromkeys([*owned, *launcher_process.children(recursive=True)]))
            launcher.kill()
            launcher.wait(timeout=10)
        for process in reversed(owned):
            try:
                process.kill()
            except psutil.NoSuchProcess:
                pass
        psutil.wait_procs(owned, timeout=5)


def test_analysis_exits_with_its_children_on_backend_loss(tmp_path):
    report = tmp_path / "started.json"
    launcher = subprocess.Popen(
        [
            sys.executable,
            "-c",
            """
from pathlib import Path
import json
import os
import sys

from services.process_jobs import run_process_job

def started(data):
    report = Path(sys.argv[1])
    pending = report.with_suffix(".tmp")
    pending.write_text(json.dumps({**data, "backend_pid": os.getpid()}))
    pending.replace(report)

run_process_job("tests.process_job_targets:sleeper_with_child", {},
                on_partial=started, memory_cap_bytes=0)
""",
            str(report),
        ],
        cwd=Path(__file__).resolve().parents[1],
    )
    launcher_process = psutil.Process(launcher.pid)
    owned = []
    try:
        deadline = time.monotonic() + 120
        while not report.exists():
            assert launcher.poll() is None, "launcher exited before worker startup"
            assert time.monotonic() < deadline, "worker did not report startup"
            time.sleep(0.05)
        pids = json.loads(report.read_text())
        owned = launcher_process.children(recursive=True)
        backend = _reported_backend(launcher_process, pids["backend_pid"], owned)
        worker = psutil.Process(pids["worker_pid"])
        child = psutil.Process(pids["child_pid"])
        child_process = psutil.Process(pids["child_process_pid"])
        assert worker.parent() == backend
        assert child.parent() == worker
        assert child_process == child or child_process in child.children(recursive=True)
        assert worker in owned and child in owned and child_process in owned
        backend.kill()
        launcher.wait(timeout=10)
        _, alive = psutil.wait_procs(owned, timeout=10)
        assert not alive, f"analysis processes survived backend loss: {alive}"
    finally:
        if launcher.poll() is None:
            owned = list(dict.fromkeys([*owned, *launcher_process.children(recursive=True)]))
            launcher.kill()
            launcher.wait(timeout=10)
        for process in reversed(owned):
            try:
                process.kill()
            except psutil.NoSuchProcess:
                pass
        psutil.wait_procs(owned, timeout=5)
