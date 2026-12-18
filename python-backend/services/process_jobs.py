"""Run long analyses in a separate worker process.

Workers always use the ``spawn`` start method, the only one available on
Windows and the safe default on macOS: the backend runs threads, which
``fork`` would copy in an undefined state. A worker target is a top-level
function named as ``"module:function"``; it receives its payload and an
``emit(kind, data)`` callback for ``"progress"`` ((fraction, message)) and
``"partial"`` (a JSON-safe preview) messages, and returns its result.

The parent polls the worker. Cancelling terminates the worker and every
process it started. A watchdog on the resident memory of the worker tree
enforces the memory cap on every platform; Linux additionally applies an
address-space limit inside the worker.
"""

import multiprocessing
import os
import queue as queue_module
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Any, Callable, List, Optional

import psutil

from utils.analysis_worker import run_worker

CONTEXT = multiprocessing.get_context("spawn")
DEFAULT_MEMORY_FRACTION = 0.75
POLL_SECONDS = 0.05


def default_memory_cap_bytes() -> int:
    """STINGRAY_JOB_MEMORY_CAP_MB, else three quarters of physical memory."""
    configured = os.environ.get("STINGRAY_JOB_MEMORY_CAP_MB")
    if configured:
        return int(float(configured) * 1024**2)
    return int(psutil.virtual_memory().total * DEFAULT_MEMORY_FRACTION)


@dataclass
class ProcessJobOutcome:
    #: completed, failed, cancelled or memory_exceeded
    status: str
    result: Any = None
    error: Optional[str] = None
    partials: List[Any] = field(default_factory=list)
    worker_pid: Optional[int] = None


def _worker(target, payload, messages, memory_cap_bytes):
    """Preserve the entry point of jobs spawned by an already running backend."""
    run_worker(target, None, messages, memory_cap_bytes, payload=payload)


def _tree(pid):
    try:
        root = psutil.Process(pid)
        return [root, *root.children(recursive=True)]
    except psutil.NoSuchProcess:
        return []


def _resident_bytes(pid):
    total = 0
    for process in _tree(pid):
        try:
            total += process.memory_info().rss
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return total


def _kill_tree(process):
    """Terminate the worker and everything it started; leave no orphans."""
    members = _tree(process.pid) if process.pid is not None else []
    for member in reversed(members):
        try:
            member.terminate()
        except psutil.NoSuchProcess:
            pass
    # multiprocessing must reap its own child. On POSIX, letting psutil
    # consume the worker's exit status leaves Process.is_alive() true.
    process.join(timeout=3)
    if process.is_alive() and members:
        try:
            members[0].kill()
        except psutil.NoSuchProcess:
            pass
        process.join(timeout=3)
    _, alive = psutil.wait_procs(members[1:], timeout=3)
    for member in alive:
        try:
            member.kill()
        except psutil.NoSuchProcess:
            pass
    psutil.wait_procs(alive, timeout=3)


def _stop_if_needed(worker, should_cancel, cap):
    if should_cancel():
        _kill_tree(worker)
        return ProcessJobOutcome("cancelled", error="Cancelled")
    if cap and _resident_bytes(worker.pid) > cap:
        _kill_tree(worker)
        return ProcessJobOutcome(
            "memory_exceeded",
            error=(
                f"The analysis exceeded the {cap / 1024**2:.0f} MB memory cap "
                "and was stopped; use a coarser time bin, a shorter segment "
                "or a smaller input"
            ),
        )
    return None


def _transfer_input(worker, sender, payload, should_cancel, cap):
    """Keep the caller polling while multiprocessing pickles and writes the input."""
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="analysis-input") as pool:
        transfer = pool.submit(sender.send, payload)
        try:
            while not transfer.done():
                wait([transfer], timeout=POLL_SECONDS)
                if not transfer.done():
                    outcome = _stop_if_needed(worker, should_cancel, cap)
                    if outcome is not None:
                        # Killing the reader unblocks a full pipe. Join the sender
                        # before closing it or releasing the job's input budget.
                        return outcome
            transfer.result()  # Propagate the original serialization or pipe error.
        finally:
            if not transfer.done() and worker.is_alive():
                _kill_tree(worker)
    return None


def run_process_job(
    target: str,
    payload: Any,
    *,
    on_progress: Optional[Callable[[float, str], None]] = None,
    on_partial: Optional[Callable[[Any], None]] = None,
    should_cancel: Callable[[], bool] = lambda: False,
    memory_cap_bytes: Optional[int] = None,
) -> ProcessJobOutcome:
    """Run ``target`` in a spawned worker and report how it ended."""
    cap = default_memory_cap_bytes() if memory_cap_bytes is None else memory_cap_bytes
    messages = CONTEXT.Queue()
    # Passing large arrays to Process.start can fill the spawn pipe while
    # the child imports Stingray. Keep launch small so the parent can poll
    # cancellation and RSS before handing the input to the ready worker.
    receiver, sender = CONTEXT.Pipe(duplex=False)
    worker = CONTEXT.Process(
        target=run_worker,
        args=(target, receiver, messages, cap),
        daemon=True,
        name="stingray-analysis",
    )
    try:
        worker.start()
    except BaseException:
        sender.close()
        receiver.close()
        if worker.pid is not None:
            _kill_tree(worker)
        messages.close()
        messages.join_thread()
        raise
    receiver.close()
    outcome: Optional[ProcessJobOutcome] = None
    partials: List[Any] = []
    try:
        while outcome is None:
            try:
                kind, data = messages.get(timeout=POLL_SECONDS)
            except queue_module.Empty:
                kind = None
            if kind == "progress":
                if on_progress is not None:
                    on_progress(float(data[0]), str(data[1]))
            elif kind == "partial":
                partials.append(data)
                if on_partial is not None:
                    on_partial(data)
            elif kind == "result":
                outcome = ProcessJobOutcome("completed", result=data)
            elif kind == "error":
                outcome = ProcessJobOutcome("failed", error=data)
            if outcome is not None:
                break
            outcome = _stop_if_needed(worker, should_cancel, cap)
            if outcome is not None:
                break
            if kind == "ready":
                with sender:
                    outcome = _transfer_input(worker, sender, payload, should_cancel, cap)
            elif not worker.is_alive() and messages.empty():
                outcome = ProcessJobOutcome(
                    "failed",
                    error=f"The analysis worker exited unexpectedly (code {worker.exitcode})",
                )
    finally:
        sender.close()
        if worker.is_alive():
            worker.join(timeout=5)
        if worker.is_alive():
            _kill_tree(worker)
        messages.close()
        messages.join_thread()
    outcome.partials = partials
    outcome.worker_pid = worker.pid
    return outcome
