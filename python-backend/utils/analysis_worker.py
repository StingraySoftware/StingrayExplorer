"""Spawn entry point independent of the scientific services package.

The parent must be able to monitor and cancel a process while it imports
its target. The input pipe stays empty until those imports have finished.
"""

import importlib
import multiprocessing
import os
import sys
import threading

import psutil


def _limit_address_space(memory_cap_bytes):
    if not sys.platform.startswith("linux") or not memory_cap_bytes:
        return
    try:
        import resource

        # Address space exceeds resident memory, so leave the RSS watchdog
        # to enforce the exact cap; this only stops a runaway allocation.
        limit = int(memory_cap_bytes * 4)
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    except (ImportError, ValueError, OSError):
        pass


def _stop_on_parent_loss(parent):
    """Wait on the spawn sentinel, which stays tied to the original parent."""
    parent.join()
    try:
        # The backend can no longer run its normal cancellation cleanup.
        for child in reversed(psutil.Process().children(recursive=True)):
            try:
                child.kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
    finally:
        # A dead reader cannot drain the queue, even during interpreter exit.
        os._exit(1)


def run_worker(target, receiver, messages, memory_cap_bytes, *, payload=None):
    parent = multiprocessing.parent_process()
    if parent is not None and multiprocessing.current_process().name == "stingray-analysis":
        threading.Thread(
            target=_stop_on_parent_loss, args=(parent,), daemon=True,
            name="analysis-parent-watchdog",
        ).start()
    _limit_address_space(memory_cap_bytes)

    def emit(kind, data):
        messages.put((kind, data))

    try:
        module_name, function_name = target.split(":", 1)
        function = getattr(importlib.import_module(module_name), function_name)
        if receiver is not None:
            messages.put(("ready", None))
            with receiver:
                payload = receiver.recv()
        messages.put(("result", function(payload, emit)))
    except BaseException as error:  # report every failure to the parent
        messages.put(("error", f"{type(error).__name__}: {error}"))
    finally:
        if receiver is not None:
            receiver.close()
