"""Keep mission renderer control pipes private from Windows analysis workers."""

from contextlib import contextmanager
import sys


@contextmanager
def isolated_worker_standard_input():
    """Keep the private command stream out of spawned Windows workers."""
    if sys.platform != "win32":
        yield
        return

    import ctypes
    from ctypes import wintypes
    import msvcrt
    import os

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    get_standard_handle = kernel.GetStdHandle
    get_standard_handle.argtypes = [wintypes.DWORD]
    get_standard_handle.restype = wintypes.HANDLE
    set_standard_handle = kernel.SetStdHandle
    set_standard_handle.argtypes = [wintypes.DWORD, wintypes.HANDLE]
    set_standard_handle.restype = wintypes.BOOL
    standard_input = wintypes.DWORD(0xFFFFFFF6)  # STD_INPUT_HANDLE (-10)
    previous = get_standard_handle(standard_input)
    if previous in (None, ctypes.c_void_p(-1).value):
        raise RuntimeError("The mission service requires an open native input handle")

    # The existing Python sys.stdin/CRT descriptor remains the parent control
    # stream. A spawned interpreter must not inherit that pipe as its native
    # standard input while the parent is waiting for a command on it.
    with open(os.devnull, "rb", buffering=0) as worker_input:
        handle = msvcrt.get_osfhandle(worker_input.fileno())
        os.set_handle_inheritable(handle, True)
        if not set_standard_handle(standard_input, handle):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            yield
        finally:
            # Keep NUL live until all server and worker cleanup has finished;
            # restore the original process handle before closing NUL.
            if not set_standard_handle(standard_input, previous):
                raise ctypes.WinError(ctypes.get_last_error())
