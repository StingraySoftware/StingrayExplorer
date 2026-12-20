"""Actual workspace, log and file-grant routes for common renderer components."""

import asyncio
from contextlib import redirect_stdout
import sys

from tests.mission_worker_stdio import isolated_worker_standard_input
from tests.serve_workspace_lifecycle import run

if __name__ == "__main__":
    with isolated_worker_standard_input(), redirect_stdout(sys.stderr):
        asyncio.run(run(renderer_common=True))
