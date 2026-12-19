"""Isolated file operations with fresh native grants for mission regressions."""

import asyncio
import copyreg
from concurrent.futures import ProcessPoolExecutor
import multiprocessing
import os
import secrets

import pytest


def _restore_skip(message, pytrace, allow_module_level, use_item_location):
    return pytest.skip.Exception(
        message, pytrace=pytrace, allow_module_level=allow_module_level,
        _use_item_location=use_item_location,
    )


def _reduce_skip(error):
    # pytest reports its skip exception as a builtin type. ProcessPool cannot
    # pickle that name by default; preserve the real exception and reason so
    # a missing optional observation is reported as an exact pytest skip in
    # the parent instead of being mistaken for a scientific worker failure.
    return _restore_skip, (error.msg, error.pytrace, error.allow_module_level,
                           getattr(error, "_use_item_location", False))


def _start_session():
    from services.utility_helpers import FILE_GRANT_SECRET_ENV

    # A new backend session in a disposable child. No inherited grant is used
    # and the parent process does not change configuration between tests.
    os.environ[FILE_GRANT_SECRET_ENV] = secrets.token_hex(32)
    copyreg.pickle(pytest.skip.Exception, _reduce_skip)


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
