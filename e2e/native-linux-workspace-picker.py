"""Send actual keyboard input to a GTK chooser on a private Xvfb display."""

import ctypes
import re
import select
import subprocess
import sys
import time

x11 = ctypes.CDLL('libX11.so.6')
xtst = ctypes.CDLL('libXtst.so.6')
x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
x11.XOpenDisplay.restype = ctypes.c_void_p
x11.XStringToKeysym.argtypes = [ctypes.c_char_p]
x11.XStringToKeysym.restype = ctypes.c_ulong
x11.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
x11.XKeysymToKeycode.restype = ctypes.c_uint
x11.XSetInputFocus.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
x11.XRaiseWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
x11.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
x11.XGetInputFocus.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_int)]
error_handler_type = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
x11.XSetErrorHandler.argtypes = [error_handler_type]
focus_error = False


@error_handler_type
def handle_x11_error(_display, _event):
    global focus_error
    focus_error = True
    return 0


x11.XSetErrorHandler(handle_x11_error)
xtst.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
display = x11.XOpenDisplay(None)
assert display


def keysym(name):
    value = x11.XStringToKeysym(name.encode('ascii'))
    code = x11.XKeysymToKeycode(display, value)
    assert code, name
    return code


def key(name, modifier=None):
    if modifier:
        xtst.XTestFakeKeyEvent(display, keysym(modifier), 1, 0)
    code = keysym(name)
    xtst.XTestFakeKeyEvent(display, code, 1, 0)
    xtst.XTestFakeKeyEvent(display, code, 0, 0)
    if modifier:
        xtst.XTestFakeKeyEvent(display, keysym(modifier), 0, 0)
    x11.XSync(display, 0)


def type_text(value):
    punctuation = {'/': 'slash', '.': 'period', '-': 'minus', '_': 'minus', ' ': 'space'}
    for char in value:
        if char.isupper() or char == '_':
            key(punctuation.get(char, char.lower()), 'Shift_L')
        else:
            key(punctuation.get(char, char))


def match_dialog():
    # X11 can destroy a child while xwininfo walks the tree, especially just
    # as a successful chooser closes. Retrying preserves the actual focus
    # check without failing on this transient window-enumeration race.
    listing = subprocess.run(['/usr/bin/xwininfo', '-root', '-tree'],
                             capture_output=True, text=True, check=False)
    if listing.returncode != 0:
        return None
    tree = listing.stdout
    for line in tree.splitlines():
        match = re.search(r'^\s*(0x[0-9a-f]+)\s+"([^"\n]+)"', line)
        if not match:
            continue
        if mode in ('dismiss-backend-error', 'dismiss-sandbox-error'):
            title = r'Error|Python Backend Error' if mode == 'dismiss-backend-error' else r'Error|Chromium sandbox unavailable'
            matches = re.fullmatch(title, match.group(2), re.I) and 'stingray-explorer' in line.lower()
        else:
            matches = re.search(
                r'Select Event List Files|Open (?:analysis project|Scientific|Data|Project|File)|'
                r'Save (?:analysis project|Stingray|Scientific|Project|As|File|Downloaded File)|'
                r'Choose Analysis project|^Analysis project$|^Export [\w.-]+$|'
                r'^(?:Open|Save) dashboard configuration$|^Export (?:dashboard report|Python replay)$',
                match.group(2), re.I,
            )
        if matches:
            window_id = int(match.group(1), 16)
            status = subprocess.run(['/usr/bin/xwininfo', '-id', match.group(1)], capture_output=True, text=True, check=False)
            if status.returncode == 0 and re.search(r'Map State:\s+IsViewable', status.stdout):
                return window_id
    return None


mode, *args = sys.argv[1:]
assert mode in ('select', 'select-held', 'cancel', 'dismiss-backend-error', 'dismiss-sandbox-error') and len(args) == (0 if mode in ('cancel', 'dismiss-backend-error', 'dismiss-sandbox-error') else 1)
window = None
for _ in range(150):
    candidate = match_dialog()
    if candidate:
        focus_error = False
        x11.XRaiseWindow(display, candidate)
        x11.XSetInputFocus(display, candidate, 1, 0)
        x11.XSync(display, 0)
        focused, revert = ctypes.c_ulong(), ctypes.c_int()
        x11.XGetInputFocus(display, ctypes.byref(focused), ctypes.byref(revert))
        if not focus_error and focused.value == candidate:
            window = candidate
            break
    time.sleep(.1)
if not window:
    raise AssertionError('The actual native file chooser did not become viewable and focused')
time.sleep(.35)
if mode == 'select-held':
    # This gate delays only the actual XTest input after observing a real
    # native dialog. It allows a genuine in-flight scientific operation to
    # complete while the user is still choosing the project.
    print('CHOOSER_READY', flush=True)
    readable, _, _ = select.select([sys.stdin], [], [], 30)
    release = sys.stdin.readline().strip() if readable else ''
    assert release in ('SELECT', 'CANCEL'), 'Native chooser selection was not released'
    assert match_dialog() == window, 'Actual native chooser changed before selection'
    focus_error = False
    x11.XRaiseWindow(display, window)
    x11.XSetInputFocus(display, window, 1, 0)
    x11.XSync(display, 0)
    focused, revert = ctypes.c_ulong(), ctypes.c_int()
    x11.XGetInputFocus(display, ctypes.byref(focused), ctypes.byref(revert))
    assert not focus_error and focused.value == window, 'Actual native chooser lost focus while waiting'
    if release == 'CANCEL':
        mode = 'cancel'
if mode in ('dismiss-backend-error', 'dismiss-sandbox-error'):
    key('Return')
elif mode == 'cancel':
    key('Escape')
else:
    key('l', 'Control_L')
    time.sleep(.35)
    key('a', 'Control_L')
    type_text(args[0])
    key('Return')
    deadline = time.monotonic() + 2
    while match_dialog() == window and time.monotonic() < deadline:
        time.sleep(.1)
    if match_dialog() == window:
        key('Return')
