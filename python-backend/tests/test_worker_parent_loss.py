"""A crashed backend must not leave a running analysis or its descendants."""

import json
from pathlib import Path
import subprocess
import sys
import time

import psutil


def test_analysis_exits_with_its_children_on_backend_loss(tmp_path):
    report = tmp_path / "started.json"
    launcher = subprocess.Popen(
        [
            sys.executable,
            "-c",
            """
from pathlib import Path
import json
import sys

from services.process_jobs import run_process_job

def started(data):
    report = Path(sys.argv[1])
    pending = report.with_suffix(".tmp")
    pending.write_text(json.dumps(data))
    pending.replace(report)

run_process_job("tests.process_job_targets:sleeper_with_child", {},
                on_partial=started, memory_cap_bytes=0)
""",
            str(report),
        ],
        cwd=Path(__file__).resolve().parents[1],
    )
    backend = psutil.Process(launcher.pid)
    owned = []
    try:
        deadline = time.monotonic() + 120
        while not report.exists():
            assert launcher.poll() is None, "launcher exited before worker startup"
            assert time.monotonic() < deadline, "worker did not report startup"
            time.sleep(0.05)
        pids = json.loads(report.read_text())
        worker = psutil.Process(pids["worker_pid"])
        child = psutil.Process(pids["child_pid"])
        assert worker.parent() == backend
        assert child.parent() == worker
        owned = backend.children(recursive=True)
        assert worker in owned and child in owned
        launcher.kill()
        launcher.wait(timeout=10)
        _, alive = psutil.wait_procs([worker, child], timeout=10)
        assert not alive, f"analysis processes survived backend loss: {alive}"
    finally:
        if launcher.poll() is None:
            owned = backend.children(recursive=True)
            launcher.kill()
            launcher.wait(timeout=10)
        for process in reversed(owned):
            try:
                process.kill()
            except psutil.NoSuchProcess:
                pass
        psutil.wait_procs(owned, timeout=5)
