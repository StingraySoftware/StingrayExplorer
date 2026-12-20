"""Independent actual Win32 window/process observation for the native manager test.

Launch with the guest's real pythonw.exe in the active interactive desktop.
Only process IDs, executable names, window class/visibility and own resulting
backend console attachment are observed. No process command lines or secrets.
"""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent
APP = ROOT / "package" / "Stingray Explorer.exe"
EVIDENCE = ROOT / "observer-evidence.json"
USER = c.WinDLL("user32", use_last_error=True)
KERNEL = c.WinDLL("kernel32", use_last_error=True)


class PROCESSENTRY32W(c.Structure):
    _fields_ = [
        ("dwSize", w.DWORD), ("cntUsage", w.DWORD), ("th32ProcessID", w.DWORD),
        ("th32DefaultHeapID", c.c_size_t), ("th32ModuleID", w.DWORD),
        ("cntThreads", w.DWORD), ("th32ParentProcessID", w.DWORD),
        ("pcPriClassBase", w.LONG), ("dwFlags", w.DWORD),
        ("szExeFile", w.WCHAR * 260),
    ]


KERNEL.CreateToolhelp32Snapshot.argtypes = [w.DWORD, w.DWORD]
KERNEL.CreateToolhelp32Snapshot.restype = w.HANDLE
KERNEL.Process32FirstW.argtypes = [w.HANDLE, c.POINTER(PROCESSENTRY32W)]
KERNEL.Process32FirstW.restype = w.BOOL
KERNEL.Process32NextW.argtypes = KERNEL.Process32FirstW.argtypes
KERNEL.Process32NextW.restype = w.BOOL
KERNEL.CloseHandle.argtypes = [w.HANDLE]
KERNEL.CloseHandle.restype = w.BOOL
KERNEL.ProcessIdToSessionId.argtypes = [w.DWORD, c.POINTER(w.DWORD)]
KERNEL.ProcessIdToSessionId.restype = w.BOOL
KERNEL.WTSGetActiveConsoleSessionId.restype = w.DWORD
KERNEL.GetCurrentProcessId.restype = w.DWORD
KERNEL.GetCurrentThreadId.restype = w.DWORD
KERNEL.GetConsoleWindow.restype = w.HWND
KERNEL.AttachConsole.argtypes = [w.DWORD]
KERNEL.AttachConsole.restype = w.BOOL
KERNEL.FreeConsole.restype = w.BOOL
USER.GetThreadDesktop.argtypes = [w.DWORD]
USER.GetThreadDesktop.restype = w.HANDLE
USER.OpenInputDesktop.argtypes = [w.DWORD, w.BOOL, w.DWORD]
USER.OpenInputDesktop.restype = w.HANDLE
USER.CloseDesktop.argtypes = [w.HANDLE]
USER.CloseDesktop.restype = w.BOOL
USER.GetUserObjectInformationW.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD, c.POINTER(w.DWORD)]
USER.GetUserObjectInformationW.restype = w.BOOL
USER.IsWindowVisible.argtypes = [w.HWND]
USER.IsWindowVisible.restype = w.BOOL
USER.GetWindowThreadProcessId.argtypes = [w.HWND, c.POINTER(w.DWORD)]
USER.GetWindowThreadProcessId.restype = w.DWORD
USER.GetClassNameW.argtypes = [w.HWND, w.LPWSTR, c.c_int]
USER.GetClassNameW.restype = c.c_int
ENUM = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
EVENT = c.WINFUNCTYPE(None, w.HANDLE, w.DWORD, w.HWND, w.LONG, w.LONG, w.DWORD, w.DWORD)
USER.EnumWindows.argtypes = [ENUM, w.LPARAM]
USER.EnumWindows.restype = w.BOOL
USER.SetWinEventHook.argtypes = [w.DWORD, w.DWORD, w.HMODULE, EVENT, w.DWORD, w.DWORD, w.DWORD]
USER.SetWinEventHook.restype = w.HANDLE
USER.UnhookWinEvent.argtypes = [w.HANDLE]
USER.UnhookWinEvent.restype = w.BOOL
USER.PeekMessageW.argtypes = [c.POINTER(w.MSG), w.HWND, w.UINT, w.UINT, w.UINT]
USER.PeekMessageW.restype = w.BOOL
USER.TranslateMessage.argtypes = [c.POINTER(w.MSG)]
USER.DispatchMessageW.argtypes = [c.POINTER(w.MSG)]


def processes():
    handle = KERNEL.CreateToolhelp32Snapshot(2, 0)
    if handle == c.c_void_p(-1).value:
        raise c.WinError(c.get_last_error())
    entry = PROCESSENTRY32W()
    entry.dwSize = c.sizeof(entry)
    result = []
    try:
        valid = KERNEL.Process32FirstW(handle, c.byref(entry))
        while valid:
            result.append((entry.th32ProcessID, entry.th32ParentProcessID, entry.szExeFile))
            valid = KERNEL.Process32NextW(handle, c.byref(entry))
    finally:
        KERNEL.CloseHandle(handle)
    return result


def console_window(hwnd):
    name = c.create_unicode_buffer(256)
    if not hwnd or not USER.GetClassNameW(hwnd, name, len(name)):
        return None
    if name.value not in ("ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS", "WindowsTerminal"):
        return None
    owner = w.DWORD()
    USER.GetWindowThreadProcessId(hwnd, c.byref(owner))
    return {"hwnd": int(hwnd), "class": name.value, "pid": owner.value, "visible": bool(USER.IsWindowVisible(hwnd))}


def visible_consoles():
    result = []

    @ENUM
    def collect(hwnd, _):
        item = console_window(hwnd)
        if item and item["visible"]:
            result.append(item)
        return True

    assert USER.EnumWindows(collect, 0)
    return result


def pump():
    message = w.MSG()
    while USER.PeekMessageW(c.byref(message), None, 0, 0, 1):
        USER.TranslateMessage(c.byref(message))
        USER.DispatchMessageW(c.byref(message))


def inspect_console(pid):
    # The observer is a GUI pythonw process with no console of its own. A
    # successful AttachConsole observes the child's existing native console;
    # it neither creates a console for the child nor changes its visibility.
    assert not KERNEL.GetConsoleWindow()
    c.set_last_error(0)
    attached = bool(KERNEL.AttachConsole(pid))
    error = c.get_last_error() if not attached else 0
    if not attached:
        assert error == 6, f"Unexpected AttachConsole error {error} (6 = child has no console)"
        return {"attachSucceeded": False, "win32Error": error, "childHasNoConsole": True}
    try:
        window = KERNEL.GetConsoleWindow()
        visible = bool(window and USER.IsWindowVisible(window))
        return {"attachSucceeded": True, "consoleHwnd": int(window or 0), "visible": visible}
    finally:
        assert KERNEL.FreeConsole()


def desktop_name(handle):
    value = c.create_unicode_buffer(256)
    needed = w.DWORD()
    assert USER.GetUserObjectInformationW(handle, 2, value, c.sizeof(value), c.byref(needed))
    return value.value


def run():
    session = w.DWORD()
    assert KERNEL.ProcessIdToSessionId(KERNEL.GetCurrentProcessId(), c.byref(session))
    active = KERNEL.WTSGetActiveConsoleSessionId()
    assert active != 0xFFFFFFFF and session.value == active and session.value != 0, (session.value, active)
    thread_desktop = USER.GetThreadDesktop(KERNEL.GetCurrentThreadId())
    input_desktop = USER.OpenInputDesktop(0, False, 0x0001)
    assert thread_desktop and input_desktop, "Observer is not on the active input desktop"
    try:
        desktop = desktop_name(thread_desktop)
        assert desktop == desktop_name(input_desktop) == "Default", "Interactive Default desktop required"
    finally:
        USER.CloseDesktop(input_desktop)
    initial = visible_consoles()
    initial_handles = {item["hwnd"] for item in initial}
    evidence = {"interactiveSession": session.value, "activeConsoleSession": active,
                "inputDesktop": desktop, "initialVisibleConsoleCount": len(initial), "visibleNewConsoles": [],
                "observedRootPids": [], "consoleInspection": None, "result": "running"}
    visible_new = {}
    seen_roots = set()
    proc = None
    hook = None

    def save():
        evidence["visibleNewConsoles"] = list(visible_new.values())
        evidence["observedRootPids"] = sorted(seen_roots)
        EVIDENCE.write_text(json.dumps(evidence, indent=2), encoding="utf-8")

    @EVENT
    def shown(_hook, _event, hwnd, object_id, child_id, _thread_id, _time):
        if object_id == 0 and child_id == 0:
            item = console_window(hwnd)
            if item and item["visible"] and item["hwnd"] not in initial_handles:
                visible_new[item["hwnd"]] = item

    try:
        hook = USER.SetWinEventHook(0x8002, 0x8002, None, shown, 0, 0, 0)
        assert hook, c.WinError(c.get_last_error())
        for name in ("profile", "crashes"):
            (ROOT / name).mkdir()
        save()
        # Real GUI executable, no CREATE_NO_WINDOW argument applied to the app
        # or its child. Electron's production manager alone chooses spawn flags.
        proc = subprocess.Popen([str(APP)], cwd=APP.parent)
        evidence["electronPid"] = proc.pid
        started = time.monotonic()
        while proc.poll() is None:
            pump()
            for item in visible_consoles():
                if item["hwnd"] not in initial_handles:
                    visible_new[item["hwnd"]] = item
            rows = processes()
            children = [pid for pid, parent, name in rows if parent == proc.pid and name.casefold() == "stingray-backend.exe"]
            seen_roots.update(children)
            assert len(children) <= 1, children
            if evidence["consoleInspection"] is None:
                try:
                    manager = json.loads((ROOT / "manager-evidence.json").read_text(encoding="utf-8"))
                    ready = any(event["phase"] == "authenticated-ready" for event in manager["events"])
                except (FileNotFoundError, json.JSONDecodeError):
                    ready = False
                if ready and len(children) == 1:
                    pid = children[0]
                    inspect = inspect_console(pid)
                    assert not inspect.get("visible", False), inspect
                    evidence["consoleInspection"] = {"backendPid": pid, **inspect}
                    save()
                    (ROOT / "observer-ready").write_text("ready\n", encoding="utf-8")
            assert time.monotonic() - started < 180, "Native harness timed out"
            time.sleep(.025)
        pump()
        assert proc.returncode == 0, proc.returncode
        assert len(seen_roots) == 1, seen_roots
        assert evidence["consoleInspection"] is not None
        assert not visible_new, f"New visible native console windows: {list(visible_new.values())}"
        manager = json.loads((ROOT / "manager-evidence.json").read_text(encoding="utf-8"))
        assert manager["ownerPid"] == proc.pid
        assert [event["phase"] for event in manager["events"]] == ["simultaneous-starts", "authenticated-ready", "clean-stop"]
        assert not any(pid in seen_roots for pid, _, _ in processes())
        evidence["result"] = "passed"
        evidence["electronExitCode"] = proc.returncode
        save()
    except BaseException as error:
        evidence["result"] = "failed"
        evidence["error"] = str(error)
        save()
        raise
    finally:
        if hook:
            USER.UnhookWinEvent(hook)
        if proc and proc.poll() is None:
            # Only the private app launched by this monitor. Its actual native
            # backend watchdog must exit; the caller checks residual owned PIDs.
            proc.terminate()
            proc.wait(timeout=10)


try:
    run()
except BaseException as error:
    if not EVIDENCE.exists():
        EVIDENCE.write_text(json.dumps({"result": "failed", "error": str(error)}), encoding="utf-8")
    sys.exit(1)
