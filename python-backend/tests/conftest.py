"""Shared fixtures for backend service tests.

python-backend is not an installable package (hyphenated dir name), so tests
add it to sys.path and import the same way main.py does (cwd=python-backend).
"""

import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from services.state_manager import StateManager


def pytest_addoption(parser):
    parser.addoption(
        "--qualification-no-git",
        action="store_true",
        help="Skip tests requiring Git and refuse direct Git subprocesses throughout this session.",
    )


def _windows_command_executable(command_line: str) -> str:
    """Recover the executable from the serialized Windows subprocess arguments."""
    import ctypes
    from ctypes import wintypes

    # CreateProcess can infer the executable from argv[0]. A subprocess audit
    # event then contains None for the executable and a Windows command line.
    if not isinstance(command_line, str) or not command_line.strip():
        raise PermissionError("Cannot identify subprocess executable")
    parse = ctypes.WinDLL("shell32", use_last_error=True).CommandLineToArgvW
    parse.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
    parse.restype = ctypes.POINTER(wintypes.LPWSTR)
    free = ctypes.WinDLL("kernel32", use_last_error=True).LocalFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = ctypes.c_void_p
    count = ctypes.c_int()
    arguments = parse(command_line, ctypes.byref(count))
    if not arguments:
        raise PermissionError("Cannot identify subprocess executable")
    try:
        if count.value < 1 or not arguments[0]:
            raise PermissionError("Cannot identify subprocess executable")
        return arguments[0]
    finally:
        free(arguments)


def _refuse_git(event, args):
    if event not in {"subprocess.Popen", "os.exec", "os.posix_spawn"}:
        return
    executable = args[0]
    if executable is None and os.name == "nt" and event == "subprocess.Popen":
        executable = _windows_command_executable(args[1])
    if executable is None:
        raise PermissionError("Cannot identify subprocess executable")
    if Path(os.fsdecode(executable)).name.lower() in {"git", "git.exe"}:
        raise PermissionError("Git is disabled for this qualification run")


def pytest_configure(config):
    if not config.getoption("--qualification-no-git"):
        return
    sys.addaudithook(_refuse_git)


@pytest.fixture()
def state_manager() -> StateManager:
    return StateManager()


@pytest.fixture()
def m82_window(state_manager: StateManager) -> StateManager:
    """64 s of measured RXTE/PCA photons on a losslessly rebased TDB clock."""
    from tests.mission_rxte import observed_window

    state_manager.add_event_data("ev1", observed_window())
    return state_manager


@pytest.fixture()
def m82_pair(state_manager: StateManager) -> StateManager:
    """Disjoint RXTE/PCA PI bands with the same 64 s of good time."""
    from tests.mission_rxte import observed_window

    for name, band in (("ev1", (0, 64)), ("ev2", (64, 256))):
        state_manager.add_event_data(name, observed_window(pi=band))
    return state_manager
