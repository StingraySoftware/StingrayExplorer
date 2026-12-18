"""Worker targets for process-job tests; imported by spawned worker processes."""

import os
import subprocess
import sys
import time

import numpy as np


def staged(payload, emit):
    for step in range(3):
        emit("progress", (step / 3, f"step {step}"))
        emit("partial", {"step": step})
        time.sleep(0.05)
    return {"done": payload["value"] * 2}


def failing(payload, emit):
    raise ValueError("bad input")


def sleeper_with_child(payload, emit):
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    emit("partial", {"worker_pid": os.getpid(), "child_pid": child.pid})
    time.sleep(120)


def memory_baseline(payload, emit):
    """Report actual scientific-worker startup memory before any test allocation."""
    import psutil
    import services.analysis_jobs  # noqa: F401 - measure the scientific stack

    resident = psutil.Process().memory_info().rss
    peak = resident
    try:
        import resource

        # getrusage reports bytes on macOS and KiB on other Unix platforms.
        multiplier = 1 if sys.platform == "darwin" else 1024
        peak = max(
            peak, resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * multiplier
        )
    except ImportError:
        pass
    emit("partial", {"worker_pid": os.getpid(), "resident_bytes": resident})
    return {"startup_peak_bytes": peak}


def runaway(payload, emit):
    import services.analysis_jobs  # noqa: F401 - match the baseline imports

    # Start allocating before the receipt, then wait for the real parent
    # callback. The watchdog may otherwise kill us during a slow RSS sample
    # before the first partial has left the multiprocessing queue.
    blocks = [np.ones(4 * 1024 * 1024)]
    emit("partial", {"worker_pid": os.getpid(), "bytes": blocks[0].nbytes})
    if "receipt" in payload:
        deadline = time.monotonic() + 10
        while not payload["receipt"].exists():
            if time.monotonic() >= deadline:
                raise TimeoutError("The parent did not receive the allocation preview")
            time.sleep(0.01)
    while True:
        # np.ones writes every page, so resident memory really grows.
        blocks.append(np.ones(4 * 1024 * 1024))
        time.sleep(0.01)


def hold_input_pipe(receiver, writing):
    """Report the first bytes and leave the pipe full until the test stops us."""
    with receiver:
        if receiver.poll(30):
            writing.set()
            time.sleep(30)
