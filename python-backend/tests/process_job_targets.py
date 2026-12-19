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
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    emit("partial", {"worker_pid": os.getpid(), "child_pid": child.pid})
    time.sleep(120)


def hold_input_pipe(receiver, writing):
    """Report the first bytes and leave the pipe full until the test stops us."""
    with receiver:
        if receiver.poll(30):
            writing.set()
            time.sleep(30)
