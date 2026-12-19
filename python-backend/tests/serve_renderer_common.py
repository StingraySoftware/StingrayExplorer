"""Actual workspace, log and file-grant routes for common renderer components."""

import asyncio
from contextlib import redirect_stdout
import sys

from tests.serve_workspace_lifecycle import run

if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        asyncio.run(run(renderer_common=True))
