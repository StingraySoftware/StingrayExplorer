"""Minimal PyInstaller entry point for the server and spawned workers.

PyInstaller's multiprocessing hook recognizes both spawned workers and the
resource tracker. It must divert those command lines before importing the
FastAPI application, parsing a port or initializing any scientific library.
"""

import multiprocessing
import os


def run():
    multiprocessing.freeze_support()

    # The scientific backend is headless; the renderer supplies its own fonts.
    # Matplotlib's supported setting keeps first-launch font discovery within
    # its bundled data instead of starting host font-query subprocesses.
    os.environ.setdefault("MPL_IGNORE_SYSTEM_FONTS", "1")

    from main import run as run_backend

    run_backend()


if __name__ == "__main__":
    run()
