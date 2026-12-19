"""Shared fixtures for backend service tests.

python-backend is not an installable package (hyphenated dir name), so tests
add it to sys.path and import the same way main.py does (cwd=python-backend).
"""

import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pytest
from stingray import EventList

from services.state_manager import StateManager


def pytest_addoption(parser):
    parser.addoption(
        "--qualification-no-git",
        action="store_true",
        help="Skip tests requiring Git and refuse direct Git subprocesses throughout this session.",
    )


def pytest_configure(config):
    if not config.getoption("--qualification-no-git"):
        return

    def refuse_git(event, args):
        if event in {"subprocess.Popen", "os.exec", "os.posix_spawn"}:
            executable = Path(os.fsdecode(args[0])).name.lower()
            if executable in {"git", "git.exe"}:
                raise PermissionError("Git is disabled for this qualification run")

    sys.addaudithook(refuse_git)


def make_event_list(
    seed: int, n_events: int = 20000, length: float = 64.0
) -> EventList:
    """Deterministic synthetic event list spanning [0, length] seconds."""
    rng = np.random.default_rng(seed)
    times = np.sort(rng.uniform(0.0, length, n_events))
    energy = rng.uniform(0.5, 10.0, n_events)
    return EventList(time=times, energy=energy, gti=[[0.0, length]])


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


@pytest.fixture()
def loaded_state(state_manager: StateManager) -> StateManager:
    state_manager.add_event_data("ev1", make_event_list(1))
    state_manager.add_event_data("ev2", make_event_list(2))
    return state_manager
