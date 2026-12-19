"""Isolated file operations with fresh native grants for mission regressions."""

import asyncio
from concurrent.futures import ProcessPoolExecutor
import multiprocessing
import os
import secrets

import pytest


def _start_session():
    from services.utility_helpers import FILE_GRANT_SECRET_ENV

    # A new backend session in a disposable child. No inherited grant is used
    # and the parent process does not change configuration between tests.
    os.environ[FILE_GRANT_SECRET_ENV] = secrets.token_hex(32)


def run_async(workflow, *args):
    """Create the coroutine inside the process that owns the file grants."""
    return asyncio.run(workflow(*args))


@pytest.fixture(scope="module")
def grant_session():
    with ProcessPoolExecutor(
        max_workers=1,
        mp_context=multiprocessing.get_context("spawn"),
        initializer=_start_session,
    ) as session:
        yield session


def grant(path, access):
    from services.utility_helpers import issue_file_grant

    return issue_file_grant(str(path), access=access).grant
