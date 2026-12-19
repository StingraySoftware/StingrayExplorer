"""Exercise the real development commands and their process ownership boundary."""

from pathlib import Path
import queue
import subprocess
import sys
import threading
import time

import pytest


ROOT = Path(__file__).resolve().parents[2]
CONTROL = ROOT / "scripts/dev_backend.py"


def command(*args):
    return subprocess.run(
        [sys.executable, "-B", str(CONTROL), *map(str, args)],
        capture_output=True,
        text=True,
        timeout=15,
    )


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX development launcher")
def test_missing_npm_propagates_actual_launcher_failure(tmp_path):
    # This isolated PATH supplies the real system dirname but no npm or pkill.
    (tmp_path / "dirname").symlink_to("/usr/bin/dirname")
    result = subprocess.run(
        ["/bin/bash", str(ROOT / "scripts/dev.sh")],
        env={"PATH": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 127, result.stdout + result.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX source backend shutdown signal")
def test_only_exact_development_backend_can_be_stopped(tmp_path):
    # Start a genuinely isolated source backend. Its health endpoint is
    # public and carries no application state; no grants are needed.
    child_env = {
        "PATH": "/usr/bin:/bin",
        "PYTHONDONTWRITEBYTECODE": "1",
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
        "MPLCONFIGDIR": str(tmp_path),
        "NUMBA_CACHE_DIR": str(tmp_path),
        "XDG_CACHE_HOME": str(tmp_path),
        "TMPDIR": str(tmp_path),
    }
    backend_dir = ROOT / "python-backend"
    backend = subprocess.Popen(
        [sys.executable, "main.py"], cwd=backend_dir, env=child_env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    # A separate, real Python process in the very same directory is not a
    # backend. It must remain alive when explicitly selected by mistake.
    unrelated = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)"],
        cwd=backend_dir, env=child_env,
    )
    lines = queue.Queue()

    def read_backend():
        for line in backend.stdout:
            lines.put(line)

    reader = threading.Thread(target=read_backend, daemon=True)
    reader.start()
    try:
        deadline = time.monotonic() + 60
        port = None
        while port is None:
            assert time.monotonic() < deadline and backend.poll() is None
            try:
                line = lines.get(timeout=1)
            except queue.Empty:
                continue
            if line.startswith("BACKEND_PORT:"):
                port = int(line.partition(":")[2])
        while True:
            result = command("health", port)
            if result.returncode == 0:
                break
            assert time.monotonic() < deadline and backend.poll() is None, result.stderr
            time.sleep(0.1)
        assert "healthy" in result.stdout
        refused = command("stop", unrelated.pid)
        assert refused.returncode != 0
        assert "does not identify" in refused.stderr
        assert unrelated.poll() is None
        stopped = command("stop", backend.pid)
        assert stopped.returncode == 0, stopped.stdout + stopped.stderr
        assert backend.wait(timeout=15) in (0, -15)
        assert unrelated.poll() is None
    finally:
        for child in (backend, unrelated):
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=15)
        reader.join(timeout=5)
