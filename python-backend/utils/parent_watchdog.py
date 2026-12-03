"""Stop the backend when the Electron process that launched it disappears.

Electron normally stops the backend itself. If Electron is killed or crashes,
nothing does: on POSIX the backend runs in its own session so that a forced
shutdown can end its whole worker tree, so it does not die with its parent. An
orphaned backend keeps the default port, and the next launch then refuses it
because it cannot prove that it shares the new launch's credential.

Electron passes its process ID. The watchdog records the parent's start time,
so a later, unrelated process that reuses the ID is not mistaken for it.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping

import psutil

PARENT_PID_ENV = "STINGRAY_PARENT_PID"


def parent_from_environment(environ: Mapping[str, str]) -> int | None:
    """The launching process ID, or None when the backend runs unsupervised."""
    value = environ.get(PARENT_PID_ENV)
    if value is None:
        return None
    if not (value.isascii() and value.isdigit()) or value.startswith("0"):
        raise ValueError(f"{PARENT_PID_ENV} must be a positive decimal process ID")
    return int(value)


def _identity(pid: int) -> float | None:
    """The process start time, or None when no live process has this ID."""
    try:
        process = psutil.Process(pid)
        if process.status() == psutil.STATUS_ZOMBIE:
            return None
        return process.create_time()
    except psutil.NoSuchProcess:
        return None


def watch_parent(
    pid: int, on_parent_exit: Callable[[], None], *, interval: float = 1.0
) -> threading.Event | None:
    """Call ``on_parent_exit`` once when ``pid`` exits.

    Returns an event that cancels the watch, or None when the parent was already
    gone and ``on_parent_exit`` has been called.
    """
    try:
        started = _identity(pid)
    except psutil.AccessDenied:
        # A process we may not inspect exists; without its identity we cannot
        # tell it from a reused ID, so watch for the ID disappearing instead.
        started = -1.0
    if started is None:
        on_parent_exit()
        return None
    cancelled = threading.Event()

    def parent_alive() -> bool:
        try:
            current = _identity(pid)
        except psutil.AccessDenied:
            return True
        return current is not None and (started < 0 or current == started)

    def watch() -> None:
        while not cancelled.wait(interval):
            if not parent_alive():
                on_parent_exit()
                return

    threading.Thread(target=watch, name="parent-watchdog", daemon=True).start()
    return cancelled
