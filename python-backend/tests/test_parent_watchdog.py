"""The backend never outlives the Electron process that launched it."""

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from tests.backend_auth import TEST_BACKEND_SESSION_SECRET
from utils.parent_watchdog import (
    PARENT_PID_ENV,
    parent_from_environment,
    watch_parent,
)

BACKEND = Path(__file__).resolve().parents[1]


def _sleeper():
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])


def test_missing_parent_setting_disables_the_watchdog():
    assert parent_from_environment({}) is None


@pytest.mark.parametrize("value", ["", "0", "-1", "01", "12a", " 12", "１２"])
def test_malformed_parent_setting_is_refused(value):
    with pytest.raises(ValueError):
        parent_from_environment({PARENT_PID_ENV: value})


def test_parent_setting_is_a_canonical_process_id():
    assert parent_from_environment({PARENT_PID_ENV: "4242"}) == 4242


def test_parent_exit_stops_the_backend():
    parent = _sleeper()
    stopped = threading.Event()
    try:
        watcher = watch_parent(parent.pid, stopped.set, interval=0.05)
        assert not stopped.wait(0.3), "a live parent must not stop the backend"
        parent.kill()
        parent.wait()
        assert stopped.wait(5), "the backend kept running after its parent exited"
    finally:
        if parent.poll() is None:
            parent.kill()
    assert watcher is not None


def test_parent_that_is_already_gone_stops_the_backend_at_once():
    parent = _sleeper()
    parent.kill()
    parent.wait()
    stopped = threading.Event()
    assert watch_parent(parent.pid, stopped.set, interval=0.05) is None
    assert stopped.is_set()


def test_cancelled_watchdog_does_not_stop_the_backend():
    parent = _sleeper()
    stopped = threading.Event()
    try:
        cancel = watch_parent(parent.pid, stopped.set, interval=0.05)
        cancel.set()
        time.sleep(0.2)
        parent.kill()
        parent.wait()
        assert not stopped.wait(0.5)
    finally:
        if parent.poll() is None:
            parent.kill()


def test_real_backend_exits_when_its_parent_disappears(unused_tcp_port):
    parent = _sleeper()
    environment = {
        **os.environ,
        "PYTHONUNBUFFERED": "1",
        "STINGRAY_BACKEND_SESSION_SECRET": TEST_BACKEND_SESSION_SECRET,
        "STINGRAY_FILE_GRANT_SECRET": "parent-watchdog-test-file-grant-secret",
        PARENT_PID_ENV: str(parent.pid),
    }
    environment.pop("PORT", None)
    backend = subprocess.Popen(
        [sys.executable, "main.py", str(unused_tcp_port)],
        cwd=BACKEND,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            line = backend.stdout.readline()
            if not line:
                break
            if line.startswith("BACKEND_PORT:"):
                break
        else:
            pytest.fail("the backend never announced its port")
        assert line.strip() == f"BACKEND_PORT:{unused_tcp_port}", line
        time.sleep(0.5)
        assert backend.poll() is None, "the backend stopped while its parent was alive"
        parent.kill()
        parent.wait()
        assert backend.wait(timeout=30) == 0
    finally:
        for process in (parent, backend):
            if process.poll() is None:
                process.kill()
                process.wait()
