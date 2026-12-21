"""Drive only an owned, visible, real Windows common file dialog.

This qualification helper uses user32's actual foreground and keyboard APIs.
The original Electron IPC, dialog, path grants, and backend remain in use.
"""

from __future__ import annotations

import argparse
import ctypes as c
from ctypes import wintypes as w
import json
from pathlib import Path
import queue
import re
import sys
import threading
import time

import psutil

USER = c.WinDLL('user32', use_last_error=True)
KERNEL = c.WinDLL('kernel32', use_last_error=True)
WTS = c.WinDLL('wtsapi32', use_last_error=True)
ENUM = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)


class GUITHREADINFO(c.Structure):
    _fields_ = [('cbSize', w.DWORD), ('flags', w.DWORD), ('hwndActive', w.HWND),
                ('hwndFocus', w.HWND), ('hwndCapture', w.HWND), ('hwndMenuOwner', w.HWND),
                ('hwndMoveSize', w.HWND), ('hwndCaret', w.HWND), ('rcCaret', w.RECT)]


class MOUSEINPUT(c.Structure):
    _fields_ = [('dx', w.LONG), ('dy', w.LONG), ('mouseData', w.DWORD), ('dwFlags', w.DWORD),
                ('time', w.DWORD), ('dwExtraInfo', c.c_size_t)]


class KEYBDINPUT(c.Structure):
    _fields_ = [('wVk', w.WORD), ('wScan', w.WORD), ('dwFlags', w.DWORD),
                ('time', w.DWORD), ('dwExtraInfo', c.c_size_t)]


class HARDWAREINPUT(c.Structure):
    _fields_ = [('uMsg', w.DWORD), ('wParamL', w.WORD), ('wParamH', w.WORD)]


class INPUT_UNION(c.Union):
    _fields_ = [('mi', MOUSEINPUT), ('ki', KEYBDINPUT), ('hi', HARDWAREINPUT)]


class INPUT(c.Structure):
    _fields_ = [('type', w.DWORD), ('data', INPUT_UNION)]


USER.EnumWindows.argtypes = [ENUM, w.LPARAM]
USER.EnumWindows.restype = w.BOOL
USER.GetWindowThreadProcessId.argtypes = [w.HWND, c.POINTER(w.DWORD)]
USER.GetWindowThreadProcessId.restype = w.DWORD
USER.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, c.c_int]
USER.GetWindowTextW.restype = c.c_int
USER.GetClassNameW.argtypes = [w.HWND, w.LPWSTR, c.c_int]
USER.GetClassNameW.restype = c.c_int
USER.IsWindow.argtypes = [w.HWND]
USER.IsWindow.restype = w.BOOL
USER.IsWindowVisible.argtypes = [w.HWND]
USER.IsWindowVisible.restype = w.BOOL
USER.GetWindow.argtypes = [w.HWND, w.UINT]
USER.GetWindow.restype = w.HWND
USER.GetAncestor.argtypes = [w.HWND, w.UINT]
USER.GetAncestor.restype = w.HWND
USER.GetForegroundWindow.restype = w.HWND
USER.SetForegroundWindow.argtypes = [w.HWND]
USER.SetForegroundWindow.restype = w.BOOL
USER.GetGUIThreadInfo.argtypes = [w.DWORD, c.POINTER(GUITHREADINFO)]
USER.GetGUIThreadInfo.restype = w.BOOL
USER.SendInput.argtypes = [w.UINT, c.POINTER(INPUT), c.c_int]
USER.SendInput.restype = w.UINT
USER.SendMessageTimeoutW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM, w.UINT, w.UINT, c.POINTER(c.c_size_t)]
USER.SendMessageTimeoutW.restype = w.LPARAM
KERNEL.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
KERNEL.OpenProcess.restype = w.HANDLE
KERNEL.CloseHandle.argtypes = [w.HANDLE]
KERNEL.CloseHandle.restype = w.BOOL
KERNEL.IsWow64Process2.argtypes = [w.HANDLE, c.POINTER(w.USHORT), c.POINTER(w.USHORT)]
KERNEL.IsWow64Process2.restype = w.BOOL
KERNEL.ProcessIdToSessionId.argtypes = [w.DWORD, c.POINTER(w.DWORD)]
KERNEL.ProcessIdToSessionId.restype = w.BOOL
WTS.WTSQuerySessionInformationW.argtypes = [w.HANDLE, w.DWORD, c.c_int, c.POINTER(c.c_void_p), c.POINTER(w.DWORD)]
WTS.WTSQuerySessionInformationW.restype = w.BOOL
WTS.WTSFreeMemory.argtypes = [c.c_void_p]
WTS.WTSFreeMemory.restype = None
KERNEL.GetCurrentProcessId.restype = w.DWORD
KERNEL.GetWindowsDirectoryW.argtypes = [w.LPWSTR, w.UINT]
KERNEL.GetWindowsDirectoryW.restype = w.UINT

# Actual titles emitted by the application's native-grant callers. Explicit
# --title can narrow this to one particular operation. No confirmation/error
# dialog or unrelated window is eligible for path input.
OPEN_TITLE = re.compile(r'Open (?:analysis project|Scientific File|Data File|File|Project|dashboard configuration)|'
                        r'Select (?:Event List Files|RMF \(Response Matrix\) File)|Choose (?:Analysis project|spacecraft orbit)|'
                        r'Analysis project|Import GTI table|Reselect previously loaded Event List files|'
                        r'FITS file to interpret|Mission FITS file|Exported JSON file|Scientific file|RMF file|Light-curve FITS file', re.I)
SAVE_TITLE = re.compile(r'Save (?:analysis project|Scientific Data|File|As|Downloaded File|dashboard configuration|Python table adapter)|'
                        r'Export (?:Scientific Data|dashboard report|Python replay|GTI table|Event List: .+|[\w.-]+)', re.I)


def require_success(result):
    if not result:
        raise c.WinError(c.get_last_error())
    return result


def session(pid):
    value = w.DWORD()
    require_success(KERNEL.ProcessIdToSessionId(pid, c.byref(value)))
    return value.value


def require_active_session(pid):
    """Admit only the actual shared active desktop of this picker and owned Electron."""
    current = session(pid)
    if current == 0 or current != session(KERNEL.GetCurrentProcessId()):
        raise RuntimeError('Actual picker and owned application must share the same interactive Windows session')
    value = c.c_void_p()
    size = w.DWORD()
    # WTSConnectState (8) identifies the actual session's state. An active
    # RDP session is interactive even when the physical console has another ID.
    require_success(WTS.WTSQuerySessionInformationW(None, current, 8, c.byref(value), c.byref(size)))
    try:
        if not value or size.value != c.sizeof(c.c_int) or c.cast(value, c.POINTER(c.c_int)).contents.value != 0:
            raise RuntimeError('Actual owned interactive Windows desktop session is not active')
    finally:
        WTS.WTSFreeMemory(value)


def window_pid(hwnd):
    pid = w.DWORD()
    thread_id = USER.GetWindowThreadProcessId(hwnd, c.byref(pid))
    return pid.value, thread_id


def window_text(hwnd, class_name=False):
    value = c.create_unicode_buffer(512)
    (USER.GetClassNameW if class_name else USER.GetWindowTextW)(hwnd, value, len(value))
    return value.value


def live_identity(p):
    if p.create_time() != psutil.Process(p.pid).create_time():
        raise RuntimeError('Owned application PID was reused')


def owned_dialogs(app, pattern):
    live_identity(app)
    candidates = []

    @ENUM
    def collect(hwnd, _):
        if not USER.IsWindowVisible(hwnd) or window_pid(hwnd)[0] != app.pid:
            return True
        if window_text(hwnd, class_name=True) != '#32770' or not pattern.fullmatch(window_text(hwnd)):
            return True
        owner = USER.GetWindow(hwnd, 4)  # GW_OWNER
        if owner and window_pid(owner)[0] == app.pid and USER.IsWindow(owner):
            candidates.append((hwnd, owner))
        return True

    require_success(USER.EnumWindows(collect, 0))
    if len(candidates) > 1:
        raise RuntimeError('Multiple eligible native dialogs in the owned application')
    return candidates[0] if candidates else None


def wait_for(operation, timeout, failure):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = operation()
        if result:
            return result
        time.sleep(.1)
    raise RuntimeError(failure)


def focus_dialog(app, dialog, pattern):
    require_active_session(app.pid)
    if owned_dialogs(app, pattern) != dialog:
        raise RuntimeError('Actual native file dialog or owner changed')
    hwnd, _ = dialog
    if USER.GetForegroundWindow() != hwnd:
        USER.SetForegroundWindow(hwnd)
        wait_for(lambda: USER.GetForegroundWindow() == hwnd, 5, 'The actual owned file dialog is not foreground')
    require_active_session(app.pid)
    if owned_dialogs(app, pattern) != dialog or USER.GetForegroundWindow() != hwnd:
        raise RuntimeError('Actual native file dialog lost foreground')


def key_input(vk=0, scan=0, flags=0):
    return INPUT(1, INPUT_UNION(ki=KEYBDINPUT(vk, scan, flags, 0, 0)))


def send_keys(app, dialog, pattern, inputs):
    focus_dialog(app, dialog, pattern)
    batch = (INPUT * len(inputs))(*inputs)
    delivered = USER.SendInput(len(batch), batch, c.sizeof(INPUT))
    if delivered != len(batch):
        raise RuntimeError(f'Native keyboard input delivered {delivered} of {len(batch)} events')


def chord(app, dialog, pattern, *vks):
    send_keys(app, dialog, pattern, [*[key_input(vk=vk) for vk in vks],
                                    *[key_input(vk=vk, flags=2) for vk in reversed(vks)]])


def focused_edit(dialog):
    hwnd, _ = dialog
    _, thread = window_pid(hwnd)
    info = GUITHREADINFO()
    info.cbSize = c.sizeof(info)
    require_success(USER.GetGUIThreadInfo(thread, c.byref(info)))
    child = info.hwndFocus
    if child and USER.GetAncestor(child, 2) == hwnd and window_text(child, class_name=True) == 'Edit':
        return child
    return None


def edit_text(hwnd):
    buffer = c.create_unicode_buffer(32768)
    length = c.c_size_t()
    # WM_GETTEXT is marshaled by the OS across processes for a native Edit.
    require_success(USER.SendMessageTimeoutW(hwnd, 0xD, len(buffer), c.addressof(buffer),
                                              0x2, 2000, c.byref(length)))
    return buffer.value


def type_text(app, dialog, pattern, value):
    encoded = value.encode('utf-16-le')
    units = [int.from_bytes(encoded[index:index + 2], 'little') for index in range(0, len(encoded), 2)]
    inputs = [key for unit in units for key in (key_input(scan=unit, flags=4), key_input(scan=unit, flags=6))]
    send_keys(app, dialog, pattern, inputs)


def release_held():
    messages = queue.Queue()
    threading.Thread(target=lambda: messages.put(sys.stdin.readline().strip()), daemon=True).start()
    release = messages.get(timeout=60)
    if release not in ('SELECT', 'CANCEL'):
        raise RuntimeError('Real held dialog was not released')
    return release


def picker(args):
    app = psutil.Process(args.pid)
    assert app.is_running() and app.exe()
    require_active_session(app.pid)
    pattern = re.compile(re.escape(args.title)) if args.title else (SAVE_TITLE if args.save else OPEN_TITLE)
    path = Path(args.path) if args.path else None
    if path:
        assert path.is_absolute()
        if args.save:
            assert path.parent.is_dir()
            if path.exists():
                raise RuntimeError('Native save will select only a new task-owned path')
        else:
            assert path.is_file(), 'Actual selected file is missing'
    dialog = wait_for(lambda: owned_dialogs(app, pattern), 45, 'No actual visible owned Windows common file dialog')
    focus_dialog(app, dialog, pattern)
    hwnd, owner = dialog
    record = {'dialog_hwnd': int(hwnd), 'owner_hwnd': int(owner), 'pid': app.pid,
              'created': app.create_time(), 'class': '#32770', 'title': window_text(hwnd), 'session': session(app.pid)}
    print('CHOOSER_READY', flush=True)
    try:
        mode = release_held() if args.held else ('SELECT' if path else 'CANCEL')
        if mode == 'CANCEL':
            chord(app, dialog, pattern, 0x1B)
        else:
            assert path
            if args.save and path.exists():
                raise RuntimeError('Native save target appeared before selection; no path was entered')
            chord(app, dialog, pattern, 0x12, ord('N'))   # actual File name mnemonic
            edit = wait_for(lambda: focused_edit(dialog), 8, 'Native file-name edit did not receive focus')
            chord(app, dialog, pattern, 0x11, ord('A'))
            type_text(app, dialog, pattern, str(path))
            wait_for(lambda: focused_edit(dialog) == edit and edit_text(edit) == str(path), 8,
                     'Native file-name edit did not contain exactly the requested path')
            chord(app, dialog, pattern, 0x0D)
        wait_for(lambda: not USER.IsWindow(hwnd) or not USER.IsWindowVisible(hwnd), 25,
                 'Native file dialog did not close; no additional confirmation was sent')
    except Exception:
        # Unblock the actual Electron modal only if the exact observed dialog
        # is still foreground. An unexpected confirmation or another app is
        # never targeted, and original failure remains a failed gate.
        try:
            if USER.GetForegroundWindow() == hwnd and owned_dialogs(app, pattern) == dialog:
                chord(app, dialog, pattern, 0x1B)
        except (RuntimeError, OSError, psutil.Error):
            pass
        raise
    record.update(action=mode.lower(), closed=True, path=str(path) if path and mode == 'SELECT' else None)
    print(json.dumps(record), flush=True)


def inspect_processes():
    records = json.load(sys.stdin)
    result = []
    for record in records:
        p = psutil.Process(record['pid'])
        assert p.create_time() == record['created'], 'Owned process PID creation time differs'
        assert Path(p.exe()).resolve() == Path(record['executable']).resolve(), 'Owned process executable differs'
        handle = require_success(KERNEL.OpenProcess(0x1000, False, p.pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        try:
            process_machine, native_machine = w.USHORT(), w.USHORT()
            require_success(KERNEL.IsWow64Process2(handle, c.byref(process_machine), c.byref(native_machine)))
            result.append(dict(pid=p.pid, created=p.create_time(), executable=p.exe(),
                               process_machine=process_machine.value, native_machine=native_machine.value))
        finally:
            KERNEL.CloseHandle(handle)
    print(json.dumps(result))


def system_directory():
    value = c.create_unicode_buffer(32768)
    count = KERNEL.GetWindowsDirectoryW(value, len(value))
    assert 0 < count < len(value)
    print(json.dumps({'windows_directory': value.value}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='operation', required=True)
    choose = sub.add_parser('pick')
    choose.add_argument('--pid', type=int, required=True)
    choose.add_argument('--path')
    choose.add_argument('--title')
    choose.add_argument('--save', action='store_true')
    choose.add_argument('--held', action='store_true')
    sub.add_parser('inspect')
    sub.add_parser('system-directory')
    args = parser.parse_args()
    if args.operation == 'pick':
        picker(args)
    elif args.operation == 'inspect':
        inspect_processes()
    else:
        system_directory()


if __name__ == '__main__':
    main()
