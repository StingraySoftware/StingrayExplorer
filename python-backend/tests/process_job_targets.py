"""Worker targets for process-job tests; imported by spawned worker processes."""

import os
import subprocess
import sys
import time

def staged(payload, emit):
    for step in range(3):
        emit("progress", (step / 3, f"step {step}"))
        emit("partial", {"step": step})
        time.sleep(0.05)
    return {"done": payload["value"] * 2}


def sleeper_with_child(payload, emit):
    child = subprocess.Popen(
        [sys.executable, "-c", "import os, time; print(os.getpid(), flush=True); time.sleep(120)"],
        stdout=subprocess.PIPE,
        text=True,
    )
    # A Windows venv launcher can start a separate Python interpreter. Wait
    # for the actual child to report its PID before exposing the test tree.
    with child.stdout:
        child_process_pid = int(child.stdout.readline())
    emit("partial", {
        "worker_pid": os.getpid(), "child_pid": child.pid,
        "child_process_pid": child_process_pid,
    })
    time.sleep(120)


def hold_input_pipe(receiver, writing):
    """Report the first bytes and leave the pipe full until the test stops us."""
    with receiver:
        if receiver.poll(30):
            writing.set()
            time.sleep(30)
